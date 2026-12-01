"""Long local inference must not time out early or fall through to a cloud provider."""
import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from app.main import app
from app import story_analysis as sa

CHAT_COMPLETION = sa._chat_completion


@pytest.mark.parametrize("url,explicit,expected", [
    ("http://127.0.0.1:1234/v1", None, 600.0),
    ("https://example.invalid/v1", None, 90.0),
    ("http://127.0.0.1:1234/v1", 15.0, 15.0),
])
def test_timeout_depends_on_local_service(url, explicit, expected):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b'{}'
    with patch.object(sa.urllib.request, "urlopen", return_value=response) as opener:
        assert CHAT_COMPLETION(url, None, "test-model", [], timeout=explicit) == {}
        assert opener.call_args.kwargs["timeout"] == expected


def test_busy_local_model_returns_busy_without_cloud_fallback(monkeypatch):
    candidates = [
        {"provider_id": "custom", "model": "local-test", "base_url": "http://127.0.0.1:1234/v1", "loopback": True},
        {"provider_id": "openai", "model": "cloud-test", "base_url": "https://example.invalid/v1", "loopback": False},
    ]
    calls = []
    def busy(base_url, *args, **kwargs):
        calls.append(base_url)
        raise urllib.error.HTTPError(base_url, 429, "busy", {}, io.BytesIO(b'{"detail":"busy"}'))
    monkeypatch.setattr(sa, "_resolve_providers", lambda mode: candidates)
    monkeypatch.setattr(sa, "_secret", lambda provider: None)
    monkeypatch.setattr(sa, "_chat_completion", busy)
    response = TestClient(app, base_url="http://127.0.0.1:8000").post(
        "/api/v1/story/analyze", json={"content": "Synthetic story for busy handling.",
        "execution_mode": "hybrid", "cloud_upload_authorized": True})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "busy"
    assert result["result"] is None
    assert result["analysis_id"]
    assert calls == [candidates[0]["base_url"]]
