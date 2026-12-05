"""Banque des sujets : un fichier par sujet, source de vérité (décisions 19, 21, 22).

`<banque_dir>/sujets/<id>/sujet.json` porte le sujet (sans la consigne libre ni le nom
du professeur) et ses exercices au format publié ; ses figures sont à côté. Au
démarrage, `seed_all` remet ces exercices en banque après `indigo.seed_published`
(qui efface puis resème le fichier versionné) : un sujet publié sur le NAS survit donc
aux redémarrages ET aux nouvelles images. Si le dossier est un dépôt git avec un dépôt
distant, chaque publication y est commitée puis poussée ; un échec reste dans la file
« à pousser », réessayée par `sync` (au démarrage puis toutes les `banque_sync_minutes`)
et à chaque publication. `sync` tire aussi le dépôt et sème les sujets publiés par
l'autre instance (le NAS ou le Mac). Un verrou sérialise les commandes git.
"""
from __future__ import annotations

import json
import logging
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from ...config import settings
from ...models import GeneratedExercise, IndigoExercise, Sujet
from .. import indigo

logger = logging.getLogger(__name__)

SCHEMA = 1


def banque_dir() -> Path:
    path = Path(settings.banque_dir) if settings.banque_dir else Path(settings.data_dir) / "banque"
    (path / "sujets").mkdir(parents=True, exist_ok=True)
    return path


def sujet_dir(sujet_id: str) -> Path:
    return banque_dir() / "sujets" / sujet_id


def _meta(sujet: Sujet) -> dict:
    """Ce qui part dans la banque commune : jamais la consigne ni le professeur (68)."""
    return {"id": sujet.id, "title": sujet.title, "kind": sujet.kind, "subject_id": sujet.subject_id,
            "program_id": sujet.program_id, "grade_level": sujet.grade_level,
            "framework_id": sujet.framework_id, "settings": sujet.settings_json or {},
            "competency_ids": sujet.competency_ids_json or [],
            "published_at": (sujet.published_at or datetime.now(timezone.utc)).isoformat()}


def _draft_rows(db: Session, sujet: Sujet) -> list[IndigoExercise]:
    """Brouillons gardés par le plan, avec toutes leurs jumelles."""
    keep = {it.get("draft_slot") for v in sujet.plan_json or [] for it in v.get("items", [])
            if it.get("source") in ("new", "adapt") and it.get("exercise_id")}
    runs = (sujet.progress_json or {}).get("runs", {}).values()
    out = []
    for run in runs:
        for row in db.query(IndigoExercise).filter(IndigoExercise.source_number.like(f"{run}/%")).all():
            key = row.source_number.split("/", 1)[1]
            if f"{run}/{key.split('.', 1)[0]}" in keep:
                out.append(row)
    return out


