"""故事结构分析接口测试：真实调用路径、无可用户 Provider、授权门槛、输出校验。

网络调用被替换为可控桩函数，其余（Provider 解析、JSON 解析、归一化、审计落库）
全部走真实实现，确保“能解析才算成功、失败不伪造结果”。
"""
import json
import os
import tempfile
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-story-analysis-test-")

from fastapi.testclient import TestClient
from app.main import app, connect

# app.main 会注册全部路由；必须先导入它，再取子模块，避免循环导入
from app import story_analysis as sa

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

MODEL_JSON = {
    "summary": "女主发现丈夫把情书藏了十年，决定当面对质。",
    "characters": [
        {"name": "林晚", "identity": "女主，图书编辑", "traits": "克制、记仇", "evidence": "她把信一封封叠好"},
        {"name": "陈默", "identity": "男主，丈夫", "traits": "回避、愧疚", "evidence": "他总说那是旧东西"},
    ],
    "relationships": [
        {"from": "林晚", "to": "陈默", "relation": "夫妻，信任正在崩塌", "evidence": "两人在书房对峙"},
    ],
    "conflicts": ["林晚要求解释，陈默始终回避。", "情书牵出十年前的另一位女性。"],
    "storylines": [{"name": "主线：对质", "description": "从发现到摊牌，卡在陈默不肯说真话。"}],
}


def _clear_providers() -> None:
    with connect() as con:
        con.execute("DELETE FROM provider_configs WHERE provider_id IN ('openai','minimax','custom')")
        con.execute("UPDATE providers SET enabled=0 WHERE id IN ('openai','minimax','custom')")


def _set_provider(provider_id: str = "custom", base_url: str = "https://example.invalid/v1",
                  model: str = "test-model", enabled: int = 1) -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO provider_configs(provider_id,base_url,default_model,updated_at) "
            "VALUES(?,?,?,datetime('now')) ON CONFLICT(provider_id) DO UPDATE SET "
            "base_url=excluded.base_url,default_model=excluded.default_model",
            (provider_id, base_url, model),
        )
        con.execute("UPDATE providers SET enabled=? WHERE id=?", (enabled, provider_id))


def _body(**overrides):
    payload = {
        "content": "第一章 情书\n林晚在旧书里翻出一叠信。陈默说那是旧东西，她没有说话。",
        "execution_mode": "cloud",
        "cloud_upload_authorized": True,
    }
    payload.update(overrides)
    return payload


def setup_function(_func):
    _clear_providers()
    sa._secret = lambda pid: ("test-key" if pid == "custom" else None)
    sa._provider_config = lambda pid: {"name": pid, "base_url": "https://example.invalid/v1",
                                       "default_model": "test-model"}


def teardown_function(_func):
    _clear_providers()


