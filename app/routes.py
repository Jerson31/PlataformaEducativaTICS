from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app import auth, profiles, projects, teams
from app.auth import CurrentUser, OptionalUser
from app.messaging import routes as messaging
from app.models import Project, Team, TeamMember, UserRole
from app.planning import instructions, routes as planning
from app.web import Database, render
from app.work import evidence_routes, routes as work

router = APIRouter()
router.include_router(auth.router)
router.include_router(projects.router)
router.include_router(teams.router)
router.include_router(profiles.router)
router.include_router(instructions.router)
router.include_router(planning.router)
router.include_router(work.router)
router.include_router(evidence_routes.router)
router.include_router(messaging.profile)
router.include_router(messaging.internal)


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request, _user: OptionalUser) -> HTMLResponse:
    return render(request, "home.html")


@router.get("/health", summary="Verificar que la aplicación responde")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/panel", response_class=HTMLResponse, include_in_schema=False)
def dashboard(request: Request, database: Database, user: CurrentUser) -> HTMLResponse:
    if user.role == UserRole.TEACHER:
        owned_projects = database.scalars(
            select(Project).options(selectinload(Project.career), selectinload(Project.teams))
            .where(Project.teacher_id == user.id).order_by(Project.deadline, Project.id)
        ).all()
        return render(request, "dashboard.html", projects=owned_projects)
    memberships = database.scalars(
        select(TeamMember).options(selectinload(TeamMember.team).selectinload(Team.project))
        .where(TeamMember.user_id == user.id).order_by(TeamMember.project_id)
    ).all()
    return render(request, "dashboard.html", memberships=memberships)
