from collections.abc import Iterator
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from typing import Annotated
from urllib.parse import parse_qsl

from fastapi import Depends, HTTPException, Path as PathParameter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.formparsers import MultiPartException, MultiPartParser
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")
MAX_DATABASE_ID = 2**63 - 1
RecordId = Annotated[int, PathParameter(gt=0, le=MAX_DATABASE_ID)]


def get_database(request: Request) -> Iterator[Session]:
    with Session(request.app.state.db_engine) as database:
        yield database


Database = Annotated[Session, Depends(get_database)]


async def checked_form(request: Request) -> FormData:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if media_type != "application/x-www-form-urlencoded":
        raise HTTPException(415, "El formulario debe enviarse sin archivos adjuntos.")

    # Los formularios son de texto; se limita la lectura incluso sin Content-Length.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 262_144:
            raise HTTPException(413, "El formulario supera el tamaño permitido.")
        body.extend(chunk)
    try:
        form = FormData(parse_qsl(body.decode("utf-8"), keep_blank_values=True, max_num_fields=2048, errors="strict"))
    except ValueError as error:
        raise HTTPException(400, "El formulario no se pudo leer.") from error
    validate_csrf(request, form)
    return form


def validate_csrf(request: Request, form: FormData) -> None:
    sent = form.getlist("csrf_token")
    expected = request.session.get("csrf")
    if not expected or len(sent) != 1 or not compare_digest(str(sent[0]).encode(), expected.encode()):
        raise HTTPException(403, "El formulario caducó o no es válido. Vuelve a abrir la página.")


class UploadTooLarge(MultiPartException):
    pass


async def bounded_upload(request: Request, limit: int):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise UploadTooLarge("El archivo supera el límite de tamaño configurado.")
        yield chunk


async def checked_upload(request: Request, limit: int, *, max_fields: int, max_part_size: int) -> FormData:
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "multipart/form-data":
        raise HTTPException(415, "Usa el formulario de carga de archivos.")
    try:
        form = await MultiPartParser(
            request.headers, bounded_upload(request, limit + 131_072),
            max_files=1, max_fields=max_fields, max_part_size=max_part_size,
        ).parse()
    except UploadTooLarge as error:
        raise HTTPException(413, error.message) from error
    except MultiPartException as error:
        raise HTTPException(422, "El formulario de carga no es válido.") from error
    try:
        validate_csrf(request, form)
    except HTTPException:
        await form.close()
        raise
    return form


Form = Annotated[FormData, Depends(checked_form)]


def begin_write(form: Form, database: Database) -> FormData:
    # Serializa la lectura de permisos y la escritura en SQLite.
    database.execute(text("BEGIN IMMEDIATE"))
    return form


WriteForm = Annotated[FormData, Depends(begin_write)]


def render(request: Request, template: str, status_code: int = 200, **context: object) -> HTMLResponse:
    csrf_token = request.session.setdefault("csrf", token_urlsafe(32))
    return templates.TemplateResponse(
        request=request,
        name=template,
        context={
            "current_user": getattr(request.state, "user", None),
            "csrf_token": csrf_token,
            "notice": request.session.pop("notice", None),
            **context,
        },
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def redirect(request: Request, route: str, notice: str | None = None, **parameters: int) -> RedirectResponse:
    if notice:
        request.session["notice"] = notice
    return RedirectResponse(request.url_for(route, **parameters).path, status_code=303)


def save_changes(database: Session, conflict: str) -> None:
    try:
        database.commit()
    except IntegrityError as error:
        database.rollback()
        raise HTTPException(409, conflict) from error
