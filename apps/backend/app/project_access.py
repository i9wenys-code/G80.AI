"""Shared project lifecycle guard, independent of API startup and storage factories."""
from fastapi import HTTPException

def ensure_active(con,project_id):
    if project_id and con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_recycle_bin'").fetchone() and con.execute('SELECT 1 FROM project_recycle_bin WHERE project_id=?',(project_id,)).fetchone():
        raise HTTPException(410,'项目已移入回收站，请先恢复再加载或编辑。')
