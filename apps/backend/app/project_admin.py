"""项目管理接口：删除与合并。

设计原则：
- 合并只重写真实数据库字段，不改写 tasks.payload 等不透明 JSON。
- 项目归档目录保留在磁盘，接口只如实报告遗留目录，不自动删除或搬移用户素材。
- 删除默认保护仍被 production_runs / batch_items / trial_productions 引用的项目；
  force=true 时只解除 project_id 引用并保留历史 project_name，不丢失生产记录。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.data_paths import DATA_ROOT, DB_PATH
from app import project_links
ARCHIVE_ROOT = DATA_ROOT / "project_archive"

router = APIRouter(prefix="/api/v1/projects", tags=["projects-admin"])

# (表, project_id 列, project_name 列)
# 剪辑时间轴与质检报告原先是"只认项目名"的两张表，现已补 project_id 并双写；
# 放进这里之后，改名/合并/强制删除都按 ID 处理，名字只作为展示与老行的退路。
ID_REF_TABLES = (
    ("script_drafts", "project_id", None),
    ("production_runs", "project_id", "project_name"),
    ("batch_items", "project_id", "project_name"),
    ("trial_productions", "project_id", None),
    ("editor_timelines", "project_id", "project_name"),
    ("quality_reviews", "project_id", "project_name"),
)
# 视觉资产库相关表：项目级资产 / 镜头绑定 / 项目引用。
# 这几张表不能走「force 时置 NULL」的通用逻辑：project_id 被置空后
# scope='project' 的资产既不属于任何项目、也不算全局资产，等于凭空消失。
VISUAL_REF_TABLES = (
    ("visual_assets", "project_id"),
    ("visual_asset_bindings", "project_id"),
    ("visual_asset_refs", "project_id"),
)
VISUAL_TABLE_NAMES = {table for table, _ in VISUAL_REF_TABLES}

# 分镜是派生工作产物：项目被删时随项目一起清掉，合并时改挂到目标项目。
BOARD_REF_TABLES = (("storyboard_boards", "project_id"),)
BOARD_TABLE_NAMES = {table for table, _ in BOARD_REF_TABLES}

# 只保存项目名、没有 project_id 的表。
# 剪辑时间轴与质检报告已迁到 ID_REF_TABLES；它们的老行（project_id 为空）由
# 改名逻辑里的"老行兜底"那一步单独处理，不进这张表，免得同一张表被重复计数。
NAME_REF_TABLES = (
    ("episode_pipelines", "project_name"),
    ("acceptance_runs", "project_name"),
    ("production_orchestrations", "project_name"),
)


class _AutoCloseConnection(sqlite3.Connection):
    """与 main.connect 一致：with 退出时真正关闭 Windows 文件句柄。"""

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


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return set()
    return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}


def _protect_file_workspaces(con, ids):
    for table in ("project_file_episodes", "project_file_releases", "project_file_asset_codes", "director_plans", "agent_runs", "project_media_refs"):
        if "project_id" in _columns(con, table) and con.execute(
                f"SELECT 1 FROM {table} WHERE project_id IN ({_placeholders(ids)}) LIMIT 1", ids).fetchone():
            raise HTTPException(409, "项目已有分集文件、固定资产编号、导演方案或已发布版本。为保留内容和版本快照，当前不能删除或合并该项目；可保留项目并归档。")


def _placeholders(values: list[str] | set[str]) -> str:
    return ",".join("?" for _ in values)


def _id_references(con: sqlite3.Connection, ids: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pairs = (list(ID_REF_TABLES)
             + [(t, c, None) for t, c in VISUAL_REF_TABLES]
             + [(t, c, None) for t, c in BOARD_REF_TABLES])
    for table, id_col, name_col in pairs:
        if id_col not in _columns(con, table):
            continue
        rows = con.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {id_col} IN ({_placeholders(ids)})", ids
        ).fetchone()[0]
        if rows:
            out.append({"table": table, "column": id_col, "rows": rows, "name_column": name_col})
    return out


def _archive_project_visuals(con: sqlite3.Connection, project_ids: list[str]) -> list[dict[str, Any]]:
    """项目被强制删除时，项目级资产改为归档而不是清空 project_id。

    归档后资产仍可查（include_archived），镜头绑定直接删除——绑定脱离项目后
    已没有可回溯的上下文，留着只会变成指向不存在项目的脏记录。
    """
    done: list[dict[str, Any]] = []
    for table, _ in VISUAL_REF_TABLES:
        if "project_id" not in _columns(con, table):
            continue
        marks = _placeholders(project_ids)
        if table == "visual_assets":
            cur = con.execute(
                f"UPDATE visual_assets SET status='archived', updated_at=? "
                f"WHERE project_id IN ({marks}) AND status<>'archived'",
                [now(), *project_ids],
            )
            done.append({"table": table, "action": "archived", "rows": cur.rowcount})
        else:
            cur = con.execute(f"DELETE FROM {table} WHERE project_id IN ({marks})", project_ids)
            done.append({"table": table, "action": "deleted", "rows": cur.rowcount})
    return done


def _purge_project_boards(con: sqlite3.Connection, project_ids: list[str]) -> list[dict[str, Any]]:
    """项目被强制删除时清掉它的分镜。分镜是派生结果，留着会变成没有归属的列表。"""
    if "project_id" not in _columns(con, "storyboard_boards"):
        return []
    cur = con.execute(
        f"DELETE FROM storyboard_boards WHERE project_id IN ({_placeholders(project_ids)})",
        project_ids,
    )
    return [{"table": "storyboard_boards", "action": "deleted", "rows": cur.rowcount}]


def _reassign_project_boards(
    con: sqlite3.Connection, source_ids: list[str], target_id: str
) -> list[dict[str, Any]]:
    if "project_id" not in _columns(con, "storyboard_boards"):
        return []
    cur = con.execute(
        f"UPDATE storyboard_boards SET project_id=?, updated_at=? "
        f"WHERE project_id IN ({_placeholders(source_ids)})",
        [target_id, now(), *source_ids],
    )
    return [{"table": "storyboard_boards", "rows": cur.rowcount}] if cur.rowcount else []


def _reassign_project_visuals(
    con: sqlite3.Connection, source_ids: list[str], target_id: str
) -> list[dict[str, Any]]:
    """合并项目时把资产、镜头绑定、项目引用一起改到目标项目。

    visual_asset_refs 的主键是 (project_id, asset_id)：来源项目与目标项目
    引用同一资产时直接 UPDATE 会撞主键，所以用 OR IGNORE，再清掉重复行。
    """
    moved: list[dict[str, Any]] = []
    marks = _placeholders(source_ids)
    for table, _ in VISUAL_REF_TABLES:
        if "project_id" not in _columns(con, table):
            continue
        if table == "visual_asset_refs":
            con.execute(
                f"UPDATE OR IGNORE visual_asset_refs SET project_id=? WHERE project_id IN ({marks})",
                [target_id, *source_ids],
            )
            cur = con.execute(
                f"DELETE FROM visual_asset_refs WHERE project_id IN ({marks})", source_ids
            )
            if cur.rowcount:
                moved.append({"table": table, "rows": cur.rowcount, "note": "重复引用已合并"})
            continue
        cur = con.execute(
            f"UPDATE {table} SET project_id=? WHERE project_id IN ({marks})",
            [target_id, *source_ids],
        )
        if cur.rowcount:
            moved.append({"table": table, "rows": cur.rowcount})
    return moved


def _name_references(con: sqlite3.Connection, names: list[str]) -> list[dict[str, Any]]:
    """按名字关联的记录数。

    已补 project_id 的表只统计「还没有 id 的老行」：有 id 的行已经算在
    `_id_references` 里，两边都算会让同一批记录在删除保护里出现两次。
    """
    if not names:
        return []
    out: list[dict[str, Any]] = []
    for table, name_col in NAME_REF_TABLES:
        if name_col not in _columns(con, table):
            continue
        rows = con.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {name_col} IN ({_placeholders(names)})", names
        ).fetchone()[0]
        if rows:
            out.append({"table": table, "column": name_col, "rows": rows})
    for table, id_col, name_col in ID_REF_TABLES:
        cols = _columns(con, table)
        if not name_col or name_col not in cols or id_col not in cols:
            continue
        rows = con.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {id_col} IS NULL "
            f"AND {name_col} IN ({_placeholders(names)})", names
        ).fetchone()[0]
        if rows:
            out.append({"table": table, "column": name_col, "rows": rows, "legacy": True})
    return out


def _archive_folders(ids: list[str]) -> list[str]:
    if not ARCHIVE_ROOT.exists():
        return []
    suffixes = {pid[:8] for pid in ids if pid}
    return sorted(
        p.name for p in ARCHIVE_ROOT.iterdir()
        if p.is_dir() and any(p.name.endswith("__" + s) for s in suffixes)
    )


def _project(con: sqlite3.Connection, pid: str) -> sqlite3.Row | None:
    from app.project_access import ensure_active
    ensure_active(con,pid)
    return con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()


@router.get("/{project_id}/references")
def project_references(project_id: str):
    """查看某项目被哪些业务记录引用，删除前可用。"""
    with connect() as con:
        row = _project(con, project_id)
        if not row:
            raise HTTPException(404, "项目不存在：" + project_id)
        ids = _id_references(con, [project_id])
        names = _name_references(con, [row["name"]])
    return {
        "project": dict(row),
        "id_references": ids,
        "name_references": names,
        "archive_folders": _archive_folders([project_id]),
        "deletable_without_force": not ids,
    }


@router.delete("/{project_id}")
def delete_project(project_id: str, force: bool = False, dry_run: bool = False):
    """删除项目记录。

    force=false 且存在 project_id 引用时返回 409，并列出引用表。
    force=true 时只把 project_id 置空，历史记录里的 project_name 保持原样。
    """
    with connect() as con:
        row = _project(con, project_id)
        if not row:
            raise HTTPException(404, "项目不存在：" + project_id)

        ids = _id_references(con, [project_id])
        names = _name_references(con, [row["name"]])
        folders = _archive_folders([project_id])
        _protect_file_workspaces(con, [project_id])
        if ids and not force:
            detail = "；".join(f"{r['table']}.{r['column']}={r['rows']}" for r in ids)
            raise HTTPException(
                409,
                "项目仍被引用，不能删除：" + detail
                + "。请先合并，或加 force=true 仅解除 project_id 引用（历史项目名保留）。",
            )

        if dry_run:
            return {
                "status": "ok", "dry_run": True, "project": dict(row),
                "would_null": [r for r in ids if r["table"] not in VISUAL_TABLE_NAMES],
                "would_archive_visuals": [r for r in ids if r["table"] in VISUAL_TABLE_NAMES],
                "would_delete_boards": [r for r in ids if r["table"] in BOARD_TABLE_NAMES],
                "name_references_kept": names,
                "archive_folders_left": folders,
                "note": "归档目录不会被删除；force=true 只解除 project_id，不改写历史 project_name；"
                        "项目级视觉资产改为归档，镜头绑定记录删除。",
            }

        nulled: list[dict[str, Any]] = []
        for ref in ids:
            if ref["table"] in VISUAL_TABLE_NAMES or ref["table"] in BOARD_TABLE_NAMES:
                continue
            cur = con.execute(
                f"UPDATE {ref['table']} SET {ref['column']}=NULL WHERE {ref['column']}=?",
                (project_id,),
            )
            nulled.append({"table": ref["table"], "column": ref["column"], "rows": cur.rowcount})
        visuals = _archive_project_visuals(con, [project_id])
        boards_removed = _purge_project_boards(con, [project_id])
        con.execute("DELETE FROM projects WHERE id=?", (project_id,))

    return {
        "status": "ok", "dry_run": False, "deleted": dict(row),
        "nulled": nulled, "visuals": visuals, "boards_removed": boards_removed,
        "name_references_kept": names,
        "archive_folders_left": folders,
        "note": "归档目录不会被删除；历史 project_name 未改写；项目级资产已归档。",
    }


class MergeProjectRequest(BaseModel):
    source_ids: list[str] = Field(min_length=1, max_length=50)
    target_id: str = Field(min_length=1)
    dry_run: bool = False


@router.post("/merge")
def merge_projects(body: MergeProjectRequest):
    """把多个来源项目合并到目标项目：重映射 project_id、重写历史 project_name、删除来源项目。"""
    source_ids = list(dict.fromkeys(body.source_ids))
    if len(source_ids) != len(body.source_ids):
        raise HTTPException(400, "source_ids 存在重复项")
    if body.target_id in source_ids:
        raise HTTPException(400, "target_id 不能同时出现在 source_ids 中")

    with connect() as con:
        target = _project(con, body.target_id)
        if not target:
            raise HTTPException(404, "目标项目不存在：" + body.target_id)

        found = {
            r["id"]: r["name"]
            for r in con.execute(
                f"SELECT id,name FROM projects WHERE id IN ({_placeholders(source_ids)})", source_ids
            )
        }
        missing = [pid for pid in source_ids if pid not in found]
        from app.project_access import ensure_active
        for pid in source_ids:ensure_active(con,pid)
        if missing:
            raise HTTPException(404, "来源项目不存在：" + ", ".join(missing))

        source_names = list(dict.fromkeys(found.values()))
        _protect_file_workspaces(con, source_ids)
        if 'project_id' in _columns(con,'project_workflow_checkpoints') and con.execute(f"SELECT 1 FROM project_workflow_checkpoints WHERE project_id IN ({_placeholders(source_ids)}) LIMIT 1",source_ids).fetchone():
            raise HTTPException(409,'来源项目已有制作进度与备注，当前不支持合并；请保留项目或归档，避免丢失继续工作记录。')
        target_name = target["name"]
        # 若来源与目标同名，project_name 无需改写。
        names_to_rename = [n for n in source_names if n != target_name]
        planned = {
            "id_references": _id_references(con, source_ids),
            "name_references": _name_references(con, names_to_rename),
        }
        folders = _archive_folders(source_ids)

        if body.dry_run:
            return {
                "status": "ok", "dry_run": True,
                "target": dict(target),
                "sources": [{"id": pid, "name": found[pid]} for pid in source_ids],
                "planned": planned, "archive_folders_left": folders,
                "note": "试运行未写入数据库；归档目录不会被移动或删除。",
            }

        reassigned: list[dict[str, Any]] = []
        for table, id_col, name_col in ID_REF_TABLES:
            cols = _columns(con, table)
            if id_col not in cols:
                continue
            cur = con.execute(
                f"UPDATE {table} SET {id_col}=? WHERE {id_col} IN ({_placeholders(source_ids)})",
                [body.target_id, *source_ids],
            )
            if cur.rowcount:
                item = {"table": table, "column": id_col, "rows": cur.rowcount}
                if name_col and name_col in cols and names_to_rename:
                    renamed = con.execute(
                        f"UPDATE {table} SET {name_col}=? WHERE {name_col} IN ({_placeholders(names_to_rename)})",
                        [target_name, *names_to_rename],
                    )
                    item["renamed_rows"] = renamed.rowcount
                reassigned.append(item)

        # 老行兜底：还没有 project_id 的记录只能靠名字判定归属，合并时把名字
        # 对得上的老行直接挂到目标项目上，否则它们会留在已删除的来源名字下面。
        adopted: list[dict[str, Any]] = []
        for table, id_col, name_col in ID_REF_TABLES:
            cols = _columns(con, table)
            if not name_col or id_col not in cols or name_col not in cols:
                continue
            cur = con.execute(
                f"UPDATE {table} SET {id_col}=?, {name_col}=? "
                f"WHERE {id_col} IS NULL AND {name_col} IN ({_placeholders(source_names)})",
                [body.target_id, target_name, *source_names],
            )
            if cur.rowcount:
                adopted.append({"table": table, "column": id_col, "rows": cur.rowcount})

        visuals_moved = _reassign_project_visuals(con, source_ids, body.target_id)
        boards_moved = _reassign_project_boards(con, source_ids, body.target_id)

        renamed: list[dict[str, Any]] = []
        if names_to_rename:
            for table, name_col in NAME_REF_TABLES:
                if name_col not in _columns(con, table):
                    continue
                cur = con.execute(
                    f"UPDATE {table} SET {name_col}=? WHERE {name_col} IN ({_placeholders(names_to_rename)})",
                    [target_name, *names_to_rename],
                )
                if cur.rowcount:
                    renamed.append({"table": table, "column": name_col, "rows": cur.rowcount})

        con.execute(
            f"DELETE FROM projects WHERE id IN ({_placeholders(source_ids)})", source_ids
        )
        con.execute("UPDATE projects SET updated_at=? WHERE id=?", (now(), body.target_id))
        updated_target = dict(_project(con, body.target_id))

    return {
        "status": "ok", "dry_run": False,
        "target": updated_target,
        "sources": [{"id": pid, "name": found[pid]} for pid in source_ids],
        "reassigned": reassigned, "renamed": renamed, "adopted": adopted,
        "visuals_moved": visuals_moved,
        "boards_moved": boards_moved,
        "archive_folders_left": folders,
        "note": "只重写真实数据库字段；tasks.payload 等 JSON 与磁盘归档目录未改动。",
    }


def _count(con: sqlite3.Connection, table: str, column: str, value: Any) -> int:
    if not value or column not in _columns(con, table):
        return 0
    return con.execute(f"SELECT COUNT(*) FROM {table} WHERE {column}=?", (value,)).fetchone()[0]


def _project_stats(con: sqlite3.Connection, project: dict[str, Any]) -> dict[str, int]:
    """项目工作区概览计数。

    旧模块（分集管线/验收）只存 project_name；新模块存 project_id；剪辑时间轴与
    质检报告是「ID 优先、名字兜底」，统一走 project_links，避免改名后计数归零。
    """
    pid, name = project.get("id"), project.get("name")
    return {
        "episodes": max(_count(con, "episode_pipelines", "project_name", name), _count(con, "project_file_episodes", "project_id", pid)),
        "file_episodes": _count(con, "project_file_episodes", "project_id", pid),
        "file_releases": _count(con, "project_file_releases", "project_id", pid),
        "trial_productions": _count(con, "trial_productions", "project_id", pid),
        "production_runs": _count(con, "production_runs", "project_id", pid),
        "batch_items": _count(con, "batch_items", "project_id", pid),
        "acceptance_runs": _count(con, "acceptance_runs", "project_name", name),
        "quality_reviews": project_links.count_owned(con, "quality_reviews", pid, name),
        "editor_timelines": project_links.count_owned(con, "editor_timelines", pid, name),
        "visual_assets": _count(con, "visual_assets", "project_id", pid),
        "shot_bindings": _count(con, "visual_asset_bindings", "project_id", pid),
        "storyboards": _count(con, "storyboard_boards", "project_id", pid),
    }


@router.get("/{project_id}")
def project_detail(project_id: str):
    """项目详情：元信息 + 生产概览 + 引用情况（工作区页面用）。"""
    with connect() as con:
        row = _project(con, project_id)
        if not row:
            raise HTTPException(404, "项目不存在：" + project_id)
        project = dict(row)
        stats = _project_stats(con, project)
        ids = _id_references(con, [project_id])
        names = _name_references(con, [project["name"]])
    return {
        "project": project,
        "stats": stats,
        "id_references": ids,
        "name_references": names,
        "archive_folders": _archive_folders([project_id]),
    }


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    type: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=2000)
    status: str | None = Field(default=None, max_length=40)


@router.patch("/{project_id}")
def update_project(project_id: str, body: ProjectUpdate):
    """更新项目元信息；改名时同步所有按 project_name 关联的历史记录。

    同一事务内完成：projects 行更新 + 旧模块（分集/审核/剪辑/验收）按旧名重写 +
    新模块（生产/批次/试生产）按 project_id 重写名称列。任何一步失败整体回滚。
    """
    with connect() as con:
        row = _project(con, project_id)
        if not row:
            raise HTTPException(404, "项目不存在：" + project_id)

        previous = dict(row)
        new_name = (body.name or previous["name"]).strip() or previous["name"]
        if new_name != previous["name"]:
            clash = con.execute(
                "SELECT id FROM projects WHERE name=? AND id<>?", (new_name, project_id)
            ).fetchone()
            if clash:
                raise HTTPException(409, f"已存在同名项目：{new_name}")

        # 改名前先记下旧名是否唯一：更新之后旧名就不再存在于 projects 里，
        # 那时再判断会把所有改名都判成"旧名不唯一"，老行永远跟不上。
        legacy_rename_ok = (new_name != previous["name"]
                            and project_links.is_unique_name(con, previous["name"]))

        con.execute(
            "UPDATE projects SET name=?,type=?,description=?,status=?,updated_at=? WHERE id=?",
            (
                new_name,
                body.type if body.type is not None else previous["type"],
                body.description if body.description is not None else previous["description"],
                body.status if body.status is not None else previous["status"],
                now(), project_id,
            ),
        )

        renamed: list[dict[str, Any]] = []
        if new_name != previous["name"]:
            old_name = previous["name"]
            for table, name_col in NAME_REF_TABLES:
                if name_col not in _columns(con, table):
                    continue
                cur = con.execute(
                    f"UPDATE {table} SET {name_col}=? WHERE {name_col}=?", (new_name, old_name)
                )
                if cur.rowcount:
                    renamed.append({"table": table, "column": name_col, "rows": cur.rowcount})
            for table, id_col, name_col in ID_REF_TABLES:
                cols = _columns(con, table)
                if not name_col or name_col not in cols or id_col not in cols:
                    continue
                cur = con.execute(
                    f"UPDATE {table} SET {name_col}=? WHERE {id_col}=?", (new_name, project_id)
                )
                if cur.rowcount:
                    renamed.append({"table": table, "column": name_col, "rows": cur.rowcount})
            # 老行兜底：补 project_id 之前写入的时间轴/质检报告只有名字，
            # 名字不跟着改，它们立刻失去唯一可用的归属线索。
            # 只有旧名确实只指向这一个项目时才敢动，否则会把同名项目的老行一起搬走。
            for table, id_col, name_col in (ID_REF_TABLES if legacy_rename_ok else ()):
                cols = _columns(con, table)
                if not name_col or name_col not in cols or id_col not in cols:
                    continue
                cur = con.execute(
                    f"UPDATE {table} SET {name_col}=? WHERE {id_col} IS NULL AND {name_col}=?",
                    (new_name, old_name),
                )
                if cur.rowcount:
                    renamed.append({"table": table, "column": name_col,
                                    "rows": cur.rowcount, "legacy": True})

        updated = dict(_project(con, project_id))

    return {
        "status": "ok",
        "project": updated,
        "previous_name": previous["name"],
        "renamed": renamed,
        "note": "改名已同步按名称关联的历史记录；磁盘归档目录名保持不变。",
    }
