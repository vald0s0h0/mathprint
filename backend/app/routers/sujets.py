"""Assistant de création de sujets (docs/idees/forge-sujets-decisions.md).

Parcours : classes et type → contenu → réglages → plan → aperçu et retouches →
validation, qui publie les exercices pour tous et crée une passation par classe.
"""
from __future__ import annotations

import copy
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import settings as app_settings
from ..db import get_db
from ..deps import current_user, require_role
from ..models import (
    Assessment, ClassTeaching, Competency, GeneratedExercise, SchoolClass, Sujet, SystemSetting,
    TeacherProfile, User,
)
from ..services import generation, student_history
from ..services.education import assessment_students, framework_for
from ..services.sujets import bank, catalog, ia, planner, service, worker

router = APIRouter(prefix="/api/sujets", tags=["sujets"])

FLAG_KEY = "assistant_sujets"


# ------------------------------------------------------------------ interrupteur (décision 80)
@router.get("/enabled")
def enabled(db: Session = Depends(get_db)):
    row = db.get(SystemSetting, FLAG_KEY)
    return {"enabled": bool((row.value_json or {}).get("value")) if row else False}


class FlagIn(BaseModel):
    enabled: bool


@router.put("/enabled", dependencies=[Depends(require_role("admin"))])
def set_enabled(body: FlagIn, db: Session = Depends(get_db)):
    row = db.get(SystemSetting, FLAG_KEY) or SystemSetting(key=FLAG_KEY)
    row.value_json = {"value": body.enabled}
    db.merge(row)
    db.commit()
    return {"enabled": body.enabled}


@router.get("/admin/status", dependencies=[Depends(require_role("admin"))])
def admin_status(db: Session = Depends(get_db)):
    return {"engines": ia.status(), "git": bank.git_enabled(), "pending_push": bank.pending(),
            "queue": [{"id": s.id, "title": s.title, "status": s.status}
                      for s in db.query(Sujet).filter(Sujet.status.in_(("queued", "writing", "paused")))
                      .order_by(Sujet.created_at)],
            "weekly_cap": app_settings.ia_sujets_par_semaine}


# ------------------------------------------------------------------ classes et types
def _classes(db: Session, ids: list[str]) -> list[SchoolClass]:
    rows = [db.get(SchoolClass, i) for i in dict.fromkeys(ids)]
    rows = [r for r in rows if r is not None and r.archived_at is None]
    if len(rows) != len(set(ids)):
        raise HTTPException(404, "Classe inaccessible")
    if len({(r.grade_level, r.program_id) for r in rows}) > 1:
        raise HTTPException(422, "Plusieurs classes : même niveau et même programme (décision 62)")
    return rows


def _subject_of(db: Session, cls: SchoolClass, subject_id: str | None, user: User | None = None) -> str:
    """La matière du sujet : celle demandée, sinon celle que CE professeur enseigne dans
    la classe (décision 76 : pas de choix de matière), sinon la première."""
    teachings = db.query(ClassTeaching).filter_by(class_id=cls.id).all()
    if subject_id and any(t.subject_id == subject_id for t in teachings):
        return subject_id
    if not teachings:
        raise HTTPException(422, f"{cls.name} : aucun enseignement")
    if user is not None:
        profile = db.query(TeacherProfile).filter_by(user_id=user.id).first()
        mine = [t for t in teachings if profile and t.teacher_id == profile.id]
        if mine:
            return mine[0].subject_id
    return teachings[0].subject_id


@router.get("/classes")
def class_info(class_ids: str, subject_id: str | None = None, db: Session = Depends(get_db),
               user: User = Depends(current_user)):
    """Historique, niveaux et élèves des classes choisies, et types de sujet possibles."""
    rows = _classes(db, [c for c in class_ids.split(",") if c])
    subject = _subject_of(db, rows[0], subject_id, user)
    out = []
    levels = {lvl: 0 for lvl in range(1, 11)}
    for cls in rows:
        corrected = student_history.corrected_subjects(db, cls.id, subject, None)
        students = assessment_students(db, Assessment(class_id=cls.id))
        entries = []
        for st in students:
            lvl = generation._student_level(db, st.id, subject)
            if corrected:
                levels[lvl] += 1
            entries.append({"id": st.id, "name": st.name, "level": lvl if corrected else None})
        out.append({"id": cls.id, "name": cls.name, "corrected": corrected, "students": entries})
    return {"subject_id": subject, "grade_level": rows[0].grade_level, "program_id": rows[0].program_id,
            "classes": out, "levels": [{"level": k, "count": v} for k, v in levels.items()],
            "kinds": catalog.available_kinds(rows[0].program_id, rows[0].grade_level)}


