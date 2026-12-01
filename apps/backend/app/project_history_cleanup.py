"""Explicit Agent/review history registry. Unknown production formats remain protected."""
import json
import psutil

TABLES=('agent_avatar_jobs','semantic_review_jobs','semantic_review_segments','semantic_review_attempts','semantic_review_actions',
        'audio_review_jobs','lip_review_jobs','lip_repair_jobs','review_hub_reports','review_hub_events','review_hub_actions',
        'continuity_review_jobs','continuity_review_events','continuity_review_actions')
ACTIVE={'queued','running','processing','pending','cancelling','needs_attention'}
AGENT_TABLES=('agent_runs','agent_steps','agent_events','agent_media_links','agent_handoffs','agent_video_reviews')

def inspect(con,pids,rows,include):
    from app.project_purge import marks,ident
    present={t for t in TABLES+AGENT_TABLES if rows.get(t)};blocked=[];tasks=[]
    if not present:return tasks,blocked
    if not include:return tasks,['项目有Agent或审片历史，请在「Agent与审片历史清理」区域明确纳入；其他生产格式继续受保护。']
    for table in present:
        for row in rows[table]:
            if row.get('status') in ACTIVE:blocked.append('Agent或审片历史中仍有活动／结果未知的任务，请先完成、取消或核对。')
            if row.get('helper_pid') and psutil.pid_exists(row['helper_pid']):blocked.append('审片执行进程编号仍存在，请核对原进程结束后重试。')
    owned={r['id'] for t in TABLES+('agent_runs','agent_steps') for r in rows.get(t,[])}
    task_ids={r['task_id'] for t in TABLES+('agent_steps',) for r in rows.get(t,[]) if r.get('task_id')}
    for table, in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        cols={r[1] for r in con.execute(f'PRAGMA table_info({ident(table)})')}
        for column in ('run_id','job_id','segment_id','report_id','task_id'):
            ids=task_ids if column=='task_id' else owned
            if not ids or column not in cols:continue
            found=con.execute(f'SELECT * FROM {ident(table)} WHERE {ident(column)} IN ({marks(ids)})',list(ids)).fetchall()
            if any(table not in TABLES+('agent_steps','agent_events','agent_media_links','agent_handoffs','agent_video_reviews') or 'project_id' not in cols or r['project_id'] not in pids for r in found):blocked.append(f'{table}存在跨项目或未分类的历史引用，请先核对。')
    for row in con.execute('SELECT * FROM tasks'):
        if row['id'] in task_ids:
            if row['status'] not in ('succeeded','failed','cancelled') and not (row['task_type']=='manual_rework' and row['status']=='planned'):blocked.append('关联任务尚未停止，不能清理历史。')
            else:tasks.append(dict(row))
        else:
            try:payload=json.loads(row['payload'])
            except (ValueError,TypeError):continue
            def refs(v):
                if isinstance(v,dict):return any(refs(x) for x in v.values())
                if isinstance(v,list):return any(refs(x) for x in v)
                return isinstance(v,str) and v in owned
            if refs(payload):blocked.append('其他通用任务仍引用待清理历史，保留项目。')
    return tasks,blocked
