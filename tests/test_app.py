from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.main import create_app


def test_home_and_stylesheet():
    with TestClient(create_app()) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert '<html lang="es">' in response.text
        assert "<title>TeamProof AI | Inicio</title>" in response.text
        assert 'id="alcance"' in response.text
        assert 'href="http://testserver/static/css/teamproof.css"' in response.text

        stylesheet = client.get("/static/css/teamproof.css")
        assert stylesheet.status_code == 200
        assert stylesheet.headers["content-type"].startswith("text/css")


def test_health():
    with TestClient(create_app()) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


def test_sqlite_uses_configured_path_and_opens_on_demand(tmp_path):
    database_path = tmp_path / "teamproof.db"
    application = create_app(Settings(sqlite_path=database_path))

    with TestClient(application):
        assert not database_path.exists()
        with application.state.db_engine.connect() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
        assert database_path.is_file()
