"""Desktop-only incident reports and reads, without a service or new SSH."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.storage import Store
from tests.test_hang_web import PublishedView


class DesktopIncidentTests(unittest.TestCase):
    def test_duplicate_reports_share_local_history_and_read_never_connects(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            connections = []
            monitor = DeviceMonitor(lambda *a, **kw: connections.append(True))
            web = DeviceWeb(Profiles(root), monitor)
            try:
                ops = web.operations
                store = Store(ops.diagnostics.root, mode="diagnostic")
                try:
                    view = PublishedView(store)
                    report = {"source":"/api/hang/action","fields":{"anchor":view.anchor,
                              "action_type":"REPORT","symptom_type":"DATA_STALL","request_id":"local-report"}}
                    path = {"source":"/api/hang/ap?anchor=" + view.anchor}
                    with patch.object(ops.diagnostics, "_view", view), ThreadPoolExecutor(2) as pool:
                        self.assertEqual(ops.dispatch(path)[1]["rows"], [])
                        first, second = list(pool.map(ops.dispatch, (report, report)))
                        self.assertEqual(first[0], 200)
                        self.assertEqual(first, second)
                        self.assertEqual(len(ops.dispatch(path)[1]["rows"]), 1)
                        unknown = dict(report, fields=dict(report["fields"], anchor="b"*32))
                        self.assertEqual(ops.dispatch(unknown)[0], 409)
                    item, = store.hang.list_incidents()
                    self.assertEqual((item["ap_key"],item["current_revision"]),(view.physical,1))
                    self.assertEqual(len(store.hang.detail(item["incident_id"])["actions"]),1)
                    self.assertEqual(connections, [])
                finally:
                    store.close()
            finally:
                web.close()
