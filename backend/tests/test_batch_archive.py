"""Archivage des lots de correction (services.batch_archive) : suivi des manipulations,
archivage automatique des lots terminés intouchés 14 jours, retour d'un lot rangé
quand des copies tardives arrivent."""
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import Base
from app.models import Assessment, ReviewEvent, ScanBatch, SchoolClass, now
from app.services import batch_archive, late_copies


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield session
    session.close()


def _batch(db, **kw) -> ScanBatch:
    cls = SchoolClass(name="3e1", grade_level="3e")
    db.add(cls)
    db.flush()
    a = Assessment(class_id=cls.id, title="Thalès")
    db.add(a)
    db.flush()
    b = ScanBatch(assessment_id=a.id, status="overlay_ready", overlay_distributed=True, **kw)
    db.add(b)
    db.commit()
    return b


def _age(db, b, days):
    old = now() - timedelta(days=days)
    db.query(ScanBatch).filter_by(id=b.id).update({"touched_at": old, "created_at": old})
    db.commit()
    db.refresh(b)


def test_idle_complete_batch_is_archived(db):
    b = _batch(db)
    _age(db, b, 15)
    assert batch_archive.archive_idle(db) == 1
    assert b.archived_at is not None


def test_recent_or_unfinished_batches_stay(db):
    recent = _batch(db)
    _age(db, recent, 10)
    undistributed = _batch(db)
    undistributed.overlay_distributed = False
    db.commit()
    _age(db, undistributed, 30)
    late = _batch(db)
    late_copies.open_wave(late)          # vague tardive pas encore distribuée
    db.commit()
    _age(db, late, 30)
    assert batch_archive.archive_idle(db) == 0


def test_manipulations_reset_the_delay(db):
    b = _batch(db)
    _age(db, b, 15)
    b.refine_rev = 1                     # Affiner
    db.commit()
    assert batch_archive.archive_idle(db) == 0

    _age(db, b, 15)
    a = db.get(Assessment, b.assessment_id)
    a.class_appreciation_json = {"pending": True}   # appréciations demandées sur le sujet
    db.commit()
    db.refresh(b)
    assert batch_archive.archive_idle(db) == 0

    _age(db, b, 15)
    db.add(ReviewEvent(batch_id=b.id))
    db.commit()
    db.refresh(b)
    assert batch_archive.archive_idle(db) == 0


def test_same_value_writes_and_archiving_are_not_manipulations(db):
    b = _batch(db)
    _age(db, b, 15)
    b.overlay_distributed = True         # même valeur
    db.commit()
    db.refresh(b)
    assert batch_archive.archive_idle(db) == 1


def test_unarchive_restarts_delay_and_late_copies_bring_lot_back(db):
    b = _batch(db)
    _age(db, b, 15)
    batch_archive.archive_idle(db)
    batch_archive.unarchive(b)
    db.commit()
    assert batch_archive.archive_idle(db) == 0 and b.archived_at is None

    batch_archive.archive(b)
    db.commit()
    late_copies.open_wave(b)             # copies tardives déposées
    db.commit()
    assert b.archived_at is None
