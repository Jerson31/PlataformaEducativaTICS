from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app


def test_home_and_stylesheet(tmp_path):
    with TestClient(create_app(Settings(sqlite_path=tmp_path / "home.db"))) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert '<html lang="es">' in response.text
        assert "<title>TeamProof AI | Inicio</title>" in response.text
        assert 'id="alcance"' in response.text
        assert 'href="http://testserver/iniciar-sesion"' in response.text
        assert 'href="http://testserver/static/css/teamproof.css"' in response.text

        stylesheet = client.get("/static/css/teamproof.css")
        assert stylesheet.status_code == 200
        assert stylesheet.headers["content-type"].startswith("text/css")


def test_health(tmp_path):
    with TestClient(create_app(Settings(sqlite_path=tmp_path / "health.db"))) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


def test_sqlite_uses_configured_path_and_initializes_without_dropping_data(tmp_path):
    database_path = tmp_path / "teamproof.db"
    application = create_app(Settings(sqlite_path=database_path))

    assert not database_path.exists()
    with TestClient(application):
        with application.state.db_engine.connect() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
            assert connection.scalar(text("PRAGMA foreign_keys")) == 1
            assert connection.scalar(text("SELECT count(*) FROM careers")) == 2
        assert database_path.is_file()
        with application.state.db_engine.begin() as connection:
            connection.execute(text("INSERT INTO careers (name, created_at) VALUES ('Derecho', CURRENT_TIMESTAMP)"))

    with TestClient(application):
        with application.state.db_engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM careers")) == 3
