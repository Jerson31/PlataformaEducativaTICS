from app.config import Settings
from app.database import create_sqlite_engine, initialize_database


def main() -> None:
    engine = create_sqlite_engine(Settings())
    try:
        initialize_database(engine)
    finally:
        engine.dispose()
    print("Tablas y carreras iniciales listas. No se cargaron datos de demostración.")


if __name__ == "__main__":
    main()
