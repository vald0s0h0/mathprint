"""Lots de scans, machine d'états, file de validation professeur (§6, §9.5)."""
import functools
import hashlib
import json
import math
import threading
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import settings
from ..db import SessionLocal, get_db
from ..deps import current_user
from ..models import (
    Assessment, Copy, CopyItem, DocumentPage, GradingDecision, ManualReview,
    OcrAttempt, ResponseZone, ScanBatch, ScannedPage, SchoolClass, Student,
    StudentResponse, User,
)
from ..services import grading
from ..services import providers
from ..services import appreciation_job, batch_archive, correction_job, handwritten, refine, microcorrection
from ..services import sandbox as sandbox_service
from ..services import late_copies, ocr_cascade, ocr_truth, review_log, scan_intake, scan_originals, scoring
from ..services import skeleton as skeleton_service
from ..services.file_sniff import sniff_file as _sniff_file
from ..services.pipeline import (
    FinalizeInProgress, build_overlays, effective_reading, finalize_batch,
    grade_stored_responses,
    pending_ocr_responses, pending_ocr_units, process_batch,
)
from ..services.runtime_settings import llm_confidence_threshold, ocr_confidence_threshold

router = APIRouter(prefix="/api/scans", tags=["scans"], dependencies=[Depends(current_user)])


# Message unique du blocage « pas de clé Mathpix » — la correction lit
# l'écriture manuscrite des élèves via Mathpix ; sans clé, le repli déterministe
# ne fait que RECOPIER la réponse attendue (tout paraît juste), ce qui trompe le
# professeur. On refuse donc le dépôt tant qu'aucune clé n'est configurée.
MATHPIX_REQUIRED = ("La clé Mathpix est indispensable pour corriger ces copies. "
                    "Configurez-la dans Paramètres → API avant de déposer un scan.")


@router.get("/config")
def scan_config(db: Session = Depends(get_db)):
    """Capacités de correction visibles par le professeur (bannière/boutons).

    `correction_llm_configured` : sans clé DeepSeek, les raisonnements rédigés
    et les réponses écrites longues ne sont PAS notés automatiquement (jamais de
    note simulée sur une vraie copie, cf. services.llm_grader) — ils arrivent
    dans la file de correction manuelle. Le reste du sujet est corrigé
    normalement, d'où un avertissement et non un blocage."""
    llm_provider = providers.provider_for_model(settings.correction_model)
    return {"mathpix_configured": not providers.offline(db, "mathpix"),
            "correction_llm_configured": not providers.offline(db, llm_provider)}


def _log_task_error(task: str, batch_id: str, e: Exception) -> None:
    """Trace complète d'une tâche de fond dans Paramètres → Journaux : le lot ne
    garde que le message, insuffisant pour diagnostiquer (ex. « cannot unpack
    non-iterable numpy.int32 object » sans la ligne fautive)."""
    import traceback

    from ..services import errorlog
    errorlog.record(method="TASK", path=f"scans/{task}/{batch_id}",
                    error=f"{type(e).__name__}: {e}", traceback=traceback.format_exc())


# Lots dont une tâche de fond tourne dans CE processus (API mono-processus).
# Un double clic sur « Relancer » lançait une 2e lecture du même scan en
# parallèle : mémoire doublée sur le NAS (1,75 Go) et écritures concurrentes.
_RUNNING: set[str] = set()
_RUNNING_LOCK = threading.Lock()
# Lectures demandées pendant qu'une tâche occupait le lot. La tâche en cours a pu
# dépasser la feuille concernée (double correction tranchée, nouveau dépôt) : sans
# seconde lecture, celle-ci resterait en attente sans que rien ne la lise.
_RERUN: set[str] = set()


def _is_running(batch_id: str) -> bool:
    with _RUNNING_LOCK:
        return batch_id in _RUNNING


def _release(batch_id: str) -> None:
    """Libère le lot, puis lance la lecture demandée entre-temps."""
    with _RUNNING_LOCK:
        _RUNNING.discard(batch_id)
        again = batch_id in _RERUN
        _RERUN.discard(batch_id)
    if again:
        _run_pipeline(batch_id)


def _single_flight(fn, *, replay: bool = False):
    """Une seule tâche de fond à la fois par lot. Un doublon n'est pas exécuté en
    parallèle ; avec `replay`, il est rejoué une fois le lot libéré."""
    @functools.wraps(fn)
    def wrapper(batch_id: str):
        with _RUNNING_LOCK:
            if batch_id in _RUNNING:
                if replay:
                    _RERUN.add(batch_id)
                return
            _RUNNING.add(batch_id)
        try:
            return fn(batch_id)
        finally:
            _release(batch_id)
    return wrapper


def _read_batch(batch_id: str):
    db = SessionLocal()
    try:
        batch = db.get(ScanBatch, batch_id)
        process_batch(db, batch)
    except Exception as e:
        _log_task_error("pipeline", batch_id, e)
        # rollback AVANT toute autre requête : si l'échec vient d'une écriture,
        # la transaction est avortée (Postgres) et le db.get/commit qui suit
        # re-lèverait, laissant le lot sans message d'erreur (cf. piège SQLite/PG).
        db.rollback()
        batch = db.get(ScanBatch, batch_id)
        batch.error = str(e)
        db.commit()
    finally:
        db.close()


_run_pipeline = _single_flight(_read_batch, replay=True)


def _read_batch_with_mathpix(batch_id: str):
    """Relit un lot avec Mathpix en ligne (mode `mathpix` pour CE lot seulement)."""
    db = SessionLocal()
    try:
        batch = db.get(ScanBatch, batch_id)
        process_batch(db, batch, ocr_mode_override="mathpix")
    except Exception as e:
        _log_task_error("pipeline", batch_id, e)
        db.rollback()
        batch = db.get(ScanBatch, batch_id)
        batch.error = str(e)
        db.commit()
    finally:
        db.close()


_run_pipeline_mathpix = _single_flight(_read_batch_with_mathpix, replay=False)


@_single_flight
def _run_grading(batch_id: str):
    """Partie correction seule, déclenchée après l'assistant OCRiser."""
    db = SessionLocal()
    try:
        batch = db.get(ScanBatch, batch_id)
        if batch:
            grade_stored_responses(db, batch)
            batch.error = None
            db.commit()
    except Exception as e:
        _log_task_error("grading", batch_id, e)
        db.rollback()
        batch = db.get(ScanBatch, batch_id)
        if batch:
            batch.error = f"Correction non terminée : {e}"
            db.commit()
    finally:
        db.close()


def _rebuild_overlays(batch_id: str):
    """Régénère UNIQUEMENT les copies corrigées d'un lot déjà finalisé (les
    résultats/notes sont acquis) — bouton de déblocage quand seule la génération
    des overlays a échoué, ou après « Affiner la correction ». Ne repasse pas
    par l'OCR. Un échec laisse intacts les PDF déjà générés (écriture atomique,
    cf. pipeline.build_overlays)."""
    db = SessionLocal()
    try:
        batch = db.get(ScanBatch, batch_id)
        build_overlays(db, batch)
        batch.error = None
        db.commit()
    except Exception as e:
        _log_task_error("overlays", batch_id, e)
        db.rollback()  # transaction possiblement avortée (cf. piège SQLite/PG)
        batch = db.get(ScanBatch, batch_id)
        batch.error = f"Copies corrigées non générées : {e}"
        db.commit()
    finally:
        db.close()


_run_build_overlays = _single_flight(_rebuild_overlays)


def _start_overlay_rebuild(batch_id: str) -> bool:
    """Lance la régénération des copies corrigées dans un fil dédié, en
    réservant le lot AVANT de rendre la main : un sondage d'état immédiat voit
    déjà « en cours » (une BackgroundTask ne démarre qu'après la réponse).
    False si une tâche tourne déjà sur ce lot."""
    with _RUNNING_LOCK:
        if batch_id in _RUNNING:
            return False
        _RUNNING.add(batch_id)

    def work():
        try:
            _rebuild_overlays(batch_id)
        finally:
            _release(batch_id)

    threading.Thread(target=work, name=f"overlays-{batch_id[:8]}", daemon=True).start()
    return True


def _attach_upload(db: Session, assessment_id: str | None, ext: str, content: bytes,
                   user_id: str) -> tuple[str | None, dict | None]:
    """Dépôt ciblé : sujet (QR, sauf s'il est donné) puis attache des pages au
    lot. Le fichier passe par un temporaire relu page À PAGE (worker_cv lit un
    chemin) : jamais toute la classe en mémoire. (sujet, résumé) ; (None, None)
    si aucun QR Kiro & Nina n'est reconnu."""
    from ..services import worker_cv

    tmp_dir = settings.data_dir / "scans" / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"in-{uuid.uuid4().hex}{ext}"
    tmp.write_bytes(content)
    try:
        if not assessment_id:
            assessment_id = scan_intake.detect_assessment(db, worker_cv.iter_raster_any(str(tmp)))
            if not assessment_id:
                return None, None
        if not db.get(Assessment, assessment_id):
            raise HTTPException(404, "Évaluation inconnue")
        return assessment_id, scan_intake.attach_scan(
            db, assessment_id, worker_cv.iter_raster_any(str(tmp)), user_id)
    finally:
        tmp.unlink(missing_ok=True)


