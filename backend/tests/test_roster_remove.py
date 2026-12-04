"""Suppression d'une fiche saisie par erreur : rien ne doit survivre à l'élève, même
dans les groupes d'un autre professeur que le périmètre ORM ne montre pas."""
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import (ClassTeaching, GroupStudent, SchoolClass, Student, TeacherProfile,
                        TeachingGroup, User)
from app.services import access, roster


def test_removing_a_student_clears_every_teachers_groups(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'roster.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    with sessions() as db:
        for key, subject in (("math", "math"), ("fr", "francais")):
            db.add(User(id=key, email=f"{key}@example.test", password_hash="x", role="teacher"))
            db.add(TeacherProfile(id=f"p-{key}", name=key, user_id=key, program_id="fr"))
            db.add(ClassTeaching(id=f"t-{key}", class_id="c", teacher_id=f"p-{key}", subject_id=subject))
            db.add(TeachingGroup(id=f"g-{key}", teaching_id=f"t-{key}", path_id="path", name=key))
            db.add(GroupStudent(group_id=f"g-{key}", student_id="s"))
        db.add(SchoolClass(id="c", name="5e A", grade_level="5e"))
        db.add(Student(id="s", name="Lina", class_id="c", llm_pseudonym="p"))
        db.commit()
    with sessions() as db:
        access.scope_session(db, db.get(User, "math"))
        # le périmètre du professeur de maths ne voit que son propre groupe
        assert [g.group_id for g in db.query(GroupStudent)] == ["g-math"]
        roster.remove_entry(db, db.get(Student, "s"))
        db.commit()
    with sessions() as db:
        table = GroupStudent.__table__
        assert db.execute(select(table.c.group_id)).all() == []
        assert db.get(Student, "s") is None
