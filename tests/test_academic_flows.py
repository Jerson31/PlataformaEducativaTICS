import re
from pathlib import Path
from shutil import copyfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import Settings
from app.database import create_sqlite_engine
from app.main import create_app
from app.models import Career, Project, ProjectEnrollment, ProjectType, Team, TeamMember, TeamRole, User, UserCompetency, UserRole
from scripts.create_user import create_user
from scripts.seed_demo import STUDENT_EMAILS, TEACHER_EMAIL, seed_demo

DEMO_PASSWORD = "Solo una clave de pruebas"
SECOND_TEACHER = "otro-docente@example.test"
UNASSIGNED_STUDENT = "sin-equipo@example.test"


def settings_for(path: Path) -> Settings:
    return Settings(
        sqlite_path=path, session_secret="secreto-aislado-exclusivo-de-las-pruebas",
        secure_cookies=True, demo_password=DEMO_PASSWORD,
    )


@pytest.fixture(scope="session")
def dataset(tmp_path_factory):
    path = tmp_path_factory.mktemp("dataset") / "demo.db"
    settings = settings_for(path)
    assert seed_demo(settings) is True
    engine = create_sqlite_engine(settings)
    try:
        with Session(engine) as database, database.begin():
            first, second = database.scalars(select(Project).order_by(Project.id)).all()
            teacher = User(name="Docente distinto", email=SECOND_TEACHER, role=UserRole.TEACHER, password_hash=hash_password(DEMO_PASSWORD))
            pending = User(name="Estudiante habilitable", email=UNASSIGNED_STUDENT, role=UserRole.STUDENT, password_hash=hash_password(DEMO_PASSWORD))
            foreign = Project(
                title="Proyecto ajeno", course="Otro curso", career_id=first.career_id,
                created_by=teacher, teacher=teacher, project_type=ProjectType.ACADEMIC,
                description="Descripción", instructions="Indicaciones", deadline=first.deadline,
            )
            sibling = Team(name="Otro equipo del proyecto", project=first)
            foreign_team = Team(name="Equipo ajeno", project=foreign)
            database.add_all([pending, foreign, sibling, foreign_team])
            database.flush()
            student1 = database.scalar(select(User).filter_by(email=STUDENT_EMAILS[0]))
            student2 = database.scalar(select(User).filter_by(email=STUDENT_EMAILS[1]))
            student3 = database.scalar(select(User).filter_by(email=STUDENT_EMAILS[2]))
            assert student1 and student2 and student3
            member1 = database.scalar(select(TeamMember).filter_by(user_id=student1.id))
            member2 = database.scalar(select(TeamMember).filter_by(user_id=student2.id))
            assert member1 and member2
            ids = {
                "first": first.id, "second": second.id, "foreign": foreign.id, "career": first.career_id,
                "team": member1.team_id, "sibling": sibling.id, "foreign_team": foreign_team.id, "pending": pending.id,
                "student1": student1.id, "student2": student2.id, "student3": student3.id, "member1": member1.id,
                "member2": member2.id, "skill": first.requirements[0].id, "foreign_skill": second.requirements[0].id,
            }
    finally:
        engine.dispose()
    return path, ids


@pytest.fixture
def academic_app(tmp_path, dataset):
    origin, ids = dataset
    path = tmp_path / "test.db"
    copyfile(origin, path)
    return create_app(settings_for(path)), ids


@pytest.fixture
def client(academic_app):
    application, _ = academic_app
    with TestClient(application, base_url="https://testserver") as browser:
        yield browser


def csrf(response):
    assert response.status_code == 200
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match is not None
    return match.group(1)


def sign_in(client, email, password=DEMO_PASSWORD):
    token = csrf(client.get("/iniciar-sesion"))
    return client.post(
        "/iniciar-sesion", data={"email": email, "password": password, "csrf_token": token},
        follow_redirects=False,
    )


def submit(client, url, data=None, token=None):
    if token is None:
        token = csrf(client.get("/panel"))
    return client.post(url, data={**(data or {}), "csrf_token": token}, follow_redirects=False)


