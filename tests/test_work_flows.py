from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import re

from docx import Document
from PIL import Image
from pydantic import SecretStr
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.planning.ai import PlanningAIError
from app.database import initialize_database
from app.planning.models import Activity, TeamPlan
from app.work import evidence_routes
from app.work.models import Blocker, Evidence, HumanReview, Progress, WorkEvent, WorkState
from app.work.review_ai import CriterionFinding, EvidenceAnalysis
from test_academic_flows import STUDENT_EMAILS, TEACHER_EMAIL, academic_app, autonomous_fields, client, csrf, dataset, sign_in, submit
from test_planning_flows import plan_submit, task_fields
from test_planning_services import make_pdf


def make_image(format_name="PNG"):
    with BytesIO() as output:
        Image.new("RGB", (60, 40), "#294a65").save(output, format=format_name)
        return output.getvalue()


def make_docx():
    with BytesIO() as output:
        document = Document()
        document.add_paragraph("Síntesis del trabajo.")
        document.add_table(rows=1, cols=1).cell(0, 0).text = "Resultado tabular."
        document.save(output)
        return output.getvalue()


def change_user(client, email):
    assert submit(client, "/cerrar-sesion").status_code == 303
    assert sign_in(client, email).status_code == 303


def approve_work(client, database_engine, team_id, responsible, *, with_dependency=False):
    planning = f"/equipos/{team_id}/planificacion"
    assert plan_submit(client, planning, "manual").status_code == 303
    assert plan_submit(client, planning, "actividad", task_fields(title="Inspeccionar inventario", responsible=responsible)).status_code == 303
    if with_dependency:
        page = client.get(planning)
        key = re.search(r'name="task" value="([^"]+)"', page.text).group(1)
        before = task_fields(title="Redactar resultados", responsible=responsible)
        assert plan_submit(client, planning, "actividad", {**before, "dependency": key}).status_code == 303
    assert plan_submit(client, planning, "aprobar").status_code == 303
    with Session(database_engine) as database:
        ids = database.scalars(select(Activity.id).join(TeamPlan).where(TeamPlan.team_id == team_id).order_by(Activity.id)).all()
    return [f"/equipos/{team_id}/actividades/{activity_id}" for activity_id in ids]


@pytest.fixture
def work(client, academic_app, tmp_path):
    application, ids = academic_app
    application.state.settings = application.state.settings.model_copy(update={
        "evidence_dir": tmp_path / "evidence", "evidence_max_mb": 1, "openai_api_key": None,
    })
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    urls = approve_work(client, application.state.db_engine, ids["team"], ids["student2"], with_dependency=True)
    return application, ids, urls


def latest_evidence(application, activity_url):
    activity_id = int(activity_url.rsplit("/", 1)[1])
    with Session(application.state.db_engine) as database:
        return database.scalar(select(Evidence).filter_by(activity_id=activity_id).order_by(Evidence.version.desc()))


def text_evidence(client, activity_url, content="Contenido del trabajo."):
    return submit(client, f"{activity_url}/evidencias", {
        "kind": "texto", "content": content, "description": "Descripción de la aportación.",
    })


def upload_evidence(client, activity_url, filename, content, mime="application/octet-stream"):
    return client.post(
        f"{activity_url}/evidencias",
        data={"csrf_token": csrf(client.get(activity_url)), "kind": "archivo", "description": "Archivo del trabajo."},
        files={"file": (filename, content, mime)}, follow_redirects=False,
    )


def test_board_supports_filters_permissions_dependencies_and_blocker_history(client, work):
    application, ids, (activity, dependent) = work
    board = f"/equipos/{ids['team']}/tablero"
    assert "Inspeccionar inventario" in client.get(board).text
    assert "Bloqueado" in client.get(board).text
    assert "Inspeccionar inventario" not in client.get(f"/equipos/{ids['sibling']}/tablero").text
    assert client.get(activity.replace(f"/equipos/{ids['team']}/", f"/equipos/{ids['sibling']}/")).status_code == 404
    assert submit(client, f"{activity}/iniciar").status_code == 403
    change_user(client, STUDENT_EMAILS[1])
    assert "Inspeccionar inventario" in client.get(f"{board}?mias=true&estado=pendiente").text
    assert "Inspeccionar inventario" not in client.get(f"{board}?responsable={ids['student1']}").text
    assert "depende de trabajo" in client.get(dependent).text
    assert submit(client, f"{dependent}/iniciar").status_code == 409
    assert text_evidence(client, activity).status_code == 409
    assert submit(client, f"{activity}/iniciar").status_code == 303
    assert submit(client, f"{activity}/iniciar").status_code == 409
    assert submit(client, f"{activity}/avances", {
        "description": "Revisé los datos.", "difficulties": "Faltan fechas.", "support": "Validar campos.",
    }).status_code == 303
    assert submit(client, f"{activity}/bloquear", {"description": "No hay acceso al catálogo."}).status_code == 303
    assert "Inspeccionar inventario" in client.get(f"{board}?estado=bloqueado").text
    assert text_evidence(client, activity).status_code == 409
    assert submit(client, f"{activity}/resolver", {"solution": "Confirmamos permisos."}).status_code == 303
    assert "Confirmamos permisos." in client.get(activity).text
    with Session(application.state.db_engine) as database:
        assert database.scalar(select(Progress)).support == "Validar campos."
        blocker = database.scalar(select(Blocker))
        assert blocker.resolved_at and blocker.resolved_by_id == ids["student2"] and blocker.team_id == ids["team"]
        events = database.scalars(select(WorkEvent)).all()
        assert {"inicio", "avance", "bloqueo", "bloqueo_resuelto", "estado"} <= {item.kind for item in events}
        assert all(item.actor_id == ids["student2"] and item.team_id == ids["team"] and item.project_id == ids["first"]
                   and item.created_at is not None for item in events)


