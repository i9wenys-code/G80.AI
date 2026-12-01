/// <reference types="vite/client" />
export const API_BASE = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000').replace(/\/$/, '')

/** `/api/v1/media/{id}` 返回元数据 JSON；可播放/可下载的文件在 `/file` 子路径。 */
export function mediaFileUrl(value: string): string {
  const match = value.match(/^\/api\/v1\/media\/([^/]+)$/)
  return match ? `/api/v1/media/${match[1]}/file` : value
}

export class ApiError extends Error {
  constructor(message: string, public status?: number) { super(message); this.name = 'ApiError' }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    const headers = new Headers(init?.headers || {})
    // Let the browser set multipart boundaries for FormData uploads.
    if (!(init?.body instanceof FormData) && !headers.has('Content-Type')) {
      headers.set('Content-Type', 'application/json')
    }
    response = await fetch(`${API_BASE}${path}`, { ...init, headers })
  } catch {
    throw new ApiError('无法连接 80era 后端，请确认 FastAPI 服务已启动。')
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = body?.detail
    const message = body?.error?.message
      || (typeof detail === 'string' ? detail : detail?.message || detail?.error?.message)
      || `请求失败（HTTP ${response.status}）`
    throw new ApiError(message, response.status)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export type RuntimeMode = 'local' | 'cloud' | 'hybrid'
export type Project = { id: string; name: string; type?: string; description?: string; status?: string; updated_at?: string }
export type Provider = { id: string; name: string; execution_mode: string; health_status?: string; enabled: boolean }
export type Model = { id: string; display_name?: string; model_id: string; capabilities?: string[]; enabled: boolean }
export type Task = { id: string; task_type: string; status: string; execution_mode?: string; created_at?: string }

// V2.0 模型中心类型
export type McModel = {
  id: string; name: string; provider_id: string; modality: string; execution_mode: string;
  adapter: string; category: string; family?: string | null; version?: string | null;
  description?: string; capabilities: string[]; enabled: boolean; status: string;
  license_note?: string | null; documentation_url?: string | null;
  last_verified_at?: string | null; last_test_message?: string | null;
  workflow_path?: string | null; workflows: { id: string; name: string; is_default: boolean }[];
  workflow_count: number;
}
export type McWorkflow = {
  id: string; name: string; description?: string; source: string; node_count: number;
  missing_nodes: string[]; last_detected_at?: string | null; last_detect_message?: string | null;
  is_default?: boolean; api_format?: Record<string, unknown>;
}
export type McStats = {
  total: number; ready: number; pending: number; unverified: number; workflows: number; bindings: number; note: string;
}
export type McFacets = { categories: string[]; providers: string[]; runtimes: string[]; statuses: string[] }
export type McCatalogItem = {
  id: string; name: string; family?: string | null; category: string; modality?: string | null;
  direction?: string | null; latest?: string | null; vram?: string | null;
  integration: 'registry' | 'pipeline' | 'planned'; workflow?: string | null; note?: string;
  registered: boolean; status?: string | null; enabled?: boolean; registry_version?: string | null;
  workflow_path?: string | null;
}
export type McCatalog = {
  version: string; note: string; total: number;
  matched: McCatalogItem[]; built_in: McCatalogItem[]; missing: McCatalogItem[];
  counts: { total: number; matched: number; built_in: number; missing: number; missing_actionable: number };
}

export const apiPaths = {
  health: '/api/v1/health',
  projects: '/api/v1/projects',
  providers: '/api/v1/providers',
  models: '/api/v1/models',
  tasks: '/api/v1/tasks',
  runtime: '/api/v1/settings/runtime',
  modelCenter: '/api/v1/model-center',
  quickTest: '/api/v1/quick-test',
  backup: '/api/v1/backup',
  environment: '/api/v1/environment',
  launcher: '/api/v1/launcher',
  archive: '/api/v1/archive',
  fullEpisode: '/api/v1/full-episode',
  batchProduction: '/api/v1/batch-production',
  story: '/api/v1/story',
  visualAssets: '/api/v1/visual-assets',
  storyboards: '/api/v1/storyboards',
}

/**
 * 项目参数表：画幅 / 宽高 / 帧率 / 目标时长 / 单镜均长 / 禁用元素。
 *
 * 这是全站唯一的"这个项目用什么尺寸"来源。试生产、批量队列、剪辑导出都读它，
 * 不再各自写死 768×1280 或 1080p。
 */
export type ProjectSpec = {
  project_id: string
  aspect_ratio: '9:16' | '16:9' | '1:1' | '4:5'
  width: number
  height: number
  fps: number
  target_duration_sec: number
  avg_shot_duration_sec: number
  banned_elements: string[]
  /** 派生值：实际像素、出片侧对齐后的生成尺寸、预计镜数、是否已保存 */
  resolution: string
  generation_size: string
  snapped: boolean
  estimated_shot_count: number | null
  saved: boolean
  updated_at: string | null
}

export const ASPECT_RATIOS: { value: ProjectSpec['aspect_ratio']; label: string; width: number; height: number }[] = [
  { value: '9:16', label: '9:16 竖屏（短剧默认）', width: 768, height: 1280 },
  { value: '16:9', label: '16:9 横屏', width: 1280, height: 720 },
  { value: '1:1', label: '1:1 方形', width: 1024, height: 1024 },
  { value: '4:5', label: '4:5 竖版', width: 864, height: 1080 },
]

/** 项目规格为空时的兜底，与后端 DEFAULT_SPEC 保持一致。 */
export const FALLBACK_SPEC: ProjectSpec = {
  project_id: '', aspect_ratio: '9:16', width: 768, height: 1280, fps: 24,
  target_duration_sec: 0, avg_shot_duration_sec: 0, banned_elements: [],
  resolution: '768x1280', generation_size: '768x1280', snapped: false,
  estimated_shot_count: null, saved: false, updated_at: null,
}

export function projectSpecPath(projectId: string): string {
  return `${apiPaths.projects}/${encodeURIComponent(projectId)}/spec`
}

export async function fetchProjectSpec(projectId?: string | null): Promise<ProjectSpec> {
  if (!projectId) return { ...FALLBACK_SPEC }
  return api<ProjectSpec>(projectSpecPath(projectId))
}

// 视觉资产库：全局/项目两级 + 不可覆盖版本
// audio = 音色 / 配乐 / 音效：与画面资产共用版本和编号（AU），但没有定妆图，也不进镜头参考图注入。
export type VisualAssetType = 'character' | 'scene' | 'prop' | 'wardrobe' | 'style' | 'audio'
export type VisualAssetScope = 'global' | 'project'
export type VisualAssetStatus = 'draft' | 'confirmed' | 'locked' | 'archived'
export type VisualAsset = {
  id: string; scope: VisualAssetScope; asset_type: VisualAssetType; project_id: string | null
  code: string; name: string; status: VisualAssetStatus; summary: string
  attributes: Record<string, unknown>; cover_url: string; version_no: number
  created_at: string; updated_at: string; is_global: boolean
}
export type VisualAssetVersion = {
  id: string; asset_id: string; version_no: number
  snapshot: { name: string; asset_type: string; code: string; summary: string; attributes: Record<string, unknown>; cover_url: string }
  note: string; created_at: string
}
export type VisualAssetUsage = {
  projects: { project_id: string; project_name: string; created_at: string }[]
  bindings: { id: string; asset_id: string; asset_version_no: number; project_id: string | null; episode: string; shot_code: string; role: string; created_at: string }[]
  binding_count: number
}
export type VisualAssetDetail = { asset: VisualAsset; versions: VisualAssetVersion[]; usage: VisualAssetUsage }
export type VisualAssetList = { items: VisualAsset[]; count: number; counts: Record<string, number> }
// 分镜：每镜有稳定 id，镜号只作展示；资产绑定挂在 id 上
export type StoryboardShot = {
  purpose?:string; emotion?:string; performance?:string; staging?:string; edit_relation?:string; sound_design?:string; continuity?:string
  id: string; shot_no: number; scene: string; description: string; dialogue: string
  shot_size: string; camera_move: string; duration_sec: number; prompt: string
  /** 生成方式：'' = 按素材推断；ref_asset 用参考图生关键帧；i2v 用绑定首帧；first_last 首尾帧 */
  control_mode?: string
  /** 代表作：本集质量锚点，试拍与验收优先看它 */
  hero?: boolean
}
export type DirectorReference={project_id:string;episode_no:number;brief_revision:number;card_revision:number}
export type StoryboardEpisode = { title: string; shots: StoryboardShot[] }
export type StoryboardBoard = {
  id: string; project_id: string | null; title: string; source: string
  shot_count: number; created_at: string; updated_at: string
  payload?: { episodes: StoryboardEpisode[];director_plan?:DirectorReference|null }
}

/** 镜头绑定：asset_version_no 是绑定时那一刻的资产版本，后续资产升级不改历史镜头。 */
export type VisualAssetBinding = {
  id: string; asset_id: string; asset_version_no: number; project_id: string | null
  episode: string; shot_code: string; shot_uid: string; role: string; created_at: string
}

/** 资产参考图组的一张：角度已归一成 front/three_quarter/side/back/detail。 */
export type AssetReferenceImage = {
  url: string; angle: string; angle_label: string; note?: string
  index?: number; path?: string | null
}

/** 试生产读取的镜头绑定：封面取绑定版本快照，cover_path 为空表示本机没有该文件。 */
export type ResolvedShotBinding = {
  binding_id: string; asset_id: string; asset_version_no: number; role: string
  asset_type: VisualAssetType | ''; name: string; code: string; summary: string
  status: string; scope: string; cover_url: string; cover_path: string | null
  // 按「正面 > 45° > 侧面」排好的参考图组；reference_paths 只含本机真实存在的文件。
  references?: AssetReferenceImage[]; reference_paths?: string[]
}
export type ResolvedShotBindings = {
  shot_uid: string; shot_code: string; bindings: ResolvedShotBinding[]
  count: number; cover_ready: number; reference_ready: number
}

/** 资产封面等后端相对路径（/media/xxx）需要拼上 API 源，否则会打到前端静态站点。 */
export function mediaSrc(url?: string | null): string {
  if (!url) return ''
  if (/^(https?:|data:|blob:)/.test(url)) return url
  return `${API_BASE}${url}`
}

// 故事结构分析（真实模型调用）
export type StoryEngineCandidate = {
  provider_id: string; name: string; base_url: string; model: string
  loopback: boolean; credential_configured: boolean; enabled: boolean
}
export type StoryEngine = {
  available: boolean; local_available: boolean; cloud_available: boolean
  candidates: StoryEngineCandidate[]; input_limit_chars: number; hint: string
}
export type StoryCharacter = {
  name: string; identity?: string; traits?: string; evidence?: string
}
export type StoryRelationship = {
  from: string; to: string; relation?: string; evidence?: string
}
export type StoryAnalysisResult = {
  summary: string
  characters: StoryCharacter[]
  relationships: StoryRelationship[]
  conflicts: string[]
  storylines: { name: string; description: string }[]
}
export type StoryAnalyzeResponse = {
  status: 'ok' | 'busy' | 'local_mode' | 'no_provider' | 'unauthorized' | 'failed'
  engine: string | null; provider_id: string | null; model: string | null
  input_chars: number; total_chars: number; truncated: boolean
  result: StoryAnalysisResult | null
  latency_ms: number | null; analysis_id: string | null; message: string
  usage?: Record<string, number> | null
}

export type QuickTestCapabilities = {
  comfyui: { reachable: boolean; url: string; version: string | null; object_info_ok: boolean }
  text_to_image: { available: boolean; workflow: string }
  tts: { available: boolean; provider: string; note: string }
  ffmpeg: { executable: string; available: boolean }
  note: string
}
export type QuickTestStep = {
  name: string; status: string; media_id?: string; url?: string; file?: string
  size_bytes?: number; error?: string; reason?: string; degraded_to_silence?: boolean
}
export type QuickTestResult = {
  run_id: string; status: string; steps: QuickTestStep[]
  video_url?: string; video_media_id?: string; duration_sec?: number
  elapsed_sec?: number; error?: string; note?: string
}
export type QuickTestRequest = {
  prompt: string; voice_text?: string; voice_instruct?: string
  duration_sec?: number; width?: number; height?: number; fps?: number; with_voice?: boolean
}

// 一键备份与恢复类型
export type BackupSummary = {
  id: string; created_at?: string; label?: string; note?: string; app_version?: string
  file_count?: number; size_bytes?: number; db_integrity?: string
  table_counts?: Record<string, number>; status: 'ok' | 'invalid'; error?: string
}
export type BackupList = {
  count: number; ready_count: number; total_size_bytes: number
  last_backup_at: string | null; backups: BackupSummary[]
}
export type BackupStatus = {
  data_root: string; backup_root: string; quarantine_root: string; note: string
  database: { path: string; size_bytes: number; exists: boolean }
  scopes: Record<string, { files: number; size_bytes: number }>
  backup_count: number; last_backup_at: string | null
}
export type BackupManifest = {
  format: string; version: number; id: string; created_at: string; label: string
  note: string; app_version: string; snapshot_mode: string
  database: { path: string; integrity_check: string; table_counts: Record<string, number> }
  files: { path: string; size_bytes: number; sha256: string }[]
  totals: { file_count: number; size_bytes: number }; scope: string[]
}
export type BackupVerify = {
  id: string; ok: boolean; checked_files: number; db_integrity: string; problems: string[]
}
export type RestoreResult = {
  status: string; restored_from: string; restored_files: number; quarantined_files: number
  quarantined_extra_files: string[]; quarantine_path: string
  pre_restore_backup_id: string; db_integrity: string; note: string
}

// Windows 环境检测与启动器类型
export type EnvCheck = {
  id: string; name: string; status: 'passed' | 'failed' | 'warning' | 'skipped'
  detail: string; fix_hint: string; data: Record<string, unknown>; checked_at: string
}
export type EnvReport = {
  checked_at: string; platform: string; python_executable: string
  summary: { total: number; passed: number; failed: number; warning: number; skipped: number }
  checks: EnvCheck[]; gpu: Record<string, unknown> | null; models: unknown[]
  message: string
}
export type LauncherApiState = {
  running: boolean; pid: number; port: number; python: string
  uptime_sec: number; version: string; log_path: string; data_root: string; note: string
}
export type LauncherWorkerState = {
  running: boolean; pid: number | null; started_at?: string
  command?: string; log_path?: string; note: string
}
export type LauncherStatus = {
  api: LauncherApiState; worker: LauncherWorkerState; checked_at: string
}
export type LauncherLogs = { service: string; lines: string[]; path: string }

// 个人项目文件夹与素材归档类型
export type ArchiveRuleCategory = { id: string; name: string; purpose: string }
export type ArchiveRules = {
  rule_version: string; archive_root: string; folder_template: string
  naming_template: string; naming_example: string; categories: ArchiveRuleCategory[]
  source_scopes: string[]; operations: string[]; note: string
}
export type ArchiveProject = {
  project_id: string | null; project_name: string; status: string
  project_status?: string | null
  folder: string; path: string; exists: boolean; folder_status: 'missing' | 'partial' | 'ready'
  missing_dirs: string[]; file_count: number; size_bytes: number
  has_manifest: boolean; note: string
}
export type ArchiveSource = {
  scope: string; path: string; size_bytes: number
  media_id: string | null; modified_at: string
}
export type ArchiveTreeFile = {
  path: string; name: string; size_bytes: number
  source: string | null; archived_at: string | null; sha256?: string
}
export type ArchiveTreeCategory = { id: string; purpose: string; files: ArchiveTreeFile[] }
export type ArchiveTree = {
  project_id: string; folder: string; categories: ArchiveTreeCategory[]; file_count: number
}
export type ArchiveIngestResult = {
  status: string; path: string; source: string; size_bytes: number; sha256: string
  category?: string; note: string; error?: string
}
export type ArchiveFinalize = {
  status: string; manifest_path: string; file_count: number; size_bytes: number; readme_path: string
}
export type ArchiveValidation = {
  project_id: string; folder: string; ok: boolean
  problems: string[]; warnings: string[]; checked_files: number; manifest_path: string
}

// 6 镜整集模板与异步任务类型
export type FullEpisodeShot = {
  id: string; title: string; image_prompt: string; motion_prompt: string
  voice_text: string; motion: string; duration_sec: number
}
export type FullEpisodeTemplate = {
  id: string; name: string; source: string; aspect_ratio: string
  width: number; height: number; fps: number
  negative_prompt: string; character_lock: string; scene_lock: string
  shots: FullEpisodeShot[]
}
export type FullEpisodeStep = {
  name: string; status: string; progress: number; at: string; detail: string
  media_id?: string; url?: string; duration_sec?: number
}
export type FullEpisodeJob = {
  job_id: string; status: string; progress: number; phase: string
  created_at: string; updated_at: string; title: string; template_id: string | null
  spec: Record<string, unknown>; steps: FullEpisodeStep[]; shots: {
    id: string; title: string; image_media_id?: string; video_media_id?: string; voice_media_id?: string
  }[]
  render_mode: string; note: string; error?: string
  video_media_id?: string; video_url?: string; duration_sec?: number; size_bytes?: number
  probe?: Record<string, unknown>; archive?: Record<string, unknown>
  wan_video?: { available: boolean; nodes: string[]; note: string }
  elapsed_sec?: number
}
export type FullEpisodeSummary = {
  job_id: string; title: string; status: string; progress: number; phase: string
  created_at: string; updated_at: string; duration_sec?: number; video_media_id?: string; error?: string
}
export type FullEpisodeCapabilities = QuickTestCapabilities & {
  six_shot: {
    template_count: number; wan_video_nodes: string[]; wan_video_available: boolean
    render_mode: string; note: string
  }
}

// 多项目 / 多集批量生产队列类型
export type BatchSchedulerConfig = {
  enabled: boolean; max_concurrent: number; max_retries: number; retry_delay_sec: number
  poll_interval_sec: number; auto_quality: boolean; auto_backup: boolean; max_items_per_batch: number
}
export type BatchSchedulerStatus = {
  config: BatchSchedulerConfig; item_counts: Record<string, number>
  batch_counts: Record<string, number>; thread_alive: boolean; note: string
}
export type BatchItemResult = {
  job_id: string; video_media_id?: string; video_url?: string; duration_sec?: number
  size_bytes?: number; elapsed_sec?: number; archive_ok: boolean; note?: string
  quality?: { review_id?: string; score: number | null; status: string; findings: number; limitations: number }
  quality_error?: string
}
export type BatchItem = {
  item_id: string; batch_id: string; seq: number; project_id: string | null
  project_name: string; episode_name: string; job_id: string; pipeline_id: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'skipped'
  attempts: number; quality_review_id: string | null; archive_ok: boolean
  video_media_id: string | null; error: string | null; result: BatchItemResult | null
  created_at: string; updated_at: string; finished_at: string | null
}
export type BatchRun = {
  batch_id: string; name: string; status: string; template_id: string
  project_count: number; episode_count: number; config: BatchSchedulerConfig
  context: Record<string, unknown>; summary: Record<string, number | string>
  created_at: string; updated_at: string; started_at: string | null; finished_at: string | null
  items: BatchItem[]
}
export type BatchCreateResult = {
  batch_id: string; status: string; created_count: number
  items: { item_id: string; seq: number; project_name: string; episode_name: string; job_id: string; status: string }[]
  poll_url: string
}

// ---------------------------------------------------------------- 图片档案（A7）
/**
 * 每张图一条档案：模型、提示词、参考图、版本、审核状态、是否正式资产。
 * 与 VisualAsset 的区别是粒度——资产是「温以宁是谁」，这里是「这一版定妆图」。
 */
export type AssetImageType =
  | 'character' | 'scene' | 'prop' | 'wardrobe' | 'style'
  | 'storyboard' | 'keyframe' | 'promo' | 'vfx'
export type AssetImageReview = 'pending' | 'approved' | 'rejected'
export type AssetImage = {
  id: string; asset_id: string; project_id: string; asset_type: AssetImageType
  subject_name: string; episode: string; scene_name: string; shot_id: string; shot_code: string
  media_id: string; url: string; filename: string; role: string
  source: 'generate' | 'upload' | 'adopt' | 'import'
  model_id: string; model_label: string; prompt: string; negative: string
  ref_images: { url: string; angle?: string; note?: string }[]
  version_no: number; review_status: AssetImageReview; locked: boolean; is_current: boolean
  note: string; created_at: string; updated_at: string
}

export async function fetchAssetImages(assetId: string): Promise<AssetImage[]> {
  const data = await api<{ items: AssetImage[] }>(`/api/v1/asset-images?asset_id=${encodeURIComponent(assetId)}`)
  return data.items ?? []
}

/** 把这张已通过的图回滚为资产当前图。正式图锁着时也能用，和普通 PATCH 的区别就在这。 */
export async function rollbackAssetImage(id: string): Promise<{ image: AssetImage; changed: boolean }> {
  return api<{ image: AssetImage; changed: boolean }>(
    `/api/v1/asset-images/${encodeURIComponent(id)}/rollback`, { method: 'POST' })
}

export async function patchAssetImage(
  id: string,
  patch: Partial<Pick<AssetImage, 'review_status' | 'locked' | 'note' | 'episode' | 'scene_name' | 'shot_id' | 'shot_code' | 'is_current'>>,
): Promise<AssetImage> {
  const data = await api<{ image: AssetImage }>(`/api/v1/asset-images/${encodeURIComponent(id)}`, {
    method: 'PATCH', body: JSON.stringify(patch),
  })
  return data.image
}
