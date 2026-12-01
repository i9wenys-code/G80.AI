"""Offline CPU SyncNet v2 measurements for one explicitly selected single-face interval.
Architecture/weights: Chung & Zisserman, ACCV 2016, https://www.robots.ox.ac.uk/~vgg/software/lipsync/.
This adapter is independently implemented; research weights are never bundled.
"""
import hashlib,json,os,sys,time,wave,subprocess
from pathlib import Path

MODEL_SHA='961e8696f888fce4f3f3a6c3d5b3267cf5b343100b238e79b2659bff2c605442'
FACE_SHA='64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff'
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def network():
    import torch.nn as nn
    def branch(dim,channels,kernels,paddings,pools):
        layers=[];conv=nn.Conv2d if dim==2 else nn.Conv3d;bn=nn.BatchNorm2d if dim==2 else nn.BatchNorm3d;pool=nn.MaxPool2d if dim==2 else nn.MaxPool3d
        for i,(inc,out) in enumerate(zip(channels,channels[1:])):
            stride=(1,2,2) if dim==3 and i in (0,1) else 1
            layers.extend([conv(inc,out,kernels[i],stride=stride,padding=paddings[i]),bn(out),nn.ReLU()])
            if i in pools:layers.append(pool(**pools[i]))
        return nn.Sequential(*layers)
    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.netcnnaud=branch(2,[1,64,192,384,256,256,512],[(3,3)]*5+[(5,4)],[1]*5+[0],
                {0:{'kernel_size':(1,1)},1:{'kernel_size':(3,3),'stride':(1,2)},4:{'kernel_size':(3,3),'stride':(2,2)}})
            self.netcnnlip=branch(3,[3,96,256,256,256,256,512],[(5,7,7),(1,5,5)]+[(1,3,3)]*3+[(1,6,6)],
                [0,(0,1,1),(0,1,1),(0,1,1),(0,1,1),0],
                {0:{'kernel_size':(1,3,3),'stride':(1,2,2)},1:{'kernel_size':(1,3,3),'stride':(1,2,2),'padding':(0,1,1)},4:{'kernel_size':(1,3,3),'stride':(1,2,2)}})
            self.netfcaud=nn.Sequential(nn.Linear(512,512),nn.BatchNorm1d(512),nn.ReLU(),nn.Linear(512,1024))
            self.netfclip=nn.Sequential(nn.Linear(512,512),nn.BatchNorm1d(512),nn.ReLU(),nn.Linear(512,1024))
        def embed(self,lip,aud):
            return self.netfclip(self.netcnnlip(lip).flatten(1)),self.netfcaud(self.netcnnaud(aud).flatten(1))
    return Net()

