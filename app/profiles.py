from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.auth import CurrentUser
from app.models import TeamMember, UserCompetency
from app.permissions import accessible_project
from app.web import Database, RecordId, WriteForm, redirect, render, save_changes

router = APIRouter(include_in_schema=False)
LEVEL_NAMES = ("Sin experiencia", "Básico", "Intermedio", "Avanzado")
MAX_HOURS = 168


def student_membership(database: Database, project_id: int, user: CurrentUser) -> TeamMember:
    _, membership = accessible_project(database, project_id, user)
    if membership is None:
        raise HTTPException(403, "El perfil solo puede editarlo el estudiante que lo declara.")
    return membership


def own_declarations(database: Database, membership: TeamMember) -> dict[int, UserCompetency]:
    statements = database.scalars(select(UserCompetency).filter_by(
        project_id=membership.project_id, user_id=membership.user_id,
    ))
    return {item.requirement_id: item for item in statements}


@router.get("/proyectos/{project_id}/perfil")
def profile(request: Request, project_id: RecordId, database: Database, user: CurrentUser):
    membership = student_membership(database, project_id, user)
    return render(
        request, "profile.html", membership=membership, declarations=own_declarations(database, membership),
        levels=LEVEL_NAMES, max_hours=MAX_HOURS,
    )


@router.post("/proyectos/{project_id}/perfil")
def update_profile(request: Request, project_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    membership = student_membership(database, project_id, user)
    requirements = membership.team.project.requirements
    allowed = {"csrf_token", "available_hours"}
    for requirement in requirements:
        allowed.update((f"level_{requirement.id}", f"interest_{requirement.id}"))
    if set(form) - allowed or any(len(form.getlist(key)) != 1 for key in form):
        raise HTTPException(422, "El formulario contiene campos que no corresponden a este perfil.")

    hours = str(form.get("available_hours", ""))
    if not hours.isascii() or not hours.isdecimal() or len(hours) > 3 or int(hours) > MAX_HOURS:
        raise HTTPException(422, "Indica un número entero de horas entre 0 y 168.")
    membership.available_hours = int(hours)
    declarations = own_declarations(database, membership)
    for requirement in requirements:
        level = form.get(f"level_{requirement.id}")
        interest = form.get(f"interest_{requirement.id}")
        if level is None and interest is None:
            continue
        if level not in {"", "0", "1", "2", "3"} or interest not in {None, "1"}:
            raise HTTPException(422, "Elige un nivel válido y revisa los campos de interés.")
        saved = declarations.get(requirement.id)
        if level == "":
            if interest:
                raise HTTPException(422, "Elige un nivel antes de indicar interés en una competencia.")
            if saved is not None:
                database.delete(saved)
            continue
        if saved is None:
            saved = UserCompetency(user_id=user.id, requirement_id=requirement.id, project_id=project_id)
            database.add(saved)
        saved.level = int(level)
        saved.interested = interest == "1"
    save_changes(database, "El perfil no se pudo guardar. Recarga la página y vuelve a intentarlo.")
    return redirect(request, "profile", "Perfil de competencias actualizado.", project_id=project_id)
