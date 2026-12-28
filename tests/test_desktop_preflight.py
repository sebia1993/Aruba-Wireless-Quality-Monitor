"""Read-only local registration preflight, using invented WLC replies only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from awqm.device_monitor import CPU, RADIO, ACTIVE, DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from test_device_monitor import until
from tools.fixtures.fixture_session import FixtureSession


class PreflightTests(unittest.TestCase):
    def check_probe(self, *, action="preflight_one", paging="completed_no_error", overrides=None):
        with TemporaryDirectory() as root:
            calls=[]
            closed=[]
            class Wire(FixtureSession):
                def run(self, name, **kwargs):
                    calls.append(name)
                    response=self.responses.get(name)
                    if isinstance(response,Exception):
                        raise response
                    return super().run(name, **kwargs)
                def close(self):
                    closed.append(True)
                    super().close()
            wire=Wire(1)
            wire.no_paging_status=paging
            wire.responses.update(overrides or {})
            profiles=Profiles(Path(root))
            profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1"])
            monitor=DeviceMonitor(lambda *a,**k:wire)
            web=DeviceWeb(profiles, monitor)
            try:
                request={"action":action}
                if action.endswith("_one"):
                    request.update(id="WLC-1", selection_token=web._selection_guard())
                web.dispatch(request)
                until(lambda: not web.dispatch({"action":"read","id":"WLC-1","table":"장비","page":0})["testing"])
                row=web.dispatch({"action":"read","id":"WLC-1","table":"장비","page":0})["slots"][0]
                self.assertEqual(closed,[True])
                self.assertFalse(row["running"])
                self.assertIsNone(row["observed_at"])
                self.assertEqual(row["sources"],[])
                return calls,row
            finally:
                web.close()

    def test_preflight_uses_one_session_and_no_data_persistence(self):
        calls,row=self.check_probe(action="preflight_all")
        self.assertEqual(calls,["show hostname",CPU,RADIO,ACTIVE])
        self.assertEqual(row["preflight"],{"paging":"completed_no_error","cpu":"parsed",
                                           "radio":"parsed","active":"parsed"})
        self.assertEqual(row["test_status"],"success")

    def test_high_or_unconfirmed_cpu_withholds_core_reads(self):
        for response, status in (("user 60%, system 10%, idle 30%","parsed"),
                                 ("arbitrary raw private SENTINEL","parse_error")):
            with self.subTest(status=status):
                calls,row=self.check_probe(paging="unsupported",overrides={CPU:response})
                self.assertEqual(calls,["show hostname",CPU])
                self.assertEqual(row["preflight"],{"paging":"unsupported","cpu":status,
                           "radio":"cpu_protection","active":"cpu_protection"})
                self.assertNotIn("SENTINEL",json.dumps(row))

    def test_permission_failure_is_not_success_and_legacy_probe_stays_shallow(self):
        calls,row=self.check_probe(paging="denied",overrides={RADIO:"% Permission denied"})
        self.assertEqual(calls,["show hostname",CPU,RADIO,ACTIVE])
        self.assertEqual(row["preflight"]["paging"],"denied")
        self.assertEqual(row["preflight"]["radio"],"permission_denied")
        self.assertEqual(row["preflight"]["active"],"parsed")
        calls,row=self.check_probe(action="test_one")
        self.assertEqual(calls,["show hostname"])
        self.assertIsNone(row.get("preflight"))

    def test_lost_wire_does_not_attest_to_unattempted_commands(self):
        calls,row=self.check_probe(overrides={CPU:OSError("private SENTINEL")})
        self.assertEqual(calls,["show hostname",CPU])
        self.assertEqual(row["test_status"],"failed")
        self.assertEqual(row["preflight"]["cpu"],"transport_error")
        self.assertEqual(row["preflight"]["radio"],"not_run")
        self.assertEqual(row["preflight"]["active"],"not_run")
        self.assertNotIn("SENTINEL",json.dumps(row))
