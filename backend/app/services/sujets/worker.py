"""Travail de fond de l'assistant : une file commune, un sujet à la fois (décision 13 bis).

Étapes, toutes enregistrées dans `Sujet.progress_json` pour reprendre après une coupure
ou une pause de quota (décision 13) :
  1. grandes cartes (premier appel) ;
  2. rendu et place restante ;
  3. comblement : banque d'abord, puis petites cartes écrites (second appel, décision 81) ;
  4. vérifications, lecture élève et relecture (dans chaque passe d'écriture) ;
  5. prêt : l'aperçu attend le professeur.
Une carte qui échoue est remplacée par la banque, ou retirée (décision 84).
"""
from __future__ import annotations

import copy
import logging
import threading
import time
from datetime import datetime, timezone

from ...db import SessionLocal
from ...models import Sujet
from . import ia, planner

logger = logging.getLogger(__name__)

STEPS = ["file", "redaction", "rendu", "comblement", "verification", "goldfish", "relecture", "brouillons", "pret"]
_WAKE = threading.Event()
_STARTED = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def set_step(db, sujet: Sujet, step: str, message: str) -> None:
    progress = dict(sujet.progress_json or {})
    progress["step"] = step
    progress["message"] = message
    log = list(progress.get("log") or [])
    log.append({"at": _now().strftime("%H:%M"), "step": step, "message": message})
    progress["log"] = log[-40:]
    sujet.progress_json = progress
    db.commit()


def queue_position(db, sujet: Sujet) -> int:
    ahead = (db.query(Sujet).filter(Sujet.status.in_(("queued", "writing")), Sujet.created_at < sujet.created_at)
             .count())
    return ahead


def _entries(sujet: Sujet, items_filter) -> list[dict]:
    entries = []
    index = len((sujet.progress_json or {}).get("slots_used") or []) + 1
    for vi, version in enumerate(sujet.plan_json or []):
        for item in version.get("items", []):
            if items_filter(item):
                from .writer import slot_name
                entries.append({"version": vi, "item": item, "slot": slot_name(item, index)})
                index += 1
    return entries


def _apply(db, sujet: Sujet, entries: list[dict], result: dict) -> list[str]:
    """Reporte une passe d'écriture dans le plan ; remplace ou retire les échecs."""
    plan = [dict(v, items=[dict(it) for it in v.get("items", [])]) for v in sujet.plan_json or []]
    warnings = []
    bank = None
    for e in entries:
        version = plan[e["version"]]
        item = next(it for it in version["items"] if it["n"] == e["item"]["n"])
        slot = e["slot"]
        if slot in result["written"]:
            item.update(exercise_id=result["written"][slot], draft_slot=f"{result['run']}/{slot}",
                        status="written", slot=slot, run=result["run"])
            if result["heights"].get(slot):
                item["height_pt"] = round(result["heights"][slot], 1)
            continue
        reason = result["failed"].get(slot, "non écrite")
        if bank is None:
            bank = planner.load_bank(db, sujet.competency_ids_json or [], user_id=sujet.created_by,
                                     class_ids=sujet.class_ids_json or [],
                                     guides=bool((sujet.settings_json or {}).get("guides")))
            for it in (x for v in plan for x in v["items"]):
                if it.get("source") == "bank" and it.get("exercise_id"):
                    bank.used.update(bank.family(r) for r in bank.rows if r.id == it["exercise_id"])
        from .catalog import allowed_modes
        row = planner.pick(bank, comps=item["competency_ids"], mode=None,
                           modes=allowed_modes(sujet.kind, (sujet.settings_json or {}).get("modes") or []),
                           level=item["level"], situation=item.get("situation", False), allow_served=True)
        if row is not None:
            bank.used.add(bank.family(row))
            comp_map = planner._codes(db, [row.competency_id])
            spec = {"role": item["role"], "label": item["role_label"], "level": item["level"],
                    "size": item["size"], "situation": item.get("situation", False)}
            new = planner._item_from_row(item["n"], spec, row, comp_map, bank)
            new["replaced"] = reason
            version["items"][version["items"].index(item)] = new
            warnings.append(f"Carte {item['n']} ({version['label']}) remplacée par la banque : {reason}")
        else:
            version["items"].remove(item)
            warnings.append(f"Carte {item['n']} ({version['label']}) retirée : {reason}")
    sujet.plan_json = plan
    progress = dict(sujet.progress_json or {})
    progress["warnings"] = list(progress.get("warnings") or []) + warnings
    progress["slots_used"] = list(progress.get("slots_used") or []) + [e["slot"] for e in entries]
    sujet.progress_json = progress
    db.commit()
    return warnings


