"""Aperçu, retouches, sujets prêts et validation d'un sujet (décisions 2, 7, 18, 19, 78)."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from ...models import Assessment, GeneratedExercise, IndigoExercise, Sujet, User
from .. import scoring
from . import assemble, bank, catalog

EDITABLE_KEYS = ("feedback", "blank_feedback", "fallback_feedback", "correct_feedback")


# ------------------------------------------------------------------ cartes
def _taxonomy(subject: str) -> dict[str, str]:
    path = Path(__file__).resolve().parents[2] / "data" / "misconceptions" / f"{subject}.json"
    try:
        return {e["code"]: e["label"] for e in json.loads(path.read_text(encoding="utf-8"))["errors"]}
    except (OSError, KeyError, json.JSONDecodeError):
        return {}


def _card_from_draft(ex: IndigoExercise) -> dict:
    grading = ex.grading_json or {}
    return {"id": ex.id, "statement": ex.statement, "response_type": ex.response_type,
            "expected": ex.expected_json or {}, "grading": grading,
            "choices": grading.get("choices") or [], "title": ex.title or "",
            "badge_type": ex.badge_type, "difficulty": ex.difficulty,
            "kind": "probleme" if ex.badge_type == "probleme" else "application",
            "figure_url": f"/api/indigo/exercises/{ex.id}/figure.png" if ex.has_figure else None}


def _card_from_row(row: GeneratedExercise) -> dict:
    from ..card_warm import card_for_catalog
    return {"id": row.id, **card_for_catalog(row)}


def _errors_of(grading: dict, expected: dict, choices: list, taxonomy: dict, prefix: str = "") -> list[dict]:
    """Les mauvaises réponses prévues, leur code d'erreur (liste fermée) et leur message."""
    out = []
    feedback = grading.get("feedback") or {}
    ids = grading.get("option_ids") or []
    texts = {str(c.get("id")): c.get("text") for c in choices or [] if isinstance(c, dict)}
    texts.update({str(oid): choices[i] for i, oid in enumerate(ids)
                  if i < len(choices or []) and isinstance(choices[i], str)})
    for oid, fb in (feedback.get("options") or {}).items():
        if isinstance(fb, dict) and fb.get("text"):
            out.append({"key": f"{prefix}option:{oid}", "trigger": f"{prefix}Coche « {texts.get(str(oid), oid)} »",
                        "code": fb.get("error") or "", "label": taxonomy.get(fb.get("error") or "", ""),
                        "text": fb["text"]})
    for i, wa in enumerate(feedback.get("wrong_answers") or []):
        out.append({"key": f"{prefix}wrong:{i}", "trigger": f"{prefix}Écrit « {wa.get('value')} »",
                    "code": wa.get("error") or "", "label": taxonomy.get(wa.get("error") or "", ""),
                    "text": wa.get("text") or ""})
    for name, label in (("blank", "Ne répond pas"), ("fallback", "Autre réponse fausse")):
        if (feedback.get(name) or {}).get("text"):
            out.append({"key": f"{prefix}{name}", "trigger": f"{prefix}{label}", "code": "", "label": "",
                        "text": feedback[name]["text"]})
    for j, part in enumerate((expected or {}).get("parts") or grading.get("parts") or []):
        out += _errors_of(part.get("grading") or {}, part.get("expected") or {}, (part.get("grading") or {}).get("choices") or part.get("choices") or [],
                          taxonomy, prefix=f"{prefix}{chr(97 + j)}) ")
    return out


def _twins_draft(db: Session, item: dict) -> list[IndigoExercise]:
    run, slot = item["draft_slot"].split("/", 1)
    rows = db.query(IndigoExercise).filter(IndigoExercise.source_number.like(f"{run}/{slot}%")).all()
    rows = [r for r in rows if r.source_number.split("/", 1)[1].split(".", 1)[0] == slot]
    return sorted(rows, key=lambda r: (r.source_number.count("."), r.source_number))