def test_initialization_adds_work_tables_without_replacing_approved_activities(client, work):
    application, ids, (activity, _) = work
    engine = application.state.db_engine
    # Recrea el esquema de Fase 3 retirando solo las tablas nuevas y vacías de esta base de prueba.
    with engine.begin() as connection:
        for model in (WorkEvent, HumanReview, Evidence, Blocker, Progress):
            model.__table__.drop(connection)
    initialize_database(engine)
    initialize_database(engine)
    with engine.connect() as connection:
        assert inspect(connection).has_table("activity_events")
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    board = client.get(f"/equipos/{ids['team']}/tablero")
    assert board.status_code == 200 and "Inspeccionar inventario" in board.text
    assert client.get(activity).status_code == 200


def test_uploads_extract_text_protect_files_validate_size_and_keep_versions(client, work):
    application, ids, (activity, dependent) = work
    change_user(client, STUDENT_EMAILS[1])
    assert submit(client, f"{activity}/iniciar").status_code == 303
    assert upload_evidence(client, activity, "falso.png", b"no es imagen", "image/png").status_code == 422
    assert upload_evidence(client, activity, "falso.png", make_image("JPEG")).status_code == 422
    assert upload_evidence(client, activity, "grande.pdf", b"x" * (1024 * 1024 + 1)).status_code == 413
    assert upload_evidence(client, activity, "foto.png", make_image()).status_code == 303
    picture = latest_evidence(application, activity)
    assert picture.kind == "imagen" and picture.sha256 == sha256(make_image()).hexdigest()
    download = f"{activity}/evidencias/{picture.id}/archivo"
    assert client.get(download).content == make_image()
    preview = client.get(download + "?vista=true")
    assert preview.headers["content-disposition"].startswith("inline") and "nosniff" in preview.headers["x-content-type-options"]
    assert client.get(download.replace(activity, dependent)).status_code == 404
    assert upload_evidence(client, activity, "sustento.pdf", make_pdf("Documento verificable.")).status_code == 303
    document = latest_evidence(application, activity)
    assert document.kind == "pdf" and "Documento verificable." in document.content
    assert upload_evidence(client, activity, "sustento.docx", make_docx()).status_code == 303
    document = latest_evidence(application, activity)
    assert document.version == 3 and "Resultado tabular." in document.content
    assert upload_evidence(client, activity, "escaneado.pdf", make_pdf(None)).status_code == 303
    assert "no tiene texto extraíble" in client.get(activity).text
    assert submit(client, f"{activity}/evidencias", {
        "kind": "enlace", "url": "http://ejemplo.test", "description": "Un vínculo.",
    }).status_code == 422
    assert submit(client, f"{activity}/evidencias", {
        "kind": "enlace", "url": "https://ejemplo.test/documento", "description": "Un vínculo.",
    }).status_code == 303
    assert "Revisión humana únicamente" in client.get(activity).text
    with Session(application.state.db_engine) as database:
        versions = database.scalars(select(Evidence).order_by(Evidence.version)).all()
        assert [item.review_status for item in versions] == ["sustituida"] * 4 + ["pendiente"]
        stored = list(application.state.settings.evidence_dir.iterdir())
        assert len(stored) == 4 and all(re.fullmatch("[0-9a-f]{32}", file.name) for file in stored)
    assert submit(client, "/cerrar-sesion").status_code == 303
    assert client.get(download, follow_redirects=False).status_code == 303
    assert sign_in(client, STUDENT_EMAILS[2]).status_code == 303
    assert client.get(download).status_code == 404 and client.get(activity).status_code == 404
    assert client.get(f"/equipos/{ids['team']}/tablero").status_code == 404


