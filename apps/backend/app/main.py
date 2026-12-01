from __future__ import annotations
import json, os, sys, shutil, sqlite3, uuid, subprocess, re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, BaseModel, Field

APP_NAME = "80era API"

from app.data_paths import DATA_ROOT, DB_PATH
from app import identity_embeddings as identity
DATA_ROOT.mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

def _migrate_legacy_data(root: Path) -> None:
    """首次以 exe 同目录 data 运行时，把旧 AppData 数据复制过来（不删除源文件）。"""
    if os.environ.get('80ERA_DATA_DIR','').strip():
        return  # An explicit data directory is intentional; never seed tests/new workspaces from private legacy data.
    legacy = Path.home() / "AppData" / "Local" / "80era"
    try:
        if legacy.resolve() == root.resolve() or not legacy.exists():
            return
    except OSError:
        return
    legacy_db = legacy / "database" / "80era.db"
    target_db = root / "database" / "80era.db"
    if not legacy_db.is_file() or target_db.exists():
        return
    try:
        target_db.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_db, target_db)
    except OSError:
        pass

_migrate_legacy_data(DATA_ROOT)

def now() -> str:
    return datetime.now(timezone.utc).isoformat()

def find_media_binary(name: str) -> str:
    """解析 ffmpeg/ffprobe：环境变量 > 本机已知路径 > PATH。

    本机把 FFmpeg 放在项目专用 Python 目录下，并未加入 PATH；只依赖 shutil.which
    会把已安装的工具误判为"未安装"，进而把正常媒体误报为技术质量故障。
    """
    env_key = "FFMPEG_EXECUTABLE" if name == "ffmpeg" else "FFPROBE_EXECUTABLE"
    override = os.environ.get(env_key, "")
    if override and Path(override).is_file():
        return override
    for base in (r"D:/python_80era/ffmpeg/bin", r"D:/_python_backup/ffmpeg_extract/ffmpeg-9.1-essentials_build/bin"):
        candidate = Path(base) / (name + ".exe")
        if candidate.is_file():
            return str(candidate)
    return name

class _AutoCloseConnection(sqlite3.Connection):
    """让 `with connect() as con:` 在退出时真正关闭文件句柄。

    sqlite3.Connection 的上下文管理器只提交/回滚事务，不会 close。在 Windows 上
    未关闭的连接会锁住 80era.db，导致备份恢复时的原子替换失败。
    """
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect():
    con = sqlite3.connect(DB_PATH, factory=_AutoCloseConnection)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con

