"""分镜接口测试：真实拆镜路径、失败不伪造、镜头 id 稳定、分镜持久化。

网络调用被替换为可控桩，其余（Provider 解析、JSON 解析、归一化、落库）全部走真实实现。
"""
import json
import os
import tempfile

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-storyboard-test-")

from fastapi.testclient import TestClient
from app.main import app, connect

from app import storyboards as sb
from app import story_analysis as sa

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)

MODEL_JSON = {
    "episode": "第一集",
    "shots": [
        {"scene": "高三教室 - 日", "description": "温以宁把信封塞进课桌最里层。",
         "dialogue": "旁白：那封信，我藏了十年。", "shot_size": "中景",
         "camera_move": "缓慢推进", "duration_sec": 5, "prompt": "黄昏斜阳，少女侧脸"},
        {"scene": "走廊 - 黄昏", "description": "傅景行站在走廊尽头。", "dialogue": "",
         "shot_size": "近景", "camera_move": "固定镜头", "duration_sec": 4, "prompt": "逆光剪影"},
        {"scene": "教室 - 夜", "description": "空教室里的旧铁盒。", "dialogue": "",
         "shot_size": "不存在的景别", "camera_move": "滑轨", "duration_sec": 99,
         "prompt": "铁盒特写，冷调月光"},
    ],
}


def _clear_providers() -> None:
    with connect() as con:
        con.execute("DELETE FROM provider_configs WHERE provider_id IN ('openai','minimax','custom')")
        con.execute("UPDATE providers SET enabled=0 WHERE id IN ('openai','minimax','custom')")


def _provider(base_url: str = "http://127.0.0.1:11434/v1", model: str = "qwen2.5:7b") -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO provider_configs(provider_id,base_url,default_model,updated_at) "
            "VALUES('custom',?,?,datetime('now')) ON CONFLICT(provider_id) DO UPDATE SET "
            "base_url=excluded.base_url,default_model=excluded.default_model",
            (base_url, model),
        )
        con.execute("UPDATE providers SET enabled=1 WHERE id='custom'")


def _create_project(name: str = "分镜测试项目") -> dict:
    r = client.post("/api/v1/projects", json={"name": name + "-" + os.urandom(3).hex()})
    assert r.status_code == 200, r.text
    return r.json()


def setup_function(_func):
    _clear_providers()
    sa._provider_config = lambda pid: {"name": pid, "base_url": "http://127.0.0.1:11434/v1",
                                       "default_model": "qwen2.5:7b"}
    sa._secret = lambda pid: None
    sb._secret = lambda pid: None


def teardown_function(_func):
    _clear_providers()