def test_login_with_valid_credentials_and_revocable_session(client):
    response = sign_in(client, TEACHER_EMAIL.upper())
    assert response.status_code == 303 and response.headers["location"] == "/panel"
    cookie = response.headers["set-cookie"].lower()
    assert all(value in cookie for value in ("httponly", "secure", "samesite=lax"))
    panel = client.get("/panel")
    assert "Inventario para la biblioteca" in panel.text
    assert "Plan comercial para un emprendimiento" in panel.text
    assert "Proyecto ajeno" not in panel.text
    old_cookie = client.cookies["teamproof_session"]
    assert submit(client, "/cerrar-sesion").status_code == 303
    replay = client.get("/panel", headers={"cookie": f"teamproof_session={old_cookie}"}, follow_redirects=False)
    assert replay.headers["location"] == "/iniciar-sesion"


def test_login_with_incorrect_credentials(client):
    wrong_password = sign_in(client, TEACHER_EMAIL, "Una clave incorrecta")
    unknown_account = sign_in(client, "no-existe@example.test", "Una clave incorrecta")
    assert wrong_password.status_code == unknown_account.status_code == 400
    assert "El correo o la contraseña no son correctos." in wrong_password.text
    assert "El correo o la contraseña no son correctos." in unknown_account.text
    assert client.get("/panel", follow_redirects=False).status_code == 303


