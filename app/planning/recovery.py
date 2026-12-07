from datetime import date

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Team, User
from app.planning.allocation import Decision, allocate
from app.planning.models import Activity, ActivityAssignment, ActivityDependency, TeamPlan
from app.planning.schema import Proposal, RequiredSkill
from app.planning.service import team_members
from app.work.models import WorkEvent, WorkState


def approved_plan(database: Session, team_id: int, plan_id: int) -> TeamPlan:
    plan = database.scalar(select(TeamPlan).filter_by(id=plan_id, team_id=team_id).where(TeamPlan.approved_at.is_not(None)))
    if plan is None:
        raise HTTPException(404, "No se encontró esa planificación aprobada.")
    return plan


def calculate(database: Session, team: Team, plan: TeamPlan, targets: list[Activity], fixed: dict[str, int]):
    """Recalcula sobre IDs existentes y reserva el trabajo que no forma parte del cambio."""
    roster, members = team_members(database, team, excluding={activity.id for activity in targets})
    load = {member.user_id: member.previous_hours for member in members}
    if not targets:
        return {}, roster, members, load
    start = date.today()
    original = {item.key: item for item in Proposal.model_validate(plan.proposal).tasks}
    activities = {item.id: item for item in plan.activities}
    predecessors: dict[int, list[Activity]] = {item.id: [] for item in activities.values()}
    for dependency in database.scalars(select(ActivityDependency).filter_by(plan_id=plan.id)):
        predecessors[dependency.activity_id].append(activities[dependency.predecessor_id])

    member_by_id = {member.user_id: member for member in members}
    tasks = {}
    reasons = {}
    for activity in activities.values():
        if activity.key not in original:
            raise HTTPException(409, "La actividad no coincide con su plan aprobado.")
        tasks[activity.key] = original[activity.key].model_copy(update={
            "hours": activity.hours, "deadline": activity.deadline,
            "dependencies": [item.key for item in predecessors[activity.id]],
            "skills": [RequiredSkill(name=skill.competency.name, level=skill.level, essential=skill.essential)
                       for skill in activity.skills],
        })
    active = set()
    for activity in targets:
        if start <= activity.deadline <= team.project.deadline:
            active.add(activity.key)
        else:
            reasons[activity.key] = Decision(None, reason="La fecha de esta actividad está vencida o fuera del proyecto; ajusta la fecha límite.")

    # Calcula una cota temporal también para las predecesoras no seleccionadas
    # (incluidas las vencidas o sin responsable); no modifica su estado ni sus datos.
    completed = {}
    reserved = {}
    for activity in activities.values():
        if activity.key in active:
            continue
        reserved[activity.key] = 0.0
        if activity.status == WorkState.DONE:
            completed[activity.key] = 0.0
        elif activity.assignment and (member := member_by_id.get(activity.assignment.user_id)) and member.weekly_hours:
            reserved[activity.key] = member.previous_hours * 7 / member.weekly_hours
    decisions, load = allocate(
        list(tasks.values()), members, start, team.project.deadline, fixed,
        dependency_finishes=completed, reserved=reserved,
    )
    return {**decisions, **reasons}, roster, members, load


def record_assignment(
    database: Session, team: Team, activity: Activity, decision: Decision, actor: User, justification: str = "",
) -> bool:
    current = activity.assignment
    if current is not None and current.user_id == decision.user_id:
        return False
    previous_name = current.user.name if current else "Sin responsable"
    successor = database.get(User, decision.user_id)
    score = round(decision.factors.score, 2)
    if current:
        current.user_id, current.score = successor.id, score
    else:
        activity.assignment = ActivityAssignment(user_id=successor.id, score=score)
    description = f"Responsable: {previous_name} → {successor.name}."
    if justification:
        description += f" Justificación: {justification}"
    database.add(WorkEvent(
        activity_id=activity.id, team_id=team.id, project_id=team.project_id, actor_id=actor.id,
        kind="reasignacion" if current else "asignacion", description=description,
    ))
    return True
