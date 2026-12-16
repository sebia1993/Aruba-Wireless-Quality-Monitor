"""Exercise the Desktop and Service entry points together, using two isolated stores."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Event, RLock, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from awqm.audit import AuditLog
from awqm.desktop_operations import DesktopOperations
from awqm.device_web import DeviceWeb
from awqm.hang_local_api import dispatch, make_server
from awqm.hang_roles import MD, RoleGate, confirmed_md
from awqm.service_config import HangPolicy
from awqm.storage import Store
from awqm.web_config import tls_context
from awqm.worker import ControllerWorker
from tests.test_hang_roles import IP, KEY, SLOT, Shell
from tests.test_hang_web import PublishedView
from tools.fixtures.loopback_certificate import certificate


class ConcurrentOwners(unittest.TestCase):
    def test_desktop_probes_rechecks_and_reports_through_one_service_owner(self):
        with TemporaryDirectory() as temp, ExitStack() as cleanup:
            # Local API readiness must not age a published sample during reverse DNS.
            cleanup.enter_context(patch("socket.getfqdn", side_effect=AssertionError("reverse DNS on loopback")))
            root = Path(temp)
            local = PublishedView(Store(root / "desktop-data"))
            service = PublishedView(Store(root / "service-data"))
            for view in (local, service):
                cleanup.callback(view.store.close)
                view.rows[0]["controller"] = SLOT
                view.rows[0]["freshness"] = "observed"
            service_token = "b" * 32
            physical = local.physical.replace("test:", "service-site:")
            service.rows[0]["id"] = service_token
            service.ap_index = {service_token:physical}
            service.meta = {"available":True, "published_at":int(time.time())}
            service.clock = time.time
            profile = SimpleNamespace(id=SLOT, host=IP, ip=IP)
            cfg = SimpleNamespace(root=root, targets=(profile,), hang_detection=HangPolicy(enabled=True))
            calls, connections = [], []
            def probe(shell, ip):
                calls.append(ip)
                return MD, "verified"
            def connect(keys):
                self.assertEqual(keys, (KEY,))
                connections.append(Shell())
                return connections[-1]
            worker = ControllerWorker(SLOT, lambda:self.fail("unscoped connection"))
            worker.role_gate = RoleGate(root / "roles.sqlite3", trusted_keys=lambda *_:(KEY,), probe=probe)
            worker.role_ip, worker.role_connect = IP, connect
            cleanup.callback(worker.close)
            audit = AuditLog(root / "service-audit.sqlite3")
            stop = Event()
            cert, key = certificate(root)
            token = secrets.token_urlsafe(32)
            server = make_server(tls_context(cert, key), token, lambda method,path,data:dispatch(
                cfg,service,{SLOT:worker},audit,("fixture-sid","fixture","admin"),method,path,data,stop))
            cleanup.callback(server.server_close)
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            cleanup.callback(thread.join)
            cleanup.callback(server.shutdown)
            descriptor = dict(version=1,token=token,port=server.server_port,hostname="127.0.0.1",
                              cert=cert.read_text(),expires=int(time.time())+60)
            devices = object.__new__(DeviceWeb)
            devices.lock, devices.closed, devices.handoff_pending = RLock(), False, False
            devices._paused_targets = ()
            devices.service_status = lambda:"running"
            devices.profiles = SimpleNamespace(list=lambda:[profile])
            devices._begin_sequence = Mock(side_effect=AssertionError("unexpected local SSH"))
            ops = object.__new__(DesktopOperations)
            ops.devices = devices
            ops.diagnostics = SimpleNamespace(view=lambda:local)
            report = {"source":"/api/hang/action","fields":{"anchor":local.anchor,"action_type":"REPORT",
                      "symptom_type":"DATA_STALL","request_id":"delegate-report"}}
            recheck = {"source":"/api/hang/role","fields":{"id":SLOT}}
            with patch("awqm.hang_local_client._descriptor",return_value=descriptor), ThreadPoolExecutor(5) as pool:
                futures = [pool.submit(ops.dispatch, r) for r in (recheck,report,recheck,report)]
                tested = pool.submit(devices.dispatch,{"action":"test_one","id":SLOT})
                self.assertEqual([f.result(10)[0] for f in futures],[202,200,202,200])
                self.assertTrue(tested.result(10)["ok"])
                worker.tick()
                self.assertEqual(confirmed_md(worker.session),(IP,KEY))
                self.assertEqual((len(calls),len(connections)),(1,1))
                history = ops.dispatch({"source":"/api/hang/ap?anchor="+local.anchor})
                self.assertEqual(len(history[1]["rows"]),1)
                # A stale service publication may not acquire a fresh report.
                service.meta["published_at"] -= 60
                self.assertEqual(ops.dispatch(report)[0],409)
            item = service.store.hang.list_incidents()[0]
            self.assertEqual((item["ap_key"],item["current_revision"]),(physical,1))
            self.assertEqual(len(service.store.hang.detail(item["incident_id"])["actions"]),1)
            with local.store._read_db(local.store.root / "core.db") as db:
                self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'hang_%'").fetchall())
            devices._begin_sequence.assert_not_called()
