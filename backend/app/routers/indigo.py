"""Banque admin (Indigo) : catalogue, verdicts de relecture et publication. Admin seul.

Les exercices naissent dans Astra (manuels) et dans l'assistant Sujets ; l'ancienne
extraction « dans l'app » (pages, vision, LLM, heures creuses, packs) a été retirée le
04/12 (docs/audit/2026-12-04-audit-plateforme.md, décision 4). Restent les routes de
l'écran Banque (`ExerciseCatalog`, mode admin) et les images des cartes.
"""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_role
from ..models import Competency, CompetencyFramework, GeneratedExercise, IndigoExercise, User
from ..services import indigo

router = APIRouter(prefix="/api/indigo", tags=["indigo"],
                   dependencies=[Depends(require_role("admin"))])


# ------------------------------------------------------------- compétences

def _paths(paths: str | None) -> list[str] | None:
    return [p for p in (paths or "").split(",") if p] or None


def _catalog_competencies(db: Session, grade_level: str, program_id: str, subject_id: str,
                          paths: list[str] | None = None, any_path: bool = False) -> list[Competency]:
    """Compétences du cycle dans le programme choisi (« all » : tous les programmes).
    Sans `paths`, les référentiels sans série ; avec `paths`, ceux de ces séries
    (ex. ci-C, ci-D : une filière du lycée ivoirien) ; `any_path` : toutes."""
    frameworks = (db.query(CompetencyFramework.id)
                  .filter_by(grade_level=grade_level, subject_id=subject_id)
                  .filter(CompetencyFramework.status != "archived"))
    if paths:
        frameworks = frameworks.filter(CompetencyFramework.path_id.in_(paths))
    elif not any_path:
        frameworks = frameworks.filter(CompetencyFramework.path_id.is_(None))
    if program_id != "all":
        frameworks = frameworks.filter_by(program_id=program_id)
    return (db.query(Competency).filter(Competency.framework_id.in_(frameworks))
            .order_by(Competency.order_index).all())


# ------------------------------------------------------------------ exercices

