from datetime import date
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select, text

from app.auth import CurrentUser
from app.models import utc_now
from app.permissions import can_manage_project
from app.planning.ai import PlanningAIError, ai_enabled, generate_proposal
from app.planning.allocation import allocate, capacity
from app.planning.models import InstructionSource, TeamPlan
from app.planning.schema import MAX_TASKS, Proposal, ProposedTask, competency_name, validate_proposal
from app.planning.service import (
    active_request, catalog, checked_draft, confirm_competencies, draft_for, publish, store_proposal,
    team_members, validate_dates,
)
from app.teams import accessible_team, require_team_manager
from app.web import Database, RecordId, WriteForm, redirect, render
from app.work.models import STATE_LABELS

router = APIRouter(prefix="/equipos/{team_id}/planificacion", include_in_schema=False)


def planning_team(database: Database, team_id: int, user: CurrentUser):
    team, membership = accessible_team(database, team_id, user)
    require_team_manager(membership)
    return team


def planning_page(request, database, team, user, *, version=None, error=None, status=200):
    history = database.scalars(select(TeamPlan).filter_by(team_id=team.id).where(TeamPlan.approved_at.is_not(None))
                              .order_by(TeamPlan.id.desc())).all()
    draft = draft_for(database, team.id)
    if version is not None:
        plan = next((item for item in history if item.id == version), None)
        if plan is None:
            raise HTTPException(404, "No se encontró esa planificación aprobada.")
    else:
        plan = draft
    proposal = Proposal.model_validate(plan.proposal) if plan else None
    start = date.today()
    roster, members = team_members(database, team)
    loads = {member.user_id: member.previous_hours for member in members}
    decisions = {}
    invalid = None
    if draft is not None and plan is draft and proposal and proposal.tasks:
        try:
            validate_dates(proposal, team.project.deadline)
            decisions, loads = allocate(proposal.tasks, members, start, team.project.deadline, _selections(draft, proposal))
        except ValueError as problem:
            invalid = str(problem)
    names = {member.user_id: member.user.name for member in roster}
    all_keys = catalog(team)
    source = database.get(InstructionSource, team.project_id)
    return render(
        request, "planning.html", status, team=team, draft=draft, plan=plan, proposal=proposal, history=history,
        can_manage=can_manage_project(team.project, user), source=source, busy=active_request(draft),
        ai_configured=ai_enabled(request.app.state.settings), error=error, invalid=invalid,
        names=names, roster=roster, decisions=decisions, loads=loads, all_keys=all_keys,
        name_key=lambda name: competency_name(name).casefold(),
        incomplete={member.user_id for member in members if member.weekly_hours is None or
                    (proposal and {competency_name(name).casefold() for name in proposal.competencies} - member.skills.keys())},
        caps={member.user_id: capacity(member.weekly_hours, start, team.project.deadline) for member in members},
        stamp=f"{draft.id}:{draft.revision}" if draft else "nuevo", start=start, max_tasks=MAX_TASKS,
        activity_labels=STATE_LABELS,
    )


def _selections(plan: TeamPlan, proposal: Proposal) -> dict[str, int | None]:
    return {item.key: plan.choices.get(item.key) for item in proposal.tasks}


def _validated_start(proposal: Proposal, end: date) -> date:
    try:
        return validate_dates(proposal, end)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("")
def view_plan(request: Request, team_id: RecordId, database: Database, user: CurrentUser, version: int | None = None):
    return planning_page(request, database, planning_team(database, team_id, user), user, version=version)


