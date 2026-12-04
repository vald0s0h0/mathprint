"""Assistant de création de sujets (docs/idees/forge-sujets-decisions.md).

Vérifie : le catalogue (types, modes, gabarits), le plan fait par script à partir de la
banque, le parcours HTTP sans IA (sujet composé avec la banque), la bascule entre
moteurs d'IA, le remplacement d'une carte que l'IA n'a pas su écrire, la publication
en banque commune (un fichier par sujet, ressemé au démarrage), les passations par
classe et les règles d'assemblage des copies (niveaux, guides, fuites).
"""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import Base
from app.models import (
    Assessment, ClassTeaching, Competency, CompetencyFramework, Copy, CopyItem, GeneratedExercise,
    IndigoExercise, IndigoExtraction, SchoolClass, Student, StudentLevel, Sujet, User,
)
from app.services import cli_llm, manual_subject
from app.services.sujets import bank, catalog, ia, planner, service, worker


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _qcm(i):
    return {"choices": [f"${i}$", "$2$"], "option_ids": ["a", "b"],
            "max_score": 1, "bareme_points": 1, "feedback": {"options": {"b": {"text": "Tu as inversé.", "error": "math.calc.x"}}}}


def _seed(db, n_students=4, program="ci"):
    teacher = User(email="prof@test", password_hash="x", role="teacher")
    db.add(teacher)
    db.flush()
    cls = SchoolClass(name="3e1", grade_level="3e", program_id=program)
    db.add(cls)
    db.flush()
    fw = CompetencyFramework(grade_level="3e", name="Test", program_id=program, subject_id="math")
    db.add(fw)
    db.flush()
    db.add(ClassTeaching(class_id=cls.id, subject_id="math", teacher_id=teacher.id))
    comps = []
    for i in range(3):
        c = Competency(framework_id=fw.id, code=f"E1.{i}", short_id=f"E1.{i}", label=f"Savoir-faire {i}",
                       order_index=i, chapter_code="E1", chapter_name="Cosinus", domain_code="E",
                       domain_name="Géométrie")
        db.add(c)
        comps.append(c)
    db.flush()
    rows = []
    for i, comp in enumerate(comps):
        for k, rtype in enumerate(("qcm_single", "short_text", "table_fill")):
            grading = _qcm(i) if rtype == "qcm_single" else {"max_score": 1, "comparator": "numeric", "bareme_points": 1}
            row = GeneratedExercise(competency_id=comp.id, difficulty_level=1 + k % 3,
                                    statement=f"Carte {i}-{k} : calcule ${i + 10 * k}$.",
                                    response_type=rtype,
                                    expected_json=({"type": "choice", "correct": [0]} if rtype == "qcm_single"
                                                   else {"value": 100 + i * 10 + k}),
                                    grading_json=grading, source="forge", status="active")
            db.add(row)
            rows.append(row)
    # une carte Indigo : jamais proposée (décision 20)
    indigo_row = GeneratedExercise(competency_id=comps[0].id, difficulty_level=1, statement="Indigo",
                                   response_type="qcm_single", expected_json={"type": "choice", "correct": [0]}, grading_json=_qcm(9),
                                   source="indigo", status="active")
    db.add(indigo_row)
    students = []
    for i in range(n_students):
        s = Student(class_id=cls.id, name=f"Élève {i}", order_index=i, llm_pseudonym=f"e-{i}")
        db.add(s)
        db.flush()
        db.add(StudentLevel(student_id=s.id, level=2 if i == 0 else 8))
        students.append(s)
    db.commit()
    return teacher, cls, fw, comps, rows, indigo_row, students


# ------------------------------------------------------------------ catalogue
def test_shares_follow_the_bank_and_flash_never_writes():
    full = catalog.shares(["cv", "ocr1", "ocrn"])
    assert round(full["cv"], 2) == 0.6 and round(full["ocrn"], 2) == 0.15
    two = catalog.shares(["cv", "ocr1"])
    assert abs(sum(two.values()) - 1) < 1e-9 and two["cv"] > two["ocr1"]
    assert catalog.allowed_modes("flash", ["cv", "ocr1", "ocrn"]) == ["cv", "ocr1"]