@router.get("/summary")
def summary(grade_level: str = "3e", db: Session = Depends(get_db),
            program_id: str = "fr", subject_id: str = "math", paths: str | None = None):
    """Arbre Domaine > Chapitre > Compétence avec compteurs séparés.

    Les exercices sont rattachés à une compétence. Les problèmes sont
    transverses et agrégés une seule fois au niveau du chapitre ; les mêmes
    compteurs de chapitre sont renvoyés sur chaque ligne afin que l'UI puisse
    les afficher dans des cellules fusionnées.
    """
    rows = _catalog_competencies(db, grade_level, program_id, subject_id, _paths(paths))
    by_id = {c.id: c for c in rows}
    series = {f.id: (f.path_id.split("-", 1)[1] if f.path_id and "-" in f.path_id else f.path_id)
              for f in db.query(CompetencyFramework).filter(
                  CompetencyFramework.id.in_({c.framework_id for c in rows}))}
    chapter_key = lambda c: f"{c.framework_id}\0{c.domain_code}\0{c.chapter_code}"
    work: dict[str, dict] = {}
    families: dict[str, set] = {}
    published_families: dict[str, set] = {}
    problem_work: dict[str, dict] = {}
    review_counts: dict[str, int] = {}
    update_counts: dict[str, int] = {}
    exercises = db.query(IndigoExercise).filter(IndigoExercise.competency_id.in_(list(by_id))).all()
    updates = indigo.publication_updates(db, exercises)
    for ex in exercises:
        if updates.get(ex.id):
            update_counts[ex.competency_id] = update_counts.get(ex.competency_id, 0) + 1
        if indigo.needs_review(ex):
            review_counts[ex.competency_id] = review_counts.get(ex.competency_id, 0) + 1
        status = "validated" if ex.status == "validated" else "draft"
        comp = by_id[ex.competency_id]
        if ex.badge_type in ("probleme", "enigme"):
            problem_work.setdefault(chapter_key(comp), {"draft": 0, "validated": 0})[status] += 1
        else:
            work.setdefault(ex.competency_id, {"draft": 0, "validated": 0})[status] += 1
            twin = (ex.grading_json or {}).get("twin") or {}
            families.setdefault(ex.competency_id, set()).add(twin.get("group") or ex.id)
    pub: dict[str, int] = {}
    problem_pub: dict[str, int] = {}
    published = (db.query(GeneratedExercise)
                 .filter(GeneratedExercise.source.in_(indigo.PUBLISHED_SOURCES),
                         GeneratedExercise.competency_id.in_(list(by_id))).all())
    for ex in published:
        comp = by_id[ex.competency_id]
        if ex.kind == "probleme":
            key = chapter_key(comp)
            problem_pub[key] = problem_pub.get(key, 0) + 1
        else:
            pub[ex.competency_id] = pub.get(ex.competency_id, 0) + 1
            published_families.setdefault(ex.competency_id, set()).add(ex.twin_group or ex.id)
    out = []
    for c in rows:
        w = work.get(c.id, {"draft": 0, "validated": 0})
        p = pub.get(c.id, 0)
        pw = problem_work.get(chapter_key(c), {"draft": 0, "validated": 0})
        pp = problem_pub.get(chapter_key(c), 0)
        total = w["draft"] + w["validated"]
        done = total > 0 and w["draft"] == 0 and p > 0 and p >= w["validated"]
        out.append({"competency_id": c.id, "short_id": c.short_id, "label": c.label,
                    "domain_code": c.domain_code, "domain_name": c.domain_name,
                    "chapter_code": c.chapter_code, "chapter_name": c.chapter_name,
                    "recommended_minutes": c.recommended_minutes, "chapter_hours": c.chapter_hours,
                    "framework_id": c.framework_id, "series": series.get(c.framework_id),
                    "merge": c.merge_json,
                    "draft": w["draft"], "validated": w["validated"],
                    "published": p, "done": done,
                    "family_total": len(families.get(c.id, set())),
                    "family_published": len(published_families.get(c.id, set())),
                    "needs_review": review_counts.get(c.id, 0),
                    "needs_update": update_counts.get(c.id, 0),
                    "problem_draft": pw["draft"],
                    "problem_validated": pw["validated"],
                    "problem_published": pp})
    return out


class PublishSelection(BaseModel):
    grade_level: str
    program_id: str
    subject_id: str
    competency_ids: list[str] = Field(min_length=1)
    fingerprint: str | None = None


def _publication_selection(body: PublishSelection, db: Session) -> dict:
    allowed = {c.id for c in _catalog_competencies(db, body.grade_level, body.program_id, body.subject_id,
                                                   any_path=True)}
    if not set(body.competency_ids) <= allowed:
        raise HTTPException(400, "Une compétence est hors du cycle, pays ou de la matière sélectionnés.")
    return indigo.publication_selection(db, body.competency_ids)


@router.post('/publish-selection/preview')
def preview_publication_selection(body: PublishSelection, db: Session = Depends(get_db)):
    plan = _publication_selection(body, db)
    return {k: v for k, v in plan.items() if k != 'rows'}


@router.post('/publish-selection')
def publish_selection(body: PublishSelection, db: Session = Depends(get_db),
                      user: User = Depends(require_role('admin'))):
    plan = _publication_selection(body, db)
    if not body.fingerprint or body.fingerprint != plan['fingerprint']:
        raise HTTPException(409, 'La sélection a changé. Rouvrez la confirmation pour actualiser le bilan.')
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    for ex in plan['rows']:
        if ex.status != 'validated':
            ex.status, ex.validated_by, ex.validated_at, ex.updated_at = 'validated', user.id, now, now
    return {'published': indigo.publish_rows(db, plan['rows']), 'skipped': plan['skipped']}


