import io
import json
import urllib.error
import pytest
from fastapi.testclient import TestClient
from app.main import app, connect
from app import script_studio as studio

client = TestClient(app, base_url="http://127.0.0.1:8000")
CONTENT = {"title": "测试剧本", "genre": "情感", "logline": "甲发现一封旧信。",
           "characters": [{"name": "甲", "bio": "旧信的收件人"}],
           "episodes": [{"title": "第1集", "logline": "甲拿起旧信询问乙。",
                         "scenes": ["场次1：书房，日。甲拿起信。甲：这是谁留下的？乙停下脚步。"]}]}


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    candidate = {"provider_id": "custom", "base_url": "http://127.0.0.1:1234/v1",
                 "model": "local-test", "loopback": True}
    monkeypatch.setattr(studio, "_resolve_providers", lambda mode: [candidate])
    monkeypatch.setattr(studio, "_secret", lambda provider_id: None)
    monkeypatch.setattr(studio, "_chat_completion", lambda *args, **kwargs:
                        {"choices": [{"message": {"content": json.dumps(CONTENT, ensure_ascii=False)}}]})
    return candidate


def test_generate_returns_real_validated_draft_and_audits_success():
    response = client.post("/api/v1/story/script/generate", json={"source_text": "甲发现旧信，质问乙。"})
    assert response.status_code == 200
    result = response.json()
    assert result["source"] == "model" and result["episodes"] == CONTENT["episodes"]
    assert result["generation_id"]
    with connect() as con:
        audit = con.execute("SELECT status FROM script_generations WHERE id=?", (result["generation_id"],)).fetchone()
    assert audit["status"] == "ok"


def test_remote_requires_consent_before_any_model_call(provider, monkeypatch):
    provider.update(loopback=False, base_url="https://example.invalid/v1")
    calls = []
    monkeypatch.setattr(studio, "_chat_completion", lambda *a, **k: calls.append(a))
    response = client.post("/api/v1/story/script/generate", json={"source_text": "正文", "execution_mode": "cloud"})
    assert response.status_code == 403 and not calls


def test_bad_output_never_creates_template_or_saved_draft(monkeypatch):
    monkeypatch.setattr(studio, "_chat_completion", lambda *a, **k: {"choices": [{"message": {"content": "无法生成"}}]})
    before = client.get("/api/v1/story/script/drafts").json()
    response = client.post("/api/v1/story/script/generate", json={"source_text": "正文"})
    assert response.status_code == 502
    assert "source" not in response.json()
    assert client.get("/api/v1/story/script/drafts").json() == before


def test_busy_does_not_fallback_to_another_provider(monkeypatch, provider):
    def busy(*a, **k):
        raise urllib.error.HTTPError("http://127.0.0.1:1234/v1", 429, "busy", {}, io.BytesIO(b'{}'))
    monkeypatch.setattr(studio, "_chat_completion", busy)
    response = client.post("/api/v1/story/script/generate", json={"source_text": "正文"})
    assert response.status_code == 429 and "未创建模板" in response.json()["detail"]


def test_save_reload_update_and_review_persist():
    draft = {**CONTENT, "source": "model"}
    response = client.post("/api/v1/story/script/drafts", json={"draft": draft})
    assert response.status_code == 200
    draft_id = response.json()["id"]
    assert response.json()["reviewed"] is False
    assert client.get(f"/api/v1/story/script/drafts/{draft_id}").json()["draft"] == {**draft, "generation_id": None}
    draft["episodes"][0]["logline"] = "经过人工修改的剧情概要。"
    review = {"characters": True, "plot": True, "dialogue": True}
    response = client.put(f"/api/v1/story/script/drafts/{draft_id}", json={"draft": draft, "review_checks": review})
    assert response.json()["reviewed"] is True
    loaded = client.get(f"/api/v1/story/script/drafts/{draft_id}").json()
    assert loaded["review_checks"] == review
    assert loaded["draft"]["episodes"][0]["logline"] == draft["episodes"][0]["logline"]
    assert any(item["id"] == draft_id for item in client.get("/api/v1/story/script/drafts").json()["items"])


