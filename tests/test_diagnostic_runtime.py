import tempfile,unittest,json
from pathlib import Path
from awqm.service_config import Config, Target, safe_path

class ConfigTests(unittest.TestCase):
    def test_worker_skips_revoked_manual_and_neighbor_grants_before_cli(self):
        from unittest.mock import Mock,patch
        from awqm.diagnostic_runtime import configure_detail_jobs
        from awqm.storage import Store
        from awqm.worker import ControllerWorker
        calls=[]
        with tempfile.TemporaryDirectory() as root:
            path,cfg=self.make(root)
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
                 patch("awqm.diagnostic_runtime.defaults.radios",return_value={"w1":w.field_approval}), \
                 patch("awqm.diagnostic_runtime.defaults.clients",return_value={"w1":w.client_approval}):
                for request,name,target in (("manual-private","show ap debug client-table","AP1"),
                                            ("neighbor-test","show ap arm neighbors bssid","02:00:00:00:00:ab")):
                    job=w.submit_detail(request,name,target)
                    self.assertIsNone(w._detail_tick())
                    self.assertEqual(w.jobs.get(job.job_id).reason,"approval_changed")
            self.assertEqual(calls,[])

    def make(self,root):
        p=Path(root)
        (p/"config").mkdir()
        targets = tuple(Target(f"w{i}", f"192.0.2.{i}", "operator") for i in range(1, 7))
        return p, Config(p, "fixture", "desktop", targets)

    def test_local_path_does_not_escape_profile(self):
        with tempfile.TemporaryDirectory() as root:
            for bad in ("../x","C:/x","secrets/../x","//host/file","secrets/x:ads"):
                with self.assertRaises(ValueError):safe_path(root,bad)

    def test_six_configured_controllers_reach_diagnostic_collection(self):
        from awqm.cluster import ClusterMonitor
        from awqm.diagnostic import run_trial
        from awqm.engine import Engine
        from tools.fixtures.fixture_session import FixtureSession
        from tools.fixtures.https.operations import configured_ops
        from awqm.storage import Store
        from awqm.worker import ClusterWorkers, ControllerWorker

        with tempfile.TemporaryDirectory() as root:
            path,cfg=self.make(root)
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

    def test_explicit_collection_profile(self):
        from awqm.service_config import load_profile
        with tempfile.TemporaryDirectory() as root:
            p,cfg=self.make(root)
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


class DesktopIsolationTests(unittest.TestCase):
    def test_non_desktop_owners_are_rejected_before_opening_stores(self):
        from awqm.control_credentials import ControlCredentialStore
        from awqm.v15_api import V15Services

        with tempfile.TemporaryDirectory() as root:
            for constructor in (ControlCredentialStore, V15Services):
                for owner in ("service", "unknown"):
                    with self.subTest(owner=owner, store=constructor), self.assertRaises(ValueError):
                        constructor(root, owner=owner)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_replaced_credential_is_rechecked_before_decryption(self):
        from unittest.mock import Mock
        from awqm.control_credentials import CONTROL_CRED_DESKTOP, ControlCredentialStore

        with tempfile.TemporaryDirectory() as root:
            decrypt = Mock()
            store = ControlCredentialStore(root, protector=lambda _: ("fixture", "synthetic"), unprotector=decrypt)
            store.configure(username="fixture", password="test", remember=True)
            store.forget_session()
            path = Path(root, CONTROL_CRED_DESKTOP)
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["owner"] = "service"
            path.write_text(json.dumps(doc), encoding="utf-8")
            with self.assertRaises(ValueError):
                store.resolve_credentials()
            self.assertFalse(ControlCredentialStore(root).status()["remember"])
            decrypt.assert_not_called()

    def test_service_backup_cannot_be_opened_for_desktop_restore(self):
        from awqm.maintenance import verify
        with tempfile.TemporaryDirectory() as root:
            manifest = {"format": 1, "scope": "radio-core-only", "mode": "diagnostic",
                        "service_binding": "service-v1:" + "a"*64}
            Path(root, "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "service backup"):
                verify(root)
