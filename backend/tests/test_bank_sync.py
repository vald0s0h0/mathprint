"""Banque git partagée entre le NAS et le Mac : une publication d'un côté arrive de l'autre."""
import json
import subprocess

from app.config import settings
from app.services.sujets import bank


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                           *args], capture_output=True, text=True, check=True).stdout


def _clone(remote, path):
    subprocess.run(["git", "clone", "-q", str(remote), str(path)], check=True, capture_output=True)


def _setup(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    seed = tmp_path / "seed"
    _clone(remote, seed)
    (seed / "sujets").mkdir()
    (seed / "sujets" / ".gitkeep").write_text("")
    (seed / ".gitignore").write_text(".a_pousser.json\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    _git(seed, "push", "-q", "origin", "main")
    nas, mac = tmp_path / "nas", tmp_path / "mac"
    _clone(remote, nas)
    _clone(remote, mac)
    return remote, nas, mac


def _publish(where, monkeypatch, sujet_id):
    monkeypatch.setattr(settings, "banque_dir", where)
    folder = bank.sujet_dir(sujet_id)
    folder.mkdir(parents=True)
    (folder / "sujet.json").write_text(json.dumps({"sujet": {"id": sujet_id}, "exercises": []}))
    bank._queue_push(sujet_id)
    return bank.push_pending()


def test_subject_published_on_the_nas_reaches_the_mac(tmp_path, monkeypatch):
    monkeypatch.setattr(bank, "_SEEDED", {})
    _, nas, mac = _setup(tmp_path)
    assert _publish(nas, monkeypatch, "s-nas") == {"git": True, "pending": 0}

    seeded = []
    monkeypatch.setattr(bank, "seed_all", lambda db: seeded.append(1) or 1)
    monkeypatch.setattr(settings, "banque_dir", mac)
    result = bank.sync()
    assert result["changed"] is True and result["seeded"] == 1 and seeded
    assert (mac / "sujets" / "s-nas" / "sujet.json").exists()

    # rien de neuf : pas de nouveau semis
    assert bank.sync()["changed"] is False and len(seeded) == 1

    # un sujet ramené par une publication du Mac (qui tire avant de pousser) est semé ensuite
    monkeypatch.setattr(settings, "banque_dir", nas)
    _publish(nas, monkeypatch, "s-nas-2")
    _publish(mac, monkeypatch, "s-mac")
    assert (mac / "sujets" / "s-nas-2" / "sujet.json").exists()
    assert bank.sync()["changed"] is True and len(seeded) == 2


def test_both_sides_publish_without_conflict(tmp_path, monkeypatch):
    remote, nas, mac = _setup(tmp_path)
    assert _publish(nas, monkeypatch, "s-nas")["pending"] == 0
    # le Mac n'a pas encore tiré : sa poussée rebase sur celle du NAS
    assert _publish(mac, monkeypatch, "s-mac")["pending"] == 0
    files = subprocess.run(["git", "-C", str(remote), "ls-tree", "-r", "--name-only", "main"],
                           capture_output=True, text=True, check=True).stdout
    assert "sujets/s-nas/sujet.json" in files and "sujets/s-mac/sujet.json" in files
    assert ".a_pousser.json" not in files


def test_unreachable_remote_keeps_the_queue(tmp_path, monkeypatch):
    remote, nas, _ = _setup(tmp_path)
    _git(nas, "remote", "set-url", "origin", str(tmp_path / "absent.git"))
    result = _publish(nas, monkeypatch, "s-nas")
    assert result["pending"] == 1 and "error" in result
    assert bank.pending() == ["s-nas"]
    assert "error" in bank.sync()
    # le dépôt revient : la synchronisation suivante pousse la file
    _git(nas, "remote", "set-url", "origin", str(remote))
    monkeypatch.setattr(bank, "seed_all", lambda db: 0)
    assert bank.sync()["pending"] == 0 and bank.pending() == []


def test_without_git_sync_does_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "banque_dir", tmp_path / "banque")
    assert bank.sync() == {"git": False}
    monkeypatch.setattr(settings, "banque_sync_minutes", 0)
    assert bank.start_sync() is None
