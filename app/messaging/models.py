from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base, CreatedAt
from app.planning.models import Activity


class TelegramAccount(CreatedAt, Base):
    __tablename__ = "telegram_accounts"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    telegram_id: Mapped[int] = mapped_column(unique=True)
    chat_id: Mapped[int] = mapped_column(unique=True)


class LinkToken(Base):
    __tablename__ = "telegram_link_tokens"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class Notification(CreatedAt, Base):
    __tablename__ = "telegram_notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    dedup_key: Mapped[str] = mapped_column(String(100), unique=True)
    status: Mapped[str] = mapped_column(String(14), default="pendiente", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    scheduled_at: Mapped[datetime]
    lease_until: Mapped[datetime | None]
    claim_key: Mapped[str | None] = mapped_column(String(40))
    sent_at: Mapped[datetime | None]
    activity: Mapped[Activity] = relationship()