def test_levels_are_equal_bands_and_problems_have_three_paliers():
    assert catalog.level_bands(2) == [[1, 5], [6, 10]]
    assert [t["levels"] for t in catalog.tiers("varie", "niveau", 4)] == [[1, 3], [4, 5], [6, 8], [9, 10]]
    assert catalog.level_bands(3) == [[1, 3], [4, 7], [8, 10]]
    assert catalog.level_bands(5) == [[1, 2], [3, 4], [5, 6], [7, 8], [9, 10]]
    assert [t["levels"] for t in catalog.tiers("probleme", "niveau", 3)] == [[1, 4], [5, 7], [8, 10]]
    assert len(catalog.tiers("varie", "commun", 3)) == 1


def test_exam_only_exists_where_a_gabarit_exists():
    kinds = {k["kind"]: k for k in catalog.available_kinds("ci", "3e")}
    assert kinds["examen"]["exam"] == "BEPC"
    assert "examen" not in {k["kind"] for k in catalog.available_kinds("ci", "5e")}
    assert all(k["defaults"]["pages"] == 1 and k["defaults"]["note"] == "control" for k in kinds.values())


def test_composite_modes_are_the_union_of_its_parts():
    parts = {"parts": [{"response_type": "qcm_single"}, {"response_type": "multiline_text"}]}
    assert catalog.response_modes("composite", {}, parts) == {"cv", "ocrn"}
    assert not catalog.fits_modes("composite", {}, parts, ["cv", "ocr1"])


# ------------------------------------------------------------------ plan
def test_plan_takes_the_bank_first_and_marks_what_is_missing(db):
    teacher, cls, _fw, comps, rows, indigo_row, _ = _seed(db)
    plan = planner.build_plan(db, kind="varie", comps=[c.id for c in comps],
                              settings={**catalog.defaults("varie")}, class_ids=[cls.id], user_id=teacher.id)
    items = plan[0]["items"]
    assert any(it["source"] == "bank" for it in items)
    # aucune situation en banque : elle est à écrire, et en dernier
    assert items[-1]["situation"] and items[-1]["source"] == "new" and items[-1]["response_type"] == "composite"
    assert indigo_row.id not in {it.get("exercise_id") for it in items}
    assert sum(float(it["points"]) for it in items) == 20


def test_plan_skips_families_already_served_to_the_class(db):
    teacher, cls, _fw, comps, rows, _i, students = _seed(db)
    served = rows[0]
    a = Assessment(class_id=cls.id, title="Avant", type="control")
    db.add(a)
    db.flush()
    copy = Copy(assessment_id=a.id, student_id=students[0].id, seed=1)
    db.add(copy)
    db.flush()
    db.add(CopyItem(copy_id=copy.id, catalog_id="x", generated_exercise_id=served.id, sequence=1,
                    response_type="qcm_single", statement="", correction="", expected_json={}, grading_json={}))
    db.commit()
    assert served.id in planner.served_families(db, [cls.id])
    plan = planner.build_plan(db, kind="flash", comps=[c.id for c in comps], settings=catalog.defaults("flash"),
                              class_ids=[cls.id], user_id=teacher.id)
    assert served.id not in {it.get("exercise_id") for it in plan[0]["items"]}


def test_levels_and_paliers_give_one_version_each(db):
    teacher, cls, _fw, comps, *_ = _seed(db)
    s = {**catalog.defaults("varie"), "diff": "niveau", "n_levels": 2}
    plan = planner.build_plan(db, kind="varie", comps=[c.id for c in comps], settings=s, class_ids=[cls.id], user_id=None)
    assert [v["levels"] for v in plan] == [[1, 5], [6, 10]]
    plan = planner.build_plan(db, kind="probleme", comps=[c.id for c in comps], settings=catalog.defaults("probleme"),
                              class_ids=[cls.id], user_id=None)
    assert [v["items"][0]["palier"] for v in plan] == [0, 1, 2]
    # sans OCR multiligne, pas de palier autonome (décision 37)
    plan = planner.build_plan(db, kind="probleme", comps=[c.id for c in comps],
                              settings={**catalog.defaults("probleme"), "modes": ["cv", "ocr1"]},
                              class_ids=[cls.id], user_id=None)
    assert [v["items"][0]["palier"] for v in plan] == [0, 1, 1]


