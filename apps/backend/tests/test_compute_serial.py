import json,os,subprocess,sys,threading
import pytest
from app import compute_serial as compute
from test_agent_platform import setup,project,new,enqueue,load

@pytest.fixture
def isolated(tmp_path,monkeypatch):
    monkeypatch.setattr(compute,'ROOT',tmp_path/'compute_coordinator')
    monkeypatch.setattr(compute,'_local',threading.local())
    return tmp_path

def test_nested_calls_share_one_owner_and_other_threads_wait(isolated):
    errors=[]
    with compute.guard('text','test-outer'):
        owner=compute.read('owner.json')['token']
        with compute.guard('text','nested'):assert compute.read('owner.json')['token']==owner
        def contender():
            try:
                with compute.guard('comfy','other'):errors.append('unexpected entry')
            except compute.Busy:errors.append('busy')
        thread=threading.Thread(target=contender);thread.start();thread.join()
        assert errors==['busy'] and compute.status()['busy']
    assert not compute.status()['busy'] and not compute.status()['requires_review']

def test_timeout_fences_even_when_outer_execution_catches_error(isolated):
    with compute.guard('text','outer'):
        try:
            with compute.guard('text','inner'):raise TimeoutError('synthetic timeout')
        except TimeoutError:pass
    assert compute.status()['requires_review']
    with pytest.raises(compute.Busy):
        with compute.guard('comfy','do not start'):pass
    with pytest.raises(Exception):compute.reconcile(compute.Reconcile(confirmed=True))
    assert not compute.reconcile(compute.Reconcile(confirmed=True,service_idle_confirmed=True))['requires_review']

def test_connection_refusal_does_not_hold_resources_as_unknown(isolated):
    import urllib.error
    with pytest.raises(urllib.error.URLError):
        with compute.guard('text','service not started'):raise urllib.error.URLError(ConnectionRefusedError(10061,'refused'))
    assert not compute.status()['requires_review']
    with compute.guard('comfy','still usable'):pass

def test_cross_process_crash_requires_explicit_reconciliation(isolated):
    env=os.environ.copy();env['80ERA_DATA_DIR']=str(isolated)
    code="from app.compute_serial import guard;import sys;\nwith guard('comfy','child'):\n print('READY',flush=True)\n sys.stdin.readline()"
    flags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0
    process=subprocess.Popen([sys.executable,'-c',code],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env,creationflags=flags)
    try:
        assert process.stdout.readline().strip()=='READY'
        with pytest.raises(compute.Busy):
            with compute.guard('text','parent'):pass
        process.terminate();process.wait(timeout=10)
        assert compute.status()['requires_review']
        with pytest.raises(compute.Busy):
            with compute.guard('text','crashed owner'):pass
        compute.reconcile(compute.Reconcile(confirmed=True,service_idle_confirmed=True))
        with compute.guard('text','reconciled'):pass
    finally:
        if process.poll() is None:process.kill();process.wait(timeout=5)

def test_waiting_can_cancel_without_restarting_entered_work(isolated,monkeypatch):
    cancelled=[False];waits=[];calls=[]
    # Use a second thread so it cannot inherit the current thread's nested reservation.
    with compute.guard('text','holder'):
        monkeypatch.setattr(compute.time,'sleep',lambda _:cancelled.__setitem__(0,True))
        thread=threading.Thread(target=lambda:compute.wait_run(lambda:calls.append('run'),'comfy','waiter',lambda m:waits.append(m),lambda:cancelled[0],lambda:calls.append('cancel')))
        thread.start();thread.join(timeout=5)
    assert waits and calls==['cancel']
    calls.clear()
    def entered():calls.append('entered');raise compute.Busy('do not replay')
    with pytest.raises(compute.Busy):compute.wait_run(entered,'comfy','one execution',lambda _:None,lambda:False,lambda:None)
    assert calls==['entered']

def test_trial_waiting_is_cancellable_without_starting_generation(isolated,monkeypatch):
    from app import trial_production as trial
    record={'id':'coordinator-test','status':'draft','phase':'created'};entered=[]
    monkeypatch.setattr(trial,'_load',lambda _:dict(record))
    monkeypatch.setattr(trial,'_save',lambda next:record.update(next))
    monkeypatch.setattr(trial,'_execute_inner',lambda _:entered.append('generation'))
    monkeypatch.setattr(trial,'_ACTIVE',{'coordinator-test'});monkeypatch.setattr(trial,'_CANCELLED',set())
    ready=threading.Event()
    def wait(_):ready.set();trial._CANCELLED.add('coordinator-test')
    monkeypatch.setattr(compute.time,'sleep',wait)
    with compute.guard('text','holder'):
        task=threading.Thread(target=trial._execute,args=('coordinator-test',));task.start();task.join(timeout=5)
    assert ready.is_set() and not entered and record['status']=='cancelled' and not trial._ACTIVE

def test_worker_defers_same_task_and_tolerates_invalid_backoff(isolated,setup,monkeypatch):
    from app import worker
    from app.main import connect
    p=project();run=new(p);queued=enqueue(p,run).json();tid=queued['steps'][-1]['task_id']
    with connect() as con:
        payload=json.loads(con.execute('SELECT payload FROM tasks WHERE id=?',(tid,)).fetchone()[0]);payload['_gpu_not_before']='invalid data'
        con.execute('UPDATE tasks SET payload=? WHERE id=?',(json.dumps(payload),tid))
    task=worker.claim_one();assert task['id']==tid
    executed=[];monkeypatch.setattr(worker,'_process',lambda _:executed.append('model request'))
    with compute.guard('comfy','other work'):
        thread=threading.Thread(target=worker.process,args=(task,));thread.start();thread.join(timeout=5)
    assert not executed
    with connect() as con:assert con.execute('SELECT status FROM tasks WHERE id=?',(tid,)).fetchone()[0]=='queued'
    result=load(p,run);assert result['calls_used']==1 and len(result['steps'])==1 and result['steps'][0]['task_id']==tid
