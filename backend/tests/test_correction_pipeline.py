"""Test d'intégration du chemin de correction manuelle bout en bout (chemin
mock, exercice `manual_drawing` toujours mis en revue) : process_batch ->
list_reviews (barème/groupe) -> resolve set_ratio -> finalize -> overlays.

N'appelle aucun réseau : manual_drawing ne déclenche pas d'OCR, et l'absence
de progrès/compétences dues évite l'appel d'appréciation."""
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import models as _models  # noqa: F401
from app.config import settings as cfg
from app.db import Base
from app.models import (
    Assessment, Copy, CopyItem, CopyItemResult, DocumentPage, ResponseZone,
    ScanBatch, ScannedPage, SchoolClass, Student, User,
)
from app.routers import scans as scans_router
from app.services import pipeline, scan_intake


@pytest.fixture
def mock_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


def _seed_manual(db):
    cls = SchoolClass(name="5A", grade_level="5e")
    db.add(cls)
    db.flush()
    a = Assessment(class_id=cls.id, title="Contrôle", type="control", note_base=20)
    db.add(a)
    db.flush()
    for i in range(2):
        stu = Student(class_id=cls.id, name=f"E{i} X", order_index=i, llm_pseudonym=f"p{i}")
        db.add(stu)
        db.flush()
        copy = Copy(assessment_id=a.id, student_id=stu.id, status="printed")
        db.add(copy)
        db.flush()
        page = DocumentPage(copy_id=copy.id, page_no=1)
        db.add(page)
        db.flush()
        item = CopyItem(
            copy_id=copy.id, catalog_id="cat-1", sequence=1, difficulty=3,
            response_type="manual_drawing", statement="Trace la figure.",
            correction="figure correcte",
            expected_json={"type": "manual"},
            grading_json={"comparator": "manual", "max_score": 1, "bareme_points": 1.5})
        db.add(item)
        db.flush()
        db.add(ResponseZone(page_id=page.id, item_id=item.id, type="drawing",
                            x_pt=50, y_pt=50, w_pt=100, h_pt=60, meta_json={}))
    db.commit()
    return a


def test_manual_correction_end_to_end(mock_db, tmp_path, monkeypatch):
    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    user = User(email="prof@x.fr", password_hash="x", role="teacher")
    db.add(user)
    db.flush()

    # un seul batch pour le sujet, puis correction (chemin mock)
    batch = scan_intake.get_or_create_batch(db, a.id, user.id)
    db.commit()
    pipeline.process_batch(db, batch)

    # manual_drawing -> toujours une revue par copie
    reviews = scans_router.list_reviews(batch.id, None, db)
    assert len(reviews) == 2
    for r in reviews:
        assert r["bareme_points"] == 1.5
        assert r["group_key"].startswith("cat-1|")
        assert r["group_label"] == "Ex. 1"

    # 2/3 des points via le raccourci -> earned = 2/3 × 1,5 = 1,0
    body = scans_router.ResolveIn(action="set_ratio", ratio=2 / 3)
    for r in reviews:
        scans_router.resolve_response(r["response_id"], body, db, user)

    assert scans_router.list_reviews(batch.id, None, db) == []

    result = pipeline.finalize_batch(db, batch)
    db.commit()
    assert result["results_created"] == 2

    item_results = db.query(CopyItemResult).all()
    assert len(item_results) == 2
    for ir in item_results:
        assert abs(ir.points_earned - 1.0) < 1e-6

    # overlays générés dès la finalisation (aperçus disponibles)
    overlays = tmp_path / "assessments" / a.id / "overlays"
    assert (overlays / "correction_overlay.pdf").exists()
    assert (overlays / "correction_review.pdf").exists()
    assert db.get(ScanBatch, batch.id).status == "overlay_ready"


def test_unidentified_physical_page_never_shifts_following_correction(
        mock_db, tmp_path, monkeypatch):
    """Une feuille QR illisible entre deux copies reste exactement au rang 2."""
    from pypdf import PdfReader

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    assessment = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, assessment.id, None)
    db.commit()
    pipeline.process_batch(db, batch)

    # Le mock a produit deux feuilles reconnues. On reproduit la sortie réelle
    # ADF : élève 1, feuille illisible, élève 2.
    recognized = (db.query(ScannedPage).filter_by(batch_id=batch.id)
                  .order_by(ScannedPage.source_index).all())
    recognized[1].source_index = 2
    db.add(ScannedPage(batch_id=batch.id, source_index=1, status="blocked"))
    for review in scans_router.list_reviews(batch.id, None, db):
        scans_router.resolve_response(
            review["response_id"],
            scans_router.ResolveIn(action="set_ratio", ratio=1.0), db, None)

    pipeline.finalize_batch(db, batch)
    db.commit()

    overlay = (tmp_path / "assessments" / assessment.id / "overlays"
               / "correction_overlay.pdf")
    texts = [page.extract_text() or "" for page in PdfReader(overlay).pages]
    assert len(texts) == 3
    assert "Correction — E0 X" in texts[0]
    assert "Non identifié" in texts[1]
    assert "Correction — E1 X" in texts[2]

    # La file annoncée au professeur nomme l'élève réellement imprimé, page à page.
    from app.services.overlay_queue import overlay_sides
    names = [side["student"] for side in overlay_sides(db, batch, len(texts))]
    assert names == ["E0 X", "Non identifié", "E1 X"]
    assert all(name in text for name, text in zip(names, texts))