def test_private_routes_require_authentication_and_csrf(client, academic_app):
    _, ids = academic_app
    for path in ("/panel", f"/proyectos/{ids['first']}", f"/equipos/{ids['team']}", f"/proyectos/{ids['first']}/perfil"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/iniciar-sesion"
    login_token = csrf(client.get("/iniciar-sesion"))
    assert client.post("/iniciar-sesion", data={"email": TEACHER_EMAIL, "password": DEMO_PASSWORD}).status_code == 403
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    assert submit(client, "/proyectos/nuevo", token=login_token).status_code == 403
    assert submit(client, "/cerrar-sesion", token="incorrecto").status_code == 403
    assert client.get("/panel").status_code == 200


def test_teacher_cannot_access_or_modify_another_teachers_project(client, academic_app):
    _, ids = academic_app
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    for path in (f"/proyectos/{ids['foreign']}", f"/proyectos/{ids['foreign']}/editar", f"/equipos/{ids['foreign_team']}"):
        assert client.get(path).status_code == 404
    for action in ("editar", "equipos", "competencias", "matricula"):
        assert submit(client, f"/proyectos/{ids['foreign']}/{action}").status_code == 404
    assert client.get(f"/proyectos/{ids['first']}/perfil").status_code == 403


def test_student_and_coordinator_permissions(client, academic_app):
    _, ids = academic_app
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    assert client.get("/proyectos/nuevo").status_code == 200
    assert submit(client, "/proyectos/nuevo").status_code == 422
    assert client.get(f"/proyectos/{ids['first']}/editar").status_code == 403
    assert client.get(f"/proyectos/{ids['second']}").status_code == 404
    assert client.get(f"/proyectos/{ids['second']}/perfil").status_code == 404
    assert "Otro equipo del proyecto" not in client.get(f"/proyectos/{ids['first']}").text
    assert client.get(f"/equipos/{ids['sibling']}").status_code == 404
    team = f"/equipos/{ids['team']}"
    assert "Matriz de competencias" not in client.get(team).text
    assert submit(client, f"{team}/integrantes", {"user_id": ids["pending"]}).status_code == 403
    assert submit(client, f"{team}/integrantes/{ids['member1']}/coordinacion").status_code == 403
    assert submit(client, "/cerrar-sesion").status_code == 303
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    assert "Coordinador" in client.get("/panel").text
    assert "Matriz de competencias" in client.get(team).text
    assert client.get(f"/equipos/{ids['sibling']}").status_code == 404
    assert submit(client, f"{team}/integrantes", {"user_id": ids["student3"]}).status_code == 422
    assert submit(client, f"{team}/integrantes/{ids['member2']}/coordinacion").status_code == 403
    assert submit(client, f"{team}/integrantes/{ids['member1']}/retirar").status_code == 409
    assert submit(
        client, f"/proyectos/{ids['first']}/perfil",
        {"available_hours": 9, "user_id": ids["student2"], f"level_{ids['skill']}": 2},
    ).status_code == 422


def test_teacher_creates_and_edits_project_and_configures_competency(client, academic_app):
    _, ids = academic_app
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    assert client.get("/proyectos/nuevo").status_code == 200
    data = {
        "title": "Estudio de procesos", "course": "Curso de análisis", "career_id": ids["career"],
        "description": "Una descripción", "instructions": "Analizar\nDocumentar", "deadline": "2027-01-15",
    }
    assert submit(client, "/proyectos/nuevo", {**data, "career_id": -1}).status_code == 422
    assert submit(client, "/proyectos/nuevo", {**data, "deadline": "0"}).status_code == 422
    created = submit(client, "/proyectos/nuevo", data)
    assert created.status_code == 303
    detail = created.headers["location"]
    assert "Analizar\nDocumentar" in client.get(detail).text
    assert "Estudio de procesos" in client.get("/panel").text
    assert submit(client, "/proyectos/nuevo", data).status_code == 409
    assert "Estudio de procesos" in client.get(f"{detail}/editar").text
    updated = {**data, "title": "Procesos revisados", "deadline": "2027-02-20", "status": "cerrado"}
    assert submit(client, f"{detail}/editar", updated).status_code == 303
    assert "20/02/2027" in client.get(detail).text and "Cerrado" in client.get(detail).text
    assert submit(client, f"{detail}/competencias", {"name": "Análisis organizacional"}).status_code == 303
    assert submit(client, f"{detail}/competencias", {"name": " ANÁLISIS  organizacional "}).status_code == 409
    assert "Análisis organizacional" in client.get(detail).text


def test_teacher_and_coordinator_manage_only_enrolled_students(client, academic_app):
    application, ids = academic_app
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    project = f"/proyectos/{ids['first']}"
    team = f"/equipos/{ids['team']}"
    assert submit(client, f"{project}/equipos", {"name": "Nuevo equipo"}).status_code == 303
    assert submit(client, f"{project}/equipos", {"name": "nuevo equipo"}).status_code == 409
    assert submit(client, f"{team}/integrantes", {"user_id": ids["pending"]}).status_code == 422
    assert submit(client, f"{project}/matricula", {"email": UNASSIGNED_STUDENT}).status_code == 303
    assert submit(client, f"{project}/matricula", {"email": UNASSIGNED_STUDENT}).status_code == 409
    assert submit(client, f"{team}/integrantes", {"user_id": ids["pending"]}).status_code == 303
    assert submit(client, f"{team}/integrantes", {"user_id": ids["pending"]}).status_code == 409
    assert submit(client, f"/equipos/{ids['sibling']}/integrantes", {"user_id": ids["pending"]}).status_code == 409
    assert submit(client, f"{team}/integrantes/{ids['member2']}/coordinacion").status_code == 303
    with Session(application.state.db_engine) as database:
        coordinator = database.scalar(select(TeamMember).filter_by(team_id=ids["team"], role=TeamRole.COORDINATOR))
        assert coordinator is not None and coordinator.user_id == ids["student2"]
        pending = database.scalar(select(TeamMember).filter_by(team_id=ids["team"], user_id=ids["pending"]))
        assert pending is not None
        pending_id = pending.id
    assert submit(client, "/cerrar-sesion").status_code == 303
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    assert submit(client, f"{team}/integrantes/{pending_id}/retirar").status_code == 303
    assert submit(client, f"{team}/integrantes", {"user_id": ids["pending"]}).status_code == 303
    assert "Estudiante habilitable" in client.get(team).text
    assert submit(client, f"{project}/matricula", {"email": STUDENT_EMAILS[2]}).status_code == 403


def test_profile_updates_persist_and_matrix_reflects_the_database(client, academic_app):
    application, ids = academic_app
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    profile = f"/proyectos/{ids['first']}/perfil"
    form = client.get(profile)
    assert "Modelado de datos" in form.text and "Investigación de mercado" not in form.text
    level, interest = f"level_{ids['skill']}", f"interest_{ids['skill']}"
    assert submit(client, profile, {"available_hours": 14, level: 3, interest: 1}).status_code == 303
    assert submit(client, profile, {"available_hours": 0, level: 0}).status_code == 303
    assert submit(client, "/cerrar-sesion").status_code == 303
    # Un nuevo cliente y un nuevo ciclo de vida leen los valores del mismo archivo.
    path = Path(application.state.db_engine.url.database)
    with TestClient(create_app(settings_for(path)), base_url="https://testserver") as second_client:
        assert sign_in(second_client, STUDENT_EMAILS[0]).status_code == 303
        team = second_client.get(f"/equipos/{ids['team']}")
        assert "0 h" in team.text and "0 · Sin experiencia" in team.text
        with Session(application.state.db_engine) as database:
            item = database.get(UserCompetency, (ids["student2"], ids["skill"]))
            assert item is not None and item.level == 0 and not item.interested
            assert database.get(TeamMember, ids["member2"]).available_hours == 0
            assert database.get(UserCompetency, (ids["student1"], ids["skill"])) is not None


@pytest.mark.parametrize(("hours", "level"), [("-1", "2"), ("169", "2"), ("1.5", "2"), ("10", "-1"), ("10", "4"), ("10", "1.5")])
def test_profile_rejects_invalid_hours_or_levels(client, academic_app, hours, level):
    application, ids = academic_app
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    response = submit(client, f"/proyectos/{ids['first']}/perfil", {"available_hours": hours, f"level_{ids['skill']}": level})
    assert response.status_code == 422
    with Session(application.state.db_engine) as database:
        assert database.get(TeamMember, ids["member2"]).available_hours == 8
        assert database.get(UserCompetency, (ids["student2"], ids["skill"])).level == 1


def test_profile_rejects_another_projects_competencies(client, academic_app):
    _, ids = academic_app
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    assert submit(
        client, f"/proyectos/{ids['first']}/perfil", {"available_hours": 10, f"level_{ids['foreign_skill']}": 2},
    ).status_code == 422


def test_demo_seed_is_idempotent_and_stores_only_hashes(tmp_path):
    settings = settings_for(tmp_path / "idempotent.db")
    assert seed_demo(settings) is True
    assert seed_demo(settings) is False
    engine = create_sqlite_engine(settings)
    try:
        with Session(engine) as database:
            assert database.scalar(select(func.count()).select_from(Career)) == 2
            assert database.scalar(select(func.count()).select_from(Project)) == 2
            assert database.scalar(select(func.count()).select_from(Team)) == 2
            assert database.scalar(select(func.count()).select_from(ProjectEnrollment)) == 4
            assert database.scalar(select(func.count()).select_from(TeamMember).filter_by(role=TeamRole.COORDINATOR)) == 2
            users = database.scalars(select(User)).all()
            assert len(users) == 5 and all(user.is_demo and user.password_hash.startswith("$argon2id$") for user in users)
    finally:
        engine.dispose()


def test_provision_local_user_without_demo_data(tmp_path):
    settings = settings_for(tmp_path / "local.db")
    create_user(settings, "Docente local", "CUENTA@example.test", UserRole.TEACHER, DEMO_PASSWORD)
    with pytest.raises(ValueError, match="Ya existe"):
        create_user(settings, "Duplicado", "cuenta@example.test", UserRole.STUDENT, DEMO_PASSWORD)
    with TestClient(create_app(settings), base_url="https://testserver") as browser:
        assert sign_in(browser, "cuenta@example.test").status_code == 303
        dashboard = browser.get("/panel")
        assert "Docente local" in dashboard.text and "Todavía no tienes proyectos" in dashboard.text


def autonomous_fields(career_id):
    return {
        "title": "Proyecto entre estudiantes", "course": "Seminario", "career_id": career_id,
        "description": "Descripción del trabajo grupal.", "instructions": "Preparar el documento.",
        "deadline": "2027-02-20",
    }


def test_student_creates_autonomous_project_without_any_teacher(tmp_path):
    settings = settings_for(tmp_path / "no-teacher.db")
    create_user(settings, "Estudiante local", UNASSIGNED_STUDENT, UserRole.STUDENT, DEMO_PASSWORD)
    application = create_app(settings)
    with TestClient(application, base_url="https://testserver") as browser:
        with Session(application.state.db_engine) as database:
            career = database.scalar(select(Career).order_by(Career.id))
            assert career is not None
            data = autonomous_fields(career.id)
        assert sign_in(browser, UNASSIGNED_STUDENT).status_code == 303
        assert "Crear proyecto" in browser.get("/panel").text
        assert "Autónomo" in browser.get("/proyectos/nuevo").text
        created = submit(browser, "/proyectos/nuevo", {**data, "project_type": "académico", "teacher_id": 999, "created_by_id": 999})
        assert created.status_code == 303
        location = created.headers["location"]
        detail = browser.get(location)
        assert detail.status_code == 200 and "Preparar el documento." in detail.text and "Autónomo" in detail.text
        assert submit(browser, "/proyectos/nuevo", data).status_code == 409
        assert submit(browser, f"{location}/editar", {**data, "instructions": "Entregar un borrador."}).status_code == 303
        assert "Entregar un borrador." in browser.get(location).text
        assert submit(browser, f"{location}/competencias", {"name": "Redacción"}).status_code == 303
        assert "Redacción" in browser.get(f"{location}/perfil").text
        with Session(application.state.db_engine) as database:
            project = database.scalar(select(Project))
            assert project is not None and project.project_type == ProjectType.AUTONOMOUS and project.teacher_id is None
            assert project.created_by.email == UNASSIGNED_STUDENT
            assert len(project.teams) == len(project.teams[0].members) == 1
            coordinator = project.teams[0].members[0]
            assert coordinator.user_id == project.created_by_id and coordinator.role == TeamRole.COORDINATOR
            assert database.get(ProjectEnrollment, (project.id, project.created_by_id)) is not None


def test_autonomous_access_and_memberships_are_scoped_to_each_project(client, academic_app):
    application, ids = academic_app
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    created = submit(client, "/proyectos/nuevo", autonomous_fields(ids["career"]))
    assert created.status_code == 303
    project_url = created.headers["location"]
    with Session(application.state.db_engine) as database:
        project = database.get(Project, int(project_url.rsplit("/", 1)[1]))
        assert project is not None
        team = project.teams[0]
        team_url = f"/equipos/{team.id}"
        coordinator_id = team.members[0].id
        member = database.get(TeamMember, ids["member2"])
        assert member is not None and member.role == TeamRole.MEMBER
    assert submit(client, f"{team_url}/integrantes", {"email": TEACHER_EMAIL}).status_code == 422
    assert submit(client, f"{team_url}/integrantes", {"email": STUDENT_EMAILS[0].upper()}).status_code == 303
    assert submit(client, f"{team_url}/integrantes", {"email": STUDENT_EMAILS[0]}).status_code == 409
    assert submit(client, f"{team_url}/integrantes/{coordinator_id}/retirar").status_code == 409
    assert submit(client, f"{project_url}/equipos", {"name": "Segundo equipo"}).status_code == 403
    assert submit(client, "/cerrar-sesion").status_code == 303
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    assert all(term in client.get("/panel").text for term in ("Autónomo", "Académico", "Integrante", "Coordinador"))
    assert client.get(project_url).status_code == client.get(team_url).status_code == 200
    assert "Matriz de competencias" not in client.get(team_url).text
    assert submit(client, f"{project_url}/editar", autonomous_fields(ids["career"])).status_code == 403
    assert submit(client, f"{team_url}/integrantes", {"email": STUDENT_EMAILS[2]}).status_code == 403
    assert submit(client, "/cerrar-sesion").status_code == 303
    for outsider in (STUDENT_EMAILS[2], TEACHER_EMAIL):
        assert sign_in(client, outsider).status_code == 303
        assert "Proyecto entre estudiantes" not in client.get("/panel").text
        assert client.get(project_url).status_code == client.get(team_url).status_code == 404
        assert submit(client, f"{project_url}/editar", autonomous_fields(ids["career"])).status_code == 404
        assert submit(client, f"{team_url}/integrantes", {"email": STUDENT_EMAILS[2]}).status_code == 404
        assert submit(client, "/cerrar-sesion").status_code == 303
