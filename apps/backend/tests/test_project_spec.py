"""项目参数表：建项目带规格、改规格、以及三处默认值改读规格。

这里只验证契约（落库、校验、优先级），不跑真实出片。
"""
import json
import os
import tempfile
import unittest
import uuid

if not os.environ.get("80ERA_DATA_DIR"):
    os.environ["80ERA_DATA_DIR"] = tempfile.mkdtemp(prefix="80era-spec-test-")

from fastapi.testclient import TestClient
from app.main import app
from app import project_spec

client = TestClient(app, base_url="http://127.0.0.1:8000", raise_server_exceptions=False)


def _mk_project(**extra):
    name = "规格项目-" + uuid.uuid4().hex[:6]
    response = client.post("/api/v1/projects", json={"name": name, "type": "短剧", **extra})
    assert response.status_code == 200, response.text
    return response.json()


def _mk_legacy_project():
    """建表前就存在的项目：有 projects 行、没有 project_specs 行。"""
    from app.main import connect, now
    pid = "legacy-" + uuid.uuid4().hex[:8]
    name = "老项目-" + pid
    with connect() as con:
        ts = now()
        con.execute(
            "INSERT INTO projects(id,name,type,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (pid, name, "短剧", "", ts, ts),
        )
    return {"id": pid, "name": name}


class ProjectSpecTests(unittest.TestCase):
    def test_new_project_without_spec_gets_defaults(self):
        project = _mk_project()
        spec = client.get(f"/api/v1/projects/{project['id']}/spec").json()
        self.assertEqual(spec["aspect_ratio"], "9:16")
        self.assertEqual((spec["width"], spec["height"], spec["fps"]), (768, 1280, 24))
        # 新建项目即便没填规格也会落一行默认值，行为与从前一致，但从此有唯一的来源。
        self.assertTrue(spec["saved"])
        self.assertEqual(spec["banned_elements"], [])

    def test_legacy_project_without_row_falls_back(self):
        """老项目（建表前就有）没有规格行：读出来是默认值，且不为此造行。"""
        from app.main import connect
        pid = _mk_legacy_project()["id"]
        spec = client.get(f"/api/v1/projects/{pid}/spec").json()
        self.assertFalse(spec["saved"])
        self.assertEqual((spec["width"], spec["height"]), (768, 1280))
        with connect() as con:
            self.assertIsNone(con.execute(
                "SELECT 1 FROM project_specs WHERE project_id=?", (pid,)).fetchone())
        # 保存之后就成为显式规格。
        saved = client.put(f"/api/v1/projects/{pid}/spec", json={"fps": 25}).json()
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["fps"], 25)

    def test_create_project_with_spec(self):
        project = _mk_project(spec={
            "aspect_ratio": "16:9", "width": 1280, "height": 720, "fps": 30,
            "target_duration_sec": 60, "avg_shot_duration_sec": 4,
            "banned_elements": ["浓妆", "卡通大眼"],
        })
        spec = client.get(f"/api/v1/projects/{project['id']}/spec").json()
        self.assertEqual(spec["aspect_ratio"], "16:9")
        self.assertEqual((spec["width"], spec["height"], spec["fps"]), (1280, 720, 30))
        self.assertEqual(spec["target_duration_sec"], 60)
        self.assertEqual(spec["estimated_shot_count"], 15)
        self.assertEqual(spec["banned_elements"], ["浓妆", "卡通大眼"])
        self.assertTrue(spec["saved"])

    def test_invalid_orientation_rejects_whole_create(self):
        """方向不一致时不能悄悄建出一个自相矛盾的项目。"""
        name = "方向错误-" + uuid.uuid4().hex[:6]
        response = client.post("/api/v1/projects", json={
            "name": name, "type": "短剧",
            "spec": {"aspect_ratio": "9:16", "width": 1280, "height": 720},
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("方向不一致", response.json()["detail"])
        listed = client.get("/api/v1/projects").json()["items"]
        self.assertFalse([p for p in listed if p["name"] == name], "校验失败时项目不应落库")

    def test_put_spec_is_partial_update(self):
        project = _mk_project()
        first = client.put(f"/api/v1/projects/{project['id']}/spec", json={
            "aspect_ratio": "9:16", "width": 864, "height": 1536,
            "target_duration_sec": 90, "avg_shot_duration_sec": 3,
        })
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["estimated_shot_count"], 30)
        # 只改帧率：宽高与时长必须沿用，不能被默认值覆盖。
        second = client.put(f"/api/v1/projects/{project['id']}/spec", json={"fps": 25})
        self.assertEqual(second.status_code, 200, second.text)
        body = second.json()
        self.assertEqual((body["width"], body["height"], body["fps"]), (864, 1536, 25))
        self.assertEqual(body["target_duration_sec"], 90)

    def test_snap_reports_generation_size(self):
        project = _mk_project()
        body = client.put(f"/api/v1/projects/{project['id']}/spec", json={
            "aspect_ratio": "9:16", "width": 776, "height": 1304,
        }).json()
        self.assertTrue(body["snapped"])
        self.assertEqual(body["generation_size"], "768x1312")

    def test_non_multiple_of_eight_is_snapped_not_rejected(self):
        project = _mk_project()
        response = client.put(f"/api/v1/projects/{project['id']}/spec", json={
            "aspect_ratio": "9:16", "width": 780, "height": 1300,
        })
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["width"], body["height"]), (784, 1296))

    def test_banned_elements_accepts_textarea(self):
        project = _mk_project()
        body = client.put(f"/api/v1/projects/{project['id']}/spec", json={
            "banned_elements": "浓妆\n卡通大眼, 水印\n浓妆",
        }).json()
        self.assertEqual(body["banned_elements"], ["浓妆", "卡通大眼", "水印"])

    def test_spec_of_missing_project_is_404(self):
        self.assertEqual(client.get("/api/v1/projects/nope/spec").status_code, 404)
        self.assertEqual(client.put("/api/v1/projects/nope/spec", json={"fps": 25}).status_code, 404)


