from app.main import app
from app.project_workflow import STAGES

def test_retired_submission_forms_have_no_backend_and_working_trial_is_preserved():
    paths=app.openapi()['paths']
    for path in ('/api/v1/images/generate','/api/v1/videos/generate','/api/v1/images/comfyui/submit','/api/v1/videos/benchmark/submit'):
        assert path not in paths
    assert '/api/v1/trial-productions/from-storyboard' in paths
    assert '/api/v1/quick-test/run' in paths
    assert '/api/v1/director' not in paths

def test_production_checkpoints_use_shared_centers():
    stages={key:path for key,label,path in STAGES}
    assert len(stages)==10
    assert stages['script']=='/director' and stages['extract']=='/assets'
    assert stages['production']=='/production-center'
    assert stages['edit']=='/delivery-center'

def _flatten(routes):
    """新版 FastAPI 会把 include_router 的结果挂成 _IncludedRouter 延迟展开，
    老版本则直接摊平。两种形态都摊成 (route, path) 再比对。"""
    for route in routes:
        path=getattr(route,'path',None)
        if path is not None:yield route,path;continue
        inner=getattr(getattr(route,'original_router',None),'routes',None)
        if inner:yield from _flatten(inner)

def test_no_shadowed_method_and_path_routes_remain():
    from collections import Counter
    flat=list(_flatten(app.routes))
    # 同一路径不同方法（GET + PATCH）是正常的；同一 (方法, 路径) 注册两次才是被遮蔽。
    routes=Counter((method,path) for route,path in flat for method in getattr(route,'methods',[]))
    assert all(count==1 for count in routes.values())
    winner=next(route for route,path in flat if path=='/api/v1/providers/status')
    assert winner.endpoint.__module__=='app.workstation_bridge'