def test_exam_plan_follows_the_gabarit_points(db):
    teacher, cls, _fw, comps, *_ = _seed(db)
    gab = catalog.exam_gabarit("ci", "3e")
    plan = planner.build_plan(db, kind="examen", comps=[c.id for c in comps],
                              settings={**catalog.defaults("examen"), "pages": 2}, class_ids=[cls.id],
                              user_id=None, gabarit=gab)
    items = plan[0]["items"]
    assert items[0]["role"] == "test_objectif" and items[-1]["role"] == "situation"
    assert sum(float(it["points"]) for it in items) == 20


# ------------------------------------------------------------------ IA : bascule (décision 13 bis)
def test_engine_with_exhausted_quota_hands_over_to_the_next(monkeypatch):
    monkeypatch.setattr(ia, "binary_of", lambda engine: f"/bin/{engine}")
    monkeypatch.setattr(ia, "_PAUSED", {})
    calls = []

    def fake(cli, model, system, text, **kw):
        calls.append(cli)
        if cli == "claude":
            raise cli_llm.CliError("usage limit reached", stop=True)
        return {"ok": True}

    monkeypatch.setattr(cli_llm, "ask_cli", fake)
    usage = []
    result, engine = ia.ask("s", "t", usage=usage)
    assert result == {"ok": True} and engine == "sol" and calls == ["claude", "codex"]
    assert "opus" not in ia.available()
    assert usage and usage[0]["engine"] == "sol"


def test_no_engine_left_raises_unavailable(monkeypatch):
    monkeypatch.setattr(ia, "binary_of", lambda engine: None)
    with pytest.raises(ia.IAUnavailable):
        ia.ask("s", "t")


# ------------------------------------------------------------------ parcours HTTP sans IA
@pytest.fixture
def client(db, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.db import get_db
    from app.deps import current_user
    from app.main import app
    from app.services import job_worker

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "banque_dir", tmp_path / "banque")
    monkeypatch.setattr(job_worker, "enqueue_generation", lambda db, a, font_size=10: None)
    monkeypatch.setattr(worker, "wake", lambda: None)
    app.dependency_overrides[get_db] = lambda: db
    user = {}
    app.dependency_overrides[current_user] = lambda: user["u"]
    yield TestClient(app, raise_server_exceptions=False), user
    app.dependency_overrides.clear()


def test_bank_only_subject_goes_from_plan_to_one_passation_per_class(client, db):
    c, user = client
    teacher, cls, fw, comps, rows, _i, _st = _seed(db)
    user["u"] = teacher
    other = SchoolClass(name="3e2", grade_level="3e", program_id="ci")
    db.add(other)
    db.flush()
    db.add(ClassTeaching(class_id=other.id, subject_id="math", teacher_id=teacher.id))
    db.add(Student(class_id=other.id, name="Autre", order_index=0, llm_pseudonym="o-0"))
    db.commit()

    info = c.get(f"/api/sujets/classes?class_ids={cls.id},{other.id}").json()
    assert {k["kind"] for k in info["kinds"]} >= {"flash", "varie", "examen"}
    r = c.post("/api/sujets", json={"class_ids": [cls.id, other.id], "kind": "flash",
                                    "competency_ids": [x.id for x in comps], "prompt": "secret du prof"})
    assert r.status_code == 200, r.text
    sujet = r.json()
    # retirer les cartes à écrire : tout vient de la banque, aucun appel à l'IA
    for it in [it for it in sujet["plan"][0]["items"] if it["source"] != "bank"]:
        cur = c.get(f"/api/sujets/{sujet['id']}").json()
        n = next(x["n"] for x in cur["plan"][0]["items"] if x["source"] != "bank")
        assert c.patch(f"/api/sujets/{sujet['id']}/plan", json={"action": "remove", "version": 0, "n": n}).status_code == 200
    started = c.post(f"/api/sujets/{sujet['id']}/start", json={}).json()
    assert started["status"] == "ready"
    preview = c.get(f"/api/sujets/{sujet['id']}/preview").json()
    item = preview["versions"][0]["items"][0]
    assert item["twins"] and item["source"] == "bank"
    done = c.post(f"/api/sujets/{sujet['id']}/validate", json={})
    assert done.status_code == 200, done.text
    passations = db.query(Assessment).filter(Assessment.sujet_id == sujet["id"]).all()
    assert {a.class_id for a in passations} == {cls.id, other.id}
    bp = passations[0].blueprint_json
    assert bp["mode"] == "manual" and bp["anticheat"] is True and bp["variants"][0]["items"]
    assert passations[0].type == "control" and passations[0].pages_target == 1
    # la consigne libre ne quitte jamais la base (décision 68)
    for f in (Path(bank.banque_dir()) / "sujets").glob("*/sujet.json"):
        assert "secret du prof" not in f.read_text(encoding="utf-8")


