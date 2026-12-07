from datetime import timedelta
from hashlib import sha256
import re
from secrets import token_urlsafe

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.messaging.delivery import cancel_recipient
from app.messaging.models import LinkToken, TelegramAccount
from app.models import utc_now


def bot_username(settings: Settings) -> str:
    username = settings.telegram_bot_username.strip().lstrip("@")
    return username if re.fullmatch(r"[A-Za-z0-9_]{5,32}", username) else ""


def configured(settings: Settings) -> bool:
    return bool(bot_username(settings) and settings.telegram_bot_token and
                settings.telegram_bot_token.get_secret_value().strip() and settings.internal_api_key and
                len(settings.internal_api_key.get_secret_value().strip()) >= 32)


def digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def make_link(database: Session, user_id: int, username: str) -> str:
    if database.get(TelegramAccount, user_id) is not None:
        raise HTTPException(409, "La cuenta ya está vinculada.")
    token = token_urlsafe(24)
    database.merge(LinkToken(user_id=user_id, digest=digest(token),
                             expires_at=utc_now() + timedelta(minutes=10), used_at=None))
    return f"https://t.me/{username}?start={token}"


def redeem(database: Session, token: str, telegram_id: int, chat_id: int) -> None:
    link = database.scalar(select(LinkToken).filter_by(digest=digest(token)))
    now = utc_now()
    if link is None or link.used_at is not None or link.expires_at <= now:
        raise HTTPException(400, "El enlace es inválido, expiró o ya se utilizó. Genera otro en TeamProof AI.")
    account = database.scalar(select(TelegramAccount).where(or_(
        TelegramAccount.user_id == link.user_id, TelegramAccount.telegram_id == telegram_id,
        TelegramAccount.chat_id == chat_id,
    )))
    if account is not None:
        raise HTTPException(409, "La cuenta ya está vinculada. Desvincúlala desde la web antes de continuar.")
    database.add(TelegramAccount(user_id=link.user_id, telegram_id=telegram_id, chat_id=chat_id))
    link.used_at = now


def unlink(database: Session, user_id: int) -> None:
    account = database.get(TelegramAccount, user_id)
    if account is not None:
        database.delete(account)
    token = database.get(LinkToken, user_id)
    if token is not None:
        database.delete(token)
    cancel_recipient(database, user_id)
