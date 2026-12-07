from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.auth import CurrentUser
from app.models import TeamRole, utc_now
from app.planning.ai import ai_enabled
from app.planning.models import Activity, ActivityAssignment, ActivitySkill
from app.teams import accessible_team
from app.web import Database, RecordId, WriteForm, redirect, render
from app.work.models import Blocker, Progress, STATE_LABELS, WorkEvent, WorkState
from app.work.service import (
    WorkAccess, access_activity, ai_busy, ai_capable, approved_activities, dependencies,
    event, evidence_versions, record_blocker, require_assignee, require_ready, transition, work_text,
)

router = APIRouter(prefix="/equipos/{team_id}", include_in_schema=False)
activity_router = APIRouter(prefix="/actividades/{activity_id}")


def load_activity(team_id: RecordId, activity_id: RecordId, database: Database, user: CurrentUser) -> WorkAccess:
    return access_activity(database, team_id, activity_id, user)


ActivityAccess = Annotated[WorkAccess, Depends(load_activity)]


def due_label(activity: Activity) -> str | None:
    today = date.today()
    if activity.status == WorkState.DONE:
        return None
    if activity.deadline < today:
        return "Vencida"
    return "Próxima a vencer" if activity.deadline <= today + timedelta(days=3) else None


@router.get("/tablero")
def board(
    request: Request, team_id: RecordId, database: Database, user: CurrentUser,
    mias: bool = False, responsable: str = "", estado: str = "",
):
    team, _ = accessible_team(database, team_id, user)
    members = sorted(team.members, key=lambda member: member.user.name.casefold())
    valid_responsibles = {"sin-asignar", *(str(member.user_id) for member in members)}
    if (estado and estado not in STATE_LABELS) or (responsable and responsable not in valid_responsibles):
        raise HTTPException(422, "Selecciona filtros válidos para este equipo.")
    query = approved_activities(team_id).options(selectinload(Activity.assignment).selectinload(ActivityAssignment.user))
    if mias or responsable and responsable != "sin-asignar":
        query = query.where(Activity.assignment.has(user_id=user.id if mias else int(responsable)))
    elif responsable:
        query = query.where(~Activity.assignment.has())
    if estado:
        query = query.where(Activity.status == estado)
    activities = database.scalars(query.order_by(Activity.deadline, Activity.id)).all()
    columns = {state: [activity for activity in activities if activity.status == state]
               for state in STATE_LABELS if not estado or estado == state}
    return render(
        request, "work_board.html", team=team, members=members, columns=columns, labels=STATE_LABELS,
        mias=mias, responsable=responsable, estado=estado, due_label=due_label,
    )


@activity_router.get("")
def activity_detail(request: Request, access: ActivityAccess, database: Database):
    activity = access.activity
    prerequisites = dependencies(database, activity)
    versions = list(evidence_versions(database, activity.id))
    latest = versions[0] if versions and versions[0].review_status == "pendiente" else None
    can_review = bool(latest and access.reviewer(latest))
    nominee = latest.reviewer_id if latest else None
    excluded = {access.assignee_id, latest.author_id if latest else None}
    nominees = [member for member in access.team.members if member.user_id not in excluded]
    eligible = bool(latest) and (access.team.project.teacher_id not in excluded | {None} or any(
        member.role == TeamRole.COORDINATOR or member.user_id == nominee for member in nominees
    ))
    return render(
        request, "work_detail.html", access=access, activity=activity, team=access.team, prerequisites=prerequisites,
        ready=all(item.status == WorkState.DONE for item in prerequisites), labels=STATE_LABELS, due=due_label(activity),
        versions=versions, latest=latest, can_review=can_review, nominees=nominees, eligible=eligible,
        ai_busy=ai_busy, ai_capable=ai_capable, ai_configured=ai_enabled(request.app.state.settings),
        size_limit=request.app.state.settings.evidence_max_mb,
        progress=database.scalars(select(Progress).filter_by(activity_id=activity.id).order_by(Progress.id.desc())).all(),
        blockers=database.scalars(select(Blocker).filter_by(activity_id=activity.id).order_by(Blocker.id.desc())).all(),
        history=database.scalars(select(WorkEvent).filter_by(activity_id=activity.id).order_by(WorkEvent.id.desc())).all(),
    )


@activity_router.post("/iniciar")
def start_work(request: Request, _form: WriteForm, access: ActivityAccess, database: Database):
    require_assignee(access)
    if access.activity.status not in {WorkState.PENDING, WorkState.CORRECTION}:
        raise HTTPException(409, "La actividad no puede iniciarse en su estado actual.")
    require_ready(database, access.activity)
    transition(database, access, WorkState.ACTIVE)
    event(database, access, "inicio", "Se inició o retomó el trabajo.")
    database.commit()
    return detail_redirect(request, access, "Actividad en progreso.")


@activity_router.post("/avances")
def add_progress(request: Request, form: WriteForm, access: ActivityAccess, database: Database):
    require_assignee(access)
    if access.activity.status not in {WorkState.ACTIVE, WorkState.BLOCKED, WorkState.CORRECTION}:
        raise HTTPException(409, "En este estado no se pueden registrar avances.")
    progress = Progress(
        activity_id=access.activity.id, author_id=access.user.id,
        description=work_text(form, "description", "avance"),
        difficulties=work_text(form, "difficulties", "dificultades", required=False),
        support=work_text(form, "support", "solicitud de apoyo", required=False),
    )
    database.add(progress)
    event(database, access, "avance", progress.description)
    database.commit()
    return detail_redirect(request, access, "Avance registrado.")


@activity_router.post("/bloquear")
def report_blocker(request: Request, form: WriteForm, access: ActivityAccess, database: Database):
    record_blocker(database, access, work_text(form, "description", "bloqueo"))
    database.commit()
    return detail_redirect(request, access, "Bloqueo registrado.")


@activity_router.post("/resolver")
def resolve_blocker(request: Request, form: WriteForm, access: ActivityAccess, database: Database):
    require_assignee(access)
    blocker = database.scalar(select(Blocker).filter_by(activity_id=access.activity.id, resolved_at=None))
    if access.activity.status != WorkState.BLOCKED or blocker is None:
        raise HTTPException(409, "No hay un bloqueo activo que resolver.")
    blocker.solution = work_text(form, "solution", "solución")
    blocker.resolved_at = utc_now()
    blocker.resolved_by_id = access.user.id
    transition(database, access, WorkState.ACTIVE)
    event(database, access, "bloqueo_resuelto", blocker.solution)
    database.commit()
    return detail_redirect(request, access, "Bloqueo resuelto. La actividad volvió a En progreso.")


def detail_redirect(request: Request, access: WorkAccess, notice: str):
    return redirect(request, "activity_detail", notice, team_id=access.team.id, activity_id=access.activity.id)


router.include_router(activity_router)
