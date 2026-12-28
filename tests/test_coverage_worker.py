"""Coverage subprocess output, Stop and lifetime bounds; no SQL or providers."""
import asyncio
import json
import sys
import signal
import time
from unittest.mock import patch
import pytest
from app.collection import coverage_worker as worker


def test_ordinary_census_uses_owned_process_without_holding_publication_lane():
    from app.storage.ordinary_owner import OrdinaryOwner
    async def exercise():
        owner=object.__new__(OrdinaryOwner)
        owner.closed=False;owner.auxiliary_lock=asyncio.Lock()
        await owner.auxiliary_lock.acquire()
        calls=[]
        async def census(stopped,**kwargs):
            assert not stopped()
            assert kwargs['wait_for_admission'] is False
            calls.append(kwargs)
            owner.closed=True
            return dict(published=True,provider_requests=0)
        with patch('app.storage.ordinary_owner.run',side_effect=census):
            await asyncio.wait_for(owner.run_coverage(),1)
        assert calls and owner.last_coverage['published']
        assert owner.auxiliary_lock.locked()
        owner.auxiliary_lock.release()
    asyncio.run(exercise())


def test_shared_lane_admission_does_not_wait_or_launch(tmp_path):
    from app.collection.background_work import BACKGROUND,AcquisitionDeferred
    async def exercise():
        with patch.object(BACKGROUND,'acquisition_pressure',return_value=True), \
             patch.object(worker.asyncio,'create_subprocess_exec') as launch, \
             patch.object(worker.asyncio,'sleep',side_effect=AssertionError('shared lane must yield')):
            with pytest.raises(AcquisitionDeferred,match='native_acquisition_catching_up'):
                await worker.run(lambda:False,root=tmp_path,wait_for_admission=False)
            launch.assert_not_called()
    asyncio.run(exercise())


@pytest.mark.parametrize('mode',['success','stop','overflow','deadline'])
def test_worker_owns_child_until_exit(tmp_path,mode):
    asyncio.run(exercise(tmp_path,mode))


async def exercise(tmp_path,mode):
    launch=asyncio.create_subprocess_exec;children=[]
    code={'success':'print(\'{"published": true, "provider_requests": 0}\')',
          'stop':'import time; time.sleep(30)',
          'overflow':'import sys,time; sys.stdout.write("x"*131072); sys.stdout.flush(); time.sleep(30)',
          'deadline':'import time; time.sleep(30)'}[mode]
    async def start(*args,**kwargs):
        p=await launch(sys.executable,'-c',code,**kwargs);children.append(p);return p
    stop=lambda:mode=='stop' and bool(children)
    with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start), \
         patch.object(worker,'MAX_SECONDS',.2), \
         patch.object(worker,'MAX_REPLY_BYTES',1024):
        if mode in ('overflow','deadline'):
            with pytest.raises(ValueError,match='coverage_worker_(reply_capacity|deadline)'):
                await worker.run(stop,root=tmp_path)
        else:
            result=await worker.run(stop,root=tmp_path)
            assert result.get('published') is (mode=='success')
    assert children and all(p.returncode is not None for p in children)


@pytest.mark.parametrize('mode',['transient','persistent','stop_during_pressure'])
def test_pressure_grace_keeps_stop_deadline_and_child_ownership(tmp_path,mode):
    async def exercise_pressure():
        from app.collection.background_work import BACKGROUND
        launch = asyncio.create_subprocess_exec
        children = []
        polls = 0
        code = 'import sys; sys.stdin.read(1); print(\'{"published": true}\')'

        async def start(*args,**kwargs):
            child = await launch(sys.executable, '-c', code, stdin=asyncio.subprocess.PIPE, **kwargs)
            children.append(child)
            return child

        def pressure():
            nonlocal polls
            polls += 1
            if mode == 'transient' and polls == 2:
                children[0].stdin.write(b'\n')
            return mode != 'transient' or polls == 1

        stop = lambda: mode == 'stop_during_pressure' and polls > 0
        # The transient case checks resumption after pressure actually enters
        # the worker loop. The persistent case keeps the short deadline.
        deadline = 5 if mode == 'transient' else .3
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start), \
                patch.object(worker,'MAX_SECONDS',deadline), \
                patch.object(BACKGROUND,'critical_acquisition_pressure',side_effect=pressure):
            if mode=='persistent':
                with pytest.raises(ValueError,match='coverage_worker_deadline'):await worker.run(stop,root=tmp_path)
            else:
                result=await worker.run(stop,root=tmp_path)
                assert result.get('published') is (mode=='transient')
                if mode == 'transient' and hasattr(signal, 'SIGSTOP'):
                    assert result['worker_pauses'] == 1
        assert polls
        assert children and all(p.returncode is not None for p in children)
    asyncio.run(exercise_pressure())


