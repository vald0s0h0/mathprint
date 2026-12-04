"""Correction par l'IA sur l'instance (NAS, codex) : travailleur de fond et appel codex."""
import subprocess

from app.config import settings
from app.services import cli_llm, correction_job, vague


class _DB:
    def rollback(self):
        pass

    def close(self):
        pass


def _reset():
    correction_job._STATE.update(running=None, message="", paused_until=None)
    correction_job._WANTED.clear()
    correction_job._BACKOFF.clear()


def test_disabled_by_default(monkeypatch):
    _reset()
    monkeypatch.setattr(settings, "vague_locale", False)
    correction_job.wake("a1")
    assert correction_job._WANTED == []
    assert correction_job.state_of("a1") is None


def test_wake_and_correct_with_engine(monkeypatch):
    _reset()
    monkeypatch.setattr(settings, "vague_locale", True)
    monkeypatch.setattr(settings, "correction_mode", "commande")
    monkeypatch.setattr(settings, "correction_engine", "terra")
    monkeypatch.setattr(correction_job, "SessionLocal", _DB)
    seen = {}

    def fake(db, *, moteur, devoir, log, **kw):
        seen.update(moteur=moteur, devoir=devoir, state=correction_job.state_of(devoir))
        b = vague.Bilan()
        b.paquets = 1
        return b

    monkeypatch.setattr(vague, "corriger", fake)
    correction_job.wake("a1")
    assert correction_job._WANTED == ["a1"]
    assert correction_job.state_of("a1") == {"state": "queued"}
    correction_job._correct("a1")
    assert seen["moteur"] == "terra" and seen["devoir"] == "a1"
    assert seen["state"]["state"] == "running"
    assert correction_job._WANTED == []
    assert correction_job._STATE["running"] is None


def test_usage_limit_pauses_engine(monkeypatch):
    _reset()
    monkeypatch.setattr(settings, "vague_locale", True)
    monkeypatch.setattr(settings, "correction_mode", "commande")
    monkeypatch.setattr(correction_job, "SessionLocal", _DB)

    def fake(db, **kw):
        b = vague.Bilan()
        b.arret = "usage limit"
        return b

    monkeypatch.setattr(vague, "corriger", fake)
    correction_job._correct("a1")
    assert correction_job.state_of("a2")["state"] == "paused"
    _reset()


def test_failed_lot_backs_off(monkeypatch):
    _reset()
    monkeypatch.setattr(settings, "vague_locale", True)
    monkeypatch.setattr(settings, "correction_mode", "commande")
    monkeypatch.setattr(correction_job, "SessionLocal", _DB)

    def fake(db, **kw):
        b = vague.Bilan()
        b.echecs = 2
        return b

    monkeypatch.setattr(vague, "corriger", fake)
    correction_job._correct("a1")
    assert correction_job.state_of("a1")["state"] == "paused"
    assert correction_job.state_of("a2")["state"] == "queued"
    _reset()


def test_codex_effort_and_sol_engine(monkeypatch):
    monkeypatch.setattr(cli_llm, "codex_binary", lambda: "codex")
    monkeypatch.setattr(settings, "vague_model_sol", "gpt-sol")
    calls, envs = [], []

    def run(cmd, stdin, cwd, timeout=None, *, env=None):
        calls.append(cmd)
        envs.append(env)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(cli_llm, "_run", run)
    assert cli_llm.ask("sol", "SYS", "TXT", effort="max") == {"ok": True}
    cmd = calls[-1]
    assert cmd[cmd.index("--model") + 1] == "gpt-sol"
    assert "model_reasoning_effort=xhigh" in cmd
    assert cmd[-2:] == ["--", "-"]
    # hors demande isolée, l'environnement nettoyé par défaut (cli_llm.clean_env)
    assert envs[-1] is None
    cli_llm.ask("sol", "SYS", "TXT")
    assert not any("model_reasoning_effort" in c for c in calls[-1])
