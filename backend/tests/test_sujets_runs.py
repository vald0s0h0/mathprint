"""Nettoyage des dossiers de runs de l'assistant Sujets (writer.prune_runs)."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.db import Base
from app.models import Sujet
from app.services.sujets import writer

def test_prune_runs_keeps_editable_and_recent_sujets(tmp_path, monkeypatch):
    eng = create_engine("sqlite://"); Base.metadata.create_all(eng); db = sessionmaker(bind=eng)()
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    old_pub = Sujet(id="aaaaaaaa1111", status="published", published_at=(now - timedelta(days=8)).replace(tzinfo=None))
    new_pub = Sujet(id="bbbbbbbb2222", status="published", published_at=(now - timedelta(days=2)).replace(tzinfo=None))
    ready = Sujet(id="cccccccc3333", status="ready")
    db.add_all([old_pub, new_pub, ready]); db.commit()
    runs = tmp_path / "runs"
    for n in ["sujet-aaaaaaaa-v1-x", "sujet-bbbbbbbb-v1-x", "sujet-cccccccc-v1-x", "sujet-dddddddd-v1-x", "autre-run"]:
        (runs / n).mkdir(parents=True)
    old = (now - timedelta(days=10)).timestamp(); os.utime(runs / "sujet-dddddddd-v1-x", (old, old))
    monkeypatch.setattr(writer, "modules", lambda: SimpleNamespace(forge=SimpleNamespace(data_dir=lambda: tmp_path)))
    removed = writer.prune_runs(db, now=now)
    assert sorted(removed) == ["sujet-aaaaaaaa-v1-x", "sujet-dddddddd-v1-x"]
    assert sorted(p.name for p in runs.iterdir()) == ["autre-run", "sujet-bbbbbbbb-v1-x", "sujet-cccccccc-v1-x"]
