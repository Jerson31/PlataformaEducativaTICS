from secrets import compare_digest
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

from app.auth import CurrentUser
from app.messaging.accounts import bot_username, configured, make_link, redeem, unlink
from app.messaging.delivery import LABELS, STATUSES, acknowledge, claim, local_time, scan_reminders
from app.messaging.models import Notification, TelegramAccount
from app.models import TeamMember, User, utc_now
from app.planning.models import Activity, ActivityAssignment, TeamPlan
from app.web import MAX_DATABASE_ID, Database, WriteForm, redirect, render
from app.work.models import STATE_LABELS, WorkState
from app.work.service import access_activity, record_blocker

profile = APIRouter(prefix="/perfil/telegram", include_in_schema=False)


def _profile(request: Request, database: Database, user: CurrentUser, link: str | None = None):
    notifications = database.scalars(select(Notification).options(selectinload(Notification.activity))
        .filter_by(recipient_id=user.id).order_by(Notification.id.desc()).limit(30)).all()
    return render(
        request, "telegram_profile.html", enabled=configured(request.app.state.settings),
        linked=database.get(TelegramAccount, user.id) is not None, link=link,
        notifications=notifications, labels=LABELS, statuses=STATUSES, local_time=local_time,
    )


@profile.get("")
def telegram_profile(request: Request, database: Database, user: CurrentUser):
    return _profile(request, database, user)


@profile.post("/vincular")
def link_telegram(request: Request, _form: WriteForm, database: Database, user: CurrentUser):
    settings = request.app.state.settings
    if not configured(settings):
        raise HTTPException(503, "Telegram no está configurado.")
    link = make_link(database, user.id, bot_username(settings))
    database.commit()
    return _profile(request, database, user, link)


@profile.post("/desvincular")
def unlink_telegram(request: Request, _form: WriteForm, database: Database, user: CurrentUser):
    unlink(database, user.id)
    database.commit()
    return redirect(request, "telegram_profile", "Cuenta de Telegram desvinculada.")


def require_internal(request: Request) -> None:
    settings = request.app.state.settings
    secret = settings.internal_api_key
    if not configured(settings) or secret is None:
        raise HTTPException(503, "La integración no está configurada.")
    authorized = f"Bearer {secret.get_secret_value()}".encode()
    if not compare_digest(request.headers.get("authorization", "").encode(), authorized):
        raise HTTPException(401, "Credencial interna inválida.")


def begin_internal_write(database: Database) -> None:
    database.execute(text("BEGIN IMMEDIATE"))


InternalWrite = Annotated[None, Depends(begin_internal_write)]
internal = APIRouter(prefix="/interno/telegram", dependencies=[Depends(require_internal)], include_in_schema=False)
Identifier = Annotated[int, Field(gt=0, le=MAX_DATABASE_ID, strict=True)]


class Identity(BaseModel):
    telegram_id: Identifier
    chat_id: Identifier
    chat_type: Literal["private"]


class LinkRequest(Identity):
    token: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32}$")]


class TasksRequest(Identity):
    mode: Literal["todas", "pendientes", "bloqueables"] = "todas"


class BlockRequest(Identity):
    activity_id: Identifier
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


class DeliveryResult(BaseModel):
    id: Identifier
    claim: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    outcome: Literal["enviada", "reintento", "fallida"]
    retry_after: Annotated[int, Field(ge=0, le=604800)] = 0


def _account(database: Database, identity: Identity) -> TelegramAccount:
    account = database.scalar(select(TelegramAccount).filter_by(telegram_id=identity.telegram_id, chat_id=identity.chat_id))
    if account is None:
        raise HTTPException(403, "Vincula tu cuenta desde el perfil de TeamProof AI.")
    return account


@internal.post("/vincular")
def redeem_telegram(payload: LinkRequest, _write: InternalWrite, database: Database):
    redeem(database, payload.token, payload.telegram_id, payload.chat_id)
    database.commit()
    return {"ok": True}


@internal.post("/tareas")
def telegram_tasks(payload: TasksRequest, database: Database):
    account = _account(database, payload)
    query = (select(Activity).join(ActivityAssignment, ActivityAssignment.activity_id == Activity.id)
        .join(TeamPlan, TeamPlan.id == Activity.plan_id)
        .join(TeamMember, (TeamMember.team_id == TeamPlan.team_id) & (TeamMember.user_id == ActivityAssignment.user_id))
        .where(ActivityAssignment.user_id == account.user_id, TeamPlan.approved_at.is_not(None)))
    if payload.mode == "pendientes":
        query = query.where(Activity.status != WorkState.DONE)
    elif payload.mode == "bloqueables":
        query = query.where(Activity.status == WorkState.ACTIVE)
    activities = database.scalars(query.order_by(Activity.deadline, Activity.id).limit(21)).all()
    return {"tasks": [
        {"id": activity.id, "title": activity.title, "deadline": activity.deadline.strftime("%d/%m/%Y"),
         "status": STATE_LABELS[activity.status]} for activity in activities[:20]
    ], "more": len(activities) > 20}


@internal.post("/bloqueos")
def telegram_blocker(payload: BlockRequest, _write: InternalWrite, database: Database):
    account = _account(database, payload)
    activity = database.get(Activity, payload.activity_id)
    plan = database.get(TeamPlan, activity.plan_id) if activity else None
    if plan is None:
        raise HTTPException(404, "No se encontró la actividad.")
    user = database.get(User, account.user_id)
    access = access_activity(database, plan.team_id, activity.id, user)
    record_blocker(database, access, payload.description)
    database.commit()
    return {"ok": True}


@internal.post("/notificaciones/reclamar")
def telegram_claim(_write: InternalWrite, database: Database):
    now = utc_now()
    scan_reminders(database, now)
    output = claim(database, now)
    database.commit()
    return {"notifications": output}


@internal.post("/notificaciones/resultado")
def telegram_result(payload: DeliveryResult, _write: InternalWrite, database: Database):
    item = database.get(Notification, payload.id)
    if (item is None or item.status != "en_envio" or not item.claim_key or
            not compare_digest(item.claim_key, payload.claim)):
        raise HTTPException(409, "La entrega ya está cerrada o fue reasignada.")
    acknowledge(item, payload.outcome, utc_now(), payload.retry_after)
    database.commit()
    return {"ok": True}