def test_classes_of_different_levels_are_refused(client, db):
    c, user = client
    teacher, cls, *_ = _seed(db)
    user["u"] = teacher
    other = SchoolClass(name="4e1", grade_level="4e", program_id="ci")
    db.add(other)
    db.commit()
    assert c.get(f"/api/sujets/classes?class_ids={cls.id},{other.id}").status_code == 422


def test_weekly_cap_stops_ia_subjects(client, db, monkeypatch):
    from app.config import settings
    c, user = client
    teacher, cls, _fw, comps, *_ = _seed(db)
    user["u"] = teacher
    monkeypatch.setattr(settings, "ia_sujets_par_semaine", 0)
    sujet = c.post("/api/sujets", json={"class_ids": [cls.id], "kind": "varie",
                                        "competency_ids": [x.id for x in comps]}).json()
    assert any(it["source"] == "new" for it in sujet["plan"][0]["items"])
    assert c.post(f"/api/sujets/{sujet['id']}/start", json={}).status_code == 429


# ------------------------------------------------------------------ écriture : échec remplacé (décision 84)
def test_card_the_ia_could_not_write_is_replaced_by_the_bank(db):
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    sujet = Sujet(kind="varie", class_ids_json=[cls.id], competency_ids_json=[c.id for c in comps],
                  settings_json=catalog.defaults("varie"), created_by=teacher.id, program_id="ci", grade_level="3e",
                  plan_json=[{"key": "commun", "label": "Sujet commun", "levels": [1, 10], "items": [
                      {"n": 1, "role": "renforcement", "role_label": "Renforcement", "competency_ids": [comps[0].id],
                       "codes": ["E1.0"], "response_type": "short_text", "level": 2, "size": "M", "source": "new",
                       "exercise_id": None, "height_pt": 165, "seconds": 240, "situation": False}]}])
    db.add(sujet)
    db.commit()
    entries = [{"version": 0, "item": sujet.plan_json[0]["items"][0], "slot": "s01"}]
    warnings = worker._apply(db, sujet, entries, {"written": {}, "failed": {"s01": "contrôles"}, "run": "r", "heights": {}})
    item = sujet.plan_json[0]["items"][0]
    assert item["source"] == "bank" and item["exercise_id"] and item["replaced"] == "contrôles"
    assert "remplacée par la banque" in warnings[0]