def test_component_progress_survives_pressure_cancellation(tmp_path):
    async def exercise_progress():
        from app.collection.background_work import BACKGROUND,AcquisitionDeferred
        launch=asyncio.create_subprocess_exec;children=[];cursor={}
        code='import time; print(\'{"worker_progress":{"estimates_cursor":7,"estimates_after":"completed"}}\',flush=True); time.sleep(30)'
        async def start(*args,**kwargs):
            p=await launch(sys.executable,'-c',code,**kwargs);children.append(p);return p
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start), \
             patch.object(BACKGROUND,'critical_acquisition_pressure',side_effect=lambda:bool(cursor)):
            with patch.object(worker,'MAX_SECONDS',.3), pytest.raises(ValueError,match='coverage_worker_deadline'):
                await worker.run(lambda:False,root=tmp_path,module='app.collection.financial_worker',on_progress=cursor.update)
        assert cursor==dict(estimates_cursor=7,estimates_after='completed')
        assert children and all(p.returncode is not None for p in children)
    asyncio.run(exercise_progress())


@pytest.mark.skipif(not hasattr(signal,'SIGSTOP'),reason='POSIX child suspension')
@pytest.mark.parametrize('module',[None,'app.collection.financial_worker','app.collection.ordinary_worker'])
def test_coverage_pauses_cpu_work_then_resumes_same_census(tmp_path,module):
    financial=module is not None
    async def exercise_pause():
        from app.collection.background_work import BACKGROUND
        launch=asyncio.create_subprocess_exec;children=[];pressure=[False]
        progress=tmp_path/'progress'
        setup="from app.collection.worker_pause import WorkerPause; pause=WorkerPause(); pause.install(); print('{\"worker_ready\": \"cooperative_pause\"}',flush=True)" if financial else ''
        checkpoint='pause.checkpoint(None,lambda:False)' if financial else 'pass'
        code=f'''import time
{setup}
from pathlib import Path
p=Path({str(progress)!r})
# The parent can read or suspend us mid-write. Publish only complete counters.
pending=p.with_suffix('.next')
for i in range(80):
 {checkpoint}
 pending.write_text(str(i));pending.replace(p);time.sleep(.01)
print('{{"published":true}}')
'''
        async def start(*args,**kwargs):
            p=await launch(sys.executable,'-c',code,**kwargs);children.append(p);return p
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start), \
             patch.object(BACKGROUND,'critical_acquisition_pressure',side_effect=lambda:pressure[0]), \
             patch.object(worker,'MAX_SECONDS',5):
            task=asyncio.create_task(worker.run(lambda:False,root=tmp_path,module=module))
            try:
                for _ in range(100):
                    if progress.exists():break
                    await asyncio.sleep(.01)
                assert progress.exists()
                pressure[0]=True
                await asyncio.sleep(.2)
                frozen=progress.read_text()
                assert frozen.isdecimal()
                await asyncio.sleep(.15)
                assert progress.read_text()==frozen
                pressure[0]=False
                result=await task
                assert result['published'] and result['worker_pauses']==1
                assert result['worker_paused_seconds']>=.15
                assert progress.read_text()=='79'
            finally:
                pressure[0]=False
                if not task.done():task.cancel()
                await asyncio.gather(task,return_exceptions=True)
        assert len(children)==1 and children[0].returncode==0
    asyncio.run(exercise_pause())


@pytest.mark.parametrize('module',[None,'app.collection.ordinary_worker'])
@pytest.mark.parametrize('mode',['clears','stop','persistent'])
def test_coverage_admission_wait_is_bounded_and_starts_only_when_clear(tmp_path,mode,module):
    async def exercise_admission():
        from app.collection.background_work import BACKGROUND,AcquisitionDeferred
        launch=asyncio.create_subprocess_exec;children=[];started=time.monotonic()
        pressure=lambda:mode!='clears' or time.monotonic()-started<.08
        async def start(*args,**kwargs):
            assert not pressure()
            p=await launch(sys.executable,'-c','print(\'{"published":true}\')',**kwargs);children.append(p);return p
        stop=lambda:mode=='stop' and time.monotonic()-started>.02
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start), \
             patch.object(BACKGROUND,'acquisition_pressure',side_effect=pressure), \
             patch.object(worker,'MAX_SECONDS',.3):
            if mode=='persistent':
                with pytest.raises(AcquisitionDeferred):await worker.run(stop,root=tmp_path,module=module)
            else:
                result=await worker.run(stop,root=tmp_path,module=module)
                assert result.get('published') is (mode=='clears')
        assert len(children)==(1 if mode=='clears' else 0)
        assert all(p.returncode is not None for p in children)
    asyncio.run(exercise_admission())


