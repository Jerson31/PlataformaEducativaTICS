from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, select

from app.models import LoginSession, User, UserRole, utc_now
from app.web import Database, Form, redirect, render

router = APIRouter(include_in_schema=False)
password_hasher = PasswordHasher()
SESSION_SECONDS = 8 * 60 * 60
dummy_hash = password_hasher.hash(token_urlsafe(32))


@dataclass(frozen=True, slots=True)
class SessionIdentity:
    name: str
    role: UserRole
    is_demo: bool


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def optional_user(request: Request, database: Database) -> User | None:
    token = request.session.get("login")
    if not token:
        return None
    login = database.get(LoginSession, token_digest(token))
    if login is None or login.expires_at <= utc_now():
        request.session.clear()
        return None
    user = login.user
    # La plantilla de error puede renderizarse después de cerrar la sesión ORM.
    request.state.user = SessionIdentity(user.name, user.role, user.is_demo)
    return user


def require_user(user: Annotated[User | None, Depends(optional_user)]) -> User:
    if user is None:
        raise HTTPException(401, "Inicia sesión para continuar.")
    return user


CurrentUser = Annotated[User, Depends(require_user)]
OptionalUser = Annotated[User | None, Depends(optional_user)]


def require_teacher(user: CurrentUser) -> User:
    if user.role != UserRole.TEACHER:
        raise HTTPException(403, "Esta acción está reservada al docente responsable.")
    return user


Teacher = Annotated[User, Depends(require_teacher)]


@router.get("/iniciar-sesion")
def login(request: Request, user: OptionalUser):
    if user is not None:
        return redirect(request, "dashboard")
    enabled = request.app.state.login_enabled
    return render(request, "login.html", 200 if enabled else 503, login_enabled=enabled)


@router.post("/iniciar-sesion")
def authenticate(request: Request, database: Database, user: OptionalUser, form: Form):
    if user is not None:
        return redirect(request, "dashboard")
    if not request.app.state.login_enabled:
        raise HTTPException(503, "El inicio de sesión no está configurado.")

    email = str(form.get("email", "")).strip().lower()
    password = str(form.get("password", ""))
    candidate = database.scalar(select(User).where(User.email == email)) if len(email) <= 254 else None
    try:
        verified = len(password) <= 256 and password_hasher.verify(
            candidate.password_hash if candidate else dummy_hash, password,
        )
    except (VerificationError, InvalidHashError):
        verified = False
    if candidate is None or not verified:
        return render(
            request, "login.html", 400, login_enabled=True, email=email[:254],
            error="El correo o la contraseña no son correctos.",
        )

    now = utc_now()
    if password_hasher.check_needs_rehash(candidate.password_hash):
        candidate.password_hash = hash_password(password)
    database.execute(delete(LoginSession).where(LoginSession.expires_at <= now))
    login_token = token_urlsafe(32)
    database.add(LoginSession(
        token_digest=token_digest(login_token), user_id=candidate.id,
        expires_at=now + timedelta(seconds=SESSION_SECONDS),
    ))
    database.commit()
    request.session.clear()
    request.session["login"] = login_token
    return redirect(request, "dashboard")


@router.post("/cerrar-sesion")
def logout(request: Request, database: Database, _user: CurrentUser, _form: Form):
    database.execute(delete(LoginSession).where(LoginSession.token_digest == token_digest(request.session["login"])))
    database.commit()
    request.session.clear()
    return redirect(request, "home")
