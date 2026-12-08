"""Synthetic local approval chain for desktop AP focus."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from awqm.desktop_ap_policy import CHECKS, CONTRACT, DIRECTION_CHECK, load_policy
from awqm.field_validation import CHECKS as RADIO_CHECKS, load_approvals
from awqm.live_clients import CHECKS as CLIENT_CHECKS, load_client_approvals
from awqm.local_diagnostics import _BorrowedShell
from awqm.service_config import Config, Target
from awqm.worker import ControllerWorker
from test_local_manual_jobs import Shell


class DesktopAPPolicyTests(unittest.TestCase):
    def write(self, filename, doc):
        (self.cfg.root / "config" / filename).write_text(json.dumps(doc), encoding="utf-8")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "config").mkdir()
        self.now = 10000
        self.target = Target("WLC-1", "192.0.2.1", "fixture", root / "unused")
        self.cfg = Config(root, "desktop", "desktop", root / "unused", (self.target,))
        shell = Shell()
        main = dict(version=1, enabled=True, site="desktop")
        stamp = dict(controller=self.target.id, approved_at=9000, valid_until=11000, reviewed_by="fixture")
        self.radio = dict(main, contract="aos8-radio-v1", controllers=[dict(
            stamp, ip=self.target.ip, model="Fixture", firmware="8.10.0.0",
            host_key=shell.fingerprint, checks=dict.fromkeys(RADIO_CHECKS, True))])
        self.write("radio-validation.json", self.radio)
        radio = load_approvals(self.cfg, self.now)
        self.client = dict(main, contract="aos8-client-table-v1", controllers=[dict(
            stamp, radio_tag=radio[self.target.id].tag, automatic=True, checks=dict.fromkeys(CLIENT_CHECKS, True))])
        self.write("client-validation.json", self.client)
        client = load_client_approvals(self.cfg, radio, self.now)[self.target.id]
        self.row = dict(stamp, client_tag=client.tag, checks=dict.fromkeys(CHECKS, True))
        self.poll = dict(per_controller=1, max_targets=2, cadence=60, max_gap=180,
                         max_duration=3600, rf_skew=30, slow_after=10, backoff=120)
        self.doc = dict(main, contract=CONTRACT, direction=None, poll=self.poll, controllers=[self.row])
        w = self.worker = ControllerWorker(self.target.id, lambda: None, live_detail=True,
                                          field_approval=radio[self.target.id], client_approval=client)
        w.session = _BorrowedShell(shell)
        w.generation = 1
        w._record("show version", "success", ("Fixture", "8.10.0.0"), observed_at=9800)
        w._record("show ap radio-summary", "success", [{"service": True, "utilization": 4}], observed_at=9990)

    def load(self, **changes):
        self.write("ap-focus.json", {**self.doc, **changes})
        return load_policy(self.cfg, self.now)

    def test_missing_focus_policy_is_desktop_only_and_uncalibrated(self):
        policy = load_policy(self.cfg, self.now)
        self.assertIsNone(policy.direction)
        self.assertEqual(vars(policy.poll), self.poll)
        self.assertIsNone(load_policy(replace(self.cfg,site="service"),self.now))
        self.assertIsNone(load_policy(replace(self.cfg,account="service"),self.now))
        self.assertFalse(policy.permits(self.worker, self.now))
        self.assertTrue(policy.permits(self.worker, self.now, pinned_key=self.worker.session.source.fingerprint))

    def test_disabled_or_broken_explicit_policy_stays_off(self):
        path = self.cfg.root / "config" / "ap-focus.json"
        for raw in ('{"version":1,"enabled":false}', "{", " " * 64001,
                    '{"enabled":false,' + json.dumps(self.doc)[1:]):
            path.write_text(raw, encoding="utf-8")
            self.assertIsNone(load_policy(self.cfg, self.now))
        for changes in (dict(enabled=1), dict(version=True), dict(contract="other"), dict(extra=True),
                        dict(site="other"), dict(controllers=[]), dict(controllers=[self.row, self.row])):
            with self.subTest(changes=changes):
                self.assertIsNone(self.load(**changes))

    def test_poll_and_direction_are_explicit(self):
        for change in (dict(cadence=59), dict(max_targets=33), dict(rf_skew=60), dict(backoff=7201),
                       dict(max_duration=7201), dict(per_controller=True), dict(unknown=1)):
            self.assertIsNone(self.load(poll={**self.poll, **change}))
        self.assertIsNone(self.load(poll={k:v for k,v in self.poll.items() if k!="backoff"}))
        self.assertIsNone(self.load(direction="tx_down"))
        self.row["checks"][DIRECTION_CHECK] = True
        for direction in ("tx_down", "rx_down"):
            self.assertEqual(self.load(direction=direction).direction, direction)
        self.assertIsNone(self.load(direction="auto"))
        self.assertIsNone(self.load(direction=None))

    def test_exact_approval_chain_and_registration(self):
        policy = self.load()
        self.assertEqual(policy, load_policy(self.cfg, self.now))
        self.assertEqual(policy.poll.cadence, 60)
        self.assertIsNone(policy.direction)
        self.assertNotEqual(policy, self.load(poll={**self.poll, "cadence": 90}))
        for edit in (dict(controller="other"), dict(client_tag="0"*64), dict(approved_at=8999),
                     dict(approved_at=10001), dict(valid_until=10000), dict(valid_until=11001),
                     dict(reviewed_by=" "), dict(checks={}), dict(approved_at=True)):
            self.assertIsNone(self.load(controllers=[{**self.row, **edit}]))
        self.load()
        moved = replace(self.cfg, targets=(replace(self.target, ip="192.0.2.2"),))
        self.assertIsNone(load_policy(moved, self.now))
        self.client["controllers"][0]["automatic"] = False
        self.write("client-validation.json", self.client)
        radio = load_approvals(self.cfg, self.now)
        self.row["client_tag"] = load_client_approvals(self.cfg, radio, self.now)[self.target.id].tag
        self.assertIsNone(self.load())

    def test_worker_requires_live_attestation_and_fresh_service_without_congestion(self):
        policy = self.load()
        w = self.worker
        self.assertTrue(policy.permits(w, self.now))
        for attr, bad in (("generation", 2), ("session", None), ("live_detail", False),
                          ("blocked", "blocked"), ("maintenance_requested", True),
                          ("client_approval", replace(w.client_approval, tag="changed")),
                          ("field_approval", replace(w.field_approval, ip="192.0.2.2"))):
            with self.subTest(attr=attr):
                saved = getattr(w, attr)
                setattr(w, attr, bad)
                self.assertFalse(policy.permits(w, self.now))
                setattr(w, attr, saved)
        self.assertFalse(policy.permits(w, 10081))
        self.assertFalse(policy.permits(w, 11000))
        w._record("show ap radio-summary", "success", [dict(service=False)], observed_at=9990)
        self.assertFalse(policy.permits(w, self.now))
        w._record("show ap radio-summary", "success", [dict(service=True)], observed_at=9990)
        w._record("show version", "success", ("Fixture", "8.10.0.1"), observed_at=9800)
        self.assertFalse(policy.permits(w, self.now))
        w._record("show version", "success", ("Fixture", "8.10.0.0"), observed_at=9800)
        w._record("show version", "parse_error")
        self.assertFalse(policy.permits(w, self.now))

    def test_current_host_key_and_earlier_focus_expiry(self):
        self.row["valid_until"] = self.now + 1
        policy = self.load()
        self.assertTrue(policy.permits(self.worker, self.now))
        self.assertFalse(policy.permits(self.worker, self.now + 1))
        self.assertIsNone(load_policy(self.cfg, self.now + 1))
        session = self.worker.session.source.transport.client.get_transport()
        session.get_remote_server_key = lambda: type("Key", (), {"asbytes": lambda _: b"other"})()
        self.worker.session.source.transport.client.get_transport = lambda: session
        self.assertFalse(policy.permits(self.worker, self.now))

    def test_reloading_rejects_parent_revocation_and_profile_changes(self):
        self.assertIsNotNone(self.load())
        for name, manifest in (("client-validation.json", self.client), ("radio-validation.json", self.radio)):
            with self.subTest(name=name):
                self.write(name, {"version":1, "enabled":False})
                self.assertIsNone(load_policy(self.cfg, self.now))
                self.write(name, manifest)
                self.assertIsNotNone(load_policy(self.cfg, self.now))
        self.radio["controllers"][0]["reviewed_by"] = "new-review"
        self.write("radio-validation.json", self.radio)
        self.assertIsNone(load_policy(self.cfg, self.now))
