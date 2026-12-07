from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import text
from starlette.datastructures import UploadFile

from app.messaging.delivery import enqueue
from app.models import utc_now
from app.planning.ai import PlanningAIError, ai_enabled
from app.web import Database, RecordId, WriteForm, checked_form, checked_upload
from app.work.files import MAX_TEXT, read_file, storage_path, validate_file, validate_link, write_file
from app.work.models import Evidence, HumanReview, WorkState
from app.work.review_ai import analyze_evidence
from app.work.routes import ActivityAccess, detail_redirect
from app.work.service import access_activity, ai_busy, ai_capable, event, evidence_versions, require_assignee, require_ready, transition, work_text

router = APIRouter(prefix="/equipos/{team_id}/actividades/{activity_id}/evidencias", include_in_schema=False)


@dataclass(frozen=True)
class Submission:
    description: str
    content: str
    filename: str | None = None
    data: bytes | None = None
    kind: str = "texto"


async def submission_data(request: Request, access: ActivityAccess) -> Submission:
    require_assignee(access)
    limit = request.app.state.settings.evidence_max_mb * 1024 * 1024
    multipart = request.headers.get("content-type", "").lower().startswith("multipart/form-data")
    form = (await checked_upload(request, limit, max_fields=5, max_part_size=MAX_TEXT * 4)
            if multipart else await checked_form(request))
    try:
        description = work_text(form, "description", "descripción de la aportación")
        kind = str(form.get("kind", ""))
        if kind == "archivo":
            file = form.get("file")
            if not isinstance(file, UploadFile) or not file.filename:
                raise HTTPException(422, "Selecciona un archivo de evidencia.")
            data = await file.read(limit + 1)
            if len(data) > limit:
                raise HTTPException(413, "El archivo supera el límite de tamaño configurado.")
            return Submission(description, "", file.filename, data, kind)
        if kind not in {"texto", "enlace"}:
            raise HTTPException(422, "Selecciona archivo, texto o enlace HTTPS.")
        return Submission(description, work_text(
            form, "content" if kind == "texto" else "url", "contenido", limit=MAX_TEXT if kind == "texto" else 2000,
        ), kind=kind)
    finally:
        await form.close()


@router.post("")
def submit_evidence(
    request: Request, access: ActivityAccess, submission: Annotated[Submission, Depends(submission_data)], database: Database,
):
    settings = request.app.state.settings
    team_id, activity_id, user = access.team.id, access.activity.id, access.user
    database.rollback()
    try:
        validated = validate_file(
            submission.filename or "", submission.data, limit=settings.evidence_max_mb * 1024 * 1024,
            max_pages=settings.pdf_max_pages,
        ) if submission.data is not None else None
        content = validated.content if validated else (
            validate_link(submission.content) if submission.kind == "enlace" else submission.content
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    database.execute(text("BEGIN IMMEDIATE"))
    access = access_activity(database, team_id, activity_id, user)
    require_assignee(access)
    if access.activity.status not in {WorkState.ACTIVE, WorkState.REVIEW, WorkState.CORRECTION}:
        raise HTTPException(409, "La actividad debe estar en progreso, en revisión o requerir corrección.")
    require_ready(database, access.activity)
    previous = evidence_versions(database, activity_id).first()
    if previous and previous.review_status == "pendiente":
        previous.review_status = "sustituida"
    evidence = Evidence(
        activity_id=activity_id, author_id=user.id, version=(previous.version + 1) if previous else 1,
        kind=validated.kind if validated else submission.kind, content=content, description=submission.description,
        filename=validated.filename if validated else None, media_type=validated.media_type if validated else None,
        extraction_note=validated.note if validated else None,
    )
    storage_key = None
    try:
        if submission.data is not None:
            storage_key, evidence.sha256 = write_file(settings.evidence_dir, submission.data)
            evidence.storage_key = storage_key
        database.add(evidence)
        database.flush()
        if access.activity.status != WorkState.REVIEW:
            transition(database, access, WorkState.REVIEW)
        event(database, access, "evidencia", f"Se presentó la versión {evidence.version}.", evidence.id)
        database.commit()
    except Exception as error:
        database.rollback()
        if storage_key:
            storage_path(settings.evidence_dir, storage_key).unlink(missing_ok=True)
        if isinstance(error, OSError):
            raise HTTPException(503, "No se pudo guardar el archivo de evidencia.") from error
        raise
    return detail_redirect(request, access, "Evidencia registrada y pendiente de revisión.")


def get_evidence(database: Database, access: ActivityAccess, evidence_id: int) -> Evidence:
    evidence = database.get(Evidence, evidence_id)
    if evidence is None or evidence.activity_id != access.activity.id:
        raise HTTPException(404, "No se encontró esa evidencia en esta actividad.")
    return evidence


def pending_evidence(database: Database, access: ActivityAccess, evidence_id: int) -> Evidence:
    evidence = get_evidence(database, access, evidence_id)
    if evidence.review_status != "pendiente" or access.activity.status != WorkState.REVIEW:
        raise HTTPException(409, "La versión ya no está pendiente de revisión.")
    return evidence


@router.get("/{evidence_id}/archivo")
def evidence_file(request: Request, access: ActivityAccess, database: Database, evidence_id: RecordId, vista: bool = False):
    evidence = get_evidence(database, access, evidence_id)
    if not evidence.storage_key or not evidence.sha256:
        raise HTTPException(404, "La evidencia no tiene un archivo.")
    try:
        data = read_file(request.app.state.settings.evidence_dir, evidence.storage_key, evidence.sha256)
    except (OSError, ValueError) as error:
        raise HTTPException(404, "El archivo no está disponible o su integridad no pudo comprobarse.") from error
    disposition = "inline" if vista and evidence.kind == "imagen" else "attachment"
    name = quote(evidence.filename or "evidencia", safe="")
    return Response(data, media_type=evidence.media_type, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{name}",
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox",
    })