@router.post("/batches")
async def create_batch(tasks: BackgroundTasks, assessment_id: str | None = None,
                       file: UploadFile | None = None,
                       db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    """Dépôt d'un scan. Le scan s'ACCUMULE dans l'unique ScanBatch du sujet
    (règle « un sujet = une correction = une ligne », cf. services.scan_intake)
    — jamais un second batch."""
    if providers.offline(db, "mathpix"):
        raise HTTPException(400, MATHPIX_REQUIRED)
    content = await file.read() if file is not None else None
    if content is None:
        raise HTTPException(422, "Déposer un scan (PDF, JPEG, PNG ou HEIC)")

    sniffed = _sniff_file(content)
    if sniffed is None:
        raise HTTPException(400, "Format non reconnu — PDF, JPEG, PNG ou HEIC uniquement")
    ext, _mime = sniffed
    scan_originals.archive(content, file.filename or f"scan{ext}")   # tel quel, 30 jours
    # rastérisation + identification = travail CV lourd et SYNCHRONE : on le sort
    # de la boucle d'événements (threadpool) pour ne pas geler l'API (la liste des
    # corrections doit rester réactive pendant le traitement du scan). Le sujet
    # est identifié par le QR signé d'une page, sauf dépôt ciblé « en attente de
    # scan » où il est déjà connu.
    try:
        assessment_id, r = await run_in_threadpool(
            _attach_upload, db, assessment_id, ext, content, user.id)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 — PDF corrompu, image illisible…
        raise HTTPException(422, f"Scan illisible : {e}")
    if r is None:
        raise HTTPException(422, "Aucun QR Kiro & Nina reconnu dans ce scan — "
                                 "vérifier qu'il s'agit bien de copies générées ici")
    batch = db.get(ScanBatch, r["batch_id"])
    if not batch.source_file_id:
        # aucune page reconnue et batch vierge : ne pas laisser un lot fantôme
        # (qui basculerait à tort sur le chemin sans-scan)
        db.delete(batch)
        db.commit()
        raise HTTPException(422, "Aucune page Kiro & Nina reconnue dans ce scan")
    db.commit()
    tasks.add_task(_run_pipeline, batch.id)
    return {"id": batch.id, "assessment_id": assessment_id,
            "pages_added": r["pages_added"],
            "duplicates_rejected": r["duplicates_rejected"],
            "blocked_pages": r["blocked_pages"],
            "late_pages": r["late_pages"], "conflicts": r["conflicts"]}


SANDBOX_JOB = "sandbox_ingest"
# Un seul dépôt traité à la fois (identification + pipeline) : deux dépôts
# simultanés doublaient la mémoire sur le NAS, et le même fichier déposé deux
# fois ajoutait ses pages deux fois au lot. Le second attend la fin du premier
# — ses pages sont alors reconnues comme déjà enregistrées (doublon).
_SANDBOX_LOCK = threading.Lock()


def _run_sandbox_ingest(job_id: str, recognized: list[tuple[str, str, bytes]],
                        user_id: str | None) -> None:
    from ..models import Job

    with _SANDBOX_LOCK:
        db = SessionLocal()
        batch_ids: list[str] = []
        try:
            out = sandbox_service.ingest_files(db, recognized, user_id)
            batch_ids = out["batch_ids"]
            job = db.get(Job, job_id)
            payload = dict(job.payload_json or {})
            payload["results"] = list(payload.get("results") or []) + out["results"]
            payload["batch_ids"] = batch_ids
            job.payload_json = payload
            job.status = "done"
            job.updated_at = datetime.now(timezone.utc)
            db.commit()
        except Exception as e:  # noqa: BLE001
            _log_task_error("sandbox", job_id, e)
            db.rollback()
            job = db.get(Job, job_id)
            if job is not None:
                job.status = "failed"
                job.error_code = str(e)[:400]
                db.commit()
            return
        finally:
            db.close()
        for batch_id in batch_ids:
            _run_pipeline(batch_id)


def fail_interrupted_sandbox_jobs(db: Session) -> int:
    """Au démarrage : un dépôt resté « running » a été interrompu (redémarrage
    de l'API) — marqué en échec plutôt que suivi indéfiniment par l'interface.
    Le fichier reçu reste dans les scans originaux (services.scan_originals)."""
    from ..models import Job

    n = 0
    for job in db.query(Job).filter_by(type=SANDBOX_JOB, status="running").all():
        job.status = "failed"
        job.error_code = "Dépôt interrompu (redémarrage du serveur) — redéposez le fichier"
        n += 1
    db.commit()
    return n


@router.post("/sandbox")
async def sandbox_upload(tasks: BackgroundTasks, files: list[UploadFile],
                         db: Session = Depends(get_db),
                         user: User = Depends(current_user)):
    """Bac à sable (§5c) : dépôt en vrac de PDFs/images mélangés. Traité page
    par page, mais REGROUPÉ GLOBALEMENT par sujet sur tout le dépôt (plusieurs
    fichiers d'un même sujet → une seule correction) ; doublons rejetés
    silencieusement. Réinjecté dans le pipeline existant sans modification.

    ASYNCHRONE : la réponse part dès la réception (job_id) et l'identification
    tourne en tâche de fond — une classe entière dépassait la minute, et le
    proxy inverse du NAS coupait la requête (504) en plein traitement. Suivi
    via GET /sandbox/jobs/{job_id}."""
    from ..models import Job

    if providers.offline(db, "mathpix"):
        raise HTTPException(400, MATHPIX_REQUIRED)
    recognized: list[tuple[str, str, bytes]] = []
    results = []
    for f in files:
        content = await f.read()
        sniffed = _sniff_file(content)
        if sniffed is None:
            results.append({"filename": f.filename, "file_kind": "unknown",
                            "status": "unrecognized", "pages_added": 0,
                            "duplicates_rejected": 0, "blocked_pages": 0, "batches_created": []})
            continue
        ext, _mime = sniffed
        recognized.append((f.filename or "scan", ext, content))
    job = Job(type=SANDBOX_JOB, created_by=user.id, status="running" if recognized else "done",
              payload_json={"results": results,
                            "files": [name for name, _e, _c in recognized]})
    db.add(job)
    db.commit()
    if recognized:
        tasks.add_task(_run_sandbox_ingest, job.id, recognized, user.id)
    return {"job_id": job.id, "status": job.status, "results": results}


@router.get("/sandbox/jobs/{job_id}")
def sandbox_job(job_id: str, db: Session = Depends(get_db)):
    from ..models import Job

    job = db.get(Job, job_id)
    if job is None or job.type != SANDBOX_JOB:
        raise HTTPException(404, "Dépôt inconnu")
    payload = job.payload_json or {}
    return {"job_id": job.id, "status": job.status,
            "results": payload.get("results") or [], "error": job.error_code}


@router.get("/batches")
def list_batches(assessment_id: str | None = None, include_archived: bool = False,
                 db: Session = Depends(get_db)):
    """Lots archivés (services.batch_archive) exclus, sauf demande explicite ou sujet
    précis (« Ouvrir la correction » d'un sujet dont le lot est rangé)."""
    q = (db.query(ScanBatch)
         .join(Assessment, ScanBatch.assessment_id == Assessment.id)
         .join(SchoolClass, Assessment.class_id == SchoolClass.id)
         .filter(SchoolClass.archived_at.is_(None))
         .order_by(ScanBatch.created_at.desc()))
    if assessment_id:
        q = q.filter(ScanBatch.assessment_id == assessment_id)
    elif not include_archived:
        q = q.filter(ScanBatch.archived_at.is_(None))
    rows = [_batch_view(db, b) for b in q.all()]
    if not assessment_id:
        rows += _awaiting_scan_rows(db)
    return rows


def _awaiting_scan_rows(db: Session) -> list[dict]:
    """Sujets générés/imprimés sans aucun lot de scan encore déposé (§5a) —
    invisibles jusqu'ici puisque Corrections ne listait que des ScanBatch."""
    scanned_ids = {a for (a,) in db.query(ScanBatch.assessment_id).distinct()}
    q = (db.query(Assessment)
         .join(SchoolClass, Assessment.class_id == SchoolClass.id)
         .filter(Assessment.status.in_(("ready", "printed")),
                 SchoolClass.archived_at.is_(None))
         .order_by(Assessment.created_at.desc()))
    out = []
    for a in q.all():
        if a.id in scanned_ids:
            continue
        cls = db.get(SchoolClass, a.class_id)
        out.append({
            "id": f"awaiting-{a.id}", "assessment_id": a.id, "status": "awaiting_scan",
            "assessment_title": a.title, "assessment_type": a.type,
            "note_base": scoring.assessment_note_base(a) or None,
            "class_name": cls.name if cls else "?", "class_id": cls.id if cls else None,
            "grade_level": cls.grade_level if cls else "", "page_count": 0,
            "error": None, "pending_reviews": 0, "pending_ocr": 0,
            "pending_llm": 0, "pending_llm_queued": 0, "absent_count": 0,
            "ocr_threshold": ocr_confidence_threshold(db), "segments": [],
            "overlay_printed": False, "overlay_distributed": False,
            "overlay_stale": False, "overlay_rebuilding": False,
            "first_wave_status": "awaiting_scan", "late_jobs": [], "conflict_count": 0,
            "created_at": str(a.created_at),
        })
    return out


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str, db: Session = Depends(get_db)):
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    return _batch_view(db, b)


def _business_steps(status: str, progress: dict | None, pending: int,
                    pending_ocr: int,
                    error: str | None,
                    overlay_printed: bool = False,
                    overlay_stale: bool = False,
                    overlay_rebuilding: bool = False,
                    late_overlay: bool = False,
                    mac_state: str | None = None) -> list[dict]:
    """Étapes MÉTIER de la correction, pour un visualiseur lisible par le
    professeur — pas les 10 phases techniques internes. La règle de couleur est
    simple et cohérente avec les actions proposées :

    - vert  = fait ;
    - bleu  = en cours (traitement automatique) ;
    - orange = À VOUS : correction manuelle requise (la SEULE vraie halte) ;
    - gris  = à venir ;
    - rouge = bloqué (une erreur), sur l'étape où ça coince.

    Le flux « coule » de gauche à droite : une fois la correction faite, la
    validation puis les copies corrigées passent au vert automatiquement — il
    n'y a jamais d'orange coincé au milieu avec du vert après."""
    done = progress or {}
    scanned = "split" in done or "uploaded" in done
    # lecture locale (Mac) en cours : les copies sont lues, c'est l'OCRisation qui travaille ;
    # en ombre, OCRiser attend les propositions du Mac (bleu, pas encore « à vous »)
    # (`mac_overdue` : orange, au professeur de décider ; voir ocr_cascade.local_progress)
    mac_overdue = mac_state == "mac_overdue"
    mac_reading = not mac_overdue and (mac_state is not None or status == "ocr_local_pending")
    read = "ocr_complete" in done or mac_reading or mac_overdue
    graded = "graded" in done
    ocr_confirmed = "ocr_confirmed" in done or graded
    finalized = "finalized" in done
    overlay = "overlay_ready" in done

    if graded and not pending:
        correct = "green"
    elif pending:
        correct = "orange"
    elif ocr_confirmed and not graded:
        correct = "blue"      # notation automatique en cours
    else:
        correct = "gray"

    steps = [
        {"phase": "scan", "label": "Scan déposé",
         "state": "green" if scanned else "blue"},
        {"phase": "read", "label": "Lecture des copies",
         "state": "green" if read else ("blue" if scanned else "gray")},
        {"phase": "ocrize", "label": "OCRisation",
         "state": "orange" if ((pending_ocr and not mac_reading) or mac_overdue) else ("green" if ocr_confirmed
                  else "blue" if (read or mac_reading) else "gray")},
        {"phase": "correct", "label": "Correction", "state": correct},
        {"phase": "validate", "label": "Validation",
         "state": "green" if finalized else ("blue" if (graded and not pending) else "gray")},
        # copies affinées après coup (services.refine) : l'overlay imprimable
        # ne reflète plus les notes tant qu'il n'est pas régénéré
        {"phase": "done",
         "label": "Overlay à régénérer" if overlay and overlay_stale else "Copies corrigées",
         "state": ("blue" if overlay_rebuilding else "orange") if overlay and overlay_stale
                  else "green" if overlay else ("blue" if finalized else "gray")},
        {"phase": "overlay_print",
         "label": ("Overlay tardif à imprimer" if late_overlay
                   else "Overlay imprimé" if overlay_printed else "Overlay à imprimer"),
         # à imprimer = action du professeur (orange), jamais « en cours » (bleu,
         # réservé au travail de la machine)
         "state": ("orange" if overlay else "gray") if late_overlay
                  else "green" if overlay_printed else ("orange" if overlay else "gray")},
    ]
    if error:
        for s in steps:
            if s["state"] != "green":
                s["state"] = "red"   # le blocage est sur la 1re étape non finie
                break
    return steps


# Vue des lots terminés (overlay prêt, rien en cours) : Corrections sonde la liste
# toutes les 4 s et le Dashboard toutes les 10 s ; un lot terminé n'a plus de raison de
# relancer ses ~10 requêtes (dont les noms d'élèves, une par feuille). La signature
# couvre tout ce qui le fait changer (affinage, overlay, vagues tardives, sujet) ; le
# délai rattrape le reste (départ d'élève, renommage de classe).
_VIEW_CACHE: dict[str, tuple[tuple, float, dict]] = {}
_VIEW_CACHE_TTL_S = 300


def _view_signature(b: ScanBatch, assessment: Assessment | None) -> tuple:
    def dump(value):
        return json.dumps(value, sort_keys=True, default=str)

    return (b.status, b.error, b.page_count, b.overlay_printed, b.overlay_distributed,
            b.overlay_wave, b.refine_rev, b.overlay_rev, dump(b.waves_json), dump(b.progress_json),
            assessment.status if assessment else None, assessment.title if assessment else None,
            assessment.type if assessment else None, assessment.duplex if assessment else None,
            dump(assessment.class_appreciation_json) if assessment else None)


def _batch_view(db: Session, b: ScanBatch) -> dict:
    """Vue d'un lot pour Corrections et le Dashboard. Lecture seule : la finalisation
    automatique d'un lot corrigé sans revue se fait dans la boucle de fond
    (pipeline.finalize_reviewed_batches)."""
    view = _cached_batch_view(db, b)
    # correction par l'IA sur cette instance : en cours, en file ou en pause (spinner)
    llm_job = correction_job.state_of(b.assessment_id)
    if not (view.get("pending_llm_queued") or view.get("pending_llm")
            or (llm_job and llm_job["state"] == "running")):
        llm_job = None
    view["llm_job"] = ({**llm_job, "engine": settings.correction_engine}
                       if llm_job and not view["error"] and view["status"] in ("graded", "review_pending")
                       else None)
    if view["llm_job"] and llm_job["state"] in ("queued", "running"):
        view["segments"] = [
            {**step, "state": "blue"} if step["phase"] == "correct" else step
            for step in view["segments"]
        ]
    view["archived"] = b.archived_at is not None
    view["archived_at"] = str(b.archived_at) if b.archived_at else None
    return view


def _cached_batch_view(db: Session, b: ScanBatch) -> dict:
    if b.status != "overlay_ready" or b.error or refine.overlay_stale(b) or _is_running(b.id):
        _VIEW_CACHE.pop(b.id, None)
        return _compute_batch_view(db, b)
    assessment = db.get(Assessment, b.assessment_id)
    if appreciation_job.progress(db, assessment):
        return _compute_batch_view(db, b)
    signature = _view_signature(b, assessment)
    cached = _VIEW_CACHE.get(b.id)
    if cached and cached[0] == signature and time.monotonic() - cached[1] < _VIEW_CACHE_TTL_S:
        view = dict(cached[2])
        # bilan rédigé à la demande : lu sur le disque, hors de la signature
        view["compte_rendu"] = bool(assessment and handwritten.files_of(assessment.id)["bilan"])
        view["ocr_threshold"] = ocr_confidence_threshold(db)
        return view
    view = _compute_batch_view(db, b)
    _VIEW_CACHE[b.id] = (signature, time.monotonic(), view)
    return view


