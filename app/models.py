from datetime import date, datetime, timezone
from enum import StrEnum

from sqlalchemy import (
    Boolean, CheckConstraint, Date, DateTime, Enum, ForeignKey, ForeignKeyConstraint,
    Index, String, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def utc_now() -> datetime:
    # SQLite no conserva la zona horaria; todas las marcas se guardan en UTC.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class CreatedAt:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class UserRole(StrEnum):
    TEACHER = "docente"
    STUDENT = "estudiante"


class TeamRole(StrEnum):
    MEMBER = "integrante"
    COORDINATOR = "coordinador"


class ProjectStatus(StrEnum):
    ACTIVE = "activo"
    CLOSED = "cerrado"


class ProjectType(StrEnum):
    ACADEMIC = "académico"
    AUTONOMOUS = "autónomo"

    @classmethod
    def for_role(cls, role: UserRole) -> "ProjectType":
        return cls.ACADEMIC if role == UserRole.TEACHER else cls.AUTONOMOUS


class Career(CreatedAt, Base):
    __tablename__ = "careers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)


class User(CreatedAt, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254, collation="NOCASE"), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(Enum(UserRole, create_constraint=True))
    career_id: Mapped[int | None] = mapped_column(ForeignKey("careers.id"))
    is_demo: Mapped[bool] = mapped_column(default=False)
    career: Mapped[Career | None] = relationship()


class Project(CreatedAt, Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("created_by_id", "course", "title"),
        CheckConstraint(
            "(project_type = 'ACADEMIC' AND teacher_id IS NOT NULL AND teacher_id = created_by_id) "
            "OR (project_type = 'AUTONOMOUS' AND teacher_id IS NULL)",
            name="project_type_teacher",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(150))
    course: Mapped[str] = mapped_column(String(120))
    career_id: Mapped[int] = mapped_column(ForeignKey("careers.id"))
    description: Mapped[str] = mapped_column(Text)
    instructions: Mapped[str] = mapped_column(Text)
    deadline: Mapped[date] = mapped_column(Date)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    project_type: Mapped[ProjectType] = mapped_column(Enum(ProjectType, create_constraint=True))
    status: Mapped[ProjectStatus] = mapped_column(Enum(ProjectStatus, create_constraint=True), default=ProjectStatus.ACTIVE)
    is_demo: Mapped[bool] = mapped_column(default=False)
    career: Mapped[Career] = relationship()
    created_by: Mapped[User] = relationship(foreign_keys=[created_by_id])
    teacher: Mapped[User | None] = relationship(foreign_keys=[teacher_id])
    teams: Mapped[list["Team"]] = relationship(back_populates="project", order_by="Team.name")
    requirements: Mapped[list["ProjectCompetency"]] = relationship(order_by="ProjectCompetency.id")


class ProjectEnrollment(CreatedAt, Base):
    __tablename__ = "project_enrollments"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    project: Mapped[Project] = relationship()
    user: Mapped[User] = relationship()


class Team(CreatedAt, Base):
    __tablename__ = "teams"
    __table_args__ = (
        UniqueConstraint("project_id", "name"),
        UniqueConstraint("id", "project_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(100, collation="NOCASE"))
    project: Mapped[Project] = relationship(back_populates="teams")
    members: Mapped[list["TeamMember"]] = relationship(back_populates="team", order_by="TeamMember.id")


class TeamMember(CreatedAt, Base):
    __tablename__ = "team_members"
    __table_args__ = (
        ForeignKeyConstraint(["team_id", "project_id"], ["teams.id", "teams.project_id"]),
        ForeignKeyConstraint(["project_id", "user_id"], ["project_enrollments.project_id", "project_enrollments.user_id"]),
        UniqueConstraint("project_id", "user_id"),
        CheckConstraint("available_hours IS NULL OR (typeof(available_hours) = 'integer' AND available_hours BETWEEN 0 AND 168)"),
        Index("one_coordinator_per_team", "team_id", unique=True, sqlite_where=text("role = 'COORDINATOR'")),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(index=True)
    project_id: Mapped[int] = mapped_column()
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[TeamRole] = mapped_column(Enum(TeamRole, create_constraint=True), default=TeamRole.MEMBER)
    available_hours: Mapped[int | None] = mapped_column()
    team: Mapped[Team] = relationship(back_populates="members")
    user: Mapped[User] = relationship()


class ProjectCompetency(CreatedAt, Base):
    __tablename__ = "project_competencies"
    __table_args__ = (UniqueConstraint("project_id", "name_key"), UniqueConstraint("id", "project_id"))

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(120))
    name_key: Mapped[str] = mapped_column(String(240))


class UserCompetency(CreatedAt, Base):
    __tablename__ = "user_competencies"
    __table_args__ = (
        ForeignKeyConstraint(["requirement_id", "project_id"], ["project_competencies.id", "project_competencies.project_id"]),
        ForeignKeyConstraint(["project_id", "user_id"], ["project_enrollments.project_id", "project_enrollments.user_id"]),
        CheckConstraint("typeof(level) = 'integer' AND level BETWEEN 0 AND 3"),
    )

    user_id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column()
    level: Mapped[int]
    interested: Mapped[bool] = mapped_column(Boolean(create_constraint=True))
    requirement: Mapped[ProjectCompetency] = relationship()
    enrollment: Mapped[ProjectEnrollment] = relationship(viewonly=True)


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    user: Mapped[User] = relationship()
