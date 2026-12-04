"""Tests : entrée des scans dans la pipeline — RÈGLE « un sujet = une
correction = un seul ScanBatch ». Couvre le bug du bac à sable (plusieurs
fichiers/images d'un même sujet créaient autant de corrections)."""
import hashlib
import hmac
import io
import sys
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import models as _models  # noqa: F401 (enregistre les tables sur Base)
from app.db import Base
from app.config import settings
from app.models import (Assessment, Copy, DocumentPage, FileObject, ScanBatch,
                        ScannedPage, SchoolClass, Student)
from app.services import pdfgen, sandbox, scan_intake, worker_cv
from app.services.security import is_code_payload, sign_page


@pytest.fixture
def mock_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _seed(db):
    cls = SchoolClass(name="5A", grade_level="5e")
    db.add(cls)
    db.flush()
    stu = Student(class_id=cls.id, name="Alex Martin", llm_pseudonym="p1")
    db.add(stu)
    db.flush()
    a = Assessment(class_id=cls.id, title="Contrôle 1")
    db.add(a)
    db.flush()
    pages = {}
    for tag in (1, 2):
        copy = Copy(assessment_id=a.id, student_id=stu.id)
        db.add(copy)
        db.flush()
        page = DocumentPage(copy_id=copy.id, page_no=1)
        db.add(page)
        db.flush()
        pages[tag] = page.id
    db.commit()
    return a, pages


def _img(tag: int) -> np.ndarray:
    """Petite image dont le page_id est encodé dans le pixel [0,0,0]."""
    im = np.zeros((8, 8, 3), np.uint8)
    im[0, 0, 0] = tag
    return im


def _patch_classify(monkeypatch, db, pages):
    tag_to_page = {tag: pid for tag, pid in pages.items()}

    def fake_classify(_db, img):
        # (page_id, assessment_id, image recalée) — ici l'image sert de « recalée »
        pid = tag_to_page.get(int(img[0, 0, 0]))
        return (pid, scan_intake.page_assessment(_db, pid), img) if pid else (None, None, None)

    monkeypatch.setattr(scan_intake, "classify_page", fake_classify)


def _marked_pdf(payload: str) -> bytes:
    """Une vraie page Kiro & Nina, telle qu'elle arrive dans « Déposer en vrac ».
    Le test passe ensuite par raster_pdf + vision, sans simuler le code."""
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(pdfgen.PAGE_W, pdfgen.PAGE_H))
    # un code à 20 chiffres -> mise en page actuelle (DataMatrix) ; un ancien payload
    # (MP1 / M2) -> marqueurs des copies déjà imprimées (QR de 24 mm)
    if is_code_payload(payload):
        pdfgen._draw_markers(c, payload)
        pdfgen._draw_header(c, "MARTIN Alex", "5A", "Contrôle 1", "control", "10/08/2026")
    else:                      # le nouvel en-tête déborderait sur l'ancien QR : marqueurs seuls
        pdfgen._draw_markers_v1(c, payload)
    c.showPage()
    c.save()
    return buf.getvalue()


