import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.db import Base, get_db
from app.models import Assessment, ClassTeaching, Copy, SchoolClass, Student, TeacherProfile, User
from app.routers.teacher_assistant import router
from app.services import teacher_assistant
from app.services.security import make_token

API = "/api/teacher-assistant"


@pytest.fixture
def assistant_api(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'assistant.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(teacher_assistant, "SessionLocal", sessions)
    monkeypatch.setattr(settings, "edition", "autonome")
    with sessions() as db:
        teachers = [User(id=key, email=f"{key}@example.test", password_hash="test", role=role)
                    for key, role in (("own", "teacher"), ("other", "teacher"), ("staff", "teacher"),
                                      ("admin", "admin"))]
        db.add_all(teachers)
        for key in ("own", "other", "staff", "admin"):
            db.add(TeacherProfile(id=f"profile-{key}", name=key, user_id=key, program_id="fr",
                                  service_mode="accompanied" if key == "staff" else "autonomous"))
        for key, label in (("own", "5e A"), ("other", "4e B")):
            db.add(SchoolClass(id=f"class-{key}", name=label, grade_level=label.split()[0]))
            db.add(ClassTeaching(class_id=f"class-{key}", teacher_id=f"profile-{key}", subject_id="math"))
            db.add(Student(id=f"student-{key}", name="Camille Secret", class_id=f"class-{key}",
                           llm_pseudonym=f"private-{key}"))
        db.add(Assessment(id="subject-own", class_id="class-own", title="Fractions"))
        db.add(Assessment(id="subject-other", class_id="class-other", title="Confidentiel"))
        db.commit()
        tokens = {u.id: {"Authorization": "Bearer " + make_token(u)} for u in teachers}

    def test_session():
        with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = test_session
    with TestClient(app) as client:
        yield client, sessions, tokens
    engine.dispose()


def test_background_proposal_and_idempotent_confirmation(assistant_api, monkeypatch):
    client, sessions, tokens = assistant_api

    def answer(_system, body, **_kwargs):
        with sessions() as db:
            assert db.query(Student).count() == 2
        request = json.loads(body)
        assert [c["id"] for c in request["contexte"]["classes"]] == ["class-own"]
        assert [a["titre"] for a in request["contexte"]["sujets_recents"]] == ["Fractions"]
        assert "Camille Secret" not in body and "private-own" not in body
        assert any("def add_arrivals" in source for source in request["extraits"].values())
        return {"message": "Je peux ajouter Lina.", "action": {
            "kind": "add", "class_id": "class-own", "name": "Lina"}}

    monkeypatch.setattr(teacher_assistant.cli_llm, "ask_terra_isolated", answer)
    headers = tokens["own"]
    response = client.post(API, headers=headers, json={"request": "Ajoute Lina en 5e A"})
    assert response.status_code == 202 and response.json()["status"] == "running"
    assert client.get(API, headers=tokens["other"]).json() is None
    assert client.post(f"{API}/confirm", headers=tokens["other"], json={"version": 1}).status_code == 409
    proposal = client.get(API, headers=headers).json()
    assert proposal["preview"]["label"] == "Ajouter Lina · 5e A"
    for _ in range(2):
        result = client.post(f"{API}/confirm", headers=headers, json={"version": proposal["version"]})
        assert result.json()["status"] == "applied"
    with sessions() as db:
        assert db.query(Student).filter_by(name="Lina", class_id="class-own").count() == 1


def test_model_cannot_target_another_teacher_or_open_arbitrary_urls(assistant_api, monkeypatch):
    client, sessions, tokens = assistant_api
    model_output = {"message": "Je prépare la suppression.",
                    "action": {"kind": "remove", "student_id": "student-other"}}
    monkeypatch.setattr(teacher_assistant.cli_llm, "ask_terra_isolated", lambda *_a, **_k: model_output)
    headers = tokens["own"]
    assert client.post(API, headers=headers, json={"request": "Supprime Camille"}).status_code == 202
    assert client.get(API, headers=headers).json()["status"] == "failed"
    model_output = {"message": "Ouvrez la page des corrections.",
                    "links": [{"page": "corrections", "assessment_id": "subject-other"}],
                    "open": {"page": "corrections", "assessment_id": "subject-own"}}
    client.post(API, headers=headers, json={"request": "Ouvre les corrections de Fractions"})
    answer = client.get(API, headers=headers).json()
    assert answer["links"] == []
    assert answer["open"]["url"] == "/corrections?assessment=subject-own"
    with sessions() as db:
        assert db.get(Student, "student-other") is not None


def test_student_with_copy_is_kept_and_access_requires_autonomous_profile(assistant_api, monkeypatch):
    client, sessions, tokens = assistant_api
    with sessions() as db:
        db.add(Copy(assessment_id="subject-own", student_id="student-own"))
        db.commit()
    monkeypatch.setattr(teacher_assistant.cli_llm, "ask_terra_isolated", lambda *_a, **_k: {
        "message": "Voici la proposition.", "action": {"kind": "remove", "student_id": "student-own"},
    })
    headers = tokens["own"]
    assert client.get(API, headers=tokens["staff"]).status_code == 403
    assert client.get(API).status_code == 401
    client.post(API, headers=headers, json={"request": "Supprime Camille"})
    result = client.post(f"{API}/confirm", headers=headers, json={"version": 1}).json()
    assert result["status"] == "refused" and "copies" in result["error"]
    with sessions() as db:
        assert db.get(Student, "student-own") is not None
    monkeypatch.setattr(settings, "edition", "centre")
    assert client.get(API, headers=headers).status_code == 200
    assert client.get(API, headers=tokens["admin"]).status_code == 200
    assert client.get(API, headers=tokens["staff"]).status_code == 403


def test_remove_requires_confirmation_and_keeps_another_teachers_student(assistant_api, monkeypatch):
    client, sessions, tokens = assistant_api
    monkeypatch.setattr(teacher_assistant.cli_llm, "ask_terra_isolated", lambda *_a, **_k: {
        "message": "Je prépare la suppression de la fiche saisie par erreur.",
        "action": {"kind": "remove", "student_id": "student-own"},
    })
    headers = tokens["own"]
    client.post(API, headers=headers, json={"request": "Supprime Camille Secret, saisie par erreur en 5e A"})
    result = client.get(API, headers=headers).json()
    assert result["preview"]["kind"] == "remove"
    with sessions() as db:
        assert db.get(Student, "student-own") is not None
    applied = client.post(f"{API}/confirm", headers=headers, json={"version": result["version"]})
    assert applied.json()["status"] == "applied"
    with sessions() as db:
        assert db.get(Student, "student-own") is None
        assert db.get(Student, "student-other") is not None


def test_departure_proposed_before_midnight_is_confirmed_after(assistant_api, monkeypatch):
    client, sessions, tokens = assistant_api
    monkeypatch.setattr(teacher_assistant.cli_llm, "ask_terra_isolated", lambda *_a, **_k: {
        "message": "Je prépare le départ.", "action": {"kind": "departure", "student_id": "student-own"},
    })
    real_date = teacher_assistant.date

    class Tomorrow(real_date):
        @classmethod
        def today(cls):
            return real_date.today() + teacher_assistant.timedelta(days=1)

    headers = tokens["own"]
    client.post(API, headers=headers, json={"request": "Enregistre le départ de Camille Secret"})
    proposal = client.get(API, headers=headers).json()
    assert f"le {real_date.today():%d/%m/%Y}" in proposal["preview"]["label"]
    monkeypatch.setattr(teacher_assistant, "date", Tomorrow)
    result = client.post(f"{API}/confirm", headers=headers, json={"version": proposal["version"]}).json()
    assert result["status"] == "applied"
    with sessions() as db:
        student = db.get(Student, "student-own")
        assert not student.active
