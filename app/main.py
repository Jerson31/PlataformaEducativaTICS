from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.auth import SESSION_SECONDS
from app.config import Settings
from app.database import create_sqlite_engine, initialize_database
from app.routes import router
from app.web import redirect, render

APP_DIR = Path(__file__).resolve().parent


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = create_sqlite_engine(settings)
        application.state.db_engine = engine
        try:
            initialize_database(engine)
            yield
        finally:
            engine.dispose()

    application = FastAPI(title="TeamProof AI", lifespan=lifespan)
    application.state.settings = settings
    application.state.login_enabled = settings.session_secret is not None
    application.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret.get_secret_value() if settings.session_secret else token_urlsafe(32),
        session_cookie="teamproof_session",
        max_age=SESSION_SECONDS,
        same_site="lax",
        https_only=settings.secure_cookies,
    )

    @application.exception_handler(HTTPException)
    async def handle_http_error(request: Request, error: HTTPException):
        if request.url.path.startswith("/interno/telegram/"):
            return JSONResponse({"detail": error.detail}, status_code=error.status_code)
        if error.status_code == 401 and request.method == "GET":
            return redirect(request, "login")
        detail = error.detail if isinstance(error.detail, str) else "La solicitud no es válida."
        message = {
            "Not Found": "La página solicitada no existe.",
            "Method Not Allowed": "Esta operación no está disponible.",
        }.get(detail, detail)
        return render(request, "error.html", error.status_code, message=message)

    @application.exception_handler(RequestValidationError)
    async def handle_invalid_request(request: Request, _error: RequestValidationError):
        if request.url.path.startswith("/interno/telegram/"):
            return JSONResponse({"detail": "La solicitud de Telegram no es válida."}, status_code=422)
        return render(request, "error.html", 422, message="La dirección o los datos solicitados no son válidos.")

    application.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
    application.include_router(router)
    return application


app = create_app()
