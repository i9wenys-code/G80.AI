"""Cross-process admission for workbench GPU calls; never interrupts external jobs."""
import errno,functools,json,os,socket,sys,threading,time,urllib.error,uuid
from contextlib import contextmanager
from fastapi import APIRouter,HTTPException
from pydantic import BaseModel
from app.data_paths import DATA_ROOT

ROOT=DATA_ROOT/'compute_coordinator'
_local=threading.local()
router=APIRouter(prefix='/api/v1/compute',tags=['compute'])

class Busy(HTTPException):
    def __init__(self,message):super().__init__(409,message)

def read(name):
    try:return json.loads((ROOT/name).read_text(encoding='utf-8'))
    except FileNotFoundError:return None
    except (OSError,ValueError):return {'state':'uncertain','reason':'协调记录无法读取，需人工核对。'}

def write(name,data):
    ROOT.mkdir(parents=True,exist_ok=True)
    target=ROOT/name;tmp=ROOT/(name+'.'+uuid.uuid4().hex+'.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(tmp,target)

def lock():
    ROOT.mkdir(parents=True,exist_ok=True)
    f=(ROOT/'gpu.lock').open('a+b')
    try:
        f.seek(0,2)
        if f.tell()==0:f.write(b'0');f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return f
    except (OSError,BlockingIOError):f.close();return None

def unlock(f):
    try:
        f.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_UN)
    finally:f.close()

def uncertain(exc):
    reason=exc.reason if isinstance(exc,urllib.error.URLError) else exc
    if isinstance(reason,(ConnectionRefusedError,socket.gaierror)) or getattr(reason,'errno',None)==errno.ECONNREFUSED or getattr(reason,'winerror',None)==10061:return False
    return isinstance(exc,(TimeoutError,ConnectionError)) or isinstance(exc,urllib.error.URLError) and not isinstance(exc,urllib.error.HTTPError) or isinstance(exc,urllib.error.HTTPError) and exc.code>=500 or bool(getattr(exc,'uncertain',False))

@contextmanager
def guard(family,operation):
    if getattr(_local,'depth',0):
        if read('uncertain.json'):raise Busy('本次流程已有结果未知的GPU请求，未启动后续生成，请先核对服务端。')
        _local.depth+=1
        try:yield
        except BaseException as exc:
            if uncertain(exc):write('uncertain.json',{**_local.owner,'state':'uncertain','reason':type(exc).__name__,'at':time.time()})
            raise
        finally:_local.depth-=1
        return
    f=lock()
    if f is None:
        info=read('owner.json') or {}
        raise Busy('本机GPU正由其他工作台任务使用：'+str(info.get('operation','生成任务'))+'；请等待，不会自动改用云端。')
    owner={'family':family,'operation':operation,'pid':os.getpid(),'token':uuid.uuid4().hex,'started_at':time.time(),'state':'active'}
    entered=False
    try:
        previous=read('owner.json')
        if read('uncertain.json') or previous and previous.get('state') in ('active','uncertain'):
            raise Busy('上次GPU请求结果未知或执行器已退出。请到GPU显存调度核对服务端任务并解除保留，未发起新请求。')
        write('owner.json',owner);_local.depth=1;_local.owner=owner;entered=True
        try:yield
        except BaseException as exc:
            if uncertain(exc):write('uncertain.json',{**owner,'state':'uncertain','reason':type(exc).__name__,'at':time.time()})
            raise
    finally:
        if entered:
            _local.depth=0
            try:write('owner.json',{**owner,'state':'uncertain' if read('uncertain.json') else 'idle','finished_at':time.time()})
            finally:unlock(f)
        else:unlock(f)

def serialized(family,operation):
    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(*args,**kwargs):
            with guard(family,operation):return fn(*args,**kwargs)
        return wrapped
    return decorate

def wait_run(fn,family,operation,on_wait,cancelled,on_cancel):
    """Wait only for admission; never restart a function that has begun execution."""
    while True:
        if cancelled():return on_cancel()
        entered=False
        try:
            with guard(family,operation):
                entered=True
                return fn()
        except Busy as exc:
            if entered:raise
            on_wait(exc.detail);time.sleep(2)

@router.get('')
def status():
    f=lock();active=f is None
    owner=read('owner.json');unknown=read('uncertain.json')
    if f:unlock(f)
    return {'busy':active,'owner':owner,'requires_review':bool(unknown or not active and owner and owner.get('state') in ('active','uncertain')),
            'video_checks_active':len(getattr(sys.modules.get('app.video_review'),'_IN_PROGRESS',())),
            'uncertain':unknown,'scope':'工作台API与Worker发起的本地文本及ComfyUI请求；不接管其他软件或释放其模型。'}

class Reconcile(BaseModel):
    confirmed:bool=False
    service_idle_confirmed:bool=False

@router.post('/reconcile')
def reconcile(body:Reconcile):
    if not body.confirmed or not body.service_idle_confirmed:raise HTTPException(400,'请先确认模型服务端任务已经完成或停止；这里只解除保留，不会取消服务端任务。')
    f=lock()
    if f is None:raise Busy('仍有工作台任务持有GPU，不能解除。')
    try:
        previous=read('owner.json')
        # Preserve the evidence. Clearing this flag never sends interrupt/unload requests.
        fence=read('uncertain.json')
        if fence or previous and previous.get('state') in ('active','uncertain'):
            write('reconciled-'+uuid.uuid4().hex+'.json',{'previous':previous,'uncertain':fence,'at':time.time(),'service_idle_manually_confirmed':True})
        (ROOT/'uncertain.json').unlink(missing_ok=True)
        write('owner.json',{'state':'idle','finished_at':time.time(),'manually_reconciled':True})
    finally:unlock(f)
    return status()
