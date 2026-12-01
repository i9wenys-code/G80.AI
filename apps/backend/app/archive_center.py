"""个人项目文件夹与素材归档规则（个人自用版主文档优先级第 1 项）。

设计约束：
- 规则即数据：目录分类、命名模板与来源白名单在本模块单一定义，通过 /rules 原样交给前端；
  前端不私自拼规则，后端不按前端传入的路径自由落盘。
- 目录即真相：数据库只保存 projects 记录；某个项目是否真的建了文件夹、归档了文件，
  一律以磁盘为准。没有落盘就绝不返回"已归档"。
- 只从 80ERA_DATA_DIR 内部复制，默认不移动、不删除源文件，避免破坏 /media 的既有 URL。
- 路径先规范化再校验 containment；绝对路径、..、越界符号链接一律拒绝。
- 归档用 SHA256 判重：同内容跳过并如实报告 duplicate，不同内容才生成递增文件名。
- 清单由真实磁盘内容生成，validate 会逐文件复查大小与 SHA256；缓存目录不进清单。
- 新增的 project_archive 目录已同步纳入 backup_center 的备份/恢复范围。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.main import DATA_ROOT, connect, now

router = APIRouter(prefix="/api/v1/archive", tags=["archive"])

RULE_VERSION = "1.0"
ARCHIVE_FORMAT = "80era-project-archive"
ARCHIVE_ROOT = DATA_ROOT / "project_archive"
MAX_SLUG_LEN = 48
MAX_LIST_FILES = 500

# 来源白名单：只允许从应用数据目录内的这些作用域复制素材。
SOURCE_SCOPES = ("media_uploads", "quicktest", "media", "audio", "workflows")

# 规则单一数据源。前端的"归档规则"面板直接渲染这份数据。
CATEGORY_RULES = [
    {"id": "00_project", "name": "项目元数据", "purpose": "project.json、ingest_index.json、archive_manifest.json、README.txt（系统写入）"},
    {"id": "01_source", "name": "原始剧本", "purpose": "小说原稿、改编剧本、分集文本"},
    {"id": "02_reference", "name": "参考资料", "purpose": "风格参考图、资料摘录、授权凭证"},
    {"id": "03_character", "name": "人物资产", "purpose": "角色定妆图、人物设定、一致性基准帧"},
    {"id": "04_storyboard", "name": "分镜与镜头", "purpose": "分镜图、镜头帧、镜头表"},
    {"id": "05_generated", "name": "生成画面", "purpose": "ComfyUI 等生成的图片与视频"},
    {"id": "06_audio", "name": "配音与音效", "purpose": "配音、音乐、音效、字幕音轨"},
    {"id": "07_edit", "name": "剪辑工程", "purpose": "时间线、剪辑工程与中间合成文件"},
    {"id": "08_review", "name": "质检与验收", "purpose": "质检报告、验收记录、修改意见"},
    {"id": "09_output", "name": "成片与发布", "purpose": "最终 MP4、发布包、封面与简介"},
    {"id": "99_cache", "name": "临时缓存", "purpose": "可安全清理；不进入归档清单与 ZIP 下载"},
]
REQUIRED_DIRS = tuple(item["id"] for item in CATEGORY_RULES)
SYSTEM_DIRS = {"00_project", "99_cache"}
CATEGORY_IDS = tuple(REQUIRED_DIRS)
INGEST_CATEGORY_IDS = tuple(x for x in CATEGORY_IDS if x not in SYSTEM_DIRS)

NAMING_RULE = "<UTC日期>_<UTC时间>_<序号>_<类型>.<扩展名>"
NAMING_EXAMPLE = "20261126_074532_01_character.png"

RULES_DOCUMENT = {
    "rule_version": RULE_VERSION,
    "archive_root": str(ARCHIVE_ROOT),
    "folder_template": "<项目名ASCII安全段>__<项目ID前8位>",
    "naming_template": NAMING_RULE,
    "naming_example": NAMING_EXAMPLE,
    "categories": CATEGORY_RULES,
    "source_scopes": list(SOURCE_SCOPES),
    "operations": [
        "来源只能是 80ERA_DATA_DIR 内的上述作用域，且必须是真实文件；绝对路径与 .. 一律拒绝。",
        "归档执行复制，不移动、不删除源文件；原 /media URL 继续有效。",
        "SHA256 与大小同时相同的文件判定为重复，跳过并在结果中标记 duplicate。",
        "内容不同但目标名已存在时追加 _2、_3 递增后缀，不覆盖既有文件。",
        "99_cache 与 .tmp/.part 文件不进入归档清单、校验与 ZIP 下载。",
        "清单只在 finalize 时按真实磁盘内容生成；validate 逐文件复查 SHA256。",
        "folder_status=ready 仅表示目录骨架与清单齐全，不代表已逐文件校验；请查看 validate 结果。",
    ],
    "note": "规则由后端 /api/v1/archive/rules 单一提供；登记不等于已归档，一切以磁盘为准。",
}

IGNORED_SUFFIXES = (".tmp", ".part", ".db-wal", ".db-shm", ".db-journal")
# 系统生成文件：它们由 ensure/finalize 写入，不是归档素材，不应被 validate 当成漏登文件。
SYSTEM_FILES = {
    "README.txt", "archive_manifest.json",
    "00_project/project.json", "00_project/ingest_index.json",
}


class EnsureRequest(BaseModel):
    project_id: str | None = None
    project_name: str | None = None


class IngestRequest(BaseModel):
    source_path: str | None = None
    media_id: str | None = None
    category: str
    kind: str | None = None
    note: str = ""
    allow_duplicate: bool = False


class IngestBatchRequest(BaseModel):
    project_id: str
    items: list[IngestRequest] = Field(default_factory=list, max_length=100)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", value or "").strip("-").upper()
    return cleaned[:MAX_SLUG_LEN].rstrip("-") or "PROJECT"


def _folder_name(name: str, project_id: str) -> str:
    """项目名做 ASCII 安全化，再用 ID 前缀保证唯一，杜绝同名与路径穿越。"""
    return f"{_slug(name)}__{project_id[:8]}"


def _project(project_id: str) -> dict[str, Any]:
    with connect() as con:
        row = con.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在；请先在项目管理中创建项目")
    return dict(row)


def _project_by_name(name: str) -> dict[str, Any]:
    with connect() as con:
        row = con.execute("SELECT * FROM projects WHERE name=? ORDER BY updated_at DESC LIMIT 1", (name,)).fetchone()
    if not row:
        raise HTTPException(404, "同名项目不存在；请先在项目管理中创建项目")
    return dict(row)


def _resolve_project(body: EnsureRequest) -> dict[str, Any]:
    if body.project_id:
        return _project(body.project_id)
    if body.project_name:
        return _project_by_name(body.project_name.strip())
    raise HTTPException(400, "必须提供 project_id 或 project_name")


def _folder_path(project_id: str, name: str) -> Path:
    candidate = ARCHIVE_ROOT / _folder_name(name, project_id)
    if not candidate.resolve().is_relative_to(ARCHIVE_ROOT.resolve()):
        raise HTTPException(400, "项目归档目录越界")
    return candidate


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _ignored(path: Path) -> bool:
    return path.name.endswith(IGNORED_SUFFIXES) or "99_cache" in path.parts


def _source_path(body: IngestRequest) -> tuple[Path, str]:
    """解析并校验来源，返回 (绝对路径, DATA_ROOT 相对路径)。"""
    if bool(body.source_path) == bool(body.media_id):
        raise HTTPException(400, "source_path 与 media_id 必须且只能提供一个")
    if body.media_id:
        with connect() as con:
            row = con.execute("SELECT stored_name FROM media_assets WHERE id=?", (body.media_id,)).fetchone()
        if not row:
            raise HTTPException(404, "素材 ID 不存在")
        stored = str(row["stored_name"])
        if not stored or Path(stored).name != stored or ".." in stored:
            raise HTTPException(400, "素材存储名非法，已拒绝复制")
        rel = f"media_uploads/{stored}"
    else:
        raw = str(body.source_path or "").replace("\\", "/").strip()
        if not raw or Path(raw).is_absolute() or raw.startswith("/") or ".." in Path(raw).parts:
            raise HTTPException(400, "来源必须是数据目录内的相对路径，且不能包含 ..")
        rel = Path(raw).as_posix().lstrip("./")
    parts = Path(rel).parts
    if not parts or parts[0] not in SOURCE_SCOPES:
        raise HTTPException(400, f"来源必须位于 {', '.join(SOURCE_SCOPES)} 之一")
    root = DATA_ROOT.resolve()
    candidate = (DATA_ROOT / rel).resolve()
    if not candidate.is_relative_to(root):
        raise HTTPException(400, "来源路径越出数据目录")
    if not candidate.is_file():
        raise HTTPException(404, "来源文件不存在或不是普通文件")
    return candidate, candidate.relative_to(root).as_posix()


def _index_path(folder: Path) -> Path:
    return folder / "00_project" / "ingest_index.json"


def _load_index(folder: Path) -> dict[str, Any]:
    data = _json(_index_path(folder))
    return data if isinstance(data, dict) else {}


def _save_index(folder: Path, index: dict[str, Any]) -> None:
    _write_atomic(_index_path(folder), json.dumps(index, ensure_ascii=False, indent=2))


def _target_name(folder: Path, category: str, kind: str, suffix: str, stamp: str) -> str:
    base = f"{stamp}_{kind}"
    existing = {p.name for p in (folder / category).iterdir() if p.is_file()} if (folder / category).is_dir() else set()
    candidate = f"{base}{suffix}"
    if candidate not in existing:
        return candidate
    seq = 2
    while f"{base}_{seq}{suffix}" in existing:
        seq += 1
    return f"{base}_{seq}{suffix}"


def _file_stats(path: Path) -> tuple[int, str]:
    return path.stat().st_size, _sha256(path)


def _validate_folder(folder: Path) -> dict[str, Any]:
    """按磁盘真实状态检查目录骨架与清单，不做任何写操作。"""
    problems: list[str] = []
    warnings: list[str] = []
    for category in REQUIRED_DIRS:
        target = folder / category
        if not target.is_dir():
            problems.append(f"缺少目录：{category}")
    manifest_path = folder / "archive_manifest.json"
    manifest = _json(manifest_path)
    if not isinstance(manifest, dict):
        problems.append("缺少或损坏：archive_manifest.json；请先生成归档清单")
        return {"ok": False, "problems": problems, "warnings": warnings,
                "checked_files": 0, "manifest_path": str(manifest_path)}
    if manifest.get("format") != ARCHIVE_FORMAT:
        problems.append("归档清单格式不匹配")
    checked = 0
    for item in manifest.get("files", []):
        if not isinstance(item, dict):
            problems.append("归档清单包含无效条目")
            continue
        rel = str(item.get("path", ""))
        target = folder / rel
        if not rel or not target.is_file() or not target.resolve().is_relative_to(folder.resolve()):
            problems.append(f"清单文件缺失或越界：{rel}")
            continue
        size, digest = _file_stats(target)
        if size != item.get("size_bytes") or digest != item.get("sha256"):
            problems.append(f"清单哈希不一致：{rel}")
        checked += 1
    if manifest.get("file_count") != checked:
        warnings.append(f"清单声明 {manifest.get('file_count')} 个文件，实际校验 {checked} 个")
    for path in folder.rglob("*"):
        if not path.is_file() or _ignored(path):
            continue
        rel = path.relative_to(folder).as_posix()
        if rel in SYSTEM_FILES:
            continue
        if rel not in {str(x.get("path")) for x in manifest.get("files", []) if isinstance(x, dict)}:
            warnings.append(f"磁盘文件未进入清单：{rel}")
    return {"ok": not problems, "problems": problems, "warnings": warnings,
            "checked_files": checked, "manifest_path": str(manifest_path)}


def _folder_report(folder: Path) -> dict[str, Any]:
    """磁盘统计：只算受管文件，缓存与临时文件不计。"""
    files = 0
    size = 0
    if folder.is_dir():
        for path in folder.rglob("*"):
            if path.is_file() and not _ignored(path):
                files += 1
                size += path.stat().st_size
    missing = [c for c in REQUIRED_DIRS if not (folder / c).is_dir()]
    has_manifest = (folder / "archive_manifest.json").is_file()
    if not folder.is_dir():
        status = "missing"
    elif missing or not has_manifest:
        status = "partial"
    else:
        status = "ready"
    return {
        "folder": folder.name, "path": str(folder), "exists": folder.is_dir(),
        "status": status, "folder_status": status, "missing_dirs": missing,
        "file_count": files, "size_bytes": size, "has_manifest": has_manifest,
        "note": "ready 仅表示目录骨架与清单齐全；哈希校验请用 validate",
    }


def _ensure_folder(project: dict[str, Any]) -> Path:
    folder = _folder_path(project["id"], project["name"])
    folder.mkdir(parents=True, exist_ok=True)
    for category in REQUIRED_DIRS:
        (folder / category).mkdir(parents=True, exist_ok=True)
    meta_path = folder / "00_project" / "project.json"
    if not meta_path.exists():
        meta = {
            "project_id": project["id"], "project_name": project["name"],
            "project_type": project.get("type"), "created_at": project.get("created_at"),
            "archive_rule_version": RULE_VERSION, "archived_at": now(),
        }
        _write_atomic(meta_path, json.dumps(meta, ensure_ascii=False, indent=2))
    return folder


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@router.get("/rules")
def get_rules():
    return RULES_DOCUMENT


@router.get("/projects")
def list_archive_projects():
    """项目列表以数据库项目为主，同时展示磁盘上的孤儿归档目录。"""
    with connect() as con:
        rows = [dict(x) for x in con.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()]
    items = []
    seen: set[str] = set()
    for row in rows:
        folder = _folder_path(row["id"], row["name"])
        seen.add(folder.name)
        items.append({"project_id": row["id"], "project_name": row["name"],
                      "project_status": row.get("status"), **_folder_report(folder)})
    if ARCHIVE_ROOT.is_dir():
        for folder in sorted(ARCHIVE_ROOT.iterdir()):
            if not folder.is_dir() or folder.name.startswith("_") or folder.name in seen:
                continue
            meta = _json(folder / "00_project" / "project.json") or {}
            items.append({"project_id": meta.get("project_id"), "project_name": meta.get("project_name") or folder.name,
                          "status": "orphan", **_folder_report(folder)})
    return {"items": items, "rule_version": RULE_VERSION, "archive_root": str(ARCHIVE_ROOT),
            "note": "一切以磁盘为准；status=ready 不代表已通过哈希校验"}


@router.post("/projects/ensure")
def ensure_project_folder(body: EnsureRequest):
    project = _resolve_project(body)
    folder = _ensure_folder(project)
    return {"status": "ready", "project_id": project["id"], **_folder_report(folder)}


@router.get("/sources")
def list_sources(scope: str | None = None, limit: int = MAX_LIST_FILES):
    if scope is not None and scope not in SOURCE_SCOPES:
        raise HTTPException(400, f"scope 必须是 {', '.join(SOURCE_SCOPES)} 之一")
    limit = max(1, min(MAX_LIST_FILES, limit))
    with connect() as con:
        id_by_stored = {row["stored_name"]: row["id"] for row in con.execute("SELECT id, stored_name FROM media_assets")}
    scopes = scope and [scope] or list(SOURCE_SCOPES)
    files: list[dict[str, Any]] = []
    for name in scopes:
        base = DATA_ROOT / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or _ignored(path):
                continue
            rel = path.relative_to(DATA_ROOT).as_posix()
            stat = path.stat()
            files.append({"scope": name, "path": rel, "size_bytes": stat.st_size,
                          "media_id": id_by_stored.get(path.name) if name == "media_uploads" else None,
                          "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()})
    return {"files": files[:limit], "total": len(files), "limit": limit,
            "scopes": list(SOURCE_SCOPES), "note": "仅列出应用数据目录内的真实文件；选择后由后端复制到项目归档目录"}


@router.get("/projects/tree")
def project_tree(project_id: str, with_hash: bool = False):
    with connect() as con:
        row = con.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在")
    folder = _folder_path(project_id, row["name"])
    if not folder.is_dir():
        raise HTTPException(404, "该项目尚未创建归档目录；请先 ensure")
    index = _load_index(folder)
    categories = []
    for category in REQUIRED_DIRS:
        base = folder / category
        entries: list[dict[str, Any]] = []
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if not path.is_file() or _ignored(path):
                    continue
                rel = path.relative_to(folder).as_posix()
                info: dict[str, Any] = {"path": rel, "name": path.name,
                                        "size_bytes": path.stat().st_size,
                                        "source": (index.get(rel) or {}).get("source"),
                                        "archived_at": (index.get(rel) or {}).get("archived_at")}
                if with_hash:
                    info["sha256"] = _sha256(path)
                entries.append(info)
        categories.append({"id": category, "purpose": next((c["purpose"] for c in CATEGORY_RULES if c["id"] == category), ""),
                           "files": entries})
    return {"project_id": project_id, "folder": folder.name, "categories": categories,
            "file_count": sum(len(c["files"]) for c in categories)}


@router.post("/projects/ingest")
def ingest_asset(body: IngestRequest, project_id: str):
    return _ingest_one(project_id, body)


@router.post("/projects/ingest-batch")
def ingest_batch(body: IngestBatchRequest):
    results = []
    for item in body.items:
        try:
            results.append({"status": "ok", "source": item.source_path or item.media_id,
                            **_ingest_one(body.project_id, item)})
        except HTTPException as exc:
            results.append({"status": "failed", "source": item.source_path or item.media_id,
                            "error": str(exc.detail)})
    return {"results": results, "succeeded": sum(x["status"] != "failed" for x in results),
            "failed": sum(x["status"] == "failed" for x in results)}


def _ingest_one(project_id: str, body: IngestRequest) -> dict[str, Any]:
    project = _project(project_id)
    if body.category not in INGEST_CATEGORY_IDS:
        raise HTTPException(400, f"归档分类必须是 {', '.join(INGEST_CATEGORY_IDS)} 之一")
    source, rel_source = _source_path(body)
    folder = _ensure_folder(project)
    size, digest = _file_stats(source)
    target_dir = folder / body.category

    # 同内容判重：真实比对磁盘上已有文件的大小与 SHA256。
    if not body.allow_duplicate:
        for existing in target_dir.iterdir():
            if not existing.is_file() or _ignored(existing) or existing.stat().st_size != size:
                continue
            if _sha256(existing) == digest:
                return {"status": "duplicate", "path": existing.relative_to(folder).as_posix(),
                        "size_bytes": size, "sha256": digest, "source": rel_source,
                        "note": "同内容文件已存在，未创建新副本"}

    suffix_raw = source.suffix.lower()
    suffix = re.sub(r"[^a-z0-9.]", "", suffix_raw)[:12] or ".bin"
    kind = _slug(body.kind or body.category)
    name = _target_name(folder, body.category, kind, suffix, _stamp())
    target = target_dir / name
    tmp = target.with_name(target.name + ".tmp")
    try:
        shutil.copy2(source, tmp)
        if _file_stats(tmp) != (size, digest):
            raise RuntimeError("复制后校验失败，源文件未被改动")
        tmp.replace(target)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)

    rel_target = target.relative_to(folder).as_posix()
    index = _load_index(folder)
    index[rel_target] = {"source": rel_source, "source_sha256": digest, "size_bytes": size,
                         "archived_at": now(), "note": body.note}
    _save_index(folder, index)
    return {"status": "archived", "path": rel_target, "size_bytes": size,
            "sha256": digest, "source": rel_source, "category": body.category,
            "note": "源文件保留在原位置；此条目已写入 ingest_index.json"}


@router.post("/projects/finalize")
def finalize_archive(project_id: str):
    with connect() as con:
        row = con.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在")
    folder = _ensure_folder({"id": project_id, "name": row["name"]})
    index = _load_index(folder)
    files: list[dict[str, Any]] = []
    total = 0
    for category in REQUIRED_DIRS:
        if category in SYSTEM_DIRS:
            continue
        base = folder / category
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or _ignored(path):
                continue
            size, digest = _file_stats(path)
            rel = path.relative_to(folder).as_posix()
            meta = index.get(rel) or {}
            files.append({"path": rel, "category": category, "size_bytes": size,
                          "sha256": digest, "source": meta.get("source"),
                          "archived_at": meta.get("archived_at")})
            total += size
    manifest = {
        "format": ARCHIVE_FORMAT, "version": 1, "rule_version": RULE_VERSION,
        "project_id": project_id, "folder": folder.name, "generated_at": now(),
        "file_count": len(files), "size_bytes": total, "files": files,
        "note": "由磁盘真实内容生成；99_cache 与临时文件不计入",
    }
    manifest_path = folder / "archive_manifest.json"
    _write_atomic(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))
    lines = [
        f"# 80era 项目归档：{row['name']}",
        "",
        f"规则版本：{RULE_VERSION}　生成时间：{manifest['generated_at']}",
        f"目录：{folder.name}　文件数：{len(files)}　总字节：{total}",
        "",
        "## 目录用途",
    ]
    lines += [f"- {item['id']} {item['name']}：{item['purpose']}" for item in CATEGORY_RULES]
    lines += ["", "## 文件清单"]
    lines += [f"- {item['path']}（{item['size_bytes']} B，SHA256 {item['sha256'][:12]}…）" for item in files]
    if not files:
        lines.append("- （暂无归档文件）")
    lines += ["", "清单详情见 archive_manifest.json；校验请调用 /api/v1/archive/projects/{id}/validate。"]
    _write_atomic(folder / "README.txt", "\n".join(lines) + "\n")
    return {"status": "finalized", "manifest_path": str(manifest_path),
            "file_count": len(files), "size_bytes": total,
            "readme_path": str(folder / "README.txt")}


@router.post("/projects/validate")
def validate_archive(project_id: str):
    with connect() as con:
        row = con.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在")
    folder = _folder_path(project_id, row["name"])
    if not folder.is_dir():
        raise HTTPException(404, "该项目尚未创建归档目录；请先 ensure")
    result = _validate_folder(folder)
    return {"project_id": project_id, "folder": folder.name, **result}


@router.get("/projects/download")
def download_archive(project_id: str):
    with connect() as con:
        row = con.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在")
    folder = _folder_path(project_id, row["name"])
    if not folder.is_dir():
        raise HTTPException(404, "该项目尚未创建归档目录；请先 ensure")
    ARCHIVE_ROOT.mkdir(parents=True, exist_ok=True)
    archive = ARCHIVE_ROOT / f"_download-{_folder_name(row['name'], project_id)}.zip"
    count = 0
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or _ignored(path):
                continue
            bundle.write(path, f"{folder.name}/{path.relative_to(folder).as_posix()}")
            count += 1
    if count == 0:
        archive.unlink(missing_ok=True)
        raise HTTPException(422, "归档目录没有可下载的文件；请先归档素材并生成清单")
    return FileResponse(str(archive), filename=f"{folder.name}.zip", media_type="application/zip")