@router.post("/{evidence_id}/revisor")
def nominate_reviewer(request: Request, form: WriteForm, access: ActivityAccess, evidence_id: RecordId, database: Database):
    if not access.manager:
        raise HTTPException(403, "Solo el docente o el coordinador puede designar un revisor.")
    evidence = pending_evidence(database, access, evidence_id)
    selected = str(form.get("reviewer", ""))
    reviewer = next((member for member in access.team.members if str(member.user_id) == selected), None)
    if reviewer is None or reviewer.user_id in {access.assignee_id, evidence.author_id}:
        raise HTTPException(422, "Selecciona un integrante del equipo distinto del responsable y del autor.")
    evidence.reviewer_id = reviewer.user_id
    event(database, access, "revisor_designado", f"Se designó a {reviewer.user.name} para revisar la versión {evidence.version}.", evidence.id)
    database.commit()
    return detail_redirect(request, access, "Revisor designado para esta versión.")


@router.post("/{evidence_id}/analizar")
def ai_review(request: Request, form: WriteForm, access: ActivityAccess, evidence_id: RecordId, database: Database):
    evidence = pending_evidence(database, access, evidence_id)
    if not (access.assigned or access.reviewer(evidence)):
        raise HTTPException(403, "No tienes permiso para solicitar el análisis de esta evidencia.")
    if not ai_capable(evidence):
        raise HTTPException(422, "Esta evidencia requiere revisión humana.")
    settings = request.app.state.settings
    if not ai_enabled(settings):
        raise HTTPException(503, "OpenAI no está configurado. Continúa con la revisión humana.")
    if ai_busy(evidence) or evidence.analysis is not None or str(evidence.ai_attempt) != form.get("attempt"):
        raise HTTPException(409, "El análisis ya se realizó o está en curso. Recarga la actividad.")
    evidence.ai_requested_at = utc_now()
    evidence.ai_attempt += 1
    attempt = evidence.ai_attempt
    database.commit()
    try:
        image = read_file(settings.evidence_dir, evidence.storage_key or "", evidence.sha256 or "") if evidence.kind == "imagen" else None
        analysis = analyze_evidence(settings, access.activity, evidence, image)
        outcome, failure = analysis.model_dump(mode="json"), None
    except PlanningAIError as error:
        outcome, failure = None, str(error)
    except (OSError, ValueError):
        outcome, failure = None, "No se pudo preparar el contenido. Continúa con la revisión humana."
    database.execute(text("BEGIN IMMEDIATE"))
    database.refresh(evidence)
    if evidence.ai_attempt != attempt:
        raise HTTPException(409, "El análisis fue reemplazado por otro intento.")
    evidence.ai_requested_at = None
    evidence.analysis = outcome
    evidence.ai_error = failure
    evidence.analyzed_at = utc_now() if outcome else None
    event(database, access, "analisis_ia", f"Versión {evidence.version}: " + (
        "se obtuvo una recomendación." if outcome else "el análisis no se realizó."
    ), evidence.id)
    database.commit()
    return detail_redirect(request, access, "Análisis disponible." if outcome else "No se realizó el análisis. La revisión humana sigue disponible.")


@router.post("/{evidence_id}/revisar")
def human_review(request: Request, form: WriteForm, access: ActivityAccess, evidence_id: RecordId, database: Database):
    evidence = pending_evidence(database, access, evidence_id)
    if not access.reviewer(evidence):
        raise HTTPException(403, "No puedes revisar tu propia evidencia ni una actividad a tu cargo. Se requiere un revisor autorizado.")
    decision = form.get("decision")
    if decision not in {"aprobar", "corregir"}:
        raise HTTPException(422, "Elige aprobar o solicitar corrección.")
    observation = work_text(form, "observation", "observación")
    justification = work_text(form, "justification", "justificación", required=False)
    recommendation = evidence.analysis.get("recommendation") if evidence.analysis else None
    contradicts = (decision == "aprobar" and recommendation in {"parcial", "insuficiente"}
                   or decision == "corregir" and recommendation == "cumple")
    if contradicts and not justification:
        raise HTTPException(422, "Justifica por qué la decisión difiere de la recomendación de IA.")
    if decision == "aprobar":
        require_ready(database, access.activity)
    database.add(HumanReview(
        evidence_id=evidence.id, reviewer_id=access.user.id, decision=decision,
        observation=observation, justification=justification,
    ))
    evidence.review_status = "aprobada" if decision == "aprobar" else "requiere_correccion"
    transition(database, access, WorkState.DONE if decision == "aprobar" else WorkState.CORRECTION)
    event(database, access, "revision_humana", f"Versión {evidence.version}: {observation}", evidence.id)
    if decision == "aprobar":
        event(database, access, "completado", "Actividad completada por revisión humana.", evidence.id)
    if access.assignee_id is not None:
        enqueue(database, access.assignee_id, access.activity.id,
                "aprobada" if decision == "aprobar" else "correccion", evidence.id)
    database.commit()
    return detail_redirect(request, access, "Actividad completada." if decision == "aprobar" else "Corrección solicitada.")
