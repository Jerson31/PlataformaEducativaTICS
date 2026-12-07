from datetime import date

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ProjectCompetency, Team, TeamMember, UserCompetency, utc_now
from app.planning.ai import REQUEST_LEASE
from app.planning.allocation import Decision, Member
from app.planning.models import (
    AcceptanceCriterion, Activity, ActivityAssignment, ActivityDependency, ActivitySkill, TeamPlan,
)
from app.planning.schema import Proposal, competency_name, empty_proposal, ordered_tasks, validate_proposal
from app.work.models import WorkState

def active_request(plan: TeamPlan | None) -> bool:
    return bool(plan and plan.requested_at and plan.requested_at + REQUEST_LEASE > utc_now())


def draft_for(database: Session, team_id: int) -> TeamPlan | None:
    return database.scalar(select(TeamPlan).filter_by(team_id=team_id, approved_at=None))


def new_draft(database: Session, team_id: int) -> TeamPlan:
    draft = TeamPlan(team_id=team_id, proposal=empty_proposal().model_dump(mode="json"))
    database.add(draft)
    database.flush()
    return draft


def checked_draft(database: Session, team_id: int, form, *, allow_create: bool = False) -> TeamPlan:
    draft = draft_for(database, team_id)
    if active_request(draft):
        raise HTTPException(409, "Ya se está generando una propuesta. Espera antes de volver a intentar.")
    if draft is None and allow_create and form.get("stamp") == "nuevo":
        return new_draft(database, team_id)
    if draft is None or form.get("stamp") != f"{draft.id}:{draft.revision}":
        raise HTTPException(409, "El borrador cambió. Vuelve a abrir la planificación.")
    return draft


def catalog(team: Team) -> dict[str, ProjectCompetency]:
    return {item.name_key: item for item in team.project.requirements}


def confirm_competencies(database: Session, team: Team, proposal: Proposal) -> int:
    existing = catalog(team)
    additions = []
    for suggestion in proposal.competencies:
        name = competency_name(suggestion)
        key = name.casefold()
        if key not in existing:
            item = ProjectCompetency(project_id=team.project_id, name=name, name_key=key)
            additions.append(item)
            existing[key] = item
    database.add_all(additions)
    return len(additions)


def team_members(database: Session, team: Team, *, excluding: set[int] | None = None) -> tuple[list[TeamMember], list[Member]]:
    roster = sorted(team.members, key=lambda member: (member.user.name.casefold(), member.user_id))
    profiles: dict[int, dict[str, tuple[int, bool]]] = {member.user_id: {} for member in roster}
    statements = database.execute(
        select(UserCompetency, ProjectCompetency.name_key)
        .join(ProjectCompetency, ProjectCompetency.id == UserCompetency.requirement_id)
        .where(UserCompetency.project_id == team.project_id, UserCompetency.user_id.in_(profiles))
    )
    for statement, key in statements:
        profiles[statement.user_id][key] = (statement.level, statement.interested)
    booked_query = (select(ActivityAssignment.user_id, func.sum(Activity.hours))
        .join(Activity, Activity.id == ActivityAssignment.activity_id)
        .join(TeamPlan, TeamPlan.id == Activity.plan_id)
        .where(TeamPlan.team_id == team.id, Activity.status != WorkState.DONE)
        .group_by(ActivityAssignment.user_id)
    )
    if excluding:
        booked_query = booked_query.where(Activity.id.not_in(excluding))
    booked = dict(database.execute(booked_query).all())
    return roster, [
        Member(member.user_id, member.available_hours, profiles[member.user_id], booked.get(member.user_id, 0))
        for member in roster
    ]


def profile_gaps(members: list[Member], names: list[str]) -> dict[int, list[str]]:
    return {
        member.user_id: (
            (["Declara horas semanales"] if member.weekly_hours is None else [])
            + [f"Declara {name}" for name in names if competency_name(name).casefold() not in member.skills]
        )
        for member in members
    }


def store_proposal(draft: TeamPlan, proposal: Proposal, *, clear_choices: bool = False) -> None:
    draft.proposal = proposal.model_dump(mode="json")
    draft.revision += 1
    if clear_choices:
        draft.choices = {}
        draft.manual = []


def publish(database: Session, plan: TeamPlan, proposal: Proposal, skills: dict, decisions: dict[str, Decision], reviewer: int) -> None:
    tasks: dict[str, Activity] = {}
    for item in ordered_tasks(proposal.tasks):
        task = Activity(
            plan_id=plan.id, key=item.key, title=item.title, description=item.description,
            difficulty=item.difficulty, hours=item.hours, priority=item.priority,
            deadline=item.deadline, expected_evidence=item.evidence,
        )
        task.criteria = [AcceptanceCriterion(description=criterion) for criterion in item.criteria]
        task.skills = [ActivitySkill(
            competency_id=skills[competency_name(skill.name).casefold()].id,
            level=skill.level, essential=skill.essential,
        ) for skill in item.skills]
        selection = decisions[item.key]
        if selection.user_id is not None and selection.factors is not None:
            task.assignment = ActivityAssignment(user_id=selection.user_id, score=round(selection.factors.score, 2))
        database.add(task)
        tasks[item.key] = task
    database.flush()
    for item in proposal.tasks:
        for predecessor in item.dependencies:
            database.add(ActivityDependency(
                plan_id=plan.id, activity_id=tasks[item.key].id, predecessor_id=tasks[predecessor].id,
            ))
    plan.approved_at = utc_now()
    plan.approved_by_id = reviewer
    plan.revision += 1


def validate_dates(proposal: Proposal, end: date) -> date:
    start = date.today()
    if start > end:
        raise ValueError("La fecha límite del proyecto ya pasó. Actualízala antes de distribuir o aprobar.")
    validate_proposal(proposal, start, end)
    return start
