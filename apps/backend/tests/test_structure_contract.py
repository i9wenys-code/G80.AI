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
    assert len(stages)==9
    assert stages['production']=='/production-center'
    assert stages['edit']=='/delivery-center'

def test_no_shadowed_method_and_path_routes_remain():
    from collections import Counter
    routes=Counter((method,route.path) for route in app.routes for method in getattr(route,'methods',[]))
    assert all(count==1 for count in routes.values())
    winner=next(route for route in app.routes if route.path=='/api/v1/providers/status')
    assert winner.endpoint.__module__=='app.workstation_bridge'