def publish(db: Session, sujet: Sujet) -> list[str]:
    """Publie les exercices écrits pour ce sujet, pour tous les professeurs."""
    folder = sujet_dir(sujet.id)
    figs, crops = folder / "figures", folder / "crops"
    figs.mkdir(parents=True, exist_ok=True)
    crops.mkdir(parents=True, exist_ok=True)
    rows = _draft_rows(db, sujet)
    records = [indigo._published_record(db, ex, crops, figs) for ex in rows]
    for rec in records:
        rec["sujet_origine_id"] = sujet.id
        rec.setdefault("grading", {})["publie_par"] = "professeur"
    sujet.published_at = sujet.published_at or datetime.now(timezone.utc)
    data = {"schema": SCHEMA, "version": settings.indigo_schema_version, "sujet": _meta(sujet),
            "plan": sujet.plan_json or [], "exercises": records}
    (folder / "sujet.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    ids = [r["id"] for r in records]
    if ids:
        db.query(GeneratedExercise).filter(GeneratedExercise.id.in_(ids)).delete(synchronize_session=False)
        for rec in records:
            indigo._seed_record(db, data, rec, figs)
    for ex in rows:
        ex.status = "validated"
    db.commit()
    _queue_push(sujet.id)
    push_pending()
    return ids


def seed_all(db: Session) -> int:
    """Remet en banque les exercices de tous les sujets publiés (au démarrage)."""
    count = 0
    root = banque_dir() / "sujets"
    for path in sorted(root.glob("*/sujet.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Sujet illisible : %s", path)
            continue
        meta = data.get("sujet") or {}
        if meta.get("id") and db.get(Sujet, meta["id"]) is None:
            db.add(Sujet(id=meta["id"], title=meta.get("title") or "", kind=meta.get("kind") or "varie",
                         subject_id=meta.get("subject_id") or "math", program_id=meta.get("program_id") or "fr",
                         grade_level=meta.get("grade_level") or "", framework_id=meta.get("framework_id"),
                         settings_json=meta.get("settings") or {}, competency_ids_json=meta.get("competency_ids") or [],
                         plan_json=data.get("plan") or [], status="published",
                         published_at=_parse_dt(meta.get("published_at"))))
        figs = path.parent / "figures"
        for rec in data.get("exercises") or []:
            if db.get(GeneratedExercise, rec["id"]) is None and indigo._seed_record(db, data, rec, figs):
                count += 1
    db.commit()
    return count


def _parse_dt(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


# ------------------------------------------------------------------ git
# Une publication (requête) et la synchronisation (fil de fond) ne lancent jamais git
# en même temps : deux `pull`/`commit` simultanés se disputeraient le verrou de l'index.
_GIT_LOCK = threading.RLock()
# Dernier commit dont les sujets ont été semés : une publication tire aussi le dépôt
# (push_pending), et ce qu'elle a ramené doit être semé à la synchronisation suivante.
_SEEDED: dict[str, str] = {}


def _pending_file() -> Path:
    return banque_dir() / ".a_pousser.json"


def pending() -> list[str]:
    try:
        return json.loads(_pending_file().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def _queue_push(sujet_id: str) -> None:
    with _GIT_LOCK:
        items = pending()
        if sujet_id not in items:
            items.append(sujet_id)
        _pending_file().write_text(json.dumps(items), encoding="utf-8")


def _git(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(banque_dir()), *args], capture_output=True, text=True,
                          timeout=timeout)


def git_enabled() -> bool:
    return (banque_dir() / ".git").exists()


def _has_remote() -> bool:
    return bool(_git("remote").stdout.split())


def _pull() -> None:
    """`git pull --rebase` ; un rebase interrompu (conflit) est annulé, jamais laissé à moitié."""
    proc = _git("pull", "--rebase", "--autostash")
    if proc.returncode != 0:
        if (banque_dir() / ".git" / "rebase-merge").exists() or (banque_dir() / ".git" / "rebase-apply").exists():
            _git("rebase", "--abort")
        raise RuntimeError(f"pull : {(proc.stderr or proc.stdout)[-300:]}")


def push_pending() -> dict:
    """Commite et pousse les sujets en attente. Sans dépôt git, la file reste vide : la
    banque reste locale à cette instance (DEPLOIEMENT_NAS.md §13 pour la brancher)."""
    with _GIT_LOCK:
        items = pending()
        if not git_enabled():
            _pending_file().write_text("[]", encoding="utf-8")
            return {"git": False, "pending": 0}
        if not items:
            return {"git": True, "pending": 0}
        try:
            remote = _has_remote()
            if remote:
                _pull()
            _git("add", "sujets")
            if _git("diff", "--cached", "--quiet").returncode != 0:
                commit = _git("-c", "user.name=Kiro & Nina", "-c", "user.email=banque@kironina.invalid",
                              "commit", "-m", f"Banque : {len(items)} sujet(s) publié(s) ({settings.edition})")
                if commit.returncode != 0:
                    raise RuntimeError(commit.stderr[-300:])
            if remote:
                push = _git("push")
                if push.returncode != 0:
                    raise RuntimeError(push.stderr[-300:])
            _pending_file().write_text("[]", encoding="utf-8")
            return {"git": True, "pending": 0}
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            logger.warning("Banque : poussée git en échec (%s), réessai plus tard", exc)
            return {"git": True, "pending": len(items), "error": str(exc)[:300]}


def sync() -> dict:
    """Tire le dépôt, sème les sujets arrivés d'ailleurs, puis repousse la file.
    Sans dépôt git ou sans dépôt distant : rien (la banque reste locale)."""
    if not git_enabled():
        return {"git": False}
    pulled = 0
    with _GIT_LOCK:
        try:
            if not _has_remote():
                return {"git": True, "remote": False}
            _pull()
            head = _git("rev-parse", "HEAD").stdout.strip()
            changed = _SEEDED.get(str(banque_dir())) != head
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            logger.warning("Banque : synchronisation git en échec (%s), réessai plus tard", exc)
            return {"git": True, "error": str(exc)[:300], "pending": len(pending())}
    if changed:
        from ...db import SessionLocal
        db = SessionLocal()
        try:
            pulled = seed_all(db)
        finally:
            db.close()
        _SEEDED[str(banque_dir())] = head
    return {"git": True, "changed": changed, "seeded": pulled, **push_pending()}


def start_sync() -> threading.Thread | None:
    """Fil de fond : `sync` au démarrage puis toutes les `banque_sync_minutes`."""
    minutes = settings.banque_sync_minutes
    if minutes <= 0:
        return None

    def loop():
        stop = threading.Event()
        while True:
            try:
                sync()
            except Exception:
                logger.exception("Banque : synchronisation")
            stop.wait(minutes * 60)

    thread = threading.Thread(target=loop, name="banque-sync", daemon=True)
    thread.start()
    return thread
