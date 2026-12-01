import {useState} from 'react'
import {api} from './api'
type Row={id:string;title:string;updated_at:string}
export default function ScriptDraftLibrary({projectId,items,disabled,currentId,dirty,onChanged,onDeleted,onFeedback}:{
  projectId:string|null;items:Row[];disabled:boolean;currentId:string|null;dirty:boolean;
  onChanged:()=>Promise<void>;onDeleted:(id:string)=>void;onFeedback:(kind:'success'|'error',text:string)=>void
}){
  const [open,setOpen]=useState(false),[trash,setTrash]=useState<Row[]>([]),[pending,setPending]=useState(''),[notice,setNotice]=useState('')
  const query=projectId?`?project_id=${encodeURIComponent(projectId)}`:''
  async function readTrash(){
    const response=await api<{items:Row[]}>(`/api/v1/story/script/drafts${query}${query?'&':'?'}trashed=true`)
    setTrash(response.items)
  }
  async function remove(item:Row){
    if(!window.confirm(`将“${item.title}”移入回收站？可以恢复，不会删除已生成的分镜。${currentId===item.id&&dirty?'当前未保存修改会保留在编辑区。':''}`))return
    setPending(item.id)
    let committed=false
    try{
      await api(`/api/v1/story/script/drafts/${encodeURIComponent(item.id)}${query}`,{method:'DELETE'})
      committed=true
      onDeleted(item.id)
      const text='草稿已移入回收站，可从下方“草稿回收站”恢复；已有分镜不受影响。'
      setNotice(text);onFeedback('success',text)
      await onChanged();if(open)await readTrash()
    }catch(error){const text=`${committed?'已移入回收站，但列表刷新失败':'删除失败'}：${error instanceof Error?error.message:'请重试'}`;setNotice(text);onFeedback('error',text)}
    finally{setPending('')}
  }
  async function restore(item:Row){
    setPending(item.id)
    let committed=false
    try{
      await api(`/api/v1/story/script/drafts/${encodeURIComponent(item.id)}/restore${query}`,{method:'POST'})
      committed=true
      await onChanged();await readTrash()
      const text='草稿已恢复，可从“已保存草稿”选择载入。';setNotice(text);onFeedback('success',text)
    }catch(error){const text=`${committed?'草稿已恢复，但列表刷新失败':'恢复失败'}：${error instanceof Error?error.message:'请重试'}`;setNotice(text);onFeedback('error',text)}
    finally{setPending('')}
  }
  return <div className="panel" style={{padding:14,marginBottom:16}}><b>已保存草稿管理</b><p>删除会移入回收站，不影响已生成的分镜。</p>
    {items.map(item=><div key={item.id} style={{display:'flex',alignItems:'center',justifyContent:'space-between',gap:12,padding:'8px 0'}}><span>{item.title} · {new Date(item.updated_at).toLocaleString()}</span><button className="outline-button" disabled={disabled||Boolean(pending)} onClick={()=>void remove(item)}>删除草稿</button></div>)}
    {!items.length&&<p>当前项目暂无已保存草稿。</p>}
    <button className="outline-button" disabled={disabled||Boolean(pending)} onClick={()=>{setOpen(v=>!v);if(!open)void readTrash().catch(error=>setNotice(error instanceof Error?error.message:'读取回收站失败'))}}>草稿回收站{open?' · 收起':''}</button>
    {open&&<div>{!trash.length&&<p>回收站为空。</p>}{trash.map(item=><div key={item.id} style={{display:'flex',justifyContent:'space-between',gap:12,padding:'8px 0'}}><span>{item.title}</span><button className="outline-button" disabled={disabled||Boolean(pending)} onClick={()=>void restore(item)}>恢复草稿</button></div>)}</div>}
    {notice&&<p role="status">{notice}</p>}
  </div>
}
