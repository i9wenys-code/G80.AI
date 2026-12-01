from __future__ import annotations
import json, os, time, uuid, urllib.parse, urllib.request, urllib.error, subprocess
from concurrent.futures import ThreadPoolExecutor, Future
from pathlib import Path
from typing import Any
from app.main import connect, now, DATA_ROOT, dispatch_orchestration, _gpu_config, _nvidia_smi_snapshot, _concurrency_config
from app.compute_serial import serialized

COMFY_URL=os.environ.get("80ERA_COMFYUI_URL","http://127.0.0.1:8188").rstrip("/")
POLL_SECONDS=float(os.environ.get("80ERA_WORKER_POLL_SECONDS","2"))
COMFY_TIMEOUT=int(os.environ.get("80ERA_COMFYUI_TIMEOUT","30"))
CLIENT_ID=str(uuid.uuid4())

def request_json(path:str, data:dict|None=None, timeout:int=COMFY_TIMEOUT)->dict:
    url=COMFY_URL+path
    body=json.dumps(data).encode() if data is not None else None
    req=urllib.request.Request(url,data=body,headers={"Content-Type":"application/json"} if body else {})
    with urllib.request.urlopen(req,timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))

def download_output(info:dict, target:Path)->dict:
    params=urllib.parse.urlencode({
        "filename":info["filename"],
        "subfolder":info.get("subfolder",""),
        "type":info.get("type","output")
    })
    url=f"{COMFY_URL}/view?{params}"
    req=urllib.request.Request(url)
    target.parent.mkdir(parents=True,exist_ok=True)
    with urllib.request.urlopen(req,timeout=120) as response, target.open("wb") as out:
        out.write(response.read())
    return {"path":str(target),"filename":info["filename"],"subfolder":info.get("subfolder",""),
            "type":info.get("type","output"),"size_bytes":target.stat().st_size}

