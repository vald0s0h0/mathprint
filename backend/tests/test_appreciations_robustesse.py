"""Appréciations : file d'attente du Mac, nom de l'élève, paire PDF/index des versos."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402
from app.services import appreciation, appreciation_job, handwritten  # noqa: E402
from app.services.overlay_queue import Sheet, attach_appreciations  # noqa: E402


def test_a_name_that_is_also_a_word_only_counts_with_its_capital():
    assert not appreciation.name_in("Un petit oubli de signe.", ["Petit"])
    assert appreciation.name_in("Bravo Awa.", ["Awa"])
    assert appreciation.name_in("AWA a progressé.", ["Awa"])


def test_printed_text_too_long_is_not_measured_in_handwritten_lines():
    text = ["Mot " * 600]
    _, reason = appreciation.check_paragraphs(text, facts_text="", manuscrit=False)
    assert "manuscrites" not in reason


def test_a_busy_start_keeps_the_queue(monkeypatch):
    monkeypatch.setattr(appreciation_job, "_RESUME", ["B", "C"])
    monkeypatch.setattr(appreciation_job, "_STATE", {"Y": {"running": True}})
    appreciation_job._start_next()
    assert appreciation_job._RESUME == ["B", "C"]
    assert appreciation_job.start("D") is False
    assert appreciation_job._RESUME == ["B", "C", "D"]


def test_copies_refused_by_the_backup_engine_no_longer_count_as_waiting(monkeypatch):
    monkeypatch.setattr(settings, "appreciation_secours_after", 2)
    assert appreciation_job.waits({"detail_pending": True, "detail_refus": 2})
    assert not appreciation_job.waits({"detail_pending": True, "detail_refus": 3})


def _overlays(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    out = tmp_path / "assessments" / "a" / "overlays"
    out.mkdir(parents=True)
    return out


def test_a_verso_pdf_newer_than_its_index_is_not_printed(tmp_path, monkeypatch):
    out = _overlays(tmp_path, monkeypatch)
    (out / handwritten.VERSO_FILE).write_bytes(b"nouveau")
    (out / handwritten.INDEX_FILE).write_text(json.dumps(
        {"sha256": hashlib.sha256(b"ancien").hexdigest(), "pages": {"X": 0}}))
    with pytest.raises(handwritten.VersoChanging):
        handwritten.verso_snapshot("a", tries=1)
    (out / handwritten.VERSO_FILE).write_bytes(b"ancien")
    snap = handwritten.verso_snapshot("a", tries=1)
    assert snap["pdf"] == b"ancien" and snap["pages"] == {"X": 0}
    assert handwritten.files_of("a")["index"] == {"X": 0}


def test_an_old_flat_index_is_still_read(tmp_path, monkeypatch):
    out = _overlays(tmp_path, monkeypatch)
    (out / handwritten.VERSO_FILE).write_bytes(b"pdf")
    (out / handwritten.INDEX_FILE).write_text(json.dumps({"X": 0}))
    assert handwritten.verso_snapshot("a", tries=1)["pages"] == {"X": 0}


def test_the_appreciation_follows_only_the_pile_of_the_last_sheet():
    def sheets():
        return [Sheet(stream_index=0, recto=0, verso=None, copy_id="X", student="X", identified=True,
                      page_nos=[1])]
    first, late = sheets(), sheets()
    attach_appreciations(first, {"X": 0}, waves={"X": 1}, wave=0)
    attach_appreciations(late, {"X": 0}, waves={"X": 1}, wave=1)
    assert first[0].appreciation is None and late[0].appreciation == 0
