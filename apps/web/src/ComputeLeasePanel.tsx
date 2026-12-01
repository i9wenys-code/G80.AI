import {useEffect,useState} from 'react'
import {api} from './api'
type State={busy:boolean;requires_review:boolean;owner?:{operation?:string;family?:string;pid?:number};scope:string}
export default function ComputeLeasePanel(){
 const [state,setState]=useState<State|null>(null),[idle,setIdle]=useState(false),[ack,setAck]=useState(false),[busy,setBusy]=useState(false),[message,setMessage]=useState('')
 async function load(){try{setState(await api<State>('/api/v1/compute'))}catch(e){setMessage((e as Error).message)}}
 useEffect(()=>{void load();const timer=window.setInterval(()=>{if(document.visibilityState!=='hidden')void load()},5000);return()=>window.clearInterval(timer)},[])
 async function reconcile(){setBusy(true);try{setState(await api<State>('/api/v1/compute/reconcile',{method:'POST',body:JSON.stringify({confirmed:ack,service_idle_confirmed:idle})}));setIdle(false);setAck(false);setMessage('已解除本机协调保留；没有取消、重启或卸载服务端任务。')}catch(e){setMessage((e as Error).message)}finally{setBusy(false)}}
 return <section className="panel pf-section"><h3>工作台本地生成协调</h3><p>{state?(state.busy?'正在使用：'+(state.owner?.operation||'生成任务'):state.requires_review?'上次结果未知，等待核对':'当前没有工作台任务占用资源锁'):'正在检查…'}</p><p>{state?.scope} 同一时间只放行一项受协调的本地请求；不保证其他软件未占用显存。</p>{state?.requires_review&&<><p>请先在本地模型服务、ComfyUI中核对原任务已经结束或停止。解除保留不等于取消服务端任务。</p><label className="agent-check"><input aria-label="确认服务端任务已结束" type="checkbox" checked={idle} onChange={e=>setIdle(e.target.checked)}/> 已核对服务端任务已结束或停止</label><label className="agent-check"><input aria-label="确认仅解除资源保留" type="checkbox" checked={ack} onChange={e=>setAck(e.target.checked)}/> 确认仅解除保留，之后允许新的本地请求</label><button className="outline-button" disabled={busy||state.busy||!idle||!ack} onClick={()=>void reconcile()}>核对后解除保留</button></>}{message&&<p role="status">{message}</p>}</section>
}
