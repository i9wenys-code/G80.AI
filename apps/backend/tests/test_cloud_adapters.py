"""云端适配器：对着本地假服务器验「真发、真拦、真报错」。

不碰任何真实账号。假服务器把每次请求记下来，测试就能区分三种状态：
**没发**（授权/限额拦住）、**发了但失败**（供应商原文要带回）、**发成功了**（记账落库）。
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-cloud-test-")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app, connect, now  # noqa: E402  必须先导入 main，workstation_bridge 反向依赖它
from app import cloud_adapters as cloud  # noqa: E402
from app import workstation_bridge  # noqa: E402

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

FAKE_KEY = "sk-test-DO-NOT-LEAK-0123456789"
WAV = b"RIFF" + b"\x00" * 36 + b"WAVEfmt " + b"\x00" * 64


class Fake(BaseHTTPRequestHandler):
    """一个按 script 逐条出招的假云端。

    `script` 是每次请求要用哪种回答；`script` 用完后回落到 `mode`。
    这样「第 1 条成功、第 2 条失败」能在同一个服务器上测出来。
    """

    mode = "ok"
    script: list = []
    seen: list = []

    def log_message(self, *args):
        pass

    def _reply(self, code, payload=b"", ctype="application/json", headers=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        Fake.seen.append({
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "body": json.loads(raw.decode("utf-8")) if raw else {},
        })
        mode = Fake.script.pop(0) if Fake.script else Fake.mode
        if mode == "ok":
            self._reply(200, WAV, "audio/mpeg")
        elif mode == "error":
            self._reply(404, b'{"error":{"message":"model gpt-4o-mini-tts not found (request id r-123)"}}')
        elif mode == "redirect":
            self._reply(302, b"", headers=[("Location", "https://evil.invalid/steal")])
        elif mode == "boom":
            self._reply(500, b"<html>upstream gateway exploded</html>", "text/html")
        elif mode == "echo_key":
            self._reply(401, ("invalid key " + (self.headers.get("Authorization") or "")).encode(),
                        "text/plain")
        elif mode == "empty":
            self._reply(200, b"", "audio/mpeg")
        elif mode == "big":
            self._reply(200, b"x" * (cloud.MAX_AUDIO_BYTES + 10), "audio/mpeg")


@pytest.fixture(scope="module")
def base_url():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d/v1" % httpd.server_address[1]
    httpd.shutdown()


@pytest.fixture
def provider(base_url, monkeypatch):
    """把自定义 Provider 指到假服务器，清掉今日额度与请求记录。"""
    state = {"base": base_url, "secret": FAKE_KEY, "model": "gpt-4o-mini-tts"}

    def configure(**changes):
        state.update(changes)
        # 只改 custom：其它 Provider 保持「真没配」，否则测不出未配置分支。
        monkeypatch.setattr(
            workstation_bridge, "_provider_config",
            lambda pid: {"name": "假接口", "base_url": state["base"], "default_model": state["model"]}
            if pid == "custom" else {"name": pid, "base_url": "", "default_model": ""})
        monkeypatch.setattr(workstation_bridge, "_secret",
                            lambda pid: state["secret"] if pid == "custom" else None)

    configure()
    with connect() as con:
        con.execute("DELETE FROM cloud_spend")
        con.execute("DELETE FROM settings WHERE key IN ('cloud_daily_calls','cloud_daily_chars')")
    Fake.seen, Fake.script, Fake.mode = [], [], "ok"
    configure.set = lambda key, value: state.__setitem__(key, value)
    return configure


# ---- 地址与授权 ------------------------------------------------------------


def test_url_policy_rejects_cleartext_and_credentials():
    for bad in ("ftp://api.example.com/v1", "http://api.example.com/v1",
                "https://user:pw@api.example.com/v1", "https://api.example.com/v1?key=abc"):
        with pytest.raises(cloud.CloudError) as err:
            cloud._check_url(bad)
        assert err.value.status == 400
    cloud._check_url("https://api.example.com/v1")
    cloud._check_url("http://127.0.0.1:9/v1")


def test_public_host_needs_authorization_and_sends_nothing():
    with pytest.raises(cloud.CloudError) as err:
        cloud.post_raw("https://api.example.com/v1/audio/speech", {"input": "x"},
                       provider_id="custom", purpose="t", authorized=False)
    assert err.value.status == 400 and "未发送" in str(err.value)


def test_loopback_does_not_need_authorization(provider):
    result = cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert result["bytes"] == len(WAV)
    assert len(Fake.seen) == 1


# ---- 成功路径 --------------------------------------------------------------


def test_success_stores_media_row_and_records_spend(provider):
    result = cloud.synthesize_speech("custom", "  你好，这里是角色声音。 ", voice="nova", model="tts-1")
    assert result["mime_type"] == "audio/wav"   # 认魔数，不信 Content-Type(audio/mpeg)
    assert result["url"].startswith("/media/vo-")
    assert result["text"] == "你好，这里是角色声音。"
    with connect() as con:
        media = con.execute("SELECT * FROM media_assets WHERE id=?", (result["media_id"],)).fetchone()
        spend = con.execute("SELECT * FROM cloud_spend WHERE status='ok'").fetchall()
    assert media["mime_type"] == "audio/wav" and media["purpose"] == "voice_generate"
    assert len(spend) == 1
    assert json.loads(spend[0]["units"])["chars"] == len("你好，这里是角色声音。")
    sent = Fake.seen[0]
    assert sent["path"] == "/v1/audio/speech"
    assert sent["authorization"] == "Bearer " + FAKE_KEY
    assert sent["body"]["input"] == "你好，这里是角色声音。"
    assert sent["body"]["voice"] == "nova" and sent["body"]["response_format"] == "mp3"


def test_speed_is_clamped_and_long_text_rejected(provider):
    cloud.synthesize_speech("custom", "测试", model="tts-1", speed=99)
    assert Fake.seen[0]["body"]["speed"] == 4.0
    for text in ("", "   "):
        with pytest.raises(cloud.CloudError) as err:
            cloud.synthesize_speech("custom", text, model="tts-1")
        assert err.value.status == 400
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "字" * (cloud.TTS_MAX_CHARS + 1), model="tts-1")
    assert err.value.status == 400 and "拆分" in str(err.value)


# ---- 失败路径：原样带回 ----------------------------------------------------


def test_provider_error_text_is_returned_verbatim(provider):
    Fake.mode = "error"
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert err.value.status == 502
    assert "model gpt-4o-mini-tts not found (request id r-123)" in str(err.value)
    assert err.value.uncertain is False  # 4xx = 对方明确拒绝，不是「结果未知」
    with connect() as con:
        row = con.execute("SELECT * FROM cloud_spend").fetchone()
    assert row["status"] == "http_404" and "r-123" in row["detail"]


def test_5xx_is_marked_uncertain(provider):
    Fake.mode = "boom"
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert err.value.status == 502 and err.value.uncertain is True
    assert "upstream gateway exploded" in str(err.value)


def test_redirect_is_not_followed(provider):
    Fake.mode = "redirect"
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert err.value.status == 502
    assert len(Fake.seen) == 1, "302 不该被跟到别处再发一次"


def test_oversized_and_empty_responses_are_rejected(provider):
    Fake.mode = "big"
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert "MB" in str(err.value)
    Fake.mode = "empty"
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert "空音频" in str(err.value)


def test_secret_never_appears_in_the_error_message(provider):
    Fake.mode = "echo_key"
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert FAKE_KEY not in str(err.value)
    assert "[redacted]" in str(err.value)
    with connect() as con:
        row = con.execute("SELECT detail FROM cloud_spend").fetchone()
    assert FAKE_KEY not in (row["detail"] or "")


# ---- 配置不全会说清缺什么 --------------------------------------------------


def test_unconfigured_provider_is_reported_honestly(provider):
    provider(base="", secret=None, model="")
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好", model="tts-1")
    assert "接口地址" in str(err.value)
    state = cloud.provider_state("custom")
    assert state["configured"] is False and state["tts"]["ready"] is False
    assert state["reason"]


def test_missing_model_name_is_not_guessed(provider):
    provider(model="")
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "你好")
    assert "模型名" in str(err.value) and Fake.seen == []


def test_minimax_is_refused_rather_than_miswired(provider):
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("minimax", "你好", model="speech-01")
    assert "不兼容" in str(err.value) and Fake.seen == []


# ---- 计费守卫 --------------------------------------------------------------


def test_daily_call_limit_blocks_before_sending(provider):
    with connect() as con:
        con.execute("INSERT INTO settings(key,value,updated_at) VALUES('cloud_daily_calls','1',?)",
                    (now(),))
    cloud.synthesize_speech("custom", "第一条", model="tts-1")
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "第二条", model="tts-1")
    assert err.value.status == 429 and "上限" in str(err.value)
    assert len(Fake.seen) == 1, "超限的那次不该发出去"


def test_daily_char_limit_blocks_before_sending(provider):
    with connect() as con:
        con.execute("INSERT INTO settings(key,value,updated_at) VALUES('cloud_daily_chars','4',?)",
                    (now(),))
    with pytest.raises(cloud.CloudError) as err:
        cloud.synthesize_speech("custom", "五个字啊啊", model="tts-1")
    assert err.value.status == 429 and Fake.seen == []


# ---- 接口层 ----------------------------------------------------------------


def test_voice_generate_requires_explicit_authorization(provider):
    r = client.post("/api/v1/voice/generate", json={
        "execution_mode": "cloud", "provider": "custom",
        "lines": [{"text": "第一句"}, {"text": "第二句"}]})
    assert r.status_code == 400
    assert "授权" in r.text and Fake.seen == []


def test_local_mode_never_leaks_to_cloud(provider):
    r = client.post("/api/v1/voice/generate", json={
        "execution_mode": "local", "provider": "custom", "lines": [{"text": "第一句"}]})
    assert r.status_code == 400 and Fake.seen == []


def test_partial_failure_reports_each_line(provider):
    Fake.script = ["ok", "error"]   # 第 1 条成功，第 2 条 404
    r = client.post("/api/v1/voice/generate", json={
        "execution_mode": "cloud", "provider": "custom", "cloud_model": "tts-1",
        "cloud_upload_authorized": True,
        "lines": [{"text": "第一句"}, {"text": "第二句"}, {"text": "第三句"}]})
    assert r.status_code == 502, r.text
    body = r.json()["detail"]
    assert body["status"] == "partial" and body["uncertain"] is False
    assert len(body["lines"]) == 1 and body["lines"][0]["text"] == "第一句"
    assert [x["text"] for x in body["not_sent"]] == ["第二句", "第三句"]
    assert len(Fake.seen) == 2, "第 3 条不该在失败后继续发"
    assert "r-123" in body["error"]


def test_full_success_returns_all_lines(provider):
    r = client.post("/api/v1/voice/generate", json={
        "execution_mode": "cloud", "provider": "custom", "cloud_model": "tts-1",
        "cloud_upload_authorized": True, "lines": [{"text": "甲"}, {"text": "乙"}]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok" and len(body["lines"]) == 2
    assert all(x["url"].startswith("/media/vo-") for x in body["lines"])


def test_voice_preview_cloud_returns_playable_media(provider):
    r = client.post("/api/v1/voice/preview", json={
        "provider": "custom", "cloud_model": "tts-1", "text": "试听一下"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok" and body["url"].startswith("/media/vo-")
    assert body["bytes"] == len(WAV)


def test_capability_endpoint_lists_three_providers(provider):
    body = client.get("/api/v1/voice/cloud-capability").json()
    assert [p["provider_id"] for p in body["providers"]] == ["openai", "custom", "minimax"]
    custom = next(p for p in body["providers"] if p["provider_id"] == "custom")
    assert custom["tts"]["ready"] is True and custom["tts"]["path"] == "/audio/speech"
    minimax = next(p for p in body["providers"] if p["provider_id"] == "minimax")
    assert minimax["tts"]["supported"] is False and minimax["tts"]["reason"]


def test_spend_endpoint_aggregates_and_states_the_limits(provider):
    cloud.synthesize_speech("custom", "记账一次", model="tts-1")
    body = client.get("/api/v1/cloud/spend").json()
    assert body["items"] and body["items"][0]["provider_id"] == "custom"
    assert body["by_kind"][0]["calls"] >= 1
    # 「今天」按服务端口径给，前端不要再拿本机日期切一遍。
    assert body["today"]["calls"] >= 1 and body["today"]["date"] == body["items"][0]["created_at"][:10]
    assert body["limits"]["daily_calls"] > 0 and body["limits"]["daily_chars"] > 0
    assert "价格不猜" in body["notice"]


def test_route_endpoint_answers_from_real_config(provider):
    with connect() as con:
        con.execute("UPDATE model_registry SET enabled=1 WHERE id='gpt-image-cloud'")
    try:
        body = client.post("/api/v1/models/route", json={
            "model_id": "gpt-image-cloud", "execution_mode": "cloud"}).json()
        # openai 在这个测试里没配地址：应当是「未配置」，不是「适配器未实现」。
        assert body["status"] == "blocked_provider_unconfigured"
        assert "未配置" in body["reason"] or "接口地址" in body["reason"]
    finally:
        with connect() as con:
            con.execute("UPDATE model_registry SET enabled=0 WHERE id='gpt-image-cloud'")
