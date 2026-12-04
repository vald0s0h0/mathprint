"""Correction par l'IA sur cette instance, en tâche de fond (MATHPRINT_VAGUE_LOCALE).

Sur le NAS (2026-12-04), la commande vague ne passe plus par le Mac : le moteur
tourne dans le conteneur (`codex exec`, abonnement ChatGPT, moteur
settings.correction_engine). Quand le pipeline laisse des réponses « en attente »
(motif `llm_queued`), il réveille ce travailleur, qui lance `vague.corriger` sur le
devoir : mêmes paquets, même validation, même seuil de confiance, même
finalisation du lot que la vague lancée à la main.

Un seul devoir à la fois (l'abonnement est partagé). La file est durable : ce sont
les décisions `llm_queued` de la base ; le travailleur les relève au démarrage puis
toutes les RESCAN_S. Une fenêtre d'usage épuisée met le moteur en pause une heure ;
un devoir dont aucun paquet n'a pu être écrit attend une heure avant d'être
redemandé.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from ..config import settings
from ..db import SessionLocal

logger = logging.getLogger(__name__)

RESCAN_S = 600
PAUSE = timedelta(hours=1)
# lecture et découpe en cours : la correction attend que le pipeline ait fini
_BUSY = ("uploaded", "split", "identified", "registered", "cropped", "ocr_complete",
         "ocr_confirmed", "ocr_local_pending", "ocr_review_pending")

_wake = threading.Event()
_LOCK = threading.Lock()
_STATE: dict = {"running": None, "message": "", "paused_until": None}
_WANTED: list[str] = []                       # devoirs signalés par le pipeline
_BACKOFF: dict[str, datetime] = {}            # devoir → pas avant
_THREAD: threading.Thread | None = None


def enabled() -> bool:
    return bool(settings.vague_locale) and settings.correction_mode == "commande"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def wake(assessment_id: str | None = None) -> None:
    """Appelé par le pipeline après la notation : le devoir a des réponses à trancher,
    ou des réponses fausses imprévues à diagnostiquer."""
    if not enabled():
        return
    with _LOCK:
        if assessment_id and assessment_id not in _WANTED:
            _WANTED.append(assessment_id)
        if assessment_id:
            _BACKOFF.pop(assessment_id, None)
    _wake.set()


def state_of(assessment_id: str) -> dict | None:
    """État affiché sur la ligne du lot : running (le moteur corrige ce devoir),
    queued (son tour viendra), paused (fenêtre d'usage épuisée). None : pas de
    correction automatique sur cette instance."""
    if not enabled():
        return None
    paused = _STATE.get("paused_until")
    if _STATE.get("running") == assessment_id:
        return {"state": "running", "message": _STATE.get("message") or ""}
    if paused and paused > _now():
        return {"state": "paused", "until": paused.isoformat()}
    later = _BACKOFF.get(assessment_id)
    if later and later > _now():
        return {"state": "paused", "until": later.isoformat()}
    return {"state": "queued"}


def _queued_assessments(db) -> list[str]:
    from ..models import Copy, CopyItem, GradingDecision, StudentResponse
    from .llm_grader import PENDING_REASONS
    rows = (db.query(Copy.assessment_id)
            .join(CopyItem, CopyItem.copy_id == Copy.id)
            .join(StudentResponse, StudentResponse.copy_item_id == CopyItem.id)
            .join(GradingDecision, GradingDecision.response_id == StudentResponse.id)
            .filter(GradingDecision.status == "review_pending",
                    GradingDecision.reason_code.in_(PENDING_REASONS))
            .distinct().all())
    return sorted(r[0] for r in rows)


def _ready(db, assessment_id: str) -> bool:
    from ..models import ScanBatch
    batch = (db.query(ScanBatch).filter_by(assessment_id=assessment_id)
             .order_by(ScanBatch.created_at.desc()).first())
    return batch is None or batch.status not in _BUSY


def _next(db) -> str | None:
    now = _now()
    with _LOCK:
        candidates = list(dict.fromkeys(_WANTED + _queued_assessments(db)))
    for assessment_id in candidates:
        later = _BACKOFF.get(assessment_id)
        if later and later > now:
            continue
        if _ready(db, assessment_id):
            return assessment_id
    return None


def _correct(assessment_id: str) -> None:
    from . import vague

    def log(line: str) -> None:
        _STATE["message"] = line[:160]
        logger.info("correction IA %s : %s", assessment_id[:8], line)

    db = SessionLocal()
    try:
        _STATE.update(running=assessment_id, message="Correction en cours")
        bilan = vague.corriger(db, moteur=settings.correction_engine, devoir=assessment_id, log=log)
        with _LOCK:
            if assessment_id in _WANTED:
                _WANTED.remove(assessment_id)
        if bilan.arret:
            _STATE["paused_until"] = _now() + PAUSE
            logger.warning("Correction IA en pause une heure : %s", bilan.arret)
        elif bilan.echecs and not bilan.paquets:
            _BACKOFF[assessment_id] = _now() + PAUSE
        logger.info("correction IA %s : %s", assessment_id[:8], bilan.texte().replace("\n", " · "))
    except Exception:
        logger.exception("Correction IA du devoir %s", assessment_id)
        db.rollback()
        _BACKOFF[assessment_id] = _now() + PAUSE
    finally:
        _STATE.update(running=None, message="")
        db.close()


def _loop() -> None:
    while True:
        _wake.wait(RESCAN_S)
        _wake.clear()
        paused = _STATE.get("paused_until")
        if paused and paused > _now():
            continue
        _STATE["paused_until"] = None
        while True:
            db = SessionLocal()
            try:
                assessment_id = _next(db)
            except Exception:
                logger.exception("File de la correction IA")
                assessment_id = None
            finally:
                db.close()
            if not assessment_id:
                break
            _correct(assessment_id)
            if _STATE.get("paused_until"):
                break
            time.sleep(1)


def start_worker() -> None:
    """Au démarrage de l'API : relève aussitôt les réponses restées en attente."""
    global _THREAD
    if not enabled() or (_THREAD and _THREAD.is_alive()):
        return
    _THREAD = threading.Thread(target=_loop, name="correction-ia", daemon=True)
    _THREAD.start()
    _wake.set()
