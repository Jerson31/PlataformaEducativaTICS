import sqlite3
from contextlib import closing

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import create_sqlite_engine, initialize_database
from app.models import Project, ProjectType, TeamMember, UserCompetency
from scripts.seed_demo import seed_demo

LEGACY_PROJECTS = """
BEGIN;
CREATE TABLE projects_legacy (
    id INTEGER NOT NULL PRIMARY KEY,
    title VARCHAR(150) NOT NULL,
    course VARCHAR(120) NOT NULL,
    career_id INTEGER NOT NULL REFERENCES careers(id),
    description TEXT NOT NULL,
    instructions TEXT NOT NULL,
    deadline DATE NOT NULL,
    teacher_id INTEGER NOT NULL REFERENCES users(id),
    status VARCHAR(6) NOT NULL CHECK (status IN ('ACTIVE', 'CLOSED')),
    is_demo BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL,
    UNIQUE (teacher_id, course, title)
);
INSERT INTO projects_legacy
    SELECT id, title, course, career_id, description, instructions, deadline, teacher_id, status, is_demo, created_at
    FROM projects;
DROP TABLE projects;
ALTER TABLE projects_legacy RENAME TO projects;
CREATE INDEX ix_projects_teacher_id ON projects (teacher_id);
COMMIT;
"""


def test_migrate_legacy_projects_without_losing_dependent_data(tmp_path):
    path = tmp_path / "legacy.db"
    settings = Settings(sqlite_path=path, demo_password="Clave de pruebas aisladas")
    assert seed_demo(settings)

    with closing(sqlite3.connect(path)) as legacy:
        legacy.executescript(LEGACY_PROJECTS)
        projects_before = legacy.execute("SELECT id, title, instructions, created_at, teacher_id FROM projects ORDER BY id").fetchall()
        members_before = legacy.execute("SELECT * FROM team_members ORDER BY id").fetchall()
        statements_before = legacy.execute("SELECT * FROM user_competencies ORDER BY user_id, requirement_id").fetchall()

    engine = create_sqlite_engine(settings)
    try:
        initialize_database(engine)
        initialize_database(engine)
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            assert connection.exec_driver_sql("SELECT id, title, instructions, created_at, teacher_id FROM projects ORDER BY id").all() == projects_before
            assert connection.exec_driver_sql("SELECT * FROM team_members ORDER BY id").all() == members_before
            assert connection.exec_driver_sql("SELECT * FROM user_competencies ORDER BY user_id, requirement_id").all() == statements_before
        with Session(engine) as database:
            projects = database.scalars(select(Project)).all()
            assert len(projects) == 2
            assert all(item.project_type == ProjectType.ACADEMIC and item.created_by_id == item.teacher_id for item in projects)
            assert len(database.scalars(select(TeamMember)).all()) == 4
            assert len(database.scalars(select(UserCompetency)).all()) == 12
    finally:
        engine.dispose()
