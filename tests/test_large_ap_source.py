"""A late AP must remain identifiable when the full parsed-table preview is capped."""
import secrets
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.device_monitor import ACTIVE, INVENTORY, RADIO, DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.local_diagnostics import LocalDiagnostics
from tools.fixtures.fixture_session import FixtureSession, table


class LargeRadioSession(FixtureSession):
    transport = None

    def __init__(self):
        super().__init__(1)
        self.commands = []
        inventory, active, radio5, radio24 = [], [], [], []
        for index in range(1, 312):
            name = f"FLOOR-AP-{index:03}"
            ip = f"198.18.{index // 250}.{index % 250 + 1}"
            mac = f"02:00:00:01:{index // 256:02x}:{index % 256:02x}"
            inventory.append([name, "TEST", "535", ip, "Up 1d", "192.0.2.1", "192.0.2.2", mac, "TEST"])
            active.append([name, ip, "A", "AP:5GHz-HE:44+/18/24/4", "AP:2.4GHz-HE:6/12/20/4"])
            for rows, band, mode in ((radio5, "5", "AP:44+"), (radio24, "2.4", "AP:6")):
                rows.append([name, "TEST", "535", ip, band, mode, "12/20", "-95/ 24/ 2",
                             "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"])
        self.responses[INVENTORY] = table("AP Database",
            ["Name","Group","AP Type","IP Address","Status","Switch IP","Standby IP","Wired MAC Address","Serial #"],
            inventory, "Total APs:311")
        self.responses[ACTIVE] = table("Active AP Table", ["Name","IP Address","Cluster Role",
            "Radio 0 Band Ch/EIRP/MaxEIRP/Clients","Radio 1 Band Ch/EIRP/MaxEIRP/Clients"], active, "Num APs:311")
        fields = ["Name","Group","AP Type","IP Address","Band","Mode","EIRP/MaxEIRP","NF/U/I","TD","TM","TC"]
        headers_and_rows = table("APs Radios information", fields, radio5 + radio24, "Total Radios:622").splitlines()
        notes = ['AP followed by "^" indicates that spctrum monitoring is enable on the radio in AP mode',
                 'AP followed by "?" indicates that spctrum monitoring is enable on a radio that does not support it']
        boundary = 4 + len(radio5)
        self.responses[RADIO] = "\n".join(headers_and_rows[:boundary] + notes +
                                         headers_and_rows[:4] + headers_and_rows[boundary:])

    def run_response(self, command, *, target=None, timeout=30, idle_timeout=10, capture=None):
        self.commands.append(command)
        response = self.responses.get(command, "Unsupported command")
        if capture:
            capture.receive(command, raw=(command + "\r\n" + response.replace("\n","\r\n") + "\r\n(test)>").encode(),
                            normalized=response, status="complete", page_transitions=0, prompt_seen=True)
        return CliReply(response, ReceiveEvidence(command, source="ssh", prompt_status="matched", echo_status="matched"))


class LargeAPSourceTests(unittest.TestCase):
    def test_late_radio_in_two_blocks_opens_only_its_physical_ap(self):
        with tempfile.TemporaryDirectory() as folder:
            profiles = Profiles(Path(folder) / "desktop")
            profiles.configure_shared("operator", "synthetic", False, ["192.0.2.1"])
            diag = LocalDiagnostics(profiles.root / "data", profiles=profiles.list)
            shell = LargeRadioSession()
            monitor = DeviceMonitor(lambda *args, **kwargs:shell, interval=600, diagnostics=diag,
                                    owner_factory=nullcontext)
            devices = DeviceWeb(profiles, monitor)
            try:
                devices.dispatch({"action":"start_all"})
                deadline = time.monotonic() + 15
                while not monitor.state("WLC-1").get("observed_at") and time.monotonic() < deadline:
                    time.sleep(.02)
                view = diag.view()
                self.assertEqual(view.page(size=1)["total"], 622)
                [selected] = view.page("FLOOR-AP-311", controller="WLC-1", band="5GHz")["rows"]
                calls = list(shell.commands)
                receipt = devices.operations.radio_evidence(view, selected["id"], selected["observed_at"])
                self.assertTrue(receipt["available"], receipt.get("reason"))
                lease = {"id":"WLC-1","snapshot_id":receipt["snapshot_id"],"view":secrets.token_hex(32)}
                devices.capture_request(dict(lease, action="open"))
                try:
                    response = devices.capture_request(dict(lease, action="view", command=RADIO,
                        run_id=receipt["run_id"], selection=receipt["selection"]))["capture"]
                    scope = response["ap_scope"]
                    self.assertEqual(scope["status"], "available")
                    self.assertEqual(scope["ap_name"], "FLOOR-AP-311")
                    self.assertEqual(len(scope["rows"]), 2)
                    band = scope["columns"].index("band")
                    self.assertEqual({row["cells"][band]:row["selected"] for row in scope["rows"]},
                                     {"5":True, "2.4":False})
                    for representation in ("normalized", "raw"):
                        transcript = response[representation].split("\n")
                        first, second = (row[representation] for row in scope["rows"])
                        self.assertLess(max(first["line"]), min(second["header"]))
                        for span in (first, second):
                            self.assertIn("Name", transcript[span["header"][0]-1])
                            self.assertEqual(transcript[span["line"][0]-1].split()[0], scope["ap_name"])
                    self.assertTrue(response["table"]["truncated"])
                    self.assertEqual(shell.commands, calls)
                finally:
                    devices.capture_request({"action":"close","view":lease["view"]})
            finally:
                devices.close()