@router.post("/competencies/{competency_id}/publish")
def publish_competency(competency_id: str, db: Session = Depends(get_db),
                       user: User = Depends(require_role("admin"))):
    """Bouton « Tout publier » : les exercices d'une compétence, sauf ceux à reprendre."""
    if db.get(Competency, competency_id) is None:
        raise HTTPException(404, "Compétence introuvable")
    return indigo.publish_competency(db, competency_id, user.id)


@router.get("/exercises")
def list_exercises(competency_id: str | None = None, extraction_id: str | None = None,
                   status: str | None = None, chapter_id: str | None = None,
                   category: str | None = None, db: Session = Depends(get_db)):
    if chapter_id:
        comp = db.get(Competency, chapter_id)
        if not comp:
            raise HTTPException(404, "Chapitre introuvable")
        ids = [c.id for c in db.query(Competency).filter_by(
            framework_id=comp.framework_id, chapter_code=comp.chapter_code,
            domain_code=comp.domain_code).all()]
        rows = db.query(IndigoExercise).filter(IndigoExercise.competency_id.in_(ids),
                    IndigoExercise.badge_type.in_(("probleme", "enigme"))).all()
        if status:
            rows = [r for r in rows if r.status == status]
        rows.sort(key=lambda r: (r.difficulty, indigo._exercise_number_key(r)))
        updates = indigo.publication_updates(db, rows)
        return [{**indigo.exercise_out(db, ex), "needs_update": updates.get(ex.id, False)} for ex in rows]
    rows = indigo.list_exercises(db, competency_id, extraction_id, status)
    if category == "exercise":
        rows = [r for r in rows if r.badge_type not in ("probleme", "enigme")]
    updates = indigo.publication_updates(db, rows)
    return [{**indigo.exercise_out(db, ex), "needs_update": updates.get(ex.id, False)} for ex in rows]


class ReviewVerdictIn(BaseModel):
    value: Literal["like", "dislike"] | None = None
    comment: str | None = Field(default=None, max_length=5000)
    cause: Literal["fait_faux", "regle_matiere", "format_rendu", "consigne", "pedagogie"] | None = None


@router.put("/exercises/{exercise_id}/review-verdict")
def set_review_verdict(exercise_id: str, body: ReviewVerdictIn, db: Session = Depends(get_db)):
    ex = db.get(IndigoExercise, exercise_id)
    if ex is None:
        raise HTTPException(404, "Exercice introuvable")
    indigo.set_review_verdict(db, ex, body.value, body.comment, body.cause)
    return {"id": exercise_id, "review_verdict": body.value,
            "review_comment": (ex.raw_ocr_json or {}).get("review_comment", ""),
            "review_cause": (ex.raw_ocr_json or {}).get("review_cause"),
            "review_history": (ex.raw_ocr_json or {}).get("review_history", []),
            "needs_review": indigo.needs_review(ex)}


@router.get("/exercises/{exercise_id}/crop.png")
def exercise_crop(exercise_id: str, db: Session = Depends(get_db)):
    ex = db.get(IndigoExercise, exercise_id)
    if ex is None or not ex.crop_path:
        raise HTTPException(404, "Crop introuvable")
    path = indigo.crop_abs_path(ex.crop_path)
    if not path.exists():
        raise HTTPException(404, "Fichier de crop absent")
    return FileResponse(path, media_type="image/png")


@router.get("/exercises/{exercise_id}/figure.png")
def exercise_figure(exercise_id: str, db: Session = Depends(get_db)):
    ex = db.get(IndigoExercise, exercise_id)
    if ex is None or not ex.figure_path:
        raise HTTPException(404, "Figure introuvable")
    path = indigo.crop_abs_path(ex.figure_path)
    if not path.exists():
        raise HTTPException(404, "Fichier de figure absent")
    # FileResponse pose ETag + Last-Modified ; no-cache force la revalidation
    # (304) pour qu'un recadrage de la figure soit vu aussitôt.
    return FileResponse(path, media_type="image/png",
                        headers={"Cache-Control": "private, no-cache"})
