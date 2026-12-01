"""Versioned contracts for reviewed creation proposals, independent of inference engines."""
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field

class Contract(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)

class Writer(Contract):
    title:str=Field(min_length=1,max_length=200)
    synopsis:str=Field(min_length=1,max_length=4000)
    script:str=Field(min_length=1,max_length=40000)
    changes:list[str]=Field(max_length=30)

class ArtItem(Contract):
    existing_asset_id:str|None=None
    asset_type:Literal['character','scene','prop','wardrobe','style','audio']
    name:str=Field(min_length=1,max_length=160)
    summary:str=Field(min_length=1,max_length=4000)
    # Variants are declarations to review, never executable model/LoRA paths.
    variants:list[str]=Field(default_factory=list,max_length=20)

class Art(Contract):
    assets:list[ArtItem]=Field(min_length=1,max_length=40)
    continuity:list[str]=Field(max_length=30)

class Shot(Contract):
    scene:str=Field(min_length=1,max_length=120)
    description:str=Field(min_length=1,max_length=600)
    dialogue:str=Field(default='',max_length=400)
    shot_size:Literal['远景','全景','中景','近景','特写','大特写']='中景'
    camera_move:Literal['固定镜头','缓慢推进','缓慢拉远','横移','跟拍','摇镜','俯拍','仰拍','手持']='固定镜头'
    duration_sec:int=Field(ge=2,le=10)
    purpose:str=Field(min_length=1,max_length=1000)
    emotion:str=Field(min_length=1,max_length=1000)
    performance:str=Field(min_length=1,max_length=1000)
    staging:str=Field(min_length=1,max_length=1000)
    edit_relation:str=Field(default='',max_length=1000)
    sound_design:str=Field(default='',max_length=1000)
    continuity:str=Field(min_length=1,max_length=1000)
    asset_ids:list[str]=Field(default_factory=list,max_length=20)
    prompt:str=Field(min_length=1,max_length=900)

class Director(Contract):
    brief:dict[str,str]
    card:dict[str,str]
    shots:list[Shot]=Field(min_length=1,max_length=24)

class Producer(Contract):
    representative_shot_ids:list[str]=Field(min_length=1,max_length=10)
    strategy:Literal['stable_frames','image_to_video','avatar_lipsync']
    risks:list[str]=Field(max_length=30)
    prerequisites:list[str]=Field(max_length=30)
    plan:str=Field(min_length=1,max_length=8000)

class Issue(Contract):
    severity:Literal['info','review','error']
    description:str=Field(min_length=1,max_length=1000)
    evidence:str=Field(min_length=1,max_length=1000)
    shot_id:str|None=None

class Critic(Contract):
    verdict:Literal['pass','review','fail']
    summary:str=Field(min_length=1,max_length=4000)
    issues:list[Issue]=Field(max_length=40)
    limitations:list[str]=Field(min_length=1,max_length=20)

ROLES=('writer','art','director','producer','critic')
LABELS=dict(zip(ROLES,('编剧','美术与资产','导演与分镜','制片与试生产','质检与审片')))
CONTRACTS=dict(zip(ROLES,(Writer,Art,Director,Producer,Critic)))
PROFILES={
 'drama':{'name':'短剧','instruction':'写实表演、视线匹配、稳定对话与反应镜头；动作先试拍。'},
 'comic':{'name':'漫剧','instruction':'统一二维风格、角色线条与服装；区分画面层次、旁白与气泡字幕；克制局部动态。'},
 'avatar':{'name':'虚拟人视频','instruction':'以已授权主持人、明确文案、声音、固定场景和辅助素材组织；口型同步须真实工作流验证，不能冒充已接通。'},
}
