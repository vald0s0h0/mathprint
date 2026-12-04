"""Paramètres → Données : suppression SANS orphelins + recensement/nettoyage.

La vraie exigence : supprimer un sujet (ou une correction) doit emporter TOUT
ce qui en dérive — copies, résultats consolidés, scans, overlays — sans laisser
une seule ligne pointant vers un parent disparu. On le prouve sur un sujet
réellement corrigé de bout en bout (le graphe le plus complet) : copies posées
à la main, lues par le chemin mock, corrigées, finalisées.
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings
from app.db import Base
from app.models import (
    Assessment, Competency, CompetencyFramework, Copy, CopyItem, CopyItemResult,
    CopyResult, FileObject, GradingDecision, ManualReview, OcrCrop, OcrDecision,
    OcrEngineRead, OcrJob, ResponseZone, SchoolClass, ScanBatch, ScannedPage, Student,
)
from app.models import DocumentPage
from app.services import data_admin, exercise_gen, pipeline


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _seed_finalized(db) -> Assessment:
    """Un sujet 5e corrigé et finalisé (donc avec résultats consolidés)."""
    fw = CompetencyFramework(grade_level="5e", name="Test 5e")
    db.add(fw); db.flush()
    comp = Competency(framework_id=fw.id, code="A1.1", short_id="A1.1", label="Automatismes",
                      domain_code="A", domain_name="Nombres et calculs",
                      chapter_code="A1", chapter_name="Opérations", order_index=0)
    db.add(comp); db.flush()
    catalog = exercise_gen.ensure_catalog_ref(db, comp)
    cls = SchoolClass(name="5eD", grade_level="5e"); db.add(cls); db.flush()
    a = Assessment(class_id=cls.id, type="control", title="Sujet", pages_target=1,
                   personalization_mode="common", note_base=20)
    a.blueprint_json = {"competency_ids": [comp.id], "exercise_source": "bank"}
    db.add(a); db.flush()
    for i in range(2):
        stu = Student(class_id=cls.id, name=f"T E{i}", order_index=i,
                      llm_pseudonym=f"E{i}", active=True)
        db.add(stu); db.flush()
        copy = Copy(assessment_id=a.id, student_id=stu.id, status="printed")
        db.add(copy); db.flush()
        page = DocumentPage(copy_id=copy.id, page_no=1)
        db.add(page); db.flush()
        item = CopyItem(copy_id=copy.id, catalog_id=catalog.id, sequence=1, difficulty=3,
                        response_type="manual_drawing", statement="Trace la figure.",
                        correction="figure correcte", expected_json={"type": "manual"},
                        grading_json={"comparator": "manual", "max_score": 1, "bareme_points": 1.5})
        db.add(item); db.flush()
        db.add(ResponseZone(page_id=page.id, item_id=item.id, type="drawing",
                            x_pt=50, y_pt=50, w_pt=100, h_pt=60, meta_json={}))
    db.commit()
    batch = ScanBatch(assessment_id=a.id); db.add(batch); db.commit()
    pipeline.process_batch(db, batch)
    for r in db.query(ManualReview).filter(ManualReview.resolved_at.is_(None)).all():
        old = db.get(GradingDecision, r.decision_id)
        db.add(GradingDecision(response_id=old.response_id, source="teacher", score=0.0,
                               max_score=old.max_score, confidence=1.0, tier="D",
                               reason_code="teacher_set_score", status="validated"))
        old.status = "revised"
        r.resolved_at = datetime.now(timezone.utc)
    db.commit()
    pipeline.finalize_batch(db, batch)
    db.commit()
    return a


def test_delete_assessment_leaves_no_orphans(db):
    a = _seed_finalized(db)
    assert db.query(CopyResult).filter_by(assessment_id=a.id).count() == 2   # consolidé
    assert db.query(CopyItemResult).count() > 0

    data_admin.delete_assessment(db, a)
    db.commit()

    # le sujet et TOUT ce qui en dérive ont disparu…
    assert db.query(Assessment).count() == 0
    assert db.query(Copy).count() == 0
    assert db.query(CopyItem).count() == 0
    assert db.query(CopyResult).count() == 0            # <- la faille corrigée
    assert db.query(CopyItemResult).count() == 0
    assert db.query(ScanBatch).count() == 0
    # …sans laisser le moindre orphelin dans la base
    assert data_admin.find_orphans(db) == []


def test_delete_correction_drops_consolidated_results_without_orphans(db):
    a = _seed_finalized(db)
    batch = db.query(ScanBatch).filter_by(assessment_id=a.id).first()
    assert db.query(CopyResult).count() == 2

    data_admin.delete_scan_batch(db, batch)
    db.commit()

    # la correction (résultats consolidés compris) est partie, les copies restent
    assert db.query(CopyResult).count() == 0
    assert db.query(CopyItemResult).count() == 0
    assert db.query(Copy).count() == 2
    assert all(c.status == "generated" for c in db.query(Copy).all())
    assert data_admin.find_orphans(db) == []


# ---------------------------------------------------------- find/purge orphans

def _plain_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_find_orphans_detects_dangling_rows():
    db = _plain_db()
    # une copie sans sujet ni élève, un résultat consolidé sans copie
    db.add(Copy(id="c1", assessment_id="ghost", student_id="ghost"))
    db.add(CopyResult(id="r1", copy_id="ghost", assessment_id="ghost", student_id="ghost"))
    db.flush()
    labels = {o["label"] for o in data_admin.find_orphans(db)}
    assert "Copies sans sujet" in labels
    assert "Résultats de copie sans copie" in labels


def test_purge_orphans_removes_them_and_reports_count():
    db = _plain_db()
    db.add(Copy(id="c1", assessment_id="ghost", student_id="ghost"))
    db.add(CopyResult(id="r1", copy_id="ghost", assessment_id="ghost", student_id="ghost"))
    db.flush()
    result = data_admin.purge_orphans(db)
    db.flush()
    assert result["deleted"] >= 2
    assert data_admin.find_orphans(db) == []
    assert db.query(Copy).count() == 0 and db.query(CopyResult).count() == 0


def test_purge_orphans_spares_valid_rows():
    db = _plain_db()
    fw = CompetencyFramework(grade_level="5e", name="T"); db.add(fw); db.flush()
    cls = SchoolClass(name="5eE", grade_level="5e"); db.add(cls); db.flush()
    stu = Student(class_id=cls.id, name="B A", llm_pseudonym="p")
    db.add(stu); db.flush()
    db.add(Copy(id="orphan", assessment_id="ghost", student_id="ghost"))
    db.flush()

    data_admin.purge_orphans(db); db.flush()
    # l'élève, la classe et le référentiel bien rattachés survivent
    assert db.query(Student).count() == 1
    assert db.query(SchoolClass).count() == 1
    assert db.query(CompetencyFramework).count() == 1
    assert db.query(Copy).count() == 0            # seul l'orphelin est parti


def test_delete_class_removes_connector_print_jobs(tmp_path, monkeypatch):
    """Un sujet envoyé à un connecteur d'impression : la FK
    connector_print_jobs.assessment_id bloquait la suppression en Postgres
    (SQLite ne vérifie les FK qu'avec PRAGMA foreign_keys=ON, d'où ce test)."""
    from sqlalchemy import event
    from app.models import ConnectorPrintJob, PrintConnector, Printer, User

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    engine = create_engine("sqlite:///:memory:")
    event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    user = User(email="prof@example.fr", password_hash="x")
    cls = SchoolClass(name="5eF", grade_level="5e")
    db.add_all([user, cls]); db.flush()
    a = Assessment(class_id=cls.id, title="Sujet imprimé")
    connector = PrintConnector(user_id=user.id, installation_id="data-admin-0001",
                               name="PC", token_hash="t", active=True)
    printer = Printer(name="p", protocol="connector", active=True)
    db.add_all([a, connector, printer]); db.flush()
    pdf = tmp_path / "connector_jobs" / "job.pdf"
    pdf.parent.mkdir(); pdf.write_bytes(b"%PDF")
    db.add(ConnectorPrintJob(
        connector_id=connector.id, user_id=user.id, printer_id=printer.id,
        assessment_id=a.id, native_printer_name="USB", status="submitted",
        document_relpath="connector_jobs/job.pdf", document_sha256="x"))
    db.commit()

    data_admin.delete_class(db, cls)
    db.commit()
    assert db.query(Assessment).count() == 0
    assert db.query(ConnectorPrintJob).count() == 0
    assert not pdf.exists()


# ------------------------------------- purge du suivi élève issu d'une correction

def test_purge_correction_tracking_removes_only_that_assessment_and_rebuilds_states():
    """Supprimer une correction laissait preuves de compétence, courbe d'oubli,
    niveaux et appréciations (cas réel : 1er sujet de l'année). La purge retire
    ce que CE sujet a propagé, et reconstruit l'état de compétence à partir des
    preuves restantes d'un autre sujet."""
    from app.models import (CompetencyEvidence, CompetencyStateHistory,
                            StudentCompetencyState, StudentLevel)
    from app.services.forgetting import apply_evidence

    db = _plain_db()
    fw = CompetencyFramework(grade_level="6e", name="6e"); db.add(fw); db.flush()
    comp = Competency(framework_id=fw.id, code="G1", short_id="G1", label="Angles",
                      domain_code="G", domain_name="Géométrie", chapter_code="G1",
                      chapter_name="Angles", order_index=0)
    db.add(comp)
    cls = SchoolClass(name="6e3", grade_level="6e"); db.add(cls); db.flush()
    stu = Student(class_id=cls.id, name="A B", llm_pseudonym="p"); db.add(stu); db.flush()

    def assessment_with_evidence(title, when, ratio):
        a = Assessment(class_id=cls.id, type="control", title=title); db.add(a); db.flush()
        c = Copy(assessment_id=a.id, student_id=stu.id, status="generated",
                 appreciation_json={"synthesis": "Bien."})
        db.add(c); db.flush()
        it = CopyItem(copy_id=c.id, catalog_id="x", sequence=1, difficulty=3,
                      response_type="qcm_single", statement="Q", correction="",
                      expected_json={}, grading_json={})
        db.add(it); db.flush()
        ev = CompetencyEvidence(student_id=stu.id, competency_id=comp.id, item_id=it.id,
                                mode="control", score_ratio=ratio, difficulty=3,
                                weight=1.0, observed_at=when)
        db.add(ev); db.flush()
        apply_evidence(db, ev)
        db.add(StudentLevel(student_id=stu.id, assessment_id=a.id, level=5))
        db.flush()
        return a, c

    other, _ = assessment_with_evidence("Autre", datetime(2026, 9, 1, tzinfo=timezone.utc), 0.5)
    s0 = db.query(StudentCompetencyState).one()
    ref = (s0.mastery, s0.stability, s0.confidence)        # état issu de l'autre sujet seul
    first, first_copy = assessment_with_evidence("Angles", datetime(2026, 10, 15, tzinfo=timezone.utc), 1.0)
    db.commit()
    assert db.query(CompetencyEvidence).count() == 2

    out = data_admin.purge_correction_tracking(db, first)
    db.commit()

    assert out["evidence"] == 1 and out["levels"] == 1 and out["evidence_replayed"] == 1
    assert db.query(CompetencyEvidence).count() == 1                     # celle de l'autre sujet
    assert db.query(StudentLevel).filter_by(assessment_id=first.id).count() == 0
    assert db.query(StudentLevel).filter_by(assessment_id=other.id).count() == 1
    assert db.get(Copy, first_copy.id).appreciation_json is None
    # l'état = exactement celui produit par la SEULE preuve restante, rejouée
    state = db.query(StudentCompetencyState).one()
    assert (state.mastery, state.stability, state.confidence) == pytest.approx(ref)
    assert db.query(CompetencyStateHistory).count() == 1
    # sans autre sujet : plus aucune donnée de suivi pour l'élève
    data_admin.purge_correction_tracking(db, other)
    db.commit()
    assert db.query(StudentCompetencyState).count() == 0
    assert db.query(CompetencyStateHistory).count() == 0
    assert data_admin.find_orphans(db) == []


def test_deleting_last_batch_removes_scan_page_images(tmp_path, monkeypatch):
    """Les images de pages par position de scan (source-{i}.png) survivaient à
    la correction supprimée : ce sont des scans de copies d'élèves."""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db = _plain_db()
    cls = SchoolClass(name="6e3", grade_level="6e"); db.add(cls); db.flush()
    a = Assessment(class_id=cls.id, type="control", title="Angles", status="finalized")
    db.add(a); db.flush()
    batch = ScanBatch(assessment_id=a.id); db.add(batch); db.commit()
    derived = tmp_path / "assessments" / a.id / "scans" / "derived"
    derived.mkdir(parents=True)
    (derived / "source-0.png").write_bytes(b"png")

    data_admin.delete_scan_batch(db, batch)
    db.commit()
    assert not derived.exists()
    assert db.get(Assessment, a.id).status == "printed"


def _batch_with_files(tmp_path):
    db = _plain_db()
    cls = SchoolClass(name="6e3", grade_level="6e"); db.add(cls); db.flush()
    a = Assessment(class_id=cls.id, type="control", title="Les opérations", status="printed")
    db.add(a); db.flush()
    batch = ScanBatch(assessment_id=a.id); db.add(batch); db.flush()
    source = tmp_path / "assessments" / a.id / "scans" / "original" / f"{batch.id}.pdf"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"%PDF")
    fo = FileObject(owner_type="scan_batch", owner_id=batch.id, storage_path=str(source))
    db.add(fo); db.flush()
    batch.source_file_id = fo.id
    derived = tmp_path / "assessments" / a.id / "scans" / "derived"
    derived.mkdir(parents=True)
    (derived / "page-p1.png").write_bytes(b"png")
    db.add(ScannedPage(batch_id=batch.id, source_index=0, page_id="p1", status="registered"))
    db.add(ResponseZone(id="z1", page_id="p1", item_id="i1", type="num_line",
                        x_pt=0, y_pt=0, w_pt=1, h_pt=1))
    db.commit()
    return db, batch, source, derived


