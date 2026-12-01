"""一键备份与恢复（个人自用版主文档优先级第 2 项）。

设计约束：
- 备份范围只包含「应用数据」：SQLite 数据库 + 媒体/音频/工作流/生成产物目录 + 项目归档目录（project_archive，99_cache 除外）。
  不备份源码、模型权重、API Key、ComfyUI 安装目录和备份自身的目录。
- 常规备份用 SQLite backup API 生成一致性快照；恢复前的现场快照用文件级复制，
  即使当前数据库已经损坏也能保住现场。
- 每个备份带 manifest.json（相对路径 + 字节数 + SHA256 + 表行数），恢复前强制校验，
  校验不过就拒绝恢复，绝不把损坏的备份当成可用备份。
- 恢复采用「先隔离现场 → 逐文件覆盖 → 校验 → 失败回滚」；被替换的现存文件移动到
  _quarantine 而不是删除，任何恢复都可逆向追溯。
- 恢复必须显式 confirm=true，前端还有二次输入确认，防止误触覆盖生产数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import uuid
import stat
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.main import DATA_ROOT, DB_PATH, now

router = APIRouter(prefix="/api/v1/backup", tags=["backup"])

BACKUP_FORMAT = "80era-backup"
BACKUP_VERSION = 1
BACKUP_ROOT = DATA_ROOT / "backups"
QUARANTINE_ROOT = BACKUP_ROOT / "_quarantine"
DIR_SCOPES = ("media_uploads", "audio", "media", "workflows", "quicktest", "project_archive",
              "project_file_releases", "trial_productions", "full_episode", "local_avatar",
              "semantic_reviews", "audio_reviews", "lip_reviews", "lip_repairs", "continuity_reviews")
DB_REL = "database/80era.db"
IGNORED_NAMES = {"Thumbs.db", ".DS_Store", "desktop.ini"}
IGNORED_SUFFIXES = (".tmp", ".part", ".db-wal", ".db-shm", ".db-journal")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_id(backup_id: str) -> str:
    if not backup_id or backup_id in (".", "..") or "/" in backup_id or "\\" in backup_id:
        raise HTTPException(400, "非法备份 ID")
    if Path(backup_id).name != backup_id or backup_id.startswith("_"):
        raise HTTPException(400, "非法备份 ID")
    return backup_id


def _assert_allowed_rel(rel: str) -> None:
    """防止被篡改的 manifest 把文件写到备份范围之外。"""
    parts = Path(rel).parts
    if not parts or ".." in parts or Path(rel).is_absolute() or '\\' in rel or any(':' in p for p in parts):
        raise RuntimeError(f"备份清单包含非法路径：{rel}")
    top = parts[0]
    if top == "database":
        if rel != DB_REL:
            raise RuntimeError(f"备份清单包含非法数据库路径：{rel}")
        return
    if top not in DIR_SCOPES:
        raise RuntimeError(f"备份清单包含越界路径：{rel}")

def checked_path(root:Path,rel:str)->Path:
    _assert_allowed_rel(rel)
    path=root/rel
    if root.resolve() not in path.resolve().parents:raise RuntimeError('备份路径越界')
    for part in (path,*path.parents):
        if part.exists() or part.is_symlink():
            info=part.lstat()
            if part.is_symlink() or getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024):raise RuntimeError('备份或恢复范围存在链接／重解析点，请先整理')
        if part==root:break
    return path


def _ignored(path: Path) -> bool:
    # 项目归档的 99_cache 是可清理缓存，不占备份空间；其余归档目录全部纳入备份。
    return (path.name in IGNORED_NAMES or path.name.endswith(IGNORED_SUFFIXES)
            or "99_cache" in path.parts)


def _iter_scope_files(scopes=None) -> Iterator[tuple[str, Path]]:
    """枚举当前应用数据目录中的全部受管文件（相对路径统一用 / 分隔）。"""
    if DB_PATH.is_file():
        yield DB_REL, checked_path(DATA_ROOT,DB_REL)
    for scope in DIR_SCOPES if scopes is None else scopes:
        base = DATA_ROOT / scope
        if not base.is_dir():
            continue
        checked_path(DATA_ROOT,scope)
        for directory,dirs,names in os.walk(base,followlinks=False):
            for name in dirs+names:
                path=Path(directory)/name;checked_path(DATA_ROOT,path.relative_to(DATA_ROOT).as_posix())
            dirs[:]=[n for n in dirs if not _ignored(Path(directory)/n)]
            for name in names:
                path=Path(directory)/name
                if path.is_file() and not _ignored(path):yield path.relative_to(DATA_ROOT).as_posix(),path


def _sqlite_snapshot(source: Path, target: Path) -> dict[str, int]:
    """用 SQLite 在线备份 API 生成一致性副本，同时做完整性检查。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(source))
    dst = sqlite3.connect(str(target))
    try:
        with dst:
            src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"数据库完整性检查失败：{result}")
        tables = [row[0] for row in dst.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
        counts: dict[str, int] = {}
        for table in tables:
            counts[table] = dst.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        return counts
    finally:
        src.close()
        dst.close()


def _db_integrity(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return False, "数据库文件不存在"
    try:
        con = sqlite3.connect(f"file:///{path.as_posix()}?mode=ro", uri=True)
        try:
            result = con.execute("PRAGMA integrity_check").fetchone()[0]
            return result == "ok", str(result)
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001 - 如实回传数据库打不开的原因
        return False, str(exc)


def _write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


def _load_manifest(backup_id: str) -> dict[str, Any]:
    root = BACKUP_ROOT / _validate_id(backup_id)
    if root.is_symlink() or root.is_junction() or BACKUP_ROOT.is_symlink() or BACKUP_ROOT.is_junction():raise HTTPException(422,'备份目录不能是链接或重解析点')
    path = root / "manifest.json"
    if not path.is_file():
        raise HTTPException(404, f"备份 {backup_id} 不存在")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"备份清单无法解析：{exc}")
    if data.get("format") != BACKUP_FORMAT or data.get("version") != BACKUP_VERSION:
        raise HTTPException(422, "备份格式不兼容，拒绝继续")
    if not isinstance(data.get("files"), list):
        raise HTTPException(422, "备份清单缺少文件列表，拒绝继续")
    for item in data["files"]:
        if not isinstance(item,dict) or not isinstance(item.get('path'),str):raise HTTPException(422,'备份条目路径无效')
        if len(Path(item['path']).parts)<2:raise HTTPException(422,'备份文件路径缺少文件名')
        try:
            _assert_allowed_rel(str(item["path"]))
        except RuntimeError as exc:
            raise HTTPException(422, str(exc))
        if not isinstance(item.get('size_bytes'),int) or item['size_bytes']<0 or not isinstance(item.get('sha256'),str) or len(item['sha256'])!=64:raise HTTPException(422,'备份条目大小或校验字段无效')
    names=[i['path'] for i in data['files']]
    if not all(isinstance(n,str) for n in names):raise HTTPException(422,'备份路径必须是文本')
    if len(names)!=len(set(n.casefold() for n in names)) or DB_REL not in names:raise HTTPException(422,'备份条目重复或缺少数据库')
    return data


def _summary(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": manifest.get("id"),
        "created_at": manifest.get("created_at"),
        "label": manifest.get("label", "manual"),
        "note": manifest.get("note", ""),
        "app_version": manifest.get("app_version"),
        "file_count": manifest.get("totals", {}).get("file_count", 0),
        "size_bytes": manifest.get("totals", {}).get("size_bytes", 0),
        "db_integrity": manifest.get("database", {}).get("integrity_check"),
        "table_counts": manifest.get("database", {}).get("table_counts", {}),
    }


def _verify_files(root: Path, manifest: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for item in manifest.get("files", []):
        rel = str(item["path"])
        try:path = checked_path(root,rel)
        except RuntimeError as exc:problems.append(str(exc));continue
        if not path.is_file():
            problems.append(f"缺失文件：{rel}")
            continue
        actual_size = path.stat().st_size
        if actual_size != item.get("size_bytes"):
            problems.append(f"大小不一致：{rel}（期望 {item.get('size_bytes')}，实际 {actual_size}）")
            continue
        if _sha256(path) != item.get("sha256"):
            problems.append(f"校验值不一致：{rel}")
    return problems


# ---------------------------------------------------------------------------
# 备份创建
# ---------------------------------------------------------------------------
def create_backup(note: str = "", label: str = "manual", snapshot_mode: str = "sqlite") -> dict[str, Any]:
    """创建一份备份。snapshot_mode=file 用于恢复前的原样现场快照。"""
    if snapshot_mode not in ("sqlite", "file"):
        raise HTTPException(400, "snapshot_mode 只能是 sqlite 或 file")
    assert_idle()
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    backup_id = f"{_utc_stamp()}-{uuid.uuid4().hex[:6]}"
    root = BACKUP_ROOT / backup_id
    root.mkdir(parents=True, exist_ok=False)

    table_counts: dict[str, int] = {}
    integrity = "skipped"
    observer=None
    try:
        if DB_PATH.is_file():
            observer=sqlite3.connect('file:'+DB_PATH.as_posix()+'?mode=ro',uri=True)
            database_version=observer.execute('PRAGMA data_version').fetchone()[0]
        dest_db = root / DB_REL
        if DB_PATH.is_file():
            if snapshot_mode == "sqlite":
                table_counts = _sqlite_snapshot(DB_PATH, dest_db)
                integrity = "ok"
            else:
                dest_db.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(DB_PATH, dest_db)
        for rel,source in _iter_scope_files():
            if rel==DB_REL:continue
            target=checked_path(root,rel);target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)

        files: list[dict[str, Any]] = []
        total = 0
        for rel, path in sorted(_iter_files_in_root(root)):
            size = path.stat().st_size
            total += size
            files.append({"path": rel, "size_bytes": size, "sha256": _sha256(path)})

        manifest = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "id": backup_id,
            "created_at": now(),
            "label": label,
            "note": note,
            "app_version": "0.45.0",
            "source_data_root": str(DATA_ROOT),
            "snapshot_mode": snapshot_mode,
            "database": {
                "path": DB_REL,
                "integrity_check": integrity,
                "table_counts": table_counts,
            },
            "files": files,
            "totals": {"file_count": len(files), "size_bytes": total},
            "scope": list(DIR_SCOPES) + [DB_REL],
        }
        _write_json(root / "manifest.json", manifest)
        current={rel:path for rel,path in _iter_scope_files() if rel!=DB_REL}
        copied={i['path']:i for i in files if i['path']!=DB_REL}
        if current.keys()!=copied.keys() or any(_sha256(path)!=copied[rel]['sha256'] for rel,path in current.items()):raise RuntimeError('备份期间托管文件变化，请停止编辑或生成后重试')
        if observer and observer.execute('PRAGMA data_version').fetchone()[0]!=database_version:raise RuntimeError('备份期间数据库变化，请停止编辑或生成后重试')
        assert_idle()
        return _summary(manifest)
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(root, ignore_errors=True)
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(500, f"备份失败：{exc}")
    finally:
        if observer is not None:observer.close()