def test_no_provider_returns_honest_status():
    sa._secret = lambda pid: None
    sa._provider_config = lambda pid: {"name": pid, "base_url": "", "default_model": ""}
    r = client.post("/api/v1/story/analyze", json=_body(execution_mode="cloud"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "no_provider"
    assert body["result"] is None
    assert "Provider" in body["message"]


def test_local_mode_never_calls_remote_provider():
    _set_provider("custom", "https://example.invalid/v1")
    calls = []
    sa._chat_completion = lambda *a, **k: calls.append(a) or {}
    r = client.post("/api/v1/story/analyze", json=_body(execution_mode="local"))
    body = r.json()
    assert body["status"] == "no_provider"
    assert calls == []


def test_cloud_without_authorization_is_rejected():
    _set_provider("custom", "https://example.invalid/v1")
    calls = []
    sa._chat_completion = lambda *a, **k: calls.append(a) or {}
    r = client.post("/api/v1/story/analyze", json=_body(cloud_upload_authorized=False))
    body = r.json()
    assert body["status"] == "unauthorized"
    assert body["result"] is None
    assert calls == []


def test_successful_call_is_normalized_and_recorded():
    _set_provider("custom", "https://example.invalid/v1", "test-model")
    sa._chat_completion = lambda *a, **k: {
        "choices": [{"message": {"content": json.dumps(MODEL_JSON, ensure_ascii=False)}}],
        "usage": {"total_tokens": 1234},
    }
    r = client.post("/api/v1/story/analyze", json=_body(project_id="proj-test"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok", body
    assert body["engine"] == "custom:test-model"
    assert body["result"]["characters"][0]["name"] == "林晚"
    assert body["result"]["relationships"][0]["from"] == "林晚"
    assert body["result"]["conflicts"]
    assert body["analysis_id"]
    with connect() as con:
        row = con.execute("SELECT status,provider_id,project_id,result_json FROM story_analyses WHERE id=?",
                          (body["analysis_id"],)).fetchone()
    assert row["status"] == "ok" and row["provider_id"] == "custom"
    assert row["project_id"] == "proj-test"
    assert json.loads(row["result_json"])["summary"].startswith("女主")


def test_code_fence_json_is_still_parsed():
    _set_provider("custom", "https://example.invalid/v1")
    fenced = "```json\n" + json.dumps(MODEL_JSON, ensure_ascii=False) + "\n```"
    sa._chat_completion = lambda *a, **k: {"choices": [{"message": {"content": fenced}}]}
    body = client.post("/api/v1/story/analyze", json=_body()).json()
    assert body["status"] == "ok"
    assert len(body["result"]["characters"]) == 2


def test_non_json_output_is_failure_not_fake_result():
    _set_provider("custom", "https://example.invalid/v1")
    sa._chat_completion = lambda *a, **k: {
        "choices": [{"message": {"content": "抱歉，我无法完成这个分析。"}}]
    }
    body = client.post("/api/v1/story/analyze", json=_body()).json()
    assert body["status"] == "failed"
    assert body["result"] is None
    assert "JSON" in body["message"] or "失败" in body["message"]


def test_http_error_is_reported_with_code():
    import urllib.error

    _set_provider("custom", "https://example.invalid/v1")

    def boom(*a, **k):
        raise urllib.error.HTTPError("https://example.invalid/v1/chat/completions", 401,
                                     "Unauthorized", {}, None)

    sa._chat_completion = boom
    body = client.post("/api/v1/story/analyze", json=_body()).json()
    assert body["status"] == "failed"
    assert "401" in body["message"]


def test_missing_model_is_auto_selected_from_models_endpoint():
    _set_provider("custom", "https://example.invalid/v1", "")
    sa._provider_config = lambda pid: {"name": pid, "base_url": "https://example.invalid/v1",
                                       "default_model": ""}
    sa._cloud_model_list = lambda base, secret, timeout=12.0: ["text-embedding-3", "gpt-4o-mini"]
    sa._chat_completion = lambda *a, **k: {"choices": [{"message": {"content": json.dumps(MODEL_JSON)}}]}
    body = client.post("/api/v1/story/analyze", json=_body()).json()
    assert body["status"] == "ok"
    assert body["model"] == "gpt-4o-mini"


def test_truncation_flag_and_input_cap():
    _set_provider("custom", "https://example.invalid/v1")
    sa._chat_completion = lambda *a, **k: {"choices": [{"message": {"content": json.dumps(MODEL_JSON)}}]}
    long_text = "第一章 开端\n" + "他想起那天。" * 800
    body = client.post("/api/v1/story/analyze",
                       json=_body(content=long_text, max_chars=1200)).json()
    assert body["status"] == "ok"
    assert body["truncated"] is True
    assert body["input_chars"] == 1200
    assert body["total_chars"] == len(long_text.strip())


def test_engine_endpoint_lists_candidates():
    _set_provider("custom", "http://127.0.0.1:11434/v1", "qwen2.5:7b")
    sa._secret = lambda pid: None
    sa._provider_config = lambda pid: (
        {"name": pid, "base_url": "http://127.0.0.1:11434/v1", "default_model": "qwen2.5:7b"}
        if pid == "custom" else {"name": pid, "base_url": "", "default_model": ""}
    )
    body = client.get("/api/v1/story/engine").json()
    assert body["available"] is True
    assert body["local_available"] is True
    assert body["candidates"][0]["provider_id"] == "custom"
    assert body["candidates"][0]["loopback"] is True


def test_cloud_mode_does_not_silently_use_loopback_model():
    _set_provider("custom", "http://127.0.0.1:11434/v1", "qwen2.5:7b")
    sa._provider_config = lambda pid: {"name": pid, "base_url": "http://127.0.0.1:11434/v1",
                                       "default_model": "qwen2.5:7b"}
    sa._secret = lambda pid: None
    calls = []
    sa._chat_completion = lambda *a, **k: calls.append(a) or {}
    body = client.post("/api/v1/story/analyze", json=_body()).json()
    assert body["status"] == "no_provider"
    assert "云端模式" in body["message"]
    assert calls == []


def test_hybrid_mode_prefers_loopback_and_notes_it():
    _set_provider("custom", "http://127.0.0.1:11434/v1", "qwen2.5:7b")
    sa._provider_config = lambda pid: {"name": pid, "base_url": "http://127.0.0.1:11434/v1",
                                       "default_model": "qwen2.5:7b"}
    sa._secret = lambda pid: None
    sa._chat_completion = lambda *a, **k: {"choices": [{"message": {"content": json.dumps(MODEL_JSON)}}]}
    body = client.post("/api/v1/story/analyze",
                       json=_body(execution_mode="hybrid", cloud_upload_authorized=False)).json()
    assert body["status"] == "ok"
    assert "本机" in body["message"]