def test_review_all_and_response_resolve(mock_db, tmp_path, monkeypatch):
    """Voie « corriger manuellement » toujours accessible : scope=all expose
    TOUTES les réponses scannées (pas seulement les signalées) et la correction
    passe par response_id."""
    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    user = User(email="p2@x.fr", password_hash="x", role="teacher")
    db.add(user)
    db.flush()
    batch = scan_intake.get_or_create_batch(db, a.id, user.id)
    db.commit()
    pipeline.process_batch(db, batch)

    all_items = scans_router.list_items(batch.id, "all", db)
    assert len(all_items) == 2
    assert all(it["response_id"] for it in all_items)
    assert all(it["flagged"] for it in all_items)  # manual_drawing → signalé
    assert len(scans_router.list_items(batch.id, "flagged", db)) == 2

    # correction d'une réponse par son id (voie « toutes les réponses »)
    body = scans_router.ResolveIn(action="set_ratio", ratio=1.0)
    scans_router.resolve_response(all_items[0]["response_id"], body, db, user)

    # la revue signalée correspondante est close ; scope=all la montre toujours,
    # désormais corrigée par le professeur à plein barème (1,5)
    assert len(scans_router.list_items(batch.id, "flagged", db)) == 1
    again = {it["response_id"]: it for it in scans_router.list_items(batch.id, "all", db)}
    fixed = again[all_items[0]["response_id"]]
    assert fixed["decision_source"] == "teacher"
    assert fixed["full_credit"] is True
    assert abs(fixed["current_points"] - 1.5) < 1e-6


def test_retry_clears_error_and_reschedules(mock_db, tmp_path, monkeypatch):
    """Bouton de déblocage : retry efface l'erreur et replanifie le pipeline."""
    from fastapi import BackgroundTasks

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    batch.error = "Fichier scan introuvable"
    db.commit()

    tasks = BackgroundTasks()
    r = scans_router.retry_batch(batch.id, tasks, db)
    assert r["ok"] is True
    assert db.get(ScanBatch, batch.id).error is None
    assert len(tasks.tasks) == 1  # pipeline replanifié en tâche de fond
    # pas encore finalisé → on relance tout le pipeline (OCR compris)
    assert tasks.tasks[0].func is scans_router._run_pipeline


