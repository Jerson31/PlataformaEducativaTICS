from sqlalchemy import URL, create_engine, event
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Engine

from app.config import PROJECT_DIR, Settings
from app.migrations import migrate_project_modes
from app.messaging import models as _messaging_models
from app.models import Base, Career
from app.work import models as _work_models

INITIAL_CAREERS = ("Ingeniería de Sistemas", "Administración de Empresas")


def create_sqlite_engine(settings: Settings) -> Engine:
    database_path = PROJECT_DIR / settings.sqlite_path
    engine = create_engine(URL.create("sqlite", database=str(database_path)))

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys = ON")

    return engine


def initialize_database(engine: Engine) -> None:
    migrate_project_modes(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(connection)
        connection.execute(insert(Career).values(
            [{"name": name} for name in INITIAL_CAREERS],
        ).on_conflict_do_nothing(index_elements=["name"]))
