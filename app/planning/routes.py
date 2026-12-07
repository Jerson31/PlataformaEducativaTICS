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
from app.planning.models import ActivityDependency, InstructionSource, TeamPlan
from app.planning.recovery import approved_plan, calculate, record_assignment
from app.planning.schema import MAX_TASKS, Proposal, ProposedTask, competency_name, validate_proposal
from app.planning.service import (
    active_request, catalog, checked_draft, confirm_competencies, draft_for, publish, store_proposal,
    profile_gaps, team_members, validate_dates,
)
from app.teams import accessible_team, require_team_manager
from app.web import Database, RecordId, WriteForm, redirect, render
from app.work.models import STATE_LABELS, WorkEvent, WorkState
from app.work.service import work_text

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
    missing_competencies = bool(proposal and {competency_name(name).casefold() for name in proposal.competencies} - all_keys.keys())
    gaps = profile_gaps(members, proposal.competencies if proposal else [])
    unassigned = sum(not decisions.get(task.key) or decisions[task.key].user_id is None for task in (proposal.tasks if proposal else []))
    source = database.get(InstructionSource, team.project_id)
    return render(
        request, "planning.html", status, team=team, draft=draft, plan=plan, proposal=proposal, history=history,
        can_manage=can_manage_project(team.project, user), source=source, busy=active_request(draft),
        ai_configured=ai_enabled(request.app.state.settings), error=error, invalid=invalid,
        names=names, roster=roster, decisions=decisions, loads=loads, all_keys=all_keys,
        name_key=lambda name: competency_name(name).casefold(),
        gaps=gaps, complete_profiles=sum(not items for items in gaps.values()),
        missing_competencies=missing_competencies, unassigned=unassigned,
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
    if not proposal.tasks:
        raise HTTPException(422, "Agrega actividades antes de distribuir.")
    if {competency_name(name).casefold() for name in proposal.competencies} - catalog(team).keys():
        raise HTTPException(422, "Confirma las competencias del proyecto antes de distribuir.")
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
    if any(decision.user_id is None for decision in decisions.values()):
        raise HTTPException(422, "Todas las actividades necesitan un responsable viable antes de aprobar.")
    publish(database, draft, proposal, skills, decisions, user.id)
    version = draft.id
    database.commit()
    response = redirect(request, "view_plan", "Planificación aprobada. Se crearon las actividades pendientes.", team_id=team_id)
    response.headers["location"] += f"?version={version}"
    return response


def assignment_page(request, database, team, plan, *, preview=False, error=None, status=200):
    targets = [activity for activity in plan.activities if activity.status == WorkState.PENDING] if preview else []
    decisions, roster, members, load = calculate(database, team, plan, targets, {})
    # Una actividad con responsable que quede fuera de la propuesta conserva su
    # asignación. Reserva esa carga también al recomendar las demás.
    retained = {}
    while kept := {activity.key for activity in targets if activity.assignment and decisions[activity.key].user_id is None}:
        retained.update((key, decisions[key]) for key in kept)
        targets = [activity for activity in targets if activity.key not in kept]
        decisions, roster, members, load = calculate(database, team, plan, targets, {})
    decisions.update(retained)
    start = date.today()
    return render(
        request, "planning_assignments.html", status, team=team, plan=plan, decisions=decisions, roster=roster,
        load=load, preview=preview, error=error, labels=STATE_LABELS, start=start,
        suggested=sum(decision.user_id is not None for decision in decisions.values()),
        names={item.user_id: item.user.name for item in roster},
        capacities={item.user_id: capacity(item.weekly_hours, start, team.project.deadline) for item in members},
        gaps=profile_gaps(members, Proposal.model_validate(plan.proposal).competencies),
    )


@router.get("/aprobadas/{plan_id}/asignaciones")
def approved_assignments(request: Request, team_id: RecordId, plan_id: RecordId, database: Database, user: CurrentUser):
    team = planning_team(database, team_id, user)
    return assignment_page(request, database, team, approved_plan(database, team.id, plan_id))


@router.post("/aprobadas/{plan_id}/asignaciones")
def change_assignments(
    request: Request, team_id: RecordId, plan_id: RecordId, form: WriteForm, database: Database, user: CurrentUser,
):
    team = planning_team(database, team_id, user)
    plan = approved_plan(database, team.id, plan_id)
    if form.get("revision") != str(plan.revision):
        raise HTTPException(409, "Las asignaciones cambiaron. Vuelve a abrir la planificación.")
    action = form.get("action")
    if action == "preview":
        return assignment_page(request, database, team, plan, preview=True)

    available = {activity.id: activity for activity in plan.activities}
    roster = {str(member.user_id): member.user_id for member in team.members}
    justification = ""
    if action == "active":
        activity = next((item for item in available.values() if str(item.id) == form.get("activity")), None)
        if activity is None or activity.status != WorkState.ACTIVE:
            raise HTTPException(409, "Solo se puede reasignar una actividad en progreso de este plan.")
        justification = work_text(form, "justification", "justificación de la reasignación")
        selected = [(activity.id, form.get("responsible"))]
    elif action == "apply":
        pending = {f"responsible_{item.id}": item.id for item in available.values() if item.status == WorkState.PENDING}
        submitted = {key: value for key, value in form.items() if key.startswith("responsible_")}
        if submitted.keys() - pending.keys():
            raise HTTPException(409, "Una actividad ya no es pendiente o no pertenece a este plan.")
        selected = [(pending[key], value) for key, value in submitted.items() if value]
    else:
        raise HTTPException(422, "Selecciona una acción válida.")
    if not selected or any(value not in roster for _, value in selected):
        raise HTTPException(422, "Selecciona al menos un responsable que pertenezca al equipo.")
    targets = [available[activity_id] for activity_id, _ in selected]
    fixed = {available[activity_id].key: roster[value] for activity_id, value in selected}
    decisions, _, _, _ = calculate(database, team, plan, targets, fixed)
    failures = [f"{activity.title}: {decisions[activity.key].reason}" for activity in targets
                if decisions[activity.key].user_id is None]
    if failures:
        return assignment_page(request, database, team, plan, error=" ".join(failures), status=422)
    changes = sum(record_assignment(database, team, activity, decisions[activity.key], user, justification) for activity in targets)
    if changes:
        plan.revision += 1
    database.commit()
    return redirect(request, "approved_assignments", f"Asignaciones actualizadas: {changes}.", team_id=team_id, plan_id=plan_id)


@router.post("/aprobadas/{plan_id}/ajustar")
def adjust_pending(
    request: Request, team_id: RecordId, plan_id: RecordId, form: WriteForm, database: Database, user: CurrentUser,
):
    team = planning_team(database, team_id, user)
    plan = approved_plan(database, team.id, plan_id)
    activity = next((item for item in plan.activities if str(item.id) == form.get("activity")), None)
    if (form.get("revision") != str(plan.revision) or activity is None
            or activity.status != WorkState.PENDING or activity.assignment is not None):
        raise HTTPException(409, "Solo se pueden ajustar las actividades pendientes sin responsable de este plan.")
    try:
        deadline = date.fromisoformat(str(form.get("deadline", "")))
        hours = float(str(form.get("hours", "")))
    except ValueError as error:
        raise HTTPException(422, "Revisa la fecha y el esfuerzo.") from error
    if not date.today() <= deadline <= team.project.deadline or not 0.01 <= hours <= 168:
        raise HTTPException(422, "Elige una fecha dentro del proyecto y un esfuerzo entre 0,01 y 168 horas.")
    live = {item.id: item for item in plan.activities}
    dependencies = database.scalars(select(ActivityDependency).filter_by(plan_id=plan.id))
    if any((edge.activity_id == activity.id and live[edge.predecessor_id].status != WorkState.DONE
            and live[edge.predecessor_id].deadline > deadline)
           or (edge.predecessor_id == activity.id and live[edge.activity_id].deadline < deadline) for edge in dependencies):
        raise HTTPException(422, "Ajusta las fechas en el orden de sus dependencias.")
    previous = f"{activity.deadline:%d/%m/%Y}, {activity.hours:g} h"
    skill_changes = []
    for skill in activity.skills:
        level_field = f"level_{skill.competency_id}"
        if level_field not in form:
            continue
        level = form.get(level_field)
        if level not in {"0", "1", "2", "3"}:
            raise HTTPException(422, "Selecciona un nivel de competencia entre 0 y 3.")
        essential = form.get(f"essential_{skill.competency_id}") == "1"
        if (skill.level, skill.essential) != (int(level), essential):
            old_kind = "apoyo sugerido" if skill.essential else "recomendada"
            new_kind = "apoyo sugerido" if essential else "recomendada"
            skill_changes.append(f"{skill.competency.name}: nivel {skill.level} ({old_kind}) → {level} ({new_kind}).")
            skill.level, skill.essential = int(level), essential
    activity.deadline, activity.hours = deadline, hours
    plan.revision += 1
    database.add(WorkEvent(
        activity_id=activity.id, team_id=team.id, project_id=team.project_id, actor_id=user.id, kind="ajuste_plan",
        description=" ".join([f"Fecha y esfuerzo: {previous} → {deadline:%d/%m/%Y}, {hours:g} h.", *skill_changes]),
    ))
    database.commit()
    return redirect(request, "approved_assignments", "Actividad ajustada. Ya puedes recalcular.", team_id=team_id, plan_id=plan_id)
