export type ProjectKind='all'|'drama'|'comic'|'video'
export function projectKind(value?:string):ProjectKind|'other'{
  const aliases:Record<string,ProjectKind>={'短剧':'drama',drama:'drama',short_drama:'drama','漫剧':'comic',comic:'comic',manhua:'comic','视频':'video',video:'video'}
  return aliases[(value??'').trim().toLowerCase()]??'other'
}
export default function ProjectTypeFilter({value,onChange}:{value:ProjectKind;onChange:(value:ProjectKind)=>void}){
  return <div role="group" aria-label="项目类型筛选" style={{display:'flex',gap:8,flexWrap:'wrap'}}>{([['all','全部项目'],['drama','短剧'],['comic','漫剧'],['video','视频']] as const).map(([kind,label])=><button key={kind} type="button" className={`filter-chip ${value===kind?'active':''}`} aria-pressed={value===kind} onClick={()=>onChange(kind)}>{label}</button>)}</div>
}