def main():
    request=Path(sys.argv[1]).resolve();output=Path(sys.argv[2]).resolve()
    if request.parent!=output.parent or request.stat().st_size>20000:raise ValueError('Invalid request')
    spec=json.loads(request.read_text(encoding='utf-8'));clip=request.parent/spec['clip_name']
    if clip.is_symlink() or clip.resolve().parent!=request.parent or sha(clip)!=spec['clip_sha256']:raise ValueError('Clip changed')
    for key,expected in (('model',MODEL_SHA),('face_model',FACE_SHA)):
        if sha(Path(spec[key]))!=expected:raise ValueError('Pinned model hash mismatch')
    for key in list(os.environ):
        if key.lower().endswith('_proxy'):os.environ.pop(key,None)
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    def audit(event,args):
        if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('Network forbidden in offline lip measurement')
    sys.addaudithook(audit);sys.path.insert(0,str(Path(__file__).parent/'_vendor'))
    import numpy as np,cv2,torch,mediapipe as mp
    from python_speech_features import mfcc
    from scipy.signal import medfilt
    torch.set_num_threads(6);started=time.monotonic();reasons=[]
    audio=request.parent/'audio.wav'
    p=subprocess.run([spec['ffmpeg'],'-nostdin','-v','error','-i',str(clip),'-vn','-ac','1','-ar','16000','-c:a','pcm_s16le','-y',str(audio)],capture_output=True,timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
    if p.returncode:raise ValueError('Cannot decode the selected audio')
    with wave.open(str(audio),'rb') as f:samples=np.frombuffer(f.readframes(f.getnframes()),dtype=np.int16)
    if not 32000<=len(samples)<=16000*16:raise ValueError('Need 2 to 15 seconds of real audio')
    opts=mp.tasks.vision.FaceLandmarkerOptions(base_options=mp.tasks.BaseOptions(model_asset_path=spec['face_model']),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,num_faces=2,min_face_detection_confidence=.5,min_face_presence_confidence=.5,min_tracking_confidence=.5)
    frames=[];boxes=[];mouth=[];multiple=0;small=0;cap=cv2.VideoCapture(str(clip))
    try:
        fps=cap.get(cv2.CAP_PROP_FPS)
        if abs(fps-25)>.01:raise ValueError('Expected normalized 25fps clip')
        with mp.tasks.vision.FaceLandmarker.create_from_options(opts) as detector:
            while len(frames)<401:
                ok,bgr=cap.read()
                if not ok:break
                h,w=bgr.shape[:2]
                if max(h,w)>640:raise ValueError('Frame exceeds normalized limit')
                result=detector.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB,data=cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB)),len(frames)*40)
                pts=result.face_landmarks;multiple+=len(pts)>1;box=None;ratio=None
                if len(pts)==1:
                    xs=[p.x*w for p in pts[0]];ys=[p.y*h for p in pts[0]];box=[min(xs),min(ys),max(xs),max(ys)]
                    if box[2]-box[0]<60 or box[3]-box[1]<60:small+=1
                    upper,lower,left,right=[pts[0][i] for i in (13,14,61,291)]
                    ratio=float(np.hypot((upper.x-lower.x)*w,(upper.y-lower.y)*h)/max(1,np.hypot((left.x-right.x)*w,(left.y-right.y)*h)))
                frames.append(bgr);boxes.append(box);mouth.append(ratio)
    finally:cap.release()
    n=len(frames)
    if not 50<=n<=400:raise ValueError('Need 2 to 15 seconds of video')
    valid=[i for i,b in enumerate(boxes) if b is not None];coverage=len(valid)/n
    if coverage<.95:reasons.append('single_face_coverage_below_95_percent')
    if multiple:reasons.append('multiple_faces_detected')
    if small>n*.05:reasons.append('face_too_small')
    if abs(n/25-len(samples)/16000)>.08:reasons.append('audio_video_available_durations_differ')
    rms=float(np.sqrt(np.mean((samples.astype(np.float32)/32768)**2)))
    if rms<.0001:reasons.append('audio_is_silent_or_too_quiet')
    motion=float(np.percentile([m for m in mouth if m is not None],95)-np.percentile([m for m in mouth if m is not None],5)) if valid else 0
    if motion<.015:reasons.append('insufficient_visible_mouth_motion')
    aligned=[];centers=[]
    if valid:
        all_boxes=np.array([np.interp(np.arange(n),valid,[boxes[i][k] for i in valid]) for k in range(4)]).T
        center=(all_boxes[:,:2]+all_boxes[:,2:])/2;size=np.max(all_boxes[:,2:]-all_boxes[:,:2],axis=1)/2
        if np.max(np.linalg.norm(np.diff(center,axis=0),axis=1)/np.maximum(size[:-1],1))>.5:reasons.append('possible_cut_or_track_jump')
        center=np.stack([medfilt(center[:,k],13) for k in (0,1)],axis=1);size=medfilt(size,13)
        for i,bgr in enumerate(frames):
            if spec['crop_mode']=='already_cropped':crop=bgr
            else:
                x,y=center[i];s=size[i];padding=int(s*2)+2;padded=cv2.copyMakeBorder(bgr,padding,padding,padding,padding,cv2.BORDER_CONSTANT,value=(110,110,110))
                x+=padding;y+=padding;crop=padded[int(y-s):int(y+s*1.8),int(x-s*1.4):int(x+s*1.4)]
            if not crop.size:raise ValueError('Invalid face crop')
            aligned.append(cv2.resize(crop,(224,224)));centers.append([float(v) for v in center[i]])
    images=[]
    for k,index in enumerate((0,n//2,n-1)):
        target=request.parent/f'frame-{k}.jpg';im=frames[index].copy()
        if boxes[index]:
            b=boxes[index];cv2.rectangle(im,(int(b[0]),int(b[1])),(int(b[2]),int(b[3])),(0,220,0),1)
        cv2.imwrite(str(target),im);images.append({'name':target.name,'sha256':sha(target),'at_sec':round(index/25,3)})
    diagnostics=None
    if not reasons:
        model=network();weights=torch.load(spec['model'],map_location='cpu',weights_only=True);model.load_state_dict(weights,strict=True);model.eval()
        features=mfcc(samples,16000).T;count=min(n,len(samples)//640)-5
        video=torch.from_numpy(np.stack(aligned).transpose(3,0,1,2).copy()).float();aud=torch.from_numpy(features.copy()).float()
        lip_parts=[];aud_parts=[]
        with torch.inference_mode():
            for start in range(0,count,8):
                indices=range(start,min(start+8,count));v=torch.stack([video[:,i:i+5] for i in indices]);a=torch.stack([aud[:,i*4:i*4+20].unsqueeze(0) for i in indices])
                lv,av=model.embed(v,a);lip_parts.append(lv);aud_parts.append(av)
            lv=torch.cat(lip_parts);av=torch.cat(aud_parts);padded=torch.nn.functional.pad(av,(0,0,15,15))
            distances=torch.stack([torch.linalg.vector_norm(lv-padded[k:k+count],dim=1).mean() for k in range(31)])
        best=int(distances.argmin());confidence=float(distances.median()-distances[best]);offset=15-best
        diagnostics={'offset_frames':offset,'audio_delay_relative_to_video_ms':-offset*40,'min_distance':float(distances[best]),'confidence_gap':confidence,
            'confidence_is_probability':False,'distance_curve':[float(x) for x in distances],'feature_windows':count,'search_range_ms':[-600,600]}
        if confidence<3:reasons.append('low_model_confidence_gap')
        if best in (0,30):reasons.append('best_offset_at_search_boundary')
        del model
    payload={'request_sha256':sha(request),'model_sha256':MODEL_SHA,'face_model_sha256':FACE_SHA,'helper_pid':os.getpid(),'cloud_calls':0,'device':'cpu',
        'status':'measured_hint' if not reasons else 'insufficient_evidence','reasons':reasons,'metrics':diagnostics,
        'video_frames':n,'duration_sec':n/25,'single_face_fraction':round(coverage,4),'multiple_face_frames':multiple,'mouth_motion_range':motion,'audio_rms':rms,
        'images':images,'crop_mode':spec['crop_mode'],'audio_sha256':sha(audio),'elapsed_sec':round(time.monotonic()-started,3),
        'automatic_quality_pass':False,'phoneme_accuracy_checked':False,'research_model':True}
    temp=output.with_suffix('.tmp');temp.write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False),encoding='utf-8');temp.replace(output)

if __name__=='__main__':main()