def fit_plan(db, sujet: Sujet) -> list[str]:
    """Les pages fixent le plan (décision 81) : avec les hauteurs RÉELLES des cartes
    écrites (jumelles et guides compris), on retire ce qui déborde, les cartes de
    comblement d'abord, puis les dernières cartes de la banque. Une situation reste."""
    from . import service
    s = sujet.settings_json or {}
    pages = int(s.get("pages") or 1)
    guides = bool(s.get("guides"))
    plan = copy.deepcopy(sujet.plan_json or [])
    warnings = []
    for version in plan:
        for it in version["items"]:
            if it.get("draft_slot"):
                h = service.draft_height(db, it, guides)
                if h:
                    it["height_pt"] = h
        items = version["items"]
        while len(items) > 1 and not planner._fits(items, pages):
            order = ([it for it in reversed(items) if it.get("fill")]
                     + [it for it in reversed(items) if not it.get("situation") and not it.get("draft_slot")]
                     + [it for it in reversed(items) if not it.get("situation")])
            drop = order[0] if order else items[-1]
            items.remove(drop)
            warnings.append(f"Carte « {drop['role_label']} » ({version['label']}) retirée : le sujet tient en {pages} page(s).")
        for n, it in enumerate(items, start=1):
            it["n"] = n
    sujet.plan_json = plan
    progress = dict(sujet.progress_json or {})
    progress["warnings"] = list(progress.get("warnings") or []) + warnings
    sujet.progress_json = progress
    db.commit()
    return warnings


def _fill_entries(db, sujet: Sujet) -> list[dict]:
    """Place restante après les grandes cartes (décision 81) : la banque d'abord,
    puis de petites cartes à écrire, au plus deux par version."""
    s = sujet.settings_json or {}
    if sujet.kind in ("probleme", "examen", "remediation"):
        return []
    pending = lambda it: (it.get("source") in ("new", "adapt")  # noqa: E731
                          and not it.get("exercise_id") and it.get("fill"))
    if (sujet.progress_json or {}).get("fill_planned"):
        # reprise après une coupure : le comblement est déjà au plan, ne pas l'ajouter deux fois
        return _entries(sujet, pending)
    from .catalog import allowed_modes
    modes = allowed_modes(sujet.kind, s.get("modes") or [])
    pages = int(s.get("pages") or 1)
    capacity = planner._capacity(pages)
    bank = planner.load_bank(db, sujet.competency_ids_json or [], user_id=sujet.created_by,
                             class_ids=sujet.class_ids_json or [], guides=bool(s.get("guides")))
    plan = [dict(v, items=[dict(it) for it in v.get("items", [])]) for v in sujet.plan_json or []]
    comp_map = planner._codes(db, sujet.competency_ids_json or [])
    for it in (x for v in plan for x in v["items"]):
        if it.get("exercise_id"):
            bank.used.update(bank.family(r) for r in bank.rows if r.id == it["exercise_id"])
    for version in plan:
        items = version["items"]
        added_new = 0
        for _ in range(10):
            room = capacity - sum(it["height_pt"] for it in items)
            if room < planner.SIZE_PT["S"]:
                break
            row = planner.pick(bank, comps=sujet.competency_ids_json or [], mode=None, modes=modes,
                               level=1, situation=False, max_height=room)
            spec = planner._role("automatisme" if sujet.kind == "flash" else "complement",
                                 "Automatisme" if sujet.kind == "flash" else "Complément", 1, "S", small=True)
            if row is not None:
                bank.used.add(bank.family(row))
                cand = planner._item_from_row(len(items) + 1, spec, row, comp_map, bank)
            elif added_new < 2:
                comp = (sujet.competency_ids_json or [None])[(len(items) + added_new) % max(1, len(sujet.competency_ids_json or []))]
                cand = planner._new_item(len(items) + 1, spec, [comp], comp_map, modes[0], modes)
                cand["write"] = "small"
                added_new += 1
            else:
                break
            cand["fill"] = True
            if not planner._fits(items + [cand], pages):
                break
            situations = [it for it in items if it.get("situation")]
            items = [it for it in items if not it.get("situation")] + [cand] + situations
        for n, it in enumerate(items, start=1):
            it["n"] = n
        version["items"] = items
    sujet.plan_json = plan
    progress = dict(sujet.progress_json or {})
    progress["fill_planned"] = True
    sujet.progress_json = progress
    db.commit()
    return _entries(sujet, pending)