def test_deleting_a_batch_read_by_the_ocr_cascade_removes_its_ocr_rows(tmp_path, monkeypatch):
    """`ocr_crops` pointe vers le lot : oubliées, ces lignes faisaient échouer
    l'effacement de toute correction passée par la lecture multicouche (500)."""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db, batch, source, derived = _batch_with_files(tmp_path)
    crop_png = tmp_path / "ocr" / "c1.png"
    crop_png.parent.mkdir()
    crop_png.write_bytes(b"png")
    db.add(OcrCrop(id="c1", batch_id=batch.id, zone_id="z1", image_path="ocr/c1.png"))
    db.add(OcrJob(crop_id="c1", engine="trocr"))
    db.add(OcrEngineRead(crop_id="c1", engine="trocr"))
    db.add(OcrDecision(crop_id="c1", zone_id="z1", batch_id=batch.id))
    db.add(OcrDecision(crop_id=None, zone_id="z1", batch_id=batch.id))
    db.commit()

    data_admin.delete_scan_batch(db, batch)
    db.commit()
    for model in (OcrCrop, OcrJob, OcrEngineRead, OcrDecision):
        assert db.query(model).count() == 0, model.__name__
    assert not crop_png.exists()
    assert not source.exists() and not derived.exists()


def test_a_failed_batch_deletion_keeps_the_scan_files(tmp_path, monkeypatch):
    """Les fichiers ne partent qu'une fois la base validée : le 03/12, quatre
    effacements en erreur 500 avaient détruit le PDF et les images d'un lot resté
    intact en base."""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db, batch, source, derived = _batch_with_files(tmp_path)

    data_admin.delete_scan_batch(db, batch)
    db.rollback()
    assert source.exists() and (derived / "page-p1.png").exists()

    data_admin.delete_scan_batch(db, db.get(ScanBatch, batch.id))
    db.commit()
    assert not source.exists() and not derived.exists()
