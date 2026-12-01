"""Restore cleanup bundles into new isolated folders; never replace live application data."""
import hashlib,json,re,shutil,sqlite3,stat,uuid,zipfile
from pathlib import Path
from contextlib import closing
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel
from app import project_purge as purge,backup_center as backup
from app.main import now

router=APIRouter(prefix='/api/v1/project-recycle/purge-backups',tags=['restore-drill'])
def operation(operation_id):
    if not re.fullmatch(r'purge-[0-9a-f]{32}',operation_id):raise HTTPException(400,'备份操作编号无效')
    root=purge.BACKUP_ROOT;folder=root/operation_id
    if root.is_symlink() or root.is_junction() or folder.is_symlink() or folder.is_junction():raise HTTPException(409,'备份目录不能是链接')
    if not folder.is_dir():raise HTTPException(404,'没有这个清理备份')
    return folder

@router.get('')
def listing():
    result=[]
    for folder in sorted(purge.BACKUP_ROOT.glob('purge-*'),reverse=True):
        try:
            folder=operation(folder.name);journal=json.loads((folder/'journal.json').read_text(encoding='utf-8'));bundle=folder/'backup.zip'
            if not bundle.is_file() or bundle.is_symlink():continue
            result.append({'id':folder.name,'bytes':bundle.stat().st_size,'project_ids':journal['plan']['project_ids'],'completed':(folder/'completed.json').is_file(),'sha256':journal['backup_sha256']})
        except (OSError,ValueError,KeyError,HTTPException):continue
    return {'items':result[:100],'notice':'只提供新目录内隔离恢复演练，不覆盖当前数据库、不启动恢复出的任务。'}

def destination(name):
    if name=='database.db':return backup.DB_REL
    if name.startswith('versions/'):rel='project_file_releases/'+name[len('versions/'):]
    elif name.startswith('application/'):rel=name[len('application/'):]
    elif name.startswith('full_episode/jobs/'):rel=name
    else:raise ValueError('备份包含未知恢复路径')
    backup._assert_allowed_rel(rel)
    if len(Path(rel).parts)<2:raise ValueError('恢复文件路径缺少文件名')
    return rel

class Request(BaseModel):
    confirmed:bool=False

@router.post('/{operation_id}/restore-drill')
def drill(operation_id:str,body:Request):
    if not body.confirmed:raise HTTPException(400,'请确认仅恢复到独立目录，不替换当前数据')
    folder=operation(operation_id);bundle=folder/'backup.zip';result=None
    try:
        journal=json.loads((folder/'journal.json').read_text(encoding='utf-8'))
        if bundle.is_symlink() or purge.sha(bundle)!=journal['backup_sha256']:raise ValueError('清理备份整体校验失败')
        with zipfile.ZipFile(bundle) as z:
            infos=z.infolist()
            if any(i.is_dir() for i in infos):raise ValueError('备份应只包含清单中的文件条目')
            if len(infos)>100000 or sum(i.file_size for i in infos)>50*1024**3:raise ValueError('备份超过演练范围，未展开')
            if len({i.filename.casefold() for i in infos})!=len(infos) or z.testzip():raise ValueError('备份条目重复或CRC失败')
            if any(stat.S_ISLNK(i.external_attr>>16) for i in infos):raise ValueError('备份含链接条目')
            manifest=json.loads(z.read('manifest.json'));entries=manifest['files']
            if set(i.filename for i in infos)!={'manifest.json',*(i['path'] for i in entries)}:raise ValueError('备份条目与清单不一致')
            if manifest['project_ids']!=journal['plan']['project_ids'] or not any(i['path']=='database.db' for i in entries):raise ValueError('项目范围不一致或缺少数据库')
            mapped={}
            for entry in entries:
                rel=destination(entry['path']).casefold()
                if rel in mapped and mapped[rel]!=entry['sha256']:raise ValueError('多个备份条目恢复到同一路径但内容冲突')
                mapped[rel]=entry['sha256']
                with z.open(entry['path']) as f:
                    if hashlib.file_digest(f,'sha256').hexdigest()!=entry['sha256']:raise ValueError('备份条目SHA256不符')
            drills=purge.BACKUP_ROOT/'_restore_drills'
            if drills.is_symlink() or drills.is_junction():raise ValueError('演练目录为链接')
            drills.mkdir(parents=True,exist_ok=True)
            if shutil.disk_usage(drills).free<sum(i.file_size for i in infos)+64*1024**2:raise ValueError('隔离演练可用空间不足')
            result=drills/('drill-'+uuid.uuid4().hex);result.mkdir()
            for entry in entries:
                rel=destination(entry['path']);target=backup.checked_path(result,rel)
                if target.exists():continue
                target.parent.mkdir(parents=True,exist_ok=True)
                with z.open(entry['path']) as src,target.open('xb') as dst:shutil.copyfileobj(src,dst)
                if purge.sha(target)!=entry['sha256']:raise ValueError('隔离恢复后文件校验失败')
        with closing(sqlite3.connect('file:'+(result/backup.DB_REL).as_posix()+'?mode=ro',uri=True)) as con:
            if con.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('恢复数据库完整性失败')
            if con.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('恢复数据库存在外键错误')
            counts={t:con.execute(f'SELECT COUNT(*) FROM {purge.ident(t)}').fetchone()[0] for t, in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            for pid in manifest['project_ids']:
                if not con.execute('SELECT 1 FROM projects WHERE id=?',(pid,)).fetchone() or not con.execute('SELECT 1 FROM project_recycle_bin WHERE project_id=?',(pid,)).fetchone():raise ValueError('恢复项目或回收状态缺失')
        report={'status':'isolated_restore_verified','created_at':now(),'backup_id':operation_id,'directory':str(result),'backup_sha256':journal['backup_sha256'],'files_verified':len(mapped),'project_ids':manifest['project_ids'],'table_counts':counts,'live_data_replaced':False,'tasks_started':False,'scope':'校验隔离恢复文件与数据库；不代表媒体艺术质量合格，也不自动恢复本机绝对模型路径'}
        (result/'drill-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');return report
    except (OSError,RuntimeError,ValueError,KeyError,TypeError,zipfile.BadZipFile,sqlite3.Error) as exc:
        if result is not None:(result/'drill-failed.json').write_text(json.dumps({'status':'failed','reason':str(exc)},ensure_ascii=False),encoding='utf-8')
        raise HTTPException(409,'隔离恢复未通过，当前工作台未被替换：'+str(exc)) from exc