def process(sujet_id: str) -> None:
    from . import writer
    db = SessionLocal()
    try:
        sujet = db.get(Sujet, sujet_id)
        if sujet is None or sujet.status not in ("queued", "paused"):
            return
        sujet.status = "writing"
        sujet.error_message = None
        db.commit()
        say = lambda step, msg: set_step(db, sujet, step, msg)  # noqa: E731
        progress = sujet.progress_json or {}
        if not progress.get("pass_a_done"):
            entries = _entries(sujet, lambda it: it.get("source") in ("new", "adapt")
                               and not it.get("exercise_id") and not it.get("fill"))
            if entries:
                say("redaction", f"Grandes cartes : {len(entries)} à écrire")
                result = writer.write_pass(db, sujet, entries, label="a", report_cb=say)
                _apply(db, sujet, entries, result)
                fit_plan(db, sujet)
            progress = dict(sujet.progress_json or {})
            progress["pass_a_done"] = True
            sujet.progress_json = progress
            db.commit()
        if not (sujet.progress_json or {}).get("pass_b_done"):
            say("comblement", "Place restante : banque, puis petites cartes")
            entries = _fill_entries(db, sujet)
            if entries:
                result = writer.write_pass(db, sujet, entries, label="b", report_cb=say)
                _apply(db, sujet, entries, result)
                fit_plan(db, sujet)
            progress = dict(sujet.progress_json or {})
            progress["pass_b_done"] = True
            sujet.progress_json = progress
            db.commit()
        plan = copy.deepcopy(sujet.plan_json or [])     # copie : sinon l'ORM ne voit pas le changement
        for version in plan:
            if sujet.kind != "remediation":
                planner._points(version["items"], int((sujet.settings_json or {}).get("base") or 20),
                                gabarit_points=sujet.kind == "examen")
        sujet.plan_json = plan
        sujet.status = "ready"
        set_step(db, sujet, "pret", "Sujet prêt : à vérifier dans l'aperçu")
    except ia.IAUnavailable as exc:
        db.rollback()
        sujet = db.get(Sujet, sujet_id)
        progress = dict(sujet.progress_json or {})
        progress["retry_at"] = (exc.retry_at.isoformat() if exc.retry_at else None)
        progress["message"] = "En pause : quota atteint, reprise automatique"
        sujet.progress_json = progress
        sujet.status = "paused"
        db.commit()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 — le sujet garde son état, le professeur est prévenu
        logger.exception("Sujet %s en échec", sujet_id)
        db.rollback()
        sujet = db.get(Sujet, sujet_id)
        if sujet is not None:
            sujet.status = "failed"
            sujet.error_message = str(exc)[:800]
            db.commit()
    finally:
        db.close()


def _restore(sujet: Sujet, version_index: int, n: int, reason: str) -> None:
    """Réécriture refusée ou interrompue : la carte d'avant revient, telle quelle."""
    plan = [dict(v, items=[dict(it) for it in v.get("items", [])]) for v in sujet.plan_json or []]
    back = next((it for it in plan[version_index]["items"] if it["n"] == n), None) \
        if version_index < len(plan) else None
    if back is None:
        return
    if "exercise_id_before" in back:
        back["exercise_id"] = back.pop("exercise_id_before")
    if "source_before" in back:
        back["source"] = back.pop("source_before")
    back["status"] = "written"
    back["rewrite_failed"] = reason[:300]
    sujet.plan_json = plan


