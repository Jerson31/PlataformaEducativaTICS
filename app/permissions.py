from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Project, ProjectType, TeamMember, User, UserRole


def can_manage_project(project: Project, user: User) -> bool:
    if project.project_type == ProjectType.ACADEMIC:
        return user.role == UserRole.TEACHER and project.teacher_id == user.id
    return user.role == UserRole.STUDENT and project.created_by_id == user.id


def managed_project(database: Session, project_id: int, user: User) -> Project:
    project, _ = accessible_project(database, project_id, user)
    if not can_manage_project(project, user):
        raise HTTPException(403, "Solo quien dirige el proyecto puede editar su configuración.")
    return project


def project_membership(database: Session, project_id: int, user_id: int) -> TeamMember | None:
    return database.scalar(select(TeamMember).filter_by(project_id=project_id, user_id=user_id))


def registered_student(database: Session, email: str) -> User:
    normalized = email.strip().lower()
    student = database.scalar(select(User).filter_by(email=normalized, role=UserRole.STUDENT)) if 0 < len(normalized) <= 254 else None
    if student is None:
        raise HTTPException(422, "No se encontró un estudiante registrado con ese correo.")
    return student


def accessible_project(
    database: Session, project_id: int, user: User, not_found: str = "No se encontró el proyecto.",
) -> tuple[Project, TeamMember | None]:
    project = database.get(Project, project_id)
    if project is not None:
        if user.role == UserRole.TEACHER and project.teacher_id == user.id:
            return project, None
        if user.role == UserRole.STUDENT:
            membership = project_membership(database, project_id, user.id)
            if membership is not None:
                return project, membership
    raise HTTPException(404, not_found)
