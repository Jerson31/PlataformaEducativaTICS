import re
from collections import Counter
from datetime import date, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Project, ProjectCompetency, TeamMember, UserCompetency
from app.planning import routes
from app.planning.models import Activity, ActivityAssignment, ActivityDependency, ActivitySkill, TeamPlan
from app.planning.schema import RequiredSkill, empty_proposal
from app.work.models import Blocker, Progress, WorkEvent, WorkState
from test_academic_flows import STUDENT_EMAILS, TEACHER_EMAIL, academic_app, autonomous_fields, client, csrf, dataset, sign_in, submit
from test_planning_flows import plan_submit, task_fields
from test_planning_services import task
from test_work_flows import approve_work, change_user, latest_evidence, text_evidence


@pytest.mark.parametrize("recover_approved", [False, True])
def test_autonomous_full_flow_after_confirming_competencies(client, academic_app, monkeypatch, recover_approved):
    application, ids = academic_app
    application.state.settings = application.state.settings.model_copy(update={"openai_api_key": SecretStr("solo-pruebas")})

    def generate(_settings, _title, _instructions, start, end):
        proposal = empty_proposal()
        proposal.competencies = ["Análisis", "Redacción"]
        skills = [RequiredSkill(name=name, level=3, essential=True) for name in proposal.competencies]
        proposal.tasks = [
            task(key, deadline=start + timedelta(days=6) if index < 2 else end,
                 dependencies=[chr(ord(key) - 2)] if index >= 2 else [], skills=[skills[index % 2]])
            for index, key in enumerate("ABCDEFGH")
        ]
        return proposal

    monkeypatch.setattr(routes, "generate_proposal", generate)
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    fields = {**autonomous_fields(ids["career"]), "deadline": (date.today() + timedelta(days=30)).isoformat()}
    project = submit(client, "/proyectos/nuevo", fields).headers["location"]
    team_id = int(re.search(r"/equipos/(\d+)/planificacion", client.get(project).text).group(1))
    planning = f"/equipos/{team_id}/planificacion"
    board = f"/equipos/{team_id}/tablero?mias=true"
    assert submit(client, f"/equipos/{team_id}/integrantes", {"email": STUDENT_EMAILS[1]}).status_code == 303
    assert plan_submit(client, planning, "generar").status_code == 303
    assert plan_submit(client, planning, "distribuir").status_code == 422
    assert plan_submit(client, planning, "competencias", {"action": "confirm"}).status_code == 303
    view = client.get(planning).text
    assert "8 actividades propuestas" in view and "0 de 2 perfiles completos" in view
    assert plan_submit(client, planning, "aprobar", {"allow_unassigned": "1"}).status_code == 422
    with Session(application.state.db_engine) as database:
        draft = database.scalar(select(TeamPlan).filter_by(team_id=team_id))
        assert draft.approved_at is None and len(draft.proposal["tasks"]) == 8
        plan_id = draft.id
        skills = {item.name: item.id for item in database.scalars(select(ProjectCompetency).filter_by(project_id=int(project.rsplit("/", 1)[-1])))}
    for index, email in enumerate(STUDENT_EMAILS[:2]):
        if index:
            change_user(client, email)
        assert all(name in client.get(f"{project}/perfil").text for name in skills)
        assert submit(client, f"{project}/perfil", {"available_hours": 7, f"level_{skills['Análisis']}": 1 if index == 0 else 0,
                      f"level_{skills['Redacción']}": 0 if index == 0 else 1}).status_code == 303
    change_user(client, STUDENT_EMAILS[0])
    assert "2 de 2 perfiles completos" in client.get(planning).text
    assert plan_submit(client, planning, "distribuir").status_code == 303
    view = client.get(planning).text
    assert "8 con responsable propuesto" in view and "0 sin responsable viable" in view
    assert "necesitará desarrollar algunos conocimientos" in view
    assert plan_submit(client, planning, "aprobar").status_code == 303
    recovery = f"{planning}/aprobadas/{plan_id}/asignaciones"
    with Session(application.state.db_engine) as database:
        original = {key: activity_id for key, activity_id in database.execute(
            select(Activity.key, Activity.id).filter_by(plan_id=plan_id),
        )}
        edges = set(database.execute(
            select(ActivityDependency.activity_id, ActivityDependency.predecessor_id).filter_by(plan_id=plan_id),
        ))
        if recover_approved:
            database.execute(delete(ActivityAssignment).where(ActivityAssignment.activity_id.in_(original.values())))
            database.commit()
    if recover_approved:
        preview = recovery_submit(client, recovery, {"action": "preview"})
        assert "Propuesta sin guardar:" in preview.text and "8 con responsable recomendado" in preview.text
        with Session(application.state.db_engine) as database:
            assert not database.scalars(select(ActivityAssignment).where(ActivityAssignment.activity_id.in_(original.values()))).all()
        choices = dict(re.findall(r'<select name="(responsible_\d+)">(?:(?!</select>).)*?<option value="(\d+)" selected>',
                                  preview.text, re.DOTALL))
        assert len(choices) == 8
        assert recovery_submit(client, recovery, {"action": "apply", **choices}).status_code == 303
    assert "Actividad A" in client.get(board).text and "Actividad B" not in client.get(board).text
    change_user(client, STUDENT_EMAILS[1])
    mine = client.get(board).text
    assert "Actividad B" in mine and "Actividad A" not in mine
    with Session(application.state.db_engine) as database:
        activities = database.scalars(select(Activity).join(TeamPlan).where(TeamPlan.team_id == team_id)).all()
        assert {item.key: item.id for item in activities} == original
        assert len(activities) == 8 and all(item.assignment for item in activities)
        assert set(Counter(item.assignment.user_id for item in activities).values()) == {4}
        assert set(database.execute(
            select(ActivityDependency.activity_id, ActivityDependency.predecessor_id).filter_by(plan_id=plan_id),
        )) == edges
        activity = f"/equipos/{team_id}/actividades/{original['B']}"
    assert submit(client, f"{activity}/iniciar").status_code == 303
    assert submit(client, f"{activity}/avances", {"description": "Primer avance."}).status_code == 303
    assert submit(client, f"{activity}/bloquear", {"description": "Solicito apoyo."}).status_code == 303
    assert submit(client, f"{activity}/resolver", {"solution": "Duda resuelta."}).status_code == 303
    assert text_evidence(client, activity).status_code == 303
    evidence = latest_evidence(application, activity)
    change_user(client, STUDENT_EMAILS[0])
    assert submit(client, f"{activity}/evidencias/{evidence.id}/revisar", {
        "decision": "aprobar", "observation": "La evidencia satisface el criterio.",
    }).status_code == 303
    with Session(application.state.db_engine) as database:
        assert database.get(Activity, evidence.activity_id).status == WorkState.DONE
    assert f'name="responsible_{original["B"]}"' not in recovery_submit(client, recovery, {"action": "preview"}).text


