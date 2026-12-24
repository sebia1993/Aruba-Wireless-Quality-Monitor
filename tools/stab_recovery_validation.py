"""Disposable process interruption proof for STAB-01; no real connection."""
import argparse, contextlib, json, os, platform, sqlite3, subprocess, sys, time
from pathlib import Path
from threading import Event
from awqm.model import Radio
from awqm.service_config import Config, Target
from awqm.service_runtime import build_diagnostic_runtime
from awqm.storage_locations import resolve_runtime_storage_locations


def snapshot(root):
    data=root/'data'
    def read(path,sql):
        if not path.is_file(): return []
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            return db.execute(sql).fetchall()
    raw=[]
    for p in sorted(data.glob('radio_*.db')):
        raw.extend(read(p,'SELECT radio_id,observed_at,payload FROM radio_raw ORDER BY radio_id,observed_at'))
    core=data/'core.db'; rf=data/'hourly-rf-v2.db'
    return {'raw': sorted(raw), 'latest':read(core,'SELECT radio_id,observed_at,payload FROM latest ORDER BY radio_id'),
            'pending':read(core,'SELECT radio_id,observed_at,payload FROM pending ORDER BY radio_id,observed_at'),
            'rf_hour':read(rf,'SELECT * FROM rf_hourly_v2 ORDER BY site,physical_ap_id,radio_id,band,hour_start'),
            'rf_5m':read(rf,'SELECT * FROM rf_5m_v2 ORDER BY site,physical_ap_id,radio_id,band,bucket_start'),
            'rf_seen':read(rf,'SELECT * FROM rf_seen_samples_v2 ORDER BY dedup_key'),
            'rf_frame':read(rf,'SELECT * FROM rf_frame_stats_v2 ORDER BY scope_key,band,hour_start,frame_ts'),
            'hour_totals':read(rf,'SELECT sum(util_count),sum(util_sum),sum(interf_count),sum(interf_sum) FROM rf_hourly_v2'),
            'five_min_totals':read(rf,'SELECT sum(util_count),sum(util_sum),sum(interf_count),sum(interf_sum) FROM rf_5m_v2'),
            'denominator':read(rf,'SELECT expected_aps,evaluable_aps,risky_aps,count(*) FROM rf_frame_stats_v2 GROUP BY 1,2,3 ORDER BY 1,2,3')}


def run_child(root,mode,phase,stamp):
    root.mkdir(exist_ok=True)
    (root/'config').mkdir(exist_ok=True)
    cfg=Config(root,'fixture','desktop' if mode=='desktop' else 'fixture',root/'unused',
               (Target('WLC-1','192.0.2.1','fixture',root/'unused'),))
    def no_ssh(*args,**kwargs):raise AssertionError('unexpected connection')
    with contextlib.ExitStack() as stack:
        topology=resolve_runtime_storage_locations(root,owner=mode)
        runtime=build_diagnostic_runtime(cfg,stack,no_ssh,Event(),desktop=mode=='desktop',startup_storage=topology)
        store=runtime.engine.store
        if phase=='reopen':return
        rows=[Radio(radio_id=f'fixture:AP-{n:04d}:0',ap_id=f'fixture:AP-{n:04d}',ap_name=f'AP-{n:04d}',controller='WLC-1',band='5GHz',channel=36,observed_at=stamp,utilization=80 if n>=3 else 20,interference=5,noise=-94,clients=10,source='aos8-cli-unvalidated') for n in range(6)]
        if phase=='pending':
            store.recover=lambda **kwargs:os._exit(91)
        elif phase=='raw':
            old=store._db
            @contextlib.contextmanager
            def checkpoint(path,**kwargs):
                with old(path,**kwargs) as db:yield db
                if Path(path).name.startswith('radio_'):os._exit(91)
            store._db=checkpoint
        elif phase=='before_rf':
            assert callable(store.on_radio_recovered)
            store.on_radio_recovered=lambda rows:os._exit(91)
        elif phase=='after_rf':
            old_hook=store.on_radio_recovered
            def checkpoint_rf(rows):
                old_hook(rows)
                os._exit(91)
            store.on_radio_recovered=checkpoint_rf
        # Explicit simulated healthy capacity; actual SQLite writes remain real.
        from unittest.mock import patch
        from types import SimpleNamespace
        with patch("awqm.storage.shutil.disk_usage",return_value=SimpleNamespace(total=500*2**30,free=100*2**30)):
            store.save_cycle(rows)
        if phase!='normal':raise AssertionError('checkpoint not reached')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);parser.add_argument('--child',nargs=3)
    args=parser.parse_args();root=args.output.resolve()
    if args.child:
        mode,phase,stamp=args.child;run_child(root,mode,phase,int(stamp));return 0
    root.mkdir(exist_ok=False)
    stamp=int(time.time())//3600*3600-3300
    result={'environment':platform.platform(),'source_tree':subprocess.check_output(['git','rev-parse','HEAD^{tree}'],text=True).strip(),'source_sha':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),'dirty':bool(subprocess.check_output(['git','status','--porcelain'],text=True)),'stamp':stamp,'cases':[]}
    def child(path,mode,phase,ts,code=0):
        run=subprocess.run([sys.executable,'-m',__name__,'--output',str(path),'--child',mode,phase,str(ts)],capture_output=True,text=True,timeout=60)
        assert run.returncode==code,(mode,phase,run.returncode,run.stderr[-2000:])
    for mode in ('desktop','service'):
        control=root/mode/'normal';control.parent.mkdir()
        # First historical generation then newer generation; no synthetic re-input on reopen.
        child(control,mode,'normal',stamp-60);child(control,mode,'normal',stamp)
        expected=snapshot(control)
        for phase in ('normal','pending','raw','before_rf','after_rf'):
            folder=root/mode/(phase+'-trial');child(folder,mode,'normal',stamp-60)
            child(folder,mode,phase,stamp,0 if phase=='normal' else 91)
            before=snapshot(folder); rounds=[]
            for _ in range(2):
                child(folder,mode,'reopen',stamp);got=snapshot(folder)
                rounds.append({'counts':{k:len(v) for k,v in got.items()},'mismatch':[k for k in expected if got[k]!=expected[k]],
                               'rf_totals':{k:got[k] for k in ('hour_totals','five_min_totals','denominator')}})
            case={'mode':mode,'phase':phase,'before':{k:len(v) for k,v in before.items()},'expected':{k:len(v) for k,v in expected.items()},'reopens':rounds}
            result['cases'].append(case);print(json.dumps(case),flush=True)
    (root/'receipt.json').write_text(json.dumps(result,indent=2))
    return int(any(r['mismatch'] for c in result['cases'] for r in c['reopens']))
if __name__=='__main__':
    # Child uses stable module path even when invoked with -m.
    if __name__=='__main__':__name__='tools.stab_recovery_validation'
    raise SystemExit(main())