def draft_height(db: Session, item: dict, guides: bool = True) -> float | None:
    """Hauteur (points PDF) d'une carte écrite pour le sujet, mesurée comme la génération
    la mesurera : la plus haute de ses jumelles, guides compris si le sujet en imprime."""
    from .. import card_preview, sheet_engine
    from ..runtime_settings import doc_templates
    rows = _twins_draft(db, item) if item.get("draft_slot") else []
    if not rows:
        return None
    tpl = doc_templates(db)
    fs, mfs = int(tpl["exercise"].get("font_size", 9)), int(tpl["exercise"].get("math_size", 9))
    best = 0.0
    for row in rows:
        try:
            ex = card_preview.resolve_card(_card_from_draft(row), db)
            best = max(best, card_preview.cached_height(card_preview.shape(ex, guides), fs, mfs, tpl["exercise"]))
        except Exception:  # noqa: BLE001 — une carte non mesurable garde l'estimation
            continue
    return sheet_engine.measured(best) if best else None


def _twins_bank(db: Session, row: GeneratedExercise) -> list[GeneratedExercise]:
    if not row.twin_group:
        return [row]
    rows = db.query(GeneratedExercise).filter(GeneratedExercise.twin_group == row.twin_group).all()
    return sorted(rows, key=lambda r: (r.id != row.id, r.twin_jeu, r.twin_disposition))


def _answer_values(expected: dict, grading: dict, choices: list) -> set[str]:
    """Réponses attendues d'une carte, telles qu'elles pourraient s'imprimer ailleurs."""
    out: set[str] = set()

    def add(v):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v).replace(".", ",")
        if isinstance(v, str):
            v = v.strip().strip("$").strip()
            if len(v) >= 3:
                out.add(v)

    for key in ("value", "values", "answer"):
        val = (expected or {}).get(key)
        for v in (val if isinstance(val, list) else [val]):
            add(v)
    for c in choices or []:
        if isinstance(c, dict) and c.get("correct"):
            add(c.get("text"))
    correct = (expected or {}).get("correct")
    for idx in (correct if isinstance(correct, list) else []):
        if isinstance(idx, int) and 0 <= idx < len(choices or []) and isinstance(choices[idx], str):
            add(choices[idx])
    for part in (expected or {}).get("parts") or []:
        out |= _answer_values(part.get("expected") or {}, part.get("grading") or {}, (part.get("grading") or {}).get("choices") or [])
    return out


def leak_warnings(cards: list[tuple[int, str, dict]]) -> list[str]:
    """Contrôle automatique des fuites (décisions 53, 54) : la réponse d'une carte ne
    doit pas figurer dans l'énoncé d'une autre. Les parties d'un même composite ne
    sont pas comparées entre elles."""
    import re
    from ..mathrender import strip_math
    texts = {n: strip_math(card.get("statement") or "") for n, _f, card in cards}
    out = []
    for n, fam, card in cards:
        values = _answer_values(card.get("expected") or {}, card.get("grading") or {}, card.get("choices") or [])
        for m, fam2, _other in cards:
            if m == n or (fam and fam == fam2):
                continue
            for v in values:
                plain = strip_math(v)
                # bornes : pas au milieu d'un mot ni d'un nombre (« 14,8 » ne contient pas « 4,8 »),
                # mais une ponctuation de fin de phrase reste une borne
                if len(plain) >= 3 and re.search(rf"(?<![\w])(?<!\d[,.]){re.escape(plain)}(?![\w])(?![,.]\d)", texts[m]):
                    out.append(f"Fuite possible : la réponse de la carte {n} (« {plain} ») figure dans l'énoncé de la carte {m}.")
                    break
    return out


