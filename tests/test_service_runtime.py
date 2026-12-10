import tempfile,unittest,json
from pathlib import Path
from awqm.service_config import load_config,envelope,secret,safe_path
from awqm.service_runtime import ConnectionGate,SharedCredentialRejected

class ConfigTests(unittest.TestCase):
    def test_service_worker_skips_revoked_manual_and_neighbor_grants_before_cli(self):
        from unittest.mock import Mock,patch
        from awqm.service_runtime import configure_detail_jobs
        from awqm.storage import Store
        from awqm.worker import ControllerWorker
        calls=[]
        with tempfile.TemporaryDirectory() as root:
            path,_=self.make(root)
            cfg=load_config(path)
            store=Store(path/"data",mode="diagnostic")
            w=ControllerWorker("w1",lambda:None,clock=lambda:1000,wall=lambda:1000,live_detail=True,
                               field_approval=object(),client_approval=object(),neighbor_approval=object(),manual_detail=True)
            configure_detail_jobs(cfg,[w],store,1000)
            w.schedule.protection.cpu(20,1000)
            w.session=Mock()
            w.session.run.side_effect=lambda *a,**k:calls.append(a)
            # The independent evidence and anchor gates already passed. Remove
            # the local grant between reservation and the worker's dispatch.
            for policy in ("manual-detail","neighbor-validation"):
                (path/"config"/(policy+".json")).write_text('{"version":1,"enabled":false}',encoding="utf8")
            with patch.object(w,"_live_detail_allowed",return_value=True),patch.object(w,"_detail_target",return_value=True), \
                 patch("awqm.service_runtime.defaults.radios",return_value={"w1":w.field_approval}), \
                 patch("awqm.service_runtime.defaults.clients",return_value={"w1":w.client_approval}):
                for request,name,target in (("manual-private","show ap debug client-table","AP1"),
                                            ("neighbor-test","show ap arm neighbors bssid","02:00:00:00:00:ab")):
                    job=w.submit_detail(request,name,target)
                    self.assertIsNone(w._detail_tick())
                    self.assertEqual(w.jobs.get(job.job_id).reason,"approval_changed")
            self.assertEqual(calls,[])

    def make(self,root):
        p=Path(root)
        (p/"config").mkdir();(p/"secrets").mkdir();(p/"secrets/known_hosts").touch()
        cfg={"version":1,"mode":"diagnostic","authorized":True,"windows_account":"DOMAIN\\awqm",
             "site":"local-test","known_hosts":"secrets/known_hosts","controllers":[
                {"id":"w1","ip":"192.0.2.1","username":"operator","credential":"secrets/w1.dpapi"},
                {"id":"w2","ip":"192.0.2.2","username":"operator","credential":"secrets/w2.dpapi"}]}
        (p/"config/service.json").write_text(json.dumps(cfg))
        return p,cfg
    def test_binding_and_config(self):
        with tempfile.TemporaryDirectory() as root:
            p,c=self.make(root);cfg=load_config(p)
            t,u=cfg.targets
            t.credential.write_bytes(envelope(t,"fixture",lambda x:b"encoded:"+x))
            self.assertEqual(secret(t,lambda x:x[8:]),"fixture")
            u.credential.write_bytes(t.credential.read_bytes())
            with self.assertRaises(ValueError):secret(u,lambda x:x[8:])
            for bad in ("../x","C:/x","secrets/../x","//host/file","secrets/x:ads"):
                with self.assertRaises(ValueError):safe_path(p,bad)
            del c["authorized"]
            (p/"config/service.json").write_text(json.dumps(c))
            self.assertEqual(load_config(p),cfg)
            c["authorized"]=False;(p/"config/service.json").write_text(json.dumps(c))
            with self.assertRaises(ValueError):load_config(p)
    def test_six_configured_controllers_reach_service_and_diagnostic_collection(self):
        from awqm.cluster import ClusterMonitor
        from awqm.diagnostic import run_trial
        from awqm.engine import Engine
        from tools.fixtures.fixture_session import FixtureSession
        from awqm.operations import configured_ops
        from awqm.storage import Store
        from awqm.worker import ClusterWorkers, ControllerWorker

        with tempfile.TemporaryDirectory() as root:
            path, config = self.make(root)
            config["controllers"] = [
                {"id": f"w{i}", "ip": f"192.0.2.{i}", "username": "operator", "credential": f"secrets/w{i}.dpapi"}
                for i in range(1, 7)]
            (path/"config/service.json").write_text(json.dumps(config))
            cfg = load_config(path)
            targets = {t.id: t.ip for t in cfg.targets}
            self.assertEqual(set(configured_ops(cfg).controllers), set(targets))
            workers = [ControllerWorker(name, lambda: FixtureSession(1)) for name in targets]
            self.assertEqual(ClusterWorkers(workers).coherent()["expected"], 6)
            store = Store(path/"results", mode="diagnostic")
            engine = Engine(workers, store, cluster_monitor=ClusterMonitor(targets), selected_history=True)
            try:
                self.assertEqual(set(engine.workers), set(targets))
                self.assertGreaterEqual(engine.selected_history.capacity(0)["durable_pending_limit"], 6)
            finally:
                engine.close()
            trial = run_trial(list(targets.items()), lambda _: FixtureSession(1), store)
            self.assertEqual(trial["coherent_controllers"], 6)
            self.assertEqual(list(trial["connections"].values()), ["connected"] * 6)

    def test_shared_auth_gate(self):
        with tempfile.TemporaryDirectory() as root:
            p,c=self.make(root);cfg=load_config(p)
            calls=[]
            class AuthenticationException(Exception):pass
            class Fake:
                def __init__(self,host,known):self.host=host
                def connect(self,user,password):calls.append(self.host);raise AuthenticationException()
                def close(self):pass
            g=ConnectionGate(cfg.known_hosts,load_secret=lambda t:"fixture",transport_factory=Fake,shell_factory=lambda x:x)
            for target in cfg.targets:
                with self.assertRaises(SharedCredentialRejected):g.connect(target)
            self.assertEqual(calls,["192.0.2.1"])

    def test_stopping_gate_does_not_connect(self):
        from threading import Event
        from awqm.service_runtime import LoginBusy
        with tempfile.TemporaryDirectory() as root:
            p,c=self.make(root);cfg=load_config(p)
            stop=Event();stop.set()
            def never(*a):raise AssertionError("no connection permitted")
            gate=ConnectionGate(cfg.known_hosts,load_secret=never,transport_factory=never,stop=stop)
            with self.assertRaises(LoginBusy):gate.connect(cfg.targets[0])

    def test_critical_disk_blocks_dispatch(self):
        from collections import namedtuple
        from awqm.service_runtime import pump
        class Stop:
            stopped=False
            def is_set(self):return self.stopped
            def wait(self,interval):self.stopped=True
            def set(self):self.stopped=True
        class Engine:
            closed=False
            def pulse(self):raise AssertionError("critical disk must block dispatch")
            def close(self):self.closed=True
        with tempfile.TemporaryDirectory() as root:
            e=Engine();e.store=type("Store",(),{"root":Path(root)})()
            U=namedtuple("U","total used free")
            status=Path(root)/"status.json"
            pump(e,None,Stop(),status,usage=lambda p:U(100*10**9,96*10**9,4*10**9),wall=lambda:1000)
            self.assertTrue(e.closed)
            self.assertEqual(json.loads(status.read_text())["state"],"stopped")

    def test_service_resumes_only_after_disk_hysteresis(self):
        from types import SimpleNamespace
        from awqm.service_runtime import _poll

        with tempfile.TemporaryDirectory() as root:
            status = Path(root) / "status.json"
            samples = [4_000_000_000, 6_000_000_000, 12_000_000_000]
            polls = []
            maintenance = []
            now = [0]
            class Stop:
                def is_set(self):
                    return now[0] == 15
                def wait(self, interval):
                    now[0] += 5
            engine = SimpleNamespace(store=SimpleNamespace(root=Path(root)), error=None,
                                     pulse=lambda: polls.append(now[0]) or {"mode": "diagnostic"})
            guard = SimpleNamespace(tick=lambda: maintenance.append(now[0]))
            _poll(engine, guard, Stop(), status, clock=lambda: now[0],
                  usage=lambda _: SimpleNamespace(free=samples.pop(0), total=100_000_000_000))
            self.assertEqual(polls, [10])
            self.assertEqual(maintenance, [10])

    def test_explicit_collection_profile(self):
        from awqm.service_config import load_profile
        with tempfile.TemporaryDirectory() as root:
            p,c=self.make(root);cfg=load_config(p)
            self.assertEqual(load_profile(cfg),"standard")
            f=p/"config/collection.json"
            f.write_text(json.dumps({"version":1,"profile":"standard"}))
            self.assertEqual(load_profile(cfg),"standard")
            f.write_text(json.dumps({"version":1,"profile":"standard","authorized":False}))
            with self.assertRaises(ValueError):load_profile(cfg)
            f.write_text(json.dumps({"version":1,"profile":"standard","authorized":True}))
            self.assertEqual(load_profile(cfg),"standard")

    def test_collect_once_requires_trusted_keys_without_redundant_switch(self):
        from awqm import diagnostic
        from unittest.mock import patch
        import io
        with tempfile.TemporaryDirectory() as root:
            for legacy in ([], ["--authorized"]):
                argv = ["AWQM", "--host", "192.0.2.1", "--data-dir", root,
                        "--known-hosts", str(Path(root)/"missing"), *legacy]
                with patch("sys.argv",argv), patch("sys.stderr",new_callable=io.StringIO) as err:
                    with self.assertRaises(SystemExit):
                        diagnostic.main()
                    self.assertIn("trusted known_hosts file required",err.getvalue())
