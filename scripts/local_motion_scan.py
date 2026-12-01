"""Offline streaming frame-change/optical-flow hints, not action or identity recognition."""
import collections,hashlib,json,os,sys,time
from pathlib import Path
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def main():
    request=Path(sys.argv[1]).resolve();output=Path(sys.argv[2]).resolve()
    if output.parent!=request.parent or request.stat().st_size>20000:raise ValueError('Invalid request')
    spec=json.loads(request.read_text(encoding='utf-8'))
    if len(spec['clips'])!=2:raise ValueError('Two clips required')
    def audit(event,args):
        if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('Offline motion scan forbids network')
    sys.addaudithook(audit)
    import cv2,numpy as np
    cv2.setNumThreads(4);started=time.monotonic();sides=[];images=[]
    for side,item in enumerate(spec['clips']):
        path=request.parent/item['name']
        if path.is_symlink() or path.resolve().parent!=request.parent or sha(path)!=item['sha256']:raise ValueError('Clip changed')
        cap=cv2.VideoCapture(str(path));first=[];last=collections.deque(maxlen=8);prev=None;series=[];n=0
        fps=cap.get(cv2.CAP_PROP_FPS);expected_frames=item['decoded_frames_expected']
        if not 0<fps<=120:raise ValueError('Unsupported frame rate')
        try:
            while True:
                ok,bgr=cap.read()
                if not ok:break
                if n>=1200:raise ValueError('Frame limit exceeded')
                h,w=bgr.shape[:2];scale=min(1,320/max(h,w));bgr=cv2.resize(bgr,(max(2,round(w*scale)),max(2,round(h*scale))))
                gray=cv2.cvtColor(bgr,cv2.COLOR_BGR2GRAY)
                if prev is not None:
                    delta=float(np.mean(cv2.absdiff(prev,gray)));flow=cv2.calcOpticalFlowFarneback(prev,gray,None,.5,3,15,3,5,1.2,0)
                    magnitude=np.linalg.norm(flow,axis=2);median=float(np.median(magnitude));p95=float(np.percentile(magnitude,95))
                    series.append({'frame':n,'at_sec':round(n/fps,4),'pixel_delta':round(delta,4),'flow_median':round(median,4),'flow_p95':round(p95,4),
                        'static_hint':delta<.3 and median<.03,'abrupt_change_hint':delta>35})
                entry=(n,bgr)
                if n<8:first.append(entry)
                last.append(entry);prev=gray;n+=1
        finally:cap.release()
        if n<2 or n!=expected_frames:raise ValueError('Incomplete frame decode')
        selected=[list(last)[max(0,len(last)-7)],list(last)[-1]] if side==0 else [first[0],first[min(6,len(first)-1)]]
        for j,(index,frame) in enumerate(selected):
            target=request.parent/f'side-{side}-{j}.jpg';cv2.imwrite(str(target),frame)
            images.append({'name':target.name,'sha256':sha(target),'side':side,'frame_index':index,'at_sec':round(index/fps,4)})
        hints=[];begin=None
        for i,point in enumerate(series+[{'static_hint':False}]):
            if point['static_hint'] and begin is None:begin=i
            if not point['static_hint'] and begin is not None:
                if (i-begin)/fps>=.8:hints.append({'kind':'static','start_sec':round(begin/fps,4),'end_sec':round(i/fps,4)})
                begin=None
        hints.extend({'kind':'abrupt_change','start_sec':p['at_sec'],'end_sec':p['at_sec']} for p in series if p['abrupt_change_hint'])
        sides.append({'decoded_frames':n,'decoded_frames_expected':expected_frames,'count_verified_by':'ffprobe_count_frames','transitions':len(series),'fps':fps,'decoded_all_clip_frames':True,'series':series,'hints':hints,
            'scope':'all_decoded_frames_of_selected_normalized_clip; resized_to_max_320px; optical_flow_is_not_action_understanding'})
    result={'request_sha256':sha(request),'sides':sides,'images':images,'elapsed_sec':round(time.monotonic()-started,3),'cloud_calls':0,
        'action_semantics_checked':False,'audio_checked':False,'automatic_quality_pass':False}
    temp=output.with_suffix('.tmp');temp.write_text(json.dumps(result,allow_nan=False),encoding='utf-8');temp.replace(output)
if __name__=='__main__':main()