def test_missing_provider_is_explicit(monkeypatch):
    monkeypatch.setattr(studio, "_resolve_providers", lambda mode: [])
    assert client.post("/api/v1/story/script/generate", json={"source_text": "正文"}).status_code == 503


def test_invalid_project_cannot_receive_draft():
    response = client.post("/api/v1/story/script/drafts", json={"draft": {**CONTENT, "source": "template"}, "project_id": "missing-project"})
    assert response.status_code == 404


def test_trash_restore_keeps_content_and_blocks_stale_updates():
    payload = {"draft": {**CONTENT, "source": "model"}}
    draft_id = client.post("/api/v1/story/script/drafts", json=payload).json()["id"]
    before = client.get(f"/api/v1/story/script/drafts/{draft_id}").json()
    response = client.delete(f"/api/v1/story/script/drafts/{draft_id}")
    assert response.status_code == 200 and response.json()["trashed"]
    assert client.get(f"/api/v1/story/script/drafts/{draft_id}").status_code == 404
    assert not any(row["id"] == draft_id for row in client.get("/api/v1/story/script/drafts").json()["items"])
    assert any(row["id"] == draft_id for row in client.get("/api/v1/story/script/drafts?trashed=true").json()["items"])
    assert client.put(f"/api/v1/story/script/drafts/{draft_id}", json=payload).status_code == 404
    assert client.post(f"/api/v1/story/script/drafts/{draft_id}/restore").status_code == 200
    after = client.get(f"/api/v1/story/script/drafts/{draft_id}").json()
    assert after["draft"] == before["draft"]
    assert after["review_checks"] == before["review_checks"]


def test_delete_and_restore_are_scoped_to_project():
    project_id = client.post("/api/v1/projects", json={"name": "草稿回收站隔离测试"}).json()["id"]
    draft_id = client.post("/api/v1/story/script/drafts", json={"draft": {**CONTENT, "source": "template"}, "project_id": project_id}).json()["id"]
    url = f"/api/v1/story/script/drafts/{draft_id}"
    assert client.delete(url).status_code == 404
    assert client.delete(url + "?project_id=other-project").status_code == 404
    assert client.get(url).status_code == 200
    assert client.delete(url + f"?project_id={project_id}").status_code == 200
    assert client.post(url + "/restore?project_id=other-project").status_code == 404
    assert client.post(url + f"/restore?project_id={project_id}").status_code == 200


def test_trashing_draft_does_not_delete_storyboard():
    project_id = client.post("/api/v1/projects", json={"name": "分镜保留测试"}).json()["id"]
    draft_id = client.post("/api/v1/story/script/drafts", json={"draft": {**CONTENT, "source": "template"}, "project_id": project_id}).json()["id"]
    board = client.post("/api/v1/storyboards", json={"project_id": project_id, "title": "已生成分镜", "source": "model", "payload": {"episodes": [{"title": "第1集", "shots": [{"description": "保留画面", "prompt": "Test"}]}]}}).json()["board"]
    assert client.delete(f"/api/v1/story/script/drafts/{draft_id}?project_id={project_id}").status_code == 200
    assert client.get(f"/api/v1/storyboards/{board['id']}").status_code == 200


def test_old_database_migration_is_safe_for_parallel_startup(tmp_path, monkeypatch):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from app.main import _AutoCloseConnection
    path = tmp_path / "legacy.db"
    def database():
        return sqlite3.connect(path, factory=_AutoCloseConnection, timeout=10)
    with database() as con:
        con.execute("CREATE TABLE script_drafts(id TEXT PRIMARY KEY,project_id TEXT,title TEXT,payload TEXT,review_checks TEXT,created_at TEXT,updated_at TEXT)")
    monkeypatch.setattr(studio, "connect", database)
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(lambda _: studio.init_tables(), range(4)))
    with database() as con:
        assert [row[1] for row in con.execute("PRAGMA table_info(script_drafts)")].count("deleted_at") == 1
