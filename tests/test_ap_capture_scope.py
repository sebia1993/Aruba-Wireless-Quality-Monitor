import unittest

from awqm.aos8 import ControllerSnapshot, active_details, inventory, merge_radios, radio_summary
from awqm.cli_observation import LocalTable
from awqm.cli_response import CliReply, ParseContext, ReceiveEvidence
from awqm.local_capture import CaptureStore
from tools.fixtures.fixture_session import fixtures


RADIO = "show ap radio-summary"
OWNER = "WLC-1"
KEY = "e" * 64


class ApCaptureScopeTests(unittest.TestCase):
    def setUp(self):
        self.store = CaptureStore(clock=lambda: 10, wall=lambda: 1000)
        self.addCleanup(self.store.close)
        _, commands = fixtures(1)
        self.text = commands[RADIO]
        self.inventory = inventory(commands["show ap database long"])
        self.active = active_details(commands["show ap active details"])

    def publish(self, raw=None, *, scoped=True, status="complete", lease=KEY, alter_snapshot=None):
        run = self.store.begin_recent(OWNER, self.store.identity_epoch(OWNER), "tok")
        observer = LocalTable(run)
        ctx = ParseContext.from_reply(CliReply(self.text, ReceiveEvidence(
            RADIO, source="ssh", echo_status="matched", prompt_status="matched")))
        ctx.local_table = observer
        radios = radio_summary(self.text, context=ctx)
        if raw is None:
            raw = (RADIO + "\r\n" + self.text.replace("\n", "\r\n") + "\r\n(wlc)#").encode()
        run.receive(RADIO, raw=raw, normalized=self.text, status=status, page_transitions=0, prompt_seen=True)
        run.finish(RADIO, self.text, observer.view(), ctx.diagnostics.to_dict(), status="parsed")
        meta = self.store.publish_recent(run)[RADIO]
        snap = ControllerSnapshot(OWNER, 1000, self.inventory, self.active, radios)
        if alter_snapshot:
            alter_snapshot(snap)
        mapped, _ = merge_radios([snap])
        tokens = {row.radio_id: str(i+1)*32 for i, row in enumerate(mapped)}
        if scoped:
            self.store.bind_radio_source(meta, OWNER, self.store.identity_epoch(OWNER), snap, mapped, tokens.__getitem__)
        self.store.open_recent(OWNER, lease, meta.snapshot_id)
        return meta, list(tokens.values())

    def read(self, meta, token, **changed):
        entry = self.store.read_recent(OWNER, KEY, meta.snapshot_id, meta.run_id, RADIO,
                                       selection={"radio_id": token, "observed_at": 1000} | changed)
        return entry, entry["ap_scope"]

    def test_granted_same_run_maps_original_lines_headers_and_both_radios(self):
        meta, tokens = self.publish()
        entry, scope = self.read(meta, tokens[1])
        self.assertEqual((scope["status"], scope["partial"]), ("available", False))
        self.assertEqual([r["selected"] for r in scope["rows"]], [False, True])
        for row in scope["rows"]:
            for pane in ("raw", "normalized"):
                lines = entry[pane].split("\n")
                self.assertIn("Name", lines[row[pane]["header"][0]-1])
                self.assertIn("DEMO-AP-001", lines[row[pane]["line"][0]-1])
        self.assertNotIn("ap_scope", self.store.read_recent(OWNER, KEY, meta.snapshot_id, meta.run_id, RADIO))
        self.assertEqual(self.read(meta, tokens[0], observed_at=999)[1]["status"], "identity_unconfirmed")
        self.assertEqual(self.read(meta, "f"*32)[1]["rows"], [])
        self.store.invalidate_owner(OWNER)
        self.assertIsNone(self.store.read_recent(OWNER, KEY, meta.snapshot_id, meta.run_id, RADIO,
                          selection={"radio_id":tokens[0], "observed_at":1000}))

    def test_erased_raw_text_never_becomes_an_ap_excerpt(self):
        raw = self.text.replace("DEMO-AP-001", "OTHER-AP\r\x1b[2KDEMO-AP-001", 1).encode()
        meta, tokens = self.publish(raw)
        entry, scope = self.read(meta, tokens[0])
        self.assertEqual(scope["status"], "available")
        self.assertIsNone(scope["rows"][0]["raw"])
        self.assertIsNotNone(scope["rows"][0]["normalized"])
        self.assertIsNotNone(scope["rows"][1]["raw"])

    def test_late_radio_beyond_all_retained_representations_is_unavailable(self):
        lines = self.text.splitlines()
        # Spurious AP radio entries have no inventory or physical owner. They
        # must not be linked to the selected AP or extend its retained body.
        foreign = lines[4].replace("DEMO-AP-001", "DEMO-AP-011")
        self.text = "\n".join(lines[:4] + [foreign]*1500 + lines[4:6] + ["Total Radios:1502"])
        meta, tokens = self.publish(status="capture_limit")
        entry, scope = self.read(meta, tokens[1])
        self.assertTrue(entry["truncated"])
        self.assertEqual((scope["status"], scope["rows"], scope["partial"]), ("retention_limited", [], True))

    def test_partial_retention_preserves_only_the_verified_sibling(self):
        lines = self.text.splitlines()
        foreign = lines[4].replace("DEMO-AP-001", "DEMO-AP-011")
        self.text = "\n".join(lines[:5] + [foreign]*1500 + lines[5:6] + ["Total Radios:1502"])
        meta, tokens = self.publish(status="capture_limit")

        entry, scope = self.read(meta, tokens[1])
        self.assertTrue(entry["truncated"])
        self.assertEqual((scope["status"], scope["partial"]), ("available", True))
        self.assertEqual(len(scope["rows"]), 1)
        row = scope["rows"][0]
        self.assertFalse(row["selected"])
        self.assertEqual(row["cells"][scope["columns"].index("band")], "5")
        for pane in ("raw", "normalized"):
            shown = entry[pane].split("\n")[row[pane]["line"][0] - 1]
            self.assertIn("DEMO-AP-001", shown)
            self.assertIn("AP:44+", shown)

        _, other_scope = self.read(meta, tokens[0])
        self.assertTrue(other_scope["partial"])
        self.assertEqual([row["selected"] for row in other_scope["rows"]], [True])

    def test_pinned_source_does_not_change_to_newer_snapshot(self):
        old_lease = "b"*64
        old, tokens = self.publish(lease=old_lease)
        self.text = self.text.replace("-96/ 24/ 2", "-96/ 42/ 2")
        new, new_tokens = self.publish()
        self.assertIsNone(self.store.read_recent(OWNER, old_lease, new.snapshot_id, new.run_id, RADIO,
                                                 selection={"radio_id":tokens[1], "observed_at":1000}))
        previous = self.store.read_recent(OWNER, old_lease, old.snapshot_id, old.run_id, RADIO,
                                          selection={"radio_id":tokens[1], "observed_at":1000})
        self.assertIn("-96/ 24/ 2", previous["ap_scope"]["rows"][1]["cells"])
        self.assertIn("-96/ 42/ 2", self.read(new, new_tokens[1])[1]["rows"][1]["cells"])

    def test_old_capture_without_physical_binding_fails_closed(self):
        meta, tokens = self.publish(scoped=False)
        self.assertEqual(self.read(meta, tokens[0])[1]["rows"], [])

    def test_mismatched_same_length_snapshot_cannot_highlight_the_wrong_radio(self):
        meta, tokens = self.publish(alter_snapshot=lambda snap: snap.radios.reverse())
        scope = self.read(meta, tokens[0])[1]
        self.assertEqual((scope["status"], scope["rows"]), ("identity_unconfirmed", []))

    def test_old_or_partial_transport_has_no_ap_projection(self):
        meta, tokens = self.publish(status="timeout")
        self.assertEqual(self.read(meta, tokens[0])[1]["status"], "source_unavailable")

    def test_same_name_on_another_management_address_is_excluded(self):
        # A non-service Radio can appear even without a matching inventory
        # record. Its display name must not join it to the selected hardware.
        lines = self.text.splitlines()
        foreign = lines[4].replace("192.0.2.11", "192.0.2.12").replace("AP:44+", "AM    ")
        self.text = "\n".join(lines[:5] + [foreign] + lines[5:-1] + ["Total Radios:3"])
        meta, tokens = self.publish()
        entry, scope = self.read(meta, tokens[0])
        self.assertEqual((scope["status"], len(scope["rows"])), ("available", 2))
        address = scope["columns"].index("ip address")
        self.assertTrue(all(row["cells"][address] == "192.0.2.11" for row in scope["rows"]))