def claim_one():
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        concurrency=_concurrency_config()
        running_total=con.execute("SELECT COUNT(*) FROM tasks WHERE status='running'").fetchone()[0]
        if running_total>=int(concurrency.get("max_workers",3)):
            con.commit(); return None
        def local_gpu(t):
            if t['task_type'] in ('comfyui_workflow','avatar_h3','semantic_review','lip_repair'):return True
            if t['task_type'] in ('agent_proposal','continuity_review'):
                try:return bool(json.loads(t['payload']).get('local_gpu'))
                except (ValueError,TypeError):return False
            return False
        running_gpu=sum(local_gpu(r) for r in con.execute("SELECT task_type,payload FROM tasks WHERE status='running'"))
        running_cpu=running_total-running_gpu
        rows=con.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY created_at LIMIT 100").fetchall()
        row=None
        for candidate in rows:
            is_gpu=local_gpu(candidate)
            if concurrency.get("enabled",True):
                if is_gpu and running_gpu>=int(concurrency.get("max_gpu_concurrent",1)): continue
                if not is_gpu and running_cpu>=int(concurrency.get("max_cpu_concurrent",2)): continue
            try: payload=json.loads(candidate["payload"])
            except Exception: payload={}
            if not isinstance(payload,dict):payload={}
            try:not_before=float(payload.get('_gpu_not_before',0) or 0)
            except (TypeError,ValueError):not_before=0
            if not_before>time.time():continue
            if candidate["task_type"]=="comfyui_workflow":
                cfg=_gpu_config()
                if cfg.get("enabled",True):
                    snap=_nvidia_smi_snapshot()
                    if not snap.get("available"):
                        if cfg.get("unknown_vram_policy","queue")=="queue": continue
                    else:
                        required=max(0,int(payload.get("estimated_vram_mb",0) or 0))
                        reserve=int(cfg.get("reserve_vram_mb",1800))
                        max_util=int(cfg.get("max_gpu_utilization",95))
                        suitable=any(g["memory_free_mb"]>=required+reserve and g["utilization_percent"]<max_util for g in snap["gpus"])
                        if not suitable: continue
            run_id=payload.get("orchestration_id")
            if run_id:
                plan=con.execute("SELECT status FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
                if not plan or plan["status"]!="running":
                    continue
            row=candidate;break
        if not row:
            con.commit(); return None
        changed=con.execute("UPDATE tasks SET status='running',updated_at=? WHERE id=? AND status='queued'",(now(),row["id"])).rowcount
        if changed:
            if row['task_type']=='continuity_review':
                con.execute("UPDATE continuity_review_jobs SET lease_until=? WHERE id=? AND status='queued'",(time.time()+60,payload.get('continuity_job_id')))
            if row['task_type']=='lip_repair':
                jid=json.loads(row['payload']).get('repair_job_id')
                con.execute("UPDATE lip_repair_jobs SET lease_until=? WHERE id=? AND status='queued'",(time.time()+60,jid))
            if row['task_type']=='lip_review':
                jid=json.loads(row['payload']).get('lip_job_id')
                con.execute("UPDATE lip_review_jobs SET lease_until=? WHERE id=? AND status='queued'",(time.time()+60,jid))
            if row['task_type']=='audio_review':
                jid=json.loads(row['payload']).get('audio_job_id')
                con.execute("UPDATE audio_review_jobs SET lease_until=? WHERE id=? AND status='queued'",(time.time()+60,jid))
            if row['task_type']=='semantic_review':
                try:
                    jid=json.loads(row['payload']).get('semantic_job_id')
                    con.execute("UPDATE semantic_review_jobs SET lease_until=? WHERE id=? AND status='queued'",(time.time()+60,jid))
                except (ValueError,TypeError):pass
            if row['task_type']=='avatar_h3':
                try:
                    jid=json.loads(row['payload']).get('avatar_job_id')
                    con.execute("UPDATE agent_avatar_jobs SET lease_until=? WHERE id=? AND status='queued'",(time.time()+60,jid))
                except (ValueError,TypeError):pass
            if row['task_type']=='agent_proposal':
                try:
                    sid=json.loads(row['payload']).get('agent_step_id')
                    con.execute("UPDATE agent_steps SET lease_until=? WHERE id=? AND status='queued'",(time.time()+60,sid))
                except (ValueError,TypeError):pass
            try:
                payload=json.loads(row["payload"]);run_id=payload.get("orchestration_id");step_id=payload.get("orchestration_step_id")
                if run_id and step_id:
                    plan=con.execute("SELECT steps FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
                    if plan:
                        steps=json.loads(plan["steps"])
                        for st in steps:
                            if st["id"]==step_id:st["status"]="running"
                        con.execute("UPDATE production_orchestrations SET steps=?,updated_at=? WHERE id=?",(json.dumps(steps,ensure_ascii=False),now(),run_id))
            except Exception: pass
        con.commit()
        return dict(row) if changed else None

def update_task(task_id:str,status:str,result:dict|None=None,error:str|None=None):
    run_id=None
    with connect() as con:
        row=con.execute("SELECT payload FROM tasks WHERE id=?",(task_id,)).fetchone()
        payload=json.loads(row["payload"]) if row else {}
        run_id=payload.get("orchestration_id");step_id=payload.get("orchestration_step_id")
        con.execute("UPDATE tasks SET status=?,result=?,error=?,updated_at=? WHERE id=?",
          (status,json.dumps(result,ensure_ascii=False) if result is not None else None,error,now(),task_id))
        if run_id and step_id:
            plan=con.execute("SELECT steps FROM production_orchestrations WHERE id=?",(run_id,)).fetchone()
            if plan:
                steps=json.loads(plan["steps"])
                for st in steps:
                    if st["id"]==step_id:
                        st["status"]="succeeded" if status=="succeeded" else "failed"
                        st["error"]=error
                con.execute("UPDATE production_orchestrations SET steps=?,updated_at=? WHERE id=?",(json.dumps(steps,ensure_ascii=False),now(),run_id))
        episode_id=payload.get("episode_pipeline_id");episode_stage_id=payload.get("episode_stage_id")
        if episode_id and episode_stage_id and status in {"succeeded","failed"}:
            episode=con.execute("SELECT stages FROM episode_pipelines WHERE id=?",(episode_id,)).fetchone()
            if episode:
                stages=json.loads(episode["stages"])
                idx=next((i for i,x in enumerate(stages) if x["id"]==episode_stage_id),None)
                if idx is not None:
                    stage=stages[idx]
                    if status=="succeeded":
                        stage["status"]="completed";stage["completed_at"]=now();stage["notes"]="Worker 已完成任务，产物由执行器返回"
                        key={"images":"image_refs","videos":"video_refs","voice":"audio_refs","edit":"render_ref"}.get(episode_stage_id,"task_result")
                        stage["artifacts"]={key:result or {}, "task_id":task_id}
                        if idx+1<len(stages) and stages[idx+1]["status"]=="pending": stages[idx+1]["status"]="ready"
                    else:
                        stage["status"]="blocked";stage["notes"]=str(error or "任务执行失败")[:1000]
                    episode_status="completed" if all(x["status"]=="completed" for x in stages) else ("blocked" if any(x["status"]=="blocked" for x in stages) else "in_progress")
                    con.execute("UPDATE episode_pipelines SET stages=?,status=?,updated_at=? WHERE id=?",
                      (json.dumps(stages,ensure_ascii=False),episode_status,now(),episode_id))
    if run_id and status in {"succeeded","failed"}:
        try: dispatch_orchestration(run_id)
        except Exception: pass

@serialized('comfy','ComfyUI任务')
def run_comfy_task(task:dict)->dict:
    payload=json.loads(task["payload"])
    workflow=payload.get("workflow")
    if not isinstance(workflow,dict) or not workflow:
        raise ValueError("任务 payload 必须包含 ComfyUI API 格式的 workflow 对象")
    submitted=request_json("/prompt",{"prompt":workflow,"client_id":CLIENT_ID})
    prompt_id=submitted.get("prompt_id")
    if not prompt_id:
        raise RuntimeError(f"ComfyUI 未返回 prompt_id：{submitted}")
    deadline=time.time()+int(payload.get("timeout_seconds",1800))
    while time.time()<deadline:
        history=request_json("/history/"+urllib.parse.quote(prompt_id,safe=""))
        item=history.get(prompt_id)
        if item:
            status=item.get("status",{})
            if status.get("status_str")=="error" or status.get("completed") is False and status.get("messages"):
                raise RuntimeError("ComfyUI 工作流执行失败："+json.dumps(status,ensure_ascii=False)[:2500])
            outputs=item.get("outputs",{})
            files=[]
            for node_id,node in outputs.items():
                for kind in ("images","gifs","videos","audio"):
                    for index,info in enumerate(node.get(kind,[]) or []):
                        ext=Path(info.get("filename","output.bin")).suffix or ".bin"
                        target=DATA_ROOT/"media"/task["id"]/f"node-{node_id}-{kind}-{index}{ext}"
                        files.append(download_output(info,target))
            if status.get("completed") or outputs:
                if not files:
                    raise RuntimeError("ComfyUI 已结束，但没有发现可下载的图片/视频/音频输出")
                return {"provider":"comfyui","prompt_id":prompt_id,"files":files,"output_nodes":list(outputs.keys())}
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"ComfyUI 工作流超时（{payload.get('timeout_seconds',1800)} 秒），prompt_id={prompt_id}")


def run_piper_task(task:dict)->dict:
    payload=json.loads(task["payload"])
    executable=os.environ.get("PIPER_EXECUTABLE","piper")
    model=str(payload.get("voice_id") or os.environ.get("PIPER_VOICE_MODEL","")).strip()
    if not model:
        raise RuntimeError("未配置 Piper 音色模型：请设置 PIPER_VOICE_MODEL，或在角色音色档案 voice_id 中填写 .onnx 模型路径")
    model_path=Path(model).expanduser()
    if not model_path.is_file():
        raise FileNotFoundError(f"Piper 音色模型文件不存在：{model_path}")
    speed=max(0.5,min(2.0,float(payload.get("speed",1))))
    length_scale=1.0/speed
    out_dir=DATA_ROOT/"audio"/task["id"]
    out_dir.mkdir(parents=True,exist_ok=True)
    output=out_dir/"speech.wav"
    cmd=[executable,"--model",str(model_path),"--output_file",str(output),"--length_scale",str(length_scale)]
    try:
        completed=subprocess.run(cmd,input=str(payload["text"]).encode("utf-8"),
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=int(os.environ.get("PIPER_TIMEOUT_SECONDS","180")),
            check=False)
    except FileNotFoundError as exc:
        raise RuntimeError("找不到 Piper 可执行文件；请安装 Piper 并设置 PIPER_EXECUTABLE") from exc
    if completed.returncode!=0:
        raise RuntimeError("Piper 执行失败："+completed.stderr.decode("utf-8",errors="replace")[-2000:])
    if not output.is_file() or output.stat().st_size==0:
        raise RuntimeError("Piper 未生成有效 WAV 文件")
    return {"provider":"piper","line_id":payload.get("line_id"),"character":payload.get("character"),
            "audio_path":str(output),"audio_url":f"/audio/{task['id']}/speech.wav",
            "size_bytes":output.stat().st_size,"format":"wav"}


def _lookup_media(media_id:str)->Path:
    with connect() as con:
        row=con.execute("SELECT stored_name FROM media_assets WHERE id=?",(media_id,)).fetchone()
    if not row:
        raise FileNotFoundError(f"媒体素材 ID 不存在：{media_id}")
    path=DATA_ROOT/"media_uploads"/row["stored_name"]
    if not path.is_file():
        raise FileNotFoundError(f"媒体文件不存在：{path}")
    return path

def _ffmpeg_escape_filter_path(path:Path)->str:
    return str(path.resolve()).replace("\\","/").replace(":","\\:").replace("'","\\'")

def run_ffmpeg_render(task:dict)->dict:
    payload=json.loads(task["payload"])
    timeline=payload.get("timeline",{})
    clips=timeline.get("clips",[])
    video_clips=sorted([c for c in clips if c.get("track")=="video"],key=lambda x:float(x.get("start",0)))
    audio_clips=[c for c in clips if c.get("track")=="audio"]
    subtitle_clips=[c for c in clips if c.get("track")=="subtitle"]
    if not video_clips:
        raise ValueError("时间轴至少需要一个视频片段")
    ffmpeg=os.environ.get("FFMPEG_EXECUTABLE","ffmpeg")
    output_cfg=payload.get("output",{})
    # 优先用项目参数表的实际像素值：比例+分辨率档位只是"没有规格时的兜底"。
    # 不早一点收口的话，分镜按 768×1280 出图、剪辑又放大到 1080×1920，白白重采样一次。
    try:
        explicit_w=int(output_cfg.get("width") or 0); explicit_h=int(output_cfg.get("height") or 0)
    except (TypeError,ValueError):
        explicit_w=explicit_h=0
    if explicit_w>0 and explicit_h>0:
        width,height=explicit_w,explicit_h
    else:
        ratio=output_cfg.get("aspect_ratio","9:16")
        if ratio=="16:9": width,height=1920,1080
        elif ratio=="1:1": width,height=1080,1080
        else: width,height=1080,1920
        resolution=output_cfg.get("resolution","1080p")
        if resolution=="720p": width=round(width*2/3);height=round(height*2/3)
        elif resolution=="1440p": width=round(width*4/3);height=round(height*4/3)
    fps=max(1,min(60,int(output_cfg.get("fps",24))))
    duration=max(float(timeline.get("duration_sec",0) or 0),
                 max(float(c.get("start",0))+float(c.get("duration",5)) for c in video_clips))
    if duration<=0 or duration>3600: raise ValueError("成片时长必须在 0 到 3600 秒之间")
    render_dir=DATA_ROOT/"media_uploads"/"renders"
    render_dir.mkdir(parents=True,exist_ok=True)
    output=render_dir/f"{task['id']}.mp4"
    cmd=[ffmpeg,"-y","-hide_banner","-loglevel","error",
         "-f","lavfi","-i",f"color=c=black:s={width}x{height}:r={fps}:d={duration}"]
    input_index=1
    video_map=[]
    for c in video_clips:
        src=str(c.get("source",""))
        path=_lookup_media(src)
        start=max(0,float(c.get("start",0)));length=max(.05,float(c.get("duration",5)))
        trim=max(0,float(c.get("trimIn",0)))
        cmd += ["-ss",str(trim),"-t",str(length),"-i",str(path)]
        video_map.append((input_index,c,start,length));input_index+=1
    audio_map=[]
    for c in audio_clips:
        src=str(c.get("source",""))
        if not src: continue
        path=_lookup_media(src)
        start=max(0,float(c.get("start",0)));length=max(.05,float(c.get("duration",5)))
        trim=max(0,float(c.get("trimIn",0)))
        cmd += ["-ss",str(trim),"-t",str(length),"-i",str(path)]
        audio_map.append((input_index,c,start,length));input_index+=1
    filters=[]
    last="base0"
    filters.append("[0:v]format=yuv420p[base0]")
    for n,(idx,c,start,length) in enumerate(video_map,1):
        filters.append(f"[{idx}:v]setpts=PTS-STARTPTS+{start}/TB,scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},format=yuv420p[v{n}]")
        out=f"base{n}"
        filters.append(f"[{last}][v{n}]overlay=0:0:eof_action=pass:enable='between(t,{start},{start+length})'[{out}]")
        last=out
    audio_labels=[]
    for n,(idx,c,start,length) in enumerate(audio_map,1):
        volume=max(0,min(4,float(c.get("volume",1))))
        delay=int(start*1000)
        label=f"a{n}"
        filters.append(f"[{idx}:a]atrim=duration={length},asetpts=PTS-STARTPTS,volume={volume},adelay={delay}|{delay}[{label}]")
        audio_labels.append(f"[{label}]")
    if audio_labels:
        filters.append("".join(audio_labels)+f"amix=inputs={len(audio_labels)}:duration=longest:dropout_transition=2[aout]")
    # Subtitle clips are converted to an SRT overlay using clip source text.
    srt_path=None
    text_subs=[c for c in subtitle_clips if str(c.get("source","")).strip()]
    if text_subs:
        def ts(value):
            ms=max(0,int(float(value)*1000));h=ms//3600000;m=(ms%3600000)//60000;sec=(ms%60000)//1000;mill=ms%1000
            return f"{h:02}:{m:02}:{sec:02},{mill:03}"
        srt_path=render_dir/f"{task['id']}.srt"
        rows=[]
        for n,c in enumerate(sorted(text_subs,key=lambda x:float(x.get("start",0))),1):
            st=float(c.get("start",0));en=st+max(.1,float(c.get("duration",3)))
            text=str(c.get("source","")).replace("\r","").strip()
            rows.extend([str(n),f"{ts(st)} --> {ts(en)}",text,""])
        srt_path.write_text("\n".join(rows),encoding="utf-8-sig")
        filters.append(f"[{last}]subtitles='{_ffmpeg_escape_filter_path(srt_path)}'[vout]")
        video_label="[vout]"
    else:
        video_label=f"[{last}]"
    filter_graph=";".join(filters)
    cmd += ["-filter_complex",filter_graph,"-map",video_label]
    if audio_labels: cmd += ["-map","[aout]"]
    else: cmd += ["-an"]
    cmd += ["-t",str(duration),"-r",str(fps),"-c:v","libx264","-preset",os.environ.get("FFMPEG_PRESET","medium"),
            "-crf",os.environ.get("FFMPEG_CRF","20"),"-pix_fmt","yuv420p"]
    if audio_labels: cmd += ["-c:a","aac","-b:a","192k"]
    cmd += ["-movflags","+faststart",str(output)]
    timeout=int(os.environ.get("80ERA_FFMPEG_TIMEOUT","7200"))
    try:
        proc=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False)
    except FileNotFoundError as exc:
        raise RuntimeError("找不到 FFmpeg；请安装 FFmpeg 并设置 FFMPEG_EXECUTABLE") from exc
    if proc.returncode!=0:
        raise RuntimeError("FFmpeg 渲染失败："+proc.stderr.decode("utf-8",errors="replace")[-5000:])
    if not output.is_file() or output.stat().st_size==0:
        raise RuntimeError("FFmpeg 未生成有效 MP4 文件")
    return {"provider":"ffmpeg","output_path":str(output),
            "output_url":f"/media/renders/{output.name}","size_bytes":output.stat().st_size,
            "duration_sec":duration,"resolution":f"{width}x{height}","fps":fps,"format":"mp4"}