class SpecConsumerTests(unittest.TestCase):
    """试生产 / 批量 / 剪辑三处必须读同一份规格。"""

    def setUp(self):
        # 两个项目：一个设了 16:9，一个是建表前的老项目（无规格行 → 走全站默认）。
        self.wide = _mk_project(spec={"aspect_ratio": "16:9", "width": 1280, "height": 720, "fps": 30})
        self.plain = _mk_legacy_project()

    def test_resolve_size_prefers_request_then_project_then_default(self):
        with project_spec.connect() as con:
            from_project = project_spec.resolve_size(self.wide["id"])
            explicit = project_spec.resolve_size(self.wide["id"], 640, 640, 12)
            from_default = project_spec.resolve_size(self.plain["id"])
            no_project = project_spec.resolve_size(None)
        self.assertEqual((from_project["width"], from_project["source"]), (1280, "project"))
        self.assertEqual((explicit["width"], explicit["source"]), (640, "request"))
        self.assertEqual((from_default["width"], from_default["source"]), (768, "default"))
        self.assertEqual((no_project["height"], no_project["source"]), (1280, "default"))

    def test_trial_inherits_project_spec(self):
        response = client.post("/api/v1/trial-productions", json={
            "project_id": self.wide["id"], "template_id": "lingshan_ep01:5",
            "source_mode": "synthetic",
        })
        self.assertEqual(response.status_code, 201, response.text)
        trial = response.json()
        self.assertEqual((trial["width"], trial["height"], trial["fps"]), (1280, 720, 30))
        self.assertEqual(trial["spec"]["size_source"], "project")

    def test_trial_explicit_size_still_wins(self):
        response = client.post("/api/v1/trial-productions", json={
            "project_id": self.wide["id"], "template_id": "lingshan_ep01:5",
            "source_mode": "synthetic", "width": 640, "height": 960, "fps": 12,
        })
        self.assertEqual(response.status_code, 201, response.text)
        trial = response.json()
        self.assertEqual((trial["width"], trial["height"], trial["fps"]), (640, 960, 12))
        self.assertEqual(trial["spec"]["size_source"], "request")

    def test_full_episode_request_inherits_project_spec(self):
        """整集成片原本也自带一组 768×1280，同样必须改读项目参数表。"""
        from app import full_episode
        template = full_episode.SIX_SHOT_TEMPLATES["six_shot_30s"]
        shots = [full_episode.ShotSpec(**s) for s in template["shots"]]

        inherited = full_episode._resolve_spec(full_episode.FullEpisodeRequest(
            template_id="six_shot_30s", shots=shots, project_id=self.wide["id"]))
        self.assertEqual((inherited["width"], inherited["height"], inherited["fps"]), (1280, 720, 30))
        self.assertEqual(inherited["size_source"], "project")

        defaulted = full_episode._resolve_spec(full_episode.FullEpisodeRequest(
            template_id="six_shot_30s", shots=shots))
        self.assertEqual((defaulted["width"], defaulted["height"], defaulted["fps"]), (768, 1280, 24))
        self.assertEqual(defaulted["size_source"], "default")

        explicit = full_episode._resolve_spec(full_episode.FullEpisodeRequest(
            template_id="six_shot_30s", shots=shots, project_id=self.wide["id"],
            width=640, height=960, fps=12))
        self.assertEqual((explicit["width"], explicit["height"], explicit["fps"]), (640, 960, 12))
        self.assertEqual(explicit["size_source"], "request")

    def test_batch_sizes_per_project(self):
        response = client.post("/api/v1/batch-production/batches", json={
            "name": "跨项目尺寸", "template_id": "six_shot_30s",
            "start_episode": 1, "count": 1,
            "projects": [
                {"project_name": "宽项目", "project_id": self.wide["id"]},
                {"project_name": "默认项目", "project_id": self.plain["id"]},
            ],
            "auto_quality": False, "auto_backup": False,
        })
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()["items"]
        self.assertEqual(items[0]["size"]["width"], 1280)
        self.assertEqual(items[0]["size"]["fps"], 30)
        self.assertEqual(items[1]["size"]["width"], 768)
        self.assertEqual(items[1]["size"]["source"], "default")

        batch = client.get(f"/api/v1/batch-production/batches/{response.json()['batch_id']}").json()
        self.assertIn("sizes", batch["context"])
        self.assertEqual(batch["context"]["sizes"][self.wide["id"]]["width"], 1280)


if __name__ == "__main__":
    unittest.main()