def test_no_provider_is_reported_not_faked():
    sa._provider_config = lambda pid: {"name": pid, "base_url": "", "default_model": ""}
    r = client.post("/api/v1/storyboards/generate", json={"script_text": "温以宁把信藏了起来。"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "no_provider"
    assert body["shots"] == []
    assert "没有发起任何模型调用" in body["message"]


def test_cloud_requires_explicit_consent():
    _provider("https://example.invalid/v1", "gpt-4o-mini")
    sa._provider_config = lambda pid: {"name": pid, "base_url": "https://example.invalid/v1",
                                       "default_model": "gpt-4o-mini"}
    sa._secret = lambda pid: "test-key"
    sb._secret = lambda pid: "test-key"
    r = client.post("/api/v1/storyboards/generate",
                    json={"script_text": "剧本正文", "execution_mode": "cloud"})
    assert r.status_code == 200
    assert r.json()["status"] == "unauthorized"


def test_generate_normalizes_shots():
    _provider()
    sb._chat_completion = lambda *a, **k: {
        "choices": [{"message": {"content": "```json\n" + json.dumps(MODEL_JSON, ensure_ascii=False) + "\n```"}}],
        "usage": {"total_tokens": 123},
    }
    r = client.post("/api/v1/storyboards/generate", json={
        "script_text": "第一集：重逢\n温以宁把信藏进课桌。\n傅景行站在走廊尽头。",
        "execution_mode": "local",
        "max_shots": 3,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    shots = body["shots"]
    assert len(shots) == 3
    # 每镜都有稳定 id，且互不重复
    assert len({s["id"] for s in shots}) == 3
    assert all(s["id"].startswith("sh-") for s in shots)
    assert [s["shot_no"] for s in shots] == [1, 2, 3]
    # 非法枚举与超范围时长被纠正，而不是原样写进分镜
    assert shots[2]["shot_size"] == "中景"
    assert shots[2]["camera_move"] == "固定镜头"
    assert shots[2]["duration_sec"] == 10


def test_generate_rejects_empty_shots():
    _provider()
    sb._chat_completion = lambda *a, **k: {
        "choices": [{"message": {"content": json.dumps({"shots": [{"scene": "", "description": "", "prompt": ""}]})}}]
    }
    r = client.post("/api/v1/storyboards/generate",
                    json={"script_text": "只有一句话的剧本", "execution_mode": "local"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "failed"
    assert "未生成任何分镜" in body["message"]


class TestBoardPersistence:
    def test_create_get_update_keeps_shot_ids(self):
        project = _create_project()
        payload = {"episodes": [{"title": "第一集", "shots": [
            {"scene": "教室", "description": "第一镜", "shot_size": "中景", "duration_sec": 4, "prompt": "a"},
            {"scene": "走廊", "description": "第二镜", "shot_size": "近景", "duration_sec": 4, "prompt": "b"},
            {"scene": "夜", "description": "第三镜", "shot_size": "特写", "duration_sec": 4, "prompt": "c"},
        ]}]}
        created = client.post("/api/v1/storyboards", json={
            "project_id": project["id"], "title": "第一集分镜", "source": "model", "payload": payload,
        })
        assert created.status_code == 200, created.text
        board = created.json()["board"]
        assert board["shot_count"] == 3
        stored = board["payload"]["episodes"][0]["shots"]
        ids = [s["id"] for s in stored]

        # 删掉第 2 镜：第 3 镜的 id 必须原样保留，资产绑定才不会错位
        remaining = [dict(s) for s in stored if s["description"] != "第二镜"]
        remaining[1]["description"] = "第三镜（改）"
        updated = client.put(f"/api/v1/storyboards/{board['id']}", json={"payload": {"episodes": [
            {"title": "第一集", "shots": remaining}]}})
        assert updated.status_code == 200, updated.text
        shots = updated.json()["board"]["payload"]["episodes"][0]["shots"]
        assert len(shots) == 2
        assert shots[1]["id"] == ids[2]
        assert shots[1]["shot_no"] == 2

        detail = client.get(f"/api/v1/storyboards/{board['id']}").json()["board"]
        assert detail["shot_count"] == 2

    def test_payload_duplicate_ids_are_repaired(self):
        project = _create_project()
        payload = {"episodes": [{"title": "第一集", "shots": [
            {"id": "sh-dupdup", "description": "第一镜", "prompt": "a"},
            {"id": "sh-dupdup", "description": "第二镜", "prompt": "b"},
        ]}]}
        r = client.post("/api/v1/storyboards", json={"project_id": project["id"], "payload": payload})
        assert r.status_code == 200, r.text
        shots = r.json()["board"]["payload"]["episodes"][0]["shots"]
        assert len({s["id"] for s in shots}) == 2

    def test_list_filters_by_project_and_delete(self):
        project = _create_project()
        payload = {"episodes": [{"title": "第一集", "shots": [{"description": "镜头", "prompt": "p"}]}]}
        board = client.post("/api/v1/storyboards", json={"project_id": project["id"], "payload": payload}).json()["board"]
        listing = client.get("/api/v1/storyboards", params={"project_id": project["id"]}).json()
        assert [b["id"] for b in listing["items"]] == [board["id"]]
        assert client.delete(f"/api/v1/storyboards/{board['id']}").status_code == 200
        assert client.get(f"/api/v1/storyboards/{board['id']}").status_code == 404

    def test_empty_payload_rejected(self):
        r = client.post("/api/v1/storyboards", json={"payload": {"episodes": [{"title": "空", "shots": []}]}})
        assert r.status_code == 400


class TestProjectBoardIntegrity:
    def test_force_delete_removes_boards(self):
        project = _create_project()
        payload = {"episodes": [{"title": "第一集", "shots": [{"description": "镜头", "prompt": "p"}]}]}
        board = client.post("/api/v1/storyboards", json={"project_id": project["id"], "payload": payload}).json()["board"]

        refs = client.get(f"/api/v1/projects/{project['id']}/references").json()
        assert any(x["table"] == "storyboard_boards" for x in refs["id_references"])
        assert client.delete(f"/api/v1/projects/{project['id']}").status_code == 409

        done = client.delete(f"/api/v1/projects/{project['id']}?force=true")
        assert done.status_code == 200, done.text
        assert client.get(f"/api/v1/storyboards/{board['id']}").status_code == 404

    def test_merge_moves_boards(self):
        target = _create_project("目标")
        source = _create_project("来源")
        payload = {"episodes": [{"title": "第一集", "shots": [{"description": "镜头", "prompt": "p"}]}]}
        board = client.post("/api/v1/storyboards", json={"project_id": source["id"], "payload": payload}).json()["board"]

        r = client.post("/api/v1/projects/merge",
                        json={"source_ids": [source["id"]], "target_id": target["id"]})
        assert r.status_code == 200, r.text
        assert any(x["table"] == "storyboard_boards" for x in r.json()["boards_moved"])
        assert client.get(f"/api/v1/storyboards/{board['id']}").json()["board"]["project_id"] == target["id"]


class TestExplicitDurationRejection:
    """人工保存不夹值：想填 12 秒就被明确拒绝，而不是悄悄变成 10 秒。"""

    def _payload(self, *durations: int) -> dict:
        return {"episodes": [{"title": "第一集", "shots": [
            {"scene": f"场景{i}", "description": f"第{i}镜", "shot_size": "中景",
             "camera_move": "固定镜头", "duration_sec": d, "prompt": f"p{i}"}
            for i, d in enumerate(durations, start=1)]}]}

    def test_create_board_rejects_out_of_range_duration(self):
        project = _create_project()
        r = client.post("/api/v1/storyboards", json={
            "project_id": project["id"], "title": "超时长", "source": "manual",
            "payload": self._payload(12)})
        assert r.status_code == 400, r.text
        detail = r.json()["detail"]
        assert "12" in detail and "2–10" in detail
        assert "不会替你改" in detail

    def test_update_board_rejects_and_keeps_old_value(self):
        project = _create_project()
        created = client.post("/api/v1/storyboards", json={
            "project_id": project["id"], "title": "改时长", "source": "manual",
            "payload": self._payload(4)}).json()["board"]
        r = client.put(f"/api/v1/storyboards/{created['id']}", json={"payload": self._payload(1)})
        assert r.status_code == 400, r.text
        assert "1 秒" in r.json()["detail"]
        again = client.get(f"/api/v1/storyboards/{created['id']}").json()["board"]
        assert again["payload"]["episodes"][0]["shots"][0]["duration_sec"] == 4

    def test_all_violations_listed_at_once(self):
        project = _create_project()
        r = client.post("/api/v1/storyboards", json={
            "project_id": project["id"], "title": "两处越界", "source": "manual",
            "payload": self._payload(1, 4, 15)})
        assert r.status_code == 400
        detail = r.json()["detail"]
        assert detail.count("超出") == 2, "两处越界要一次列全，不让用户改一镜试一次"

    def test_boundary_values_are_accepted(self):
        project = _create_project()
        r = client.post("/api/v1/storyboards", json={
            "project_id": project["id"], "title": "边界值", "source": "manual",
            "payload": self._payload(2, 10)})
        assert r.status_code == 200, r.text
        shots = r.json()["board"]["payload"]["episodes"][0]["shots"]
        assert [s["duration_sec"] for s in shots] == [2, 10]

    def test_model_output_still_clamped(self):
        # 模型给的 99 秒照旧夹到 10：那不是用户输入，拒绝只会让整次拆镜白跑
        assert sb._duration(99) == 10
        assert sb._duration("abc") == 4
