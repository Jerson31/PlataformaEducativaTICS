from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.messaging.delivery import enqueue
from app.models import Team, TeamMember, TeamRole, User, utc_now
from app.planning.ai import REQUEST_LEASE
from app.planning.models import Activity, ActivityDependency, TeamPlan
from app.teams import accessible_team
from app.work.models import Blocker, Evidence, STATE_LABELS, WorkEvent, WorkState


@dataclass(frozen=True)
class WorkAccess:
    activity: Activity
    team: Team
    membership: TeamMember | None
    user: User

    @property
    def assignee_id(self) -> int | None:
        return self.activity.assignment.user_id if self.activity.assignment else None

    @property
    def assigned(self) -> bool:
        return self.membership is not None and self.assignee_id == self.user.id

    @property
    def manager(self) -> bool:
        return self.membership is None or self.membership.role == TeamRole.COORDINATOR

    def reviewer(self, evidence: Evidence) -> bool:
        return self.user.id not in {evidence.author_id, self.assignee_id} and (
            self.manager or self.user.id == evidence.reviewer_id
        )


def approved_activities(team_id: int):
    return select(Activity).join(TeamPlan).where(TeamPlan.team_id == team_id, TeamPlan.approved_at.is_not(None))


def access_activity(database: Session, team_id: int, activity_id: int, user: User) -> WorkAccess:
    team, membership = accessible_team(database, team_id, user)
    activity = database.scalar(approved_activities(team_id).where(Activity.id == activity_id))
    if activity is None:
        raise HTTPException(404, "No se encontró la actividad en este equipo.")
    return WorkAccess(activity, team, membership, user)


def require_assignee(access: WorkAccess) -> None:
    if not access.assigned:
        raise HTTPException(403, "Solo el responsable puede registrar el trabajo de esta actividad.")


def dependencies(database: Session, activity: Activity) -> list[Activity]:
    return list(database.scalars(select(Activity).join(
        ActivityDependency, ActivityDependency.predecessor_id == Activity.id,
    ).where(ActivityDependency.activity_id == activity.id).order_by(Activity.id)))


def require_ready(database: Session, activity: Activity) -> None:
    if any(item.status != WorkState.DONE for item in dependencies(database, activity)):
        raise HTTPException(409, "Completa primero las actividades de las que depende esta actividad.")


def event(database: Session, access: WorkAccess, kind: str, description: str, evidence_id: int | None = None) -> None:
    database.add(WorkEvent(
        activity_id=access.activity.id, team_id=access.team.id, project_id=access.team.project_id,
        actor_id=access.user.id, evidence_id=evidence_id, kind=kind, description=description,
    ))


def transition(database: Session, access: WorkAccess, state: WorkState) -> None:
    prior = access.activity.status
    access.activity.status = state
    event(database, access, "estado", f"{STATE_LABELS[prior]} → {STATE_LABELS[state]}")


def record_blocker(database: Session, access: WorkAccess, description: str) -> None:
    require_assignee(access)
    if access.activity.status != WorkState.ACTIVE:
        raise HTTPException(409, "Solo se pueden bloquear actividades en progreso.")
    blocker = Blocker(activity_id=access.activity.id, team_id=access.team.id,
                      author_id=access.user.id, description=description)
    database.add(blocker)
    transition(database, access, WorkState.BLOCKED)
    event(database, access, "bloqueo", description)
    coordinator = database.scalar(select(TeamMember).filter_by(team_id=access.team.id, role=TeamRole.COORDINATOR))
    if coordinator is not None:
        enqueue(database, coordinator.user_id, access.activity.id, "bloqueo", blocker.id)


def work_text(form, key: str, label: str, *, limit: int = 3000, required: bool = True) -> str:
    value = str(form.get(key, "")).strip()
    if len(value) > limit or (required and not value):
        raise HTTPException(422, f"Revisa el campo «{label}»; admite hasta {limit} caracteres.")
    return value


def evidence_versions(database: Session, activity_id: int):
    return database.scalars(select(Evidence).where(Evidence.activity_id == activity_id).order_by(Evidence.version.desc()))


def ai_busy(evidence: Evidence) -> bool:
    return bool(evidence.ai_requested_at and evidence.ai_requested_at + REQUEST_LEASE > utc_now())


def ai_capable(evidence: Evidence) -> bool:
    return evidence.kind == "imagen" or (evidence.kind != "enlace" and bool(evidence.content))