def _compute_batch_view(db: Session, b: ScanBatch) -> dict:
    pending = _pending_reviews_query(db, b.assessment_id).count()
    pending_llm = (_pending_reviews_query(db, b.assessment_id)
                   .filter(GradingDecision.reason_code == "llm_unavailable").count())
    # réponses « correction en attente » de la commande vague (mode commande)
    pending_llm_queued = (_pending_reviews_query(db, b.assessment_id)
                          .filter(GradingDecision.reason_code == "llm_queued").count())
    pending_ocr = sum(pending_ocr_units(db, b.assessment_id).values()) if (
        b.status == "ocr_review_pending") else 0
    stale = refine.overlay_stale(b)
    rebuilding = stale and _is_running(b.id)
    # lecture sur le Mac (cascade, ou ombre avant OCRiser) : état du bouton du lot
    mac = ocr_cascade.local_progress(db, b)
    # Un lot refermé sans aucune feuille à corriger (ex. un doublon de scan) n'a rien à
    # montrer : pas de ligne « 0 copie ».
    # Un enchaînement sans aucune feuille (toutes rejetées ou remplacées) n'a rien
    # à montrer non plus, même si sa fermeture s'est perdue (3e6 Trigo, 03/12).
    late_jobs = [j for j in late_copies.jobs_view(db, b)
                 if j["sheets"]]
    if late_jobs:
        # Les copies tardives ont leur propre job (pipeline, erreurs, files de
        # correction) : le lot principal garde l'état de sa première pile.
        pending = max(0, pending - sum(j["pending_reviews"] for j in late_jobs))
        pending_ocr = max(0, pending_ocr - sum(j["pending_ocr"] for j in late_jobs))
        pending_llm = pending_llm_queued = 0
        main_progress = {k: True for k in ("uploaded", "split", "ocr_complete", "ocr_confirmed",
                                           "graded", "finalized", "overlay_ready")}
        segments = _business_steps("overlay_ready", main_progress, 0, 0, None,
                                   b.overlay_printed, stale, rebuilding, False)
    else:
        segments = _business_steps(b.status, b.progress_json, pending, pending_ocr,
                                   b.error, b.overlay_printed, stale, rebuilding, False,
                                   mac_state=mac["state"] if mac else None)
    assessment = db.get(Assessment, b.assessment_id)
    # appréciations en cours (ou en attente de la relève du Mac) : l'étape « Copies »
    # de la frise travaille (bleu animé), sous le nom « Appréciations »
    appreciations = appreciation_job.progress(db, assessment)
    if appreciations:
        for seg in segments:
            if seg["phase"] == "done":
                seg.update(state="blue", busy="Appréciations")
    # Les étapes techniques du lot suivent l'enchaînement en cours de correction ;
    # la première vague, elle, reste imprimable sous son état final.
    first_wave_status = ("overlay_ready" if late_jobs and assessment
                         and assessment.status == "finalized" else b.status)
    main_status = first_wave_status if late_jobs else b.status
    cls = db.get(SchoolClass, assessment.class_id) if assessment else None
    # Absents = copies jamais revenues à la finalisation (services.pipeline
    # .finalize_batch les bascule en "absent", jamais pénalisées) + celles
    # marquées à la main par le professeur avant. Le prof doit savoir combien
    # d'élèves manquent sur CE sujet corrigé, pas seulement dans le carnet de notes.
    absent_count = (db.query(Copy).filter_by(assessment_id=b.assessment_id,
                                             status="absent").count()
                    if assessment else 0)
    return {"id": b.id, "assessment_id": b.assessment_id, "status": main_status,
            "assessment_title": assessment.title if assessment else "?",
            "assessment_type": assessment.type if assessment else "training",
            # base de scoring du sujet (contrôle ou entraînement)
            "note_base": (scoring.assessment_note_base(assessment) or None)
                         if assessment else None,
            "class_name": cls.name if cls else "?",
            "class_id": cls.id if cls else None,
            "grade_level": cls.grade_level if cls else "",
            "page_count": b.page_count - sum(j["page_count"] for j in late_jobs),
            "error": None if late_jobs else b.error,
            "pending_reviews": pending, "pending_ocr": pending_ocr,
            # lecture locale (mode cascade) : avancement sur le Mac et présence du worker
            "ocr_local": mac,
            "pending_llm": pending_llm, "pending_llm_queued": pending_llm_queued,
            "absent_count": absent_count,
            "appreciations": appreciations,
            # compte rendu de l'évaluation rédigé (menu du lot « Bilan de l'évaluation »)
            "compte_rendu": bool(assessment and handwritten.files_of(assessment.id)["bilan"]),
            "ocr_threshold": ocr_confidence_threshold(db), "segments": segments,
            "overlay_printed": b.overlay_printed, "overlay_distributed": b.overlay_distributed,
            "overlay_stale": stale, "overlay_rebuilding": rebuilding,
            "first_wave_status": first_wave_status, "overlay_wave": b.overlay_wave or 0,
            "late_jobs": late_jobs,
            "students": late_copies.main_student_names(db, b),
            # lot recto-verso : sujet recto-verso, ou appréciations posées au verso
            "duplex": bool(assessment and handwritten.two_sided(db, assessment)),
            "subject_duplex": bool(assessment and assessment.duplex),
            "conflict_count": sum(job["conflicts"] for job in late_jobs),
            "created_at": str(b.created_at)}


def _pending_reviews_query(db: Session, assessment_id: str):
    return (db.query(ManualReview)
            .join(GradingDecision, ManualReview.decision_id == GradingDecision.id)
            .join(StudentResponse, GradingDecision.response_id == StudentResponse.id)
            .join(CopyItem, StudentResponse.copy_item_id == CopyItem.id)
            .join(Copy, CopyItem.copy_id == Copy.id)
            .filter(Copy.assessment_id == assessment_id,
                    ManualReview.resolved_at.is_(None)))


def _latest_decision_for_response(db: Session, response_id: str) -> GradingDecision | None:
    return (db.query(GradingDecision).filter_by(response_id=response_id)
            .order_by(GradingDecision.created_at.desc()).first())


def _open_review_for_response(db: Session, response_id: str) -> ManualReview | None:
    """Revue professeur encore ouverte rattachée à une décision de cette réponse
    (peu importe laquelle : les décisions sont append-only, la revue est posée
    sur la décision automatique)."""
    return (db.query(ManualReview)
            .join(GradingDecision, ManualReview.decision_id == GradingDecision.id)
            .filter(GradingDecision.response_id == response_id,
                    ManualReview.resolved_at.is_(None))
            .first())


# Mode de correction manuelle d'un exercice — pilote l'UI de la modale :
#   cells   : tableau / cases à trous → validation CASE PAR CASE (Juste/Faux),
#             le script recalcule le barème depuis les verdicts (RM correction) ;
#   binary  : QCM → une seule décision Juste/Faux sur toute la réponse ;
#   partial : réponse rédigée (raisonnement, formulation, réponse unique) →
#             les 4 boutons de crédit partiel (tous / 2⁄3 / 1⁄3 / 0).
def _grade_mode(response_type: str) -> str:
    if response_type in ("table_fill", "multi_blank", "checkbox_grid"):
        return "cells"
    # « juste / faux » n'a de sens que là où il n'y a qu'UNE case à cocher : un
    # QCM à choix multiples se note par parts (cf. grading.qcm_credit), le
    # professeur qui le reprend doit pouvoir en faire autant.
    if response_type == "qcm_single":
        return "binary"
    return "partial"


def _fmt_value_latex(ctype: str, value) -> str:
    """Réponse attendue en fragment LISIBLE (LaTeX $...$ rendu par KaTeX dans la
    modale), pas un bout de JSON : le professeur valide d'un coup d'œil. Aligné
    sur la normalisation FR du moteur (virgule décimale, \\dfrac)."""
    if ctype == "rational":
        try:
            num, den = value
        except (TypeError, ValueError):
            return str(value)
        return f"$\\dfrac{{{num}}}{{{den}}}$"
    if ctype == "decimal":
        v = int(value) if isinstance(value, float) and value.is_integer() else value
        return f"${str(v).replace('.', '{,}')}$"
    if ctype == "integer":
        return f"${value}$"
    if ctype == "expression":
        v = str(value).strip()
        return v if v.startswith("$") else f"${v}$"
    return str(value)  # text : pas de maths


def _expected_display(item: CopyItem) -> str:
    """Réponse ATTENDUE d'une réponse « en un bloc » (QCM, réponse unique,
    formulation, raisonnement), rendue lisible pour la validation manuelle —
    uniquement la réponse attendue, pas tout le corrigé."""
    exp = item.expected_json or {}
    g = item.grading_json or {}
    if item.response_type.startswith("qcm"):
        choices = g.get("choices") or []
        labels = [choices[i] for i in (exp.get("correct") or []) if 0 <= i < len(choices)]
        return "  ·  ".join(labels)
    t = exp.get("type")
    if t in ("integer", "decimal", "rational", "expression", "text"):
        return _fmt_value_latex(t, exp.get("value"))
    # matching / tracé : pas de « valeur » ponctuelle → le corrigé fait foi
    return item.correction or ""


def _cell_units(item: CopyItem, ocr: OcrAttempt | None,
                decision: GradingDecision | None,
                reading_ocr: OcrAttempt | None = None) -> list[dict]:
    """Une entrée PAR CASE à corriger d'un tableau / de cases à trous (cellules
    « given » exclues, déjà imprimées et non notées). Chaque case porte sa
    réponse attendue lisible, ce que l'OCR a cru lire, le CRÉDIT automatique du
    moteur (`auto_credit` : 1 juste, 0,5 arrondi correct, 0 faux, null illisible)
    et, s'il existe, celui déjà posé par le professeur (`teacher_credit`). La
    modale ne met en validation QUE les cases non tranchées."""
    exp_cells = (item.expected_json or {}).get("cells") or []
    # Le dernier essai peut être une décision teacher/deepseek ajoutée pour la
    # note. L'affichage « Lecture OCR » doit rester la lecture du moteur OCR,
    # jamais la valeur canonique réécrite ensuite pour l'overlay.
    display_ocr = reading_ocr or ocr
    ocr_cells = ((display_ocr.raw_json or {}).get("cells")
                 if display_ocr else None) or []
    ocr_latex = ((display_ocr.raw_json or {}).get("cell_latex")
                 if display_ocr else None) or []
    g = item.grading_json or {}
    row_labels = g.get("row_labels") or []
    col_labels = g.get("col_labels") or []
    # Crédits automatiques : ceux du dernier essai s'il en porte (correcteur LLM,
    # cf. services.llm_grader), sinon la comparaison déterministe — la MÊME que
    # la note et que les marques d'overlay (grading.table_credits, qui apparie
    # les cases d'un tableau à ordre libre au lieu de les comparer en place).
    auto_credits = ((ocr.raw_json or {}).get("cell_credits") if ocr else None)
    if auto_credits is None:
        auto_credits = grading.table_credits(g, ocr_cells)
    # verdicts professeur déjà enregistrés (set_cells) — pour rouvrir la modale
    # sur SES choix, pas re-déduire d'un texte de cellule réécrit "" côté faux.
    teacher = None
    if decision and decision.source == "teacher":
        teacher = (decision.evidence_json or {}).get("cell_verdicts")
    out, k = [], 0
    for ri, row in enumerate(exp_cells):
        for ci, cell in enumerate(row):
            if cell.get("given"):
                continue
            raw = ocr_cells[k] if k < len(ocr_cells) else ""
            rl = row_labels[ri] if ri < len(row_labels) else None
            cl = col_labels[ci] if ci < len(col_labels) else None
            if rl and len(row) == 1:
                label = str(rl)
            elif rl and cl:
                label = f"{rl} · {cl}"
            elif cl or rl:
                label = str(cl or rl)
            else:
                label = f"Case {k + 1}"
            out.append({
                "index": k, "label": label,
                # case interchangeable : sa place ne désigne aucune réponse précise,
                # on montre au professeur tout son groupe, pas la cellule de même rang.
                "expected_display": "  ·  ".join(
                    _fmt_value_latex(c["type"], c["value"])
                    for c in grading.expected_alternatives(g, k) or [cell]),
                "ocr_text": raw or "",
                # transcription LaTeX Mathpix, séparée du texte normalisé qui
                # reste la donnée d'entrée du moteur de notation.
                "ocr_latex": (ocr_latex[k] if k < len(ocr_latex) else "") or "",
                # crédit automatique : 1 (juste), 0,5 (arrondi correct), 0
                # (faux), null (illisible) — la modale pré-sélectionne le bouton
                # correspondant, demi-point compris.
                "auto_credit": (auto_credits[k] if k < len(auto_credits) else None),
                "teacher_credit": (float(teacher[k]) if teacher and k < len(teacher)
                                   else None),
            })
            k += 1
    return out


_GRID_NONE = "—"


def _grid_units(item: CopyItem, ocr: OcrAttempt | None,
                decision: GradingDecision | None, selected: list | None) -> list[dict]:
    """Une entrée PAR LIGNE d'une grille cochée (checkbox_grid) : l'énoncé de la
    sous-question, la bonne colonne attendue, la colonne que l'élève a cochée (lue
    par CV), le verdict automatique et, s'il existe, celui déjà posé par le
    professeur. Corrigée LIGNE PAR LIGNE, comme un tableau."""
    g = item.grading_json or {}
    rows = g.get("rows") or (item.expected_json or {}).get("rows") or []
    cols = g.get("cols") or (item.expected_json or {}).get("cols") or []
    # sélection élève : dernier OcrAttempt (teacher/cv), sinon la réponse stockée
    sel = ((ocr.raw_json or {}).get("grid_selected") if ocr else None)
    if sel is None:
        sel = selected or []
    teacher = None
    if decision and decision.source == "teacher":
        teacher = (decision.evidence_json or {}).get("cell_verdicts")

    def _col(k):
        k = grading.grid_value(k)
        if isinstance(k, list):         # double coche
            return " + ".join(str(cols[c]) for c in k if 0 <= c < len(cols)) + " (double coche)"
        return cols[k] if isinstance(k, int) and 0 <= k < len(cols) else None

    out = []
    for i, r in enumerate(rows):
        correct = r.get("correct")
        s = grading.grid_value(sel[i]) if i < len(sel) else -1
        out.append({
            "index": i, "label": str(r.get("label", f"Ligne {i + 1}")),
            "expected_display": _col(correct) or "",
            "ocr_text": _col(s) or _GRID_NONE,
            # une ligne de grille est cochée ou non : pas de demi-crédit
            # automatique, mais le professeur peut en accorder un.
            "auto_credit": float(s == correct),
            "teacher_credit": (float(teacher[i]) if teacher and i < len(teacher)
                               else None),
        })
    return out


def _construction_view(item: CopyItem, ocr: OcrAttempt | None) -> dict | None:
    """Lecture CV d'un tracé, pour la modale : ce que la lecture a retrouvé et sa
    confiance (la note n'est appliquée qu'au-dessus du seuil réglé, cf. le motif
    de la décision). None si l'exercice n'est pas une géométrie à tracer."""
    if item.response_type != "manual_drawing" or not (item.grading_json or {}).get("construction"):
        return None
    reading = ((ocr.raw_json or {}).get("construction") if ocr else None) or {}
    options = ((item.grading_json or {}).get("feedback") or {}).get("options") or {}
    error_id = reading.get("error_id")
    return {"status": reading.get("status"), "fraction": reading.get("fraction"),
            "confidence": reading.get("confidence"), "reasons": reading.get("reasons") or [],
            "error_id": error_id,
            "error_feedback": (options.get(error_id) or {}).get("text") if error_id else None,
            "elements": [{"name": e.get("name"), "state": e.get("state"),
                          "length_mm": e.get("length_mm")}
                         for e in reading.get("elements") or []]}


