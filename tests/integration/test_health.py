from fastapi.testclient import TestClient

from spendnudge.main import create_app


def test_health_ok_after_startup_creates_db(settings):
    with TestClient(create_app(settings)) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok"}
    assert settings.db_path.exists()


def test_health_reports_unavailable_db(settings):
    with TestClient(create_app(settings)) as client:
        settings.db_path.unlink()
        for suffix in ("-wal", "-shm"):
            settings.db_path.with_name(settings.db_path.name + suffix).unlink(missing_ok=True)
        response = client.get("/health")
    assert response.status_code == 503
