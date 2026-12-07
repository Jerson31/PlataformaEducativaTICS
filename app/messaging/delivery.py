from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.messaging.models import Notification, TelegramAccount
from app.models import TeamMember, TeamRole, utc_now
from app.planning.models import Activity, ActivityAssignment, TeamPlan
from app.work.models import WorkState

LIMA = ZoneInfo("America/Lima")
MAX_ATTEMPTS = 3
LABELS = {
    "proxima": "Vence en las próximas 24 horas", "vencida": "Actividad vencida",
    "bloqueo": "Se reportó un bloqueo", "aprobada": "Evidencia aprobada",
    "correccion": "Evidencia requiere corrección",
}
STATUSES = {"pendiente": "Pendiente", "en_envio": "En envío", "reintento": "En reintento",
            "enviada": "Enviada", "fallida": "Fallida", "cancelada": "Cancelada"}


def deadline_utc(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time.min, LIMA).astimezone(timezone.utc).replace(tzinfo=None)


def local_time(value: datetime) -> str:
    return value.replace(tzinfo=timezone.utc).astimezone(LIMA).strftime("%d/%m/%Y %H:%M")


def enqueue(
    database: Session, recipient_id: int, activity_id: int, kind: str,
    reference: int | None = None, *, scheduled_at: datetime | None = None,
) -> None:
    if database.get(TelegramAccount, recipient_id) is None:
        return
    key = f"{kind}:{activity_id}:{recipient_id}:{reference or 0}"
    database.execute(insert(Notification).values(
        recipient_id=recipient_id, activity_id=activity_id, kind=kind, dedup_key=key, scheduled_at=scheduled_at or utc_now(),
    ).on_conflict_do_nothing(index_elements=["dedup_key"]))


def scan_reminders(database: Session, now: datetime) -> None:
    next_local_day = (now.replace(tzinfo=timezone.utc).astimezone(LIMA) + timedelta(hours=24)).date()
    rows = database.execute(select(Activity, ActivityAssignment.user_id)
        .join(ActivityAssignment, ActivityAssignment.activity_id == Activity.id)
        .join(TelegramAccount, TelegramAccount.user_id == ActivityAssignment.user_id)
        .join(TeamPlan, TeamPlan.id == Activity.plan_id)
        .join(TeamMember, (TeamMember.team_id == TeamPlan.team_id) & (TeamMember.user_id == ActivityAssignment.user_id))
        .where(TeamPlan.approved_at.is_not(None), Activity.status != WorkState.DONE, Activity.deadline <= next_local_day)
    )
    for activity, recipient in rows:
        remaining = deadline_utc(activity.deadline) - now
        if remaining <= timedelta(0):
            enqueue(database, recipient, activity.id, "vencida", scheduled_at=now)
        elif remaining <= timedelta(hours=24):
            enqueue(database, recipient, activity.id, "proxima", scheduled_at=now)


def cancel_recipient(database: Session, user_id: int) -> None:
    database.execute(update(Notification).where(
        Notification.recipient_id == user_id, Notification.status.in_(("pendiente", "reintento", "en_envio")),
    ).values(status="cancelada", claim_key=None, lease_until=None))


def _deliverable(database: Session, notification: Notification, now: datetime) -> bool:
    activity = notification.activity
    plan = database.get(TeamPlan, activity.plan_id)
    member = database.scalar(select(TeamMember).filter_by(team_id=plan.team_id, user_id=notification.recipient_id))
    if member is None:
        return False
    if notification.kind == "bloqueo":
        return member.role == TeamRole.COORDINATOR
    if activity.assignment is None or activity.assignment.user_id != member.user_id:
        return False
    if notification.kind in {"proxima", "vencida"}:
        if activity.status == WorkState.DONE:
            return False
        remaining = deadline_utc(activity.deadline) - now
        return (timedelta(0) < remaining <= timedelta(hours=24) if notification.kind == "proxima"
                else remaining <= timedelta(0))
    return True


def claim(database: Session, now: datetime) -> list[dict]:
    database.execute(update(Notification).where(
        Notification.status == "en_envio", Notification.lease_until <= now, Notification.attempts >= MAX_ATTEMPTS,
    ).values(status="fallida", claim_key=None, lease_until=None))
    notifications = database.scalars(select(Notification).where(or_(
        Notification.status.in_(("pendiente", "reintento")) & (Notification.scheduled_at <= now),
        (Notification.status == "en_envio") & (Notification.lease_until <= now),
    )).order_by(Notification.scheduled_at, Notification.id).limit(10)).all()
    output = []
    for item in notifications:
        account = database.get(TelegramAccount, item.recipient_id)
        if account is None or not _deliverable(database, item, now):
            item.status = "cancelada"
            item.claim_key = item.lease_until = None
            continue
        item.status = "en_envio"
        item.attempts += 1
        item.lease_until = now + timedelta(minutes=3)
        item.claim_key = uuid4().hex
        content = f"{LABELS[item.kind]}: {item.activity.title}."
        if item.kind in {"proxima", "vencida"}:
            content += f" Fecha límite: {item.activity.deadline:%d/%m/%Y} a las 23:59 (Lima)."
        output.append({"id": item.id, "claim": item.claim_key, "chat_id": account.chat_id, "text": content})
    return output


def acknowledge(item: Notification, outcome: str, now: datetime, retry_after: int) -> None:
    item.claim_key = item.lease_until = None
    if outcome == "enviada":
        item.status, item.sent_at = "enviada", now
    elif outcome == "reintento" and item.attempts < MAX_ATTEMPTS:
        item.status = "reintento"
        item.scheduled_at = now + timedelta(seconds=max(retry_after, 10 * item.attempts))
    else:
        item.status = "fallida"