# ------------------------------------------------------------------ brouillon et plan
class SujetIn(BaseModel):
    class_ids: list[str]
    kind: Literal["flash", "varie", "probleme", "remediation", "examen"]
    competency_ids: list[str] = []
    settings: dict = {}
    prompt: str = Field(default="", max_length=1000)
    title: str = ""
    subject_id: str | None = None
    group_id: str | None = None


def _settings(kind: str, raw: dict) -> dict:
    s = {**catalog.defaults(kind), **{k: v for k, v in (raw or {}).items() if v is not None}}
    s["pages"] = max(1, min(4, int(s.get("pages") or 1)))
    s["base"] = int(s.get("base") or 20)
    if s["base"] not in (5, 10, 20):
        raise HTTPException(422, "Base de notation : 5, 10 ou 20")
    s["modes"] = catalog.allowed_modes(kind, s.get("modes") or [])
    if not s["modes"]:
        raise HTTPException(422, "Cochez au moins un mode de réponse")
    if s.get("diff") == "perso" and kind not in catalog.PERSO_KINDS:
        s["diff"] = "commun"
    s["n_levels"] = max(2, min(5, int(s.get("n_levels") or 3)))
    s["reach"] = max(0, min(100, int(s.get("reach") if s.get("reach") is not None else 25)))
    return s


def _check_comps(db: Session, cls: SchoolClass, subject: str, group_id, ids: list[str]) -> str:
    fw = framework_for(db, cls, subject, group_id)
    if fw is None:
        raise HTTPException(422, "Référentiel absent pour cette classe")
    if ids:
        found = db.query(Competency).filter(Competency.id.in_(set(ids)), Competency.framework_id == fw.id).count()
        if found != len(set(ids)):
            raise HTTPException(422, "Compétences incompatibles avec le programme de la classe")
    return fw.id


def _title(db: Session, comps: list[str], given: str) -> str:
    if given.strip():
        return given.strip()[:120]
    rows = db.query(Competency).filter(Competency.id.in_(comps or [""])).all()
    names = list(dict.fromkeys(c.chapter_name for c in rows))
    return (" · ".join(names[:2]) + ("…" if len(names) > 2 else "")) or "Sujet"


def _evaluated_comps(db: Session, class_ids: list[str], framework_id: str) -> list[str]:
    """Compétences évaluées depuis la rentrée (Remédiation, décision 31)."""
    from ..models import Copy, CopyItem, CopyItemResult
    since = planner.school_year_start()
    ids = [i for (i,) in db.query(CopyItemResult.competency_id)
           .join(CopyItem, CopyItem.id == CopyItemResult.copy_item_id)
           .join(Copy, Copy.id == CopyItem.copy_id)
           .join(Assessment, Assessment.id == Copy.assessment_id)
           .filter(Assessment.class_id.in_(class_ids), Assessment.created_at >= since).distinct()
           if i]
    allowed = {c.id for c in db.query(Competency).filter_by(framework_id=framework_id)}
    return [i for i in ids if i in allowed]


def _apply_body(db: Session, sujet: Sujet, body: SujetIn, user: User) -> None:
    rows = _classes(db, body.class_ids)
    subject = _subject_of(db, rows[0], body.subject_id, user)
    fw_id = _check_comps(db, rows[0], subject, body.group_id, body.competency_ids)
    comps = list(dict.fromkeys(body.competency_ids))
    if body.kind == "remediation" and not comps:
        comps = _evaluated_comps(db, [r.id for r in rows], fw_id)
    sujet.kind = body.kind
    sujet.subject_id = subject
    sujet.framework_id = fw_id
    sujet.grade_level = rows[0].grade_level
    sujet.program_id = rows[0].program_id
    sujet.class_ids_json = [r.id for r in rows]
    sujet.group_id = body.group_id
    sujet.settings_json = _settings(body.kind, body.settings)
    sujet.competency_ids_json = comps
    sujet.prompt = (body.prompt or "")[:1000]
    sujet.title = _title(db, comps, body.title)
    sujet.created_by = sujet.created_by or user.id


