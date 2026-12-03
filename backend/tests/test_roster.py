"""Arrivées et départs d'élèves en cours d'année, et sujets dont une copie a été
supprimée (la page reste dans le PDF imprimé : rien ne doit se décaler)."""
import json
import sys
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models import Assessment, Copy, CopyResult, DocumentPage, Student  # noqa: E402
from app.routers.assessments import preview_info  # noqa: E402
from app.routers.printing import _subject_pass_pdf  # noqa: E402

from test_establishments import (autonomous_teacher, choose, create_teacher_class,  # noqa: E402,F401
                                 env, new_class)


def _names(client, h, class_id):
    return [s['name'] for s in client.get(f'/api/classes/{class_id}/students', headers=h).json()]


def _roster(client, h, class_id):
    return {s['name']: s for s in client.get(f'/api/classes/{class_id}/roster', headers=h).json()}


def _movements(env, h, class_id):
    client, factory, tokens, year = env
    arrival = (date.today() - timedelta(days=3)).isoformat()
    added = client.post(f'/api/classes/{class_id}/students/batch', headers=h,
                        json={'text': 'Aya\n\nYixuan\n', 'arrived_at': arrival})
    assert added.status_code == 200, added.text
    assert added.json() == {'created': 2}
    assert _names(client, h, class_id) == ['Alice', 'Benoît', 'Aya', 'Yixuan']
    roster = _roster(client, h, class_id)
    assert roster['Aya']['arrived_at'] == arrival and roster['Alice']['arrived_at'] is None

    benoit = roster['Benoît']['id']
    future = client.post(f'/api/students/{benoit}/departure', headers=h,
                         json={'left_at': (date.today() + timedelta(days=1)).isoformat()})
    assert future.status_code == 422
    aya = roster['Aya']['id']
    before_arrival = client.post(f'/api/students/{aya}/departure', headers=h,
                                 json={'left_at': (date.today() - timedelta(days=10)).isoformat()})
    assert before_arrival.status_code == 422

    left = client.post(f'/api/students/{benoit}/departure', headers=h, json={'left_at': date.today().isoformat()})
    assert left.status_code == 200, left.text
    assert _names(client, h, class_id) == ['Alice', 'Aya', 'Yixuan']
    roster = _roster(client, h, class_id)
    assert roster['Benoît']['active'] is False and roster['Benoît']['left_at'] == date.today().isoformat()
    assert {c['id']: c['student_count'] for c in client.get('/api/classes', headers=h).json()}[class_id] == 3

    # retour (ou départ saisi par erreur) : il retrouve sa place
    assert client.delete(f'/api/students/{benoit}/departure', headers=h).status_code == 200
    assert _names(client, h, class_id) == ['Alice', 'Benoît', 'Aya', 'Yixuan']
    assert client.delete(f'/api/students/{benoit}/departure', headers=h).status_code == 409

    # saisie erronée sans copie : suppression réelle
    yixuan = roster['Yixuan']['id']
    assert client.delete(f'/api/students/{yixuan}', headers=h).status_code == 200
    assert 'Yixuan' not in _roster(client, h, class_id)

    # dès qu'il y a une copie, il faut un départ
    with factory() as db:
        assessment = Assessment(class_id=class_id, title='Test', status='printed')
        db.add(assessment); db.flush()
        db.add(Copy(assessment_id=assessment.id, student_id=benoit)); db.commit()
    refused = client.delete(f'/api/students/{benoit}', headers=h)
    assert refused.status_code == 409 and 'départ' in refused.json()['detail']
    left = client.post(f'/api/students/{benoit}/departure', headers=h, json={})
    assert left.json()['pending_assessments'] == ['Test']


def test_autonomous_teacher_records_dated_arrivals_and_departures(env):
    client = env[0]
    h = autonomous_teacher(env)
    assert choose(client, h).status_code == 200
    class_id = new_class(client, h).json()['id']
    _movements(env, h, class_id)


