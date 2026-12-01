export type StatusFilter='ongoing'|'completed'|'archived'|'all'
export function statusGroup(status?:string):StatusFilter {
  return status==='archived'?'archived':['done','completed'].includes(status||'')?'completed':'ongoing'
}
export function statusLabel(status?:string):string {
  return ({planning:'筹备中',draft:'筹备中',active:'制作中',paused:'已暂停',done:'已完成',completed:'已完成',archived:'已归档'} as Record<string,string>)[status||'active']||status||'制作中'
}