@pytest.mark.parametrize('module_name',['coverage_worker','financial_worker','ordinary_worker'])
def test_child_failure_preserves_safe_locations(module_name,tmp_path,capsys):
    import importlib
    import json
    from app.storage import store
    module=importlib.import_module('app.collection.'+module_name)
    from app.collection.background_work import BACKGROUND
    with patch.object(sys,'argv',[module_name,str(tmp_path),str(module.os.getppid()),'{}']), \
         patch.object(store,'ROOT',tmp_path), \
         patch.object(BACKGROUND,'limit',BACKGROUND.limit), \
         patch.object(BACKGROUND,'runway',BACKGROUND.runway), \
         patch.object(store,'connect',side_effect=OSError('SECRET database payload')):
        status=module.main()
    wire=capsys.readouterr().out
    result=json.loads(wire.strip().splitlines()[-1])
    expected = 'ordinary_publication_failed' if module_name == 'ordinary_worker' else module_name+'_failed'
    assert result['worker_error']==expected
    if module_name == 'ordinary_worker':
        assert status == 1
    assert result['worker_failure']['exception']=='OSError'
    assert any(module_name+'.py' in f for f in result['worker_failure']['frames'])
    assert 'SECRET' not in wire


def test_parent_logs_child_failure_without_public_message(tmp_path,caplog):
    async def exercise():
        launch=asyncio.create_subprocess_exec
        code='print(\'{"worker_error":"SECRET", "worker_failure":{"exception":"OSError","frames":["worker.py:12:run"]}}\')'
        async def start(*args,**kwargs):return await launch(sys.executable,'-c',code,**kwargs)
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start):
            with pytest.raises(ValueError,match='^coverage_worker_failed$'):
                await worker.run(lambda:False,root=tmp_path)
    asyncio.run(exercise())
    assert 'worker.py:12:run' in caplog.text
    assert 'SECRET' not in caplog.text


@pytest.mark.parametrize('returncode',[17,-signal.SIGKILL])
def test_ordinary_exit_preserves_status_and_only_bounded_safe_evidence(tmp_path,caplog,returncode):
    async def exercise():
        from app.collection.background_work import BACKGROUND
        launch=asyncio.create_subprocess_exec
        report=dict(exception='OSError',frames=['worker.py:12:run']*20+['SECRET http://example.com'],
                    sqlstate='42P01', raw='SECRET body')
        code = ('import os,sys,signal; '
                'print(\'{"worker_ready": "cooperative_pause"}\',flush=True); '
                f'print({json.dumps(dict(worker_failure=report))!r},flush=True); '
                'sys.stderr.write("SECRET stderr\\n"); sys.stderr.flush(); ')
        code += f'sys.exit({returncode})' if returncode > 0 else 'os.kill(os.getpid(), signal.SIGKILL)'
        async def start(*args,**kwargs):return await launch(sys.executable,'-c',code,**kwargs)
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start), \
             patch.object(BACKGROUND,'acquisition_pressure',return_value=False), \
             patch.object(BACKGROUND,'critical_acquisition_pressure',return_value=False):
            with pytest.raises(worker.CalculationWorkerError) as failure:
                await worker.run(lambda:False,root=tmp_path,module='app.collection.ordinary_worker')
        assert failure.value.details == dict(exit_status=returncode,cooperative_ready=True,
            exception='OSError',frames=['worker.py:12:run']*15,sqlstate='42P01')
    asyncio.run(exercise())
    assert f'"exit_status": {returncode}' in caplog.text
    assert 'SECRET' not in caplog.text


