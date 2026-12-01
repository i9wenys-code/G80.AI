import { useEffect, useState } from 'react'
import { api } from './api'

/**
 * 项目主流程的只读视图（10 步）。
 *
 * 后端 `/workflow` 已经算好了每一步的 status / stale / evidence，这里只负责取、缓存和
 * 标注谁在等谁。不在这里推导新判定：证据数量不等于质量验收。
 *
 * 20 秒 TTL 是为了在多个页面间来回切时不重复请求；保存进度后最多 20 秒才能看到新值，
 * 这是个已知的取舍，比每次导航都打一次后端更轻。
 */
export type StageKey =
  | 'create' | 'import' | 'script' | 'extract' | 'assets'
  | 'boards' | 'trial' | 'production' | 'edit' | 'release'

export type Stage = {
  key: StageKey; label: string; path: string
  status: 'todo' | 'doing' | 'done'
  notes: string; evidence: string; stale: boolean
  revision: number; basis: string; updated_at: string | null
}
export type Flow = { stages: Stage[]; current_stage: string; next_stage: string | null; note: string }

const cache = new Map<string, { at: number; data: Flow }>()
const TTL = 20_000

/** 返回的 JSON 不像流程就直接当失败：宁可整条不显示，也不拿空对象去渲染砸掉整页。 */
function readFlow(raw: unknown): Flow {
  const d = raw as Flow | null
  if (!d || !Array.isArray(d.stages) || d.stages.length === 0) throw new Error('workflow 数据缺少 stages')
  return d
}

export function loadFlow(projectId: string): Promise<Flow> {
  const hit = cache.get(projectId)
  if (hit && Date.now() - hit.at < TTL) return Promise.resolve(hit.data)
  return api<Flow>(`/api/v1/projects/${encodeURIComponent(projectId)}/workflow`)
    .then(readFlow)
    .then(data => {
      cache.set(projectId, { at: Date.now(), data })
      return data
    })
}

/** 保存过阶段进度后调用，下次读取就重新请求。 */
export function invalidateFlow(projectId?: string) {
  if (projectId) cache.delete(projectId)
  else cache.clear()
}

export function useProjectFlow(projectId?: string) {
  const [flow, setFlow] = useState<Flow | null>((projectId && cache.get(projectId)?.data) || null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let alive = true
    setFailed(false)
    if (!projectId) { setFlow(null); return }
    setFlow(cache.get(projectId)?.data ?? null)
    loadFlow(projectId)
      .then(d => { if (alive) setFlow(d) })
      .catch(() => { if (alive) setFailed(true) })
    return () => { alive = false }
  }, [projectId])

  return { flow, failed }
}

export const STATUS_LABEL: Record<string, string> = { todo: '未开始', doing: '进行中', done: '已完成' }
