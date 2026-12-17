import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from awqm import ap_stability_api
from awqm.storage import Store


class PopupReadinessTests(unittest.TestCase):
    def test_read_only_preconditions_and_authority(self):
        with TemporaryDirectory() as tmp, Store(Path(tmp), mode="diagnostic") as store:
            policy = store.stability
            def read(master=True, *, writable=True, query="view=popup_readiness", controllers=("WLC-1",)):
                return ap_stability_api.route(policy, urlsplit("/api/ap-availability?"+query), None,
                                               admin=True, actor="synthetic", now=100, audit=lambda *_:None,
                                               controllers=controllers, writable=writable, tray_consent=master)
            def change(**kwargs):
                with policy.read() as tx:
                    version=tx.settings()["version"]
                return policy.configure(kwargs, version=version, now=100, actor="fixture", reason="synthetic")
            before = policy.core.read_bytes() if policy.core.exists() else None
            for master,state in [(None,"service_unsupported"),(False,"windows_disabled"),(True,"monitor_disabled")]:
                self.assertEqual(read(master),(200,{"popup_readiness":state}))
            self.assertEqual(policy.core.read_bytes() if policy.core.exists() else None,before)
            self.assertEqual(read(query="view=popup_readiness&format=csv")[0],400)
            change(enabled=True)
            self.assertEqual(read()[1]["popup_readiness"],"silent_observation")
            change(shadow=False)
            self.assertEqual(read()[1]["popup_readiness"],"ap_consent_missing")
            change(tray=True)
            self.assertEqual(read()[1]["popup_readiness"],"scope_unconfirmed")
            scope={"site":"test","scope":"test-scope","controllers":["WLC-1"],"skew":60,"uptime_verified":True}
            expected=change(scopes=[scope])
            self.assertEqual(read(controllers=("WLC-2",))[1]["popup_readiness"],"scope_unconfirmed")
            self.assertEqual(read(writable=False)[1]["popup_readiness"],"monitor_inactive")
            self.assertEqual(read()[1]["popup_readiness"],"settings_ready")
            with policy.read() as tx:
                self.assertEqual(tx.settings(),expected)
                self.assertFalse(tx.rows("notifications"))