def preview(db: Session, sujet: Sujet) -> dict:
    taxonomy = _taxonomy(sujet.subject_id or "math")
    versions = []
    leaks: list[str] = []
    for vi, version in enumerate(sujet.plan_json or []):
        items = []
        for item in version.get("items", []):
            out = {k: item.get(k) for k in ("n", "role_label", "source", "exercise_id", "codes", "response_type",
                                            "level", "points", "status", "replaced", "fill", "rewrite_failed",
                                            "students_in_need", "palier")}
            twins: list[dict] = []
            if item.get("draft_slot"):
                rows = _twins_draft(db, item)
                twins = [_card_from_draft(r) for r in rows[:4]]
                main = rows[0] if rows else None
                out["editable"] = sujet.status in ("ready", "draft")
            elif item.get("exercise_id"):
                row = db.get(GeneratedExercise, item["exercise_id"])
                rows = _twins_bank(db, row) if row else []
                twins = [_card_from_row(r) for r in rows[:4]]
                main = row
                out["editable"] = False
            else:
                main = None
            if main is not None:
                grading = main.grading_json or {}
                expected = main.expected_json or {}
                out["errors"] = _errors_of(grading, expected, grading.get("choices") or [], taxonomy)
                out["bareme"] = scoring.item_bareme(grading, main.response_type)
                out["guides"] = _guides_of(main.statement or "", expected, grading)
                out["relu"] = getattr(main, "source", "") == "forge" and (grading.get("publie_par") != "professeur")
            out["twins"] = twins
            items.append(out)
        versions.append({"key": version["key"], "label": version["label"], "levels": version["levels"],
                         "items": items})
        cards = [(it["n"], it.get("exercise_id") or "", it["twins"][0]) for it in items if it.get("twins")]
        leaks.extend(f"{version['label']} : {w}" if len(sujet.plan_json or []) > 1 else w
                     for w in leak_warnings(cards))
    progress = sujet.progress_json or {}
    return {"id": sujet.id, "status": sujet.status, "title": sujet.title, "kind": sujet.kind,
            "versions": versions, "warnings": (progress.get("warnings") or []) + leaks,
            "consigne_non_suivie": progress.get("consigne_non_suivie") or [],
            "progress": {k: progress.get(k) for k in ("step", "message", "log", "retry_at", "engine")},
            "error_message": sujet.error_message}


def _guides_of(statement: str, expected: dict, grading: dict) -> list[str]:
    from ..statement import guide_texts
    found = guide_texts(statement or "")
    for part in (expected or {}).get("parts") or (grading or {}).get("parts") or []:
        found += guide_texts(part.get("statement") or "")
    return [g.strip() for g in found if g.strip()]


# ------------------------------------------------------------------ retouches (décisions 19, 78)
def _family_path(item: dict) -> Path:
    from .writer import modules
    m = modules()
    run, slot = item["draft_slot"].split("/", 1)
    return m.forge.data_dir() / "runs" / run / "familles" / f"{slot}.json"


def _walk_texts(node, path=""):
    """Messages et guides modifiables de la famille : (chemin, texte, code d'erreur)."""
    if isinstance(node, dict):
        for key, value in node.items():
            sub = f"{path}.{key}" if path else key
            if key in EDITABLE_KEYS and isinstance(value, str):
                yield sub, value, node.get("error") if key == "feedback" else None
            elif key == "text" and isinstance(value, str) and (".guides" in path or "wrong" in path):
                yield sub, value, node.get("error")
            else:
                yield from _walk_texts(value, sub)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _walk_texts(value, f"{path}[{i}]")


def _set_path(node, path: str, value) -> None:
    import re
    tokens = re.findall(r"[^.\[\]]+|\[\d+\]", path)
    for tok in tokens[:-1]:
        node = node[int(tok[1:-1])] if tok.startswith("[") else node[tok]
    last = tokens[-1]
    if last.startswith("["):
        node[int(last[1:-1])] = value
    else:
        node[last] = value


def editable(db: Session, sujet: Sujet, vi: int, n: int) -> dict:
    item = _item(sujet, vi, n)
    if not item.get("draft_slot"):
        raise ValueError("Carte de la banque : utilisez « Adapter avec l'IA » (une nouvelle version sera créée)")
    family = json.loads(_family_path(item).read_text(encoding="utf-8"))
    taxonomy = _taxonomy(sujet.subject_id or "math")
    carte = family.get("carte") or {}
    return {"statement": carte.get("statement") or "", "jeux": family.get("jeux") or [],
            "texts": [{"path": p, "text": t, "code": c or "", "label": taxonomy.get(c or "", "")}
                      for p, t, c in _walk_texts(carte)]}


