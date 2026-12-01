"""One offline, CPU-only Whisper request. No automatic model download or network input."""
import hashlib,json,os,sys,time,wave
from pathlib import Path

MODEL_SHA='9ecf779972d90ba49c06d968637d720dd632c55bbf19d441fb42bf17a411e794'
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def main():
    request=Path(sys.argv[1]).resolve();output=Path(sys.argv[2]).resolve()
    if request.parent!=output.parent or request.stat().st_size>20000:raise ValueError('Invalid request')
    spec=json.loads(request.read_text(encoding='utf-8'));audio=request.parent/spec['audio_name']
    if audio.resolve().parent!=request.parent or audio.is_symlink() or sha(audio)!=spec['audio_sha256']:raise ValueError('Audio changed')
    model=Path(spec['model'])
    if not model.is_file() or sha(model)!=MODEL_SHA:raise ValueError('Only verified multilingual Whisper small weights are supported')
    os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1'
    for key in list(os.environ):
        if key.lower().endswith('_proxy'):os.environ.pop(key,None)
    # Deny network even if a future library release attempts an implicit download.
    def audit(event,args):
        if event in ('socket.connect','socket.getaddrinfo'):raise RuntimeError('Offline transcription forbids network access')
    sys.addaudithook(audit)
    import numpy as np,torch,whisper
    torch.set_num_threads(6);started=time.monotonic()
    with wave.open(str(audio),'rb') as wav:
        if wav.getnchannels()!=1 or wav.getsampwidth()!=2 or wav.getframerate()!=16000:raise ValueError('Expected 16kHz mono PCM16')
        samples=np.frombuffer(wav.readframes(wav.getnframes()),dtype=np.int16).astype(np.float32)/32768
    if not 0<len(samples)<=16000*600:raise ValueError('Audio duration out of range')
    peak=float(np.max(np.abs(samples)));rms=float(np.sqrt(np.mean(samples*samples)))
    if peak<.0001:
        result={'text':'','segments':[],'language':spec['language']};silence=True
    else:
        engine=whisper.load_model(str(model),device='cpu')
        result=engine.transcribe(samples,language=spec['language'],fp16=False,temperature=0,beam_size=5,
            word_timestamps=True,condition_on_previous_text=False,verbose=None)
        silence=False;del engine
    segments=[]
    for s in result['segments']:
        segments.append({k:s.get(k) for k in ('id','start','end','text','avg_logprob','no_speech_prob','words')})
    payload={'request_sha256':sha(request),'model_sha256':MODEL_SHA,'helper_pid':os.getpid(),'device':'cpu',
        'text':result['text'],'language':result['language'],'segments':segments,'digital_silence':silence,
        'peak':peak,'rms':rms,'duration_sec':len(samples)/16000,'elapsed_sec':round(time.monotonic()-started,3),
        'cloud_calls':0,'timestamps_are_estimates':True,'lip_sync_checked':False}
    temp=output.with_suffix('.tmp');temp.write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False),encoding='utf-8');temp.replace(output)

if __name__=='__main__':main()
