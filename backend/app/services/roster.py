"""Arrivées et départs d'élèves en cours d'année.

Un départ n'efface rien : l'élève sort des listes, des carnets à venir et des
prochains sujets (`active` faux), mais ses copies, ses notes et son suivi
restent, et les sujets déjà imprimés gardent sa feuille. La suppression
définitive est réservée à une saisie erronée, c'est-à-dire à un élève qui n'a
encore aucune copie : effacer une copie déjà générée laisse sa page dans le
PDF imprimé, et tout ce qui se repère par position dans ce PDF se décale.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import Assessment, CompetencyEvidence, Copy, SchoolClass, Student
from .security import new_pseudonym


class RosterError(ValueError):
    """Mouvement refusé ; le message est destiné au professeur."""


def _day(value: date | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value.date()
    return datetime(value.year, value.month, value.day)


def _today() -> datetime:
    return _day(date.today())


def parse_names(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def roster(db: Session, school_class: SchoolClass) -> list[dict]:
    """Tous les élèves de la classe, partis compris, dans l'ordre de la liste."""
    rows = (db.query(Student).filter_by(class_id=school_class.id)
            .order_by(Student.order_index, Student.id).all())
    copies: dict[str, int] = {}
    if rows:
        for (student_id,) in (db.query(Copy.student_id)
                              .filter(Copy.student_id.in_([s.id for s in rows])).all()):
            copies[student_id] = copies.get(student_id, 0) + 1
    from .manual_subject import late_copy_subjects
    return [{
        "id": s.id, "name": s.name, "order_index": s.order_index, "active": bool(s.active),
        # sujets déjà générés (non validés) où l'élève n'a pas de feuille
        "missing_subjects": [{"id": a.id, "title": a.title, "status": a.status}
                             for a in late_copy_subjects(db, s)],
        "arrived_at": s.arrived_at.date().isoformat() if s.arrived_at else None,
        "left_at": s.left_at.date().isoformat() if s.left_at else None,
        "copy_count": copies.get(s.id, 0),
    } for s in rows]


def add_arrivals(db: Session, school_class: SchoolClass, names: list[str],
                 arrived_at: date | None = None) -> list[Student]:
    """Ajoute des élèves en fin de liste. Sans date, ils sont considérés présents
    depuis la rentrée (saisie initiale de la classe)."""
    names = [n.strip() for n in names if n and n.strip()]
    if not names:
        raise RosterError("Indiquez au moins un nom d'élève.")
    last = (db.query(Student.order_index).filter_by(class_id=school_class.id)
            .order_by(Student.order_index.desc()).first())
    start = last[0] + 1 if last else 0
    created = []
    for offset, name in enumerate(names):
        student = Student(class_id=school_class.id, name=name, order_index=start + offset,
                          llm_pseudonym=new_pseudonym(), arrived_at=_day(arrived_at))
        db.add(student)
        created.append(student)
    db.flush()
    return created


def pending_copies(db: Session, student: Student) -> list[Assessment]:
    """Sujets déjà générés qui contiennent une feuille de cet élève et ne sont pas
    encore corrigés : sa feuille y reste (le lot imprimé ne change pas)."""
    return (db.query(Assessment).join(Copy, Copy.assessment_id == Assessment.id)
            .filter(Copy.student_id == student.id, Assessment.status != "finalized")
            .order_by(Assessment.created_at).all())


def record_departure(db: Session, student: Student, left_at: date | None = None) -> datetime:
    day = _day(left_at) or _today()
    if day > _today():
        raise RosterError("La date de départ ne peut pas être dans le futur : "
                          "enregistrez le départ le jour venu.")
    if student.arrived_at and day < student.arrived_at:
        raise RosterError("La date de départ précède la date d'arrivée de l'élève.")
    student.active = False
    student.left_at = day
    return day


def cancel_departure(db: Session, student: Student) -> None:
    """Réintègre un élève parti (départ saisi par erreur, ou retour dans la classe) :
    il retrouve sa place dans la liste."""
    if student.active:
        raise RosterError("Cet élève est déjà dans la classe.")
    student.active = True
    student.left_at = None


def remove_entry(db: Session, student: Student) -> None:
    """Supprime un élève saisi par erreur. Refusé dès qu'il existe une copie ou une
    trace de suivi : il faut alors enregistrer un départ."""
    # L'élève a déjà été autorisé par l'appelant. Une copie ou une trace liée à
    # une autre matière doit aussi protéger sa fiche, même hors du périmètre ORM.
    copies = Copy.__table__
    if db.execute(select(copies.c.student_id).where(copies.c.student_id == student.id).limit(1)).first():
        raise RosterError("Cet élève a déjà des copies : enregistrez plutôt son départ, "
                          "pour garder ses notes et ne pas décaler les sujets imprimés.")
    from ..models import (CompetencyStateHistory, GroupStudent, StudentCompetencyState,
                          StudentLearningEvent, StudentLevel, StudentReport)
    # tout ce que data_admin.delete_student effacerait avec l'élève
    for model in (CompetencyEvidence, StudentCompetencyState, CompetencyStateHistory,
                  StudentLevel, StudentReport, StudentLearningEvent):
        table = model.__table__
        if db.execute(select(table.c.student_id).where(table.c.student_id == student.id).limit(1)).first():
            raise RosterError("Cet élève a déjà un suivi : enregistrez plutôt son départ.")
    from . import data_admin
    # requête de table, hors périmètre ORM : les groupes d'un autre professeur de la
    # classe ne doivent pas garder une inscription vers un élève effacé
    groups = GroupStudent.__table__
    db.execute(delete(groups).where(groups.c.student_id == student.id))
    data_admin.delete_student(db, student)