def _review_unit(db: Session, resp: StudentResponse, item: CopyItem, copy: Copy,
                 student: Student, *, review: ManualReview | None = None,
                 decision: GradingDecision | None = None) -> dict:
    """Vue unifiée d'une réponse d'élève à corriger, que la correction soit
    SIGNALÉE (une ManualReview ouverte) ou simplement RELUE par le professeur
    (aucune revue, mais il veut vérifier/ajuster). Clé de correction = la réponse
    (`response_id`), pas la revue : le professeur peut corriger n'importe quelle
    réponse, pas seulement celles que le moteur a marquées.

    Exercices identiques = même entrée catalogue ET même énoncé figé (RM-014) :
    on regroupe dessus (`group_key`) pour enchaîner tout un lot d'un coup, en
    montrant le crop scanné de chaque élève et le barème réel de l'exercice."""
    if decision is None:
        decision = _latest_decision_for_response(db, resp.id)
    ocr = (db.query(OcrAttempt).filter_by(zone_id=resp.zone_id)
           .order_by(OcrAttempt.created_at.desc()).first()) if resp.zone_id else None
    reading_ocr = effective_reading(db, resp.zone_id)
    sig = hashlib.sha1(item.statement.encode()).hexdigest()[:8]
    bareme = scoring.item_bareme(item.grading_json, item.response_type)
    earned = (scoring.earned_points(decision.score, decision.max_score, bareme)
              if decision else 0.0)
    full = bool(decision and decision.max_score and decision.score >= decision.max_score)
    src = decision.source if decision else "auto"  # deterministic|deepseek|teacher
    cancelled = bool(decision and src == "teacher" and not decision.max_score)
    llm_threshold = llm_confidence_threshold(db)
    llm_notes = []
    llm_confidences = []
    for raw_note in ((decision.evidence_json or {}).get("llm") or [] if decision else []):
        note = dict(raw_note)
        try:
            confidence = float(note.get("confidence"))
            valid_confidence = math.isfinite(confidence)
        except (TypeError, ValueError):
            confidence, valid_confidence = 0.0, False
        verdict = str(note.get("verdict") or "").lower()
        note["requires_review"] = (
            verdict not in ("juste", "partiel", "faux")
            or not valid_confidence or confidence < llm_threshold)
        if valid_confidence:
            llm_confidences.append(confidence)
        llm_notes.append(note)

    feedback = (item.grading_json or {}).get("feedback") or {}
    options = [v.get("text", "") for v in (feedback.get("options") or {}).values() if isinstance(v, dict)]
    options += [v.get("text", "") for v in (feedback.get("wrong_answers") or []) if isinstance(v, dict)]
    options += [(feedback.get(k) or {}).get("text", "") for k in ("correct", "blank", "fallback")]
    selection = microcorrection.select(item, decision, resp, reading_ocr) if decision else None
    return {
        "response_id": resp.id,
        "feedback_options": list(dict.fromkeys(x for x in options if x)),
        "feedback_text": selection.text if selection else "",
        "review_id": review.id if review else None,
        "flagged": review is not None,
        "category": review.category if review else None,
        "student": student.name,
        "student_order": student.order_index,
        "statement": item.statement, "expected": item.expected_json,
        "correction": item.correction,
        "ocr_text": (reading_ocr.text if reading_ocr and reading_ocr.text is not None
                     else resp.final_text),
        # Le professeur doit voir la lecture Mathpix rendue comme une formule,
        # pas ses délimiteurs LaTeX. Les anciens essais n'en ont pas : l'UI se
        # replie alors sur ocr_text.
        "ocr_latex": (reading_ocr.latex if reading_ocr and reading_ocr.latex else ""),
        "selected_choices": resp.selected_choices,
        "selected_pairs": resp.selected_pairs,
        "ocr_confidence": reading_ocr.confidence if reading_ocr else (
            ocr.confidence if ocr else None),
        "reason_code": decision.reason_code if decision else "",
        # source de la note actuelle, pour distinguer auto vs correction prof
        "decision_source": src,
        # ce que le correcteur LLM a décidé champ par champ, et pourquoi — le
        # professeur relit sa note avant de valider (cf. services.llm_grader)
        "llm_notes": llm_notes,
        "llm_threshold": llm_threshold,
        "llm_min_confidence": min(llm_confidences) if llm_confidences else None,
        "proposed_score": decision.score if decision else 0.0,
        "max_score": decision.max_score if decision else 0.0,
        # points de barème actuellement attribués (ratio × barème)
        # 3 décimales : le pas du barème est 0,125 (un arrondi au centième
        # afficherait « 0,13 »). Affichage seulement — le calcul n'arrondit pas.
        "current_points": round(earned, 3),
        "full_credit": full, "cancelled": cancelled,
        # barème réel (points professeur) de l'exercice, pour l'affichage
        "bareme_points": bareme,
        "zone_id": resp.zone_id,
        # a un crop scanné exploitable ? (un lot sans scan n'en a pas)
        "has_scan": _zone_crop_path(copy.assessment_id, resp.zone_id).exists()
                    if resp.zone_id else False,
        "group_key": f"{item.catalog_id}|{sig}",
        "group_label": f"Ex. {item.sequence}",
        "response_type": item.response_type,
        # géométrie à tracer : proposition de la CV en mode ombre (jamais appliquée)
        "construction": _construction_view(item, ocr),
        "sequence": item.sequence,
        # correction manuelle : mode d'UI + réponse attendue LISIBLE (plus de
        # JSON brut), et le détail CASE PAR CASE pour les tableaux/cases à trous
        "grade_mode": "partial" if decision and decision.reason_code == "teacher_requested_manual" else _grade_mode(item.response_type),
        "expected_display": _expected_display(item),
        "cells": (_grid_units(item, ocr, decision, resp.selected_choices)
                  if item.response_type == "checkbox_grid"
                  else _cell_units(item, ocr, decision, reading_ocr)
                  if item.response_type in ("table_fill", "multi_blank") else []),
    }


def list_reviews(batch_id: str, category: str | None = None, db: Session = Depends(get_db),
                 wave: int | None = None):
    """Réponses SIGNALÉES (revue automatique ouverte) — le sous-ensemble que le
    moteur n'a pas su trancher. Plus de route propre : servi par `list_items`
    (`scope=flagged`)."""
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    q = _pending_reviews_query(db, b.assessment_id)
    if category:
        q = q.filter(ManualReview.category == category)
    scope = late_copies.scope_copy_ids(db, b, wave)
    out = []
    for r in q.all():
        decision = db.get(GradingDecision, r.decision_id)
        resp = db.get(StudentResponse, decision.response_id)
        item = db.get(CopyItem, resp.copy_item_id)
        if scope and (item.copy_id in scope[0]) != scope[1]:
            continue
        copy = db.get(Copy, item.copy_id)
        student = db.get(Student, copy.student_id)
        out.append(_review_unit(db, resp, item, copy, student, review=r, decision=decision))
    # exercices identiques consécutifs (group_key), puis par élève : le prof
    # enchaîne tout un lot d'exercices identiques avant de passer au suivant
    out.sort(key=lambda x: (x["sequence"], x["group_key"], x["student_order"]))
    return out


def _wave_copies(db: Session, batch: ScanBatch, wave: int | None) -> list[Copy]:
    """Copies d'un sujet pour une file de correction : `wave=None` toutes, `0` le
    lot principal (sans les copies tardives), `N` seulement l'enchaînement tardif N."""
    copies = db.query(Copy).filter_by(assessment_id=batch.assessment_id).all()
    scope = late_copies.scope_copy_ids(db, batch, wave)
    if scope:
        copies = [c for c in copies if (c.id in scope[0]) == scope[1]]
    return copies


@router.get("/batches/{batch_id}/items")
def list_items(batch_id: str, scope: str = "flagged", db: Session = Depends(get_db),
               wave: int | None = None):
    """File de correction du professeur.

    - `scope=flagged` (défaut) : uniquement les réponses signalées par le moteur
      (cf. `list_reviews`) ;
    - `scope=all` : TOUTES les réponses scannées du sujet, pour relire et ajuster
      n'importe quelle note même si le moteur était sûr de lui (le professeur
      reste maître de la correction, cf. demande « corriger manuellement »).

    Dans les deux cas la clé de résolution est `response_id`."""
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    if scope != "all":
        return list_reviews(batch_id, None, db, wave)

    open_by_resp: dict[str, ManualReview] = {}
    for r in _pending_reviews_query(db, b.assessment_id).all():
        d = db.get(GradingDecision, r.decision_id)
        if d:
            open_by_resp[d.response_id] = r

    out = []
    copies = _wave_copies(db, b, wave)
    for copy in copies:
        student = db.get(Student, copy.student_id)
        items = (db.query(CopyItem).filter_by(copy_id=copy.id)
                 .order_by(CopyItem.sequence).all())
        for item in items:
            resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
            if not resp:
                continue  # exercice non scanné pour cet élève : rien à corriger
            out.append(_review_unit(db, resp, item, copy, student,
                                    review=open_by_resp.get(resp.id)))
    # signalés d'abord, puis exercice par exercice, puis par élève
    out.sort(key=lambda x: (0 if x["flagged"] else 1, x["sequence"],
                            x["group_key"], x["student_order"]))
    return out


def _normalized_ocr_controls(zone: ResponseZone, item: CopyItem) -> dict:
    """Géométrie 0..1 des contrôles bleus placés directement sur le crop."""
    meta = zone.meta_json or {}
    padding = float(zone.padding_pt or 0)
    span_w = max(1e-6, float(zone.w_pt) + 2 * padding)
    span_h = max(1e-6, float(zone.h_pt) + 2 * padding)
    ztop = float(zone.y_pt) + float(zone.h_pt) + padding

    def rect(g: dict) -> dict | None:
        if not all(k in g for k in ("x_pt", "y_pt", "w_pt", "h_pt")):
            return None
        return {
            "x": (float(g["x_pt"]) - float(zone.x_pt) + padding) / span_w,
            "y": (ztop - float(g["y_pt"]) - float(g["h_pt"])) / span_h,
            "w": float(g["w_pt"]) / span_w,
            "h": float(g["h_pt"]) / span_h,
        }

    if item.response_type.startswith("qcm") or item.response_type == "checkbox_grid":
        boxes = []
        for i, box in enumerate(meta.get("boxes") or []):
            # Les sujets récents réservent une case à gauche de la coche élève ;
            # anciens sujets : contrôle superposé à la case détectée.
            r = rect(box.get("correction_box") or box)
            if r:
                boxes.append({**r, "index": box.get("index", i),
                              "row": box.get("row"), "col": box.get("col")})
        return {"kind": "boxes", "boxes": boxes}
    if item.response_type == "matching":
        def points(key: str) -> list[dict]:
            out = []
            for p in meta.get(key) or []:
                r = rect(p)
                if r:
                    out.append({"index": p.get("index", len(out)),
                                "x": r["x"] + r["w"] / 2,
                                "y": r["y"] + r["h"] / 2})
            return out
        return {"kind": "matching", "left": points("left_points"),
                "right": points("right_points")}
    return {"kind": "text"}


@router.get("/batches/{batch_id}/ocr-items")
def list_ocr_items(batch_id: str, db: Session = Depends(get_db), wave: int | None = None):
    """File OCR/CV faible confiance, avant toute partie correction."""
    batch = db.get(ScanBatch, batch_id)
    if not batch:
        raise HTTPException(404)
    pending = {r.id for r in pending_ocr_responses(db, batch.assessment_id)}
    out = []
    copies = _wave_copies(db, batch, wave)
    for copy in copies:
        student = db.get(Student, copy.student_id)
        for item in db.query(CopyItem).filter_by(copy_id=copy.id).all():
            resp = db.query(StudentResponse).filter_by(copy_item_id=item.id).first()
            if not resp:
                continue
            # lectures déjà faites par le professeur pendant cet OCRiser : renvoyées
            # aussi, pour qu'il puisse revenir dessus après avoir fermé l'assistant
            touched: list = []
            if resp.zone_id:
                mine = (db.query(OcrAttempt)
                        .filter(OcrAttempt.zone_id == resp.zone_id,
                                OcrAttempt.provider == "teacher_ocr",
                                OcrAttempt.created_at >= batch.created_at)
                        .order_by(OcrAttempt.created_at.desc()).first())
                touched = list((mine.raw_json or {}).get("touched") or ["zone"]) if mine else []
            if resp.id not in pending and not touched:
                continue
            zone = db.get(ResponseZone, resp.zone_id) if resp.zone_id else None
            row = _review_unit(db, resp, item, copy, student)
            row["ocr_pending"] = resp.id in pending
            row["ocr_touched"] = touched
            row["ocr_controls"] = _normalized_ocr_controls(zone, item) if zone else {"kind": "text"}
            reading = effective_reading(db, resp.zone_id)
            raw = (reading.raw_json or {}) if reading else {}
            row["cell_confidences"] = raw.get("cell_confidences") or []
            row["ocr_unreadable"] = [] if raw.get("force_manual") else (raw.get("unreadable") or [])
            # lecture multicouche : étiquette « Contrôle » et candidats des moteurs (puces
            # cliquables qui remplissent le champ ; le professeur valide toujours lui-même)
            sugg = ocr_truth.suggestions(db, resp.zone_id) if resp.zone_id else {"audit": False, "zone": [], "cells": {}}
            row["ocr_audit"] = bool(sugg["audit"] or (reading and (reading.raw_json or {}).get("audit")))
            row["ocr_candidates"] = sugg["zone"]
            # assistant OCRiser : lectures de TOUS les moteurs et de Mathpix, regroupées par
            # surface, rendues en LaTeX, cliquables (un clic = cette lecture, case suivante)
            opts = (ocr_truth.review_options(db, resp.zone_id, (item.expected_json or {}).get("type"),
                                             multiline=item.response_type == "multiline_text")
                    if resp.zone_id else {"zone": [], "cells": {}})
            row["ocr_options"] = opts["zone"]
            for cell in row.get("cells") or []:
                cell["ocr_candidates"] = sugg["cells"].get(cell.get("index"), [])
                cell["ocr_options"] = opts["cells"].get(cell.get("index"), [])
            out.append(row)

    def rank(row: dict) -> tuple:
        rt = row["response_type"]
        family = 0 if (rt.startswith("qcm") or rt in ("checkbox_grid", "matching")) \
            else 2 if rt in ("multiline_text", "composite") else 1
        # Même case de réponse à travers les élèves, puis élève suivant.
        return family, row["group_key"], row["student_order"]
    out.sort(key=rank)
    return out