def init_db():
    with connect() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS projects(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT DEFAULT 'drama',
          description TEXT DEFAULT '', status TEXT DEFAULT 'active',
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tasks(
          id TEXT PRIMARY KEY, task_type TEXT NOT NULL, status TEXT NOT NULL,
          execution_mode TEXT DEFAULT 'local', payload TEXT NOT NULL,
          result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS providers(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, execution_mode TEXT NOT NULL,
          enabled INTEGER NOT NULL DEFAULT 0, health_status TEXT DEFAULT 'unconfigured'
        );
        CREATE TABLE IF NOT EXISTS settings(
          key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS model_registry(
          id TEXT PRIMARY KEY, provider_id TEXT NOT NULL, name TEXT NOT NULL,
          modality TEXT NOT NULL, execution_mode TEXT NOT NULL, adapter TEXT NOT NULL,
          workflow_path TEXT, enabled INTEGER NOT NULL DEFAULT 1,
          description TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS continuity_characters(
          id TEXT PRIMARY KEY, data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS continuity_shots(
          id TEXT PRIMARY KEY, data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS media_assets(
          id TEXT PRIMARY KEY, filename TEXT NOT NULL, stored_name TEXT NOT NULL,
          mime_type TEXT NOT NULL, size_bytes INTEGER NOT NULL, purpose TEXT DEFAULT '',
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS quality_reviews(
          id TEXT PRIMARY KEY, project_id TEXT, project_name TEXT NOT NULL, status TEXT NOT NULL,
          report TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS quality_finding_states(
          id TEXT PRIMARY KEY, review_id TEXT NOT NULL, finding_id TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'open', task_id TEXT, note TEXT DEFAULT '',
          item_code TEXT DEFAULT '',
          updated_at TEXT NOT NULL, UNIQUE(review_id, finding_id)
        );
        CREATE TABLE IF NOT EXISTS editor_timelines(
          id TEXT PRIMARY KEY, project_id TEXT, project_name TEXT NOT NULL, data TEXT NOT NULL,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS voice_profiles(
          id TEXT PRIMARY KEY, data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS production_runs(
          id TEXT PRIMARY KEY, project_id TEXT, project_name TEXT NOT NULL,
          episode_name TEXT NOT NULL, execution_mode TEXT NOT NULL,
          status TEXT NOT NULL, workflow_version TEXT NOT NULL,
          steps TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS episode_pipelines(
          id TEXT PRIMARY KEY, project_name TEXT NOT NULL, episode_name TEXT NOT NULL,
          execution_mode TEXT NOT NULL, status TEXT NOT NULL, source_text TEXT DEFAULT '',
          stages TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS acceptance_runs(
          id TEXT PRIMARY KEY, project_name TEXT NOT NULL, episode_name TEXT NOT NULL,
          status TEXT NOT NULL, execution_mode TEXT NOT NULL, payload TEXT NOT NULL,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS production_orchestrations(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, project_name TEXT NOT NULL,
          status TEXT NOT NULL, steps TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """)
        count=con.execute("SELECT COUNT(*) FROM providers").fetchone()[0]
        if count == 0:
            for row in [
              ("comfyui","ComfyUI","local",0,"unconfigured"),
              ("openai","OpenAI API","cloud",0,"unconfigured"),
              ("minimax","MiniMax API","cloud",0,"unconfigured"),
            ]:
                con.execute("INSERT INTO providers(id,name,execution_mode,enabled,health_status) VALUES(?,?,?,?,?)",row)
        model_count=con.execute("SELECT COUNT(*) FROM model_registry").fetchone()[0]
        if model_count == 0:
            ts=now()
            seeds=[
              ("comfyui-custom","comfyui","ComfyUI 自定义工作流","image_video_audio","local","comfyui",None,1,"通过 API-format workflow 执行；模型由 ComfyUI 工作流决定"),
              ("wan22-local","comfyui","Wan 2.2 TI2V-5B（本地工作流）","video","local","comfyui",None,1,"Wan 2.2 TI2V-5B fp16 首帧图生视频；需绑定匹配的 ComfyUI 工作流"),
              ("ltx-fast-local","comfyui","LTX Fast（本地工作流）","video","local","comfyui",None,1,"需用户配置匹配的 ComfyUI API 工作流"),
              ("gpt-image-cloud","openai","GPT Image（云端适配待配置）","image","cloud","openai_images",None,0,"需配置官方 API 能力、模型 ID 和授权；当前版本不执行图像生成"),
              ("minimax-video-cloud","minimax","MiniMax 视频（云端适配待配置）","video","cloud","minimax_video",None,0,"需按账号可用 API 产品配置适配器；当前版本不执行视频生成"),
            ]
            con.executemany("INSERT INTO model_registry(id,provider_id,name,modality,execution_mode,adapter,workflow_path,enabled,description,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
              [(a,b,c,d,e,f,g,h,i,ts,ts) for a,b,c,d,e,f,g,h,i in seeds])
        con.execute("INSERT OR IGNORE INTO settings(key,value,updated_at) VALUES(?,?,?)",
                    ("runtime_mode",json.dumps("local"),now()))

init_db()
# 剪辑时间轴与质检报告原来只存项目名：项目一改名就成孤儿。补 project_id 列（可重复执行）。
from app import project_links
with connect() as con:
    project_links.init_tables(con)
MEDIA_ROOT=DATA_ROOT/"media_uploads"
MEDIA_ROOT.mkdir(parents=True,exist_ok=True)
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """启动钩子：配置允许时在后台把 ComfyUI 拉起来，不阻塞 API 就绪。"""
    from app.comfy_service import autostart_in_background
    autostart_in_background()
    # 上次没跑完的批量补图：把「跑到一半」的那张标成结果未知，不假装成功也不自动重跑。
    try:
        from app.asset_image_batches import recover_interrupted
        recover_interrupted()
    except Exception as exc:  # noqa: BLE001  补图批次不该拦住后端启动
        print(f"[asset-image-batches] recover failed: {exc}", flush=True)
    yield


app=FastAPI(title=APP_NAME,version="0.44.0",lifespan=_lifespan)
# V2.0 模型中心：独立模块挂载，避免继续膨胀本文件（模型 CRUD + 工作流绑定 + 节点探测）
from app.model_center import router as model_center_router
app.include_router(model_center_router)
# 5 秒测试片一键闭环（文生图 → 配音 → FFmpeg 合成）
from app.quick_test import router as quick_test_router
app.include_router(quick_test_router)
# 一键备份与恢复：应用数据快照、完整性校验、隔离式回滚
from app.backup_center import router as backup_center_router
app.include_router(backup_center_router)
# 个人项目文件夹与素材归档规则（真实目录 + 清单，备份范围已同步覆盖）
from app.archive_center import router as archive_center_router
app.include_router(archive_center_router)
# Windows 本机环境检测（只读探测，兼容旧桌面代理契约）
from app.windows_environment import router as windows_environment_router
app.include_router(windows_environment_router)
# 启动器进程管理：API 自身由外部脚本拉起，此处只管理 Worker
from app.process_launcher import router as process_launcher_router
app.include_router(process_launcher_router)
# 6 镜整集模板：异步 Job + 逐镜真实产物 + 成片归档
from app.full_episode import router as full_episode_router
app.include_router(full_episode_router)
# 多项目 / 多集批量队列：并发放行、失败重试、整集流水线自动回填
from app.batch_production import router as batch_production_router, init_tables as init_batch_tables
init_batch_tables()
app.include_router(batch_production_router)
# 第五十一至五十三版能力桥接：工作站诊断、Provider 凭据、生产预检、MP4 验收。
# 必须在下方旧版 /providers/status 之前注册，以便由更完整的实现接管该路径。
from app.workstation_bridge import router as workstation_bridge_router, init_tables as init_workstation_tables
init_workstation_tables()
app.include_router(workstation_bridge_router)
# 第五十四阶段：5–10 镜头试生产（镜头级素材绑定 + 真实媒体链路 + ffprobe 验收）
from app.trial_production import router as trial_production_router
app.include_router(trial_production_router)
# 项目删除与合并：独立路由，避免继续膨胀 main.py；只重写真实数据库字段
from app.project_admin import router as project_admin_router
app.include_router(project_admin_router)
# 故事结构分析：真实调用已配置的 OpenAI 兼容接口；无配置时如实返回 no_provider，不伪造结果
from app.story_analysis import router as story_analysis_router
app.include_router(story_analysis_router)
from app.script_studio import router as script_studio_router
app.include_router(script_studio_router)
# 视觉资产库：全局/项目两级资产 + 不可覆盖版本 + 项目引用 + 镜头绑定记录（真实 SQLite 落盘）
from app.visual_assets import router as visual_assets_router, init_tables as init_visual_asset_tables
init_visual_asset_tables()
app.include_router(visual_assets_router)
# 云端出网统一入口：授权、限额、原样错误、调用记账（cloud_spend 表）
from app import cloud_adapters
cloud_adapters.init_tables()
# 分镜：真实模型拆镜 + 可持久化镜头清单（每镜稳定 id，供资产绑定与试生产引用）
from app.storyboards import router as storyboards_router, init_tables as init_storyboard_tables
init_storyboard_tables()
app.include_router(storyboards_router)
from app.project_files import router as project_files_router
app.include_router(project_files_router)
from app.project_lifecycle import router as project_lifecycle_router
app.include_router(project_lifecycle_router)
from app.director import router as director_router
app.include_router(director_router)
from app.project_workflow import router as project_workflow_router
app.include_router(project_workflow_router)
# 流程第 04 步：从已定稿的正文里抽角色/场景/道具候选，只读；建立资产要人点一下
from app.asset_extract import router as asset_extract_router
app.include_router(asset_extract_router)
# 项目参数表：画幅/宽高/帧率/目标时长/单镜均长/禁用元素的唯一来源（试生产、批量、剪辑都读它）
from app.project_spec import router as project_spec_router, init_tables as init_project_spec_tables, save_spec as save_project_spec
init_project_spec_tables()
app.include_router(project_spec_router)
from app.project_recycle import router as project_recycle_router
app.include_router(project_recycle_router)
from app.project_purge import router as project_purge_router
app.include_router(project_purge_router)
from app.agent_platform import router as agent_platform_router
app.include_router(agent_platform_router)
from app.compute_serial import router as compute_router
app.include_router(compute_router)
from app.project_media import router as project_media_router
app.include_router(project_media_router)
from app.video_review import router as video_review_router
app.include_router(video_review_router)
from app.local_avatar import router as local_avatar_router
app.include_router(local_avatar_router)
from app.semantic_review import router as semantic_review_router
app.include_router(semantic_review_router)
from app.audio_review import router as audio_review_router
app.include_router(audio_review_router)
from app.lip_review import router as lip_review_router
app.include_router(lip_review_router)
from app.lip_repair import router as lip_repair_router
app.include_router(lip_repair_router)
from app.lipsync_capability import router as lipsync_capability_router
app.include_router(lipsync_capability_router)
from app.continuity_review import router as continuity_review_router
app.include_router(continuity_review_router)
from app.project_restore_drill import router as project_restore_drill_router
app.include_router(project_restore_drill_router)
from app.review_hub import router as review_hub_router
app.include_router(review_hub_router)
from app.qc_checklist import router as qc_checklist_router
app.include_router(qc_checklist_router)
# D5：修改单视图——返工单本身还是 tasks 里的 manual_rework，这里补责任人/编号/帧级时间码。
from app.rework_orders import router as rework_orders_router
app.include_router(rework_orders_router)
# D6：交接确认单——只读汇总现有证据，排成带三级签字的清单，不新增任何状态。
from app.handoff_sheet import router as handoff_sheet_router
app.include_router(handoff_sheet_router)
# A5：资产定妆图生成——本地 ComfyUI 工作流或云端 OpenAI 兼容接口，写回资产仍走同一套锁定规则。
from app.asset_portrait import router as asset_portrait_router
app.include_router(asset_portrait_router)
# A7：图片档案——每张图一条记录（模型、提示词、参考图、版本、审核、锁定），
# 生成链路写进来，视频参考图按档案取。必须先于生成模块导入，生成完要顺手登记。
from app.asset_images import router as asset_images_router
app.include_router(asset_images_router)
# A8：图片资产总览——八类各多少张、哪类缺图、镜头缺哪些关键帧。只读盘点，不生成不改状态。
from app.asset_overview import router as asset_overview_router
app.include_router(asset_overview_router)
# A9：缺图批量补图——总览里「资产缺图」的一组排成队列串行生成。走单张生成的同一条链路，
# 产物照样一律 pending；锁定 / 待审核的资产按规则跳过，不替人做审核决定。
from app.asset_image_batches import router as asset_image_batches_router
app.include_router(asset_image_batches_router)
# A6：ComfyUI 本地服务——随工作台自动拉起 / 手动启停，状态如实探测（连不上就说连不上）。
# 自动启动挂在上面 FastAPI 的 lifespan 上，这里只挂接口。
from app.comfy_service import router as comfy_service_router
app.include_router(comfy_service_router)
app.mount("/media",StaticFiles(directory=str(MEDIA_ROOT)),name="media")
AUDIO_ROOT=DATA_ROOT/"audio"
AUDIO_ROOT.mkdir(parents=True,exist_ok=True)
app.mount("/audio",StaticFiles(directory=str(AUDIO_ROOT)),name="audio")
from app.local_guard import LOCAL_ORIGINS, LocalRequestGuard
app.add_middleware(CORSMiddleware,allow_origins=sorted(LOCAL_ORIGINS),allow_credentials=False,allow_methods=["*"],allow_headers=["*"])
app.add_middleware(LocalRequestGuard)

class ProjectCreate(BaseModel):
    name: str=Field(min_length=1,max_length=160)
    type: str="drama"
    description: str=""
    # 项目参数表：不填就落全站默认（9:16 / 768×1280 / 24fps），与旧行为一致。
    spec: dict[str,Any]|None=None

class RuntimeUpdate(BaseModel):
    # Cached desktop pages used the earlier default_execution_mode field.
    mode: str = Field(validation_alias=AliasChoices("mode", "default_execution_mode"))

class TaskCreate(BaseModel):
    task_type: str
    execution_mode: str="local"
    model_id: str|None=None
    provider_id: str|None=None
    confirm_cloud_cost: bool=False
    payload: dict[str,Any]=Field(default_factory=dict)

class AcceptanceCreate(BaseModel):
    project_name: str
    episode_name: str
    execution_mode: str="local"
    duration_seconds: int=5
    stages: list[str]=Field(default_factory=list)
    acceptance_profile: str="episode-e2e-v1"
    reference_media_id: str|None=None
    require_real_artifacts: bool=True
    confirm_cloud_cost: bool=False


def _gpu_config():
    defaults={"enabled":True,"reserve_vram_mb":1800,"max_gpu_utilization":95,"unknown_vram_policy":"queue"}
    with connect() as con:
        row=con.execute("SELECT value FROM settings WHERE key='gpu_scheduler_config'").fetchone()
    if row:
        try: defaults.update(json.loads(row["value"]))
        except Exception: pass
    return defaults

def _nvidia_smi_snapshot():
    import subprocess
    executable=os.environ.get("NVIDIA_SMI_EXECUTABLE","nvidia-smi")
    cmd=[executable,"--query-gpu=index,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu","--format=csv,noheader,nounits"]
    try:
        result=subprocess.run(cmd,capture_output=True,text=True,timeout=4,check=False)
        if result.returncode!=0: raise RuntimeError(result.stderr.strip() or "nvidia-smi returned non-zero")
        gpus=[]
        for line in result.stdout.splitlines():
            cols=[x.strip() for x in line.split(",")]
            if len(cols)<7: continue
            gpus.append({"index":int(cols[0]),"name":cols[1],"memory_total_mb":int(cols[2]),
              "memory_used_mb":int(cols[3]),"memory_free_mb":int(cols[4]),"utilization_percent":int(cols[5]),
              "temperature_c":int(cols[6])})
        return {"available":bool(gpus),"gpus":gpus,"error":None if gpus else "No NVIDIA GPU reported"}
    except Exception as exc:
        return {"available":False,"gpus":[],"error":str(exc)[:300]}


def _concurrency_config():
    defaults={"enabled":True,"max_workers":3,"max_gpu_concurrent":1,"max_cpu_concurrent":2}
    with connect() as con:
        row=con.execute("SELECT value FROM settings WHERE key='concurrency_scheduler_config'").fetchone()
    if row:
        try: defaults.update(json.loads(row["value"]))
        except Exception: pass
    return defaults

@app.get("/api/v1/concurrency/status")
def concurrency_status():
    cfg=_concurrency_config()
    with connect() as con:
        rows=con.execute("SELECT task_type,status,COUNT(*) AS n FROM tasks WHERE status IN ('queued','running') GROUP BY task_type,status").fetchall()
    counts={}
    for r in rows: counts[f"{r['task_type']}:{r['status']}"]=r["n"]
    return {"scheduler":cfg,"counts":counts,"policy":"GPU workflows and CPU/media tasks have separate concurrency limits."}

@app.put("/api/v1/concurrency/config")
def update_concurrency_config(body:dict[str,Any]):
    cfg=_concurrency_config()
    limits={"max_workers":(1,16),"max_gpu_concurrent":(1,4),"max_cpu_concurrent":(1,12)}
    if "enabled" in body: cfg["enabled"]=bool(body["enabled"])
    for key,(lo,hi) in limits.items():
        if key in body:
            value=int(body[key])
            if not lo<=value<=hi: raise HTTPException(400,f"{key} must be {lo}–{hi}")
            cfg[key]=value
    if cfg["max_gpu_concurrent"]>cfg["max_workers"] or cfg["max_cpu_concurrent"]>cfg["max_workers"]:
        raise HTTPException(400,"per-resource concurrency cannot exceed max_workers")
    with connect() as con:
        con.execute("INSERT INTO settings(key,value,updated_at) VALUES('concurrency_scheduler_config',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
          (json.dumps(cfg),now()))
    return {"scheduler":cfg}

@app.get("/api/v1/gpu/status")
def gpu_status():
    snap=_nvidia_smi_snapshot();cfg=_gpu_config()
    queued=running=0
    with connect() as con:
        queued=con.execute("SELECT COUNT(*) FROM tasks WHERE status='queued' AND task_type='comfyui_workflow'").fetchone()[0]
        running=con.execute("SELECT COUNT(*) FROM tasks WHERE status='running' AND task_type='comfyui_workflow'").fetchone()[0]
    return {**snap,"scheduler":cfg,"queued_gpu_tasks":queued,"running_gpu_tasks":running,
      "message":"实时硬件数据来自 nvidia-smi；未检测到 NVIDIA 工具时不会伪造显存数据。"}

@app.put("/api/v1/gpu/config")
def update_gpu_config(body:dict[str,Any]):
    cfg=_gpu_config()
    if "enabled" in body: cfg["enabled"]=bool(body["enabled"])
    if "reserve_vram_mb" in body:
        value=int(body["reserve_vram_mb"])
        if not 512<=value<=32768: raise HTTPException(400,"reserve_vram_mb must be 512–32768")
        cfg["reserve_vram_mb"]=value
    if "max_gpu_utilization" in body:
        value=int(body["max_gpu_utilization"])
        if not 10<=value<=100: raise HTTPException(400,"max_gpu_utilization must be 10–100")
        cfg["max_gpu_utilization"]=value
    if "unknown_vram_policy" in body:
        if body["unknown_vram_policy"] not in {"queue","allow"}: raise HTTPException(400,"unknown_vram_policy must be queue or allow")
        cfg["unknown_vram_policy"]=body["unknown_vram_policy"]
    with connect() as con:
        con.execute("INSERT INTO settings(key,value,updated_at) VALUES('gpu_scheduler_config',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
          (json.dumps(cfg),now()))
    return {"scheduler":cfg}

@app.get("/api/v1/health")
def health():
    return {"status":"ok","service":APP_NAME,"version":"0.54.0","database":"sqlite","timestamp":now()}

@app.get("/api/v1/projects")
def list_projects():
    with connect() as con:
        rows=con.execute("SELECT * FROM projects WHERE id NOT IN (SELECT project_id FROM project_recycle_bin) ORDER BY updated_at DESC").fetchall()
    return {"items":[dict(x) for x in rows]}

@app.post("/api/v1/projects")
def create_project(body:ProjectCreate):
    pid=str(uuid.uuid4()); ts=now()
    with connect() as con:
        con.execute("INSERT INTO projects(id,name,type,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (pid,body.name.strip(),body.type,body.description,ts,ts))
        # 规格非法时整笔建项目一起回滚：宁可让人改参数，也不要建出一个尺寸自相矛盾的项目。
        save_project_spec(con,pid,body.spec or {})
        # 回读整行：写规格会顺带刷新 projects.updated_at，返回建库时的时间戳会让
        # 「新建拿到的对象」和「之后读到的对象」永远对不上（回收站恢复后的比对就栽在这里）。
        row=con.execute("SELECT * FROM projects WHERE id=?",(pid,)).fetchone()
    return dict(row)

@app.get("/api/v1/providers")
def list_providers():
    with connect() as con:
        rows=con.execute("SELECT id,name,execution_mode,enabled,health_status FROM providers ORDER BY id").fetchall()
    return {"items":[{**dict(x),"enabled":bool(x["enabled"])} for x in rows]}

@app.get("/api/v1/models")
def list_models(modality:str|None=None,execution_mode:str|None=None):
    query="SELECT * FROM model_registry WHERE enabled=1"
    args=[]
    if modality:
        query+=" AND modality LIKE ?";args.append(f"%{modality}%")
    if execution_mode:
        query+=" AND execution_mode=?";args.append(execution_mode)
    query+=" ORDER BY execution_mode,provider_id,name"
    with connect() as con:
        rows=con.execute(query,args).fetchall()
    return {"items":[dict(x) for x in rows]}

@app.post("/api/v1/providers/{provider_id}/probe")
def probe_provider(provider_id:str):
    """Perform a bounded, non-billable connectivity probe where a safe health endpoint exists."""
    import urllib.request
    with connect() as con:
        row=con.execute("SELECT * FROM providers WHERE id=?",(provider_id,)).fetchone()
        cfg=con.execute(
            "SELECT base_url,default_model FROM provider_configs WHERE provider_id=?",
            (provider_id,),
        ).fetchone()
    if not row: raise HTTPException(404,"provider not found")
    if provider_id=="comfyui":
        base=os.environ.get("80ERA_COMFYUI_URL","http://127.0.0.1:8188").rstrip("/")
        url=base+"/system_stats"
        try:
            req=urllib.request.Request(url,headers={"Accept":"application/json"})
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req,timeout=4) as response:
                ok=200<=response.status<300
                result={"provider_id":provider_id,"reachable":ok,"status":"connected" if ok else "http_error","http_status":response.status,"endpoint":url}
        except Exception as exc:
            result={"provider_id":provider_id,"reachable":False,"status":"unreachable","endpoint":url,"reason":str(exc)[:240]}
    elif provider_id=="custom" and cfg and re.match(
        r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)",
        str(cfg["base_url"]).strip(),
    ):
        url=str(cfg["base_url"]).rstrip("/")+"/models"
        try:
            req=urllib.request.Request(url,headers={"Accept":"application/json"})
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req,timeout=8) as response:
                payload=json.loads(response.read(2*1024*1024).decode("utf-8"))
                models=[str(x["id"]) for x in payload.get("data",[])[:80]
                        if isinstance(x,dict) and x.get("id")]
                result={"provider_id":provider_id,"reachable":True,"status":"connected",
                        "http_status":response.status,"endpoint":url,"loopback":True,
                        "credential_required":False,"models":models,
                        "models_count":len(payload.get("data",[])),
                        "reason":"本机回环 OpenAI 兼容接口已连通，无需云端密钥。"}
        except Exception as exc:
            result={"provider_id":provider_id,"reachable":False,"status":"unreachable",
                    "endpoint":url,"loopback":True,"credential_required":False,
                    "reason":str(exc)[:240]}
    else:
        env={"openai":"OPENAI_API_KEY","minimax":"MINIMAX_API_KEY"}.get(provider_id)
        configured=bool(env and os.environ.get(env))
        result={"provider_id":provider_id,"reachable":False,"status":"credential_configured" if configured else "credentials_missing",
                "credential_configured":configured,
                "reason":"为避免误触发计费请求，本探测仅检查密钥是否配置；尚未执行远端 API 调用。"}
    with connect() as con:
        con.execute("UPDATE providers SET health_status=? WHERE id=?",(result["status"],provider_id))
    return result

@app.post("/api/v1/models/recommend")
def recommend_model(body:dict[str,Any]):
    modality=str(body.get("modality","")).strip().lower()
    preferred=str(body.get("preferred_mode","local")).strip().lower()
    if modality not in {"image","video","audio","text","image_video_audio"}:
        raise HTTPException(400,"modality must be image, video, audio, text or image_video_audio")
    if preferred not in {"local","cloud","hybrid"}:
        raise HTTPException(400,"preferred_mode must be local, cloud or hybrid")
    with connect() as con:
        rows=con.execute("SELECT * FROM model_registry WHERE enabled=1 AND (modality LIKE ? OR modality='image_video_audio') ORDER BY name",(f"%{modality}%",)).fetchall()
    env_map={"openai":"OPENAI_API_KEY","minimax":"MINIMAX_API_KEY"}
    candidates=[]
    for row in rows:
        item=dict(row)
        if item["execution_mode"]=="local":
            ready=bool(item.get("workflow_path")) if item["adapter"]=="comfyui" else False
            reason="已配置本地工作流" if ready else "需要配置本地工作流或对应运行适配器"
        else:
            env=env_map.get(item["provider_id"])
            ready=bool(env and os.environ.get(env))
            reason="凭据已配置；远端适配器仍需实现/验证" if ready else "缺少云端凭据"
        item["route_ready"]=ready
        item["readiness_note"]=reason
        candidates.append(item)
    rank={"local":0,"cloud":1} if preferred=="local" else {"cloud":0,"local":1}
    candidates.sort(key=lambda x:(rank.get(x["execution_mode"],2),not x["route_ready"],x["name"]))
    return {"modality":modality,"preferred_mode":preferred,"items":candidates,
            "note":"推荐结果仅根据注册信息、工作流路径和环境变量配置状态排序；不会启动推理或调用计费 API。"}

@app.get("/api/v1/models/{model_id}")
def get_model(model_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM model_registry WHERE id=?",(model_id,)).fetchone()
    if not row: raise HTTPException(404,"model not found")
    return dict(row)

@app.post("/api/v1/models/{model_id}/workflow")
def configure_model_workflow(model_id:str, body:dict[str,Any]):
    workflow=body.get("workflow")
    if not isinstance(workflow,dict) or not workflow:
        raise HTTPException(400,"workflow must be a non-empty ComfyUI API-format JSON object")
    with connect() as con:
        row=con.execute("SELECT * FROM model_registry WHERE id=?",(model_id,)).fetchone()
        if not row: raise HTTPException(404,"model not found")
        if row["execution_mode"]!="local" or row["adapter"]!="comfyui":
            raise HTTPException(400,"only local ComfyUI models accept workflow configuration")
        # Store workflow template as a local file; never store secrets in workflow metadata.
        from pathlib import Path
        workflow_dir=DATA_ROOT/"workflows";workflow_dir.mkdir(parents=True,exist_ok=True)
        path=workflow_dir/f"{model_id}.json"
        path.write_text(json.dumps(workflow,ensure_ascii=False,indent=2),encoding="utf-8")
        con.execute("UPDATE model_registry SET workflow_path=?,updated_at=? WHERE id=?",(str(path),now(),model_id))
    return {"model_id":model_id,"workflow_configured":True,"workflow_path":str(path)}

@app.post("/api/v1/models/route")
def plan_model_route(body:dict[str,Any]):
    model_id=body.get("model_id")
    requested_mode=body.get("execution_mode","local")
    if requested_mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"invalid execution_mode")
    with connect() as con:
        row=con.execute("SELECT * FROM model_registry WHERE id=? AND enabled=1",(model_id,)).fetchone()
    if not row: raise HTTPException(404,"enabled model not found")
    if requested_mode=="local" and row["execution_mode"]!="local":
        raise HTTPException(400,"selected model is not local")
    if requested_mode=="cloud" and row["execution_mode"]!="cloud":
        raise HTTPException(400,"selected model is not cloud")
    if row["execution_mode"]=="cloud":
        from app import cloud_adapters
        state=cloud_adapters.provider_state(row["provider_id"])
        kind={"image":"image","audio":"tts","tts":"tts","text":"text","video":None}.get(row["modality"])
        if not state.get("configured"):
            return {"accepted":False,"status":"blocked_provider_unconfigured","model_id":model_id,
                    "reason":(state.get("reason") or "云端 Provider 未配置")+"；当前不会发起计费请求。"}
        if kind is None:
            return {"accepted":False,"status":"blocked_adapter_not_implemented","model_id":model_id,
                    "reason":f"该 Provider 的「{row['modality']}」能力还没有适配器；当前不会发起计费请求。"}
        slot=state[kind]
        if not slot.get("supported"):
            return {"accepted":False,"status":"blocked_adapter_not_implemented","model_id":model_id,
                    "reason":(slot.get("reason") or f"该 Provider 没有兼容的 {kind} 适配器")+"；当前不会发起计费请求。"}
        return {"accepted":True,"status":"ready_for_cloud_adapter","model_id":model_id,
                "provider_id":row["provider_id"],"adapter":kind,"endpoint":slot["path"],
                "execution_mode":"cloud","requires_confirmation":True,
                "reason":"路由可用。真正发请求要带计费确认：语音走 /api/v1/voice/generate，图像走定妆图云端生成。"}
    if row["adapter"]=="comfyui" and not row["workflow_path"]:
        return {"accepted":False,"status":"blocked_workflow_missing","model_id":model_id,"reason":"请先配置此模型的 ComfyUI API-format workflow。"}
    return {"accepted":True,"status":"ready_for_local_worker","model_id":model_id,"provider_id":row["provider_id"],"execution_mode":"local"}

@app.get("/api/v1/settings/runtime")
def get_runtime():
    with connect() as con:
        row=con.execute("SELECT value FROM settings WHERE key='runtime_mode'").fetchone()
    mode = json.loads(row["value"]) if row else "local"
    return {"mode":mode,"default_execution_mode":mode}

@app.put("/api/v1/settings/runtime")
def set_runtime(body:RuntimeUpdate):
    if body.mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"mode must be local, cloud or hybrid")
    with connect() as con:
        con.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    ("runtime_mode",json.dumps(body.mode),now()))
    return {"mode":body.mode,"default_execution_mode":body.mode}

@app.get("/api/v1/tasks")
def list_tasks(limit:int=50):
    with connect() as con:
        rows=con.execute("SELECT id,task_type,status,execution_mode,created_at,updated_at,error,result FROM tasks ORDER BY created_at DESC LIMIT ?",(min(max(limit,1),200),)).fetchall()
    return {"items":[{**dict(x),"result":json.loads(x["result"]) if x["result"] else None} for x in rows]}

@app.get("/api/v1/tasks/{task_id}")
def get_task(task_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM tasks WHERE id=?",(task_id,)).fetchone()
    if not row: raise HTTPException(404,"task not found")
    item=dict(row);item["payload"]=json.loads(item["payload"]);item["result"]=json.loads(item["result"]) if item["result"] else None
    return item

@app.post("/api/v1/tasks")
def create_task(body:TaskCreate):
    if body.task_type=='agent_proposal':raise HTTPException(400,'Agent任务必须从Agent制作中心提交，以保留审批、预算与输入版本。')
    if body.execution_mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"invalid execution_mode")
    if body.execution_mode in {"cloud","hybrid"} and not body.confirm_cloud_cost:
        raise HTTPException(400,"Cloud cost and data-transfer confirmation is required")
    payload=dict(body.payload)
    if payload.get('project_id'):
        from app.project_access import ensure_active
        with connect() as con:ensure_active(con,payload['project_id'])
    if body.model_id:
        with connect() as con:
            model=con.execute("SELECT * FROM model_registry WHERE id=? AND enabled=1",(body.model_id,)).fetchone()
        if not model: raise HTTPException(404,"enabled model not found")
        if model["execution_mode"]=="cloud":
            # 云端不再走通用任务队列：各能力有自己的接口（语音 /voice/generate、图像 / 定妆图）。
            from app import cloud_adapters
            state=cloud_adapters.provider_state(model["provider_id"])
            kind={"image":"image","audio":"tts","tts":"tts","text":"text"}.get(model["modality"])
            slot=state.get(kind or "",{})
            if kind and slot.get("supported") and state.get("configured"):
                raise HTTPException(400,f"云端 {kind} 不走通用任务队列；已配置好 {state['name']}"
                                        f"（{state['base_url']}），请用对应接口发起，以便逐次确认计费。")
            raise HTTPException(400,(slot.get("reason") or state.get("reason")
                                     or f"该 Provider 的 {model['modality']} 能力没有可用适配器")
                                +"；没有发送请求，也没有产生费用。")
        if model["execution_mode"]!="local": raise HTTPException(400,"model execution mode mismatch")
        if body.task_type=="comfyui_workflow" and not payload.get("workflow") and model["workflow_path"]:
            payload["workflow"]=json.loads(Path(model["workflow_path"]).read_text(encoding="utf-8"))
        payload["model_id"]=body.model_id
        payload["provider_id"]=model["provider_id"]
    if body.task_type=="comfyui_workflow" and not isinstance(payload.get("workflow"),dict):
        raise HTTPException(400,"comfyui_workflow requires a configured model workflow or payload.workflow")
    tid=str(uuid.uuid4());ts=now()
    with connect() as con:
        con.execute("INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (tid,body.task_type,"queued",body.execution_mode,json.dumps(payload,ensure_ascii=False),ts,ts))
    return {"id":tid,"task_type":body.task_type,"status":"queued","execution_mode":body.execution_mode,"created_at":ts,
            "message":"任务已登记。启动 80era Worker 后执行；当前仅 comfyui_workflow 类型由 Worker 支持。"}


SUPPORTED_ORCHESTRATION_TASKS={"comfyui_workflow","piper_tts","ffmpeg_render"}

def _refresh_orchestration_status(con, run_id:str):
    row=con.execute("SELECT * FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
    if not row: return
    steps=json.loads(row["steps"])
    statuses=[x.get("status","pending") for x in steps]
    if row["status"] in {"paused","cancelled"}: return
    if statuses and all(x=="succeeded" for x in statuses): status="completed"
    elif any(x=="failed" for x in statuses): status="failed"
    elif any(x in {"queued","running"} for x in statuses): status="running"
    else: status="running"
    con.execute("UPDATE production_orchestrations SET status=?,updated_at=? WHERE id=?",(status,now(),run_id))

@app.post("/api/v1/orchestrations")
def create_orchestration(body:dict[str,Any]):
    name=str(body.get("name","")).strip()
    project=str(body.get("project_name","")).strip()
    raw=body.get("steps")
    if not name or not project: raise HTTPException(400,"name and project_name are required")
    if not isinstance(raw,list) or not raw or len(raw)>100: raise HTTPException(400,"steps must contain 1–100 entries")
    ids=set();steps=[]
    for item in raw:
        if not isinstance(item,dict): raise HTTPException(400,"each step must be an object")
        sid=str(item.get("id","")).strip()
        task_type=str(item.get("task_type","")).strip()
        if not sid or sid in ids: raise HTTPException(400,"step id missing or duplicated")
        if task_type not in SUPPORTED_ORCHESTRATION_TASKS: raise HTTPException(400,f"unsupported worker task_type: {task_type}")
        deps=item.get("depends_on",[])
        if not isinstance(deps,list) or any(not isinstance(x,str) for x in deps): raise HTTPException(400,f"invalid dependencies for {sid}")
        payload=item.get("payload",{})
        if not isinstance(payload,dict): raise HTTPException(400,f"payload for {sid} must be an object")
        ids.add(sid);steps.append({"id":sid,"name":str(item.get("name") or sid),"task_type":task_type,
          "depends_on":deps,"payload":payload,"status":"pending","task_id":None,"error":None})
    byid={x["id"]:x for x in steps}
    for step in steps:
        if any(dep not in byid for dep in step["depends_on"]): raise HTTPException(400,f"unknown dependency in {step['id']}")
        if step["id"] in step["depends_on"]: raise HTTPException(400,f"self dependency in {step['id']}")
    # DAG cycle detection
    visiting=set();visited=set()
    def visit(sid):
        if sid in visiting: raise HTTPException(400,"dependency cycle detected")
        if sid in visited:return
        visiting.add(sid)
        for dep in byid[sid]["depends_on"]:visit(dep)
        visiting.remove(sid);visited.add(sid)
    for sid in byid:visit(sid)
    rid=str(uuid.uuid4());ts=now()
    with connect() as con:
        con.execute("INSERT INTO production_orchestrations(id,name,project_name,status,steps,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
          (rid,name,project,"running",json.dumps(steps,ensure_ascii=False),ts,ts))
    return {"id":rid,"name":name,"project_name":project,"status":"running","steps":steps,
      "message":"生产计划已建立。调度器只会在依赖完成后派发受支持的本地 Worker 任务。"}

@app.get("/api/v1/orchestrations")
def list_orchestrations(limit:int=50):
    with connect() as con:
        rows=con.execute("SELECT * FROM production_orchestrations ORDER BY created_at DESC LIMIT ?",(min(max(limit,1),100),)).fetchall()
    return {"items":[{"id":r["id"],"name":r["name"],"project_name":r["project_name"],"status":r["status"],
      "steps":json.loads(r["steps"]),"created_at":r["created_at"],"updated_at":r["updated_at"]} for r in rows]}

@app.get("/api/v1/orchestrations/{run_id}")
def get_orchestration(run_id:str):
    with connect() as con: row=con.execute("SELECT * FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
    if not row: raise HTTPException(404,"orchestration not found")
    return {**dict(row),"steps":json.loads(row["steps"])}


@app.put("/api/v1/orchestrations/{run_id}/steps/{step_id}")
def update_orchestration_step(run_id:str,step_id:str,body:dict[str,Any]):
    payload=body.get("payload")
    if not isinstance(payload,dict): raise HTTPException(400,"payload must be an object")
    with connect() as con:
        row=con.execute("SELECT * FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
        if not row: raise HTTPException(404,"orchestration not found")
        if row["status"] not in {"running","paused"}: raise HTTPException(409,"plan is not editable")
        steps=json.loads(row["steps"]);found=False
        for st in steps:
            if st["id"]==step_id:
                if st["status"]!="pending": raise HTTPException(409,"only pending steps can be edited")
                st["payload"]=payload;found=True;break
        if not found: raise HTTPException(404,"step not found")
        con.execute("UPDATE production_orchestrations SET steps=?,updated_at=? WHERE id=?",(json.dumps(steps,ensure_ascii=False),now(),run_id))
    return {"id":run_id,"step_id":step_id,"saved":True}

@app.post("/api/v1/orchestrations/{run_id}/{action}")
def orchestration_action(run_id:str,action:str):
    if action not in {"pause","resume","cancel","dispatch"}: raise HTTPException(400,"unsupported action")
    with connect() as con:
        row=con.execute("SELECT * FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
        if not row: raise HTTPException(404,"orchestration not found")
        steps=json.loads(row["steps"]);status=row["status"]
        if action=="pause":
            if status not in {"running"}: raise HTTPException(409,"only running plans can be paused")
            status="paused"
        elif action=="resume":
            if status!="paused": raise HTTPException(409,"only paused plans can be resumed")
            status="running"
        elif action=="cancel":
            if status in {"completed","cancelled"}: raise HTTPException(409,"plan already finished")
            status="cancelled"
            for st in steps:
                if st["status"] in {"pending","queued"}:st["status"]="cancelled"
                if st.get("task_id"):
                    con.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=? AND status='queued'",(now(),st["task_id"]))
        con.execute("UPDATE production_orchestrations SET status=?,steps=?,updated_at=? WHERE id=?",
          (status,json.dumps(steps,ensure_ascii=False),now(),run_id))
    if action=="dispatch":
        return dispatch_orchestration(run_id)
    return {"id":run_id,"status":status,"steps":steps}

@app.post("/api/v1/orchestrations/{run_id}/dispatch")
def dispatch_orchestration(run_id:str):
    created=[]
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT * FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
        if not row: raise HTTPException(404,"orchestration not found")
        if row["status"]!="running": raise HTTPException(409,"plan must be running to dispatch")
        steps=json.loads(row["steps"]);byid={x["id"]:x for x in steps}
        for st in steps:
            if st["status"]!="pending":continue
            if all(byid[d]["status"]=="succeeded" for d in st["depends_on"]):
                payload=dict(st["payload"]);payload["orchestration_id"]=run_id;payload["orchestration_step_id"]=st["id"]
                tid=str(uuid.uuid4());ts=now()
                con.execute("INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                  (tid,st["task_type"],"queued","local",json.dumps(payload,ensure_ascii=False),ts,ts))
                st["status"]="queued";st["task_id"]=tid;created.append({"step_id":st["id"],"task_id":tid,"task_type":st["task_type"]})
        con.execute("UPDATE production_orchestrations SET steps=?,updated_at=? WHERE id=?",(json.dumps(steps,ensure_ascii=False),now(),run_id))
        _refresh_orchestration_status(con,run_id)
    return {"id":run_id,"dispatched":created,"count":len(created),"message":"仅派发当前依赖已满足的步骤；任务完成后需再次调度以释放后续步骤。"}

@app.get("/api/v1/acceptance/runs")
def acceptance_history(limit:int=10):
    with connect() as con:
        rows=con.execute("SELECT * FROM acceptance_runs ORDER BY created_at DESC LIMIT ?",(min(max(limit,1),100),)).fetchall()
    return {"items":[{"run_id":x["id"],"project_name":x["project_name"],"episode_name":x["episode_name"],"status":x["status"],"created_at":x["created_at"],"stages":json.loads(x["payload"]).get("stages",[])} for x in rows]}

@app.post("/api/v1/acceptance/runs")
def create_acceptance(body:AcceptanceCreate):
    if body.execution_mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"invalid execution_mode")
    if body.execution_mode in {"cloud","hybrid"} and not body.confirm_cloud_cost:
        raise HTTPException(400,"Cloud cost and data-transfer confirmation is required")
    rid=str(uuid.uuid4());ts=now()
    payload=body.model_dump()
    # This backend deliberately records a run as queued; no media is fabricated and no generation is claimed.
    with connect() as con:
        con.execute("INSERT INTO acceptance_runs(id,project_name,episode_name,status,execution_mode,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (rid,body.project_name,body.episode_name,"blocked_no_worker",body.execution_mode,json.dumps(payload,ensure_ascii=False),ts,ts))
    stages=[{"id":s,"status":"pending","detail":"Worker / provider adapter not configured"} for s in body.stages]
    return {"run_id":rid,"project_name":body.project_name,"episode_name":body.episode_name,"status":"blocked_no_worker","created_at":ts,"stages":stages,
            "summary":"验收运行已登记，但当前未配置生产 Worker；没有生成图片、音频或视频文件。"}

@app.get("/api/v1/acceptance/runs/{run_id}")
def acceptance_detail(run_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM acceptance_runs WHERE id=?",(run_id,)).fetchone()
    if not row: raise HTTPException(404,"acceptance run not found")
    payload=json.loads(row["payload"])
    return {"run_id":row["id"],"project_name":row["project_name"],"episode_name":row["episode_name"],"status":row["status"],"created_at":row["created_at"],
            "stages":[{"id":s,"status":"pending","detail":"Worker / provider adapter not configured"} for s in payload.get("stages",[])],
            "summary":"当前后端基础版仅持久化验收请求；生产 Worker 未配置。"}


# Episode-level production orchestration. This version persists plans and approvals;
# it does not claim that unimplemented generation stages have executed.
PRODUCTION_STAGES={
 "story":"剧本内容",
 "storyboard":"分镜数据",
 "assets":"角色与场景资产",
 "images":"关键帧图片",
 "videos":"视频镜头",
 "voice":"配音与口型",
 "edit":"FFmpeg 剪辑",
 "quality":"质量审核",
 "publish":"发布交付"
}
PRODUCTION_DEPENDENCIES={
 "story":[],
 "storyboard":["story"],
 "assets":["storyboard"],
 "images":["assets"],
 "videos":["images"],
 "voice":["videos"],
 "edit":["videos","voice"],
 "quality":["edit"],
 "publish":["quality"]
}

def _load_steps(raw:str):
    try: return json.loads(raw)
    except Exception: return []

def _production_run(row):
    steps=_load_steps(row["steps"])
    return {"run_id":row["id"],"project_id":row["project_id"],"project_name":row["project_name"],
            "episode_name":row["episode_name"],"execution_mode":row["execution_mode"],
            "status":row["status"],"workflow_version":row["workflow_version"],
            "steps":steps,"created_at":row["created_at"],"updated_at":row["updated_at"],
            "execution_note":"当前版本持久化整集流程、依赖和人工审批；只有 ComfyUI 工作流任务有独立 Worker，其他生产阶段需后续适配器接入。"}

@app.post("/api/v1/production/preflight")
def production_preflight(body:dict[str,Any]):
    steps=body.get("steps",[])
    if not isinstance(steps,list) or not steps:
        raise HTTPException(400,"至少需要一个生产步骤")
    issues=[]
    seen=set()
    for step in steps:
        sid=step.get("step_id")
        if sid not in PRODUCTION_STAGES:
            issues.append({"code":"unknown_stage","step_id":sid,"severity":"error","message":"未知生产阶段"})
            continue
        if sid in seen:
            issues.append({"code":"duplicate_stage","step_id":sid,"severity":"error","message":"生产阶段重复"})
        seen.add(sid)
        if step.get("execution_mode","local") not in {"local","cloud","hybrid"}:
            issues.append({"code":"invalid_mode","step_id":sid,"severity":"error","message":"执行模式无效"})
    for sid in seen:
        missing=[dep for dep in PRODUCTION_DEPENDENCIES[sid] if dep not in seen]
        if missing:
            issues.append({"code":"missing_dependency","step_id":sid,"severity":"warning",
                           "message":"缺少前置阶段："+", ".join(missing)})
    cloud_steps=[x.get("step_id") for x in steps if x.get("execution_mode") in {"cloud","hybrid"}]
    if cloud_steps:
        issues.append({"code":"cloud_adapter_pending","severity":"warning","step_ids":cloud_steps,
                       "message":"云端生成适配器尚未全部接入；预检不会调用云端 API 或产生费用。"})
    issues.append({"code":"worker_scope","severity":"info",
                   "message":"当前 Worker 仅支持已配置的 ComfyUI API-format 工作流；其余阶段仅创建流程记录，不代表已执行。"})
    errors=[x for x in issues if x["severity"]=="error"]
    return {"ready":not errors,"project_name":body.get("project_name",""),"episode_name":body.get("episode_name",""),
            "execution_mode":body.get("execution_mode","local"),"checked_steps":len(steps),"issues":issues,
            "dependencies":PRODUCTION_DEPENDENCIES}

@app.get("/api/v1/production/runs")
def list_production_runs(limit:int=20):
    with connect() as con:
        rows=con.execute("SELECT * FROM production_runs ORDER BY created_at DESC LIMIT ?",(min(max(limit,1),100),)).fetchall()
    return {"items":[_production_run(x) for x in rows]}

@app.post("/api/v1/production/runs")
def create_production_run(body:dict[str,Any]):
    project_name=str(body.get("project_name","")).strip()
    episode_name=str(body.get("episode_name","")).strip()
    mode=body.get("execution_mode","local")
    steps=body.get("steps",[])
    if not project_name or not episode_name: raise HTTPException(400,"project_name and episode_name are required")
    if mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"invalid execution_mode")
    if not isinstance(steps,list) or not steps: raise HTTPException(400,"steps must be a non-empty array")
    seen=set();normalized=[]
    for raw in steps:
        sid=raw.get("step_id")
        if sid not in PRODUCTION_STAGES: raise HTTPException(400,f"unknown production stage: {sid}")
        if sid in seen: raise HTTPException(400,f"duplicate production stage: {sid}")
        seen.add(sid)
        step_mode=raw.get("execution_mode",mode)
        if step_mode not in {"local","cloud","hybrid"}: raise HTTPException(400,f"invalid execution mode for {sid}")
        normalized.append({"step_id":sid,"name":PRODUCTION_STAGES[sid],"module":raw.get("module",sid),
                           "execution_mode":step_mode,"requires_approval":bool(raw.get("requires_approval",False)),
                           "status":"pending","task_id":None,"error":None,
                           "dependencies":[d for d in PRODUCTION_DEPENDENCIES[sid] if d in seen or any(x.get("step_id")==d for x in steps)]})
    rid=str(uuid.uuid4());ts=now()
    run_status="planned"
    with connect() as con:
        con.execute("INSERT INTO production_runs(id,project_id,project_name,episode_name,execution_mode,status,workflow_version,steps,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (rid,body.get("project_id"),project_name,episode_name,mode,run_status,body.get("workflow_version","80era_episode_v1"),json.dumps(normalized,ensure_ascii=False),ts,ts))
        row=con.execute("SELECT * FROM production_runs WHERE id=?",(rid,)).fetchone()
    return _production_run(row)

@app.get("/api/v1/production/runs/{run_id}")
def get_production_run(run_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM production_runs WHERE id=?",(run_id,)).fetchone()
    if not row: raise HTTPException(404,"production run not found")
    return _production_run(row)

def _mutate_run(run_id:str, mutate):
    with connect() as con:
        row=con.execute("SELECT * FROM production_runs WHERE id=?",(run_id,)).fetchone()
        if not row: raise HTTPException(404,"production run not found")
        steps=_load_steps(row["steps"])
        status=mutate(row,steps)
        ts=now()
        con.execute("UPDATE production_runs SET status=?,steps=?,updated_at=? WHERE id=?",
                    (status,json.dumps(steps,ensure_ascii=False),ts,run_id))
        updated=con.execute("SELECT * FROM production_runs WHERE id=?",(run_id,)).fetchone()
    return _production_run(updated)

@app.post("/api/v1/production/runs/{run_id}/pause")
def pause_production_run(run_id:str):
    return _mutate_run(run_id,lambda row,steps:"paused" if row["status"] not in {"completed","cancelled"} else row["status"])

@app.post("/api/v1/production/runs/{run_id}/resume")
def resume_production_run(run_id:str):
    return _mutate_run(run_id,lambda row,steps:"planned" if row["status"]=="paused" else row["status"])

@app.post("/api/v1/production/runs/{run_id}/cancel")
def cancel_production_run(run_id:str):
    def apply(row,steps):
        for step in steps:
            if step["status"] in {"pending","queued"}: step["status"]="skipped"
        return "cancelled"
    return _mutate_run(run_id,apply)

@app.post("/api/v1/production/runs/{run_id}/steps/{step_id}/approve")
def approve_production_step(run_id:str,step_id:str,body:dict[str,Any]):
    if body.get("approved") is not True: raise HTTPException(400,"approved must be true")
    def apply(row,steps):
        target=next((x for x in steps if x["step_id"]==step_id),None)
        if not target: raise HTTPException(404,"step not found")
        target["approval_status"]="approved"
        target["approved_at"]=now()
        return row["status"]
    return _mutate_run(run_id,apply)

@app.post("/api/v1/production/runs/{run_id}/steps/{step_id}/retry")
def retry_production_step(run_id:str,step_id:str):
    def apply(row,steps):
        target=next((x for x in steps if x["step_id"]==step_id),None)
        if not target: raise HTTPException(404,"step not found")
        target["status"]="pending";target["error"]=None;target["task_id"]=None
        return "planned"
    return _mutate_run(run_id,apply)


# Episode pipeline hub: connects module handoffs through explicit artifact gates.
# 阶段定义抽到独立模块，供批量队列共用并避开路由挂载处的循环导入。
from app.pipeline_stages import EPISODE_PIPELINE_STAGES

def _pipeline_obj(row):
    return {"pipeline_id":row["id"],"project_name":row["project_name"],"episode_name":row["episode_name"],
      "execution_mode":row["execution_mode"],"status":row["status"],"source_text":row["source_text"],
      "stages":json.loads(row["stages"]),"created_at":row["created_at"],"updated_at":row["updated_at"],
      "note":"本中心负责模块衔接、素材引用和验收门禁；模型生成仍由各专业模块执行，完成后登记真实产物引用。"}


@app.post("/api/v1/episode-pipelines/batch")
def create_episode_pipeline_batch(body:dict[str,Any]):
    project=str(body.get("project_name","")).strip()
    prefix=str(body.get("episode_prefix","第")).strip() or "第"
    start=int(body.get("start_episode",1))
    count=int(body.get("count",1))
    mode=body.get("execution_mode","local")
    source=str(body.get("source_text","")).strip()
    if not project: raise HTTPException(400,"请填写项目名称")
    if not source: raise HTTPException(400,"请提供本批次共用的原文/剧本输入")
    if mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"execution_mode 无效")
    if count<1 or count>100: raise HTTPException(400,"单批次集数必须为 1–100")
    if start<1 or start+count>10001: raise HTTPException(400,"集数范围无效")
    if len(source)>2_000_000: raise HTTPException(413,"原文超过 2,000,000 字符，请拆分处理")
    created=[];ts=now()
    with connect() as con:
        for n in range(start,start+count):
            episode=f"{prefix}{n:02d}集"
            stages=[]
            for item in EPISODE_PIPELINE_STAGES:
                stages.append({**item,"status":"pending","artifacts":{},"notes":"","completed_at":None})
            stages[0]["status"]="ready"
            rid=str(uuid.uuid4())
            con.execute("INSERT INTO episode_pipelines(id,project_name,episode_name,execution_mode,status,source_text,stages,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
              (rid,project,episode,mode,"in_progress",source,json.dumps(stages,ensure_ascii=False),ts,ts))
            created.append({"pipeline_id":rid,"project_name":project,"episode_name":episode,"execution_mode":mode,"status":"in_progress","completed_stages":0,"total_stages":len(stages)})
    return {"project_name":project,"created_count":len(created),"items":created,"message":"批量集数流程已建立；各集仍需在专业模块中执行并登记真实产物。"}

@app.get("/api/v1/episode-pipelines")
def list_episode_pipelines(limit:int=20):
    with connect() as con:
        rows=con.execute("SELECT * FROM episode_pipelines ORDER BY created_at DESC LIMIT ?",(min(max(limit,1),100),)).fetchall()
    return {"items":[_pipeline_obj(r) for r in rows]}

@app.post("/api/v1/episode-pipelines")
def create_episode_pipeline(body:dict[str,Any]):
    project=str(body.get("project_name","")).strip()
    episode=str(body.get("episode_name","")).strip()
    mode=body.get("execution_mode","local")
    source=str(body.get("source_text","")).strip()
    if not project or not episode: raise HTTPException(400,"请填写项目名称和集数")
    if mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"execution_mode 无效")
    if not source: raise HTTPException(400,"请先粘贴小说原文或剧本内容")
    if len(source)>2_000_000: raise HTTPException(413,"原文超过 2,000,000 字符，请拆分处理")
    stages=[]
    for item in EPISODE_PIPELINE_STAGES:
        stages.append({**item,"status":"pending","artifacts":{},"notes":"","completed_at":None})
    stages[0]["status"]="ready"
    rid=str(uuid.uuid4());ts=now()
    with connect() as con:
        con.execute("INSERT INTO episode_pipelines(id,project_name,episode_name,execution_mode,status,source_text,stages,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
          (rid,project,episode,mode,"in_progress",source,json.dumps(stages,ensure_ascii=False),ts,ts))
        row=con.execute("SELECT * FROM episode_pipelines WHERE id=?",(rid,)).fetchone()
    return _pipeline_obj(row)

@app.get("/api/v1/episode-pipelines/{pipeline_id}")
def get_episode_pipeline(pipeline_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM episode_pipelines WHERE id=?",(pipeline_id,)).fetchone()
    if not row: raise HTTPException(404,"pipeline not found")
    return _pipeline_obj(row)

@app.put("/api/v1/episode-pipelines/{pipeline_id}/stages/{stage_id}")
def update_episode_pipeline_stage(pipeline_id:str,stage_id:str,body:dict[str,Any]):
    action=body.get("action")
    if action not in {"start","complete","block","reset"}: raise HTTPException(400,"action 必须为 start/complete/block/reset")
    with connect() as con:
        row=con.execute("SELECT * FROM episode_pipelines WHERE id=?",(pipeline_id,)).fetchone()
        if not row: raise HTTPException(404,"pipeline not found")
        stages=json.loads(row["stages"])
        index=next((i for i,x in enumerate(stages) if x["id"]==stage_id),None)
        if index is None: raise HTTPException(404,"stage not found")
        current=stages[index]
        if action=="start":
            if current["status"] not in {"ready","pending","blocked"}: raise HTTPException(409,"当前阶段不能启动")
            if index>0 and stages[index-1]["status"]!="completed":
                raise HTTPException(409,"前置阶段尚未完成")
            current["status"]="running"
        elif action=="complete":
            if current["status"] not in {"running","ready"}: raise HTTPException(409,"请先启动当前阶段")
            artifacts=body.get("artifacts",{})
            if not isinstance(artifacts,dict): raise HTTPException(400,"artifacts 必须为对象")
            missing=[key for key in current["required"] if not artifacts.get(key)]
            if missing: raise HTTPException(400,"缺少阶段产物引用："+", ".join(missing))
            current["artifacts"]=artifacts
            current["notes"]=str(body.get("notes",""))
            current["status"]="completed";current["completed_at"]=now()
            if index+1<len(stages) and stages[index+1]["status"]=="pending":
                stages[index+1]["status"]="ready"
        elif action=="block":
            current["status"]="blocked";current["notes"]=str(body.get("notes",""))
        else:
            current["status"]="pending";current["artifacts"]={};current["completed_at"]=None
            for later in stages[index+1:]:
                later["status"]="pending";later["artifacts"]={};later["completed_at"]=None
        status="completed" if all(x["status"]=="completed" for x in stages) else "in_progress"
        if any(x["status"]=="blocked" for x in stages): status="blocked"
        ts=now()
        con.execute("UPDATE episode_pipelines SET stages=?,status=?,updated_at=? WHERE id=?",
          (json.dumps(stages,ensure_ascii=False),status,ts,pipeline_id))
        updated=con.execute("SELECT * FROM episode_pipelines WHERE id=?",(pipeline_id,)).fetchone()
    return _pipeline_obj(updated)


EPISODE_STAGE_TASK_TYPES={"images":"comfyui_workflow","videos":"comfyui_workflow","voice":"piper_tts","edit":"ffmpeg_render"}
EPISODE_STAGE_ARTIFACT_KEYS={"images":"image_refs","videos":"video_refs","voice":"audio_refs","edit":"render_ref"}

@app.post("/api/v1/episode-pipelines/{pipeline_id}/stages/{stage_id}/dispatch")
def dispatch_episode_pipeline_stage(pipeline_id:str,stage_id:str,body:dict[str,Any]):
    expected=EPISODE_STAGE_TASK_TYPES.get(stage_id)
    if not expected: raise HTTPException(400,"当前阶段尚未开放 Worker 自动派发；请在对应专业模块执行并登记真实产物。")
    task_type=body.get("task_type",expected)
    if task_type!=expected: raise HTTPException(400,f"{stage_id} 阶段只允许 {expected}")
    payload=body.get("payload")
    if not isinstance(payload,dict): raise HTTPException(400,"payload 必须为 JSON 对象")
    if task_type=="comfyui_workflow" and (not isinstance(payload.get("workflow"),dict) or not payload["workflow"]):
        raise HTTPException(400,"ComfyUI 阶段必须提供有效 API 格式 workflow")
    if task_type=="piper_tts" and not str(payload.get("text","")).strip():
        raise HTTPException(400,"配音任务必须提供 text")
    if task_type=="ffmpeg_render" and not isinstance(payload.get("timeline"),dict):
        raise HTTPException(400,"剪辑任务必须提供 timeline")
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT * FROM episode_pipelines WHERE id=?",(pipeline_id,)).fetchone()
        if not row: raise HTTPException(404,"pipeline not found")
        stages=json.loads(row["stages"])
        index=next((i for i,x in enumerate(stages) if x["id"]==stage_id),None)
        if index is None: raise HTTPException(404,"stage not found")
        stage=stages[index]
        if stage["status"] not in {"ready","running"}: raise HTTPException(409,"阶段尚未就绪或已完成")
        if index>0 and stages[index-1]["status"]!="completed": raise HTTPException(409,"前置阶段尚未验收")
        if stage.get("task_id"):
            old=con.execute("SELECT status FROM tasks WHERE id=?",(stage["task_id"],)).fetchone()
            if old and old["status"] in {"queued","running"}: raise HTTPException(409,"该阶段已有任务正在排队或执行")
        task_id=str(uuid.uuid4());ts=now()
        payload={**payload,"episode_pipeline_id":pipeline_id,"episode_stage_id":stage_id}
        con.execute("INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
          (task_id,task_type,"queued","local",json.dumps(payload,ensure_ascii=False),ts,ts))
        stage["status"]="running";stage["task_id"]=task_id;stage["task_type"]=task_type
        stage["notes"]="已提交本地 Worker 队列"
        con.execute("UPDATE episode_pipelines SET stages=?,status='in_progress',updated_at=? WHERE id=?",
          (json.dumps(stages,ensure_ascii=False),ts,pipeline_id))
    return {"pipeline_id":pipeline_id,"stage_id":stage_id,"task_id":task_id,"task_type":task_type,"status":"queued",
      "message":"任务已加入本地 Worker 队列；实际执行结果将回写整集生产流程。"}

@app.get("/api/v1/release/readiness")
def release_readiness():
    return {"version":"0.46.0","gates":[],"message":"发行门禁需要 CI、Windows GPU 实机及安装测试证据。"}

# 说明：以上两个旧占位端点已由 app.windows_environment 中的真实只读探测实现替代。

# Character identity bible and shot continuity persistence.
@app.get("/api/v1/continuity/characters")
def get_continuity_characters():
    with connect() as con:
        rows=con.execute("SELECT data FROM continuity_characters ORDER BY updated_at DESC").fetchall()
    return {"items":[json.loads(x["data"]) for x in rows]}

@app.put("/api/v1/continuity/characters")
def put_continuity_characters(body:dict[str,Any]):
    items=body.get("items")
    if not isinstance(items,list) or len(items)>500:
        raise HTTPException(400,"items must be an array with at most 500 characters")
    ts=now()
    with connect() as con:
        con.execute("DELETE FROM continuity_characters")
        for item in items:
            if not isinstance(item,dict) or not item.get("id") or not item.get("name"):
                raise HTTPException(400,"each character requires id and name")
            con.execute("INSERT INTO continuity_characters(id,data,created_at,updated_at) VALUES(?,?,?,?)",
                        (str(item["id"]),json.dumps(item,ensure_ascii=False),ts,ts))
    return {"saved":len(items),"updated_at":ts}

@app.get("/api/v1/continuity/shots")
def get_continuity_shots():
    with connect() as con:
        rows=con.execute("SELECT data FROM continuity_shots ORDER BY updated_at ASC").fetchall()
    return {"items":[json.loads(x["data"]) for x in rows]}

@app.put("/api/v1/continuity/shots")
def put_continuity_shots(body:dict[str,Any]):
    items=body.get("items")
    if not isinstance(items,list) or len(items)>5000:
        raise HTTPException(400,"items must be an array with at most 5000 shots")
    ts=now()
    with connect() as con:
        con.execute("DELETE FROM continuity_shots")
        for item in items:
            if not isinstance(item,dict) or not item.get("id") or not item.get("shot_id"):
                raise HTTPException(400,"each shot requires id and shot_id")
            con.execute("INSERT INTO continuity_shots(id,data,created_at,updated_at) VALUES(?,?,?,?)",
                        (str(item["id"]),json.dumps(item,ensure_ascii=False),ts,ts))
    return {"saved":len(items),"updated_at":ts}

@app.post("/api/v1/media/upload")
async def upload_media(file:UploadFile=File(...),purpose:str=Form(""),media_type:str=Form("")):
    suffix=Path(file.filename or "upload.bin").suffix.lower()
    allowed={
      ".png":"image",".jpg":"image",".jpeg":"image",".webp":"image",".gif":"image",
      ".mp4":"video",".mov":"video",".mkv":"video",".webm":"video",
      ".mp3":"audio",".wav":"audio",".m4a":"audio",".aac":"audio",".flac":"audio",".ogg":"audio",
      ".srt":"subtitle",".vtt":"subtitle",".txt":"subtitle"
    }
    media_kind=allowed.get(suffix)
    if not media_kind:
        raise HTTPException(415,"支持 PNG/JPG/WEBP/GIF、MP4/MOV/MKV/WEBM、MP3/WAV/M4A/AAC/FLAC/OGG、SRT/VTT/TXT")
    expected={"image":"image/","video":"video/","audio":"audio/","subtitle":None}[media_kind]
    if expected and file.content_type and not file.content_type.startswith(expected):
        raise HTTPException(415,"文件扩展名与 MIME 类型不匹配")
    media_id=str(uuid.uuid4())
    stored_name=f"{media_id}{suffix}"
    target=MEDIA_ROOT/stored_name
    size=0
    max_size=1024*1024*1024 if media_kind=="video" else 200*1024*1024
    try:
        with target.open("wb") as out:
            while True:
                chunk=await file.read(1024*1024)
                if not chunk: break
                size+=len(chunk)
                if size>max_size:
                    raise HTTPException(413,f"{media_kind} 文件超过大小限制")
                out.write(chunk)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    ts=now()
    mime=file.content_type or ("text/plain" if media_kind=="subtitle" else "application/octet-stream")
    if media_type and media_type not in {media_kind,"image" if media_kind=="image" else media_kind}:
        target.unlink(missing_ok=True)
        raise HTTPException(415,"media_type 与文件类型不匹配")
    with connect() as con:
        con.execute("INSERT INTO media_assets(id,filename,stored_name,mime_type,size_bytes,purpose,created_at) VALUES(?,?,?,?,?,?,?)",
                    (media_id,file.filename or stored_name,stored_name,mime,size,purpose or media_kind,ts))
    return {"media_id":media_id,"filename":file.filename or stored_name,"url":f"/media/{stored_name}",
            "media_type":media_kind,"mime_type":mime,"size_bytes":size,"created_at":ts}

@app.get("/api/v1/media/{media_id}")
def get_media_metadata(media_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM media_assets WHERE id=?",(media_id,)).fetchone()
    if not row: raise HTTPException(404,"media not found")
    return dict(row)

@app.get("/api/v1/media/{media_id}/file")
def get_media_file(media_id:str):
    """按 media_id 直接返回文件字节。

    `/api/v1/media/{id}` 是元数据 JSON，不能作为 <video src> / <img src>；
    生成类页面统一使用本端点，避免把 JSON 当媒体播放。
    """
    with connect() as con:
        row=con.execute("SELECT stored_name,filename,mime_type FROM media_assets WHERE id=?",(media_id,)).fetchone()
    if not row: raise HTTPException(404,"media not found")
    stored=str(row["stored_name"])
    if not stored or Path(stored).name!=stored or ".." in stored:
        raise HTTPException(400,"media stored name is invalid")
    path=MEDIA_ROOT/stored
    if not path.is_file(): raise HTTPException(404,"media file missing on disk")
    return FileResponse(str(path),media_type=row["mime_type"] or "application/octet-stream",
                        filename=row["filename"] or stored)


def _face_crop_and_hash(path:Path)->dict[str,Any]:
    """Return a coarse face-crop perceptual hash; this is not biometric identity recognition."""
    try:
        import cv2
    except Exception as exc:
        return {"available":False,"reason":f"opencv_unavailable: {str(exc)[:120]}"}
    if not hasattr(cv2,"CascadeClassifier"):
        return {"available":False,"reason":"cv2 缺少 CascadeClassifier（精简版 opencv）"}
    cascade_file=Path(cv2.data.haarcascades)/"haarcascade_frontalface_default.xml"
    if not cascade_file.is_file():
        # 打包版 cv2 未带 haarcascade 文件时，CascadeClassifier 会构造出空检测器，
        # 以前只报 face_detector_unavailable，看不出是「文件没带」还是「图坏了」。
        return {"available":False,"reason":f"缺少人脸检测器 {cascade_file.name}（应位于 {cascade_file}）"}
    image=cv2.imread(str(path))
    if image is None: return {"available":False,"reason":"image_decode_failed"}
    height,width=image.shape[:2]
    gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    detector=cv2.CascadeClassifier(str(cascade_file))
    if detector.empty(): return {"available":False,"reason":"face_detector_unavailable","width":width,"height":height}
    faces=detector.detectMultiScale(gray,scaleFactor=1.1,minNeighbors=5,minSize=(40,40))
    if len(faces)==0:
        return {"available":True,"face_found":False,"face_count":0,"width":width,"height":height}
    x,y,w,h=max(faces,key=lambda b:int(b[2])*int(b[3]))
    # Include a small margin around the detected face for more stable coarse comparison.
    pad=int(max(w,h)*0.12);x0=max(0,x-pad);y0=max(0,y-pad);x1=min(width,x+w+pad);y1=min(height,y+h+pad)
    crop=gray[y0:y1,x0:x1]
    resized=cv2.resize(crop,(9,8),interpolation=cv2.INTER_AREA)
    bits=(resized[:,1:]>resized[:,:-1]).flatten()
    value=0
    for bit in bits:value=(value<<1)|int(bit)
    return {"available":True,"face_found":True,"face_count":int(len(faces)),"width":width,"height":height,
            "face_box":{"x":int(x),"y":int(y),"width":int(w),"height":int(h)},"dhash":f"{value:016x}"}

def _media_and_path(media_id:str)->tuple[dict[str,Any]|None,Path|None]:
    with connect() as con:
        row=con.execute("SELECT * FROM media_assets WHERE id=?",(media_id,)).fetchone()
    if not row: return None,None
    data=dict(row)
    return data,MEDIA_ROOT/str(data["stored_name"])

def _reference_views(character:dict[str,Any])->list[dict[str,str]]:
    """角色参考图组：主图 + 多角度图，按 media_id 去重保序。"""
    entries:list[dict[str,str]]=[];seen:set[str]=set()
    primary=str(character.get("reference_media_id","")).strip()
    if primary:
        entries.append({"view":"primary","media_id":primary});seen.add(primary)
    for item in character.get("reference_views") or []:
        if not isinstance(item,dict): continue
        mid=str(item.get("media_id","")).strip()
        if not mid or mid in seen: continue
        entries.append({"view":str(item.get("view","")).strip() or "view","media_id":mid});seen.add(mid)
    return entries

def _coarse_score(reference:dict[str,Any],candidate:dict[str,Any])->int:
    a=int(reference["dhash"],16);b=int(candidate["dhash"],16)
    return round((1-(a^b).bit_count()/64)*100)

def _rate_views(method:str,score:float|int,limits:dict[str,float])->str:
    """把分数翻成「建议看哪一步」的状态，注意这不是身份结论。"""
    if method=="face_embedding":
        if score>=limits["match"]: return "likely_same_person"
        return "review_required" if score>=limits["review"] else "likely_different_person"
    return "coarse_match" if score>=65 else "review_required"

@app.get("/api/v1/continuity/identity-capability")
def continuity_identity_capability():
    """身份比对能力探测：装了人脸嵌入就说装了，没装就明说缺什么。"""
    return identity.capability()

@app.post("/api/v1/continuity/visual-check")
def continuity_visual_check(body:dict[str,Any]):
    """镜头帧 vs 角色参考图组，逐个视角打分。

    有 insightface + buffalo_l 时走人脸嵌入（余弦相似度）；没有时退回 Haar + dHash 粗筛，
    并在 `embedding.reason` 里写清缺什么。任何情况下 `identity_verified` 都是 false：
    相似度高只代表「大概率同一人」，不代表身份已核验。
    """
    character_id=str(body.get("character_id","")).strip()
    shot_media_id=str(body.get("shot_media_id","")).strip()
    if not character_id or not shot_media_id: raise HTTPException(400,"character_id and shot_media_id are required")
    with connect() as con:
        row=con.execute("SELECT data FROM continuity_characters WHERE id=?",(character_id,)).fetchone()
    if not row: raise HTTPException(404,"character not found")
    character=json.loads(row["data"])
    entries=_reference_views(character)
    if not entries: raise HTTPException(400,"character has no reference image")
    shot,shot_path=_media_and_path(shot_media_id)
    if not shot: raise HTTPException(404,"shot media not found")
    if shot_path is None or not shot_path.is_file(): raise HTTPException(404,"shot image file is missing")
    refs=[]
    for entry in entries:
        media,path=_media_and_path(entry["media_id"])
        refs.append({**entry,"media":media,"path":path})
    if not any(r["path"] is not None and r["path"].is_file() for r in refs):
        raise HTTPException(404,"character reference media not found")

    # 粗筛总是算：嵌入不可用时它是唯一依据，可用时用来解释「脸在哪、检测到几张」。
    shot_analysis=_face_crop_and_hash(shot_path)
    provider,provider_report=identity.choose_provider()
    limits=identity.thresholds()
    shot_embedding=provider.embed_cached(shot_path) if provider is not None else None
    views=[]
    for ref in refs:
        view={"view":ref["view"],"label":identity.view_label(ref["view"]),"media_id":ref["media_id"],
              "status":"","score":None,"method":"","message":""}
        if ref["media"] is None:
            view.update(status="unavailable",message="参考图记录不存在")
            views.append(view);continue
        if ref["path"] is None or not ref["path"].is_file():
            view.update(status="unavailable",message="参考图文件缺失")
            views.append(view);continue
        coarse=_face_crop_and_hash(ref["path"])
        view["analysis"]={k:v for k,v in coarse.items() if k!="dhash"}
        if provider is None:
            view["method"]="coarse_dhash"
            if not coarse.get("available"):
                view.update(status="unavailable",message=coarse.get("reason") or "参考图检测不可用")
            elif not coarse.get("face_found"):
                view.update(status="review_required",message="参考图未检测到清晰人脸，请人工检查或补一张正面近景。")
            elif not shot_analysis.get("available"):
                view.update(status="unavailable",message=shot_analysis.get("reason") or "镜头图检测不可用")
            elif not shot_analysis.get("face_found"):
                view.update(status="review_required",message="镜头图未检测到清晰人脸，请人工检查或补一张正面近景。")
            else:
                score=_coarse_score(coarse,shot_analysis)
                view.update(status=_rate_views("coarse_dhash",score,limits),score=score,message=(
                    "粗略视觉哈希相似度，仅用于筛查。" if score>=65 else "粗略视觉哈希差异较大，建议人工复核脸型、角度、光线及参考图质量。"))
        else:
            view["method"]="face_embedding"
            if not shot_embedding.get("ok"):
                view.update(status="unavailable",message=shot_embedding.get("reason") or "镜头图嵌入失败")
            elif not shot_embedding.get("face_found"):
                view.update(status="review_required",message="镜头图未检测到清晰人脸，请人工检查或补一张正面近景。")
            else:
                ref_embedding=provider.embed_cached(ref["path"])
                if not ref_embedding.get("ok"):
                    view.update(status="unavailable",message=ref_embedding.get("reason") or "参考图嵌入失败")
                elif not ref_embedding.get("face_found"):
                    view.update(status="review_required",message="参考图未检测到清晰人脸，请人工检查或补一张正面近景。")
                else:
                    value=identity.cosine(ref_embedding["vector"],shot_embedding["vector"])
                    if value is None:
                        view.update(status="unavailable",message="嵌入向量为空，无法比对")
                    else:
                        score=round(max(0.0,min(1.0,value))*100)
                        view.update(status=_rate_views("face_embedding",value,limits),score=score,
                                    similarity=round(value,4),
                                    message="嵌入相似度高于判定线，建议再核对脸型、痣与发际线。" if value>=limits["match"]
                                    else "嵌入相似度处在灰区，请人工比对角度、光线与妆容。" if value>=limits["review"]
                                    else "嵌入相似度明显偏低，请确认是否换人、换设定或参考图不对。")
        views.append(view)

    scored=[v for v in views if v.get("score") is not None]
    best=max(scored,key=lambda v:v["score"]) if scored else None
    method=("face_embedding" if provider is not None else "opencv_haar_face_detection_plus_face_crop_dhash")
    result={"character_id":character_id,"character_name":character.get("name",""),"shot_media_id":shot_media_id,
      "shot_analysis":{k:v for k,v in shot_analysis.items() if k!="dhash"},
      "views":views,"reference_views":len(views),"scored_views":len(scored),
      "method":method,"analysis_method":method,
      "embedding":{"available":provider is not None,
                   "provider":getattr(provider,"name","") if provider else "",
                   "model":getattr(provider,"model","") if provider else "",
                   "reason":"" if provider is not None else next((p.get("reason","") for p in provider_report if not p.get("available")),""),
                   "thresholds":limits,"providers":provider_report},
      "coarse_fallback":identity.coarse_available(),
      "identity_verified":False,
      "limitations":("嵌入相似度不是身份核验：同一人不同妆造会掉分，双胞胎或撞脸会偏高；判定线未在本机素材上校准，请结合人工复核。"
                     if provider is not None else
                     "这是基于人脸检测和感知哈希的粗筛，不是人脸身份识别或生物特征验证；姿态、光线、妆容、画风和分辨率都会影响结果。")}
    if best is None:
        needs_review=[v for v in views if v["status"]=="review_required"]
        if needs_review:
            result.update({"status":"review_required","similarity_score":None,
              "message":"没有可计算的分数："+"；".join(f"{v['label']}：{v['message']}" for v in needs_review)[:400]})
        else:
            result.update({"status":"unavailable","similarity_score":None,
              "message":"没有可用于比对的视角：请确认镜头图与至少一张参考图都有人脸。"})
    else:
        result.update({"status":best["status"],"similarity_score":best["score"],"best_view":best["view"],
                       "message":f"最接近的是「{best['label']}」：{best['score']}/100。{best['message']}"})
    return result

@app.post("/api/v1/continuity/analyze")
def analyze_continuity(body:dict[str,Any]):
    characters=body.get("characters",[])
    shots=body.get("shots",[])
    mode=body.get("execution_mode","local")
    if mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"invalid execution_mode")
    if mode in {"cloud","hybrid"} and not body.get("cloud_upload_authorized"):
        raise HTTPException(400,"cloud upload authorization is required")
    if not isinstance(characters,list) or not isinstance(shots,list):
        raise HTTPException(400,"characters and shots must be arrays")
    # This is a metadata completeness audit, not computer-vision face recognition.
    findings=[]
    character_by_id={str(c.get("id")):c for c in characters if isinstance(c,dict)}
    for c in character_by_id.values():
        missing=[]
        for key,label in [("face_traits","面部特征"),("hair","发型"),("costume","固定服装"),("reference_media_id","主参考图")]:
            if not c.get(key): missing.append(label)
        if missing:
            findings.append({"category":f"角色档案：{c.get('name','未命名')}","severity":"warning",
                             "detail":"缺少："+ "、".join(missing),
                             "suggestion":"补齐角色视觉圣经，并上传清晰、统一光线的角色参考图。"})
        views=c.get("reference_views",[]) if isinstance(c.get("reference_views",[]),list) else []
        available_views={str(v.get("view")) for v in views if isinstance(v,dict) and v.get("media_id")}
        recommended={"front","three_quarter","left","full_body"}
        missing_views=recommended-available_views
        if missing_views:
            labels={"front":"正面","three_quarter":"45度","left":"侧面","full_body":"全身"}
            findings.append({"category":f"角色档案：{c.get('name','未命名')}：多角度参考",
              "severity":"info","detail":"建议补充："+ "、".join(labels[x] for x in sorted(missing_views)),
              "suggestion":"多角度参考图有助于人工检查和后续视觉模型建立角色视图覆盖；本项不代表已执行人脸比对。"})
        if not c.get("visual_style"):
            findings.append({"category":f"角色档案：{c.get('name','未命名')}：视觉风格","severity":"info",
              "detail":"尚未填写整体视觉风格。","suggestion":"指定写实、3D 漫剧、二维动画等统一风格描述。"})
    for shot in shots:
        if not isinstance(shot,dict): continue
        cid=str(shot.get("character_id",""))
        if not cid:
            findings.append({"category":f"{shot.get('shot_id','镜头')}：角色关联","severity":"warning",
                             "detail":"该镜头尚未绑定出场角色。","suggestion":"选择对应角色，避免跨镜头资产关联丢失。"})
        elif cid not in character_by_id:
            findings.append({"category":f"{shot.get('shot_id','镜头')}：角色关联","severity":"error",
                             "detail":"镜头引用的角色 ID 不存在。","suggestion":"重新选择有效角色。"})
    score=max(0,100-min(100,len(findings)*12))
    analysis_id=str(uuid.uuid4())
    return {"analysis_id":analysis_id,"score":score,"findings":findings,
            "analysis_type":"metadata_and_reference_coverage_only","visual_model_executed":False,
            "summary":"本次检查角色档案字段、多角度参考图覆盖和镜头角色绑定；不执行人脸识别、图像向量相似度或跨镜头视觉判断。请人工复核参考图和生成镜头。"}




# Media quality review: technical checks use ffprobe/ffmpeg when installed.
def _quality_media(media_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM media_assets WHERE id=?",(media_id,)).fetchone()
    if not row: raise HTTPException(404,f"媒体素材不存在：{media_id}")
    path=MEDIA_ROOT/row["stored_name"]
    if not path.is_file(): raise HTTPException(404,"媒体文件已丢失")
    return dict(row),path

def _run_probe(path:Path)->dict:
    executable=find_media_binary("ffprobe")
    try:
        proc=subprocess.run([executable,"-v","error","-show_entries",
          "format=duration,format_name,size:stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,sample_rate,channels",
          "-of","json",str(path)],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=60,check=False)
    except FileNotFoundError:
        return {"available":False,"error":"ffprobe_not_installed"}
    if proc.returncode!=0:
        return {"available":False,"error":proc.stderr[-1200:]}
    try: data=json.loads(proc.stdout)
    except Exception: return {"available":False,"error":"ffprobe_invalid_json"}
    return {"available":True,"format":data.get("format",{}),"streams":data.get("streams",[])}

def _scan_black_frames(path:Path)->dict:
    executable=find_media_binary("ffmpeg")
    try:
        proc=subprocess.run([executable,"-hide_banner","-i",str(path),"-vf","blackdetect=d=0.5:pix_th=0.10",
          "-an","-f","null","-"],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=180,check=False)
    except FileNotFoundError:
        return {"available":False,"error":"ffmpeg_not_installed","segments":[]}
    log=(proc.stderr or "")[-12000:]
    segments=[]
    for m in re.finditer(r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)",log):
        segments.append({"start":float(m.group(1)),"end":float(m.group(2)),"duration":float(m.group(3))})
    return {"available":True,"segments":segments,"returncode":proc.returncode}

@app.post("/api/v1/quality/reviews")
def create_quality_review(body:dict[str,Any]):
    project_name=str(body.get("project_name","80era 质量审核"))
    media_items=body.get("media_items",[])
    checks=body.get("checks",[])
    if not isinstance(media_items,list) or not media_items:
        raise HTTPException(400,"至少需要一个待审核素材")
    if not isinstance(checks,list) or not checks:
        raise HTTPException(400,"至少选择一项审核规则")
    allowed={"identity","continuity","avsync","technical"}
    if any(x not in allowed for x in checks): raise HTTPException(400,"存在未知审核规则")
    findings=[]; technical_data=[];limitations=[]
    for item in media_items:
        media_id=str(item.get("mediaId") or "")
        meta,path=_quality_media(media_id)
        shot_id=str(item.get("shotId") or "")
        expected=str(item.get("expectedCharacter") or "")
        media_type=str(item.get("type") or "")
        item_name=str(item.get("name") or meta["filename"])
        if "technical" in checks and media_type in {"video","audio"}:
            probe=_run_probe(path)
            technical_data.append({"media_id":media_id,"name":item_name,"probe":probe})
            if not probe.get("available"):
                findings.append({"id":str(uuid.uuid4()),"category":"技术质量","severity":"high","shotId":shot_id,
                  "title":"无法读取媒体技术信息","detail":f"{item_name}：{probe.get('error','ffprobe 不可用')}",
                  "suggestion":"安装 FFmpeg/FFprobe，确认文件可解码后重新审核。"})
            else:
                streams=probe.get("streams",[])
                duration=float(probe.get("format",{}).get("duration") or 0)
                if duration<=0:
                    findings.append({"id":str(uuid.uuid4()),"category":"技术质量","severity":"high","shotId":shot_id,
                      "title":"媒体时长异常","detail":f"{item_name} 未读取到有效时长。",
                      "suggestion":"检查文件是否损坏或重新导出。"})
                if media_type=="video":
                    v=[x for x in streams if x.get("codec_type")=="video"]
                    if not v:
                        findings.append({"id":str(uuid.uuid4()),"category":"技术质量","severity":"critical","shotId":shot_id,
                          "title":"缺少视频流","detail":f"{item_name} 不包含可识别的视频流。",
                          "suggestion":"重新生成或导出视频文件。"})
                    elif int(v[0].get("width") or 0)<640 or int(v[0].get("height") or 0)<360:
                        findings.append({"id":str(uuid.uuid4()),"category":"技术质量","severity":"medium","shotId":shot_id,
                          "title":"视频分辨率偏低","detail":f"检测到 {v[0].get('width')}×{v[0].get('height')}。",
                          "suggestion":"检查生成分辨率或使用超分流程。"})
                    if "avsync" in checks and not any(x.get("codec_type")=="audio" for x in streams):
                        findings.append({"id":str(uuid.uuid4()),"category":"音画字幕同步","severity":"medium","shotId":shot_id,
                          "title":"视频没有音轨","detail":f"{item_name} 不含音频流；如果对白为独立音轨，请在剪辑时间轴另行核对。",
                          "suggestion":"确认是否需要合成对白、环境声或音乐。"})
                    if "technical" in checks:
                        black=_scan_black_frames(path)
                        if black.get("available") and black.get("segments"):
                            findings.append({"id":str(uuid.uuid4()),"category":"技术质量","severity":"medium","shotId":shot_id,
                              "title":"检测到疑似黑场","detail":f"{item_name} 检测到 {len(black['segments'])} 段持续至少 0.5 秒的黑场。",
                              "suggestion":"逐段检查是否为有意转场；非预期黑场请重新生成或剪辑。"})
                        elif not black.get("available"):
                            limitations.append("FFmpeg 黑场检测不可用")
                if media_type=="audio" and not any(x.get("codec_type")=="audio" for x in streams):
                    findings.append({"id":str(uuid.uuid4()),"category":"技术质量","severity":"critical","shotId":shot_id,
                      "title":"缺少音频流","detail":f"{item_name} 不包含可识别的音频流。",
                      "suggestion":"重新生成 WAV/MP3 音频。"})
        if "identity" in checks and expected:
            limitations.append(f"{shot_id or item_name}：人物“{expected}”未执行视觉身份比对")
        if "continuity" in checks:
            limitations.append(f"{shot_id or item_name}：镜头连续性需结合前后镜头和分镜人工复核")
        if "avsync" in checks:
            limitations.append(f"{shot_id or item_name}：尚未执行口型关键点/字幕时间戳对齐分析")
    # Keep one limitation entry per distinct item.
    limitations=list(dict.fromkeys(limitations))
    weights={"critical":30,"high":18,"medium":8,"low":3}
    technical_score=max(0,100-sum(weights.get(x["severity"],0) for x in findings))
    score=technical_score if "technical" in checks else None
    rid=str(uuid.uuid4());ts=now()
    report={"review_id":rid,"project_name":project_name,"status":"completed_with_limitations" if limitations else "completed",
      "score":score,"score_scope":"technical_checks_only" if score is not None else "not_scored",
      "findings":findings,"technical_data":technical_data,"limitations":limitations,
      "checks":checks,"analysis_scope":{"ffprobe":any(x.get("probe",{}).get("available") for x in technical_data),
      "black_frame_scan":"ffmpeg_when_available","face_identity_model":False,"visual_continuity_model":False,
      "lip_sync_model":False},"summary":"技术检测结果来自本机媒体探测；人物身份、镜头语义连续性和口型同步未由视觉模型自动判定。"}
    with connect() as con:
        # 双写：project_id 用于改名后仍能找回，project_name 保留给老界面与历史记录。
        pid=project_links.resolve_project_id(con,body.get("project_id"),project_name)
        con.execute("INSERT INTO quality_reviews(id,project_id,project_name,status,report,created_at) VALUES(?,?,?,?,?,?)",
          (rid,pid,project_name,report["status"],json.dumps(report,ensure_ascii=False),ts))
    report["project_id"]=pid
    return report

@app.get("/api/v1/quality/reviews")
def list_quality_reviews(limit:int=20,project_id:str|None=None):
    """质检报告列表。带 project_id 时按项目归属过滤（ID 优先、老行按唯一名字兜底）。"""
    n=min(max(limit,1),100)
    with connect() as con:
        if project_id:
            name=con.execute("SELECT name FROM projects WHERE id=?",(project_id,)).fetchone()
            owned=project_links.owned_by(con,"quality_reviews",project_id,name["name"] if name else None)
            rows=sorted(owned,key=lambda x:x["created_at"],reverse=True)[:n]
        else:
            rows=con.execute("SELECT * FROM quality_reviews ORDER BY created_at DESC LIMIT ?",(n,)).fetchall()
    return {"items":[{"review_id":x["id"],"project_id":x["project_id"],"project_name":x["project_name"],
      "status":x["status"],"created_at":x["created_at"],"report":json.loads(x["report"])} for x in rows]}

@app.get("/api/v1/quality/reviews/{review_id}")
def get_quality_review(review_id:str):
    with connect() as con:
        row=con.execute("SELECT report FROM quality_reviews WHERE id=?",(review_id,)).fetchone()
    if not row: raise HTTPException(404,"quality review not found")
    return json.loads(row["report"])

# 质检问题项的处置状态单独存表：报告是"当时的证据"，不能因为后来修好了就改写它。
QUALITY_FINDING_STATUSES=("open","fixed","confirmed","waived")

def _finding_rows(con,review_id:str,report:dict[str,Any])->list[dict[str,Any]]:
    """把 findings 与处置状态合并。状态只挂在 (review_id, finding_id) 上。"""
    states={r["finding_id"]:dict(r) for r in con.execute(
      "SELECT * FROM quality_finding_states WHERE review_id=?",(review_id,))}
    items=[]
    for finding in report.get("findings",[]):
        state=states.get(str(finding.get("id")))
        items.append({**finding,"status":(state or {}).get("status") or "open",
          "task_id":(state or {}).get("task_id"),"state_note":(state or {}).get("note") or "",
          "state_updated_at":(state or {}).get("updated_at"),
          # D3：问题项可以挂到清单编号，修改单才能按编号反查标准。
          "item_code":(state or {}).get("item_code") or finding.get("item_code") or ""})
    return items

def _finding_summary(items:list[dict[str,Any]])->dict[str,int]:
    counts={key:0 for key in QUALITY_FINDING_STATUSES}
    for item in items: counts[item["status"]]=counts.get(item["status"],0)+1
    counts["total"]=len(items)
    return counts

def _upsert_finding_state(con,review_id:str,finding_id:str,status:str,
                          task_id:str|None=None,note:str|None=None,
                          item_code:str|None=None)->dict[str,Any]:
    existing=con.execute("SELECT * FROM quality_finding_states WHERE review_id=? AND finding_id=?",
                         (review_id,finding_id)).fetchone()
    ts=now()
    if existing:
        con.execute("UPDATE quality_finding_states SET status=?, task_id=COALESCE(?,task_id),"
                    " note=COALESCE(?,note), item_code=COALESCE(?,item_code), updated_at=? WHERE id=?",
                    (status,task_id,note,item_code,ts,existing["id"]))
    else:
        con.execute("INSERT INTO quality_finding_states(id,review_id,finding_id,status,task_id,note,"
                    "item_code,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (str(uuid.uuid4()),review_id,finding_id,status,task_id,note or "",item_code or "",ts))
    return dict(con.execute("SELECT * FROM quality_finding_states WHERE review_id=? AND finding_id=?",
                            (review_id,finding_id)).fetchone())

@app.get("/api/v1/quality/reviews/{review_id}/findings")
def list_quality_findings(review_id:str):
    """每条第几项修没修、有没有工单，必须能查：只靠人记，Blocker/Major 永远闭不了环。"""
    with connect() as con:
        row=con.execute("SELECT report FROM quality_reviews WHERE id=?",(review_id,)).fetchone()
        if not row: raise HTTPException(404,"quality review not found")
        items=_finding_rows(con,review_id,json.loads(row["report"]))
    return {"review_id":review_id,"items":items,"summary":_finding_summary(items)}

@app.patch("/api/v1/quality/reviews/{review_id}/findings/{finding_id}")
def update_quality_finding(review_id:str,finding_id:str,body:dict[str,Any]):
    status=str(body.get("status") or "").strip()
    if status not in QUALITY_FINDING_STATUSES:
        raise HTTPException(400,"status 只能是 "+" / ".join(QUALITY_FINDING_STATUSES))
    note=body.get("note")
    item_code=str(body.get("item_code") or "").strip().upper() or None
    with connect() as con:
        row=con.execute("SELECT report FROM quality_reviews WHERE id=?",(review_id,)).fetchone()
        if not row: raise HTTPException(404,"quality review not found")
        report=json.loads(row["report"])
        if not any(str(x.get("id"))==finding_id for x in report.get("findings",[])):
            raise HTTPException(404,"finding not found")
        if item_code:
            # 挂编号前先确认这张清单里真有它，别让修改单指向不存在的标准。
            from app.qc_checklist import init_tables as _qc_init
            _qc_init()
            if not con.execute("SELECT 1 FROM qc_checklist_items WHERE code=?",(item_code,)).fetchone():
                raise HTTPException(400,"质检清单里没有这个编号："+item_code)
        state=_upsert_finding_state(con,review_id,finding_id,status,
                                    str(body["task_id"]) if body.get("task_id") else None,
                                    str(note) if note is not None else None,
                                    item_code)
        if item_code and state.get("task_id"):
            # 已经建过工单再补编号：把编号同步进工单，修改单才能带上这条通过标准。
            task=con.execute("SELECT payload FROM tasks WHERE id=?",(state["task_id"],)).fetchone()
            if task:
                try: task_payload=json.loads(task["payload"])
                except Exception: task_payload=None
                if isinstance(task_payload,dict):
                    task_payload["item_code"]=item_code
                    con.execute("UPDATE tasks SET payload=?, updated_at=? WHERE id=?",
                                (json.dumps(task_payload,ensure_ascii=False),now(),state["task_id"]))
        items=_finding_rows(con,review_id,report)
    return {"status":"ok","finding_id":finding_id,"state":state,"summary":_finding_summary(items)}

@app.post("/api/v1/tasks/rework")
def create_quality_rework(body:dict[str,Any]):
    review_id=str(body.get("review_id") or "")
    finding_id=str(body.get("finding_id") or "")
    if not review_id or not finding_id: raise HTTPException(400,"review_id and finding_id are required")
    with connect() as con:
        row=con.execute("SELECT report FROM quality_reviews WHERE id=?",(review_id,)).fetchone()
        if not row: raise HTTPException(404,"quality review not found")
        report=json.loads(row["report"])
        finding=next((x for x in report.get("findings",[]) if x.get("id")==finding_id),None)
        if not finding: raise HTTPException(404,"finding not found")
        tid=str(uuid.uuid4());ts=now()
        report_project=con.execute("SELECT project_id FROM quality_reviews WHERE id=?",(review_id,)).fetchone()
        state=con.execute("SELECT item_code FROM quality_finding_states WHERE review_id=? AND finding_id=?",
                          (review_id,finding_id)).fetchone()
        payload={"review_id":review_id,"finding":finding,"shot_id":body.get("shot_id"),
          # D5：修改单要能按项目归集、按编号反查标准，所以建单时就把这两样写进 payload。
          "project_id":(report_project["project_id"] if report_project else None),
          "item_code":(state["item_code"] if state else "") or "",
          "rework_instruction":body.get("suggestion") or finding.get("suggestion") or finding.get("detail"),
          "requires_human_action":True}
        con.execute("INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
          (tid,"manual_rework","planned","local",json.dumps(payload,ensure_ascii=False),ts,ts))
        # 建工单的同时把问题项标成"待修"并回链工单号：否则任务中心里有一条工单，
        # 质检报告里却看不出它对应哪一条问题。
        _upsert_finding_state(con,review_id,finding_id,"open",task_id=tid)
    return {"task_id":tid,"status":"planned","finding_status":"open",
            "message":"已建立人工返工工单；当前不会自动重新生成镜头。"}

# FFmpeg timeline editing and render task endpoints.
def _media_path(media_id:str)->Path:
    with connect() as con:
        row=con.execute("SELECT stored_name FROM media_assets WHERE id=?",(media_id,)).fetchone()
    if not row: raise HTTPException(404,f"媒体素材不存在：{media_id}")
    return MEDIA_ROOT/row["stored_name"]

@app.post("/api/v1/editor/timelines")
def save_editor_timeline(body:dict[str,Any]):
    project_name=str(body.get("project_name","")).strip()
    clips=body.get("clips",[])
    if not project_name or not isinstance(clips,list):
        raise HTTPException(400,"project_name and clips are required")
    timeline_id=str(uuid.uuid4());ts=now()
    data={k:body.get(k) for k in ("aspect_ratio","resolution","fps","clips")}
    with connect() as con:
        pid=project_links.resolve_project_id(con,body.get("project_id"),project_name)
        con.execute("INSERT INTO editor_timelines(id,project_id,project_name,data,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (timeline_id,pid,project_name,json.dumps(data,ensure_ascii=False),ts,ts))
    return {"timeline_id":timeline_id,"project_id":pid,"message":"时间轴工程已保存。","created_at":ts}

@app.get("/api/v1/editor/timelines")
def list_editor_timelines(limit:int=30,project_id:str|None=None):
    """剪辑工程列表。带 project_id 时按项目归属过滤（ID 优先、老行按唯一名字兜底）。"""
    n=min(max(limit,1),100)
    with connect() as con:
        if project_id:
            name=con.execute("SELECT name FROM projects WHERE id=?",(project_id,)).fetchone()
            owned=project_links.owned_by(con,"editor_timelines",project_id,name["name"] if name else None)
            rows=sorted(owned,key=lambda x:x["updated_at"],reverse=True)[:n]
        else:
            rows=con.execute("SELECT * FROM editor_timelines ORDER BY updated_at DESC LIMIT ?",(n,)).fetchall()
    return {"items":[{"id":r["id"],"project_id":r["project_id"],"project_name":r["project_name"],
                      "created_at":r["created_at"],"updated_at":r["updated_at"],**json.loads(r["data"])} for r in rows]}

@app.post("/api/v1/editor/render")
def submit_editor_render(body:dict[str,Any]):
    timeline=body.get("timeline",{})
    clips=timeline.get("clips",[]) if isinstance(timeline,dict) else []
    video=[c for c in clips if c.get("track")=="video"]
    if not video: raise HTTPException(400,"至少需要一个视频轨道片段")
    if body.get("render_engine","ffmpeg")!="ffmpeg": raise HTTPException(400,"当前仅支持 FFmpeg")
    # Validate referenced media IDs before queueing.
    for clip in clips:
        if clip.get("track") in {"video","audio"}:
            if not clip.get("source"):
                raise HTTPException(400,f"{clip.get('name','片段')} 尚未关联已上传媒体文件")
            _media_path(str(clip["source"]))
    tid=str(uuid.uuid4());ts=now()
    payload={"project_name":body.get("project_name","80era 短剧成片"),
             "output":body.get("output",{}),"timeline":timeline}
    with connect() as con:
        con.execute("INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (tid,"ffmpeg_render","queued","local",json.dumps(payload,ensure_ascii=False),ts,ts))
    return {"task_id":tid,"id":tid,"status":"queued","message":"FFmpeg 渲染任务已进入本地 Worker 队列。"}

@app.get("/api/v1/editor/render/{task_id}")
def get_editor_render(task_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM tasks WHERE id=? AND task_type='ffmpeg_render'",(task_id,)).fetchone()
    if not row: raise HTTPException(404,"render task not found")
    result=json.loads(row["result"]) if row["result"] else {}
    return {"task_id":task_id,"id":task_id,"status":row["status"],
            "output_url":result.get("output_url"),"result":result,"error":row["error"]}

# Voice profiles and local TTS job submission.
@app.get("/api/v1/voice/profiles")
def get_voice_profiles():
    with connect() as con:
        rows=con.execute("SELECT data FROM voice_profiles ORDER BY updated_at DESC").fetchall()
    return {"items":[json.loads(x["data"]) for x in rows]}

@app.put("/api/v1/voice/profiles")
def put_voice_profiles(body:dict[str,Any]):
    profiles=body.get("profiles")
    if not isinstance(profiles,list) or len(profiles)>300:
        raise HTTPException(400,"profiles must be an array with at most 300 profiles")
    ts=now()
    with connect() as con:
        con.execute("DELETE FROM voice_profiles")
        for item in profiles:
            if not isinstance(item,dict) or not item.get("id") or not item.get("name"):
                raise HTTPException(400,"each voice profile requires id and name")
            con.execute("INSERT INTO voice_profiles(id,data,created_at,updated_at) VALUES(?,?,?,?)",
                        (str(item["id"]),json.dumps(item,ensure_ascii=False),ts,ts))
    return {"saved":len(profiles),"updated_at":ts}

def _create_voice_task(line:dict, project_name:str, provider:str):
    if not str(line.get("text","")).strip():
        raise HTTPException(400,"voice line text cannot be empty")
    tid=str(uuid.uuid4());ts=now()
    payload={"text":str(line["text"]),"line_id":line.get("line_id",tid),
             "character":line.get("character",""),"emotion":line.get("emotion","neutral"),
             "voice_id":line.get("voice_id",""),"speed":float(line.get("speed",1)),
             "project_name":project_name,"provider":provider}
    with connect() as con:
        con.execute("INSERT INTO tasks(id,task_type,status,execution_mode,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (tid,"piper_tts","queued","local",json.dumps(payload,ensure_ascii=False),ts,ts))
    return {"line_id":payload["line_id"],"task_id":tid,"status":"queued","character":payload["character"],"text":payload["text"]}

@app.get("/api/v1/voice/cloud-capability")
def voice_cloud_capability():
    from app import cloud_adapters
    return cloud_adapters.capabilities()

@app.get("/api/v1/cloud/spend")
def cloud_spend(limit:int=50):
    from app import cloud_adapters
    return cloud_adapters.spend_summary(limit)

@app.post("/api/v1/voice/generate")
def generate_voice(body:dict[str,Any]):
    mode=body.get("execution_mode","local")
    if mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"invalid execution_mode")
    lines=body.get("lines",[])
    if not isinstance(lines,list) or not lines: raise HTTPException(400,"至少需要一条对白")
    provider=str(body.get("provider","local-tts"))
    local_provider=provider in {"local-tts","piper"}
    if mode=="local" and not local_provider:
        # 明确拒绝，而不是「顺手」发一次云端请求：用户选的是本地。
        raise HTTPException(400,f"执行模式是本地，但 provider 填的是 {provider}；"
                                f"想用云端请把 execution_mode 改成 cloud，并勾选计费授权。")
    if mode in {"cloud","hybrid"} or not local_provider:
        return _cloud_voice(lines,body,provider)
    created=[_create_voice_task(x,str(body.get("project_name","80era 配音项目")),"piper") for x in lines]
    return {"status":"queued","provider":"piper","lines":created,
            "message":"对白已进入本地 Piper Worker 队列。启动 Worker 并配置 PIPER_EXECUTABLE 与音色模型后生成 WAV。"}

def _cloud_voice(lines:list[dict],body:dict[str,Any],provider:str):
    """云端 TTS：逐条真发请求，任何一条失败就停下并带上原文。

    不打包成一个「全部成功」的汇总——第 3 条失败时前 2 条已经花了钱，必须逐条报清。
    """
    from app import cloud_adapters
    if body.get("execution_mode","local")=="cloud" and not body.get("cloud_upload_authorized"):
        raise HTTPException(400,"云端配音需要明确授权：会把这批对白文本发到供应商并可能产生费用。")
    authorized=bool(body.get("cloud_upload_authorized"))
    provider_id=str(body.get("provider") or body.get("provider_id") or "")
    if provider_id not in {"openai","custom","minimax"}:
        raise HTTPException(400,"云端配音需要指定 provider：openai / custom / minimax")
    model=str(body.get("cloud_model") or "")
    voice=str(body.get("voice") or body.get("voice_id") or "alloy")
    done=[];pending=[]
    for idx,line in enumerate(lines):
        if not isinstance(line,dict) or not str(line.get("text","")).strip():
            raise HTTPException(400,f"第 {idx+1} 条对白文本为空")
        try:
            result=cloud_adapters.synthesize_speech(
                provider_id,str(line["text"]),voice=str(line.get("voice_id") or voice),
                model=model,speed=float(line.get("speed",body.get("speed",1)) or 1),
                authorized=authorized,purpose="voice_generate",
                name=f"{line.get('character') or '配音'}-{idx+1}")
        except cloud_adapters.CloudError as exc:
            pending=[{"line_id":x.get("line_id",""),"text":x.get("text","")} for x in lines[idx:]]
            head=(f"第 {idx+1} 条失败，后面的 {len(pending)} 条没有发送。" if done
                  else "没有生成任何音频。")
            busy={"status":"partial" if done else "failed","provider":provider_id,
                  "lines":done,"not_sent":pending,"uncertain":exc.uncertain,
                  "error":str(exc),"message":f"{head}{str(exc)}"}
            raise HTTPException(exc.status,busy) from exc
        done.append({**result,"line_id":line.get("line_id","")})
    return {"status":"ok","provider":provider_id,"lines":done,
            "message":f"已生成 {len(done)} 条云端配音，都存进了媒体库（media_assets）；任务记录见 /api/v1/cloud/spend。"}

@app.post("/api/v1/voice/preview")
def preview_voice(body:dict[str,Any]):
    provider=str(body.get("provider","local-tts"))
    if provider not in {"local-tts","piper"}:
        from app import cloud_adapters
        if provider not in {"openai","custom","minimax"}:
            raise HTTPException(400,"provider 只能是 local-tts / piper / openai / custom / minimax")
        try:
            result=cloud_adapters.synthesize_speech(
                provider,str(body.get("text","你好，这里是角色声音试听。")),
                voice=str(body.get("voice") or body.get("voice_id") or "alloy"),
                model=str(body.get("cloud_model") or ""),speed=float(body.get("speed",1) or 1),
                authorized=bool(body.get("cloud_upload_authorized")),
                purpose="voice_preview",name="试听",timeout=60)
        except cloud_adapters.CloudError as exc:
            raise HTTPException(exc.status,str(exc)) from exc
        return {"status":"ok","provider":provider,"media_id":result["media_id"],"url":result["url"],
                "bytes":result["bytes"],"today":result["today"],
                "message":"试听音频已生成并存入媒体库，可在下方播放器里直接听。"}
    line=_create_voice_task({"line_id":"preview-"+str(uuid.uuid4()),"character":"试听",
                             "text":body.get("text","你好，这里是角色声音试听。"),
                             "voice_id":body.get("voice_id",""),"speed":body.get("speed",1)},
                            "voice-preview","piper")
    return {"task_id":line["task_id"],"status":"queued","message":"试听已进入本地 Piper Worker 队列；完成后可在任务详情中获取音频。"}

@app.get("/api/v1/lipsync/tasks/{task_id}")
def get_lipsync_task(task_id:str):
    with connect() as con:
        row=con.execute("SELECT * FROM tasks WHERE id=? AND task_type='lipsync_comfyui'",(task_id,)).fetchone()
    if not row: raise HTTPException(404,"lip-sync task not found")
    result=json.loads(row["result"]) if row["result"] else None
    return {"task_id":task_id,"status":row["status"],"result":result,"error":row["error"],
            "video_url":(result or {}).get("video_url")}

@app.post("/api/v1/lipsync/generate")
async def submit_lipsync(execution_mode:str=Form(...),cloud_upload_authorized:str=Form("false"),
                         audio_url:str=Form(...),video_file:UploadFile=File(...)):
    if execution_mode not in {"local","cloud","hybrid"}: raise HTTPException(400,"invalid execution_mode")
    if execution_mode!="local":
        if cloud_upload_authorized.lower()!="true": raise HTTPException(400,"云端口型同步需要明确授权上传视频和音频")
        raise HTTPException(501,"口型同步 Provider 尚未配置；视频与音频未上传到云端，也未产生费用。")
    raise HTTPException(501,"此旧接口不保存未归属项目的上传视频。请到当前项目的Agent制作中心，选择已关联本集短片，再使用「已有短视频嘴型修复候选」；长片和云端修复未开放。")
