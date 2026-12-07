from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base, CreatedAt, User
from app.planning.models import Activity


class WorkState(StrEnum):
    PENDING = "pendiente"
    ACTIVE = "en_progreso"
    BLOCKED = "bloqueado"
    REVIEW = "en_revision"
    CORRECTION = "requiere_correccion"
    DONE = "completado"


STATE_LABELS = dict(zip(WorkState, (
    "Pendiente", "En progreso", "Bloqueado", "En revisión", "Requiere corrección", "Completado",
), strict=True))


class Progress(CreatedAt, Base):
    __tablename__ = "activity_progress"

    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"), index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    description: Mapped[str]
    difficulties: Mapped[str]
    support: Mapped[str]
    author: Mapped[User] = relationship()


class Blocker(CreatedAt, Base):
    __tablename__ = "activity_blockers"
    __table_args__ = (
        Index("one_open_blocker_per_activity", "activity_id", unique=True, sqlite_where=text("resolved_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    description: Mapped[str]
    solution: Mapped[str | None]
    resolved_at: Mapped[datetime | None]
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class Evidence(CreatedAt, Base):
    __tablename__ = "activity_evidence"
    __table_args__ = (UniqueConstraint("activity_id", "version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    version: Mapped[int]
    description: Mapped[str]
    kind: Mapped[str] = mapped_column(String(8))
    content: Mapped[str]
    filename: Mapped[str | None]
    storage_key: Mapped[str | None] = mapped_column(String(32), unique=True)
    sha256: Mapped[str | None] = mapped_column(String(64))
    media_type: Mapped[str | None]
    extraction_note: Mapped[str | None]
    review_status: Mapped[str] = mapped_column(String(20), default="pendiente")
    analysis: Mapped[dict | None] = mapped_column(JSON)
    analyzed_at: Mapped[datetime | None]
    ai_error: Mapped[str | None]
    ai_attempt: Mapped[int] = mapped_column(default=0)
    ai_requested_at: Mapped[datetime | None]
    author: Mapped[User] = relationship(foreign_keys=[author_id])
    reviewer: Mapped[User | None] = relationship(foreign_keys=[reviewer_id])
    review: Mapped["HumanReview | None"] = relationship()
    activity: Mapped[Activity] = relationship()


class HumanReview(CreatedAt, Base):
    __tablename__ = "evidence_reviews"

    evidence_id: Mapped[int] = mapped_column(ForeignKey("activity_evidence.id"), primary_key=True)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decision: Mapped[str] = mapped_column(String(12))
    observation: Mapped[str]
    justification: Mapped[str]
    reviewer: Mapped[User] = relationship()


class WorkEvent(CreatedAt, Base):
    __tablename__ = "activity_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"), index=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    evidence_id: Mapped[int | None] = mapped_column(ForeignKey("activity_evidence.id"))
    kind: Mapped[str] = mapped_column(String(30))
    description: Mapped[str]
    actor: Mapped[User] = relationship()
