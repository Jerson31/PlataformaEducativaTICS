from sqlalchemy import URL, create_engine
from sqlalchemy.engine import Engine

from app.config import PROJECT_DIR, Settings


def create_sqlite_engine(settings: Settings) -> Engine:
    database_path = PROJECT_DIR / settings.sqlite_path
    return create_engine(URL.create("sqlite", database=str(database_path)))
