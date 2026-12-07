from datetime import date
from typing import Annotated
from unicodedata import normalize

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import FormData

from app.auth import CurrentUser, Teacher
from app.models import (
    Career, Project, ProjectCompetency, ProjectEnrollment, ProjectStatus, ProjectType, Team, TeamMember, TeamRole, User,
)
from app.permissions import accessible_project, can_manage_project, managed_project, registered_student
from app.planning.models import InstructionSource
from app.web import MAX_DATABASE_ID, Database, RecordId, WriteForm, redirect, render, save_changes

router = APIRouter(prefix="/proyectos", include_in_schema=False)


class ProjectFields(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: Annotated[str, Field(min_length=1, max_length=150)]
    course: Annotated[str, Field(min_length=1, max_length=120)]
    career_id: Annotated[int, Field(gt=0, le=MAX_DATABASE_ID)]
    description: Annotated[str, Field(min_length=1, max_length=4000)]
    instructions: Annotated[str, Field(min_length=1, max_length=12000)]
    deadline: date
    status: ProjectStatus = ProjectStatus.ACTIVE

    @field_validator("deadline", mode="before")
    @classmethod
    def validate_iso_date(cls, value: str | date) -> date:
        if isinstance(value, date):
            return value
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("Escribe la fecha con el formato AAAA-MM-DD.")
        return parsed


def project_form(request: Request, database: Database, values, project_type: ProjectType, project=None, error=None, status_code=200):
    return render(
        request, "project_form.html", status_code,
        project=project, values=values, careers=database.scalars(select(Career).order_by(Career.name)).all(),
        project_type=project_type, error=error,
    )


def validate_project(database: Database, form: FormData) -> ProjectFields:
    try:
        fields = ProjectFields.model_validate(dict(form))
    except ValidationError as error:
        raise HTTPException(422, "Completa todos los campos y revisa la fecha, el estado y los límites de texto.") from error
    if database.get(Career, fields.career_id) is None:
        raise HTTPException(422, "Selecciona una carrera válida.")
    return fields


@router.get("/nuevo")
def new_project(request: Request, database: Database, user: CurrentUser):
    return project_form(request, database, {"career_id": user.career_id}, ProjectType.for_role(user.role))


@router.post("/nuevo")
def create_project(request: Request, form: WriteForm, database: Database, user: CurrentUser):
    project_type = ProjectType.for_role(user.role)
    conflict = "Ya tienes un proyecto con ese título y curso."
    try:
        fields = validate_project(database, form)
        project = Project(
            **fields.model_dump(), created_by_id=user.id, project_type=project_type,
            teacher_id=user.id if project_type == ProjectType.ACADEMIC else None,
        )
        database.add(project)
        if project_type == ProjectType.AUTONOMOUS:
            team = Team(project=project, name="Equipo principal")
            database.add(team)
            database.flush()
            database.add(ProjectEnrollment(project_id=project.id, user_id=user.id))
            database.flush()
            database.add(TeamMember(
                team_id=team.id, project_id=project.id, user_id=user.id, role=TeamRole.COORDINATOR,
            ))
        save_changes(database, conflict)
    except IntegrityError:
        database.rollback()
        return project_form(request, database, form, project_type, error=conflict, status_code=409)
    except HTTPException as error:
        return project_form(request, database, form, project_type, error=error.detail, status_code=error.status_code)
    return redirect(request, "project_detail", "Proyecto creado.", project_id=project.id)


@router.get("/{project_id}")
def project_detail(request: Request, project_id: RecordId, database: Database, user: CurrentUser):
    project, membership = accessible_project(database, project_id, user)
    enrollments = []
    if membership is None:
        enrollments = database.scalars(
            select(User).join(ProjectEnrollment, User.id == ProjectEnrollment.user_id)
            .where(ProjectEnrollment.project_id == project.id).order_by(User.name, User.id)
        ).all()
    return render(
        request, "project_detail.html", project=project, membership=membership,
        teams=[membership.team] if membership else project.teams, enrollments=enrollments,
        can_edit=can_manage_project(project, user), manages_academic_teams=membership is None,
    )


@router.get("/{project_id}/editar")
def edit_project(request: Request, project_id: RecordId, database: Database, user: CurrentUser):
    project = managed_project(database, project_id, user)
    values = {field: getattr(project, field) for field in ProjectFields.model_fields}
    return project_form(request, database, values, project.project_type, project)


@router.post("/{project_id}/editar")
def update_project(request: Request, project_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    project = managed_project(database, project_id, user)
    try:
        fields = validate_project(database, form)
        if fields.instructions != project.instructions:
            source = database.get(InstructionSource, project.id)
            if source:
                database.delete(source)
        for field, value in fields.model_dump().items():
            setattr(project, field, value)
        save_changes(database, "Ya tienes otro proyecto con ese título y curso.")
    except HTTPException as error:
        return project_form(request, database, form, project.project_type, project, error=error.detail, status_code=error.status_code)
    return redirect(request, "project_detail", "Proyecto actualizado.", project_id=project_id)


@router.post("/{project_id}/competencias")
def add_competency(request: Request, project_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    project = managed_project(database, project_id, user)
    name = normalize("NFC", " ".join(str(form.get("name", "")).split()))
    if not 1 <= len(name) <= 120:
        raise HTTPException(422, "Escribe un nombre de competencia de hasta 120 caracteres.")
    database.add(ProjectCompetency(project_id=project.id, name=name, name_key=name.casefold()))
    save_changes(database, "Esa competencia ya existe en el proyecto.")
    return redirect(request, "project_detail", "Competencia añadida.", project_id=project.id)


@router.post("/{project_id}/matricula")
def enroll_student(request: Request, project_id: RecordId, form: WriteForm, database: Database, teacher: Teacher):
    project, _ = accessible_project(database, project_id, teacher)
    student = registered_student(database, str(form.get("email", "")))
    database.add(ProjectEnrollment(project_id=project.id, user_id=student.id))
    save_changes(database, "El estudiante ya está habilitado en este proyecto.")
    return redirect(request, "project_detail", "Estudiante habilitado para integrar un equipo.", project_id=project.id)