def _item(sujet: Sujet, vi: int, n: int) -> dict:
    try:
        return next(it for it in sujet.plan_json[vi]["items"] if it["n"] == n)
    except (IndexError, StopIteration, KeyError, TypeError):
        raise ValueError("Carte introuvable")


def apply_edit(db: Session, sujet: Sujet, vi: int, n: int, body: dict) -> dict:
    """Retouche directe, revérifiée aussitôt : contrat, maths (SymPy), rendu. Une retouche
    qui casse la justesse est refusée et la famille revient à son état d'avant."""
    from .writer import modules, _errors_by_slot
    m = modules()
    item = _item(sujet, vi, n)
    if sujet.status not in ("ready",):
        raise ValueError("Le sujet n'est pas modifiable dans cet état")
    path = _family_path(item)
    before = path.read_text(encoding="utf-8")
    family = json.loads(before)
    carte = family.setdefault("carte", {})
    if isinstance(body.get("statement"), str):
        carte["statement"] = body["statement"]
    if isinstance(body.get("jeux"), list) and body["jeux"]:
        family["jeux"] = body["jeux"]
    for p, text in (body.get("texts") or {}).items():
        _set_path(carte, p, text)
    path.write_text(json.dumps(family, ensure_ascii=False, indent=1), encoding="utf-8")
    run = path.parent.parent
    slot = path.stem
    report, _ = m.forge.check(db, run)
    errors = _errors_by_slot(report, m.forge).get(slot)
    if errors:
        path.write_text(before, encoding="utf-8")
        m.forge.check(db, run)
        return {"ok": False, "errors": errors[:8]}
    summary = m.forge.render(db, run)
    blocked = {b.split(".", 1)[0] for b in (set(summary.get("writing") or []) | set(summary.get("too_tall") or []))}
    if slot in blocked:
        path.write_text(before, encoding="utf-8")
        m.forge.check(db, run)
        m.forge.render(db, run)
        return {"ok": False, "errors": ["La carte ne tient plus dans la mise en page : raccourcissez-la."]}
    # Le professeur relit lui-même : la relecture automatique ne rejoue pas ici, le
    # goldfish repassera à la validation sur les cartes retouchées (décision 85).
    payload = m.forge.load_json(run / "payload.json")
    payload["relecture"] = False
    m.forge.dump_json(run / "payload.json", payload)
    try:
        result = m.forge.persist(db, run, replace=True)
    except SystemExit as exc:
        db.rollback()
        path.write_text(before, encoding="utf-8")
        return {"ok": False, "errors": [str(exc)]}
    new_ids = {}
    for line in result.get("written") or []:
        key, _, draft = line.partition(" → ")
        if "." not in key:
            new_ids[key] = draft
    plan = copy.deepcopy(sujet.plan_json)
    for version in plan:
        for it in version["items"]:
            if it.get("run") == run.name and it.get("slot") in new_ids:
                it["exercise_id"] = new_ids[it["slot"]]
                if it.get("slot") == slot:
                    it["edited"] = True
    sujet.plan_json = plan
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ sujets prêts (décision 2)
def ready_matches(db: Session, *, program_id: str, grade_level: str, subject_id: str, kind: str,
                  comps: list[str], settings: dict, class_ids: list[str], limit: int = 4) -> list[dict]:
    wanted = set(comps)
    modes = set(catalog.allowed_modes(kind, settings.get("modes") or []))
    passed = {a.sujet_id for a in db.query(Assessment).filter(Assessment.class_id.in_(class_ids or [""]),
                                                              Assessment.sujet_id.isnot(None))}
    out = []
    for s in (db.query(Sujet).filter(Sujet.status == "published", Sujet.program_id == program_id,
                                     Sujet.grade_level == grade_level, Sujet.subject_id == subject_id,
                                     Sujet.kind == kind).order_by(Sujet.published_at.desc()).limit(200)):
        if s.id in passed or s.source_sujet_id in passed:
            continue
        theirs = set(s.competency_ids_json or [])
        if not wanted or not theirs:
            continue
        coverage = len(wanted & theirs) / len(wanted)
        their_settings = s.settings_json or {}
        if coverage < 0.8 or int(their_settings.get("pages") or 1) != int(settings.get("pages") or 1):
            continue
        if not set(catalog.allowed_modes(kind, their_settings.get("modes") or [])) <= modes:
            continue
        uses = db.query(Assessment).filter(Assessment.sujet_id == s.id).count()
        relu = all(it.get("source") == "bank" or it.get("relu") for v in s.plan_json or [] for it in v.get("items", []))
        out.append({"id": s.id, "title": s.title, "coverage": round(coverage * 100),
                    "pages": their_settings.get("pages") or 1,
                    "modes": catalog.allowed_modes(kind, their_settings.get("modes") or []),
                    "uses": uses, "relu": relu,
                    "items": sum(len(v.get("items", [])) for v in s.plan_json or [])})
        if len(out) >= limit:
            break
    return out


