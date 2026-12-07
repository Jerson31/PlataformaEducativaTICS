from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.datastructures import UploadFile

from app.auth import CurrentUser
from app.models import Project
from app.permissions import managed_project
from app.planning.models import InstructionSource
from app.planning.pdf_input import clean_filename, extract_text
from app.planning.schema import INSTRUCTIONS_LIMIT
from app.web import Database, RecordId, WriteForm, checked_upload, redirect, render

router = APIRouter(prefix="/proyectos/{project_id}/indicaciones", include_in_schema=False)


def instruction_owner(project_id: RecordId, database: Database, user: CurrentUser) -> Project:
    return managed_project(database, project_id, user)


InstructionOwner = Annotated[Project, Depends(instruction_owner)]


def instruction_page(request: Request, project: Project, instructions: str, filename: str | None = None, error: str | None = None):
    return render(
        request, "planning_instructions.html", 422 if error else 200, project=project,
        instructions=instructions, filename=filename, error=error,
        max_mb=request.app.state.settings.pdf_max_mb, max_pages=request.app.state.settings.pdf_max_pages,
        text_limit=INSTRUCTIONS_LIMIT,
    )


@router.get("")
def instructions(request: Request, project: InstructionOwner, database: Database):
    source = database.get(InstructionSource, project.id)
    return instruction_page(request, project, project.instructions, source.filename if source else None)


async def pdf_upload(request: Request, _project: InstructionOwner) -> tuple[str, bytes]:
    limit = request.app.state.settings.pdf_max_mb * 1024 * 1024
    form = await checked_upload(request, limit, max_fields=2, max_part_size=2048)
    try:
        file = form.get("pdf")
        if not isinstance(file, UploadFile) or not file.filename:
            raise HTTPException(422, "Selecciona un archivo PDF.")
        return file.filename, await file.read(limit + 1)
    finally:
        await form.close()


@router.post("/pdf")
def preview_pdf(request: Request, project: InstructionOwner, upload: Annotated[tuple[str, bytes], Depends(pdf_upload)]):
    filename, content = upload
    settings = request.app.state.settings
    try:
        preview = extract_text(filename, content, max_bytes=settings.pdf_max_mb * 1024 * 1024, max_pages=settings.pdf_max_pages)
    except ValueError as error:
        return instruction_page(request, project, project.instructions, error=str(error))
    return instruction_page(request, project, preview, clean_filename(filename))


@router.post("")
def save_instructions(request: Request, form: WriteForm, project: InstructionOwner, database: Database):
    value = str(form.get("instructions", "")).strip()
    filename = clean_filename(str(form.get("filename", "")))
    if not 1 <= len(value) <= INSTRUCTIONS_LIMIT:
        return instruction_page(request, project, value, filename, f"Escribe entre 1 y {INSTRUCTIONS_LIMIT} caracteres.")
    project.instructions = value
    source = database.get(InstructionSource, project.id)
    if filename:
        database.merge(InstructionSource(project_id=project.id, filename=filename))
    elif source:
        database.delete(source)
    database.commit()
    return redirect(request, "instructions", "Indicaciones guardadas.", project_id=project.id)