def assert_idle():
    from app import full_episode,compute_serial
    if full_episode._ACTIVE:raise HTTPException(409,'仍有整集任务执行，请结束后再备份或恢复')
    state=compute_serial.status()
    if state['busy'] or state['requires_review'] or state['video_checks_active']:raise HTTPException(409,'本机仍有执行或未核清任务，请先完成或核对')
    if DB_PATH.is_file():
        with closing(sqlite3.connect('file:'+DB_PATH.as_posix()+'?mode=ro',uri=True)) as con:
            for table in ('tasks','production_runs','trial_productions','batch_items'):
                if 'status' in {r[1] for r in con.execute(f'PRAGMA table_info({table})')} and con.execute(f"SELECT 1 FROM {table} WHERE status IN ('queued','running','processing','pending','building') LIMIT 1").fetchone():raise HTTPException(409,'仍有排队或运行的任务，请结束后再备份或恢复')
        con.close()


def _iter_files_in_root(root: Path) -> Iterator[tuple[str, Path]]:
    for path in sorted(root.rglob("*")):
        if path.is_file() and path != root / "manifest.json" and not _ignored(path):
            rel = path.relative_to(root).as_posix()
            try:
                _assert_allowed_rel(rel)
            except RuntimeError:
                continue
            yield rel, path