def rewrite(sujet_id: str, version_index: int, n: int, instruction: str) -> None:
    """« Demander à l'IA » sur une carte de l'aperçu : la carte (ou l'adaptation d'une
    carte de la banque) est réécrite seule, dans le contexte du sujet. Un échec rend la
    carte d'avant, jamais un emplacement vide."""
    from . import writer
    db = SessionLocal()
    try:
        sujet = db.get(Sujet, sujet_id)
        if sujet is None:
            return
        plan = [dict(v, items=[dict(it) for it in v.get("items", [])]) for v in sujet.plan_json or []]
        item = next(it for it in plan[version_index]["items"] if it["n"] == n)
        item.pop("rewrite_failed", None)
        old_draft = item.get("draft_slot")
        item["source_before"] = item.get("source")
        item["exercise_id_before"] = item.get("exercise_id")
        # une carte de la banque reste la base de l'adaptation : son id est gardé
        item["source"] = "adapt" if item.get("source") == "bank" else item.get("source")
        item["exercise_id"] = item["exercise_id"] if item["source"] == "adapt" and not old_draft else None
        item.update(ask=instruction, status="rewriting")
        sujet.plan_json = plan
        sujet.status = "writing"
        db.commit()
        set_step(db, sujet, "redaction", f"Réécriture de la carte {n}")
        entries = [{"version": version_index, "item": item,
                    "slot": writer.slot_name(item, len((sujet.progress_json or {}).get('slots_used') or []) + 1)}]
        result = writer.write_pass(db, sujet, entries, label=f"r{len((sujet.progress_json or {}).get('runs') or {})}",
                                   report_cb=lambda s, m: set_step(db, sujet, s, m))
        if entries[0]["slot"] in result["written"]:
            _apply(db, sujet, entries, result)
            plan = copy.deepcopy(sujet.plan_json or [])
            for it in plan[version_index]["items"]:
                if it["n"] == n:
                    it.pop("exercise_id_before", None)
                    it.pop("source_before", None)
            sujet.plan_json = plan
            db.commit()
            fit_plan(db, sujet)
            message = f"Carte {n} réécrite"
        else:
            _restore(sujet, version_index, n, result["failed"].get(entries[0]["slot"], "échec"))
            message = f"Réécriture de la carte {n} refusée : la carte d'avant est gardée"
        sujet.status = "ready"
        set_step(db, sujet, "pret", message)
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        logger.exception("Réécriture %s", sujet_id)
        db.rollback()
        sujet = db.get(Sujet, sujet_id)
        if sujet is not None:
            _restore(sujet, version_index, n, f"réécriture impossible : {exc}")
            sujet.status = "ready"
            progress = dict(sujet.progress_json or {})
            progress["message"] = f"Réécriture impossible : {str(exc)[:200]}"
            progress["step"] = "pret"
            sujet.progress_json = progress
            db.commit()
    finally:
        db.close()


# ------------------------------------------------------------------ file
_TASKS: list[tuple] = []


def submit_rewrite(sujet_id: str, version_index: int, n: int, instruction: str) -> None:
    _TASKS.append(("rewrite", sujet_id, version_index, n, instruction))
    _WAKE.set()


def wake() -> None:
    _WAKE.set()


def _next_sujet(db) -> str | None:
    now = _now()
    for s in db.query(Sujet).filter(Sujet.status.in_(("queued", "paused"))).order_by(Sujet.created_at):
        retry = (s.progress_json or {}).get("retry_at")
        if s.status == "paused" and retry:
            try:
                when = datetime.fromisoformat(retry)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                if when > now:
                    continue
            except ValueError:
                pass
        return s.id
    return None


_PRUNE_EVERY_S = 6 * 3600
_last_prune = 0.0


def _prune_runs() -> None:
    """Dossiers de runs des sujets publiés depuis plus de 7 jours (writer.prune_runs)."""
    global _last_prune
    if time.monotonic() - _last_prune < _PRUNE_EVERY_S:
        return
    _last_prune = time.monotonic()
    from .writer import prune_runs
    db = SessionLocal()
    try:
        removed = prune_runs(db)
        if removed:
            logger.info("Sujets : %s dossier(s) de run effacé(s)", len(removed))
    finally:
        db.close()


def _loop() -> None:
    while True:
        try:
            while _TASKS:
                task = _TASKS.pop(0)
                if task[0] == "rewrite":
                    rewrite(*task[1:])
            db = SessionLocal()
            try:
                nxt = _next_sujet(db)
            finally:
                db.close()
            if nxt:
                process(nxt)
                continue
            _prune_runs()                     # seulement quand la file est vide
        except Exception:  # noqa: BLE001
            logger.exception("File des sujets")
        _WAKE.wait(timeout=30)
        _WAKE.clear()


def resume(db) -> int:
    """Au démarrage : un sujet coupé en pleine écriture repart de sa dernière étape."""
    count = 0
    for s in db.query(Sujet).filter(Sujet.status == "writing"):
        rewriting = [(vi, it["n"]) for vi, v in enumerate(s.plan_json or [])
                     for it in v.get("items", []) if it.get("status") == "rewriting"]
        if rewriting:
            # une réécriture de carte (file en mémoire) est perdue au redémarrage : la
            # carte d'avant revient et le sujet redevient prêt
            for vi, n in rewriting:
                _restore(s, vi, n, "réécriture interrompue par un redémarrage")
            s.status = "ready"
        else:
            s.status = "queued"
        count += 1
    db.commit()
    return count


def start() -> None:
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    threading.Thread(target=_loop, name="sujets", daemon=True).start()
    time.sleep(0)
