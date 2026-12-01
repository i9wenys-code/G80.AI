"""One explicitly chosen provider, one request, no redirects/fallback/implicit retry."""
import json,urllib.request,urllib.parse,urllib.error
from contextlib import nullcontext
from app.compute_serial import guard
from fastapi import HTTPException
from app.story_analysis import _resolve_providers,_extract_content,_parse_json_object
from app.workstation_bridge import _secret

def choose(mode,provider_id,authorized):
    candidates=_resolve_providers(mode)
    if provider_id:candidates=[c for c in candidates if c['provider_id']==provider_id]
    if not candidates:raise HTTPException(409,'没有匹配的模型配置，请到模型与连接中心配置；未调用模型。')
    c=candidates[0]
    url=urllib.parse.urlsplit(c['base_url'])
    if url.username or url.password or url.query or url.fragment:raise HTTPException(400,'模型地址不能包含凭据、查询参数或片段，请使用独立密钥配置。')
    if not c['model']:raise HTTPException(409,'请为所选接口填写明确模型名；不会自动改用其他模型。')
    if not c['loopback'] and not authorized:raise HTTPException(400,'本次请求包含正文、资产设定及所选图片，使用云端前需明确授权。')
    if not c['loopback'] and not c['base_url'].startswith('https://'):raise HTTPException(400,'云端模型须使用HTTPS地址。')
    return {k:c[k] for k in ('provider_id','base_url','model','loopback')}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class InferenceError(RuntimeError):
    def __init__(self,message,uncertain=False):
        super().__init__(message);self.uncertain=uncertain

def infer(candidate,messages,output_tokens):
    headers={'Content-Type':'application/json','Accept':'application/json'}
    secret=_secret(candidate['provider_id'])
    if secret:headers['Authorization']='Bearer '+secret
    req=urllib.request.Request(candidate['base_url'].rstrip('/')+'/chat/completions',method='POST',headers=headers,
        data=json.dumps({'model':candidate['model'],'messages':messages,'temperature':0.2,
                         'max_tokens':output_tokens,'response_format':{'type':'json_object'}},ensure_ascii=False).encode())
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    try:
        with guard('text','Agent本地模型') if candidate['loopback'] else nullcontext():
            with opener.open(req,timeout=600 if candidate['loopback'] else 90) as r:
                raw=r.read(8*1024*1024)
    except urllib.error.HTTPError as exc:
        detail=exc.read(1600).decode('utf-8','replace')
        if secret:detail=detail.replace(secret,'[redacted]')
        raise InferenceError('模型接口HTTP '+str(exc.code)+'：'+detail,uncertain=exc.code>=500) from exc
    response=json.loads(raw)
    text=_extract_content(response)
    if len(text)>150000:raise ValueError('模型输出超过安全上限')
    return _parse_json_object(text),{'provider_id':candidate['provider_id'],'model':candidate['model'],
                                    'location':'local' if candidate['loopback'] else 'cloud','usage':response.get('usage',{})}