def test_ai_failure_retries_and_human_review_conflict_with_version_history(client, work, monkeypatch):
    application, ids, (activity, dependent) = work
    application.state.settings = application.state.settings.model_copy(update={"openai_api_key": SecretStr("pruebas-sin-red")})
    calls = []

    def mock_review(settings, task, evidence, image):
        calls.append((task.id, evidence.version, image))
        if len(calls) == 1:
            raise PlanningAIError("Servicio no disponible.")
        return EvidenceAnalysis(
            summary="El documento muestra resultados.", relevance="Está relacionado.",
            findings=[CriterionFinding(number=i, status="parcial", justification="Falta cobertura.")
                      for i in range(1, len(task.criteria) + 1)],
            missing=["Cobertura de datos"], recommendations=["Ampliar el análisis"], recommendation="parcial",
        )

    monkeypatch.setattr(evidence_routes, "analyze_evidence", mock_review)
    change_user(client, STUDENT_EMAILS[1])
    assert submit(client, f"{activity}/iniciar").status_code == 303
    assert upload_evidence(client, activity, "prueba.png", make_image()).status_code == 303
    original = latest_evidence(application, activity)
    base = f"{activity}/evidencias/{original.id}"
    assert submit(client, f"{base}/analizar", {"attempt": 0}).status_code == 303
    assert "Servicio no disponible" in client.get(activity).text
    assert latest_evidence(application, activity).analysis is None
    assert submit(client, f"{base}/analizar", {"attempt": 0}).status_code == 409
    assert submit(client, f"{base}/analizar", {"attempt": 1}).status_code == 303
    assert calls[1][2] == make_image()
    assert "Cobertura de datos" in client.get(activity).text
    assert submit(client, f"{base}/revisar", {"decision": "aprobar", "observation": "Mi propia entrega."}).status_code == 403
    change_user(client, STUDENT_EMAILS[0])
    assert submit(client, f"{base}/revisar", {"decision": "aprobar", "observation": "El criterio se cumple."}).status_code == 422
    assert submit(client, f"{base}/revisar", {"decision": "corregir", "observation": "Falta cobertura."}).status_code == 303
    assert "Requiere corrección" in client.get(activity).text
    change_user(client, STUDENT_EMAILS[1])
    assert text_evidence(client, activity, "Versión revisada.").status_code == 303
    updated = latest_evidence(application, activity)
    assert updated.version == 2
    updated_route = f"{activity}/evidencias/{updated.id}"
    assert submit(client, f"{updated_route}/analizar", {"attempt": 0}).status_code == 303
    change_user(client, TEACHER_EMAIL)
    assert submit(client, f"{base}/revisar", {"decision": "aprobar", "observation": "Ya no procede."}).status_code == 409
    assert submit(client, f"{updated_route}/revisar", {
        "decision": "aprobar", "observation": "El criterio se cumple.", "justification": "Verifiqué el resultado directamente.",
    }).status_code == 303
    assert "Actividad completada por revisión humana." in client.get(activity).text
    change_user(client, STUDENT_EMAILS[1])
    assert submit(client, f"{dependent}/iniciar").status_code == 303
    with Session(application.state.db_engine) as database:
        assert database.get(Activity, original.activity_id).status == WorkState.DONE
        assert database.get(HumanReview, original.id).reviewer_id == ids["student1"]
        assert database.get(HumanReview, updated.id).justification
        assert {"evidencia", "analisis_ia", "revision_humana", "completado"} <= {
            item.kind for item in database.scalars(select(WorkEvent).filter_by(activity_id=original.activity_id))
        }


def test_autonomous_coordinator_needs_authorized_peer_for_own_evidence(client, academic_app, tmp_path):
    application, ids = academic_app
    application.state.settings = application.state.settings.model_copy(update={
        "evidence_dir": tmp_path / "evidence", "openai_api_key": None,
    })
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    data = {**autonomous_fields(ids["career"]), "deadline": (date.today() + timedelta(days=30)).isoformat()}
    project = submit(client, "/proyectos/nuevo", data).headers["location"]
    page = client.get(project)
    team_id = int(re.search(r'href="https://testserver/equipos/(\d+)/tablero"', page.text).group(1))
    assert submit(client, f"{project}/perfil", {"available_hours": 14}).status_code == 303
    assert submit(client, f"/equipos/{team_id}/integrantes", {"email": STUDENT_EMAILS[1]}).status_code == 303
    (activity,) = approve_work(client, application.state.db_engine, team_id, ids["student1"])
    assert submit(client, f"{activity}/iniciar").status_code == 303
    assert text_evidence(client, activity).status_code == 303
    assert "no hay un revisor elegible" in client.get(activity).text
    evidence = latest_evidence(application, activity)
    base = f"{activity}/evidencias/{evidence.id}"
    decision = {"decision": "aprobar", "observation": "Revisión independiente."}
    assert submit(client, f"{base}/analizar", {"attempt": 0}).status_code == 503
    assert submit(client, f"{base}/revisor", {"reviewer": ids["student1"]}).status_code == 422
    assert submit(client, f"{base}/revisar", decision).status_code == 403
    change_user(client, STUDENT_EMAILS[1])
    assert client.get(activity).status_code == 200
    assert submit(client, f"{base}/revisar", decision).status_code == 403
    change_user(client, STUDENT_EMAILS[0])
    assert submit(client, f"{base}/revisor", {"reviewer": ids["student2"]}).status_code == 303
    change_user(client, STUDENT_EMAILS[1])
    assert submit(client, f"{base}/revisar", decision).status_code == 303
    assert "Actividad completada" in client.get(activity).text
