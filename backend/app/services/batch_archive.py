"""Archivage des lots de correction (ScanBatch).

Un lot TERMINÉ (overlay distribué, y compris chaque vague de copies tardives) que
personne n'a manipulé depuis `IDLE_DAYS` jours est archivé seul ; le professeur peut
aussi archiver un lot à la main (menu ⋮ du lot) et le désarchiver. Archiver ne fait
que masquer le lot dans Corrections et le tableau de bord : copies, notes, overlays
et appréciations restent intacts, et le carnet de notes les compte toujours.

« Manipulation » = toute écriture qui change réellement une colonne du lot (statut,
affinage, impression, distribution, vagues…), ou de son sujet (appréciations,
titre…), ou un événement de revue rattaché au lot. L'écouteur `before_flush`
ci-dessous pose alors `touched_at` : aucune route n'a à y penser.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session

from ..models import Assessment, ReviewEvent, ScanBatch, now

logger = logging.getLogger(__name__)

IDLE_DAYS = 14
# colonnes dont le changement n'est pas une manipulation du lot
_UNTRACKED = {"touched_at", "archived_at"}


def _changed(obj, ignore: set[str] = frozenset()) -> bool:
    state = sa_inspect(obj)
    return any(attr.key not in ignore and attr.history.has_changes() for attr in state.attrs)


@event.listens_for(Session, "before_flush")
def _touch_batches(session: Session, _ctx, _instances) -> None:
    stamp = now()
    assessment_ids: set[str] = set()
    batch_ids: set[str] = set()
    for obj in session.dirty:
        if isinstance(obj, ScanBatch):
            if _changed(obj, _UNTRACKED):
                obj.touched_at = stamp
                # copies tardives déposées sur un lot rangé : il revient dans Corrections
                if obj.archived_at is not None and not is_complete(obj):
                    obj.archived_at = None
        elif isinstance(obj, Assessment):
            if _changed(obj):
                assessment_ids.add(obj.id)
    for obj in session.new:
        if isinstance(obj, ReviewEvent) and obj.batch_id:
            batch_ids.add(obj.batch_id)
    if not (assessment_ids or batch_ids):
        return
    with session.no_autoflush:
        q = session.query(ScanBatch)
        rows = []
        if assessment_ids:
            rows += q.filter(ScanBatch.assessment_id.in_(assessment_ids)).all()
        if batch_ids:
            rows += q.filter(ScanBatch.id.in_(batch_ids)).all()
    for b in rows:
        b.touched_at = stamp


def is_complete(b: ScanBatch) -> bool:
    """Terminé = overlay restitué aux élèves, et chaque vague tardive restituée ou close."""
    if b.status != "overlay_ready" or not b.overlay_distributed:
        return False
    for wave, state in (b.waves_json or {}).items():
        if wave == "0" or not isinstance(state, dict):
            continue
        if not (state.get("distributed") or state.get("closed")):
            return False
    return True


def _utc(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def archive(b: ScanBatch) -> None:
    b.archived_at = now()


def unarchive(b: ScanBatch) -> None:
    """Le délai repart de zéro : un lot ressorti n'est pas rangé de nouveau au tick suivant."""
    b.archived_at = None
    b.touched_at = now()


def archive_idle(db: Session, at: datetime | None = None) -> int:
    cutoff = (at or now()) - timedelta(days=IDLE_DAYS)
    count = 0
    for b in (db.query(ScanBatch)
              .filter(ScanBatch.archived_at.is_(None), ScanBatch.overlay_distributed.is_(True),
                      ScanBatch.status == "overlay_ready")
              .all()):
        last = _utc(b.touched_at) or _utc(b.created_at)
        if last and last < cutoff and is_complete(b):
            archive(b)
            count += 1
    if count:
        db.commit()
        logger.info("%d lot(s) terminé(s) archivé(s) après %d jours sans manipulation", count, IDLE_DAYS)
    return count


_CHECK_EVERY_S = 3600
_last_check = 0.0


def maybe_archive_idle(db: Session) -> int:
    """Appelée par la boucle de fond (ocr_cascade.tick) : au plus une passe par heure."""
    global _last_check
    if time.monotonic() - _last_check < _CHECK_EVERY_S:
        return 0
    _last_check = time.monotonic()
    try:
        return archive_idle(db)
    except Exception:
        logger.exception("archivage des lots terminés")
        db.rollback()
        return 0