@pytest.mark.parametrize("qr_version", ["code_dm", "legacy_mp1"])
def test_bulk_upload_recognizes_signed_pages_end_to_end(
        mock_db, tmp_path, monkeypatch, qr_version):
    """Génération -> PDF -> raster -> QR OpenCV -> HMAC -> DocumentPage ->
    regroupement du dépôt en vrac. Couvre le DataMatrix actuel et les copies MP1 déjà imprimées (QR)."""
    db = mock_db
    assessment, pages = _seed(db)
    page_id = pages[1]
    if qr_version == "code_dm":
        payload = sign_page(page_id)
    else:
        sig = hmac.new(settings.hmac_key.encode(), page_id.encode(), hashlib.sha256).hexdigest()[:16]
        payload = f"MP1|{page_id}|{sig}"
    page = db.get(DocumentPage, page_id)
    page.qr_payload = payload
    page.hmac_version = "3" if qr_version == "code_dm" else "1"
    db.commit()

    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    pdf_bytes = _marked_pdf(payload)
    source = tmp_path / f"{qr_version}.pdf"
    source.write_bytes(pdf_bytes)
    image = worker_cv.raster_pdf(str(source))[0]

    # Dépôt ciblé/non ciblé : le pré-contrôle retrouve bien le sujet.
    assert scan_intake.detect_assessment(db, [image]) == assessment.id
    identified, aid, warped = scan_intake.classify_page(db, image)
    assert identified == page_id and aid == assessment.id and warped is not None

    # Parcours exact du bouton « Déposer en vrac ».
    out = sandbox.ingest_files(
        db, [(f"{qr_version}.pdf", ".pdf", pdf_bytes)], "teacher")
    assert len(out["batch_ids"]) == 1
    assert out["results"][0]["pages_added"] == 1
    assert out["results"][0]["blocked_pages"] == 0

    # Le PDF canonique réencodé pour la pipeline doit encore être reconnaissable
    # au second passage CV, pas seulement au dépôt initial.
    batch = db.get(ScanBatch, out["batch_ids"][0])
    stored = db.get(FileObject, batch.source_file_id)
    reloaded = worker_cv.raster_pdf(stored.storage_path)[0]
    assert worker_cv.analyze_page(reloaded).page_id == page_id


def test_two_uploads_same_assessment_reuse_single_batch(mock_db, tmp_path, monkeypatch):
    db = mock_db
    a, pages = _seed(db)
    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    _patch_classify(monkeypatch, db, pages)

    # deux dépôts distincts (deux photos, deux pages) du MÊME sujet
    r1 = scan_intake.attach_scan(db, a.id, [_img(1)], "u")
    r2 = scan_intake.attach_scan(db, a.id, [_img(2)], "u")
    db.commit()

    batches = db.query(ScanBatch).filter_by(assessment_id=a.id).all()
    assert len(batches) == 1, "un sujet ne doit avoir qu'une seule correction"
    assert r1["batch_id"] == r2["batch_id"]
    assert r1["pages_added"] == 1 and r2["pages_added"] == 1

    # le PDF accumulé contient bien les DEUX pages
    from pypdf import PdfReader
    src = db.get(ScanBatch, r1["batch_id"]).source_file_id
    from app.models import FileObject
    fo = db.get(FileObject, src)
    assert len(PdfReader(fo.storage_path).pages) == 2


def test_sandbox_multiple_files_same_subject_one_batch(mock_db, tmp_path, monkeypatch):
    db = mock_db
    a, pages = _seed(db)
    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    _patch_classify(monkeypatch, db, pages)

    # Deux fichiers déposés en une fois, mais la MÊME page dans les deux. Une
    # seule correction est calculée, mais les DEUX positions physiques restent
    # dans le flux pour ne jamais décaler les feuilles suivantes.
    queue = [[_img(1)], [_img(1)]]
    monkeypatch.setattr(sandbox.worker_cv, "raster_any", lambda _path: queue.pop(0))

    out = sandbox.ingest_files(
        db, [("photo1.jpg", ".jpg", b"file-1"), ("photo2.jpg", ".jpg", b"file-2")], "u")

    assert len(out["batch_ids"]) == 1
    assert db.query(ScanBatch).filter_by(assessment_id=a.id).count() == 1
    assert {r["file_kind"] for r in out["results"]} == {"image"}
    added = sum(r["pages_added"] for r in out["results"])
    dups = sum(r["duplicates_rejected"] for r in out["results"])
    assert added == 2 and dups == 1


