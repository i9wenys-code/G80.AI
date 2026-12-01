"""Explicitly scoped removal of terminal full-episode job JSON, never generated media."""
import json,re
from app import full_episode

TERMINAL={'succeeded','completed','done','failed','cancelled'}

def inspect_jobs(con,projects,include):
    from app.project_purge import sha,ident
    ids={p['id'] for p in projects};names={p['name'] for p in projects}
    files=[];jobs=[];blocking=[];seen=set()
    root=full_episode.JOBS_ROOT.resolve()
    for path in sorted(full_episode.JOBS_ROOT.glob('*.json')):
        try:
            job=json.loads(path.read_text(encoding='utf-8'));spec=job.get('spec') or {}
            if not isinstance(job,dict) or not isinstance(spec,dict):raise ValueError()
        except (OSError,ValueError,AttributeError):
            blocking.append('存在无法读取的整集任务记录，不能确认归属，请先修复记录。');continue
        owner=spec.get('project_id');name=spec.get('project_name')
        if owner is not None and not isinstance(owner,str) or name is not None and not isinstance(name,str):
            blocking.append('整集任务归属字段损坏，请先修复记录。');continue
        if owner not in ids and not (not owner and name in names):continue
        jid=job.get('job_id')
        if not isinstance(jid,str) or not isinstance(job.get('status'),str):
            blocking.append('整集任务编号或状态字段损坏，请先修复记录。');continue
        seen.add(jid)
        jobs.append({'job_id':jid,'title':str(job.get('title') or ''),'status':job.get('status'),'name':path.name})
        if not include:continue
        if not owner and con.execute('SELECT COUNT(*) FROM projects WHERE name=?',(name,)).fetchone()[0]!=1:
            blocking.append('整集任务仅按同名项目关联，归属不唯一，不能清理。');continue
        if not isinstance(jid,str) or not re.fullmatch(r'full-\d{8}T\d{6}Z-[0-9a-f]{6}',jid) or path.name!=jid+'.json':
            blocking.append('整集任务文件编号不匹配，不能安全清理。');continue
        if path.is_symlink() or root not in path.resolve().parents:
            blocking.append('整集任务路径越界或为链接，不能清理。');continue
        cached=full_episode._JOBS.get(jid)
        if jid in full_episode._ACTIVE or job.get('status') not in TERMINAL or cached and cached.get('status') not in TERMINAL:
            blocking.append('整集任务尚未结束，请完成或取消任务后重新检查。');continue
        if cached is not None and cached!=job:
            blocking.append('整集任务内存状态与文件不一致，请重新检查或重启后再清理。');continue
        # Retain batch/task references rather than silently orphaning their histories.
        for table, in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            columns={r[1] for r in con.execute(f'PRAGMA table_info({ident(table)})')}
            checks=[c for c in columns if c in ('job_id','full_episode_job_id') or table in ('tasks','batch_items') and c in ('payload','result','result_json','spec','spec_json')]
            if any(con.execute(f'SELECT 1 FROM {ident(table)} WHERE instr(CAST({ident(c)} AS TEXT),?)>0 LIMIT 1',(jid,)).fetchone() for c in checks):
                blocking.append(f'整集任务仍被{table}记录引用，保留任务文件。')
        files.append({'name':path.name,'bytes':path.stat().st_size,'sha256':sha(path),'kind':'episode_job','job_id':jid})
    for jid,job in list(full_episode._JOBS.items()):
        spec=job.get('spec') or {}
        if (spec.get('project_id') in ids or not spec.get('project_id') and spec.get('project_name') in names) and jid not in seen:
            blocking.append('存在仅驻留内存或缺少文件的整集任务，无法完整备份，请重新检查。')
    if jobs and not include:blocking.append('项目有关联整集任务；在「整集任务清理」区域勾选纳入清理，生成媒体将保留。')
    return jobs,files,blocking

def source_file(item):
    from app import project_files
    root=full_episode.JOBS_ROOT if item.get('kind')=='episode_job' else project_files.RELEASE_ROOT
    path=root/item['name']
    if path.is_symlink() or root.resolve() not in path.resolve().parents:raise OSError('Cleanup path outside allowed root')
    return path

def archive_name(item):
    return ('full_episode/jobs/' if item.get('kind')=='episode_job' else 'versions/')+item['name']