def _replan(db: Session, sujet: Sujet) -> None:
    gab = catalog.exam_gabarit(sujet.program_id, sujet.grade_level) if sujet.kind == "examen" else None
    if sujet.kind == "examen" and gab is None:
        raise HTTPException(422, "Pas de gabarit d'examen pour ce niveau")
    try:
        sujet.plan_json = planner.build_plan(db, kind=sujet.kind, comps=sujet.competency_ids_json or [],
                                             settings=sujet.settings_json or {},
                                             class_ids=sujet.class_ids_json or [], user_id=sujet.created_by,
                                             gabarit=gab)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _out(db: Session, sujet: Sujet) -> dict:
    progress = sujet.progress_json or {}
    return {"id": sujet.id, "title": sujet.title, "kind": sujet.kind, "status": sujet.status,
            "settings": sujet.settings_json, "competency_ids": sujet.competency_ids_json,
            "class_ids": sujet.class_ids_json, "prompt": sujet.prompt, "plan": sujet.plan_json,
            "summary": planner.summary(sujet.plan_json or []),
            "progress": {k: progress.get(k) for k in ("step", "message", "log", "retry_at", "engine",
                                                         "warnings", "consigne_non_suivie")},
            "queue_position": worker.queue_position(db, sujet) if sujet.status in ("queued", "writing") else None,
            "source_sujet_id": sujet.source_sujet_id, "error_message": sujet.error_message}