def test_targeted_scan_keeps_unidentified_page_in_exact_position(
        mock_db, tmp_path, monkeypatch):
    db = mock_db
    assessment, pages = _seed(db)
    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    _patch_classify(monkeypatch, db, pages)

    result = scan_intake.attach_scan(
        db, assessment.id, [_img(1), _img(0), _img(2)], "u")
    db.commit()

    batch = db.get(ScanBatch, result["batch_id"])
    stored = db.get(FileObject, batch.source_file_id)
    from pypdf import PdfReader
    assert result["pages_added"] == 3
    assert result["blocked_pages"] == 1
    assert len(PdfReader(stored.storage_path).pages) == 3


def test_sandbox_jpeg_sequence_keeps_unknown_file_between_known_copies(
        mock_db, tmp_path, monkeypatch):
    db = mock_db
    assessment, pages = _seed(db)
    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    _patch_classify(monkeypatch, db, pages)
    queue = [[_img(1)], [_img(0)], [_img(2)]]
    monkeypatch.setattr(sandbox.worker_cv, "raster_any", lambda _path: queue.pop(0))

    out = sandbox.ingest_files(db, [
        ("scan-1.jpg", ".jpg", b"one"),
        ("scan-2.jpg", ".jpg", b"unknown"),
        ("scan-3.jpg", ".jpg", b"three"),
    ], "u")

    assert len(out["batch_ids"]) == 1
    assert sum(r["pages_added"] for r in out["results"]) == 3
    assert sum(r["blocked_pages"] for r in out["results"]) == 1
    batch = db.get(ScanBatch, out["batch_ids"][0])
    stored = db.get(FileObject, batch.source_file_id)
    from pypdf import PdfReader
    assert len(PdfReader(stored.storage_path).pages) == 3


def test_overlay_keeps_blocked_positions_as_non_identified_pages(
        mock_db, tmp_path, monkeypatch):
    from app.services import pipeline
    from pypdf import PdfReader

    db = mock_db
    assessment, _pages = _seed(db)
    batch = ScanBatch(assessment_id=assessment.id, page_count=3)
    db.add(batch); db.flush()
    db.add_all([
        ScannedPage(batch_id=batch.id, source_index=i, status="blocked")
        for i in range(3)
    ])
    db.commit()
    monkeypatch.setattr(pipeline.settings, "data_dir", tmp_path)

    output = pipeline.build_overlays(db, batch)
    pdf = PdfReader(output)
    assert len(pdf.pages) == 3
    assert all("Non identifié" in (page.extract_text() or "") for page in pdf.pages)


def test_sandbox_same_file_reuploadable_after_correction_deleted(mock_db, tmp_path, monkeypatch):
    """Après suppression d'une correction, redéposer LE MÊME fichier doit
    repasser : on ne bloque plus sur le sha256 du fichier (qui survivait à la
    suppression), seul le page_id fait autorité — et il est remis à zéro avec la
    correction. Cf. bug « scans refusés en doublon après suppression »."""
    from app.services import data_admin

    db = mock_db
    a, pages = _seed(db)
    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    monkeypatch.setattr(data_admin.settings, "data_dir", tmp_path)
    _patch_classify(monkeypatch, db, pages)

    # 1er dépôt : la page est retenue, un batch est créé
    monkeypatch.setattr(sandbox.worker_cv, "raster_any", lambda _path: [_img(1)])
    out1 = sandbox.ingest_files(db, [("copie.jpg", ".jpg", b"same-bytes")], "u")
    assert sum(r["pages_added"] for r in out1["results"]) == 1
    batch = db.query(ScanBatch).filter_by(assessment_id=a.id).first()

    # le pipeline enregistre la page (dédup par page_id)
    from app.models import ScannedPage
    db.add(ScannedPage(batch_id=batch.id, source_index=0, page_id=pages[1], status="registered"))
    db.commit()
    assert db.query(ScannedPage).filter_by(page_id=pages[1]).count() == 1

    # redéposer le même fichier tel quel : rejeté en doublon (pages enregistrées)
    out_dup = sandbox.ingest_files(db, [("copie.jpg", ".jpg", b"same-bytes")], "u")
    assert out_dup["results"][0]["status"] == "duplicate_file"
    assert sum(r["pages_added"] for r in out_dup["results"]) == 0

    # le prof supprime la correction (erreur) puis redépose LE MÊME fichier
    data_admin.delete_scan_batch(db, batch)
    db.commit()
    assert db.query(ScannedPage).filter_by(page_id=pages[1]).count() == 0

    out2 = sandbox.ingest_files(db, [("copie.jpg", ".jpg", b"same-bytes")], "u")
    assert sum(r["pages_added"] for r in out2["results"]) == 1, \
        "le même fichier doit être accepté une fois la correction supprimée"
    assert len(out2["batch_ids"]) == 1


