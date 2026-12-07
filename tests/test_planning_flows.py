import re
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ProjectCompetency
from app.planning import routes
from app.planning.ai import PlanningAIError
from app.planning.models import Activity, ActivityDependency, TeamPlan
from app.planning.schema import RequiredSkill, empty_proposal
from test_academic_flows import STUDENT_EMAILS, TEACHER_EMAIL, academic_app, autonomous_fields, client, csrf, dataset, sign_in, submit
from test_planning_services import make_pdf, task


def plan_submit(client, url, action, data=None):
    page = client.get(url)
    stamp = re.search(r'name="stamp" value="([^"]+)"', page.text)
    assert page.status_code == 200 and stamp
    return submit(client, f"{url}/{action}", {**(data or {}), "stamp": stamp.group(1)}, csrf(page))


def task_fields(*, title="Informe preliminar", hours=1, key="", responsible=""):
    return {
        "task": key, "title": title, "description": "Procesar resultados y escribir el informe.",
        "difficulty": "media", "priority": "alta", "hours": hours,
        "deadline": (date.today() + timedelta(days=7)).isoformat(),
        "evidence": "Documento de trabajo", "criteria": "El documento usa los resultados.\nIncluye referencias.",
        "responsible": responsible,
    }


def test_upload_preview_can_be_edited_and_saved_only_by_owner(client, academic_app):
    _, ids = academic_app
    project = f"/proyectos/{ids['first']}"
    url = f"{project}/indicaciones"
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    page = client.get(url)
    assert page.status_code == 200
    document = ("curso.pdf", make_pdf("Entregar un informe."), "application/pdf")
    assert client.post(f"{url}/pdf", files={"pdf": document}).status_code == 403
    response = client.post(f"{url}/pdf", files={"pdf": document}, data={"csrf_token": csrf(page)})
    assert response.status_code == 200 and "curso.pdf" in response.text and "Entregar un informe." in response.text
    assert "Entregar un informe." not in client.get(project).text
    invalid = client.post(f"{url}/pdf", data={"csrf_token": csrf(response)}, files={"pdf": ("falso.pdf", b"texto")})
    assert invalid.status_code == 422 and "PDF válido" in invalid.text
    assert submit(client, url, {"filename": "curso.pdf", "instructions": "Informe revisado."}).status_code == 303
    assert all(value in client.get(url).text for value in ("Informe revisado.", "curso.pdf"))
    assert submit(client, "/cerrar-sesion").status_code == 303
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    assert client.get(url).status_code == 403
    assert client.post(f"{url}/pdf", files={"pdf": document}).status_code == 403