def _process(task:dict):
    if task['task_type']=='continuity_review':
        from app.continuity_review import execute
        return execute(task)
    if task['task_type']=='lip_repair':
        from app.lip_repair import execute
        execute(task)
        return
    if task['task_type']=='lip_review':
        from app.lip_review import execute
        execute(task)
        return
    if task['task_type']=='audio_review':
        from app.audio_review import execute
        execute(task)
        return
    if task['task_type']=='semantic_review':
        from app.semantic_review import execute
        execute(task)
        return
    if task['task_type']=='avatar_h3':
        from app.local_avatar import execute
        execute(task)
        return
    if task['task_type']=='agent_proposal':
        from app.agent_platform import execute
        execute(task)
        return
    try:
        if task["task_type"]=="comfyui_workflow":
            result=run_comfy_task(task)
        elif task["task_type"]=="piper_tts":
            result=run_piper_task(task)
        elif task["task_type"]=="ffmpeg_render":
            result=run_ffmpeg_render(task)
        else:
            raise ValueError(f"Worker 不支持任务类型：{task['task_type']}")
        update_task(task["id"],"succeeded",result=result)
    except Exception as exc:
        update_task(task["id"],"failed",error=f"{type(exc).__name__}: {exc}")

def process(task:dict):
    from app.compute_serial import guard,Busy
    payload=json.loads(task['payload'])
    gpu=task['task_type'] in ('comfyui_workflow','avatar_h3','semantic_review','lip_repair') or task['task_type'] in ('agent_proposal','continuity_review') and payload.get('local_gpu')
    if not gpu:return _process(task)
    try:
        with guard('text' if task['task_type']=='agent_proposal' else 'comfy','Worker · '+task['id']):return _process(task)
    except Busy as exc:
        payload['_gpu_not_before']=time.time()+2
        with connect() as con:
            con.execute("UPDATE tasks SET status='queued',error=?,payload=?,updated_at=? WHERE id=? AND status='running'",(str(exc.detail),json.dumps(payload),now(),task['id']))
            if task['task_type']=='agent_proposal':
                con.execute("UPDATE agent_steps SET error=? WHERE id=? AND status='queued'",(str(exc.detail),payload.get('agent_step_id')))
            if task['task_type']=='avatar_h3':
                con.execute("UPDATE agent_avatar_jobs SET error=?,lease_until=NULL WHERE id=? AND status='queued'",(str(exc.detail),payload.get('avatar_job_id')))
            if task['task_type']=='continuity_review':
                con.execute("UPDATE continuity_review_jobs SET error=?,lease_until=NULL WHERE id=? AND status='queued'",(str(exc.detail),payload.get('continuity_job_id')))
            if task['task_type']=='lip_repair':
                con.execute("UPDATE lip_repair_jobs SET error=?,lease_until=NULL WHERE id=? AND status='queued'",(str(exc.detail),payload.get('repair_job_id')))
            if task['task_type']=='semantic_review':
                con.execute("UPDATE semantic_review_jobs SET error=?,lease_until=NULL WHERE id=? AND status='queued'",(str(exc.detail),payload.get('semantic_job_id')))
            if payload.get('orchestration_id'):
                plan=con.execute('SELECT steps FROM production_orchestrations WHERE id=?',(payload['orchestration_id'],)).fetchone()
                if plan:
                    steps=json.loads(plan['steps'])
                    for step in steps:
                        if step.get('task_id')==task['id'] and step.get('status')=='running':step['status']='queued'
                    con.execute('UPDATE production_orchestrations SET steps=?,updated_at=? WHERE id=?',(json.dumps(steps,ensure_ascii=False),now(),payload['orchestration_id']))

def _process_logged(task:dict):
    print(f"Processing task {task['id']} ({task['task_type']})")
    process(task)
    print(f"Finished task {task['id']}")

def main():
    print(f"80era Worker pool started. ComfyUI={COMFY_URL}")
    # A fixed upper bound; live scheduler settings gate how many tasks can be claimed.
    with ThreadPoolExecutor(max_workers=16,thread_name_prefix="80era-worker") as pool:
        futures:set[Future]=set()
        while True:
            from app.agent_platform import recover
            recover()
            from app.local_avatar import recover as recover_avatar
            recover_avatar()
            from app.semantic_review import recover as recover_semantic
            recover_semantic()
            from app.audio_review import recover as recover_audio
            recover_audio()
            from app.lip_review import recover as recover_lip
            recover_lip()
            from app.lip_repair import recover as recover_repair
            recover_repair()
            from app.continuity_review import recover as recover_continuity
            recover_continuity()
            futures={f for f in futures if not f.done()}
            task=claim_one()
            if task is None:
                time.sleep(POLL_SECONDS); continue
            futures.add(pool.submit(_process_logged,task))

if __name__=="__main__":
    main()