def test_accompanied_teacher_records_dated_arrivals_and_departures(env):
    _, _, class_id, th, _ = create_teacher_class(env)
    _movements(env, th, class_id)
    # cloisonnement : un autre professeur ne voit ni ne modifie cette classe
    client = env[0]
    _, _, _, other, _ = create_teacher_class(env, 'Paul')
    assert client.get(f'/api/classes/{class_id}/roster', headers=other).status_code == 404
    alice = _roster(client, th, class_id)['Alice']['id']
    assert client.post(f'/api/students/{alice}/departure', headers=other, json={}).status_code == 404


def test_gradebook_keeps_departed_students_after_the_class(env):
    client, factory = env[0], env[1]
    h = autonomous_teacher(env)
    choose(client, h)
    class_id = new_class(client, h).json()['id']
    roster = _roster(client, h, class_id)
    alice, benoit = roster['Alice']['id'], roster['Benoît']['id']
    with factory() as db:
        old = Assessment(class_id=class_id, title='Avant', status='finalized',
                         created_at=datetime.now() - timedelta(days=20))
        db.add(old); db.flush()
        for sid, note in ((alice, 12.0), (benoit, 15.0)):
            copy = Copy(assessment_id=old.id, student_id=sid, status='finalized')
            db.add(copy); db.flush()
            db.add(CopyResult(copy_id=copy.id, assessment_id=old.id, student_id=sid,
                              points_earned=note, points_total=20, note=note, note_base=20))
        db.commit()
    client.post(f'/api/students/{benoit}/departure', headers=h,
                json={'left_at': (date.today() - timedelta(days=5)).isoformat()})
    with factory() as db:
        after = Assessment(class_id=class_id, title='Après', status='finalized')
        db.add(after); db.flush()
        db.add(Copy(assessment_id=after.id, student_id=benoit, status='absent'))
        db.add(Copy(assessment_id=after.id, student_id=alice, status='absent'))
        db.commit()
    book = client.get(f'/api/grades/classes/{class_id}', headers=h).json()
    assert [(s['name'], s['left_at']) for s in book['students']] == [
        ('Alice', None), ('Benoît', (date.today() - timedelta(days=5)).isoformat())]
    after_id = next(a['id'] for a in book['assessments'] if a['title'] == 'Après')
    assert book['values'][alice][after_id]['absent'] is True
    assert after_id not in book['values'][benoit]          # parti : pas absent


def _deleted_copy_world(env, tmp_path, monkeypatch):
    """Trois copies générées dans l'ordre C, A, B ; la copie de A est ensuite
    supprimée avec l'élève, sa page reste au milieu du PDF."""
    from app.config import settings
    monkeypatch.setattr(settings, 'data_dir', tmp_path)
    factory = env[1]
    db = factory()
    from app.models import SchoolClass
    cls = SchoolClass(name='3e6', grade_level='3e')
    db.add(cls); db.flush()
    assessment = Assessment(class_id=cls.id, title='Trigonométrie', status='finalized', duplex=True)
    db.add(assessment); db.flush()
    manifest, widths = [], iter(range(101, 120))
    pdf = PdfWriter()
    for order, name in ((2, 'C'), (0, 'A'), (1, 'B')):
        student = Student(class_id=cls.id, name=name, order_index=order, llm_pseudonym=f'p-{name}')
        db.add(student); db.flush()
        copy = Copy(assessment_id=assessment.id, student_id=student.id, total_pages=2)
        db.add(copy); db.flush()
        pages = []
        for page_no in (1, 2):
            page = DocumentPage(copy_id=copy.id, page_no=page_no)
            db.add(page); db.flush()
            pages.append({'page_id': page.id, 'page_no': page_no})
            pdf.add_blank_page(width=next(widths), height=200)
        manifest.append({'copy_id': copy.id, 'pages': pages})
    gen = tmp_path / 'assessments' / assessment.id / 'generated'
    gen.mkdir(parents=True)
    with (gen / 'subject_batch.pdf').open('wb') as stream:
        pdf.write(stream)
    (gen / 'copy_manifest.json').write_text(json.dumps({'copies': manifest}))
    from app.services import data_admin
    data_admin.delete_student(db, db.query(Student).filter_by(name='A').one())
    db.commit()
    return db, assessment, gen


