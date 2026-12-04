"""Un sujet validé devient une passation par classe (décisions 62, 63).

Le contenu est celui du sujet ; chaque classe a son `Assessment`, avec ses copies,
sa correction et ses notes. Les versions du plan deviennent les variantes du moteur
de composition existant (`manual_subject`) : niveaux et paliers par la bande 1-10 de
chaque élève, jumelles par sa place (anti-triche). Un sujet personnalisé (Flash
personnalisé, Remédiation) passe par la création automatique existante, quand la
classe a l'historique qu'elle demande ; sinon, toute la classe reçoit le plan commun.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from ...models import Assessment, ClassTeaching, SchoolClass, Sujet, User
from .. import exercise_gen, job_worker, manual_subject, pdfgen, student_history
from ..education import assert_service_active, framework_for


def guide_mode(settings: dict) -> str:
    if not settings.get("guides"):
        return pdfgen.GUIDES_NONE
    return pdfgen.GUIDES_INCLUDE if settings.get("guides_all") else manual_subject.GUIDES_BY_LEVEL


def _variants(sujet: Sujet) -> list[dict]:
    out = []
    for version in sujet.plan_json or []:
        items = [it for it in version.get("items", []) if it.get("exercise_id")]
        if not items:
            continue
        out.append({"key": version["key"], "label": version["label"], "levels": version["levels"],
                    "items": [{"exercise_id": it["exercise_id"], "rank": rank, "page": 0, "col": 0}
                              for rank, it in enumerate(items)]})
    return out


def _class_rows(db: Session, sujet: Sujet) -> list[tuple[SchoolClass, ClassTeaching, object]]:
    out = []
    for class_id in sujet.class_ids_json or []:
        cls = db.get(SchoolClass, class_id)
        if cls is None or cls.archived_at is not None:
            continue
        teaching = db.query(ClassTeaching).filter_by(class_id=cls.id, subject_id=sujet.subject_id).first()
        fw = framework_for(db, cls, sujet.subject_id, sujet.group_id)
        if teaching is None or fw is None:
            raise ValueError(f"{cls.name} : aucun enseignement de cette matière")
        out.append((cls, teaching, fw))
    return out


def check_classes(db: Session, sujet: Sujet) -> None:
    """Vérifie, sans rien écrire, que chaque classe peut recevoir sa passation."""
    if not _variants(sujet):
        raise ValueError("Le sujet n'a aucun exercice")
    if not _class_rows(db, sujet):
        raise ValueError("Aucune classe active pour ce sujet")


def _date(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def create_passations(db: Session, sujet: Sujet, user: User | None, *,
                      dates: dict | None = None, font_size: int = 10) -> list[str]:
    s = sujet.settings_json or {}
    variants = _variants(sujet)
    if not variants:
        raise ValueError("Le sujet n'a aucun exercice")
    competency_ids = list(dict.fromkeys(sujet.competency_ids_json or []))
    created = []
    for cls, teaching, fw in _class_rows(db, sujet):
        pages = max(1, min(6, int(s.get("pages") or 1)))
        a = Assessment(class_id=cls.id, subject_id=sujet.subject_id, group_id=sujet.group_id,
                       framework_id=fw.id, teacher_profile_id=teaching.teacher_id,
                       created_by=user.id if user else None, sujet_id=sujet.id,
                       type="control" if s.get("note", "control") == "control" else "training",
                       title=sujet.title or "Sujet", pages_target=pages, duplex=pages >= 2,
                       note_base=int(s.get("base") or 20),
                       scheduled_at=_date((dates or {}).get(cls.id)))
        assert_service_active(db, a)
        perso = s.get("diff") == "perso"
        corrected = student_history.corrected_subjects(db, cls.id, sujet.subject_id, sujet.group_id)
        if perso and corrected >= student_history.AUTO_MIN_CORRECTED:
            a.blueprint_json = {"mode": "auto", "competency_ids": competency_ids,
                                "exercise_source": exercise_gen.BANK_SOURCE,
                                "guides": "auto" if s.get("guides") and not s.get("guides_all")
                                else ("include" if s.get("guides") else "none"),
                                "guides_reach_pct": int(s.get("reach") or 25), "problems": False,
                                "sujet_id": sujet.id}
            a.personalization_mode = "individual"
        else:
            kind = "level" if len(variants) > 1 else "none"
            a.blueprint_json = {"mode": "manual", "competency_ids": competency_ids,
                                "guides": guide_mode(s), "composition": manual_subject.COMPOSITION_ENGINE,
                                "guides_reach_pct": int(s.get("reach") or 25), "variant_kind": kind,
                                "variants": variants, "anticheat": bool(s.get("anticheat", True)),
                                "assignments": {k: v for k, v in (s.get("assignments") or {}).items()},
                                "sujet_id": sujet.id}
            a.personalization_mode = "common" if len(variants) == 1 else "common_variants"
        db.add(a)
        db.flush()
        created.append(a.id)
        job_worker.enqueue_generation(db, a, font_size)
    db.commit()
    return created
