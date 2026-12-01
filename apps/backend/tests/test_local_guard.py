from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.local_guard import LocalRequestGuard


app = FastAPI()
app.add_middleware(LocalRequestGuard)


@app.get("/probe")
def probe():
    return {"ok": True}


client = TestClient(app, base_url="http://127.0.0.1:8000")


@pytest.mark.parametrize("headers", [
    {"Host": "evil.example"}, {"Host": "user@localhost"},
    {"Host": "localhost:invalid"}, {"Origin": "null"}, {"Origin": ""},
    {"Origin": "https://evil.example"}, {"Forwarded": ""},
    {"X-Forwarded-Custom": "value"},
])
def test_untrusted_requests_rejected(headers):
    assert client.get("/probe", headers=headers).status_code == 403


@pytest.mark.parametrize("headers", [
    {}, {"Host": "[::1]:8000"}, {"Origin": "https://80era.local"},
    {"Origin": "http://127.0.0.1:5173"}, {"Origin": "http://localhost:5173"},
])
def test_local_clients_allowed(headers):
    assert client.get("/probe", headers=headers).status_code == 200
