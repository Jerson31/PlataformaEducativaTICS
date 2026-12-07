import re
from argparse import ArgumentParser
from getpass import getpass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import Settings
from app.database import create_sqlite_engine, initialize_database
from app.models import Career, User, UserRole


def create_user(settings: Settings, name: str, email: str, role: UserRole, password: str, career_name: str | None = None) -> None:
    name = name.strip()
    email = email.strip().lower()
    if not 1 <= len(name) <= 120:
        raise ValueError("El nombre debe tener entre 1 y 120 caracteres.")
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", email):
        raise ValueError("Indica un correo electrónico válido.")
    if not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError("La contraseña debe tener entre 12 y 256 caracteres.")
    engine = create_sqlite_engine(settings)
    try:
        initialize_database(engine)
        with Session(engine) as database, database.begin():
            database.execute(text("BEGIN IMMEDIATE"))
            if database.scalar(select(User.id).filter_by(email=email)) is not None:
                raise ValueError("Ya existe una cuenta con ese correo.")
            career = database.scalar(select(Career).filter_by(name=career_name)) if career_name else None
            if career_name and career is None:
                raise ValueError("No se encontró esa carrera. Escribe el nombre tal como aparece en el sistema.")
            database.add(User(name=name, email=email, role=role, password_hash=hash_password(password), career=career))
    finally:
        engine.dispose()


def main() -> None:
    parser = ArgumentParser(description="Crea una cuenta local sin habilitar registro público.")
    parser.add_argument("--nombre", required=True)
    parser.add_argument("--correo", required=True)
    parser.add_argument("--rol", required=True, choices=[role.value for role in UserRole])
    parser.add_argument("--carrera")
    args = parser.parse_args()
    password = getpass("Contraseña: ")
    if password != getpass("Confirma la contraseña: "):
        raise SystemExit("Las contraseñas no coinciden.")
    try:
        create_user(Settings(), args.nombre, args.correo, UserRole(args.rol), password, args.carrera)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    print("Cuenta creada.")


if __name__ == "__main__":
    main()
