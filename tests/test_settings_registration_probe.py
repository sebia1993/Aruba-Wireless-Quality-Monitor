"""Run both neutral typed checks without ordinary collection commands."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import DeviceProfile
from awqm.hang_roles import MD, MM, RoleGate
from test_hang_roles import IP, KEY, SLOT, Shell


class RegistrationProbe(unittest.TestCase):
    def test_verified_roles_do_not_use_collection_or_default_type(self):
        for role,expected in ((MD,"wlc"),(MM,"mm"),(None,None)):
            with self.subTest(role=role), TemporaryDirectory() as folder:
                shell=Shell()
                monitor=DeviceMonitor(role_policy=lambda _:"wlc",session_factory=lambda *_a,**_k:shell)
                try:
                    monitor.registration_gate=RoleGate(Path(folder)/"roles.db",
                        trusted_keys=lambda *_:(KEY,), probe=(lambda *_:(role,"verified")) if role else None,
                        allow_tofu=True,allow_passive_unmapped=True)
                    profile=DeviceProfile(SLOT,IP,"fixture")
                    self.assertEqual(monitor.inspect_registration(profile,"fixture-only").result(5),"success")
                    state=monitor.state(SLOT)
                    self.assertTrue(state["registration_authenticated"])
                    self.assertEqual(state["role_check"]["observed"],expected)
                    self.assertFalse(state["running"])
                    self.assertEqual(shell.calls,[])
                finally:
                    monitor.close()