def recovery_submit(client, url, data):
    page = client.get(url)
    revision = re.search(r'name="revision" value="([^"]+)"', page.text).group(1)
    return submit(client, url, {**data, "revision": revision}, csrf(page))


def test_academic_legacy_plan_recovers_original_activities_and_reassigns_with_audit(client, academic_app):
    application, ids = academic_app
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    first, second = approve_work(client, application.state.db_engine, ids["team"], ids["student2"], with_dependency=True)
    first_id, second_id = (int(url.rsplit("/", 1)[-1]) for url in (first, second))
    with Session(application.state.db_engine) as database:
        plan_id = database.get(Activity, first_id).plan_id
        database.execute(delete(ActivityAssignment).where(ActivityAssignment.activity_id.in_([first_id, second_id])))
        database.add(ActivitySkill(activity_id=first_id, competency_id=ids["skill"], level=3, essential=True))
        database.commit()
    base = f"/equipos/{ids['team']}/planificacion"
    url = f"{base}/aprobadas/{plan_id}/asignaciones"
    assert "Gestionar asignaciones del último plan aprobado" in client.get(base).text
    preview = recovery_submit(client, url, {"action": "preview"})
    assert preview.status_code == 200 and "2 con responsable recomendado" in preview.text
    assert "necesitará desarrollar algunos conocimientos" in preview.text
    assert recovery_submit(client, url, {"action": "apply", f"responsible_{second_id}": ids["student1"]}).status_code == 303
    assert recovery_submit(client, url, {"action": "apply", f"responsible_{first_id}": ids["student2"]}).status_code == 303
    change_user(client, STUDENT_EMAILS[1])
    assert client.get(url).status_code == 403
    assert submit(client, f"{first}/iniciar").status_code == 303
    assert submit(client, f"{first}/avances", {"description": "Avance conservado."}).status_code == 303
    assert submit(client, f"{first}/bloquear", {"description": "Bloqueo conservado."}).status_code == 303
    assert submit(client, f"{first}/resolver", {"solution": "Resuelto."}).status_code == 303
    assert text_evidence(client, first).status_code == 303
    evidence = latest_evidence(application, first)
    change_user(client, STUDENT_EMAILS[0])
    selection = {"action": "active", "activity": first_id, "responsible": ids["student1"], "justification": "Repartir carga."}
    assert recovery_submit(client, url, selection).status_code == 409
    assert submit(client, f"{first}/evidencias/{evidence.id}/revisar", {
        "decision": "corregir", "observation": "Completar documentación.",
    }).status_code == 303
    change_user(client, STUDENT_EMAILS[1])
    assert submit(client, f"{first}/iniciar").status_code == 303
    change_user(client, STUDENT_EMAILS[0])
    assert recovery_submit(client, url, {**selection, "justification": ""}).status_code == 422
    assert recovery_submit(client, url, selection).status_code == 303
    with Session(application.state.db_engine) as database:
        assert database.scalars(select(Activity.id).where(Activity.plan_id == plan_id).order_by(Activity.id)).all() == [first_id, second_id]
        assert database.get(ActivityAssignment, first_id).user_id == ids["student1"]
        assert database.get(UserCompetency, (ids["student2"], ids["skill"])).level == 1
        assert database.get(ActivitySkill, (first_id, ids["skill"])).essential
        event = database.scalar(select(WorkEvent).filter_by(activity_id=first_id, kind="reasignacion"))
        assert event.actor_id == ids["student1"] and event.created_at and "Repartir carga." in event.description
        assert database.scalar(select(Progress).filter_by(activity_id=first_id)).description == "Avance conservado."
        assert database.scalar(select(Blocker).filter_by(activity_id=first_id)).resolved_at
        assert latest_evidence(application, first).id == evidence.id
    assert client.get(url.replace(f"/equipos/{ids['team']}/", f"/equipos/{ids['sibling']}/")).status_code == 404


