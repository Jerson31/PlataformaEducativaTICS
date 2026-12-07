from datetime import date, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import Settings
from app.database import INITIAL_CAREERS, create_sqlite_engine, initialize_database
from app.models import (
    Career, Project, ProjectCompetency, ProjectEnrollment, ProjectType, Team, TeamMember, TeamRole,
    User, UserCompetency, UserRole,
)

DEMO_DOMAIN = "demo.teamproof.test"
TEACHER_EMAIL = f"docente@{DEMO_DOMAIN}"
STUDENT_EMAILS = tuple(f"estudiante{number}@{DEMO_DOMAIN}" for number in range(1, 5))
STUDENT_NAMES = ("Lucía Torres", "Mateo Salazar", "Valeria Paredes", "Diego Rivas")
DEMO_PROJECTS = (
    (
        "Inventario para la biblioteca",
        "Ingeniería de Software",
        "Diseñar un prototipo para registrar y consultar el inventario de una biblioteca universitaria.",
        "Entregar un modelo de datos, un prototipo y un resumen de las pruebas realizadas.",
        "Equipo Biblioteca",
        ("Modelado de datos", "Diseño de interfaces", "Pruebas funcionales"),
    ),
    (
        "Plan comercial para un emprendimiento",
        "Gestión Comercial",
        "Elaborar un plan comercial para un emprendimiento universitario ficticio.",
        "Identificar el público objetivo, proponer una estrategia comercial y estimar los costos.",
        "Equipo Mercado",
        ("Investigación de mercado", "Proyección de costos", "Comunicación comercial"),
    ),
)


def seed_demo(settings: Settings) -> bool:
    password = settings.demo_password.get_secret_value() if settings.demo_password else ""
    if not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError("Configura TEAMPROOF_DEMO_PASSWORD con una contraseña de 12 a 256 caracteres.")
    engine = create_sqlite_engine(settings)
    try:
        initialize_database(engine)
        with Session(engine) as database, database.begin():
            database.execute(text("BEGIN IMMEDIATE"))
            emails = (TEACHER_EMAIL, *STUDENT_EMAILS)
            existing = {user.email.lower(): user for user in database.scalars(select(User).where(User.email.in_(emails)))}
            if existing:
                if set(existing) == set(emails) and all(user.is_demo for user in existing.values()):
                    return False
                raise ValueError("Hay cuentas con correos reservados de demostración. No se modificaron esas cuentas.")

            careers = {career.name: career for career in database.scalars(select(Career))}
            teacher = User(name="Elena Campos", email=TEACHER_EMAIL, role=UserRole.TEACHER,
                           password_hash=hash_password(password), is_demo=True)
            students = [
                User(name=name, email=email, role=UserRole.STUDENT, career_id=careers[INITIAL_CAREERS[index // 2]].id,
                     password_hash=hash_password(password), is_demo=True)
                for index, (name, email) in enumerate(zip(STUDENT_NAMES, STUDENT_EMAILS, strict=True))
            ]
            database.add_all([teacher, *students])
            database.flush()
            for index, example in enumerate(DEMO_PROJECTS):
                title, course, description, instructions, team_name, competency_names = example
                project = Project(
                    title=title, course=course, description=description, instructions=instructions,
                    deadline=date.today() + timedelta(days=30 + 7 * index),
                    created_by_id=teacher.id, teacher_id=teacher.id, project_type=ProjectType.ACADEMIC,
                    career_id=careers[INITIAL_CAREERS[index]].id, is_demo=True,
                )
                team = Team(name=team_name, project=project)
                database.add_all([project, team])
                database.flush()
                requirements = [
                    ProjectCompetency(project_id=project.id, name=name, name_key=name.casefold())
                    for name in competency_names
                ]
                teammates = students[index * 2:index * 2 + 2]
                database.add_all(requirements)
                database.add_all(
                    ProjectEnrollment(project_id=project.id, user_id=student.id)
                    for student in teammates
                )
                database.flush()
                for position, student in enumerate(teammates):
                    database.add(TeamMember(
                        team_id=team.id, project_id=project.id, user_id=student.id,
                        role=TeamRole.COORDINATOR if position == 0 else TeamRole.MEMBER,
                        available_hours=6 + 2 * position,
                    ))
                    for skill_index, requirement in enumerate(requirements):
                        database.add(UserCompetency(
                            project_id=project.id, user_id=student.id, requirement_id=requirement.id,
                            level=(position + skill_index) % 4, interested=skill_index != position,
                        ))
        return True
    finally:
        engine.dispose()


def main() -> None:
    try:
        created = seed_demo(Settings())
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print("Datos ficticios creados." if created else "La demostración ya existe; no se cambió ningún dato ni contraseña.")


if __name__ == "__main__":
    main()