# ------------------------------------------------------------------ banque commune (décisions 19, 22)
def test_published_subject_survives_a_reseed(db, tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "banque_dir", tmp_path / "banque")
    teacher, cls, fw, comps, *_ = _seed(db)
    ext = IndigoExtraction(grade_level="3e", status="cli_forge_done", progress=100, targets_json=[])
    db.add(ext)
    db.flush()
    drafts = []
    for key in ("s01", "s01.j2d1"):
        ex = IndigoExercise(extraction_id=ext.id, competency_id=comps[0].id, grade_level="3e",
                            source_number=f"sujet-run/{key}", statement="Calcule $3+4$.", response_type="short_text",
                            expected_json={"value": 7}, grading_json={"max_score": 1, "comparator": "numeric",
                                                                       "bareme_points": 1},
                            payload_json={}, status="draft", difficulty=1, badge_type="exercice")
        db.add(ex)
        drafts.append(ex)
    db.flush()
    sujet = Sujet(kind="flash", class_ids_json=[cls.id], competency_ids_json=[comps[0].id], program_id="ci",
                  grade_level="3e", subject_id="math", framework_id=fw.id, settings_json=catalog.defaults("flash"),
                  prompt="consigne privée", status="ready", created_by=teacher.id,
                  progress_json={"runs": {"a": "sujet-run"}},
                  plan_json=[{"key": "commun", "label": "Sujet commun", "levels": [1, 10], "items": [
                      {"n": 1, "source": "new", "exercise_id": drafts[0].id, "draft_slot": "sujet-run/s01",
                       "role": "automatisme", "role_label": "Automatisme", "competency_ids": [comps[0].id],
                       "codes": ["E1.0"], "response_type": "short_text", "level": 1, "size": "S",
                       "height_pt": 100, "seconds": 60}]}])
    db.add(sujet)
    db.commit()
    ids = bank.publish(db, sujet)
    assert set(ids) == {d.id for d in drafts}
    assert db.get(GeneratedExercise, drafts[0].id) is not None
    text = (bank.sujet_dir(sujet.id) / "sujet.json").read_text(encoding="utf-8")
    assert "consigne privée" not in text and teacher.email not in text
    # au démarrage, le semis du fichier versionné efface la banque publiée : le sujet revient
    db.query(GeneratedExercise).filter(GeneratedExercise.id.in_(ids)).delete(synchronize_session=False)
    db.commit()
    assert bank.seed_all(db) == 2
    assert db.get(GeneratedExercise, drafts[0].id) is not None


# ------------------------------------------------------------------ assemblage des copies
def test_variant_follows_the_student_band_with_two_to_five_levels():
    bp = {"variant_kind": "level", "variants": [{"key": "n1", "levels": [1, 3]}, {"key": "n2", "levels": [4, 6]},
                                                 {"key": "n3", "levels": [7, 8]}, {"key": "n4", "levels": [9, 10]}]}
    assert [manual_subject.variant_for_student(bp, lvl, 0) for lvl in (2, 5, 8, 10)] == [0, 1, 2, 3]
    # l'ancien assistant (facile / moyen / difficile) ne change pas
    old = {"variant_kind": "level", "variants": [{"key": "facile"}, {"key": "moyen"}, {"key": "difficile"}]}
    assert manual_subject.variant_for_student(old, 9, 0) == 2


def test_same_guide_is_recognised_whatever_the_values():
    a = GeneratedExercise(statement="Calcule $3/12$.\n{{aide}} Simplifie la fraction par 3 avant de conclure.",
                          response_type="short_text", expected_json={}, grading_json={})
    b = GeneratedExercise(statement="Calcule $5/20$.\n{{aide}} Simplifie la fraction par 5 avant de conclure.",
                          response_type="short_text", expected_json={}, grading_json={})
    assert manual_subject.guide_keys(a) and manual_subject.guide_keys(a) == manual_subject.guide_keys(b)


def test_answer_printed_in_another_statement_is_reported():
    cards = [(1, "f1", {"statement": "Le côté mesure 4,8 m.", "expected": {"value": "12,5"}}),
             (2, "f2", {"statement": "Calcule la hauteur.", "expected": {"value": "4,8 m"}}),
             (3, "f2", {"statement": "Avec 4,8 m de haut…", "expected": {"value": "100"}})]
    warnings = service.leak_warnings(cards)
    assert any("carte 2" in w and "carte 1" in w for w in warnings)
    # même famille (jumelles d'une même carte) : jamais comparées
    assert not any("carte 2" in w and "carte 3" in w for w in warnings)