def test_subject_preview_offsets_skip_the_page_of_a_deleted_copy(env, tmp_path, monkeypatch):
    db, assessment, _ = _deleted_copy_world(env, tmp_path, monkeypatch)
    rows = preview_info(assessment.id, db)
    # B garde ses pages 5-6 (index 4), et non celles de l'élève supprimé
    assert [(r['student'], r['page_offset']) for r in rows] == [('C', 0), ('B', 4)]
    db.close()


def test_two_pass_printing_follows_the_printed_pdf_not_the_class_order(env, tmp_path, monkeypatch):
    db, assessment, gen = _deleted_copy_world(env, tmp_path, monkeypatch)
    source = gen / 'subject_batch.pdf'
    rectos = PdfReader(BytesIO(_subject_pass_pdf(db, assessment.id, source, 'recto')))
    versos = PdfReader(BytesIO(_subject_pass_pdf(db, assessment.id, source, 'verso')))
    assert [int(p.mediabox.width) for p in rectos.pages] == [101, 103, 105]
    assert [int(p.mediabox.width) for p in versos.pages] == [102, 104, 106]
    db.close()


import pytest  # noqa: E402


@pytest.mark.parametrize("composition", [None, "engine"])
def test_late_student_gets_a_classmate_sheet_appended_to_the_batch(tmp_path, monkeypatch, composition):
    import random
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.config import settings
    from app.db import Base
    from app.models import CopyItem
    from app.services import manual_subject
    from test_manual_subject import _seed

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    cls, _comps, rows, students = _seed(db)
    plan = {"mode": "manual", "guides": "none", "variant_kind": "none", "competency_ids": [],
            "variants": [{"key": "A", "label": "Sujet unique", "items": [
                {"exercise_id": rows[0].id, "page": 0, "col": 0, "rank": 0},
                {"exercise_id": rows[2].id, "page": 0, "col": 1, "rank": 0},
                {"exercise_id": rows[4].id, "page": 0, "col": 1, "rank": 1}]}]}
    if composition:
        plan["composition"] = composition
    a = Assessment(class_id=cls.id, title="Trigo", pages_target=1, blueprint_json=plan)
    db.add(a); db.commit()
    manual_subject.generate_manual_job(db, a, None, font_size=9)
    a.status = "printed"; db.commit()
    gen = tmp_path / "assessments" / a.id / "generated"
    pages_before = len(PdfReader(str(gen / "subject_batch.pdf")).pages)

    aya = Student(class_id=cls.id, name="Aya Nouvelle", order_index=9, llm_pseudonym="aya")
    db.add(aya); db.commit()
    assert [x.id for x in manual_subject.late_copy_subjects(db, aya)] == [a.id]

    result = manual_subject.add_late_copy(db, a, aya, rng=random.Random(1))
    db.commit()
    copy = db.get(Copy, result["copy_id"])
    model = db.query(Copy).join(Student).filter(Copy.assessment_id == a.id,
                                                Student.name == result["model"]).one()
    items = lambda c: sorted(i.generated_exercise_id for i in db.query(CopyItem).filter_by(copy_id=c.id))
    assert items(copy) == items(model) and copy.variant_key == model.variant_key

    reader = PdfReader(str(gen / "subject_batch.pdf"))
    assert len(reader.pages) == pages_before + result["pages"]
    assert "Aya Nouvelle" in reader.pages[-1].extract_text()
    manifest = json.loads((gen / "copy_manifest.json").read_text())
    assert manifest["copies"][-1]["copy_id"] == copy.id
    assert (gen / "copies" / f"{copy.id}.pdf").exists()
    last = preview_info(a.id, db)[-1]
    assert last["student"] == "Aya Nouvelle" and last["page_offset"] == pages_before

    assert manual_subject.late_copy_subjects(db, aya) == []
    with pytest.raises(ValueError):
        manual_subject.add_late_copy(db, a, aya)
    db.close()