class OcrReadingIn(BaseModel):
    text: str | None = None
    latex: str | None = None
    cell_index: int | None = None
    # grille : une ligne peut valoir une liste de colonnes (double coche)
    selected_choices: list[int | list[int]] | None = None
    selected_pairs: list[list[int]] | None = None
    unreadable: bool = False


@router.post("/responses/{response_id}/ocr")
def update_ocr_reading(response_id: str, body: OcrReadingIn,
                       db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    """Réécrit la réponse élève, sans créer ni modifier aucune note."""
    resp = db.get(StudentResponse, response_id)
    if not resp or not resp.zone_id:
        raise HTTPException(404, "Réponse scannée introuvable")
    item = db.get(CopyItem, resp.copy_item_id)
    copy = db.get(Copy, item.copy_id) if item else None
    if body.unreadable and (not copy or copy.status in ("finalized", "absent")
                          or db.query(GradingDecision).filter_by(response_id=resp.id).first()):
        raise HTTPException(409, "Cette réponse est déjà corrigée")
    previous = effective_reading(db, resp.zone_id)
    raw = dict((previous.raw_json or {}) if previous else {})
    raw.pop("force_manual", None)
    text = body.text if body.text is not None else (previous.text if previous else resp.final_text)
    latex = body.latex if body.latex is not None else (previous.latex if previous else text)
    if body.unreadable:
        text = latex = ""

    is_table = item.response_type in ("table_fill", "multi_blank")
    if is_table:
        if body.cell_index is None:
            raise HTTPException(422, "cell_index requis")
        cells = list(raw.get("cells") or [])
        if not cells:
            cells = [""] * len(grading.fillable_cells(item.grading_json or {}))
        cell_latex = list(raw.get("cell_latex") or [""] * len(cells))
        confidences = list(raw.get("cell_confidences") or
                           [float(previous.confidence if previous else 0)] * len(cells))
        if not 0 <= body.cell_index < len(cells):
            raise HTTPException(422, "case OCR inconnue")
        cells[body.cell_index] = text or ""
        while len(cell_latex) < len(cells):
            cell_latex.append("")
        while len(confidences) < len(cells):
            confidences.append(float(previous.confidence if previous else 0))
        cell_latex[body.cell_index] = latex or text or ""
        confidences[body.cell_index] = 1.0
        raw.update(cells=cells, cell_latex=cell_latex, cell_confidences=confidences)
        confidence = min(confidences) if confidences else 1.0
        text = ""
        latex = ""
    elif item.response_type.startswith("qcm"):
        if body.selected_choices is None and not body.unreadable:
            raise HTTPException(422, "selected_choices requis")
        if not body.unreadable and not all(isinstance(i, int) for i in body.selected_choices):
            raise HTTPException(422, "QCM : une case par indice")
        resp.selected_choices = [] if body.unreadable else sorted(set(body.selected_choices))
        raw["selected"] = resp.selected_choices
        confidence = 1.0
    elif item.response_type == "checkbox_grid":
        if body.selected_choices is None and not body.unreadable:
            raise HTTPException(422, "selected_choices requis")
        rows = (item.grading_json or {}).get("rows") or []
        resp.selected_choices = ([-1] * len(rows) if body.unreadable
                                 else [grading.grid_value(v) for v in body.selected_choices])
        raw["grid_selected"] = resp.selected_choices
        confidence = 1.0
    elif item.response_type == "matching":
        if body.selected_pairs is None and not body.unreadable:
            raise HTTPException(422, "selected_pairs requis")
        resp.selected_pairs = [] if body.unreadable else body.selected_pairs
        raw["pairs"] = resp.selected_pairs
        confidence = 1.0
    else:
        resp.final_text = text or ""
        confidence = 1.0

    # cases réellement vues par le professeur : seules elles deviennent une vérité terrain
    if is_table:
        # « zone » (posé par « Passer en manuel ») peut déjà s'y trouver : ne garder
        # que les indices de cases, sinon le tri mélange str et int (TypeError).
        raw["touched"] = sorted({t for t in (raw.get("touched") or []) if isinstance(t, int)}
                                | {body.cell_index})
    else:
        raw["touched"] = ["zone"]
    unit = body.cell_index if is_table else "zone"
    unreadable = [key for key in raw.get("unreadable", []) if key != unit]
    if body.unreadable:
        unreadable.append(unit)
    if unreadable:
        raw["unreadable"] = unreadable
    else:
        raw.pop("unreadable", None)
    db.add(OcrAttempt(zone_id=resp.zone_id, provider="teacher_ocr",
                      raw_json=raw, text=text or "", latex=latex or "",
                      confidence=confidence))
    # vérité terrain de la lecture multicouche : seule la case réécrite a été vue par le professeur
    if is_table:
        truth = None if body.unreadable else raw["cells"][body.cell_index]
        ocr_truth.record_truth(db, resp.zone_id, {body.cell_index: truth})
    elif not item.response_type.startswith("qcm") and item.response_type not in ("checkbox_grid", "matching"):
        ocr_truth.record_truth(db, resp.zone_id, {None: None if body.unreadable else (text or "")})
    db.commit()
    remaining = sum(pending_ocr_units(db, copy.assessment_id).values()) if copy else 0
    return {"ok": True, "remaining": remaining}


@router.post("/responses/{response_id}/ocr/manual")
def send_ocr_to_manual(response_id: str, db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    resp = db.get(StudentResponse, response_id)
    if not resp or not resp.zone_id:
        raise HTTPException(404, "Réponse scannée introuvable")
    item = db.get(CopyItem, resp.copy_item_id)
    copy = db.get(Copy, item.copy_id) if item else None
    if not copy or copy.status in ("finalized", "absent") or db.query(GradingDecision).filter_by(response_id=resp.id).first():
        raise HTTPException(409, "Cette réponse est déjà corrigée")
    previous = effective_reading(db, resp.zone_id)
    raw = dict((previous.raw_json or {}) if previous else {})
    raw.update(force_manual=True, touched=["zone"])
    db.add(OcrAttempt(zone_id=resp.zone_id, provider="teacher_ocr", raw_json=raw,
                      text=previous.text if previous else "", latex=previous.latex if previous else "", confidence=1.0))
    db.commit()
    return {"ok": True, "remaining": sum(pending_ocr_units(db, copy.assessment_id).values())}


@router.post("/responses/{response_id}/ocr/confirm")
def confirm_ocr_reading(response_id: str, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    """« C'est juste » : le professeur a vu la lecture acceptée automatiquement (élément
    « Contrôle ») et la confirme telle quelle. Crée `teacher_ocr` avec cette lecture : elle
    devient la vérité terrain (source `audit`) qui mesure les erreurs passées en automatique."""
    resp = db.get(StudentResponse, response_id)
    if not resp or not resp.zone_id:
        raise HTTPException(404, "Réponse scannée introuvable")
    item = db.get(CopyItem, resp.copy_item_id)
    copy = db.get(Copy, item.copy_id) if item else None
    reading = effective_reading(db, resp.zone_id)
    if reading is None:
        raise HTTPException(409, "Aucune lecture à confirmer")
    if reading.provider != "teacher_ocr":
        raw = dict(reading.raw_json or {})
        if item.response_type in ("table_fill", "multi_blank"):
            cells = list(raw.get("cells") or [])
            raw.update(cells=cells, cell_latex=list(raw.get("cell_latex") or cells),
                       cell_confidences=[1.0] * len(cells))
            texts = {i: str(c or "") for i, c in enumerate(cells)}
            text = latex = ""
        else:
            text, latex = reading.text or "", reading.latex or reading.text or ""
            texts = {None: text}
        raw["confirmed_as_correct"] = True
        raw["touched"] = sorted(texts) if item.response_type in ("table_fill", "multi_blank") else ["zone"]
        db.add(OcrAttempt(zone_id=resp.zone_id, provider="teacher_ocr", raw_json=raw,
                          text=text, latex=latex, confidence=1.0))
        ocr_truth.record_truth(db, resp.zone_id, texts)
        db.commit()
    remaining = sum(pending_ocr_units(db, copy.assessment_id).values()) if copy else 0
    return {"ok": True, "remaining": remaining}


@router.post("/batches/{batch_id}/ocr/complete")
def complete_ocr(batch_id: str, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """Ferme OCRiser puis démarre seulement maintenant la correction."""
    batch = db.get(ScanBatch, batch_id)
    if not batch:
        raise HTTPException(404)
    remaining = len(pending_ocr_responses(db, batch.assessment_id))
    if remaining:
        raise HTTPException(409, f"{remaining} lecture(s) OCR/CV restante(s)")
    batch.status = "ocr_confirmed"
    progress = dict(batch.progress_json or {})
    progress["ocr_confirmed"] = {"done": True}
    batch.progress_json = progress
    db.commit()
    tasks.add_task(_run_grading, batch.id)
    return {"ok": True, "status": batch.status}


def _zone_crop_path(assessment_id: str, zone_id: str, cell: int | None = None):
    """Crop scanné d'une zone de réponse, ou d'UNE case précise (`cell`) d'un
    tableau / de cases à trous — la modale de correction manuelle ne montre que
    la case concernée, pas tout le tableau (§ correction case par case)."""
    derived = settings.data_dir / "assessments" / assessment_id / "scans" / "derived"
    if cell is not None:
        return derived / f"{zone_id}-c{cell}.png"
    return derived / f"{zone_id}.png"


@router.get("/responses/{response_id}/scan")
def response_scan(response_id: str, cell: int | None = None,
                  expected_overlay: bool = False,
                  db: Session = Depends(get_db)):
    """Crop scanné de la zone de réponse — même image que `review_scan`, mais
    adressé par réponse (utilisé par la relecture « toutes les réponses », où il
    n'y a pas forcément de revue ouverte). `cell` (index plat d'une case non
    « given ») ne montre QUE cette case ; repli sur le tableau entier si le crop
    par case n'existe pas (scans corrigés avant la découpe par case).
    `expected_overlay` superpose en rouge l'attendu des QCM/matching sans écrire
    dans le fichier dérivé."""
    resp = db.get(StudentResponse, response_id)
    if not resp or not resp.zone_id:
        raise HTTPException(404, "Aucune zone scannée")
    item = db.get(CopyItem, resp.copy_item_id)
    copy = db.get(Copy, item.copy_id) if item else None
    if not copy:
        raise HTTPException(404)
    path = _zone_crop_path(copy.assessment_id, resp.zone_id, cell)
    if cell is not None and not path.exists():
        path = _zone_crop_path(copy.assessment_id, resp.zone_id)
    if not path.exists():
        raise HTTPException(404, "Crop indisponible")
    if expected_overlay and (item.response_type.startswith("qcm")
                             or item.response_type in ("matching", "manual_drawing")):
        # Aperçu compact de correction : le scan filtré reste intact sur disque,
        # la réponse attendue rouge est dessinée uniquement dans la réponse HTTP.
        import cv2
        from ..services import worker_cv

        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        zone = db.get(ResponseZone, resp.zone_id)
        if image is not None and zone is not None:
            meta = zone.meta_json or {}
            if meta.get("construction"):
                # tracé libre : poser l'attendu là où la lecture a trouvé la figure
                reading = (db.query(OcrAttempt).filter_by(zone_id=zone.id, provider="cv_local")
                           .order_by(OcrAttempt.created_at.desc()).first())
                placement = (((reading.raw_json or {}).get("construction") or {}).get("placement")
                             if reading else None)
                meta = {**meta, "construction": {**meta["construction"], "placement": placement}}
            rendered = worker_cv.draw_expected_answer(
                image,
                zone_geo={"x_pt": zone.x_pt, "y_pt": zone.y_pt,
                          "w_pt": zone.w_pt, "h_pt": zone.h_pt,
                          "padding_pt": zone.padding_pt},
                meta=meta, expected=item.expected_json or {},
                response_type=item.response_type,
                color="#C62828",
            )
            ok, encoded = cv2.imencode(".png", rendered)
            if ok:
                return Response(content=encoded.tobytes(), media_type="image/png")
    return FileResponse(path, media_type="image/png")


@router.get("/responses/{response_id}/expected")
def response_expected(response_id: str, cell: int | None = None, db: Session = Depends(get_db)):
    """Réponse attendue au cadrage de `response_scan` : la page imprimée de la copie,
    l'attendu écrit à la main en rouge, découpée comme le crop de l'élève (la case
    seule si son crop existe, sinon la zone entière)."""
    from ..services import expected_view

    resp = db.get(StudentResponse, response_id)
    item = db.get(CopyItem, resp.copy_item_id) if resp else None
    zone = db.get(ResponseZone, resp.zone_id) if resp and resp.zone_id else None
    copy = db.get(Copy, item.copy_id) if item else None
    if not zone or not copy:
        raise HTTPException(404, "Aucune zone imprimée")
    rect = None
    if cell is not None and _zone_crop_path(copy.assessment_id, zone.id, cell).exists():
        rect = expected_view.cell_rect(zone, item, cell)
    png = expected_view.render(item, zone, copy.assessment_id, rect)
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=300"})


class ResolveIn(BaseModel):
    action: str          # accept | set_score | set_ratio | cancel_item | set_cells | correct_ocr | rescan
    score: float | None = None
    # fraction du barème attribuée par un raccourci (1 = tous les points,
    # 2/3, 1/3, 0) — appliquée au max_score interne, si bien que
    # earned_points = ratio × barème exactement (cf. services.scoring)
    ratio: float | None = None
    # correction CASE PAR CASE d'un tableau / de cases à trous : un booléen par
    # case NON-"given" (ordre ligne par ligne). Le script en déduit le barème
    # (points = nombre de cases justes), le professeur ne saisit que Juste/Faux.
    # crédit par case : 1 (juste), 0.5 (demi-point : arrondi correct, erreur
    # très légère), 0 (faux). Les booléens d'avant restent acceptés tels quels.
    cell_verdicts: list[float] | None = None
    corrected_text: str | None = None
    note: str = ""
    feedback: str | None = None


def _apply_resolution(db: Session, resp: StudentResponse, body: ResolveIn) -> dict:
    """Enregistre une décision professeur (append-only, RM-006) sur une réponse,
    et clôt la revue automatique éventuellement ouverte dessus. Partagé par la
    correction des réponses signalées ET la relecture de toutes les réponses."""
    old = _latest_decision_for_response(db, resp.id)
    if old is None:
        raise HTTPException(404, "Aucune décision à corriger pour cette réponse")

    score = old.score
    max_score = old.max_score
    evidence = {"previous_decision": old.id, "note": body.note}
    if body.feedback is not None:
        evidence["teacher_feedback"] = body.feedback.strip()
    elif "teacher_feedback" in (old.evidence_json or {}):
        evidence["teacher_feedback"] = old.evidence_json["teacher_feedback"]
    if body.action == "set_score":
        if body.score is None:
            raise HTTPException(422, "score requis")
        score = min(max(0.0, body.score), old.max_score)
    elif body.action == "set_ratio":
        if body.ratio is None:
            raise HTTPException(422, "ratio requis")
        score = min(max(0.0, body.ratio), 1.0) * old.max_score
    elif body.action == "cancel_item":
        # question annulée : hors barème (numérateur ET dénominateur, § barème)
        score = 0.0
        max_score = 0.0
    elif body.action == "set_cells":
        # validation case par case : le barème se recalcule tout seul depuis les
        # crédits du professeur (1 juste, 0,5 demi-point, 0 faux) — leur SOMME
        # est le score, sur un maximum d'une unité par case.
        if body.cell_verdicts is None:
            raise HTTPException(422, "cell_verdicts requis")
        item = db.get(CopyItem, resp.copy_item_id)
        verdicts = [min(1.0, max(0.0, float(v))) for v in body.cell_verdicts]
        if item and item.response_type == "checkbox_grid":
            # grille cochée : une ligne = une « case ». Verdicts LIGNE PAR LIGNE.
            rows = ((item.grading_json or {}).get("rows")
                    or (item.expected_json or {}).get("rows") or [])
            if len(verdicts) != len(rows):
                raise HTTPException(422, "nombre de lignes incohérent avec l'exercice")
            score = float(sum(verdicts))
            max_score = float(len(verdicts))
            evidence["cell_verdicts"] = verdicts
            # réécrit la SÉLECTION par ligne (juste → bonne colonne, faux → une
            # autre) pour que les marques d'overlay (dérivées de grid_selected)
            # restent cohérentes avec la note. Attempt « teacher » = le plus récent.
            if resp.zone_id:
                ncols = max(1, len((item.grading_json or {}).get("cols") or []))
                grid_sel = [r.get("correct") if v >= 1.0
                            else ((int(r.get("correct", 0)) + 1) % ncols)
                            for r, v in zip(rows, verdicts)]
                db.add(OcrAttempt(zone_id=resp.zone_id, provider="teacher",
                                  raw_json={"grid_selected": grid_sel}, confidence=1.0))
        else:
            flat = [c for row in ((item.expected_json or {}).get("cells") or [])
                    for c in row if not c.get("given")] if item else []
            if len(verdicts) != len(flat):
                raise HTTPException(422, "nombre de cases incohérent avec l'exercice")
            score = float(sum(verdicts))
            max_score = float(len(verdicts))
            evidence["cell_verdicts"] = verdicts
            # réécrit le texte de CHAQUE case selon le verdict (juste → valeur
            # canonique, faux → vide) pour que la marque imprimée par l'overlay
            # reste cohérente avec la note, ET joint les CRÉDITS bruts : un
            # demi-point ne peut pas s'exprimer par un texte de cellule réécrit,
            # c'est donc `cell_credits` qui fait foi (cf. grading.cell_marks).
            # Attempt « teacher » : devient le plus récent, fait foi.
            if resp.zone_id:
                corrected = [grading.cell_reference_text(c) if v >= 1.0 else ""
                             for c, v in zip(flat, verdicts)]
                db.add(OcrAttempt(zone_id=resp.zone_id, provider="teacher",
                                  raw_json={"cells": corrected,
                                            "cell_credits": verdicts}, confidence=1.0))
    if body.corrected_text is not None:
        resp.final_text = body.corrected_text

    new = GradingDecision(response_id=resp.id, source="teacher",
                          score=score, max_score=max_score,
                          confidence=1.0, tier="D",
                          reason_code=f"teacher_{body.action}", status="validated",
                          evidence_json=evidence)
    old.status = "revised"
    db.add(new)
    review = _open_review_for_response(db, resp.id)
    if review is not None:
        review.resolution = body.action
        review.note = body.note
        review.resolved_at = datetime.now(timezone.utc)
    db.commit()

    if review is not None:
        # Dernière revue ouverte du lot tranchée : on enchaîne directement sur
        # la finalisation et les copies corrigées, sans réclamer un clic
        # professeur supplémentaire qui ne faisait que confirmer des notes
        # déjà closes (halte « Valider la correction » supprimée, 02/09).
        item = db.get(CopyItem, resp.copy_item_id)
        copy = db.get(Copy, item.copy_id) if item else None
        if copy is not None and not _pending_reviews_query(db, copy.assessment_id).count():
            batch = (db.query(ScanBatch).filter_by(assessment_id=copy.assessment_id)
                    .order_by(ScanBatch.created_at.desc()).first())
            if batch is not None:
                try:
                    finalize_batch(db, batch)
                except FinalizeInProgress:
                    db.rollback()
                except Exception as e:
                    db.rollback()
                    batch = db.get(ScanBatch, batch.id)
                    if batch is not None:
                        batch.error = str(e)
                        db.commit()
    return {"ok": True}


@router.post("/responses/{response_id}/resolve")
def resolve_response(response_id: str, body: ResolveIn, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    """Corrige/ajuste une réponse par son id — voie de la relecture « toutes les
    réponses » (le professeur reste maître de la note, même sans revue ouverte)."""
    resp = db.get(StudentResponse, response_id)
    if not resp:
        raise HTTPException(404, "Réponse introuvable")
    return _apply_resolution(db, resp, body)


@router.post("/batches/{batch_id}/retry")
def retry_batch(batch_id: str, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """Relance un lot bloqué — bouton de déblocage côté professeur (§ « proposer
    une action quand la pipeline est bloquée »). Choisit AUTOMATIQUEMENT quoi
    reprendre selon l'endroit du blocage :

    - blocage après la validation (résultats acquis, seuls les overlays ont
      échoué) → régénère uniquement les copies corrigées, sans refaire l'OCR ;
    - blocage plus tôt (lecture/correction interrompue) → relance `process_batch`,
      idempotent : il ne re-corrige pas une réponse déjà notée et reprend où il
      s'était arrêté.
    """
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    if _is_running(b.id):
        # déjà en cours : ne pas lancer une 2e lecture en parallèle
        return {"ok": True, "status": b.status, "already_running": True}
    b.error = None
    db.commit()
    progress = b.progress_json or {}
    if b.status == "overlay_ready":
        # Lot TERMINÉ (copies corrigées prêtes) : une erreur résiduelle (ex. une
        # finalisation concurrente perdante) est simplement effacée — surtout
        # pas de `process_batch`, qui reprendrait toute la lecture. Seule
        # exception : des corrections affinées pas encore reportées sur
        # l'overlay (régénération échouée ou interrompue) — on le régénère.
        if refine.overlay_stale(b):
            tasks.add_task(_run_build_overlays, b.id)
    elif "finalized" in progress:
        tasks.add_task(_run_build_overlays, b.id)
    elif (_pending_reviews_query(db, b.assessment_id)
          .filter(GradingDecision.reason_code == "llm_unavailable").count()):
        # Reprise ciblée : les lectures OCR et les décisions déterministes sont
        # déjà acquises. `grade_stored_responses` ne remet en file que les tâches
        # LLM indisponibles, sans re-rastériser ni relire les scans.
        tasks.add_task(_run_grading, b.id)
    else:
        tasks.add_task(_run_pipeline, b.id)
    return {"ok": True, "status": b.status}


@router.post("/batches/{batch_id}/ocr/fallback-mathpix")
def fallback_mathpix(batch_id: str, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """Lot en attente du Mac depuis trop longtemps : abandonne la lecture locale et relit le lot avec
    Mathpix en ligne (comportement d'avant la lecture multicouche). Seulement avant toute réponse écrite."""
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    if b.status != "ocr_local_pending":
        raise HTTPException(409, "Ce lot n'attend pas la lecture locale")
    if _is_running(b.id):
        return {"ok": True, "already_running": True}
    cancelled = ocr_cascade.cancel_local(db, b)
    b.error = None
    db.commit()
    tasks.add_task(_run_pipeline_mathpix, b.id)
    return {"ok": True, "cancelled_crops": cancelled}


@router.delete("/batches/{batch_id}")
def reset_batch(batch_id: str, db: Session = Depends(get_db)):
    """« Effacer la correction » / « Recommencer » : supprime définitivement ce
    lot de scans et TOUT ce qui en dérive (réponses, décisions, revues, notes,
    images recadrées, scan original, overlays) et remet les copies à « generated ».
    Le sujet réapparaît « en attente de scan », prêt pour un nouveau dépôt propre.
    Réservé à la correction du professeur ; identique à la suppression de l'onglet
    Paramètres → Données (services.data_admin.delete_scan_batch)."""
    from ..services import data_admin

    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    result = data_admin.delete_scan_batch(db, b)
    db.commit()
    return {"ok": True, **result}


@router.post("/batches/{batch_id}/finalize")
def finalize(batch_id: str, db: Session = Depends(get_db)):
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    try:
        result = finalize_batch(db, b)
    except (ValueError, FinalizeInProgress) as e:
        raise HTTPException(409, str(e))
    db.commit()
    return result


class BatchFlagsIn(BaseModel):
    overlay_printed: bool | None = None
    overlay_distributed: bool | None = None
    wave: int = 0


@router.patch("/batches/{batch_id}")
def update_batch_flags(batch_id: str, body: BatchFlagsIn, db: Session = Depends(get_db)):
    """Suivi manuel post-overlay : la distribution, et « Overlay imprimé » quand
    l'impression a eu lieu hors de l'application (routers.printing le pose seul
    après un envoi CUPS réussi), ou son annulation après une coche par erreur."""
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    if body.overlay_printed is False:
        distributed = ((b.waves_json or {}).get(str(body.wave)) or {}).get("distributed") \
            if body.wave else b.overlay_distributed
        if distributed:
            raise HTTPException(409, "Annulez d’abord la distribution de ces copies")
        late_copies.mark_wave_printed(db, b.assessment_id, body.wave, printed=False)
        db.flush(); db.refresh(b)
    if body.overlay_printed:
        # mêmes conditions que la vue : la première vague reste imprimable pendant
        # la correction d'une copie tardive, une vague tardive a son propre overlay
        if body.wave:
            ready = late_copies.wave_overlay_ready(db, b, body.wave)
        else:
            assessment = db.get(Assessment, b.assessment_id)
            ready = b.status == "overlay_ready" or bool(
                b.overlay_wave and assessment and assessment.status == "finalized")
        if not ready or b.refine_rev > b.overlay_rev:
            raise HTTPException(409, "L’overlay doit être à jour pour être marqué imprimé")
        late_copies.mark_wave_printed(db, b.assessment_id, body.wave)
        db.flush(); db.refresh(b)
    if body.overlay_distributed is not None:
        if body.wave:
            late_copies.set_wave_state(b, body.wave, distributed=body.overlay_distributed)
        else:
            b.overlay_distributed = body.overlay_distributed
    db.commit()
    return _batch_view(db, b)


@router.post("/batches/{batch_id}/archive")
def archive_batch(batch_id: str, db: Session = Depends(get_db)):
    """Range le lot (menu ⋮) : il quitte Corrections et le tableau de bord, rien n'est
    effacé. Les lots terminés intouchés 14 jours y vont seuls (services.batch_archive)."""
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    if _is_running(b.id):
        raise HTTPException(409, "Correction en cours : attendez la fin pour archiver ce lot")
    batch_archive.archive(b)
    db.commit()
    return _batch_view(db, b)


@router.post("/batches/{batch_id}/unarchive")
def unarchive_batch(batch_id: str, db: Session = Depends(get_db)):
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    batch_archive.unarchive(b)
    db.commit()
    return _batch_view(db, b)


# ------------------------------------------------- doubles corrections
#
# Une nouvelle version d'une copie déjà notée ne remplace jamais rien seule : le
# professeur compare les deux feuilles et choisit (services.late_copies).

@router.get("/batches/{batch_id}/conflicts")
def list_conflicts(batch_id: str, db: Session = Depends(get_db)):
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    return late_copies.list_conflicts(db, b)


class ConflictResolveIn(BaseModel):
    action: str   # keep_old | keep_new


@router.post("/batches/{batch_id}/conflicts/{scanned_page_id}/resolve")
def resolve_conflict(batch_id: str, scanned_page_id: str, body: ConflictResolveIn,
                     tasks: BackgroundTasks, db: Session = Depends(get_db),
                     user: User = Depends(current_user)):
    b = db.get(ScanBatch, batch_id)
    row = db.get(ScannedPage, scanned_page_id)
    if not b or not row or row.batch_id != b.id or row.status != "conflict":
        raise HTTPException(404, "Double correction introuvable (déjà résolue ?)")
    if body.action == "keep_old":
        late_copies.keep_existing(db, b, row, actor_id=user.id)
        db.commit()
        if b.status == "overlay_ready":
            tasks.add_task(_run_build_overlays, b.id)
    elif body.action == "keep_new":
        late_copies.replace_existing(db, b, row, actor_id=user.id)
        db.commit()
        tasks.add_task(_run_pipeline, b.id)
    else:
        raise HTTPException(422, "action inconnue")
    return _batch_view(db, b)


# ------------------------------------------------- affiner la correction
#
# Lot terminé, overlay prêt à imprimer : le professeur relit chaque copie
# scannée AVEC son overlay et corrige une note en réécrivant la réponse de
# l'élève (services.refine). Les modifications marquent l'overlay « à
# régénérer » ; la régénération reconstruit tout le lot à l'identique, seules
# les pages des copies affinées changent.

def _refinable_batch(db: Session, batch_id: str) -> ScanBatch:
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    if not refine.batch_is_refinable(b):
        raise HTTPException(409, "La correction de ce lot n'est pas encore terminée")
    return b


def _refine_status(db: Session, b: ScanBatch) -> dict:
    db.refresh(b)   # sessions sans expire_on_commit : relire les compteurs
    return {"stale": refine.overlay_stale(b), "rebuilding": _is_running(b.id),
            "error": b.error, "overlay_printed": b.overlay_printed,
            # erreurs de lecture signalées sur le lot (et faux positifs) : remontées au professeur
            "reading_errors": review_log.batch_reading_errors(db, b.id)}


def _copy_batch(db: Session, copy: Copy) -> ScanBatch:
    """Lot de scans (le plus récent) de la copie, affinable."""
    b = (db.query(ScanBatch).filter_by(assessment_id=copy.assessment_id)
         .order_by(ScanBatch.created_at.desc()).first())
    if not b:
        raise HTTPException(404, "Aucun lot de scans pour cette copie")
    if not refine.batch_is_refinable(b):
        raise HTTPException(409, "La correction de ce lot n'est pas encore terminée")
    return b


def _refine_response(db: Session, response_id: str):
    resp = db.get(StudentResponse, response_id)
    item = db.get(CopyItem, resp.copy_item_id) if resp else None
    copy = db.get(Copy, item.copy_id) if item else None
    if not copy:
        raise HTTPException(404, "Réponse introuvable")
    return resp, item, copy, _copy_batch(db, copy)


@router.get("/batches/{batch_id}/refine")
def refine_overview(batch_id: str, db: Session = Depends(get_db), wave: int | None = None):
    """Copies scannées du lot (ordre de la pile), pages et réponses cliquables."""
    b = _refinable_batch(db, batch_id)
    return {**refine.batch_overview(db, b, wave), **_refine_status(db, b)}


@router.get("/batches/{batch_id}/refine/status")
def refine_status(batch_id: str, db: Session = Depends(get_db)):
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    return _refine_status(db, b)


@router.post("/batches/{batch_id}/refine/regenerate")
def refine_regenerate(batch_id: str, db: Session = Depends(get_db)):
    """Régénère l'overlay (et l'aperçu copie + overlay) du lot, en tâche de fond
    — une classe entière dépasse le délai du proxy du NAS. L'état se suit par
    `/refine/status` : terminé quand rien ne tourne et que rien n'est périmé."""
    b = _refinable_batch(db, batch_id)
    _start_overlay_rebuild(b.id)
    return {**_refine_status(db, b), "rebuilding": True}


@router.get("/refine/copies/{copy_id}")
def refine_copy(copy_id: str, db: Session = Depends(get_db)):
    copy = db.get(Copy, copy_id)
    if not copy:
        raise HTTPException(404)
    view = refine.single_copy_view(db, _copy_batch(db, copy), copy)
    if view is None:
        raise HTTPException(404, "Copie non scannée")
    # appréciation rédigée (fenêtre Appréciations) : son aperçu dans le panneau d'Affiner
    detail = (copy.appreciation_json or {}).get("detail") or {}
    view["appreciation"] = detail.get("paragraphs") or None
    view["appreciation_key"] = (hashlib.sha1(json.dumps(detail, sort_keys=True, default=str)
                                             .encode()).hexdigest()[:12] if detail.get("paragraphs") else None)
    return view


@router.get("/copies/{copy_id}/appreciation.png")
def appreciation_preview(copy_id: str, w: int = 800, db: Session = Depends(get_db)):
    """La page d'appréciation de la copie, telle qu'elle s'imprime, en image."""
    from ..services import handwritten
    copy = db.get(Copy, copy_id)
    detail = ((copy.appreciation_json or {}).get("detail") or {}) if copy else {}
    if not detail.get("paragraphs"):
        raise HTTPException(404, "Aucune appréciation rédigée")
    png = handwritten.page_png(detail, handwritten.seed_for(copy.id), w)
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/refine/copies/{copy_id}/pages/{page_id}/preview")
def refine_page_preview(copy_id: str, page_id: str, v: str | None = None,
                        db: Session = Depends(get_db)):
    """Page scannée + overlay, rendue depuis l'état courant (JPEG). `v` : version
    attendue (copy_view) — réponse alors cachable sans limite, la version
    changeant dès que la page change."""
    copy = db.get(Copy, copy_id)
    if not copy:
        raise HTTPException(404)
    out = refine.page_preview(db, _copy_batch(db, copy), copy, page_id)
    if out is None:
        raise HTTPException(404, "Page sans correction")
    jpeg, version = out
    cache = "private, max-age=86400, immutable" if v == version else "no-store"
    return Response(content=jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": cache, "X-Page-Version": version})


@router.get("/refine/responses/{response_id}")
def refine_response_detail(response_id: str, db: Session = Depends(get_db)):
    """Réponse cliquée : énoncé de correction, réponse lue, note, et l'éditeur
    à proposer (`edit_kind`) avec ses libellés (choix, lignes, colonnes...)."""
    resp, item, copy, _ = _refine_response(db, response_id)
    return _response_detail(db, resp, item, copy)


def _response_detail(db: Session, resp: StudentResponse, item: CopyItem, copy: Copy) -> dict:
    student = db.get(Student, copy.student_id)
    detail = _review_unit(db, resp, item, copy, student,
                          review=_open_review_for_response(db, resp.id))
    policy, expected = item.grading_json or {}, item.expected_json or {}
    kind = refine.edit_kind(item)
    detail.update({"edit_kind": kind, "answer": refine.current_answer(db, resp, item),
                   "choices": [], "grid": None, "matching": None})
    if kind == "qcm":
        detail["choices"] = policy.get("choices") or []
    elif kind == "grid":
        rows = policy.get("rows") or expected.get("rows") or []
        detail["grid"] = {"rows": [str(r.get("label", "")) for r in rows],
                          "correct": [r.get("correct") for r in rows],
                          "cols": policy.get("cols") or expected.get("cols") or []}
    elif kind == "matching":
        detail["matching"] = {"left": policy.get("left") or expected.get("left") or [],
                              "right": policy.get("right") or expected.get("right") or [],
                              "pairs": expected.get("pairs") or []}
    return detail


class RefineAnswerIn(BaseModel):
    # grille : une ligne peut valoir une liste de colonnes (double coche)
    selected_choices: list[int | list[int]] | None = None
    selected_pairs: list[list[int]] | None = None
    cells: list[str] | None = None
    text: str | None = None
    # le professeur signale (True, défaut) ou non une ERREUR DE LECTURE de la machine
    reading_error: bool | None = None


def _reading_flag(ev) -> dict | None:
    """Ce que le journal a retenu d'une modification : erreur de lecture, faux positif."""
    if ev is None:
        return None
    return {"reading_error": bool(ev.reading_error), "false_positive": bool(ev.false_positive),
            "prior_provider": ev.prior_provider, "prior_confidence": ev.prior_confidence}


def _after_refine(db: Session, batch: ScanBatch, copy: Copy, extra: dict) -> dict:
    late_copies.note_refined(db, batch, copy)
    db.commit()
    return {**extra, "copy": refine.single_copy_view(db, batch, copy),
            **_refine_status(db, batch)}


@router.post("/refine/responses/{response_id}/answer")
def refine_answer(response_id: str, body: RefineAnswerIn,
                  db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Réécrit la réponse de l'élève et la renote (moteur déterministe), puis
    reconsolide la copie. Renvoie la copie à jour (nouvelles versions de page)."""
    resp, item, copy, batch = _refine_response(db, response_id)
    zone = db.get(ResponseZone, resp.zone_id) if resp.zone_id else None
    if zone is None:
        raise HTTPException(409, "Réponse non scannée")
    before = review_log.snapshot(db, resp, item, zone, copy)
    try:
        out = refine.apply_answer(db, resp, item, zone, body.model_dump())
        refine.refresh_copy(db, copy, item, out["decision"])
        refine.mark_changed(db, batch.id)
        db.flush()
        ev = review_log.record(db, stage="refine", action="answer", resp=resp, item=item, zone=zone,
                               copy=copy, batch=batch, before=before,
                               after=review_log.snapshot(db, resp, item, zone, copy),
                               user_id=getattr(user, "id", None), reading_error=body.reading_error)
        db.commit()
    except refine.RefineError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    return _after_refine(db, batch, copy,
                         {"uncertain": out["uncertain"], "reason": out["reason"],
                          "reading_flag": _reading_flag(ev)})


class RefinePointsIn(BaseModel):
    points: float


class RefineFeedbackIn(BaseModel):
    feedback: str


@router.post("/refine/responses/{response_id}/feedback")
def refine_feedback(response_id: str, body: RefineFeedbackIn,
                    db: Session = Depends(get_db), user: User = Depends(current_user)):
    resp, item, copy, batch = _refine_response(db, response_id)
    old = refine._latest_decision(db, resp.id)
    if not old:
        raise HTTPException(404, "Aucune décision à modifier")
    zone = db.get(ResponseZone, resp.zone_id) if resp.zone_id else None
    before = review_log.snapshot(db, resp, item, zone, copy) if zone else None
    evidence = {**(old.evidence_json or {}), "teacher_feedback": body.feedback.strip()}
    decision = refine._record_teacher_decision(db, resp, score=old.score, max_score=old.max_score,
        reason_code=old.reason_code, evidence=evidence)
    refine.mark_changed(db, batch.id)
    if zone:
        review_log.record(db, stage="refine", action="feedback", resp=resp, item=item, zone=zone,
                          copy=copy, batch=batch, before=before,
                          after=review_log.snapshot(db, resp, item, zone, copy),
                          user_id=getattr(user, "id", None))
    db.commit()
    return _after_refine(db, batch, copy, {"uncertain": False, "reason": decision.reason_code})


@router.post("/refine/responses/{response_id}/points")
def refine_points(response_id: str, body: RefinePointsIn,
                  db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Note directe (points de barème) — raisonnements, tracés, ou réponse que
    le moteur ne sait pas reconnaître."""
    resp, item, copy, batch = _refine_response(db, response_id)
    bareme = scoring.item_bareme(item.grading_json, item.response_type)
    if not bareme:
        raise HTTPException(422, "Exercice sans barème")
    zone = db.get(ResponseZone, resp.zone_id) if resp.zone_id else None
    before = review_log.snapshot(db, resp, item, zone, copy) if zone else None
    try:
        decision = refine.apply_points(db, resp, item, body.points / bareme)
        refine.refresh_copy(db, copy, item, decision)
        refine.mark_changed(db, batch.id)
        db.flush()
        if zone is not None:
            review_log.record(db, stage="refine", action="points", resp=resp, item=item, zone=zone,
                              copy=copy, batch=batch, before=before,
                              after=review_log.snapshot(db, resp, item, zone, copy),
                              user_id=getattr(user, "id", None))
        db.commit()
    except refine.RefineError as e:
        db.rollback()
        raise HTTPException(422, str(e))
    return _after_refine(db, batch, copy, {"uncertain": False, "reason": "teacher_set_ratio"})


# --------------------------------------------------- revue manuelle avant la correction
#
# Même fenêtre qu'Affiner, ouverte depuis la fin d'OCRiser : le professeur vérifie
# chaque copie (scan à gauche, squelette de ce qui part en correction à droite) et
# corrige une lecture (OCR, coches, liaisons) AVANT toute note. Chaque modification
# est journalisée (services.review_log). « Lancer la correction » = ocr/complete.

def _review_batch(db: Session, batch_id: str) -> ScanBatch:
    b = db.get(ScanBatch, batch_id)
    if not b:
        raise HTTPException(404)
    if "ocr_complete" not in (b.progress_json or {}):
        raise HTTPException(409, "Les copies de ce lot ne sont pas encore lues")
    return b


@router.get("/batches/{batch_id}/review")
def review_overview(batch_id: str, db: Session = Depends(get_db), wave: int | None = None):
    """Copies lues du lot, dans l'ordre de la pile."""
    b = _review_batch(db, batch_id)
    out = refine.batch_overview(db, b, wave)
    out["remaining_ocr"] = sum(pending_ocr_units(db, b.assessment_id).values())
    out["status"] = b.status
    out["reading_errors"] = review_log.batch_reading_errors(db, b.id)
    return out


def _review_copy_view(db: Session, copy: Copy, batch: ScanBatch) -> dict:
    student = db.get(Student, copy.student_id)
    positions = _scan_page_positions_for(db, batch)
    pages = sorted((p for p in skeleton_service.copy_pages(db, copy)),
                   key=lambda p: (positions.get(p.id, 10 ** 6), p.page_no))
    derived = settings.data_dir / "assessments" / copy.assessment_id / "scans" / "derived"
    out = []
    for p in pages:
        sk = skeleton_service.page_view(db, copy, p.id)
        if not sk["zones"]:
            continue
        out.append({
            "page_id": p.id, "index": len(out), "page_no": p.page_no, "version": "scan",
            "has_scan": (derived / f"page-{p.id}.png").exists(),
            "skeleton": sk,
            "zones": [{"response_id": z["response_id"], "sequence": z["sequence"],
                       "response_type": z["response_type"],
                       "points": z.get("points", 0.0), "bareme": z.get("bareme", 0.0),
                       "full": False,
                       "rect": {"x": z["rect"]["x"] / sk["width"], "y": z["rect"]["y"] / sk["height"],
                                "w": z["rect"]["w"] / sk["width"], "h": z["rect"]["h"] / sk["height"]}}
                      for z in sk["zones"]],
        })
    return {"copy_id": copy.id, "student": student.name if student else "?", "note": None,
            "points": None, "pages": out}


def _scan_page_positions_for(db: Session, batch: ScanBatch) -> dict[str, int]:
    return {page_id: idx for page_id, idx in
            db.query(ScannedPage.page_id, ScannedPage.source_index)
              .filter(ScannedPage.batch_id == batch.id, ScannedPage.status == "registered",
                      ScannedPage.page_id.is_not(None)).all()}


def _review_copy_batch(db: Session, copy: Copy) -> ScanBatch:
    b = (db.query(ScanBatch).filter_by(assessment_id=copy.assessment_id)
         .order_by(ScanBatch.created_at.desc()).first())
    if not b:
        raise HTTPException(404, "Aucun lot de scans pour cette copie")
    return b


@router.get("/review/copies/{copy_id}")
def review_copy(copy_id: str, db: Session = Depends(get_db)):
    copy = db.get(Copy, copy_id)
    if not copy:
        raise HTTPException(404)
    return _review_copy_view(db, copy, _review_copy_batch(db, copy))


_SCAN_JPEG: dict[tuple[str, float], bytes] = {}


@router.get("/review/pages/{page_id}/scan")
def review_page_scan(page_id: str, db: Session = Depends(get_db)):
    """Page scannée recalée, sans aucune marque (JPEG réduit, mis en cache)."""
    page = db.get(DocumentPage, page_id)
    copy = db.get(Copy, page.copy_id) if page else None
    if not copy:
        raise HTTPException(404)
    path = (settings.data_dir / "assessments" / copy.assessment_id / "scans" / "derived"
            / f"page-{page_id}.png")
    if not path.exists():
        raise HTTPException(404, "Scan indisponible")
    key = (str(path), path.stat().st_mtime)
    jpeg = _SCAN_JPEG.get(key)
    if jpeg is None:
        import cv2
        img = cv2.imread(str(path))
        scale = min(1.0, 1400 / img.shape[0])
        if scale < 1:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        jpeg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
        if len(_SCAN_JPEG) > 64:
            _SCAN_JPEG.clear()
        _SCAN_JPEG[key] = jpeg
    return Response(content=jpeg, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=3600"})


def _review_response(db: Session, response_id: str):
    resp = db.get(StudentResponse, response_id)
    item = db.get(CopyItem, resp.copy_item_id) if resp else None
    copy = db.get(Copy, item.copy_id) if item else None
    if not copy or not resp.zone_id:
        raise HTTPException(404, "Réponse introuvable")
    return resp, item, copy, _review_copy_batch(db, copy)


@router.get("/review/responses/{response_id}")
def review_response_detail(response_id: str, db: Session = Depends(get_db)):
    resp, item, copy, _ = _review_response(db, response_id)
    return _response_detail(db, resp, item, copy)


@router.post("/review/responses/{response_id}/answer")
def review_answer(response_id: str, body: RefineAnswerIn,
                  db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """Corrige ce que la lecture a vu (texte, cases d'un tableau, coches, liaisons),
    AVANT toute note : écrit une lecture `teacher_ocr`, comme OCRiser, et journalise."""
    resp, item, copy, batch = _review_response(db, response_id)
    zone = db.get(ResponseZone, resp.zone_id)
    kind = refine.edit_kind(item)
    before = review_log.snapshot(db, resp, item, zone, copy)
    current = refine.current_answer(db, resp, item)
    if kind == "points":
        raise HTTPException(422, "Cette réponse se note après la correction (Affiner)")
    if kind in ("qcm", "grid"):
        if body.selected_choices is None:
            raise HTTPException(422, "Cases cochées manquantes")
        update_ocr_reading(resp.id, OcrReadingIn(selected_choices=body.selected_choices), db, user)
    elif kind == "matching":
        if body.selected_pairs is None:
            raise HTTPException(422, "Liaisons manquantes")
        update_ocr_reading(resp.id, OcrReadingIn(selected_pairs=body.selected_pairs), db, user)
    elif kind == "cells":
        if body.cells is None:
            raise HTTPException(422, "Cases du tableau manquantes")
        old = list(current.get("cells") or [])
        for k, value in enumerate(body.cells):
            if k >= len(old) or str(old[k] or "") != str(value or ""):
                update_ocr_reading(resp.id, OcrReadingIn(text=value or "", latex=value or "",
                                                         cell_index=k), db, user)
    else:
        if body.text is None:
            raise HTTPException(422, "Réponse manquante")
        update_ocr_reading(resp.id, OcrReadingIn(text=body.text, latex=body.text), db, user)
    db.expire_all()
    resp, item, copy, batch = _review_response(db, response_id)
    zone = db.get(ResponseZone, resp.zone_id)
    ev = review_log.record(db, stage="pre_correction", action="answer", resp=resp, item=item,
                           zone=zone, copy=copy, batch=batch, before=before,
                           after=review_log.snapshot(db, resp, item, zone, copy),
                           user_id=getattr(user, "id", None), reading_error=body.reading_error)
    db.commit()
    return {"uncertain": False, "reason": "teacher_ocr", "stale": False, "rebuilding": False,
            "error": None, "overlay_printed": False, "reading_flag": _reading_flag(ev),
            "reading_errors": review_log.batch_reading_errors(db, batch.id),
            "copy": _review_copy_view(db, copy, batch),
            "remaining_ocr": sum(pending_ocr_units(db, copy.assessment_id).values())}


# --------------------------------------------------- résolution des scans bloqués
#
# Une page dont le QR/les fiduciels sont illisibles garde sa PLACE dans le flux
# (overlay « Non identifié », cf. services.pipeline.build_overlays) afin de ne
# jamais décaler les copies physiques suivantes lors de la réimpression des
# overlays — mais elle reste sans élève tant que le professeur ne la résout
# pas. Les DOUBLONS (page déjà lue par ailleurs dans le lot) ne sont jamais
# remontés ici : aucune information perdue, rien à décider.

@router.get("/problems")
def list_scan_problems(db: Session = Depends(get_db)):
    """Pages scannées jamais identifiées, toujours en attente d'une décision du
    professeur — alimente la modale globale (démarrage de l'app + dès qu'un
    problème apparaît)."""
    rows = (db.query(ScannedPage)
            .filter(ScannedPage.status == "blocked", ScannedPage.dismissed.is_(False),
                    ScannedPage.manual_page_id.is_(None))
            .order_by(ScannedPage.batch_id, ScannedPage.source_index).all())
    out = []
    for sp in rows:
        batch = db.get(ScanBatch, sp.batch_id)
        if not batch:
            continue
        assessment = db.get(Assessment, batch.assessment_id)
        cls = db.get(SchoolClass, assessment.class_id) if assessment else None
        out.append({
            "id": sp.id, "batch_id": batch.id, "source_index": sp.source_index,
            "assessment_id": batch.assessment_id,
            "assessment_title": assessment.title if assessment else "?",
            "class_id": assessment.class_id if assessment else None,
            "class_name": cls.name if cls else "?",
            "warnings": (sp.quality_json or {}).get("warnings") or [],
            "image": f"/api/scans/scanned-pages/{sp.id}/image",
        })
    return out


@router.get("/scanned-pages/{scanned_page_id}/image")
def scanned_page_image(scanned_page_id: str, db: Session = Depends(get_db)):
    """Aperçu brut d'une page scannée (indexé par POSITION, sans identité) —
    la SEULE façon pour le professeur de reconnaître à l'œil une page bloquée."""
    sp = db.get(ScannedPage, scanned_page_id)
    if not sp:
        raise HTTPException(404)
    batch = db.get(ScanBatch, sp.batch_id)
    if not batch:
        raise HTTPException(404)
    path = (settings.data_dir / "assessments" / batch.assessment_id / "scans"
            / "derived" / f"source-{sp.source_index}.png")
    if not path.exists():
        raise HTTPException(404, "Aperçu indisponible")
    return FileResponse(path, media_type="image/png")


class ScanProblemResolveIn(BaseModel):
    action: str                      # link | dismiss
    assessment_id: str | None = None
    student_id: str | None = None
    page_no: int = 1


def _schedule_reprocess(tasks: BackgroundTasks, batch: ScanBatch) -> None:
    """Reprend un lot après résolution d'une page bloquée : régénère seulement
    les copies corrigées si le lot était déjà finalisé (résultats acquis),
    sinon relance la pipeline complète — idempotente, elle ne refait pas ce qui
    est déjà noté (cf. `retry_batch`)."""
    if "finalized" in (batch.progress_json or {}):
        tasks.add_task(_run_build_overlays, batch.id)
    else:
        tasks.add_task(_run_pipeline, batch.id)


@router.post("/scanned-pages/{scanned_page_id}/resolve")
def resolve_scan_problem(scanned_page_id: str, body: ScanProblemResolveIn,
                         tasks: BackgroundTasks, db: Session = Depends(get_db),
                         user: User = Depends(current_user)):
    sp = db.get(ScannedPage, scanned_page_id)
    if (not sp or sp.status != "blocked" or sp.dismissed or sp.manual_page_id):
        raise HTTPException(404, "Page à résoudre introuvable (déjà traitée ?)")
    batch = db.get(ScanBatch, sp.batch_id)
    if not batch:
        raise HTTPException(404)

    if body.action == "dismiss":
        # Le professeur affirme que cette page n'a jamais été une vraie copie
        # (mauvais feuillet, page blanche happée par l'ADF...) : elle sort du
        # flux, l'invariant de position ne l'attend plus (cf. build_overlays).
        sp.dismissed = True
        db.commit()
        _schedule_reprocess(tasks, batch)
        return {"ok": True}

    if body.action != "link":
        raise HTTPException(422, "action inconnue")
    if not body.assessment_id or not body.student_id:
        raise HTTPException(422, "sujet et élève requis")

    copy = (db.query(Copy).filter_by(assessment_id=body.assessment_id,
                                     student_id=body.student_id).first())
    if not copy:
        raise HTTPException(404, "Aucune copie pour cet élève sur ce sujet")
    dp = (db.query(DocumentPage).filter_by(copy_id=copy.id, page_no=body.page_no or 1)
          .order_by(DocumentPage.side).first())
    if not dp:
        raise HTTPException(404, "Page introuvable pour cette copie")

    if body.assessment_id == batch.assessment_id:
        # Le sujet du lot était le bon : il ne manquait que l'élève.
        sp.manual_page_id = dp.id
        if sp.wave:
            # Page d'un enchaînement tardif : elle reste à lire et à corriger.
            late_copies.rewind_progress(batch)
        db.commit()
        _schedule_reprocess(tasks, batch)
        return {"ok": True}

    # Le professeur corrige aussi le SUJET : cette page a atterri dans le
    # mauvais lot (dépôt en vrac mélangeant plusieurs sujets, cf.
    # services.sandbox). `process_batch` n'indexe que les pages du sujet de SON
    # propre lot : on relocalise donc l'image dans le bon lot plutôt que de
    # forcer une identité qu'il ne pourrait jamais reconnaître, et on retire
    # cette place du lot d'origine (elle n'y a jamais vraiment appartenu).
    from ..services import scan_intake, worker_cv

    src_path = (settings.data_dir / "assessments" / batch.assessment_id / "scans"
                / "derived" / f"source-{sp.source_index}.png")
    if not src_path.exists():
        raise HTTPException(404, "Aperçu de la page indisponible")
    import cv2

    img = cv2.imread(str(src_path))
    target_batch = scan_intake.get_or_create_batch(db, body.assessment_id, user.id)
    target_pdf = (settings.data_dir / "assessments" / body.assessment_id / "scans"
                  / "original" / f"{target_batch.id}.pdf")
    new_index = len(worker_cv.raster_any(str(target_pdf))) if target_pdf.exists() else 0
    scan_intake.append_pages(db, target_batch, body.assessment_id, [img])
    db.add(ScannedPage(batch_id=target_batch.id, source_index=new_index,
                       manual_page_id=dp.id, status="blocked"))
    sp.dismissed = True
    db.commit()
    _schedule_reprocess(tasks, batch)
    _schedule_reprocess(tasks, target_batch)
    return {"ok": True}