def test_academic_ai_plan_review_and_approval_are_team_scoped(client, academic_app, monkeypatch):
    application, ids = academic_app
    from pydantic import SecretStr

    application.state.settings = application.state.settings.model_copy(update={"openai_api_key": SecretStr("solo-pruebas")})
    calls = []

    def fake_proposal(_settings, title, instructions, start, end):
        calls.append((title, instructions))
        result = empty_proposal()
        result.summary = "Resumen identificado."
        result.competencies = ["Modelado de datos", "Síntesis académica"]
        skill = RequiredSkill(name="Modelado de datos", level=1, essential=True)
        result.tasks = [
            task("A", deadline=start + timedelta(days=7), hours=1, skills=[skill]),
            task("B", deadline=end, hours=1, dependencies=["A"]),
        ]
        return result

    monkeypatch.setattr(routes, "generate_proposal", fake_proposal)
    team = f"/equipos/{ids['team']}/planificacion"
    sibling = f"/equipos/{ids['sibling']}/planificacion"
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    page = client.get(team)
    old_token = csrf(page)
    assert plan_submit(client, team, "generar").status_code == 303
    assert submit(client, f"{team}/generar", {"stamp": "nuevo"}, old_token).status_code == 409
    assert len(calls) == 1
    assert "Resumen identificado." in client.get(team).text
    assert "Resumen identificado." not in client.get(sibling).text
    assert plan_submit(client, team, "competencias", {"name": " SÍNTESIS  ACADÉMICA "}).status_code == 409
    assert plan_submit(client, team, "aprobar").status_code == 422
    assert plan_submit(client, team, "competencias", {"action": "confirm"}).status_code == 303
    assert plan_submit(client, team, "competencias", {"action": "confirm"}).status_code == 303

    assert plan_submit(client, team, "actividad", {
        **task_fields(key="A", responsible=ids["student1"]), "level_0": 1, "essential_0": 1,
    }).status_code == 303
    assert plan_submit(client, team, "distribuir").status_code == 303
    view = client.get(team).text
    assert "Selección manual" in view and "necesitará desarrollar algunos conocimientos" in view
    assert "0 sin responsable viable" in view
    assert plan_submit(client, team, "actividad", {
        **task_fields(key="A", responsible=ids["student2"]), "level_0": 1, "essential_0": 1,
    }).status_code == 303
    assert plan_submit(client, team, "distribuir").status_code == 303
    approval = plan_submit(client, team, "aprobar")
    assert approval.status_code == 303
    assert "Planificación aprobada" in client.get(approval.headers["location"]).text
    assert client.get(approval.headers["location"].replace(team, sibling)).status_code == 404
    assert plan_submit(client, team, "generar").status_code == 303
    with Session(application.state.db_engine) as database:
        plans = database.scalars(select(TeamPlan).filter_by(team_id=ids["team"]).order_by(TeamPlan.id)).all()
        approved, draft = plans
        assert approved.approved_by_id and approved.approved_at and not draft.activities
        assert len(approved.activities) == 2 and all(item.status == "pendiente" for item in approved.activities)
        assert approved.activities[0].assignment.user_id == ids["student2"]
        assert len(approved.activities[0].criteria) == 2 and len(approved.activities[0].skills) == 1
        assert database.scalar(select(func.count()).select_from(ActivityDependency)) == 1
        assert database.scalar(select(func.count()).select_from(ProjectCompetency).filter_by(name_key="síntesis académica")) == 1
        assert database.scalar(select(func.count()).select_from(Activity)) == 2

    assert submit(client, "/cerrar-sesion").status_code == 303
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    assert client.get(team).status_code == 403
    assert "Síntesis académica" in client.get(f"/proyectos/{ids['first']}/perfil").text
    assert submit(client, f"{team}/aprobar", {"stamp": "nuevo"}).status_code == 403
    assert submit(client, "/cerrar-sesion").status_code == 303
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    assert client.get(team).status_code == 200 and client.get(sibling).status_code == 404
    assert plan_submit(client, team, "competencias", {"action": "confirm"}).status_code == 403


def test_autonomous_manual_fallback_and_approval(client, academic_app, monkeypatch):
    from pydantic import SecretStr

    application, ids = academic_app
    application.state.settings = application.state.settings.model_copy(update={"openai_api_key": SecretStr("solo-pruebas")})

    def offline(*_args):
        raise PlanningAIError("No se pudo conectar con OpenAI.")

    monkeypatch.setattr(routes, "generate_proposal", offline)
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    data = {**autonomous_fields(ids["career"]), "deadline": (date.today() + timedelta(days=30)).isoformat()}
    project_location = submit(client, "/proyectos/nuevo", data).headers["location"]
    project = client.get(project_location)
    url_match = re.search(r'href="https://testserver(/equipos/\d+/planificacion)"', project.text)
    assert url_match
    url = url_match.group(1)
    assert submit(client, f"{project_location}/perfil", {"available_hours": 12}).status_code == 303
    unavailable = plan_submit(client, url, "generar")
    assert unavailable.status_code == 422 and "No se pudo conectar" in unavailable.text
    assert "No hay actividades propuestas." in unavailable.text
    assert plan_submit(client, url, "actividad", task_fields()).status_code == 303
    assert plan_submit(client, url, "distribuir").status_code == 303
    approved = plan_submit(client, url, "aprobar")
    assert approved.status_code == 303
    assert "Informe preliminar" in client.get(approved.headers["location"]).text


def test_manual_draft_is_available_without_openai(client, academic_app):
    application, ids = academic_app
    application.state.settings = application.state.settings.model_copy(update={"openai_api_key": None})
    url = f"/equipos/{ids['team']}/planificacion"
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    page = client.get(url)
    assert "Crear borrador manual" in page.text and "Analizar indicaciones" not in page.text
    assert plan_submit(client, url, "manual").status_code == 303
    assert "Añadir actividad manual" in client.get(url).text
