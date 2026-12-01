"""V2.0 模型中心：模型注册表 CRUD + ComfyUI 工作流绑定。

设计约束（与主文档保持一致）：
- 登记 != 已接入：种子/新建模型一律 PENDING/UNVERIFIED，last_verified_at 为空。
- READY_* 状态只能由真实连接测试 probe_model() 写入，create/update 明确拒绝。
- 工作流是独立实体，模型与工作流是多对多（含默认标记），绑定后兼容既有
  model_registry.workflow_path 链路（Worker 从该列读取工作流）。
- 不回显任何密钥；云端探测只检查环境变量存在性，不发起计费请求。

本模块通过 APIRouter 挂载，避免继续撑大单文件 main.py。
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

# 与 main.py 共用同一数据目录解析；不 import main，避免循环导入与模块级 init_db 副作用。
from app import model_catalog
from app.data_paths import DATA_ROOT, DB_PATH
WORKFLOW_DIR = DATA_ROOT / "workflows"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _AutoCloseConnection(sqlite3.Connection):
    """退出 with 块时关闭连接，避免 Windows 上未释放的文件句柄锁住数据库。"""
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, factory=_AutoCloseConnection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


CATEGORIES = ("image", "video", "audio", "3d", "llm", "vision", "edit", "enhance", "image_video_audio")
RUNTIME_TYPES = ("local", "cloud", "hybrid", "api")
STATUSES = ("READY_LOCAL", "READY_API", "READY_HYBRID", "PENDING", "UNVERIFIED", "DISABLED", "ERROR")
TEST_ONLY_STATUSES = ("READY_LOCAL", "READY_API", "READY_HYBRID")


# ---------------------------------------------------------------------------
# 迁移：幂等建表 + 为既有 model_registry 补列
# ---------------------------------------------------------------------------
def migrate() -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    WORKFLOW_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS workflows(
          id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          description TEXT DEFAULT '',
          api_format TEXT NOT NULL,          -- ComfyUI API-format JSON 原文
          source TEXT DEFAULT 'imported',    -- imported / manual
          node_count INTEGER DEFAULT 0,
          missing_nodes TEXT DEFAULT '[]',   -- 最近一次 /object_info 检测缺失节点
          last_detected_at TEXT,
          last_detect_message TEXT,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS model_workflow_bindings(
          model_id TEXT NOT NULL,
          workflow_id TEXT NOT NULL,
          is_default INTEGER NOT NULL DEFAULT 0,
          bound_at TEXT NOT NULL,
          PRIMARY KEY(model_id, workflow_id),
          FOREIGN KEY(model_id) REFERENCES model_registry(id) ON DELETE CASCADE,
          FOREIGN KEY(workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_bindings_workflow ON model_workflow_bindings(workflow_id);
        """)
        # 既有库补列（CREATE TABLE IF NOT EXISTS 不会加新列）
        cols = {row["name"] for row in con.execute("PRAGMA table_info(model_registry)").fetchall()}
        for column, ddl in (
            ("family", "TEXT"),
            ("version", "TEXT"),
            ("category", "TEXT DEFAULT 'image'"),
            ("capabilities", "TEXT DEFAULT '[]'"),
            ("status", "TEXT DEFAULT 'PENDING'"),
            ("license_note", "TEXT"),
            ("documentation_url", "TEXT"),
            ("last_verified_at", "TEXT"),
            ("last_test_message", "TEXT"),
        ):
            if column not in cols:
                con.execute(f"ALTER TABLE model_registry ADD COLUMN {column} {ddl}")
        # 旧种子行的 category 为空时按 modality 回填；状态空则 PENDING（绝不写 READY）
        con.execute("UPDATE model_registry SET category=modality WHERE category IS NULL OR category=''")
        con.execute("UPDATE model_registry SET status='PENDING' WHERE status IS NULL OR status=''")
        # ALTER TABLE 加的 `category DEFAULT 'image'` 会先把老行写成「图片」，之后按 modality
        # 回填时它们已经不是空值，于是被跳过：wan22-local / ltx-fast-local / minimax-video-cloud
        # 这些明明是视频，模型中心却归在「图片」下。这里只改「视频/音频却标成图片」的行。
        con.execute("UPDATE model_registry SET category=modality "
                    "WHERE category='image' AND modality IN ('video','audio')")
        # 名字和实际权重对不上：种子写的是「Wan 2.2 14B Q4」，工作流里跑的是 TI2V-5B fp16。
        # 只在用户没改过这个默认名时替换，改过就尊重用户的命名。
        con.execute("UPDATE model_registry SET name=?, description=? "
                    "WHERE id='wan22-local' AND name='Wan 2.2 14B Q4（本地工作流）'",
                    ("Wan 2.2 TI2V-5B（本地工作流）",
                     "Wan 2.2 TI2V-5B fp16 首帧图生视频；工作流见 workflows\\i2v-wan22.workflow.json"))
        # MiniMax H3 本地文生视频：幂等补种（不覆盖用户已有改动）。状态从 PENDING 起步，
        # 只能由 /models/{id}/test 的真实连接测试推进到 READY_LOCAL。
        con.execute(
            """INSERT OR IGNORE INTO model_registry
               (id, provider_id, name, modality, execution_mode, adapter, workflow_path,
                enabled, description, family, category, capabilities, status,
                license_note, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("h3-t2v-local", "comfyui", "MiniMax H3 文生视频（本地工作流）", "video",
             "local", "comfyui",
             os.environ.get("80ERA_H3_T2V_WORKFLOW_PATH",
                            r"D:\ComfyUI\user\default\workflows\MiniMaxH3文生视频.json"),
             1, "MiniMax H3 纯文生视频：无首帧入口、自带 AAC 音频；经 h3_t2v 策略调用",
             "H3", "video", '["TEXT_TO_VIDEO"]', "PENDING",
             "开源权重按实际发布许可核验", now(), now()),
        )
        # MiniMax H3 本地图生视频：同样幂等补种。与 t2v 是两张不同工作流
        # （i2v 含 LoadImage→first_frame 真连线），都靠 /test 真实探测推进状态。
        con.execute(
            """INSERT OR IGNORE INTO model_registry
               (id, provider_id, name, modality, execution_mode, adapter, workflow_path,
                enabled, description, family, category, capabilities, status,
                license_note, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("h3-i2v-local", "comfyui", "MiniMax H3 图生视频（本地工作流）", "video",
             "local", "comfyui",
             os.environ.get("80ERA_H3_I2V_WORKFLOW_PATH",
                            r"D:\ComfyUI\user\default\workflows\MiniMaxH3图生视频.json"),
             1, "MiniMax H3 首帧图生视频：关键帧真接 first_frame、自带 AAC 音频；经 h3_i2v 策略调用",
             "H3", "video", '["IMAGE_TO_VIDEO"]', "PENDING",
             "开源权重按实际发布许可核验", now(), now()),
        )


migrate()


# ---------------------------------------------------------------------------
# 序列化 / 校验
# ---------------------------------------------------------------------------
def _model_dict(row: sqlite3.Row, con: sqlite3.Connection | None = None) -> dict[str, Any]:
    item = dict(row)
    item["enabled"] = bool(item.get("enabled"))
    try:
        item["capabilities"] = json.loads(item.get("capabilities") or "[]")
    except (ValueError, TypeError):
        item["capabilities"] = []
    own = con is None
    if own:
        con = connect()
    try:
        bindings = con.execute(
            "SELECT w.id, w.name, b.is_default FROM model_workflow_bindings b "
            "JOIN workflows w ON w.id=b.workflow_id WHERE b.model_id=? ORDER BY b.bound_at",
            (item["id"],),
        ).fetchall()
        item["workflows"] = [
            {"id": b["id"], "name": b["name"], "is_default": bool(b["is_default"])} for b in bindings
        ]
        item["workflow_count"] = len(bindings)
    finally:
        if own:
            con.close()
    return item


def _workflow_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for key in ("missing_nodes",):
        try:
            item[key] = json.loads(item.get(key) or "[]")
        except (ValueError, TypeError):
            item[key] = []
    # api_format 体积大，列表不回传原文（详情端点单独给）
    item.pop("api_format", None)
    item["node_count"] = item.get("node_count") or 0
    return item


def _validate_model(body: dict[str, Any], creating: bool) -> None:
    if creating and not str(body.get("id", "")).strip():
        raise HTTPException(400, "id is required")
    if "status" in body:
        if body["status"] not in STATUSES:
            raise HTTPException(400, f"status must be one of {', '.join(STATUSES)}")
        if body["status"] in TEST_ONLY_STATUSES:
            raise HTTPException(400, "READY_* 状态只能由真实连接测试写入，不接受直接修改")
    if "category" in body and body["category"] not in CATEGORIES:
        raise HTTPException(400, f"category must be one of {', '.join(CATEGORIES)}")
    if "execution_mode" in body and body["execution_mode"] not in RUNTIME_TYPES:
        raise HTTPException(400, f"execution_mode must be one of {', '.join(RUNTIME_TYPES)}")
    if "capabilities" in body and not isinstance(body["capabilities"], list):
        raise HTTPException(400, "capabilities must be an array of strings")


MODEL_UPDATABLE = (
    "name", "provider_id", "family", "version", "category", "modality",
    "execution_mode", "adapter", "description", "enabled", "license_note",
    "documentation_url", "capabilities",
)


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------
class ModelCreate(BaseModel):
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    provider_id: str = Field(min_length=1, max_length=120)
    modality: str = "image"
    execution_mode: str = "local"
    adapter: str = "comfyui"
    category: str = "image"
    family: str | None = None
    version: str | None = None
    description: str = ""
    capabilities: list[str] = []
    enabled: bool = True
    license_note: str | None = None
    documentation_url: str | None = None
    # 显式声明以便校验层拒绝伪造 READY_*；默认 None 表示未指定。
    status: str | None = None


class ModelUpdate(BaseModel):
    name: str | None = None
    provider_id: str | None = None
    family: str | None = None
    version: str | None = None
    category: str | None = None
    modality: str | None = None
    execution_mode: str | None = None
    adapter: str | None = None
    description: str | None = None
    enabled: bool | None = None
    capabilities: list[str] | None = None
    license_note: str | None = None
    documentation_url: str | None = None
    # 显式声明以便校验层拒绝伪造 READY_*（实测证据只能由 test 端点写入）
    status: str | None = None


class WorkflowCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    api_format: dict[str, Any]
    source: str = "imported"


class WorkflowUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    api_format: dict[str, Any] | None = None


router = APIRouter(prefix="/api/v1/model-center", tags=["model-center"])


# ---------------------------------------------------------------------------
# 离线清单对比：这一版认得哪些模型，本机登记了哪些
# ---------------------------------------------------------------------------
@router.get("/catalog")
def mc_catalog():
    """把内置清单和 model_registry 比一次，只读，不写任何状态。

    返回里 `missing` 是「清单里有、库里没有、也没有工作流顶着」的条目；
    `built_in` 是「清单里有、库里没有、但由 workflows\\ 直接驱动」的条目（不算缺）。
    这个接口故意不检查网络——清单随版本走，上游发新版这里不会自己变。
    """
    with connect() as con:
        rows = con.execute(
            "SELECT id, name, category, modality, status, enabled, version, workflow_path "
            "FROM model_registry ORDER BY id"
        ).fetchall()
    return model_catalog.compare([dict(row) for row in rows])


# ---------------------------------------------------------------------------
# 模型 CRUD
# ---------------------------------------------------------------------------
@router.get("/models")
def mc_list_models(
    category: str | None = None,
    provider_id: str | None = None,
    execution_mode: str | None = None,
    status: str | None = None,
    enabled: bool | None = None,
    search: str | None = None,
):
    clauses, args = [], []
    if category:
        clauses.append("category=?"); args.append(category)
    if provider_id:
        clauses.append("provider_id=?"); args.append(provider_id)
    if execution_mode:
        clauses.append("execution_mode=?"); args.append(execution_mode)
    if status:
        clauses.append("status=?"); args.append(status)
    if enabled is not None:
        clauses.append("enabled=?"); args.append(int(enabled))
    if search:
        clauses.append("(name LIKE ? OR id LIKE ? OR description LIKE ?)")
        args.extend([f"%{search}%"] * 3)
    sql = "SELECT * FROM model_registry"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY category, provider_id, name"
    with connect() as con:
        rows = con.execute(sql, args).fetchall()
        return {"items": [_model_dict(r, con) for r in rows]}


@router.get("/models/{model_id}")
def mc_get_model(model_id: str):
    with connect() as con:
        row = con.execute("SELECT * FROM model_registry WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise HTTPException(404, "model not found")
        return _model_dict(row, con)


@router.post("/models", status_code=201)
def mc_create_model(body: ModelCreate):
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    _validate_model(data, creating=True)
    ts = now()
    try:
        with connect() as con:
            con.execute(
                "INSERT INTO model_registry(id,provider_id,name,modality,execution_mode,adapter,"
                "workflow_path,enabled,description,category,family,version,capabilities,status,"
                "license_note,documentation_url,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (data["id"], data["provider_id"], data["name"], data["modality"],
                 data["execution_mode"], data["adapter"], None, int(data["enabled"]),
                 data["description"], data["category"], data.get("family"), data.get("version"),
                 json.dumps(data["capabilities"], ensure_ascii=False), "PENDING",
                 data.get("license_note"), data.get("documentation_url"), ts, ts),
            )
            row = con.execute("SELECT * FROM model_registry WHERE id=?", (data["id"],)).fetchone()
            return _model_dict(row, con)
    except sqlite3.IntegrityError:
        raise HTTPException(409, f"model {data['id']} already exists")


@router.put("/models/{model_id}")
def mc_update_model(model_id: str, body: ModelUpdate):
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    _validate_model(data, creating=False)
    with connect() as con:
        row = con.execute("SELECT * FROM model_registry WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise HTTPException(404, "model not found")
        sets, args = [], []
        for key in MODEL_UPDATABLE:
            if key in data:
                value = data[key]
                if key == "capabilities":
                    value = json.dumps(value, ensure_ascii=False)
                elif key == "enabled":
                    value = int(value)
                sets.append(f"{key}=?"); args.append(value)
        if sets:
            sets.append("updated_at=?"); args.append(now()); args.append(model_id)
            con.execute(f"UPDATE model_registry SET {','.join(sets)} WHERE id=?", args)
        updated = con.execute("SELECT * FROM model_registry WHERE id=?", (model_id,)).fetchone()
        return _model_dict(updated, con)


@router.post("/models/{model_id}/enabled")
def mc_set_enabled(model_id: str, body: dict[str, Any]):
    value = body.get("enabled")
    if not isinstance(value, bool):
        raise HTTPException(400, "enabled must be a boolean")
    with connect() as con:
        row = con.execute("SELECT id FROM model_registry WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise HTTPException(404, "model not found")
        status_sql = ",status='DISABLED'" if not value else ",status='PENDING'"
        con.execute(
            f"UPDATE model_registry SET enabled=?,updated_at=?{status_sql} WHERE id=?",
            (int(value), now(), model_id),
        )
        updated = con.execute("SELECT * FROM model_registry WHERE id=?", (model_id,)).fetchone()
        return _model_dict(updated, con)


@router.delete("/models/{model_id}")
def mc_delete_model(model_id: str):
    with connect() as con:
        row = con.execute("SELECT workflow_path FROM model_registry WHERE id=?", (model_id,)).fetchone()
        if not row:
            raise HTTPException(404, "model not found")
        con.execute("DELETE FROM model_workflow_bindings WHERE model_id=?", (model_id,))
        con.execute("DELETE FROM model_registry WHERE id=?", (model_id,))
    return {"deleted": model_id, "workflow_path": row["workflow_path"]}


@router.get("/stats")
def mc_stats():
    with connect() as con:
        total = con.execute("SELECT COUNT(*) FROM model_registry").fetchone()[0]
        ready = con.execute("SELECT COUNT(*) FROM model_registry WHERE status LIKE 'READY_%'").fetchone()[0]
        pending = con.execute("SELECT COUNT(*) FROM model_registry WHERE status='PENDING'").fetchone()[0]
        unverified = con.execute("SELECT COUNT(*) FROM model_registry WHERE status='UNVERIFIED'").fetchone()[0]
        workflows = con.execute("SELECT COUNT(*) FROM workflows").fetchone()[0]
        bindings = con.execute("SELECT COUNT(*) FROM model_workflow_bindings").fetchone()[0]
    return {
        "total": total, "ready": ready, "pending": pending, "unverified": unverified,
        "workflows": workflows, "bindings": bindings,
        "note": "ready 仅统计真实连接测试通过的条目；登记模型不等于已接入。",
    }


@router.get("/facets")
def mc_facets():
    with connect() as con:
        cats = [r[0] for r in con.execute("SELECT DISTINCT category FROM model_registry ORDER BY category")]
        provs = [r[0] for r in con.execute("SELECT DISTINCT provider_id FROM model_registry ORDER BY provider_id")]
        runtimes = [r[0] for r in con.execute("SELECT DISTINCT execution_mode FROM model_registry ORDER BY execution_mode")]
        statuses = [r[0] for r in con.execute("SELECT DISTINCT status FROM model_registry ORDER BY status")]
    return {"categories": cats, "providers": provs, "runtimes": runtimes, "statuses": statuses}


# ---------------------------------------------------------------------------
# ComfyUI 探测：连接测试 + 缺失节点检测（真实请求，不虚构成功）
# ---------------------------------------------------------------------------
def _comfyui_base() -> str:
    return os.environ.get("80ERA_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")


def _get_json(url: str, timeout: float = 4.0) -> tuple[bool, Any, str]:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if not (200 <= resp.status < 300):
                return False, None, f"HTTP {resp.status}"
            return True, json.loads(resp.read().decode("utf-8", "replace")), ""
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        return False, None, str(exc)[:240]


def _write_test_result(model_id: str, ok: bool, status: str, message: str) -> dict[str, Any]:
    with connect() as con:
        con.execute(
            "UPDATE model_registry SET status=?,last_verified_at=?,last_test_message=?,updated_at=? WHERE id=?",
            (status, now() if ok else None, message[:500], now(), model_id),
        )
        row = con.execute("SELECT * FROM model_registry WHERE id=?", (model_id,)).fetchone()
    return _model_dict(row)


@router.post("/models/{model_id}/test")
def mc_test_model(model_id: str):
    """真实探测：ComfyUI 走 /system_stats；云端只查环境变量存在性。

    绝不把'凭据存在'伪装成'连接成功'——云端适配器未实现时保持 PENDING。
    """
    with connect() as con:
        row = con.execute("SELECT * FROM model_registry WHERE id=?", (model_id,)).fetchone()
    if not row:
        raise HTTPException(404, "model not found")
    item = dict(row)

    if item["adapter"] == "comfyui" and item["execution_mode"] in ("local", "hybrid"):
        url = _comfyui_base() + "/system_stats"
        ok, payload, err = _get_json(url)
        if not ok:
            return _write_test_result(model_id, False, "ERROR", f"ComfyUI 不可达（{url}）：{err}")
        # 绑定了工作流的模型：额外用 /object_info 真实验证工作流节点与权重枚举，
        # 而不是只凭 /system_stats 可达就把专用模型标成 READY_LOCAL。
        workflow_path = (item.get("workflow_path") or "").strip()
        if workflow_path and Path(workflow_path).is_file():
            ok2, oi, err2 = _get_json(_comfyui_base() + "/object_info", timeout=30)
            if not ok2:
                return _write_test_result(
                    model_id, False, "ERROR", f"ComfyUI 在线但 /object_info 不可读：{err2}")
            try:
                wf = json.loads(Path(workflow_path).read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                return _write_test_result(
                    model_id, False, "ERROR", f"绑定工作流无法解析：{str(exc)[:200]}")
            nodes = ([n.get("type") for n in wf.get("nodes", [])]
                     if isinstance(wf, dict) and isinstance(wf.get("nodes"), list)
                     else [v.get("class_type") for v in wf.values()
                           if isinstance(v, dict) and v.get("class_type")])
            missing = [n for n in nodes if n and n not in oi]
            if missing:
                return _write_test_result(
                    model_id, False, "ERROR",
                    f"ComfyUI 缺少工作流节点：{', '.join(sorted(set(missing))[:5])}")
            # 权重枚举核验：加载类节点声明的模型名必须在 object_info 的枚举里
            loader_checks = {
                "UNETLoader": "unet_name", "CLIPLoader": "clip_name",
                "VAELoader": "vae_name", "LoraLoaderModelOnly": "lora_name",
            }
            missing_weights: list[str] = []
            def _scan(node: dict) -> None:
                ctype = node.get("class_type") or node.get("type") or ""
                key = loader_checks.get(ctype)
                if not key or ctype not in oi:
                    return
                inputs = node.get("inputs") or {}
                if isinstance(inputs, dict):
                    declared = inputs.get(key)
                else:  # UI 格式 widgets_values，按 object_info 参数顺序取
                    req = (oi[ctype].get("input") or {}).get("required") or {}
                    order = list(req.keys())
                    declared = inputs[order.index(key)] if key in order and len(inputs) > order.index(key) else None
                if not isinstance(declared, str) or not declared:
                    return
                spec = ((oi[ctype].get("input") or {}).get("required") or {}).get(key)
                enum = spec[0] if isinstance(spec, list) and spec and isinstance(spec[0], list) else None
                if enum and declared not in enum:
                    missing_weights.append(f"{ctype}.{key}={declared}")
            if isinstance(wf, dict) and isinstance(wf.get("nodes"), list):
                for n in wf["nodes"]:
                    _scan(n)
            else:
                for v in wf.values():
                    if isinstance(v, dict):
                        _scan(v)
            if missing_weights:
                return _write_test_result(
                    model_id, False, "ERROR",
                    "ComfyUI 缺少工作流权重：" + ", ".join(missing_weights[:5]))
            return _write_test_result(
                model_id, True, "READY_LOCAL",
                f"ComfyUI 在线且工作流节点/权重齐全（{len(nodes)} 节点）：{Path(workflow_path).name}")
        return _write_test_result(model_id, True, "READY_LOCAL", f"ComfyUI /system_stats 可达：{url}")

    env_key = {"openai": "OPENAI_API_KEY", "minimax": "MINIMAX_API_KEY"}.get(item["provider_id"])
    configured = bool(env_key and os.environ.get(env_key))
    if configured:
        # 凭据存在 != 远端连通；且当前版本云端适配器未实现，不能标 READY_API
        return _write_test_result(model_id, False, "PENDING", f"{env_key} 已配置，但云端适配器未实现/未验证；未发起计费请求")
    return _write_test_result(model_id, False, "PENDING", f"缺少云端凭据 {env_key or '(未定义环境变量)'}；未发起远端请求")


# ---------------------------------------------------------------------------
# 工作流 CRUD（独立实体）
# ---------------------------------------------------------------------------
def _workflow_nodes(api_format: dict[str, Any]) -> set[str]:
    nodes: set[str] = set()
    for value in api_format.values():
        if isinstance(value, dict) and isinstance(value.get("class_type"), str):
            nodes.add(value["class_type"])
    return nodes


@router.get("/workflows")
def mc_list_workflows():
    with connect() as con:
        rows = con.execute("SELECT * FROM workflows ORDER BY updated_at DESC").fetchall()
        return {"items": [_workflow_dict(r) for r in rows]}


@router.get("/workflows/{workflow_id}")
def mc_get_workflow(workflow_id: str):
    with connect() as con:
        row = con.execute("SELECT * FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    if not row:
        raise HTTPException(404, "workflow not found")
    item = _workflow_dict(row)
    item["api_format"] = json.loads(row["api_format"])
    return item


@router.post("/workflows", status_code=201)
def mc_create_workflow(body: WorkflowCreate):
    wid = str(uuid4_short())
    ts = now()
    api_text = json.dumps(body.api_format, ensure_ascii=False, indent=2)
    with connect() as con:
        con.execute(
            "INSERT INTO workflows(id,name,description,api_format,source,node_count,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (wid, body.name.strip(), body.description, api_text, body.source,
             len(_workflow_nodes(body.api_format)), ts, ts),
        )
        row = con.execute("SELECT * FROM workflows WHERE id=?", (wid,)).fetchone()
    return _workflow_dict(row)


@router.put("/workflows/{workflow_id}")
def mc_update_workflow(workflow_id: str, body: WorkflowUpdate):
    with connect() as con:
        row = con.execute("SELECT * FROM workflows WHERE id=?", (workflow_id,)).fetchone()
        if not row:
            raise HTTPException(404, "workflow not found")
        sets, args = [], []
        for key in ("name", "description"):
            value = getattr(body, key)
            if value is not None:
                sets.append(f"{key}=?"); args.append(value)
        if body.api_format is not None:
            sets.append("api_format=?"); args.append(json.dumps(body.api_format, ensure_ascii=False, indent=2))
            sets.append("node_count=?"); args.append(len(_workflow_nodes(body.api_format)))
            sets.append("missing_nodes='[]'"); sets.append("last_detected_at=NULL")
        if sets:
            sets.append("updated_at=?"); args.append(now()); args.append(workflow_id)
            con.execute(f"UPDATE workflows SET {','.join(sets)} WHERE id=?", args)
        updated = con.execute("SELECT * FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    return _workflow_dict(updated)


@router.delete("/workflows/{workflow_id}")
def mc_delete_workflow(workflow_id: str):
    with connect() as con:
        row = con.execute("SELECT id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
        if not row:
            raise HTTPException(404, "workflow not found")
        con.execute("DELETE FROM model_workflow_bindings WHERE workflow_id=?", (workflow_id,))
        con.execute("DELETE FROM workflows WHERE id=?", (workflow_id,))
    return {"deleted": workflow_id}


@router.post("/workflows/{workflow_id}/detect-nodes")
def mc_detect_nodes(workflow_id: str):
    """用 ComfyUI /object_info 检测工作流节点是否齐全；服务不可达时如实报错。"""
    with connect() as con:
        row = con.execute("SELECT * FROM workflows WHERE id=?", (workflow_id,)).fetchone()
    if not row:
        raise HTTPException(404, "workflow not found")
    url = _comfyui_base() + "/object_info"
    # /object_info 返回 ComfyUI 全量节点定义（体积大），6s 容易超时，放宽到 20s
    ok, payload, err = _get_json(url, timeout=20.0)
    if not ok:
        msg = f"无法检测：ComfyUI /object_info 不可达（{url}）：{err}"
        with connect() as con:
            con.execute("UPDATE workflows SET last_detect_message=?,last_detected_at=? WHERE id=?",
                        (msg[:500], now(), workflow_id))
        return {"workflow_id": workflow_id, "detected": False, "reason": msg}

    available = set(payload.keys()) if isinstance(payload, dict) else set()
    required = _workflow_nodes(json.loads(row["api_format"]))
    missing = sorted(required - available)
    msg = (f"检测完成：需要 {len(required)} 类节点，缺失 {len(missing)} 类" if not err else msg)
    with connect() as con:
        con.execute(
            "UPDATE workflows SET missing_nodes=?,last_detected_at=?,last_detect_message=?,node_count=? WHERE id=?",
            (json.dumps(missing), now(), msg, len(required), workflow_id),
        )
    return {
        "workflow_id": workflow_id, "detected": True, "endpoint": url,
        "required_nodes": sorted(required), "missing_nodes": missing,
        "available_node_count": len(available), "message": msg,
    }


# ---------------------------------------------------------------------------
# 模型 <-> 工作流绑定
# ---------------------------------------------------------------------------
@router.get("/models/{model_id}/workflows")
def mc_model_workflows(model_id: str):
    with connect() as con:
        if not con.execute("SELECT id FROM model_registry WHERE id=?", (model_id,)).fetchone():
            raise HTTPException(404, "model not found")
        rows = con.execute(
            "SELECT w.*,b.is_default,b.bound_at FROM model_workflow_bindings b "
            "JOIN workflows w ON w.id=b.workflow_id WHERE b.model_id=? ORDER BY b.bound_at",
            (model_id,),
        ).fetchall()
        return {"items": [{**_workflow_dict(r), "is_default": bool(r["is_default"]),
                           "bound_at": r["bound_at"]} for r in rows]}


def _sync_default_path(con: sqlite3.Connection, model_id: str) -> str | None:
    """把默认工作流落盘并写回 workflow_path，兼容既有 Worker 链路。"""
    row = con.execute(
        "SELECT w.api_format FROM model_workflow_bindings b JOIN workflows w ON w.id=b.workflow_id "
        "WHERE b.model_id=? AND b.is_default=1 LIMIT 1", (model_id,),
    ).fetchone()
    if not row:
        con.execute("UPDATE model_registry SET workflow_path=NULL,updated_at=? WHERE id=?", (now(), model_id))
        return None
    WORKFLOW_DIR.mkdir(parents=True, exist_ok=True)
    path = WORKFLOW_DIR / f"{model_id}.json"
    path.write_text(row["api_format"], encoding="utf-8")
    con.execute("UPDATE model_registry SET workflow_path=?,updated_at=? WHERE id=?", (str(path), now(), model_id))
    return str(path)


@router.post("/models/{model_id}/workflows/{workflow_id}")
def mc_bind_workflow(model_id: str, workflow_id: str, body: dict[str, Any] | None = None):
    make_default = bool((body or {}).get("default", True))
    with connect() as con:
        if not con.execute("SELECT id FROM model_registry WHERE id=?", (model_id,)).fetchone():
            raise HTTPException(404, "model not found")
        if not con.execute("SELECT id FROM workflows WHERE id=?", (workflow_id,)).fetchone():
            raise HTTPException(404, "workflow not found")
        if make_default:
            con.execute("UPDATE model_workflow_bindings SET is_default=0 WHERE model_id=?", (model_id,))
        con.execute(
            "INSERT INTO model_workflow_bindings(model_id,workflow_id,is_default,bound_at) VALUES(?,?,?,?) "
            "ON CONFLICT(model_id,workflow_id) DO UPDATE SET is_default=excluded.is_default",
            (model_id, workflow_id, int(make_default), now()),
        )
        path = _sync_default_path(con, model_id) if make_default else None
    return {"model_id": model_id, "workflow_id": workflow_id, "default": make_default, "workflow_path": path}


@router.delete("/models/{model_id}/workflows/{workflow_id}")
def mc_unbind_workflow(model_id: str, workflow_id: str):
    with connect() as con:
        cur = con.execute("DELETE FROM model_workflow_bindings WHERE model_id=? AND workflow_id=?",
                          (model_id, workflow_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "binding not found")
        _sync_default_path(con, model_id)
    return {"unbound": True, "model_id": model_id, "workflow_id": workflow_id}


@router.post("/models/{model_id}/workflows/{workflow_id}/default")
def mc_set_default_workflow(model_id: str, workflow_id: str):
    with connect() as con:
        if not con.execute("SELECT model_id FROM model_workflow_bindings WHERE model_id=? AND workflow_id=?",
                           (model_id, workflow_id)).fetchone():
            raise HTTPException(404, "binding not found")
        con.execute("UPDATE model_workflow_bindings SET is_default=0 WHERE model_id=?", (model_id,))
        con.execute("UPDATE model_workflow_bindings SET is_default=1 WHERE model_id=? AND workflow_id=?",
                    (model_id, workflow_id))
        path = _sync_default_path(con, model_id)
    return {"model_id": model_id, "workflow_id": workflow_id, "default": True, "workflow_path": path}


def uuid4_short() -> str:
    import uuid
    return uuid.uuid4().hex[:12]
