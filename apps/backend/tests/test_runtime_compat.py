"""The native release must also accept mode changes from cached older web pages."""
from fastapi.testclient import TestClient
import pytest
from app.main import app

client = TestClient(app, base_url="http://127.0.0.1:8000")


@pytest.mark.parametrize("field", ["mode", "default_execution_mode"])
@pytest.mark.parametrize("mode", ["local", "cloud", "hybrid"])
def test_current_and_cached_clients_can_save_and_reload_mode(field, mode):
    previous = client.get("/api/v1/settings/runtime").json()["mode"]
    headers = {"Origin": "https://80era.local"}
    try:
        response = client.put("/api/v1/settings/runtime", json={field: mode}, headers=headers)
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == headers["Origin"]
        assert response.json() == {"mode": mode, "default_execution_mode": mode}
        assert client.get("/api/v1/settings/runtime", headers=headers).json() == response.json()
    finally:
        client.put("/api/v1/settings/runtime", json={"mode": previous})


def test_invalid_legacy_mode_is_not_saved():
    previous = client.get("/api/v1/settings/runtime").json()
    assert client.put("/api/v1/settings/runtime", json={"default_execution_mode": "invalid"}).status_code == 400
    assert client.get("/api/v1/settings/runtime").json() == previous