def test_plan_is_trimmed_to_its_pages_fill_cards_first(db):
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    item = lambda n, h, **kw: {"n": n, "role": "x", "role_label": f"Carte {n}", "competency_ids": [comps[0].id],
                               "codes": ["E1.0"], "response_type": "short_text", "level": 2, "size": "M",
                               "source": "bank", "exercise_id": rows[0].id, "height_pt": h, "seconds": 60, **kw}
    items = [item(1, 300), item(2, 300), item(3, 300, fill=True), item(4, 300), item(5, 300, situation=True)]
    sujet = Sujet(kind="varie", settings_json=catalog.defaults("varie"), created_by=teacher.id,
                  plan_json=[{"key": "commun", "label": "Sujet commun", "levels": [1, 10], "items": items}])
    db.add(sujet)
    db.commit()
    warnings = worker.fit_plan(db, sujet)
    kept = sujet.plan_json[0]["items"]
    assert planner._fits(kept, 1) and warnings
    assert "Carte 3" not in {it["role_label"] for it in kept}          # le comblement part d'abord
    assert kept[-1].get("situation")                                  # la situation reste


# ------------------------------------------------------------------ correctifs du 2026-12-04
def test_points_never_loop_when_the_base_is_too_small():
    """Douze cartes sur 5 : chacune garde au moins 0,5 point, et le calcul s'arrête."""
    items = [{"seconds": 60} for _ in range(12)]
    planner._points(items, 5, gabarit_points=False)
    assert all(it["points"] >= 0.5 for it in items)
    items = [{"seconds": 60 + 30 * i} for i in range(5)]
    planner._points(items, 20, gabarit_points=False)
    assert sum(it["points"] for it in items) == 20


def test_a_small_slot_never_receives_a_situation(db):
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    for row in rows:
        row.status = "retired"
    situation = GeneratedExercise(competency_id=comps[0].id, difficulty_level=1, statement="Situation",
                                  response_type="composite", kind="probleme", source="forge", status="active",
                                  expected_json={"parts": [{"response_type": "short_text"}]}, grading_json={})
    db.add(situation)
    db.commit()
    bank_ = planner.load_bank(db, [comps[0].id], user_id=None, class_ids=[], guides=False)
    assert planner.pick(bank_, comps=[comps[0].id], mode=None, modes=["cv", "ocr1"], level=1,
                        situation=False) is None
    assert planner.pick(bank_, comps=[comps[0].id], mode=None, modes=["cv", "ocr1"], level=1,
                        situation=True).id == situation.id


def _written_sujet(db, teacher, cls, comps, rows):
    sujet = Sujet(kind="varie", class_ids_json=[cls.id], competency_ids_json=[c.id for c in comps],
                  settings_json=catalog.defaults("varie"), created_by=teacher.id, program_id="ci",
                  grade_level="3e", subject_id="math", status="ready",
                  plan_json=[{"key": "commun", "label": "Sujet commun", "levels": [1, 10], "items": [
                      {"n": 1, "role": "renforcement", "role_label": "Renforcement", "competency_ids": [comps[0].id],
                       "codes": ["E1.0"], "response_type": "short_text", "level": 2, "size": "M", "source": "bank",
                       "exercise_id": rows[1].id, "height_pt": 165, "seconds": 240, "situation": False}]}])
    db.add(sujet)
    db.commit()
    return sujet


