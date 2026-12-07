from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.auth import CurrentUser, Teacher
from app.models import ProjectEnrollment, ProjectType, Team, TeamMember, TeamRole, User, UserCompetency, UserRole
from app.permissions import accessible_project, project_membership, registered_student
from app.planning.models import Activity, ActivityAssignment, TeamPlan
from app.profiles import LEVEL_NAMES
from app.web import MAX_DATABASE_ID, Database, RecordId, WriteForm, redirect, render, save_changes
from app.work.models import WorkState

router = APIRouter(include_in_schema=False)


def accessible_team(database: Database, team_id: int, user: CurrentUser):
    not_found = "No se encontró el equipo."
    team = database.get(Team, team_id)
    if team is not None:
        _, membership = accessible_project(database, team.project_id, user, not_found=not_found)
        if membership is None or membership.team_id == team.id:
            return team, membership
    raise HTTPException(404, not_found)


def require_team_manager(membership: TeamMember | None) -> None:
    if membership is not None and membership.role != TeamRole.COORDINATOR:
        raise HTTPException(403, "Solo el docente y el coordinador pueden gestionar integrantes.")


def get_team_member(database: Database, team: Team, member_id: int) -> TeamMember:
    member = database.get(TeamMember, member_id)
    if member is None or member.team_id != team.id:
        raise HTTPException(404, "No se encontró el integrante en este equipo.")
    return member


@router.post("/proyectos/{project_id}/equipos")
def create_team(request: Request, project_id: RecordId, form: WriteForm, database: Database, teacher: Teacher):
    project, _ = accessible_project(database, project_id, teacher)
    name = " ".join(str(form.get("name", "")).split())
    if not 1 <= len(name) <= 100:
        raise HTTPException(422, "Escribe un nombre de equipo de hasta 100 caracteres.")
    team = Team(project_id=project.id, name=name)
    database.add(team)
    save_changes(database, "Ya existe un equipo con ese nombre en el proyecto.")
    return redirect(request, "team_detail", "Equipo creado.", team_id=team.id)


@router.get("/equipos/{team_id}")
def team_detail(request: Request, team_id: RecordId, database: Database, user: CurrentUser):
    team, membership = accessible_team(database, team_id, user)
    is_teacher = membership is None
    can_manage = is_teacher or (membership is not None and membership.role == TeamRole.COORDINATOR)
    autonomous = team.project.project_type == ProjectType.AUTONOMOUS
    members = database.scalars(
        select(TeamMember).join(User).options(selectinload(TeamMember.user))
        .where(TeamMember.team_id == team.id).order_by(User.name, User.id)
    ).all()
    candidates = []
    declarations = {}
    if can_manage and not autonomous:
        enrolled = select(ProjectEnrollment.user_id).where(ProjectEnrollment.project_id == team.project_id)
        assigned = select(TeamMember.user_id).where(TeamMember.project_id == team.project_id)
        candidates = database.scalars(
            select(User).where(User.role == UserRole.STUDENT, User.id.in_(enrolled), User.id.not_in(assigned))
            .order_by(User.name, User.id)
        ).all()
    if can_manage:
        statements = database.scalars(select(UserCompetency).where(
            UserCompetency.project_id == team.project_id,
            UserCompetency.user_id.in_([member.user_id for member in members]),
        ))
        declarations = {(item.user_id, item.requirement_id): item for item in statements}
    return render(
        request, "team_detail.html", team=team, members=members, is_teacher=is_teacher,
        can_manage=can_manage, autonomous=autonomous, candidates=candidates, declarations=declarations, levels=LEVEL_NAMES,
    )


@router.post("/equipos/{team_id}/integrantes")
def add_member(request: Request, team_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    team, membership = accessible_team(database, team_id, user)
    require_team_manager(membership)
    autonomous = team.project.project_type == ProjectType.AUTONOMOUS
    if autonomous:
        student_id = registered_student(database, str(form.get("email", ""))).id
    else:
        user_id = str(form.get("user_id", ""))
        if not user_id.isascii() or not user_id.isdecimal() or len(user_id) > 19 or not 0 < int(user_id) <= MAX_DATABASE_ID:
            raise HTTPException(422, "Selecciona un estudiante habilitado para este proyecto.")
        student_id = int(user_id)
    enrollment = database.get(ProjectEnrollment, (team.project_id, student_id))
    if not autonomous and (enrollment is None or enrollment.user.role != UserRole.STUDENT):
        raise HTTPException(422, "El estudiante no está habilitado para este proyecto.")
    if project_membership(database, team.project_id, student_id) is not None:
        raise HTTPException(409, "El estudiante ya pertenece a un equipo de este proyecto.")
    if enrollment is None:
        database.add(ProjectEnrollment(project_id=team.project_id, user_id=student_id))
        database.flush()
    database.add(TeamMember(team_id=team.id, project_id=team.project_id, user_id=student_id))
    save_changes(database, "El estudiante ya pertenece a un equipo de este proyecto.")
    return redirect(request, "team_detail", "Integrante añadido.", team_id=team_id)


@router.post("/equipos/{team_id}/integrantes/{member_id}/retirar")
def remove_member(request: Request, team_id: RecordId, member_id: RecordId, _form: WriteForm, database: Database, user: CurrentUser):
    team, membership = accessible_team(database, team_id, user)
    require_team_manager(membership)
    member = get_team_member(database, team, member_id)
    if member.role == TeamRole.COORDINATOR:
        if team.project.project_type == ProjectType.AUTONOMOUS:
            raise HTTPException(409, "No se puede retirar al estudiante que creó y coordina el proyecto autónomo.")
        raise HTTPException(409, "El docente debe designar otro coordinador antes de retirar a este integrante.")
    assigned = select(Activity.id).join(TeamPlan).join(ActivityAssignment).where(
        TeamPlan.team_id == team.id, ActivityAssignment.user_id == member.user_id,
    )
    if database.scalar(assigned.where(Activity.status.not_in({WorkState.PENDING, WorkState.DONE})).limit(1)) is not None:
        raise HTTPException(409, "Este integrante tiene actividades iniciadas. Debe completar su revisión antes de retirarlo.")
    pending = assigned.where(Activity.status == WorkState.PENDING)
    released = database.execute(delete(ActivityAssignment).where(
        ActivityAssignment.user_id == member.user_id, ActivityAssignment.activity_id.in_(pending),
    )).rowcount
    database.delete(member)
    save_changes(database, "No se pudo retirar el integrante.")
    notice = "Integrante retirado del equipo."
    if released:
        notice += " Sus actividades pendientes quedaron sin responsable."
    return redirect(request, "team_detail", notice, team_id=team_id)


@router.post("/equipos/{team_id}/integrantes/{member_id}/coordinacion")
def set_coordinator(request: Request, team_id: RecordId, member_id: RecordId, _form: WriteForm, database: Database, teacher: Teacher):
    team, _ = accessible_team(database, team_id, teacher)
    member = get_team_member(database, team, member_id)
    previous = database.scalar(select(TeamMember).filter_by(team_id=team.id, role=TeamRole.COORDINATOR))
    if previous is not None and previous.id != member.id:
        previous.role = TeamRole.MEMBER
        database.flush()
    member.role = TeamRole.COORDINATOR
    save_changes(database, "Ya hay un coordinador en el equipo. Recarga la página.")
    return redirect(request, "team_detail", "Coordinación actualizada.", team_id=team_id)
