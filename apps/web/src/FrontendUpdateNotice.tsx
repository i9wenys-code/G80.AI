import {useEffect,useState} from 'react'

/** Notify an already open window when its on-disk web release has changed. */
export default function FrontendUpdateNotice(){
  const [available,setAvailable]=useState(false)
  useEffect(()=>{
    const current=document.querySelector<HTMLScriptElement>('script[type="module"][src]')?.getAttribute('src')
    if(import.meta.env.DEV||!current)return
    let alive=true,checking=false
    const check=async()=>{
      if(checking)return
      checking=true
      try{
        const url=new URL('index.html',window.location.href)
        url.hash='';url.search=`release_check=${Date.now()}`
        const response=await fetch(url.toString(),{cache:'no-store'})
        if(!response.ok)return
        const html=new DOMParser().parseFromString(await response.text(),'text/html')
        const next=html.querySelector('script[type="module"][src]')?.getAttribute('src')
        if(alive&&next&&next!==current)setAvailable(true)
      }catch{/* An unavailable version check never interrupts editing. */}
      finally{checking=false}
    }
    void check()
    const timer=window.setInterval(()=>void check(),30000)
    const onFocus=()=>void check()
    window.addEventListener('focus',onFocus)
    return()=>{alive=false;window.clearInterval(timer);window.removeEventListener('focus',onFocus)}
  },[])
  if(!available)return null
  return <aside role="status" style={{position:'fixed',top:96,right:24,zIndex:1100,maxWidth:460,padding:18,borderRadius:12,border:'1px solid var(--ac-200)',background:'var(--ac-75)',color:'var(--ac-800)',boxShadow:'0 6px 24px #10182824'}}><b>发现新版本</b><p>当前窗口仍使用旧界面。请先保存修改，再点击下方按钮载入新版。</p><button className="primary-button" onClick={()=>window.location.reload()}>已保存，重新载入新版</button></aside>
}