def test_real_pipeline_reads_pages_one_at_a_time(mock_db, tmp_path, monkeypatch):
    """Chemin RÉEL de la lecture (PDF -> raster -> QR -> recalage -> zones) sur
    un scan de plusieurs copies. La pipeline doit rastériser page par page
    (générateur) : la liste complète du scan en mémoire faisait tuer le
    conteneur API sur le NAS (2 Go) et figeait le lot sur « Lecture des copies »."""
    from reportlab.pdfgen import canvas

    from app.models import CopyItem, ResponseZone, StudentResponse
    from app.services import pipeline

    db = mock_db
    a, pages = _seed(db)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(pdfgen.PAGE_W, pdfgen.PAGE_H))
    for page_id in pages.values():
        page = db.get(DocumentPage, page_id)
        page.qr_payload = sign_page(page_id)
        page.hmac_version = "2"
        item = CopyItem(copy_id=page.copy_id, catalog_id="cat-1", sequence=1,
                        difficulty=3, response_type="manual_drawing",
                        statement="Trace la figure.", correction="figure",
                        expected_json={"type": "manual"},
                        grading_json={"comparator": "manual", "max_score": 1})
        db.add(item)
        db.flush()
        db.add(ResponseZone(page_id=page_id, item_id=item.id, type="drawing",
                            x_pt=80, y_pt=200, w_pt=200, h_pt=100, meta_json={}))
        pdfgen._draw_markers(c, page.qr_payload)
        pdfgen._draw_header(c, "MARTIN Alex", "5A", "Contrôle 1", "control", "10/08/2026")
        c.showPage()
    c.save()
    db.commit()

    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    out = sandbox.ingest_files(db, [("classe.pdf", ".pdf", buf.getvalue())], "teacher")
    batch = db.get(ScanBatch, out["batch_ids"][0])

    def _no_full_raster(_path):
        raise AssertionError("la pipeline ne doit pas rastériser tout le scan d'un coup")
    monkeypatch.setattr(worker_cv, "raster_any", _no_full_raster)
    monkeypatch.setattr(worker_cv, "raster_pdf", _no_full_raster)

    pipeline.process_batch(db, batch)
    db.refresh(batch)
    assert batch.error is None
    assert batch.page_count == 2
    assert "ocr_complete" in (batch.progress_json or {})
    assert db.query(StudentResponse).count() == 2
    derived = tmp_path / "assessments" / a.id / "scans" / "derived"
    for page_id in pages.values():
        assert (derived / f"page-{page_id}.png").exists()


def test_sandbox_keeps_pages_as_compressed_png_not_raw_arrays(mock_db, tmp_path, monkeypatch):
    """Une classe entière gardée en tableaux bruts (scan + page recalée,
    ~23 Mo/page) saturait la mémoire du NAS au dépôt : les pages sont lues une
    à une et conservées en PNG jusqu'à l'écriture du PDF du lot."""
    db = mock_db
    a, pages = _seed(db)
    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    _patch_classify(monkeypatch, db, pages)
    monkeypatch.setattr(sandbox.worker_cv, "iter_raster_any",
                        lambda _path: iter([_img(1), _img(2)]))
    captured = []
    real_append = scan_intake.append_pages

    def spy(db_, batch, aid, imgs):
        captured.extend(imgs)
        return real_append(db_, batch, aid, imgs)
    monkeypatch.setattr(sandbox.scan_intake, "append_pages", spy)
    out = sandbox.ingest_files(db, [("classe.pdf", ".pdf", b"%PDF")], "prof")
    assert out["results"][0]["pages_added"] == 2
    assert captured and all(isinstance(x, bytes) and x[:4] == b"\x89PNG" for x in captured)