def test_a_failed_rewrite_gives_the_card_back(db, monkeypatch):
    """« Demander à l'IA » qui plante : la carte de la banque revient, avec son id et sa source."""
    from app.services.sujets import writer
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    sujet = _written_sujet(db, teacher, cls, comps, rows)
    monkeypatch.setattr(worker, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    def boom(*a, **kw):
        raise writer.WriterError("forge introuvable")
    monkeypatch.setattr(writer, "write_pass", boom)
    worker.rewrite(sujet.id, 0, 1, "plus court")
    db.refresh(sujet)
    item = sujet.plan_json[0]["items"][0]
    assert sujet.status == "ready"
    assert item["exercise_id"] == rows[1].id and item["source"] == "bank"
    assert item["status"] == "written" and "forge introuvable" in item["rewrite_failed"]


def test_restart_during_a_rewrite_restores_the_card(db):
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    sujet = _written_sujet(db, teacher, cls, comps, rows)
    plan = [dict(v, items=[dict(it) for it in v["items"]]) for v in sujet.plan_json]
    plan[0]["items"][0].update(status="rewriting", source="adapt", source_before="bank",
                               exercise_id_before=rows[1].id, exercise_id=None)
    sujet.plan_json = plan
    sujet.status = "writing"
    db.commit()
    worker.resume(db)
    db.refresh(sujet)
    item = sujet.plan_json[0]["items"][0]
    assert sujet.status == "ready" and item["exercise_id"] == rows[1].id and item["source"] == "bank"


def test_fill_is_planned_once_even_after_a_restart(db):
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    for row in rows:
        row.status = "retired"          # banque vide : le comblement passe par de petites cartes à écrire
    sujet = Sujet(kind="varie", class_ids_json=[cls.id], competency_ids_json=[c.id for c in comps],
                  settings_json=catalog.defaults("varie"), created_by=teacher.id, program_id="ci",
                  grade_level="3e", status="writing",
                  plan_json=[{"key": "commun", "label": "Sujet commun", "levels": [1, 10], "items": []}])
    db.add(sujet)
    db.commit()
    first = worker._fill_entries(db, sujet)
    count = len(sujet.plan_json[0]["items"])
    again = worker._fill_entries(db, sujet)
    assert first and [e["slot"] for e in again] == [e["slot"] for e in first]
    assert len(sujet.plan_json[0]["items"]) == count


def test_validation_without_a_teaching_publishes_nothing(client, db):
    c, user = client
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    user["u"] = teacher
    sujet = _written_sujet(db, teacher, cls, comps, rows)
    db.query(ClassTeaching).delete()
    db.commit()
    r = c.post(f"/api/sujets/{sujet.id}/validate", json={})
    assert r.status_code == 422 and "aucun enseignement" in r.text
    db.refresh(sujet)
    assert sujet.status == "ready" and sujet.published_at is None


def test_passation_dates_are_kept(client, db):
    c, user = client
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    user["u"] = teacher
    sujet = _written_sujet(db, teacher, cls, comps, rows)
    r = c.post(f"/api/sujets/{sujet.id}/validate", json={"dates": {cls.id: "2026-12-10"}})
    assert r.status_code == 200, r.text
    a = db.query(Assessment).filter(Assessment.sujet_id == sujet.id).one()
    assert a.scheduled_at is not None and a.scheduled_at.day == 10


def test_a_failed_subject_can_be_relaunched(client, db, monkeypatch):
    c, user = client
    teacher, cls, _fw, comps, rows, *_ = _seed(db)
    user["u"] = teacher
    sujet = _written_sujet(db, teacher, cls, comps, rows)
    sujet.status = "failed"
    sujet.error_message = "forge introuvable"
    db.commit()
    monkeypatch.setattr(ia, "available", lambda: ["opus"])
    r = c.post(f"/api/sujets/{sujet.id}/retry")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "queued" and r.json()["error_message"] is None
    assert c.post(f"/api/sujets/{sujet.id}/retry").status_code == 409


def _drawing_comps(db, fw, n):
    comps = [Competency(framework_id=fw.id, code=f"G1.{i}", short_id=f"G1.{i}",
                        label=f"Construire le symétrique d'un triangle ({i})", order_index=10 + i,
                        chapter_code="G1", chapter_name="Symétrie", domain_code="G", domain_name="Géométrie")
             for i in range(n)]
    db.add_all(comps)
    db.commit()
    return comps


def test_flash_automatismes_are_never_traces(db):
    _teacher, cls, fw, *_ = _seed(db)
    comps = _drawing_comps(db, fw, 2)
    plan = planner.build_plan(db, kind="flash", comps=[c.id for c in comps],
                              settings={**catalog.defaults("flash"), "modes": ["cv"]},
                              class_ids=[cls.id], user_id=None)
    items = [it for v in plan for it in v["items"]]
    assert items and all(it["source"] == "new" for it in items)
    assert not any(it["response_type"] == "geo_construction" for it in items)


def test_remediation_draws_one_new_card_out_of_two(db):
    _teacher, cls, fw, *_ = _seed(db)
    comps = _drawing_comps(db, fw, 4)
    plan = planner.build_plan(db, kind="remediation", comps=[c.id for c in comps],
                              settings={**catalog.defaults("remediation"), "modes": ["cv"]},
                              class_ids=[cls.id], user_id=None)
    types = [it["response_type"] for it in plan[0]["items"]]
    assert len(types) == 4 and types.count("geo_construction") == 2