@router.post("/manual")
def start_manual(request: Request, team_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    planning_team(database, team_id, user)
    checked_draft(database, team_id, form, allow_create=True)
    database.commit()
    return redirect(request, "view_plan", "Borrador disponible para edición.", team_id=team_id)


@router.post("/generar")
def generate(request: Request, team_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    team = planning_team(database, team_id, user)
    settings = request.app.state.settings
    if not ai_enabled(settings):
        return planning_page(request, database, team, user, error="OpenAI no está configurado. Puedes usar un borrador manual.", status=503)
    draft = checked_draft(database, team_id, form, allow_create=True)
    project = team.project
    snapshot = (project.title, project.instructions, project.deadline)
    start = _validated_start(Proposal.model_validate(draft.proposal).model_copy(update={"tasks": []}), project.deadline)
    draft_id = draft.id
    token = uuid4().hex
    draft.request_token = token
    draft.requested_at = utc_now()
    draft.revision += 1
    database.commit()
    try:
        result = generate_proposal(settings, snapshot[0], snapshot[1], start, snapshot[2])
        validate_proposal(result, start, snapshot[2])
        error = None
    except (PlanningAIError, ValueError) as problem:
        result = None
        error = str(problem) if isinstance(problem, PlanningAIError) else "La propuesta recibida contiene datos inválidos."

    database.execute(text("BEGIN IMMEDIATE"))
    draft = database.get(TeamPlan, draft_id)
    if draft is None or draft.request_token != token:
        raise HTTPException(409, "La solicitud venció o fue reemplazada.")
    draft.request_token = draft.requested_at = None
    try:
        team = planning_team(database, team_id, user)
    except HTTPException:
        database.commit()
        raise
    if (team.project.title, team.project.instructions, team.project.deadline) != snapshot:
        result = None
        error = "Las indicaciones o fechas cambiaron durante el análisis. Vuelve a generar la propuesta."
    if result is not None:
        draft.origin = "ia"
        store_proposal(draft, result, clear_choices=True)
    database.commit()
    if error:
        return planning_page(request, database, team, user, error=error, status=422)
    return redirect(request, "view_plan", "Propuesta generada. Revísala antes de aprobar.", team_id=team_id)


@router.post("/competencias")
def edit_skill(request: Request, team_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    team = planning_team(database, team_id, user)
    draft = checked_draft(database, team_id, form)
    proposal = Proposal.model_validate(draft.proposal)
    if form.get("action") == "confirm":
        if not can_manage_project(team.project, user):
            raise HTTPException(403, "El docente responsable debe confirmar las competencias del proyecto.")
        inserted = confirm_competencies(database, team, proposal)
        draft.revision += 1
        database.commit()
        return redirect(request, "view_plan", f"Competencias confirmadas. Nuevas en el perfil: {inserted}.", team_id=team_id)

    old = str(form.get("old_name", ""))
    if form.get("action") == "remove":
        if old not in proposal.competencies:
            raise HTTPException(404, "La competencia no está en este borrador.")
        if any(competency_name(skill.name).casefold() == competency_name(old).casefold()
               for task in proposal.tasks for skill in task.skills):
            raise HTTPException(422, "Quita primero esa competencia de las actividades que la requieren.")
        proposal.competencies.remove(old)
        store_proposal(draft, proposal)
        database.commit()
        return redirect(request, "view_plan", "La competencia se quitó solo del borrador.", team_id=team_id)
    name = competency_name(str(form.get("name", "")))
    if not 1 <= len(name) <= 120:
        raise HTTPException(422, "Escribe un nombre de competencia de hasta 120 caracteres.")
    if any(item != old and competency_name(item).casefold() == name.casefold() for item in proposal.competencies):
        raise HTTPException(409, "Esa competencia ya está en el borrador.")
    if old:
        if old not in proposal.competencies:
            raise HTTPException(404, "La competencia no está en este borrador.")
        proposal.competencies = [name if item == old else item for item in proposal.competencies]
        for task in proposal.tasks:
            for skill in task.skills:
                if competency_name(skill.name).casefold() == competency_name(old).casefold():
                    skill.name = name
    else:
        if len(proposal.competencies) >= 30:
            raise HTTPException(422, "El borrador admite hasta 30 competencias.")
        proposal.competencies.append(name)
    store_proposal(draft, proposal, clear_choices=True)
    database.commit()
    return redirect(request, "view_plan", "Competencias del borrador actualizadas.", team_id=team_id)


@router.post("/actividad")
def edit_activity(request: Request, team_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    team = planning_team(database, team_id, user)
    draft = checked_draft(database, team_id, form)
    proposal = Proposal.model_validate(draft.proposal)
    key = str(form.get("task", ""))
    existing = next((item for item in proposal.tasks if item.key == key), None)
    if key and existing is None:
        raise HTTPException(404, "La actividad no está en este borrador.")
    if form.get("action") == "remove":
        if existing is None or any(key in task.dependencies for task in proposal.tasks):
            raise HTTPException(422, "Quita primero las referencias a esta actividad.")
        proposal.tasks = [item for item in proposal.tasks if item.key != key]
        draft.choices = {item: value for item, value in draft.choices.items() if item != key}
        draft.manual = [item for item in draft.manual if item != key]
    else:
        if existing is None and len(proposal.tasks) >= MAX_TASKS:
            raise HTTPException(422, f"El borrador admite hasta {MAX_TASKS} actividades.")
        task = _activity_fields(form, key or uuid4().hex[:16], proposal.competencies)
        if not date.today() <= task.deadline <= team.project.deadline:
            raise HTTPException(422, "La fecha debe estar entre hoy y la fecha límite del proyecto.")
        proposal.tasks = [task if item.key == key else item for item in proposal.tasks] if existing else [*proposal.tasks, task]
        try:
            # Permite corregir un borrador fecha por fecha si cambió el vencimiento del proyecto.
            deadlines = [item.deadline for item in proposal.tasks]
            validate_proposal(proposal, min(date.today(), *deadlines), max(team.project.deadline, *deadlines))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        _store_responsible(draft, team, task.key, form)
    store_proposal(draft, proposal)
    database.commit()
    return redirect(request, "view_plan", "Borrador actualizado.", team_id=team_id)


def _activity_fields(form, key, competencies):
    skills = [
        {"name": name, "level": form[f"level_{index}"], "essential": form.get(f"essential_{index}") == "1"}
        for index, name in enumerate(competencies) if form.get(f"level_{index}", "") != ""
    ]
    try:
        return ProposedTask.model_validate({
            "key": key, "title": form.get("title"), "description": form.get("description"), "skills": skills,
            "difficulty": form.get("difficulty"), "hours": form.get("hours"), "priority": form.get("priority"),
            "dependencies": form.getlist("dependency"), "deadline": form.get("deadline"), "evidence": form.get("evidence"),
            "criteria": [line.strip() for line in str(form.get("criteria", "")).splitlines() if line.strip()],
        })
    except ValidationError as error:
        raise HTTPException(422, "Revisa los datos, las horas, los niveles y los criterios de la actividad.") from error


def _store_responsible(draft, team, key, form):
    raw = str(form.get("responsible", ""))
    if raw == "keep":
        return
    choices = dict(draft.choices)
    manual = set(draft.manual)
    if raw:
        responsible = next((member.user_id for member in team.members if str(member.user_id) == raw), None)
        if responsible is None:
            raise HTTPException(422, "El responsable debe pertenecer al equipo.")
        choices[key] = responsible
        manual.add(key)
    else:
        choices.pop(key, None)
        manual.discard(key)
    draft.choices = choices
    draft.manual = sorted(manual)


@router.post("/distribuir")
def recommend(request: Request, team_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    team = planning_team(database, team_id, user)
    draft = checked_draft(database, team_id, form)
    proposal = Proposal.model_validate(draft.proposal)
    start = _validated_start(proposal, team.project.deadline)
    _, members = team_members(database, team)
    fixed = {key: draft.choices[key] for key in draft.manual if key in draft.choices}
    results, _ = allocate(proposal.tasks, members, start, team.project.deadline, fixed)
    draft.choices = {
        key: fixed[key] if key in fixed else decision.user_id
        for key, decision in results.items()
    }
    draft.revision += 1
    database.commit()
    return redirect(request, "view_plan", "Distribución recalculada; se mantuvieron los responsables fijados.", team_id=team_id)


@router.post("/aprobar")
def approve(request: Request, team_id: RecordId, form: WriteForm, database: Database, user: CurrentUser):
    team = planning_team(database, team_id, user)
    draft = checked_draft(database, team_id, form)
    proposal = Proposal.model_validate(draft.proposal)
    if not proposal.tasks:
        raise HTTPException(422, "Agrega al menos una actividad antes de aprobar.")
    skills = catalog(team)
    if {competency_name(name).casefold() for name in proposal.competencies} - skills.keys():
        raise HTTPException(422, "Confirma las competencias del proyecto antes de aprobar.")
    start = _validated_start(proposal, team.project.deadline)
    _, members = team_members(database, team)
    selection = _selections(draft, proposal)
    decisions, _ = allocate(proposal.tasks, members, start, team.project.deadline, selection)
    if any(decision.invalid for decision in decisions.values()):
        raise HTTPException(422, "Hay responsables no viables. Corrige sus asignaciones antes de aprobar.")
    if any(decision.user_id is None for decision in decisions.values()) and form.get("allow_unassigned") != "1":
        raise HTTPException(422, "Distribuye las actividades o confirma que deseas aprobar con actividades sin responsable.")
    publish(database, draft, proposal, skills, decisions, user.id)
    version = draft.id
    database.commit()
    response = redirect(request, "view_plan", "Planificación aprobada. Se crearon las actividades pendientes.", team_id=team_id)
    response.headers["location"] += f"?version={version}"
    return response
