from datetime import date, datetime

from sqlalchemy import JSON, ForeignKey, ForeignKeyConstraint, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base, CreatedAt, ProjectCompetency, User


class InstructionSource(Base):
    __tablename__ = "instruction_sources"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    filename: Mapped[str] = mapped_column(String(180))


class TeamPlan(CreatedAt, Base):
    __tablename__ = "team_plans"
    __table_args__ = (
        Index("one_open_plan_per_team", "team_id", unique=True, sqlite_where=text("approved_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    proposal: Mapped[dict] = mapped_column(JSON)
    origin: Mapped[str] = mapped_column(String(12), default="manual")
    revision: Mapped[int] = mapped_column(default=0)
    choices: Mapped[dict] = mapped_column(JSON, default=dict)
    manual: Mapped[list] = mapped_column(JSON, default=list)
    requested_at: Mapped[datetime | None]
    request_token: Mapped[str | None] = mapped_column(String(40))
    approved_at: Mapped[datetime | None]
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[User | None] = relationship()
    activities: Mapped[list["Activity"]] = relationship(order_by="Activity.id")


class Activity(Base):
    __tablename__ = "activities"
    __table_args__ = (UniqueConstraint("plan_id", "key"), UniqueConstraint("id", "plan_id"))

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("team_plans.id"))
    key: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(150))
    description: Mapped[str]
    difficulty: Mapped[str] = mapped_column(String(5))
    hours: Mapped[float]
    priority: Mapped[str] = mapped_column(String(8))
    deadline: Mapped[date]
    expected_evidence: Mapped[str]
    status: Mapped[str] = mapped_column(String(20), default="pendiente")
    skills: Mapped[list["ActivitySkill"]] = relationship()
    criteria: Mapped[list["AcceptanceCriterion"]] = relationship(order_by="AcceptanceCriterion.id")
    assignment: Mapped["ActivityAssignment | None"] = relationship()


class ActivitySkill(Base):
    __tablename__ = "activity_skills"

    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"), primary_key=True)
    competency_id: Mapped[int] = mapped_column(ForeignKey("project_competencies.id"), primary_key=True)
    level: Mapped[int]
    essential: Mapped[bool]
    competency: Mapped[ProjectCompetency] = relationship()


class ActivityDependency(Base):
    __tablename__ = "activity_dependencies"
    __table_args__ = (
        ForeignKeyConstraint(("activity_id", "plan_id"), ("activities.id", "activities.plan_id")),
        ForeignKeyConstraint(("predecessor_id", "plan_id"), ("activities.id", "activities.plan_id")),
    )

    activity_id: Mapped[int] = mapped_column(primary_key=True)
    predecessor_id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int]


class ActivityAssignment(Base):
    __tablename__ = "activity_assignments"

    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    score: Mapped[float]
    user: Mapped[User] = relationship()


class AcceptanceCriterion(Base):
    __tablename__ = "acceptance_criteria"

    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activities.id"), index=True)
    description: Mapped[str]
