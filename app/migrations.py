from sqlalchemy import MetaData
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.schema import CreateTable

from app.models import Career, Project, User


def migrate_project_modes(engine: Engine) -> None:
    with engine.connect() as connection:
        if not _legacy_projects(connection):
            return

        # SQLite requiere cambiar foreign_keys fuera de una transacción.
        connection.rollback()
        connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            if _legacy_projects(connection):
                _rebuild_projects(connection)
            connection.commit()
        finally:
            connection.rollback()
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")


def _legacy_projects(connection: Connection) -> bool:
    columns = {row.name for row in connection.exec_driver_sql("PRAGMA table_info(projects)")}
    return bool(columns) and "project_type" not in columns


def _rebuild_projects(connection: Connection) -> None:
    metadata = MetaData()
    Career.__table__.to_metadata(metadata)
    User.__table__.to_metadata(metadata)
    replacement = Project.__table__.to_metadata(metadata, name="projects_with_modes")
    connection.execute(CreateTable(replacement))
    connection.exec_driver_sql("""
        INSERT INTO projects_with_modes (
            id, title, course, career_id, description, instructions, deadline,
            created_by_id, teacher_id, project_type, status, is_demo, created_at
        )
        SELECT id, title, course, career_id, description, instructions, deadline,
               teacher_id, teacher_id, 'ACADEMIC', status, is_demo, created_at
        FROM projects
    """)
    connection.exec_driver_sql("DROP TABLE projects")
    connection.exec_driver_sql("ALTER TABLE projects_with_modes RENAME TO projects")
    for index in Project.__table__.indexes:
        index.create(connection)
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("No se pudo migrar proyectos sin conservar sus referencias.")