# ---------------------------------------------------------------------------
# 查询 / 校验 / 删除
# ---------------------------------------------------------------------------
def list_backups() -> dict[str, Any]:
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    total_bytes = 0
    for path in BACKUP_ROOT.iterdir():
        if not path.is_dir() or path.name.startswith("_"):
            continue
        manifest_file = path / "manifest.json"
        if not manifest_file.is_file():
            items.append({"id": path.name, "status": "invalid", "error": "缺少 manifest.json"})
            continue
        try:
            data = json.loads(manifest_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("清单根节点不是对象")
            total_bytes += data.get("totals", {}).get("size_bytes", 0)
            items.append({**_summary(data), "status": "ok"})
        except Exception as exc:  # noqa: BLE001
            items.append({"id": path.name, "status": "invalid", "error": str(exc)})
    items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    ok_items = [item for item in items if item["status"] == "ok"]
    return {
        "count": len(items),
        "ready_count": len(ok_items),
        "total_size_bytes": total_bytes,
        "last_backup_at": ok_items[0]["created_at"] if ok_items else None,
        "backups": items,
    }


def verify_backup(backup_id: str) -> dict[str, Any]:
    manifest = _load_manifest(backup_id)
    root = BACKUP_ROOT / backup_id
    problems = _verify_files(root, manifest)
    db_ok, db_detail = _db_integrity(root / DB_REL)
    if not db_ok and "database/80era.db" not in [i["path"] for i in manifest["files"]]:
        problems.append("备份未包含数据库")
    elif not db_ok:
        problems.append(f"备份数据库完整性检查失败：{db_detail}")
    return {
        "id": backup_id,
        "ok": not problems,
        "checked_files": len(manifest.get("files", [])),
        "db_integrity": db_detail,
        "problems": problems,
    }


def delete_backup(backup_id: str) -> dict[str, Any]:
    root = BACKUP_ROOT / _validate_id(backup_id)
    if root.is_symlink() or root.is_junction() or BACKUP_ROOT.is_symlink() or BACKUP_ROOT.is_junction():raise HTTPException(422,'备份目录不能是链接')
    if not root.is_dir():
        raise HTTPException(404, f"备份 {backup_id} 不存在")
    shutil.rmtree(root, ignore_errors=False)
    return {"deleted": backup_id}


def status() -> dict[str, Any]:
    scopes: dict[str, Any] = {}
    for scope in DIR_SCOPES:
        base = DATA_ROOT / scope
        count, size = 0, 0
        if base.is_dir():
            for path in base.rglob("*"):
                if path.is_file() and not _ignored(path):
                    count += 1
                    size += path.stat().st_size
        scopes[scope] = {"files": count, "size_bytes": size}
    db_size = DB_PATH.stat().st_size if DB_PATH.is_file() else 0
    summary = list_backups()
    return {
        "data_root": str(DATA_ROOT),
        "database": {"path": str(DB_PATH), "size_bytes": db_size, "exists": DB_PATH.is_file()},
        "scopes": scopes,
        "backup_count": summary["count"],
        "last_backup_at": summary["last_backup_at"],
        "backup_root": str(BACKUP_ROOT),
        "quarantine_root": str(QUARANTINE_ROOT),
        "note": "仅备份应用数据（数据库、素材、音频、工作流、生成产物）；不备份源码、模型权重、API Key 或备份目录本身。",
    }


# ---------------------------------------------------------------------------
# 恢复
# ---------------------------------------------------------------------------
def restore_backup(backup_id: str, confirm: bool) -> dict[str, Any]:
    if not confirm:
        raise HTTPException(400, "恢复会覆盖当前数据，必须显式传入 confirm=true")
    assert_idle()
    manifest = _load_manifest(backup_id)
    source_root = BACKUP_ROOT / backup_id
    verification = verify_backup(backup_id)
    if not verification["ok"]:
        raise HTTPException(422, {
            "message": "备份校验未通过，已拒绝恢复；当前数据未被修改",
            "problems": verification["problems"],
        })

    # 现场快照：用文件级复制，即使当前库损坏也保得住。
    safety = create_backup(note=f"恢复 {backup_id} 前的现场快照", label="pre-restore", snapshot_mode="file")
    safety_root = BACKUP_ROOT / safety["id"]
    quarantine = QUARANTINE_ROOT / f"{backup_id}-{uuid.uuid4().hex[:6]}"
    quarantine.mkdir(parents=True, exist_ok=True)

    moved: list[tuple[str, Path, Path]] = []  # (rel, 隔离位置, 原位置)
    restored: list[str] = []
    try:
        # 阶段 1：把当前受管文件全部移入隔离区（含备份中不存在的新增文件）。
        covered=[scope for scope in manifest.get('scope',[]) if scope in DIR_SCOPES]
        if not covered:covered=sorted({Path(i['path']).parts[0] for i in manifest['files'] if i['path']!=DB_REL})
        for rel, path in _iter_scope_files(covered):
            target = checked_path(quarantine,rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            path.replace(target)
            moved.append((rel, target, path))

        # 阶段 2：按清单逐文件恢复，写入临时文件后原子替换。
        for item in manifest["files"]:
            rel = str(item["path"])
            src = checked_path(source_root,rel)
            dst = checked_path(DATA_ROOT,rel)
            tmp = dst.with_name(dst.name + ".restore-tmp")
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(src, tmp)
                if _sha256(tmp) != item.get("sha256"):
                    raise RuntimeError(f"恢复时校验失败：{rel}")
                tmp.replace(dst)
            finally:
                if tmp.exists():
                    tmp.unlink()
            restored.append(rel)

        # 阶段 3：恢复后复查数据库与文件。
        db_ok, db_detail = _db_integrity(DB_PATH)
        if not db_ok:
            raise RuntimeError(f"恢复后数据库完整性检查失败：{db_detail}")
        problems = _verify_files(DATA_ROOT / ".", manifest)
        if problems:
            raise RuntimeError("恢复后文件校验失败：" + "；".join(problems[:3]))
    except Exception as exc:  # noqa: BLE001
        # 回滚：删除已恢复的文件，再把隔离区内的原文件移回原位。
        for rel in restored:
            target = DATA_ROOT / rel
            if target.is_file():
                target.unlink()
        for _rel, isolated, original in reversed(moved):
            original.parent.mkdir(parents=True, exist_ok=True)
            isolated.replace(original)
        message = exc.detail if isinstance(exc, HTTPException) else str(exc)
        raise HTTPException(500, f"恢复失败，已回滚到恢复前状态：{message}")

    manifest_paths = {str(item["path"]) for item in manifest["files"]}
    return {
        "status": "restored",
        "preserved_uncovered_scopes":sorted(set(DIR_SCOPES)-set(covered)),
        "restored_from": backup_id,
        "restored_files": len(restored),
        "quarantined_files": len(moved),
        "quarantined_extra_files": sorted({rel for rel, _t, _p in moved if rel not in manifest_paths}),
        "quarantine_path": str(quarantine),
        "pre_restore_backup_id": safety["id"],
        "db_integrity": "ok",
        "note": "被替换的现存文件已移入隔离区而非删除；如需撤销本次恢复，可从 pre-restore 备份或隔离区还原。",
    }


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
class BackupCreateRequest(BaseModel):
    note: str = Field(default="", max_length=300)
    label: str = Field(default="manual", max_length=40)


class RestoreRequest(BaseModel):
    confirm: bool = False


@router.get("/status")
def api_backup_status():
    return status()


@router.get("")
def api_list_backups():
    return list_backups()


@router.post("", status_code=201)
def api_create_backup(body: BackupCreateRequest = BackupCreateRequest()):
    return create_backup(note=body.note, label=body.label)


@router.get("/{backup_id}")
def api_get_backup(backup_id: str):
    return _load_manifest(backup_id)


@router.post("/{backup_id}/verify")
def api_verify_backup(backup_id: str):
    return verify_backup(backup_id)


@router.post("/{backup_id}/restore")
def api_restore_backup(backup_id: str, body: RestoreRequest):
    return restore_backup(backup_id, body.confirm)


@router.get("/{backup_id}/download")
def api_download_backup(backup_id: str):
    """把备份打包成 ZIP 下载，方便迁移到另一台机器。"""
    manifest = _load_manifest(backup_id)
    if not verify_backup(backup_id)['ok']:raise HTTPException(422,'备份文件校验失败，未导出')
    root = BACKUP_ROOT / backup_id
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    archive = BACKUP_ROOT / f"_download-{backup_id}.zip"
    if archive.exists():
        archive.unlink()
    import zipfile

    try:
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for rel, path in sorted(_iter_files_in_root(root)):
                bundle.write(path, rel)
            bundle.write(root / "manifest.json", "manifest.json")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"打包备份失败：{exc}")
    return FileResponse(
        path=str(archive),
        filename=f"80era-backup-{backup_id}.zip",
        media_type="application/zip",
    )


@router.delete("/{backup_id}")
def api_delete_backup(backup_id: str):
    return delete_backup(backup_id)
