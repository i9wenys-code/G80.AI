import {useEffect,useState} from 'react'
import {api} from './api'
type Item={id:string;bytes:number;completed:boolean;project_ids:string[]}
type Result={directory:string;files_verified:number;project_ids:string[];live_data_replaced:boolean;tasks_started:boolean}
export default function CleanupBackups(){
 const [items,setItems]=useState<Item[]>([]),[busy,setBusy]=useState(''),[error,setError]=useState(''),[result,setResult]=useState<Result|null>(null)
 const base='/api/v1/project-recycle/purge-backups'
 async function load(){try{const r=await api<{items:Item[]}>(base);setItems(Array.isArray(r?.items)?r.items:[])}catch(e){setError((e as Error).message)}}
 useEffect(()=>{void load()},[])
 async function drill(id:string){setBusy(id);setError('');setResult(null);try{setResult(await api<Result>(base+'/'+id+'/restore-drill',{method:'POST',body:JSON.stringify({confirmed:true})}))}catch(e){setError((e as Error).message)}finally{setBusy('')}}
 return <section className="pf-preview"><h3>项目清理备份与隔离恢复演练</h3><p>先校验清理前的备份，再恢复到一个新的独立目录。不会替换当前数据库，不会启动恢复出的任务。演练会额外占用磁盘；历史格式未纳入的媒体不在旧备份中。</p><button className="outline-button" disabled={!!busy} onClick={()=>void load()}>刷新清理备份</button>
 {!items.length&&<p>暂无可演练的项目清理备份。</p>}{items.map(x=><div key={x.id} className="pf-preview"><p>{x.id} · {Math.ceil(x.bytes/1048576)}MB · {x.project_ids.length}个项目 · {x.completed?'清理已完成':'保留的清理前备份'}</p><button className="outline-button" disabled={!!busy} onClick={()=>void drill(x.id)}>{busy===x.id?'校验并隔离恢复中…':'隔离恢复演练（不覆盖当前数据）'}</button></div>)}
 {error&&<p role="alert">{error}</p>}{result&&<div role="status"><b>隔离恢复已校验</b><p>验证{result.files_verified}个文件，{result.project_ids.length}个项目；当前数据未被替换，恢复任务未执行。</p><p style={{overflowWrap:'anywhere'}}>结果目录：{result.directory}</p><p>切勿把该目录直接覆盖到运行中的工作台。正式迁移仍需关闭服务并核对模型路径和外部依赖。</p></div>}</section>
}