def test_async_sandbox_job_reports_results_then_runs_the_pipeline(mock_db, tmp_path, monkeypatch):
    """Dépôt asynchrone : la requête répond tout de suite (job), l'ingestion
    tourne en tâche de fond et publie ses résultats — plus de 504 du proxy du
    NAS pendant l'identification d'une classe entière."""
    from app.models import Job
    from app.routers import scans as scans_router

    db = mock_db
    a, pages = _seed(db)
    monkeypatch.setattr(scan_intake.settings, "data_dir", tmp_path)
    _patch_classify(monkeypatch, db, pages)
    monkeypatch.setattr(sandbox.worker_cv, "iter_raster_any", lambda _path: iter([_img(1)]))
    monkeypatch.setattr(scans_router, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    ran = []
    monkeypatch.setattr(scans_router, "_run_pipeline", lambda bid: ran.append(bid))
    job = Job(type=scans_router.SANDBOX_JOB, status="running", payload_json={"results": []})
    db.add(job); db.commit()

    scans_router._run_sandbox_ingest(job.id, [("classe.pdf", ".pdf", b"%PDF")], "prof")
    view = scans_router.sandbox_job(job.id, db)
    assert view["status"] == "done"
    assert view["results"][0]["pages_added"] == 1
    assert ran == [db.query(ScanBatch).one().id]          # pipeline lancé après l'ingestion


def test_interrupted_sandbox_job_is_marked_failed_at_startup(mock_db):
    from app.models import Job
    from app.routers import scans as scans_router

    db = mock_db
    job = Job(type=scans_router.SANDBOX_JOB, status="running", payload_json={})
    db.add(job); db.commit()
    assert scans_router.fail_interrupted_sandbox_jobs(db) == 1
    assert scans_router.sandbox_job(job.id, db)["status"] == "failed"


def test_native_qr_crop_survives_cubic_resampling_failure(tmp_path, monkeypatch):
    # Matrice réelle observée lors d'un échec intermittent du parcours IMAP.
    # Le HMAC est isolé pour rendre ce motif indépendant des clés du test.
    payload = 'M2:MRDMNRLELJFIXC7OKVUQJGGJDY:EZTMSD3ZH2QBE'
    monkeypatch.setattr(worker_cv, 'verify_page_payload', lambda text: 'known-page' if text == payload else None)
    # Tester le repli, indépendamment du détecteur multi-QR aléatoire d'OpenCV.
    monkeypatch.setattr(worker_cv, '_detect_qrcodes', lambda img: [])
    source = tmp_path / 'native-qr.pdf'
    source.write_bytes(_marked_pdf(payload))
    analysis = worker_cv.analyze_page(worker_cv.raster_pdf(str(source))[0])
    assert analysis.page_id == 'known-page'
    assert 'main_qr_missing_or_invalid' not in analysis.warnings


def test_append_refuses_to_restart_a_batch_whose_pdf_vanished(mock_db, tmp_path, monkeypatch):
    """Le PDF accumulé a disparu mais le lot a déjà des pages : repartir d'un PDF
    neuf décalerait toutes les positions enregistrées (03/12, 26 pages -> 2)."""
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    db = mock_db
    batch = ScanBatch(assessment_id="a1", source_file_id="fo1")
    db.add(batch); db.flush()
    db.add(ScannedPage(batch_id=batch.id, source_index=0, page_id="p1", status="registered"))
    db.commit()
    with pytest.raises(RuntimeError, match="introuvable"):
        scan_intake.append_pages(db, batch, "a1", [b"png"])