@pytest.mark.parametrize('late_signal',[signal.SIGUSR1,signal.SIGUSR2])
def test_completed_ordinary_worker_survives_resume_or_pause_during_shutdown(tmp_path,late_signal):
    async def exercise():
        from app.collection.background_work import BACKGROUND
        launch=asyncio.create_subprocess_exec
        code=f"""
import atexit, os, signal, sys
from contextlib import nullcontext
from app.collection.ordinary_worker import main
from app.storage import ordinary_publication, store

def late_signal():
    # Place the supervisor's last delivery after Python has reset callable handlers.
    signum = {int(late_signal)}
    if callable(signal.getsignal(signum)):
        signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(),signum)

atexit.register(late_signal)
store.connect = lambda: nullcontext(None)
ordinary_publication.turn = lambda *args, **kwargs: dict(published=True)
raise SystemExit(main())
"""

        async def start(*args,**kwargs):
            return await launch(sys.executable,'-c',code,*args[3:],**kwargs)

        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start), \
             patch.object(BACKGROUND,'acquisition_pressure',return_value=False), \
             patch.object(BACKGROUND,'critical_acquisition_pressure',return_value=False):
            result=await worker.run(lambda:False,root=tmp_path,module='app.collection.ordinary_worker')
        assert result['published']
    asyncio.run(exercise())


def test_repeated_cancellation_joins_cleanup(tmp_path):
    async def exercise():
        launch=asyncio.create_subprocess_exec
        entered=asyncio.Event();release=asyncio.Event();children=[]
        async def start(*args,**kwargs):
            p=await launch(sys.executable,'-c','import time; time.sleep(30)',**kwargs)
            children.append(p)
            original=p.wait
            async def wait():
                entered.set();await release.wait();return await original()
            p.wait=wait
            return p
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start):
            task=asyncio.create_task(worker.run(lambda:False,root=tmp_path))
            while not children:await asyncio.sleep(.01)
            task.cancel();await asyncio.wait_for(entered.wait(),2)
            task.cancel();await asyncio.sleep(.01)
            assert not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):await task
        assert children[0].returncode is not None
    asyncio.run(exercise())


def test_cancelled_owned_thread_failure_is_observable(caplog):
    import threading
    from app.collection.bulk_checkpoint import owned_thread
    async def exercise():
        entered=threading.Event();release=threading.Event()
        def work():
            entered.set();release.wait(2);raise OSError('SECRET persisted write')
        task=asyncio.create_task(owned_thread(work))
        while not entered.is_set():await asyncio.sleep(.01)
        task.cancel();await asyncio.sleep(.01);release.set()
        with pytest.raises(asyncio.CancelledError):await task
    asyncio.run(exercise())
    assert 'owned_thread_after_cancellation' in caplog.text
    assert 'OSError' in caplog.text and 'SECRET' not in caplog.text


def test_cleanup_failure_preserves_cancellation_and_safe_log(tmp_path,caplog):
    async def exercise():
        launch=asyncio.create_subprocess_exec;children=[]
        async def start(*args,**kwargs):
            p=await launch(sys.executable,'-c','import time; time.sleep(30)',**kwargs)
            original=p.wait
            async def wait():
                await original()
                raise OSError('SECRET cleanup')
            p.wait=wait;children.append(p);return p
        with patch.object(worker.asyncio,'create_subprocess_exec',side_effect=start):
            task=asyncio.create_task(worker.run(lambda:False,root=tmp_path))
            while not children:await asyncio.sleep(.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
        assert children[0].returncode is not None
    asyncio.run(exercise())
    assert 'calculation_worker_cleanup' in caplog.text
    assert 'SECRET' not in caplog.text


def test_shared_thread_policy_preserves_results_kwargs_and_original_errors():
    from app.owned_work import joined_thread
    async def exercise():
        expected=object()
        assert await joined_thread(__name__,'test_failure',lambda *, value:value,value=expected) is expected
        original=OSError('authored error')
        def fail():raise original
        with pytest.raises(OSError) as caught:
            await joined_thread(__name__,'test_failure',fail)
        assert caught.value is original
    asyncio.run(exercise())


def test_financial_pause_never_waits_inside_sql_transaction():
    from app.collection.worker_pause import WorkerPause
    from types import SimpleNamespace
    from psycopg.pq import TransactionStatus
    pause=WorkerPause();pause.set(True)
    db=SimpleNamespace(info=SimpleNamespace(transaction_status=TransactionStatus.INTRANS))
    with patch('app.collection.worker_pause.time.sleep',side_effect=AssertionError('SQL locks must not wait')):
        assert pause.checkpoint(db,lambda:False) is False
    db.info.transaction_status=TransactionStatus.IDLE
    assert pause.checkpoint(db,lambda:True) is True
