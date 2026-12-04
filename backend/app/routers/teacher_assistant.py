from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, StringConstraints
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import current_user
from ..models import Job, User
from ..services import roster
from ..services import teacher_assistant as assistant

router = APIRouter(prefix="/api/teacher-assistant", tags=["teacher-assistant"])


class RequestIn(BaseModel):
    request: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]
    page: assistant.Page = "dashboard"


class ConfirmationIn(BaseModel):
    version: int


def _job(db: Session, user_id: str) -> Job | None:
    return db.query(Job).filter_by(id=assistant.job_id(user_id), type=assistant.JOB_TYPE,
                                   created_by=user_id).first()


@router.get("")
def latest(db: Session = Depends(get_db), user: User = Depends(current_user)):
    assistant.require_teacher(db, user)
    return assistant.job_view(_job(db, user.id))


@router.post("", status_code=202)
def submit(body: RequestIn, tasks: BackgroundTasks, db: Session = Depends(get_db),
           user: User = Depends(current_user)):
    assistant.require_teacher(db, user)
    job = _job(db, user.id)
    if job and assistant.is_running(job):
        raise HTTPException(409, "Une demande est déjà en cours.")
    version = job.attempts + 1 if job else 1
    values = dict(status="running", attempts=version, payload_json={"request": body.request},
                  updated_at=assistant.timestamp())
    if job:
        changed = db.execute(update(Job).where(
            Job.id == job.id, Job.attempts == job.attempts, Job.status == job.status,
        ).values(**values)).rowcount
        if not changed:
            raise HTTPException(409, "La demande a changé. Réessayez.")
    else:
        job = Job(id=assistant.job_id(user.id), type=assistant.JOB_TYPE, created_by=user.id, **values)
        db.add(job)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Une demande est déjà en cours.") from exc
    tasks.add_task(assistant.run, user.id, version, body.request, body.page)
    return assistant.job_view(job)


@router.post("/confirm")
def confirm(body: ConfirmationIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    assistant.require_teacher(db, user)
    job = _job(db, user.id)
    if not job or job.attempts != body.version:
        raise HTTPException(409, "Cette proposition a expiré.")
    if job.status in ("applied", "refused"):
        return assistant.job_view(job)
    data = job.payload_json
    if job.status != "ready" or "action" not in data:
        raise HTTPException(409, "Aucune action à confirmer.")
    claimed = db.execute(update(Job).where(
        Job.id == job.id, Job.attempts == body.version, Job.status == "ready",
    ).values(status="applied")).rowcount
    if not claimed:
        # L'autre confirmation a déjà validé la même proposition.
        db.expire(job)
        if job.attempts == body.version and job.status in ("applied", "refused"):
            return assistant.job_view(job)
        raise HTTPException(409, "Cette proposition a expiré.")
    data = dict(data)
    action = assistant.Answer.model_validate({"message": data["message"], "action": data["action"]}).action
    try:
        with db.begin_nested():
            data["result"] = assistant.apply_action(db, action, data["preview"])
    except roster.RosterError as exc:
        job.status = "refused"
        data["error"] = str(exc)
    job.payload_json = data
    job.updated_at = assistant.timestamp()
    db.commit()
    return assistant.job_view(job)