@router.post("")
def create_draft(body: SujetIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    sujet = Sujet(status="draft")
    _apply_body(db, sujet, body, user)
    if not sujet.competency_ids_json:
        raise HTTPException(422, "Cochez au moins une compétence")
    db.add(sujet)
    _replan(db, sujet)
    db.commit()
    return _out(db, sujet) | {"ready": _ready(db, sujet)}


@router.put("/{sujet_id}")
def update_draft(sujet_id: str, body: SujetIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    sujet = _draft(db, sujet_id, user)
    _apply_body(db, sujet, body, user)
    if not sujet.competency_ids_json:
        raise HTTPException(422, "Cochez au moins une compétence")
    _replan(db, sujet)
    db.commit()
    return _out(db, sujet) | {"ready": _ready(db, sujet)}


def _mine(db: Session, sujet_id: str, user: User | None) -> Sujet:
    """Un professeur ne voit que ses sujets ; un sujet publié se lit par tous."""
    sujet = db.get(Sujet, sujet_id)
    if sujet is None:
        raise HTTPException(404, "Sujet introuvable")
    if user is not None and user.role != "admin" and sujet.created_by not in (None, user.id) \
            and sujet.status != "published":
        raise HTTPException(404, "Sujet introuvable")
    return sujet


def _draft(db: Session, sujet_id: str, user: User | None = None) -> Sujet:
    sujet = _mine(db, sujet_id, user)
    if sujet.status != "draft":
        raise HTTPException(409, "Ce sujet n'est plus un brouillon")
    return sujet


def _ready(db: Session, sujet: Sujet) -> list[dict]:
    if sujet.kind == "remediation":
        return []
    return service.ready_matches(db, program_id=sujet.program_id, grade_level=sujet.grade_level,
                                 subject_id=sujet.subject_id, kind=sujet.kind,
                                 comps=sujet.competency_ids_json or [], settings=sujet.settings_json or {},
                                 class_ids=sujet.class_ids_json or [])


@router.get("/{sujet_id}")
def get_sujet(sujet_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    sujet = _mine(db, sujet_id, user)
    return _out(db, sujet)


# ------------------------------------------------------------------ retouches du plan
class PlanEditIn(BaseModel):
    action: Literal["remove", "replace", "add", "move", "new"]
    version: int = 0
    n: int | None = None
    exercise_id: str | None = None
    direction: int = 0
    competency_id: str | None = None


@router.get("/{sujet_id}/candidates")
def candidates(sujet_id: str, version: int = 0, n: int | None = None, db: Session = Depends(get_db),
               user: User = Depends(current_user)):
    """Trois cartes de la banque pour remplacer ou ajouter (mêmes compétences, modes
    cochés, pas encore faites par ces classes, Indigo exclu)."""
    sujet = _mine(db, sujet_id, user)
    s = sujet.settings_json or {}
    item = None
    if n is not None:
        item = next((it for it in sujet.plan_json[version]["items"] if it["n"] == n), None)
    comps = item["competency_ids"] if item else sujet.competency_ids_json or []
    bank_ = planner.load_bank(db, sujet.competency_ids_json or [], user_id=user.id,
                              class_ids=sujet.class_ids_json or [], guides=bool(s.get("guides")))
    used = {it.get("exercise_id") for v in sujet.plan_json or [] for it in v["items"]}
    bank_.used.update(bank_.family(r) for r in bank_.rows if r.id in used)
    out = []
    modes = catalog.allowed_modes(sujet.kind, s.get("modes") or [])
    level = item["level"] if item else 2
    for _ in range(3):
        row = planner.pick(bank_, comps=comps, mode=None, modes=modes, level=level,
                           situation=bool(item and item.get("situation")))
        if row is None:
            break
        bank_.used.add(bank_.family(row))
        comp = db.get(Competency, row.competency_id)
        out.append({"id": row.id, "statement": (row.statement or "")[:220], "response_type": row.response_type,
                    "difficulty": row.difficulty_level, "competency": comp.short_id or comp.code if comp else "",
                    "relu": (row.grading_json or {}).get("publie_par") != "professeur",
                    "seconds": planner.manual_subject.estimated_seconds(row),
                    "card": service._card_from_row(row)})
    return out


@router.patch("/{sujet_id}/plan")
def edit_plan(sujet_id: str, body: PlanEditIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    sujet = _draft(db, sujet_id, user)
    plan = copy.deepcopy(sujet.plan_json or [])
    try:
        version = plan[body.version]
    except IndexError:
        raise HTTPException(404, "Version introuvable")
    items = version["items"]
    idx = next((i for i, it in enumerate(items) if it["n"] == body.n), None)
    comp_ids = sujet.competency_ids_json or []
    comp_map = planner._codes(db, comp_ids)
    bank_ = planner.load_bank(db, comp_ids, user_id=user.id, class_ids=sujet.class_ids_json or [],
                              guides=bool((sujet.settings_json or {}).get("guides")))
    if body.action == "remove" and idx is not None:
        items.pop(idx)
    elif body.action == "move" and idx is not None:
        j = max(0, min(len(items) - 1, idx + (1 if body.direction > 0 else -1)))
        items[idx], items[j] = items[j], items[idx]
    elif body.action in ("replace", "add") and body.exercise_id:
        row = db.get(GeneratedExercise, body.exercise_id)
        if row is None or row.competency_id not in comp_ids:
            raise HTTPException(422, "Carte hors des compétences du sujet")
        spec = {"role": "complement", "label": "Complément", "level": row.difficulty_level or 2,
                "size": "M", "situation": False}
        if body.action == "replace" and idx is not None:
            old = items[idx]
            spec.update(role=old["role"], label=old["role_label"], situation=old.get("situation", False))
            items[idx] = planner._item_from_row(old["n"], spec, row, comp_map, bank_)
        else:
            items.append(planner._item_from_row(len(items) + 1, spec, row, comp_map, bank_))
    elif body.action == "new":
        comp = body.competency_id or (comp_ids[0] if comp_ids else None)
        modes = catalog.allowed_modes(sujet.kind, (sujet.settings_json or {}).get("modes") or [])
        spec = {"role": "complement", "label": "Complément", "level": 2, "size": "M", "situation": False,
                "modes": None, "small": False, "points": None}
        if idx is not None:
            old = items[idx]
            spec.update(role=old["role"], label=old["role_label"], level=old["level"], size=old["size"],
                        situation=old.get("situation", False))
            items[idx] = planner._new_item(old["n"], spec, old["competency_ids"], comp_map, None, modes)
        else:
            items.append(planner._new_item(len(items) + 1, spec, [comp], comp_map, None, modes))
    else:
        raise HTTPException(422, "Retouche invalide")
    items.sort(key=lambda it: (bool(it.get("situation")), 0))
    for n, it in enumerate(items, start=1):
        it["n"] = n
    planner._points(items, int((sujet.settings_json or {}).get("base") or 20), gabarit_points=sujet.kind == "examen")
    sujet.plan_json = plan
    db.commit()
    return _out(db, sujet)


class AmendIn(BaseModel):
    prompt: str = Field(default="", max_length=1000)


AMEND_SYSTEM = ("Tu ajustes le plan d'un sujet d'évaluation d'après la demande d'un professeur. "
                "Les réglages l'emportent sur la demande. Réponds uniquement par un objet JSON.")


@router.post("/{sujet_id}/amend")
def amend(sujet_id: str, body: AmendIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Appel court au modèle (décision 6) : pour chaque carte, garder, adapter ou
    écrire ; plus la liste des demandes qu'il n'a pas pu suivre (68)."""
    sujet = _draft(db, sujet_id, user)
    if body.prompt.strip():
        sujet.prompt = body.prompt.strip()[:1000]
    if not sujet.prompt.strip():
        raise HTTPException(422, "Écrivez d'abord une consigne")
    lines = []
    for vi, version in enumerate(sujet.plan_json or []):
        for it in version["items"]:
            text = ""
            if it.get("exercise_id"):
                row = db.get(GeneratedExercise, it["exercise_id"])
                text = " ".join((row.statement or "").split())[:140] if row else ""
            lines.append(f"v{vi} n{it['n']} · {it['role_label']} · {it['response_type']} · "
                         f"{it['source']} · {', '.join(it.get('codes') or [])} · {text}")
    s = sujet.settings_json or {}
    text = (f"Réglages : type {sujet.kind}, {s.get('pages')} page(s), modes {', '.join(s.get('modes') or [])}.\n"
            f"Plan actuel :\n" + "\n".join(lines) +
            f"\n\nDemande du professeur :\n<<<\n{sujet.prompt}\n>>>\n\n"
            'Rends {"cartes": [{"version": 0, "n": 1, "action": "garder|adapter|ecrire|retirer", '
            '"demande": "ce que la carte doit respecter"}], "non_suivi": ["demande non suivie : raison"]}. '
            "N'écris que les cartes à changer.")
    usage = list(sujet.usage_json or [])
    try:
        answer, _engine = ia.ask(AMEND_SYSTEM, text, usage=usage)
    except ia.IAUnavailable as exc:
        raise HTTPException(503, f"{exc} : réessayez plus tard") from exc
    sujet.usage_json = usage
    plan = copy.deepcopy(sujet.plan_json or [])
    for change in (answer or {}).get("cartes") or []:
        try:
            version = plan[int(change.get("version", 0))]
            item = next(it for it in version["items"] if it["n"] == int(change.get("n")))
        except (IndexError, StopIteration, TypeError, ValueError):
            continue
        action = change.get("action")
        if action == "retirer":
            version["items"].remove(item)
        elif action == "adapter" and item.get("exercise_id"):
            item.update(source="adapt", ask=str(change.get("demande") or "")[:300])
        elif action == "ecrire":
            item.update(source="new", exercise_id=None, ask=str(change.get("demande") or "")[:300],
                        write="big" if item.get("situation") or item.get("size") in ("M", "L", "XL") else "small")
    for version in plan:
        for n, it in enumerate(version["items"], start=1):
            it["n"] = n
    sujet.plan_json = plan
    progress = dict(sujet.progress_json or {})
    progress["consigne_non_suivie"] = [str(x) for x in (answer or {}).get("non_suivi") or []][:10]
    sujet.progress_json = progress
    db.commit()
    return _out(db, sujet)


# ------------------------------------------------------------------ lancement
class StartIn(BaseModel):
    assignments: dict[str, str] = {}


@router.post("/{sujet_id}/start")
def start(sujet_id: str, body: StartIn | None = None, db: Session = Depends(get_db),
          user: User = Depends(current_user)):
    sujet = _draft(db, sujet_id, user)
    if body and body.assignments:
        s = dict(sujet.settings_json or {})
        s["assignments"] = body.assignments
        sujet.settings_json = s
    needs_ia = any(it.get("source") in ("new", "adapt") for v in sujet.plan_json or [] for it in v["items"])
    if not any(v["items"] for v in sujet.plan_json or []):
        raise HTTPException(422, "Le plan est vide")
    if needs_ia:
        if user.role != "admin" and service.weekly_count(db, user.id) >= app_settings.ia_sujets_par_semaine:
            raise HTTPException(429, f"{app_settings.ia_sujets_par_semaine} sujets écrits par l'IA cette "
                                     "semaine : reprenez un sujet prêt, ou attendez la semaine prochaine.")
        if not ia.available():
            raise HTTPException(503, "Aucun moteur d'IA disponible pour le moment")
        sujet.status = "queued"
        sujet.progress_json = {"step": "file", "message": "En file d'attente"}
        db.commit()
        worker.wake()
    else:
        sujet.status = "ready"
        sujet.progress_json = {"step": "pret", "message": "Sujet composé avec la banque, sans appel à l'IA"}
        db.commit()
    return _out(db, sujet)


@router.post("/{sujet_id}/retry")
def retry(sujet_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Relance un sujet en échec : il repart de sa dernière étape, le travail fait est gardé."""
    sujet = _mine(db, sujet_id, user)
    if sujet.status != "failed":
        raise HTTPException(409, "Seul un sujet en échec se relance")
    if not ia.available():
        raise HTTPException(503, "Aucun moteur d'IA disponible pour le moment")
    sujet.status = "queued"
    sujet.error_message = None
    progress = dict(sujet.progress_json or {})
    progress.update(step="file", message="Relancé : en file d'attente")
    sujet.progress_json = progress
    db.commit()
    worker.wake()
    return _out(db, sujet)


@router.post("/{sujet_id}/use-ready/{ready_id}")
def use_ready(sujet_id: str, ready_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    sujet = _draft(db, sujet_id, user)
    source = db.get(Sujet, ready_id)
    if source is None or source.status != "published":
        raise HTTPException(404, "Sujet prêt introuvable")
    service.clone_ready(db, source, sujet)
    db.commit()
    return _out(db, sujet)


# ------------------------------------------------------------------ aperçu et retouches
@router.get("/{sujet_id}/preview")
def preview(sujet_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    sujet = _mine(db, sujet_id, user)
    return service.preview(db, sujet)


@router.get("/{sujet_id}/items/{version}/{n}/edit")
def item_editable(sujet_id: str, version: int, n: int, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    sujet = _mine(db, sujet_id, user)
    try:
        return service.editable(db, sujet, version, n)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


class ItemEditIn(BaseModel):
    statement: str | None = None
    jeux: list[dict] | None = None
    texts: dict[str, str] = {}


@router.patch("/{sujet_id}/items/{version}/{n}")
def item_edit(sujet_id: str, version: int, n: int, body: ItemEditIn, db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    sujet = _mine(db, sujet_id, user)
    try:
        result = service.apply_edit(db, sujet, version, n, body.model_dump(exclude_none=True))
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    if not result.get("ok"):
        raise HTTPException(422, {"message": "Retouche refusée par les contrôles", "errors": result["errors"]})
    return service.preview(db, sujet)


class AskIn(BaseModel):
    instruction: str = Field(min_length=2, max_length=500)


@router.post("/{sujet_id}/items/{version}/{n}/ask", status_code=202)
def item_ask(sujet_id: str, version: int, n: int, body: AskIn, db: Session = Depends(get_db),
             user: User = Depends(current_user)):
    sujet = _mine(db, sujet_id, user)
    if sujet.status != "ready":
        raise HTTPException(409, "Le sujet n'est pas prêt")
    if not ia.available():
        raise HTTPException(503, "Aucun moteur d'IA disponible pour le moment")
    worker.submit_rewrite(sujet.id, version, n, body.instruction)
    sujet.status = "writing"
    db.commit()
    return {"status": "writing"}


class ValidateIn(BaseModel):
    dates: dict[str, str] = {}


@router.post("/{sujet_id}/validate")
def validate(sujet_id: str, body: ValidateIn | None = None, db: Session = Depends(get_db),
             user: User = Depends(current_user)):
    sujet = _mine(db, sujet_id, user)
    try:
        result = service.validate(db, sujet, user, dates=(body.dates if body else None))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return result | {"sujet": _out(db, sujet)}


# ------------------------------------------------------------------ liste (décision 79)
@router.get("")
def list_sujets(db: Session = Depends(get_db), user: User = Depends(current_user)):
    out = []
    q = db.query(Sujet).order_by(Sujet.created_at.desc())
    if user.role != "admin":
        q = q.filter(Sujet.created_by == user.id)
    for s in q.limit(200):
        passations = []
        for a in db.query(Assessment).filter(Assessment.sujet_id == s.id).all():
            cls = db.get(SchoolClass, a.class_id)
            passations.append({"id": a.id, "class_name": cls.name if cls else "?", "status": a.status})
        out.append({"id": s.id, "title": s.title, "kind": s.kind, "status": s.status,
                    "created_at": str(s.created_at), "passations": passations,
                    "message": (s.progress_json or {}).get("message")})
    return out


@router.delete("/{sujet_id}")
def delete_sujet(sujet_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    sujet = _mine(db, sujet_id, user)
    if sujet.status in ("published", "writing", "queued"):
        raise HTTPException(409, "Un sujet publié ou en cours d'écriture ne se supprime pas")
    db.delete(sujet)
    db.commit()
    return {"ok": True}
