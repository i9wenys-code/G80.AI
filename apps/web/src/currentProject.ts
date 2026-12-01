import { createContext, createElement, useContext, useEffect, useState, type ReactNode } from 'react'

/**
 * 「当前项目」全局上下文。
 *
 * 为什么需要它：工作台里十几个模块原来各自手选项目名（有的甚至手输），
 * 项目一多就必然错配——分集记到了 A 项目、成片归档到了 B 项目。
 * 这里用模块级单例 + localStorage 记住当前项目，各页面只需 useCurrentProject()。
 *
 * 只存 id/name/type 三个字段：真正的项目数据始终以 /api/v1/projects/{id} 为准，
 * localStorage 里只是一份"上次在用哪个项目"的指针，读到脏数据不会影响业务。
 */
export type CurrentProject = { id: string; name: string; type?: string }
const Scope = createContext<{project:CurrentProject|null}|undefined>(undefined)
export function ProjectScope({project,children}:{project:CurrentProject|null;children:ReactNode}) {
  return createElement(Scope.Provider,{value:{project}},children)
}

const STORAGE_KEY = '80era.currentProject'

function read(): CurrentProject | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as CurrentProject
    if (!parsed || typeof parsed.id !== 'string' || typeof parsed.name !== 'string') return null
    return parsed
  } catch {
    return null
  }
}

let current: CurrentProject | null = read()
const listeners = new Set<(value: CurrentProject | null) => void>()

export function getCurrentProject(): CurrentProject | null {
  return current
}

/** Only reconcile against a successful, authoritative project-list response. */
export function reconcileCurrentProject(projects:CurrentProject[]):void {
  if(!current)return
  const existing=projects.find(project=>project.id===current?.id)
  if(!existing){setCurrentProject(null);return}
  if(existing.name!==current.name||existing.type!==current.type)setCurrentProject(existing)
}

export function forgetCurrentProject(id:string):void {
  if(current?.id===id)setCurrentProject(null)
}

export function setCurrentProject(value: CurrentProject | null): void {
  current = value && value.id ? { id: value.id, name: value.name, type: value.type } : null
  try {
    if (current) localStorage.setItem(STORAGE_KEY, JSON.stringify(current))
    else localStorage.removeItem(STORAGE_KEY)
  } catch { /* 隐私模式/配额异常时退化为仅内存记忆 */ }
  listeners.forEach(listener => listener(current))
}

export function useCurrentProject(): [CurrentProject | null, (value: CurrentProject | null) => void] {
  const scope=useContext(Scope)
  const [value, setValue] = useState<CurrentProject | null>(current)
  useEffect(() => {
    listeners.add(setValue)
    setValue(current)
    return () => { listeners.delete(setValue) }
  }, [])
  return [scope ? scope.project : value, setCurrentProject]
}

/** 进入某个模块时把项目名/id 带过去：页面自身已有选择时不覆盖。 */
export function seedCurrentProject(value: CurrentProject | null): CurrentProject | null {
  return value ?? current
}