def test_retry_while_running_does_not_start_a_second_pipeline(mock_db, tmp_path, monkeypatch):
    """Double clic sur « Relancer » : une 2e lecture du même scan en parallèle
    doublait la mémoire sur le NAS. Le doublon n'est pas planifié, et une demande
    arrivée pendant la lecture attend qu'elle soit finie."""
    from fastapi import BackgroundTasks

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    db.commit()

    calls = []
    monkeypatch.setattr(scans_router, "process_batch", lambda _db, b: calls.append(b.id))
    monkeypatch.setattr(scans_router, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    scans_router._RUNNING.add(batch.id)       # une lecture tourne déjà
    tasks = BackgroundTasks()
    r = scans_router.retry_batch(batch.id, tasks, db)
    assert r["already_running"] is True and tasks.tasks == []
    scans_router._run_pipeline(batch.id)       # demande pendant la lecture : pas en parallèle
    scans_router._run_pipeline(batch.id)
    assert calls == []
    scans_router._release(batch.id)            # lot libéré : rejouée une seule fois
    assert calls == [batch.id] and not scans_router._is_running(batch.id)
    scans_router._run_pipeline(batch.id)       # lot libre : exécutée
    assert calls == [batch.id, batch.id]


def test_finalize_surfaces_overlay_error(mock_db, tmp_path, monkeypatch):
    """Un échec de génération des copies corrigées n'est plus avalé en silence :
    il est remonté sur batch.error (et dans le résultat), pour que l'UI affiche
    « bloqué » avec un bouton de relance au lieu d'un « prêt » sans PDF."""
    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    db.commit()
    pipeline.process_batch(db, batch)
    body = scans_router.ResolveIn(action="set_ratio", ratio=1.0)
    for it in scans_router.list_items(batch.id, "all", db):
        scans_router.resolve_response(it["response_id"], body, db, None)

    def _boom(_db, _batch):
        raise RuntimeError("rendu KO")

    monkeypatch.setattr(pipeline, "build_overlays", _boom)
    result = pipeline.finalize_batch(db, batch)
    db.commit()

    assert result["results_created"] == 2      # notes bien consolidées malgré tout
    assert "rendu KO" in (result["overlay_error"] or "")
    b = db.get(ScanBatch, batch.id)
    assert b.error and "rendu KO" in b.error
    assert b.status == "finalized"             # pas overlay_ready : bloc visible


def test_finalize_survives_db_error_during_overlay(mock_db, tmp_path, monkeypatch):
    """Régression du 500 « Valider la correction » : quand la génération des
    copies corrigées échoue sur une ÉCRITURE en base (contrainte / type — cf.
    piège SQLite/Postgres), la transaction est AVORTÉE. Sans rollback, le
    db.commit() de repli re-lève (PendingRollbackError) et l'endpoint renvoie un
    500 au lieu de dégrader — c'est ce que voyait le professeur. finalize_batch
    doit rattraper proprement : lot finalisé, erreur lisible sur batch.error, la
    finalisation (résultats) préservée."""
    from app.models import ManualReview as _MR

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    db.commit()
    pipeline.process_batch(db, batch)
    body = scans_router.ResolveIn(action="set_ratio", ratio=1.0)
    for it in scans_router.list_items(batch.id, "all", db):
        scans_router.resolve_response(it["response_id"], body, db, None)

    def _boom_db(_db, _batch):
        # échec au MILIEU d'une écriture : NOT NULL violé -> transaction avortée
        _db.add(_MR(decision_id=None, category="x"))
        _db.flush()

    monkeypatch.setattr(pipeline, "build_overlays", _boom_db)
    # ne doit PAS lever (avant le fix : PendingRollbackError -> 500)
    result = pipeline.finalize_batch(db, batch)
    db.commit()

    assert result["results_created"] == 2                 # notes préservées
    assert result["overlay_error"]                        # échec remonté, pas avalé
    b = db.get(ScanBatch, batch.id)
    assert b.error and "Copies corrigées non générées" in b.error
    assert b.status == "finalized"
    # le repli n'a PAS laissé traîner l'objet invalide qui a fait échouer le rendu
    assert db.query(_MR).filter(_MR.decision_id.is_(None)).count() == 0


def test_retry_after_overlay_error_rebuilds_only_overlays(mock_db, tmp_path, monkeypatch):
    """Relance d'un lot finalisé dont seuls les overlays ont échoué : retry ne
    refait PAS l'OCR, il régénère uniquement les copies corrigées."""
    from fastapi import BackgroundTasks

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    batch.status = "finalized"
    batch.progress_json = {"finalized": {"done": True}}
    batch.error = "Copies corrigées non générées : rendu KO"
    db.commit()

    tasks = BackgroundTasks()
    r = scans_router.retry_batch(batch.id, tasks, db)
    assert r["ok"] is True
    assert db.get(ScanBatch, batch.id).error is None
    assert tasks.tasks[0].func is scans_router._run_build_overlays


def test_scan_config_flags_missing_keys(mock_db):
    """Sans clé Mathpix configurée, la correction se déclare indisponible (l'UI
    bloque le dépôt et affiche la bannière) ; sans clé DeepSeek, elle prévient
    que les réponses rédigées resteront à corriger à la main."""
    db = mock_db
    assert scans_router.scan_config(db) == {"mathpix_configured": False,
                                            "correction_llm_configured": False}


def _seed_structured_item(db, *, response_type, expected, grading_json, meta_json):
    """Petit contrat de copie réel pour tester le câblage zone -> item -> barème."""
    cls = SchoolClass(name="4C", grade_level="4e"); db.add(cls); db.flush()
    assessment = Assessment(class_id=cls.id, title="Audit", type="control", note_base=20)
    db.add(assessment); db.flush()
    student = Student(class_id=cls.id, name="A B", llm_pseudonym="audit")
    db.add(student); db.flush()
    copy = Copy(assessment_id=assessment.id, student_id=student.id, status="printed")
    db.add(copy); db.flush()
    page = DocumentPage(copy_id=copy.id, page_no=1); db.add(page); db.flush()
    item = CopyItem(copy_id=copy.id, catalog_id="cat-1", sequence=1, difficulty=3,
                    response_type=response_type, statement="Réponds.", correction="Corr.",
                    expected_json=expected, grading_json=grading_json)
    db.add(item); db.flush()
    zone = ResponseZone(page_id=page.id, item_id=item.id, type=response_type,
                        x_pt=50, y_pt=50, w_pt=100, h_pt=30, meta_json=meta_json)
    db.add(zone); db.flush()
    return assessment, student, item, zone


def test_low_mathpix_confidence_never_grades_a_table_automatically(mock_db):
    """Régression centrale : les tableaux forçaient confiance=1 après lecture,
    même quand Mathpix annonçait 40 %. La réponse lue reste visible mais la note
    attend obligatoirement le professeur."""
    from app.models import GradingDecision, ManualReview, StudentResponse

    cells = [[{"type": "integer", "value": 5}, {"type": "integer", "value": 8}]]
    _a, student, item, zone = _seed_structured_item(
        mock_db, response_type="table_fill",
        expected={"type": "table", "cells": cells},
        grading_json={"comparator": "table_cells", "max_score": 2,
                      "bareme_points": 1.5, "cells": cells},
        meta_json={"cells": [[{}, {}]]})

    created = pipeline._decide_and_store(
        mock_db, item=item, zone=zone, student=student, ocr_text="", conf=0.89,
        selected=None, corr_id="audit", cell_texts=["5", "8"])
    mock_db.flush()

    assert created is True
    response = mock_db.query(StudentResponse).one()
    decision = mock_db.query(GradingDecision).filter_by(response_id=response.id).one()
    assert decision.status == "review_pending"
    assert decision.reason_code == "ocr_low_confidence"
    assert decision.confidence == pytest.approx(0.89)
    assert mock_db.query(ManualReview).count() == 1


def test_ocriser_rewrites_student_answer_before_any_grading(mock_db):
    """Le nouveau palier ne consulte pas le corrigé avant la reprise OCR ; une
    fois la transcription élève validée, la correction peut démarrer sans
    rouvrir la même alerte de confiance."""
    from app.models import GradingDecision, ManualReview, OcrAttempt

    cells = [[{"type": "integer", "value": 5}]]
    assessment, student, item, zone = _seed_structured_item(
        mock_db, response_type="table_fill",
        expected={"type": "table", "cells": cells},
        grading_json={"comparator": "table_cells", "max_score": 1,
                      "bareme_points": 1, "cells": cells},
        meta_json={"cells": [[{}]]})
    mock_db.add(OcrAttempt(zone_id=zone.id, provider="mathpix",
                           raw_json={"cells": ["S"], "cell_latex": ["S"],
                                     "cell_confidences": [0.42]}, confidence=0.42))
    deferred = pipeline._decide_and_store(
        mock_db, item=item, zone=zone, student=student, ocr_text="", conf=0.42,
        selected=None, corr_id="ocriser", cell_texts=["S"], defer_grading=True)
    batch = ScanBatch(assessment_id=assessment.id, status="ocr_review_pending")
    mock_db.add(batch); mock_db.commit()

    assert deferred is True
    assert mock_db.query(GradingDecision).count() == 0
    queue = scans_router.list_ocr_items(batch.id, mock_db)
    assert len(queue) == 1
    assert queue[0]["cells"][0]["ocr_text"] == "S"

    body = scans_router.OcrReadingIn(text="5", latex="5", cell_index=0)
    result = scans_router.update_ocr_reading(queue[0]["response_id"], body, mock_db, None)
    assert result["remaining"] == 0
    assert pipeline.pending_ocr_responses(mock_db, assessment.id) == []

    pipeline.grade_stored_responses(mock_db, batch)
    decision = mock_db.query(GradingDecision).one()
    assert decision.status == "auto"
    assert decision.score == 1
    assert mock_db.query(ManualReview).count() == 0


@pytest.mark.parametrize(("expected_pairs", "score", "reason"), [
    ([[0, 0], [0, 1], [1, 1]], 3.0, "matching_match"),
    ([[0, 0], [1, 1]], 1.5, "matching_overlinked"),
])
def test_ocriser_grades_validated_matching_with_shared_points(mock_db, expected_pairs, score, reason):
    from app.models import GradingDecision, ManualReview, OcrAttempt

    assessment, student, item, zone = _seed_structured_item(
        mock_db, response_type="matching",
        expected={"type": "matching", "pairs": expected_pairs},
        grading_json={"comparator": "matching", "max_score": len(expected_pairs),
                      "left": ["A", "B"], "right": ["C", "D"]},
        meta_json={})
    initial_pairs = [[0, 0], [0, 1]]
    mock_db.add(OcrAttempt(zone_id=zone.id, provider="cv_local",
                           raw_json={"pairs": initial_pairs}, confidence=0.5))
    pipeline._decide_and_store(
        mock_db, item=item, zone=zone, student=student, ocr_text="", conf=0.5,
        selected=None, corr_id="ocriser", selected_pairs=initial_pairs, defer_grading=True)
    batch = ScanBatch(assessment_id=assessment.id, status="ocr_review_pending")
    mock_db.add(batch)
    mock_db.commit()

    [row] = scans_router.list_ocr_items(batch.id, mock_db)
    assert row["selected_pairs"] == initial_pairs
    corrected_pairs = [[0, 0], [0, 1], [1, 1]]
    body = scans_router.OcrReadingIn(selected_pairs=corrected_pairs)
    assert scans_router.update_ocr_reading(row["response_id"], body, mock_db, None)["remaining"] == 0
    [saved] = scans_router.list_ocr_items(batch.id, mock_db)
    assert saved["selected_pairs"] == corrected_pairs

    pipeline.grade_stored_responses(mock_db, batch)
    decision = mock_db.query(GradingDecision).one()
    assert decision.status == "auto"
    assert decision.score == score
    assert decision.reason_code == reason
    assert mock_db.query(ManualReview).count() == 0


def test_ocriser_unreadable_written_answer_counts_as_wrong_and_present(mock_db, tmp_path, monkeypatch):
    from app.models import CopyResult, GradingDecision, ManualReview, OcrAttempt

    monkeypatch.setattr(cfg, "data_dir", tmp_path)

    assessment, student, item, zone = _seed_structured_item(
        mock_db, response_type="short_text",
        expected={"type": "integer", "value": 5},
        grading_json={"comparator": "numeric", "max_score": 2},
        meta_json={})
    mock_db.get(Copy, item.copy_id).status = "read"
    mock_db.add(OcrAttempt(zone_id=zone.id, provider="mathpix", text="5", confidence=0.4))
    pipeline._decide_and_store(
        mock_db, item=item, zone=zone, student=student, ocr_text="5", conf=0.4,
        selected=None, corr_id="ocriser", defer_grading=True)
    batch = ScanBatch(assessment_id=assessment.id, status="ocr_review_pending")
    mock_db.add(batch)
    mock_db.commit()

    [row] = scans_router.list_ocr_items(batch.id, mock_db)
    body = scans_router.OcrReadingIn(unreadable=True)
    assert scans_router.update_ocr_reading(row["response_id"], body, mock_db, None)["remaining"] == 0
    [saved] = scans_router.list_ocr_items(batch.id, mock_db)
    assert saved["ocr_unreadable"] == ["zone"]
    assert saved["ocr_text"] == ""
    assert mock_db.query(GradingDecision).count() == 0

    pipeline.grade_stored_responses(mock_db, batch)
    decision = mock_db.query(GradingDecision).one()
    assert (decision.score, decision.max_score) == (0, 2)
    assert decision.status == "validated"
    assert decision.reason_code == "teacher_ocr_unreadable"
    assert mock_db.get(Copy, item.copy_id).status == "finalized"
    result = mock_db.query(CopyResult).filter_by(copy_id=item.copy_id).one()
    assert result.points_earned == 0 and result.points_total > 0
    assert mock_db.query(ManualReview).count() == 0


def test_ocriser_unreadable_table_cell_can_be_replaced_and_other_cells_keep_credit(mock_db):
    from app.models import GradingDecision, ManualReview, OcrAttempt

    cells = [[{"type": "integer", "value": 5}, {"type": "text", "value": "A", "input": "single_choice"},
              {"type": "integer", "value": 8}]]
    assessment, student, item, zone = _seed_structured_item(
        mock_db, response_type="table_fill",
        expected={"type": "table", "cells": cells},
        grading_json={"comparator": "table_cells", "max_score": 3, "cells": cells},
        meta_json={"cells": [[{}, {}, {}]]})
    mock_db.add(OcrAttempt(zone_id=zone.id, provider="mathpix", confidence=0.4,
                           raw_json={"cells": ["5", "?", "8"], "cell_confidences": [0.4, 0.4, 1.0]}))
    pipeline._decide_and_store(
        mock_db, item=item, zone=zone, student=student, ocr_text="", conf=0.4,
        selected=None, corr_id="ocriser", cell_texts=["5", "?", "8"], defer_grading=True)
    batch = ScanBatch(assessment_id=assessment.id, status="ocr_review_pending")
    mock_db.add(batch)
    mock_db.commit()

    [row] = scans_router.list_ocr_items(batch.id, mock_db)
    resp_id = row["response_id"]
    for index, remaining in [(0, 1), (1, 0)]:
        body = scans_router.OcrReadingIn(unreadable=True, cell_index=index)
        assert scans_router.update_ocr_reading(resp_id, body, mock_db, None)["remaining"] == remaining
    scans_router.update_ocr_reading(resp_id, scans_router.OcrReadingIn(text="5", cell_index=0), mock_db, None)
    [saved] = scans_router.list_ocr_items(batch.id, mock_db)
    assert saved["ocr_unreadable"] == [1]
    assert [cell["ocr_text"] for cell in saved["cells"]] == ["5", "", "8"]

    pipeline.grade_stored_responses(mock_db, batch)
    decision = mock_db.query(GradingDecision).one()
    assert (decision.score, decision.max_score) == (2, 3)
    assert decision.status == "auto"
    assert mock_db.query(ManualReview).count() == 0


def test_ocr_confidence_threshold_is_persisted(mock_db):
    from app.routers.misc import SettingIn, get_system_settings, set_system_setting
    from app.services.runtime_settings import (
        llm_confidence_threshold, ocr_confidence_threshold,
    )

    user = User(email="threshold@x.fr", password_hash="x", role="teacher")
    mock_db.add(user); mock_db.flush()
    set_system_setting(
        SettingIn(key="ocr_confidence_threshold", value={"value": 0.95}),
        mock_db, user)
    set_system_setting(
        SettingIn(key="llm_confidence_threshold", value={"value": 0.93}),
        mock_db, user)

    assert get_system_settings(mock_db)["ocr_confidence_threshold"] == {"value": 0.95}
    assert ocr_confidence_threshold(mock_db) == pytest.approx(0.95)
    assert get_system_settings(mock_db)["llm_confidence_threshold"] == {"value": 0.93}
    assert llm_confidence_threshold(mock_db) == pytest.approx(0.93)


def test_mismatched_zone_contract_blocks_score_even_with_confident_cv(mock_db):
    """Une case reconnue avec certitude ne peut pas être notée si ses index ne
    correspondent pas aux choix/barème figés de l'exercice."""
    from app.models import GradingDecision

    _a, student, item, zone = _seed_structured_item(
        mock_db, response_type="qcm_single",
        expected={"type": "choice", "correct": [0]},
        grading_json={"comparator": "qcm", "max_score": 2, "bareme_points": 1,
                      "choices": ["Oui", "Non"]},
        # index 2 n'existe pas : le crop n'est pas câblé sur ce QCM
        meta_json={"boxes": [{"index": 0}, {"index": 2}]})

    created = pipeline._decide_and_store(
        mock_db, item=item, zone=zone, student=student, ocr_text="", conf=0.99,
        selected=[0], corr_id="audit")
    mock_db.flush()
    decision = mock_db.query(GradingDecision).one()
    assert created is True
    assert decision.status == "review_pending"
    assert decision.score == 0
    assert decision.reason_code == "qcm_zone_mismatch"
    assert decision.evidence_json["contract_issue"] == "qcm_zone_mismatch"


def test_finalize_reopens_legacy_low_confidence_auto_decision(mock_db):
    """Un lot traité avant le seuil à 90 % ne peut pas contourner le correctif
    grâce à l'idempotence : la finalisation audite et rouvre la réponse."""
    from app.models import GradingDecision, ManualReview, OcrAttempt, StudentResponse

    cells = [[{"type": "integer", "value": 5}]]
    assessment, _student, item, zone = _seed_structured_item(
        mock_db, response_type="table_fill",
        expected={"type": "table", "cells": cells},
        grading_json={"comparator": "table_cells", "max_score": 1,
                      "bareme_points": 1, "cells": cells},
        meta_json={"cells": [[{}]]})
    response = StudentResponse(copy_item_id=item.id, zone_id=zone.id, final_text="")
    mock_db.add(response); mock_db.flush()
    mock_db.add(OcrAttempt(zone_id=zone.id, provider="mathpix",
                           raw_json={"cells": ["5"]}, confidence=0.89))
    decision = GradingDecision(response_id=response.id, source="deterministic",
                               score=1, max_score=1, confidence=1,
                               reason_code="table_match", tier="A", status="auto")
    mock_db.add(decision)
    batch = ScanBatch(assessment_id=assessment.id, status="graded")
    mock_db.add(batch); mock_db.commit()

    with pytest.raises(ValueError, match="validation"):
        pipeline.finalize_batch(mock_db, batch)

    mock_db.refresh(decision)
    assert decision.status == "review_pending"
    assert decision.reason_code == "ocr_low_confidence"
    assert mock_db.query(ManualReview).filter_by(decision_id=decision.id).count() == 1


def test_ocr_audit_does_not_reopen_a_confident_deepseek_decision(mock_db):
    """Une fois la réponse corrigée par DeepSeek, seule sa confiance LLM pilote
    la revue ; l'ancien score Mathpix appartient à l'étape OCRiser."""
    from app.models import GradingDecision, ManualReview, OcrAttempt, StudentResponse

    assessment, _student, item, zone = _seed_structured_item(
        mock_db, response_type="short_text",
        expected={"type": "integer", "value": 5},
        grading_json={"comparator": "numeric", "max_score": 1,
                      "bareme_points": 1}, meta_json={})
    response = StudentResponse(copy_item_id=item.id, zone_id=zone.id,
                               final_text="5 après simplification")
    mock_db.add(response); mock_db.flush()
    mock_db.add(OcrAttempt(zone_id=zone.id, provider="mathpix",
                           text=response.final_text, confidence=0.75))
    decision = GradingDecision(
        response_id=response.id, source="deepseek", score=1, max_score=1,
        confidence=0.5, reason_code="ocr_low_confidence", tier="D",
        status="review_pending",
        evidence_json={"audit_previous_reason": "llm_full",
                       "llm": [{"verdict": "juste", "confidence": 1.0}]})
    mock_db.add(decision); mock_db.flush()
    mock_db.add(ManualReview(decision_id=decision.id, category="ocr_ambigu"))
    mock_db.commit()

    assert pipeline.audit_automatic_decisions(mock_db, assessment.id) == 1
    assert decision.status == "auto"
    assert mock_db.query(ManualReview).filter_by(decision_id=decision.id).count() == 0


def test_last_review_resolved_auto_finalizes_without_teacher_click(
        mock_db, tmp_path, monkeypatch):
    """Halte « Valider la correction » supprimée (02/09) : elle ne faisait que
    confirmer des notes déjà closes, sans offrir au professeur la moindre
    action réelle. Trancher la DERNIÈRE revue ouverte d'un lot enchaîne
    directement sur la finalisation (résultats consolidés) et les copies
    corrigées — aucun clic professeur supplémentaire n'est nécessaire."""
    from app.models import CopyResult

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    db.commit()
    pipeline.process_batch(db, batch)
    assert db.get(ScanBatch, batch.id).status == "review_pending"
    assert db.query(CopyResult).count() == 0          # rien consolidé tant qu'il reste à trancher

    body = scans_router.ResolveIn(action="set_ratio", ratio=1.0)
    items = scans_router.list_items(batch.id, "all", db)
    for it in items[:-1]:
        scans_router.resolve_response(it["response_id"], body, db, None)
    # avant-dernière revue tranchée : pas encore d'auto-finalisation
    assert db.get(ScanBatch, batch.id).status not in ("finalized", "overlay_ready")
    assert db.query(CopyResult).count() == 0

    scans_router.resolve_response(items[-1]["response_id"], body, db, None)

    b = db.get(ScanBatch, batch.id)
    assert b.status == "overlay_ready"
    assert b.error is None
    assert db.query(CopyResult).count() == 2          # les 2 copies, consolidées automatiquement


def test_unreadable_scan_blocks_with_clear_error(mock_db, tmp_path, monkeypatch):
    """Scan sans aucune page reconnaissable (pas de QR/repères) : le lot ne file
    PAS en silence vers un « corrigé » vide (0 réponse, overlays vides) — il se
    bloque avec un message actionnable, pour que le professeur re-scanne net."""
    import numpy as np
    from app.models import FileObject, StudentResponse
    from app.services import scan_intake

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    db.flush()

    # deux pages blanches : rastérisables, mais aucun QR ni fiduciel à trouver
    blank = np.full((400, 300, 3), 255, dtype=np.uint8)
    pdf_bytes = scan_intake.encode_pages_to_pdf([blank, blank])
    d = tmp_path / "assessments" / a.id / "scans" / "original"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{batch.id}.pdf"
    path.write_bytes(pdf_bytes)
    fo = FileObject(owner_type="scan_batch", owner_id=batch.id, storage_path=str(path))
    db.add(fo)
    db.flush()
    batch.source_file_id = fo.id
    db.commit()

    pipeline.process_batch(db, batch)

    b = db.get(ScanBatch, batch.id)
    assert b.error and "Aucune page reconnue" in b.error
    assert b.status != "graded"                       # pas de faux « corrigé »
    assert db.query(StudentResponse).count() == 0     # aucune réponse fabriquée


def _seed_table_fill(db):
    """Un table_fill scanné dont l'OCR a lu 1 case juste, 1 fausse, 1 illisible
    (encre présente mais non déchiffrée — « ? », PAS une case vide qui compterait
    faux) — typiquement mis en revue (case illisible → tier D). Sert à la
    correction CASE PAR CASE (set_cells)."""
    from app.models import GradingDecision, ManualReview, OcrAttempt, StudentResponse

    cls = SchoolClass(name="5B", grade_level="5e"); db.add(cls); db.flush()
    a = Assessment(class_id=cls.id, title="Ctrl", type="control", note_base=20)
    db.add(a); db.flush()
    stu = Student(class_id=cls.id, name="E X", llm_pseudonym="p")
    db.add(stu); db.flush()
    copy = Copy(assessment_id=a.id, student_id=stu.id, status="printed"); db.add(copy); db.flush()
    page = DocumentPage(copy_id=copy.id, page_no=1); db.add(page); db.flush()
    cells = [[{"type": "integer", "value": 5}, {"type": "integer", "value": 8}],
             [{"type": "rational", "value": [1, 2]}, {"type": "text", "value": "oui", "given": True}]]
    grading_json = {"comparator": "table_cells", "max_score": 3, "bareme_points": 1.5,
                    "cells": cells, "row_labels": ["L1", "L2"], "col_labels": ["A", "B"]}
    item = CopyItem(copy_id=copy.id, catalog_id="cat-1", sequence=1, difficulty=3,
                    response_type="table_fill", statement="Complète.", correction="corr",
                    expected_json={"type": "table", "rows": 2, "cols": 2, "cells": cells},
                    grading_json=grading_json)
    db.add(item); db.flush()
    zone = ResponseZone(page_id=page.id, item_id=item.id, type="table",
                        x_pt=50, y_pt=50, w_pt=100, h_pt=60, meta_json={})
    db.add(zone); db.flush()
    resp = StudentResponse(copy_item_id=item.id, zone_id=zone.id, final_text="")
    db.add(resp); db.flush()
    db.add(OcrAttempt(zone_id=zone.id, provider="mathpix",
                      raw_json={"cells": ["5", "9", "?"],
                                "cell_latex": ["5", "9", r"\text{?}"]},
                      confidence=0.4))
    dec = GradingDecision(response_id=resp.id, source="deterministic", score=1, max_score=3,
                          tier="D", reason_code="table_cell_unreadable", status="review_pending")
    db.add(dec); db.flush()
    db.add(ManualReview(decision_id=dec.id, category="ocr_ambigu"))
    batch = ScanBatch(assessment_id=a.id, status="review_pending"); db.add(batch); db.flush()
    db.commit()
    return a, batch, resp, grading_json


def test_cell_by_cell_correction(mock_db, tmp_path, monkeypatch):
    """Correction manuelle CASE PAR CASE d'un tableau (demande § modale) :
    - list_items expose chaque case avec sa réponse attendue LISIBLE (LaTeX), ce
      que l'OCR a lu et le verdict auto du moteur (juste/faux/illisible) ;
    - resolve set_cells recalcule le barème depuis les verdicts Juste/Faux ;
    - les marques ✓/✗ de l'overlay restent cohérentes avec la note ;
    - rouvrir montre les verdicts du professeur et la revue close."""
    from app.models import OcrAttempt
    from app.services import grading

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a, batch, resp, grading_json = _seed_table_fill(db)

    it = scans_router.list_items(batch.id, "all", db)[0]
    assert it["grade_mode"] == "cells"
    assert [c["expected_display"] for c in it["cells"]] == ["$5$", "$8$", r"$\dfrac{1}{2}$"]
    assert [c["ocr_text"] for c in it["cells"]] == ["5", "9", "?"]
    assert [c["ocr_latex"] for c in it["cells"]] == ["5", "9", r"\text{?}"]
    # crédits automatiques : juste, faux, illisible (OCR « ? »)
    assert [c["auto_credit"] for c in it["cells"]] == [1.0, 0.0, None]
    assert [c["label"] for c in it["cells"]] == ["L1 · A", "L1 · B", "L2 · A"]
    assert [c["teacher_credit"] for c in it["cells"]] == [None, None, None]

    # le prof tranche : case 1 juste, case 2 finalement juste (OCR a mal lu),
    # case 3 à DEMI-POINT (arrondi/erreur légère) → 2,5 / 3
    body = scans_router.ResolveIn(action="set_cells", cell_verdicts=[1, 1, 0.5])
    scans_router.resolve_response(resp.id, body, db, None)
    dec = scans_router._latest_decision_for_response(db, resp.id)
    assert dec.source == "teacher" and dec.score == 2.5 and dec.max_score == 3.0
    assert dec.evidence_json["cell_verdicts"] == [1.0, 1.0, 0.5]

    # marques d'overlay : les CRÉDITS explicites du prof font foi (un demi-point
    # ne peut pas s'exprimer par le texte de cellule réécrit)
    tocr = (db.query(OcrAttempt).filter_by(zone_id=resp.zone_id)
            .order_by(OcrAttempt.created_at.desc()).first())
    assert grading.cell_marks(grading_json, tocr.raw_json["cells"],
                              tocr.raw_json.get("cell_credits")) == [1.0, 1.0, 0.5]

    it2 = scans_router.list_items(batch.id, "all", db)[0]
    assert it2["decision_source"] == "teacher"
    assert abs(it2["current_points"] - 1.25) < 1e-6      # 2,5/3 × 1,5 pt
    assert [c["teacher_credit"] for c in it2["cells"]] == [1.0, 1.0, 0.5]
    # La décision professeur réécrit un essai technique pour l'overlay, mais la
    # colonne « Lecture OCR » continue de montrer ce que Mathpix avait compris.
    assert [c["ocr_text"] for c in it2["cells"]] == ["5", "9", "?"]
    assert [c["ocr_latex"] for c in it2["cells"]] == ["5", "9", r"\text{?}"]
    assert scans_router.list_items(batch.id, "flagged", db) == []


def test_reset_batch_purges_correction(mock_db, tmp_path, monkeypatch):
    """« Effacer la correction » : supprime le lot et ses réponses/décisions,
    remet les copies à « generated », sans toucher aux copies (CopyItem) ni au
    sujet — le lot disparaît, prêt pour un nouveau dépôt."""
    from app.models import Copy, StudentResponse
    from app.services.security import sign_page

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    # scan « reconnu » : pages signées → ScannedPage.page_id renseigné, ce dont
    # dépend delete_scan_batch pour retrouver zones/réponses à purger
    for page in db.query(DocumentPage).all():
        page.qr_payload = sign_page(page.id)
    db.commit()
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    db.commit()
    pipeline.process_batch(db, batch)
    assert db.query(StudentResponse).count() == 2

    r = scans_router.reset_batch(batch.id, db)
    assert r["ok"] is True
    assert db.get(ScanBatch, batch.id) is None
    assert db.query(StudentResponse).count() == 0
    assert all(c.status == "generated"
               for c in db.query(Copy).filter_by(assessment_id=a.id).all())


def test_concurrent_finalize_is_refused_without_marking_batch_blocked(
        mock_db, tmp_path, monkeypatch):
    """Les rafraîchissements de la page Corrections relançaient une 2e
    finalisation pendant la 1re (longue sur le NAS) : UniqueViolation sur
    copy_results et lot affiché « bloqué » alors que tout avait réussi."""
    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    db.commit()
    pipeline.process_batch(db, batch)
    body = scans_router.ResolveIn(action="set_ratio", ratio=1.0)
    user = User(email="p@x.fr", password_hash="x", role="teacher")
    db.add(user)
    db.commit()

    pipeline._FINALIZING.add(batch.id)          # finalisation en cours ailleurs
    try:
        for r in scans_router.list_reviews(batch.id, None, db):
            scans_router.resolve_response(r["response_id"], body, db, user)
        view = scans_router._batch_view(db, db.get(ScanBatch, batch.id))
        assert view["error"] is None
        with pytest.raises(pipeline.FinalizeInProgress):
            pipeline.finalize_batch(db, batch)
    finally:
        pipeline._FINALIZING.discard(batch.id)
    assert pipeline.finalize_reviewed_batches(db) == 1          # lot libre : boucle de fond
    assert db.get(ScanBatch, batch.id).status == "overlay_ready"


def test_retry_on_finished_batch_only_clears_error(mock_db, tmp_path, monkeypatch):
    """« Relancer » sur un lot terminé (copies corrigées prêtes) avec une erreur
    résiduelle : efface l'erreur, ne relance surtout pas toute la lecture."""
    from fastapi import BackgroundTasks

    db = mock_db
    monkeypatch.setattr(cfg, "data_dir", tmp_path)
    a = _seed_manual(db)
    batch = scan_intake.get_or_create_batch(db, a.id, None)
    batch.status = "overlay_ready"
    batch.progress_json = {"finalized": {"done": True}, "overlay_ready": {"done": True}}
    batch.error = "duplicate key value violates unique constraint"
    db.commit()
    tasks = BackgroundTasks()
    scans_router.retry_batch(batch.id, tasks, db)
    assert tasks.tasks == []
    assert db.get(ScanBatch, batch.id).error is None


def test_qcm_double_check_rule_matches_the_grader():
    """Double coche sur un choix UNIQUE -> lecture à confiance nulle (OCRiser :
    le professeur désigne la case retenue) ; sur un QCM multiple, plusieurs
    coches restent une réponse ordinaire."""
    def item(rtype, correct, exclusive=None):
        g = {"exclusive": exclusive} if exclusive is not None else {}
        return CopyItem(response_type=rtype, expected_json={"type": "choice", "correct": correct},
                        grading_json=g)

    assert pipeline._qcm_exclusive(item("qcm_single", [1]))
    assert pipeline._qcm_exclusive(item("qcm_multiple", [2]))            # ancien contrat
    assert not pipeline._qcm_exclusive(item("qcm_multiple", [0, 2]))
    assert not pipeline._qcm_exclusive(item("qcm_multiple", [2], exclusive=False))
    assert not pipeline._qcm_exclusive(item("table_fill", [1]))
