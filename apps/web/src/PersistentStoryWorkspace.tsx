import { lazy, Suspense, useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { ProjectScope, useCurrentProject, type CurrentProject } from './currentProject'

const StoryStudio = lazy(() => import('./StoryStudio'))

/** Keep the editor and in-flight model request alive when another menu is selected. */
export default function PersistentStoryWorkspace({projectId}:{projectId:string}) {
  const {pathname}=useLocation()
  const [project]=useCurrentProject()
  const [visited,setVisited]=useState<Record<string,CurrentProject|null>>(()=>pathname==='/story'?{[projectId]:project}:{})
  useEffect(()=>{if(pathname==='/story')setVisited(old=>({...old,[projectId]:project}))},[pathname,projectId,project?.name,project?.type])
  const frames=pathname==='/story'?{...visited,[projectId]:project}:visited
  return <>{Object.entries(frames).map(([id,value])=><div key={id} hidden={pathname!=='/story'||id!==projectId}><ProjectScope project={value}><Suspense fallback={<div className="page" role="status">正在恢复小说与剧本工作区…</div>}><StoryStudio/></Suspense></ProjectScope></div>)}</>
}
