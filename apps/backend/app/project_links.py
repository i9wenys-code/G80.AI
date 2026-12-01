"""项目归属：把「只认项目名」的两张表补上 project_id。

为什么要有它：`editor_timelines`（剪辑时间轴）和 `quality_reviews`（质检报告）是
全系统仅剩的两张只存 `project_name` 的表。项目一改名，这两类历史记录就立刻变成
孤儿——列表里还在，点进项目却看不到，回收站判定也认不出归属。

策略是「加列 + 双写 + 读时优先 ID」：
- 新写入的行同时落 `project_id` 和 `project_name`，二者的组合是自洽的；
- 读取时 `project_id` 命中就按 ID，老行（project_id 为空）才退回按名字匹配，
  且只有在名字唯一时才认，避免两个同名项目互相串数据；
- 不做一次性回填迁移：老行没有 ID 也没关系，按名字的退路一直在。
"""
from __future__ import annotations

from typing import Any

LINKED_TABLES = ("editor_timelines", "quality_reviews")


def _columns(con, table: str) -> set[str]:
    return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}


def init_tables(con=None) -> None:
    """补 project_id 列。老库升级与新建库都走这里，可重复执行。"""
    own = con is None
    if own:
        from app.main import connect
        con = connect()
    try:
        existing = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for table in LINKED_TABLES:
            if table not in existing:
                continue
            if "project_id" not in _columns(con, table):
                con.execute(f"ALTER TABLE {table} ADD COLUMN project_id TEXT")
    finally:
        if own:
            con.close()


def is_unique_name(con, name: str) -> bool:
    """名字能当归属线索的前提是它只对应一个项目。"""
    return bool(name) and con.execute(
        "SELECT COUNT(*) FROM projects WHERE name=?", (name,)).fetchone()[0] == 1


def resolve_project_id(con, project_id: Any, project_name: Any) -> str | None:
    """把请求里的项目归属定成一个 id；认不出就返回 None（老行照旧按名字读）。"""
    pid = str(project_id or "").strip()
    if pid and con.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
        return pid
    name = str(project_name or "").strip()
    if not name or not is_unique_name(con, name):
        # 同名项目不止一个时不敢猜，宁可留空让界面按名字显示。
        return None
    return con.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()[0]


def owned_by(con, table: str, project_id: str, project_name: str | None) -> list[Any]:
    """按「ID 优先、名字兜底」读一张表里属于该项目的行。

    兜底查询明确排除已有 project_id 的行，否则项目改名后旧名会被另一个
    项目占用时，两边会同时读到同一条记录。
    """
    columns = _columns(con, table)
    if "project_id" not in columns:
        return []
    sql = f"SELECT * FROM {table} WHERE project_id=?"
    params: list[Any] = [project_id]
    name = str(project_name or "").strip()
    if name and "project_name" in columns and is_unique_name(con, name):
        sql += " OR (project_id IS NULL AND project_name=?)"
        params.append(name)
    sql += " ORDER BY rowid"
    return con.execute(sql, params).fetchall()


def count_owned(con, table: str, project_id: str, project_name: str | None) -> int:
    return len(owned_by(con, table, project_id, project_name))
