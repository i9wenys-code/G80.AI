"""Offline MuseTalk 1.5 pilot: existing video frames, conservative lower-face mask.
Based on the MIT-licensed MuseTalk architecture; replaces OpenMMLab preprocessing
with the already installed MediaPipe detector. No original frame looping.
"""
import hashlib,json,math,os,subprocess,sys,time,wave
from pathlib import Path

def sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def main():
    request=Path(sys.argv[1]).resolve();spec=json.loads(request.read_text(encoding='utf-8'));folder=request.parent
    source=Path(spec['video']);models=Path(spec['models']);manifest=json.loads((models/'manifest.json').read_text())
    if sha(source)!=spec['source_sha256']:raise ValueError('Source video changed')
    if sha(spec['face_model'])!='64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff':raise ValueError('Face model changed')
    for f in manifest['files']:
        if sha(models/f['file'])!=f['sha256']:raise ValueError('Model changed: '+f['file'])
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1';os.environ['HF_HUB_DISABLE_TELEMETRY']='1'
    for k in list(os.environ):
        if k.lower().endswith('_proxy'):os.environ.pop(k,None)
    def audit(event,args):
        if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('Offline repair forbids network')
    sys.addaudithook(audit)
    import cv2,numpy as np,torch,mediapipe as mp
    from diffusers import AutoencoderKL,UNet2DConditionModel
    from transformers import WhisperModel,AutoFeatureExtractor
    from scipy.signal import medfilt
    started=time.monotonic();torch.set_num_threads(6);torch.manual_seed(0)
    if not torch.cuda.is_available():raise ValueError('Pilot requires verified CUDA runtime')
    ffmpeg=spec['ffmpeg'];audio=folder/'audio.wav'
    r=subprocess.run([ffmpeg,'-nostdin','-v','error','-i',str(source),'-vn','-ar','16000','-ac','1','-c:a','pcm_s16le','-y',str(audio)],capture_output=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode:raise ValueError('Audio decode failed')
    with wave.open(str(audio),'rb') as wav:samples=np.frombuffer(wav.readframes(wav.getnframes()),dtype=np.int16).astype(np.float32)/32768
    cap=cv2.VideoCapture(str(source));fps=cap.get(cv2.CAP_PROP_FPS);frames=[];boxes=[];mouths=[]
    if not 15<=fps<=60:raise ValueError('Unsupported source fps')
    opts=mp.tasks.vision.FaceLandmarkerOptions(base_options=mp.tasks.BaseOptions(model_asset_path=spec['face_model']),running_mode=mp.tasks.vision.RunningMode.VIDEO,num_faces=2)
    with mp.tasks.vision.FaceLandmarker.create_from_options(opts) as detector:
        while True:
            ok,bgr=cap.read()
            if not ok:break
            h,w=bgr.shape[:2]
            if len(frames)>=fps*8 or max(w,h)>1280:raise ValueError('Short repair limited to 8 seconds and 1280px')
            result=detector.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB,data=cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB)),round(len(frames)*1000/fps))
            if len(result.face_landmarks)!=1:raise ValueError('Each frame requires exactly one visible face; no skipped or repeated source frames')
            pts=result.face_landmarks[0];x=np.array([p.x*w for p in pts]);y=np.array([p.y*h for p in pts]);nose=y[6];chin=y[152]
            box=[max(0,int(min(x))),max(0,int(nose-(chin-nose))),min(w,int(max(x))+1),min(h,int(chin)+11)]
            if min(box[2]-box[0],box[3]-box[1])<80:raise ValueError('Face too small for pilot')
            mouths.append({'x':float((x[61]+x[291])/2),'y':float((y[13]+y[14])/2),'width':float(abs(x[291]-x[61])),'nose':float(nose),'chin':float(chin)})
            boxes.append(box);frames.append(bgr)
    cap.release();n=len(frames)
    if n<fps*2 or abs(n/fps-len(samples)/16000)>.09:raise ValueError('Need 2 to 8 seconds with matched audio/video durations')
    boxes=np.stack([medfilt(np.array(boxes)[:,i],7) for i in range(4)],axis=1).astype(int)
    print('Preflight passed, loading local weights',flush=True)
    dtype=torch.float16;device='cuda'
    with torch.device('meta'):net=UNet2DConditionModel.from_config(json.loads((models/'musetalkV15/musetalk.json').read_text()))
    state=torch.load(models/'musetalkV15/unet.pth',map_location='cpu',weights_only=True);net.load_state_dict(state,assign=True);del state
    net=net.to(device=device,dtype=dtype).eval();net.set_attention_slice('auto')
    vae=AutoencoderKL.from_pretrained(models/'sd-vae',local_files_only=True,use_safetensors=True,torch_dtype=torch.float32).to(device).eval()
    whisper=WhisperModel.from_pretrained(models/'whisper',local_files_only=True,use_safetensors=True,torch_dtype=dtype).to(device).eval()
    extractor=AutoFeatureExtractor.from_pretrained(models/'whisper',local_files_only=True)
    with torch.inference_mode():
        mel=extractor(samples,return_tensors='pt',sampling_rate=16000).input_features.to(device=device,dtype=dtype)
        audio_states=torch.stack(whisper.encoder(mel,output_hidden_states=True).hidden_states,dim=2)[:,:math.floor(len(samples)/16000*50)]
        step=50/fps;pad=math.ceil(step)*2;audio_states=torch.cat([torch.zeros_like(audio_states[:,:pad]),audio_states,torch.zeros_like(audio_states[:,:pad*3])],dim=1)
        prompts=torch.stack([audio_states[0,math.floor(i*step):math.floor(i*step)+10].reshape(50,384) for i in range(n)])
    del whisper;torch.cuda.empty_cache()
    position=torch.arange(50,device=device,dtype=torch.float32).unsqueeze(1);freq=torch.exp(torch.arange(0,384,2,device=device)*(-math.log(10000)/384))
    pe=torch.zeros((50,384),device=device);pe[:,0::2]=torch.sin(position*freq);pe[:,1::2]=torch.cos(position*freq);pe=pe.to(dtype)
    output=folder/'candidate-master.mkv';h,w=frames[0].shape[:2]
    cmd=[ffmpeg,'-nostdin','-v','error','-f','rawvideo','-pix_fmt','bgr24','-s',f'{w}x{h}','-r',str(fps),'-i','pipe:0','-i',str(source),'-map','0:v:0','-map','1:a:0','-c:v','ffv1','-c:a','copy','-y',str(output)]
    changes=[];max_outside=0;mask_dir=folder/'masks';mask_dir.mkdir(exist_ok=True)
    with (folder/'encode.log').open('wb') as log:
        process=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            with torch.inference_mode():
                for start in range(0,n,4):
                    batch=frames[start:start+4];crops=[]
                    for i,bgr in enumerate(batch,start):
                        x1,y1,x2,y2=boxes[i];crops.append(cv2.cvtColor(cv2.resize(bgr[y1:y2,x1:x2],(256,256),interpolation=cv2.INTER_LANCZOS4),cv2.COLOR_BGR2RGB))
                    rgb=torch.from_numpy(np.stack(crops).transpose(0,3,1,2).copy()).to(device=device,dtype=dtype)/127.5-1
                    masked=rgb.clone();masked[:,:,128:]=-1
                    scale=vae.config.scaling_factor
                    latents=torch.cat([vae.encode(masked.float()).latent_dist.sample()*scale,vae.encode(rgb.float()).latent_dist.sample()*scale],dim=1).to(dtype)
                    prediction=net(latents,torch.tensor([0],device=device),encoder_hidden_states=prompts[start:start+len(batch)]+pe).sample
                    decoded=vae.decode(prediction.float()/scale).sample
                    if not torch.isfinite(decoded).all():raise ValueError('VAE produced nonfinite pixels; no candidate accepted')
                    reconstructed=((decoded/2+.5).clamp(0,1).permute(0,2,3,1).float().cpu().numpy()*255).round().astype(np.uint8)[...,::-1]
                    for j,original in enumerate(batch):
                        i=start+j;x1,y1,x2,y2=boxes[i];face=cv2.resize(reconstructed[j],(x2-x1,y2-y1),interpolation=cv2.INTER_LANCZOS4)
                        m=mouths[i];mask=np.zeros((h,w),np.uint8);cy=(m['y']+m['chin'])/2;rx=max(8,m['width']*.9);ry=max(8,(m['chin']-m['nose'])*.48)
                        cv2.ellipse(mask,(round(m['x']),round(cy)),(round(rx),round(ry)),0,0,360,255,-1)
                        mask=cv2.GaussianBlur(mask,(15,15),3);mask[:y1]=0;mask[y2:]=0;mask[:,:x1]=0;mask[:,x2:]=0
                        out=original.copy();alpha=mask[y1:y2,x1:x2,None].astype(np.float32)/255
                        out[y1:y2,x1:x2]=np.rint(face*alpha+original[y1:y2,x1:x2]*(1-alpha)).astype(np.uint8)
                        diff=np.abs(out.astype(np.int16)-original.astype(np.int16));outside=int(diff[mask==0].max()) if np.any(mask==0) else 0;max_outside=max(max_outside,outside)
                        cv2.imwrite(str(mask_dir/f'{i:04}.png'),mask);changes.append(float(diff[mask>0].mean()))
                        if i in (0,n//2,n-1):cv2.imwrite(str(folder/f'candidate-{i}.jpg'),out)
                        process.stdin.write(out.tobytes())
                    print('Repaired source frames',min(start+4,n),'/',n,flush=True)
            process.stdin.close();code=process.wait(timeout=90)
            if code:raise ValueError('Candidate encoding failed')
        finally:
            if process.poll() is None:process.kill();process.wait(timeout=15)
    preview=folder/'candidate-preview.mp4'
    p=subprocess.run([ffmpeg,'-nostdin','-v','error','-i',str(output),'-map','0:v:0','-map','0:a:0','-c:v','libx264','-crf','17','-pix_fmt','yuv420p','-c:a','copy','-y',str(preview)],capture_output=True,timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode:raise ValueError('Preview encode failed')
    def audio_payload(path):
        p=subprocess.run([ffmpeg,'-nostdin','-v','error','-i',str(path),'-map','0:a:0','-c:a','copy','-f','hash','-hash','sha256','-'],capture_output=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
        if p.returncode:raise ValueError('Cannot verify original audio payload')
        return p.stdout.decode().strip()
    source_audio=audio_payload(source)
    if source_audio!=audio_payload(output) or source_audio!=audio_payload(preview):raise ValueError('Audio payload changed')
    ca=cv2.VideoCapture(str(source));cb=cv2.VideoCapture(str(output));decoded_count=0;decoded_outside=0
    while True:
        ok,a=ca.read();ok2,b=cb.read()
        if ok!=ok2:raise ValueError('Source frame count changed')
        if not ok:break
        mask=cv2.imread(str(mask_dir/f'{decoded_count:04}.png'),cv2.IMREAD_GRAYSCALE)
        decoded_outside=max(decoded_outside,int(np.abs(a.astype(np.int16)-b.astype(np.int16))[mask==0].max()));decoded_count+=1
    ca.release();cb.release()
    if decoded_count!=n or decoded_outside:raise ValueError('Lossless master changed pixels outside edit mask')
    result={'request_sha256':sha(request),'helper_pid':os.getpid(),'model_manifest_sha256':sha(models/'manifest.json'),'encoded_audio_sha256':source_audio,'lossless_outside_mask_max_difference':decoded_outside,'source_sha256':sha(source),'frames':n,'fps':fps,'width':w,'height':h,'master_sha256':sha(output),'preview_sha256':sha(preview),
        'outside_edit_mask_max_pixel_difference_before_encoding':max_outside,'mean_changed_area_pixel_difference':float(np.mean(changes)),
        'mask_sha256':{p.name:sha(p) for p in sorted(mask_dir.glob('*.png'))},'original_audio_stream_copied':True,'source_frames_looped':False,'preprocessing':'MediaPipe bbox + conservative feathered lower-face mask; adapted from MuseTalk1.5',
        'elapsed_sec':round(time.monotonic()-started,3),'cloud_calls':0,'automatic_quality_pass':False,'video':str(preview),'master':str(output)}
    (folder/'result.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print('Candidate written; manual review required.',flush=True)

if __name__=='__main__':main()