def test_recalculating_pending_work_releases_only_its_existing_capacity(client, academic_app):
    application, ids = academic_app
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    (activity,) = approve_work(client, application.state.db_engine, ids["team"], ids["student2"])
    activity_id = int(activity.rsplit("/", 1)[-1])
    with Session(application.state.db_engine) as database:
        plan_id = database.get(Activity, activity_id).plan_id
        for member in database.scalars(select(TeamMember).filter_by(team_id=ids["team"])):
            member.available_hours = int(member.user_id == ids["student2"])
        database.commit()
    url = f"/equipos/{ids['team']}/planificacion/aprobadas/{plan_id}/asignaciones"
    preview = recovery_submit(client, url, {"action": "preview"})
    assert preview.status_code == 200 and "Recomendación: Mateo Salazar" in preview.text
    assert recovery_submit(client, url, {"action": "apply", f"responsible_{activity_id}": ids["student2"]}).status_code == 303


def test_recovery_preserves_load_of_pending_task_excluded_from_preview(client, academic_app):
    application, ids = academic_app
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    planning = f"/equipos/{ids['team']}/planificacion"
    assert plan_submit(client, planning, "manual").status_code == 303
    for title in ("Pendiente vencida", "Nueva pendiente"):
        fields = task_fields(title=title, responsible=ids["student2"])
        assert plan_submit(client, planning, "actividad", fields).status_code == 303
    assert plan_submit(client, planning, "aprobar").status_code == 303
    with Session(application.state.db_engine) as database:
        plan = database.scalar(select(TeamPlan).filter_by(team_id=ids["team"]))
        plan_id = plan.id
        expired, new = sorted(plan.activities, key=lambda item: item.id)
        expired.deadline = date.today() - timedelta(days=1)
        database.get(Project, ids["first"]).deadline = new.deadline = date.today() + timedelta(days=6)
        database.execute(delete(ActivityAssignment).where(ActivityAssignment.activity_id == new.id))
        for member in database.scalars(select(TeamMember).filter_by(team_id=ids["team"])):
            member.available_hours = int(member.user_id == ids["student2"])
        database.commit()
    url = f"{planning}/aprobadas/{plan_id}/asignaciones"
    preview = recovery_submit(client, url, {"action": "preview"})
    assert preview.status_code == 200 and "0 con responsable recomendado" in preview.text
    assert "No hay suficientes horas disponibles" in preview.text