def clone_ready(db: Session, source: Sujet, draft: Sujet) -> None:
    """Reprend un sujet prêt : même plan, aucun appel à l'IA. Les jeux de valeurs
    changent d'eux-mêmes (jumelles tirées par la place de chaque élève)."""
    draft.plan_json = copy.deepcopy(source.plan_json or [])
    for version in draft.plan_json:
        for it in version.get("items", []):
            if it.get("source") in ("new", "adapt"):
                it["source"] = "bank"
            it.pop("draft_slot", None)
    # le plan repris impose sa forme : pages, modes et versions (niveaux ou paliers) ;
    # les guides, l'anti-triche et la note restent ceux du professeur
    theirs = source.settings_json or {}
    draft.settings_json = {**(draft.settings_json or {}),
                           **{k: theirs[k] for k in ("pages", "modes", "diff", "n_levels") if k in theirs}}
    draft.competency_ids_json = list(source.competency_ids_json or draft.competency_ids_json or [])
    draft.title = source.title or draft.title
    draft.source_sujet_id = source.id
    draft.status = "ready"
    draft.progress_json = {"step": "pret", "message": "Sujet prêt repris, sans appel à l'IA"}


# ------------------------------------------------------------------ validation
def validate(db: Session, sujet: Sujet, user: User | None, *, dates: dict | None = None) -> dict:
    if sujet.status != "ready":
        raise ValueError("Le sujet n'est pas prêt")
    if not any(it.get("exercise_id") for v in sujet.plan_json or [] for it in v.get("items", [])):
        raise ValueError("Le sujet n'a aucun exercice")
    # Avant de publier : chaque classe doit pouvoir recevoir sa passation. Sinon le sujet
    # serait publié sans copie, et plus jamais validable.
    assemble.check_classes(db, sujet)
    from .worker import fit_plan
    fit_plan(db, sujet)               # une retouche a pu changer une hauteur : le sujet doit tenir
    published = []
    if not sujet.source_sujet_id:
        published = bank.publish(db, sujet)
    sujet.status = "published"
    sujet.published_at = sujet.published_at or datetime.now(timezone.utc)
    db.commit()
    created = assemble.create_passations(db, sujet, user, dates=dates)
    return {"published": len(published), "assessments": created, "git": bank.push_pending()}


def weekly_count(db: Session, user_id: str | None) -> int:
    from datetime import timedelta
    since = datetime.now(timezone.utc) - timedelta(days=7)
    rows = db.query(Sujet).filter(Sujet.created_by == user_id, Sujet.created_at >= since.replace(tzinfo=None),
                                  Sujet.source_sujet_id.is_(None)).all()
    return sum(1 for s in rows if s.status not in ("draft",) and
               any(it.get("source") in ("new", "adapt") or it.get("draft_slot")
                   for v in s.plan_json or [] for it in v.get("items", [])))

