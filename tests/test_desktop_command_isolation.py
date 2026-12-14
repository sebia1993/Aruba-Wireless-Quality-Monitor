"""Exercise the desktop scheduler against a deterministic clock and invented replies."""
from pathlib import Path
import shutil
import subprocess
import unittest
from threading import Event
from unittest.mock import Mock, patch

from awqm import device_monitor
from awqm.cli_response import ParseDiagnostics
from awqm.device_monitor import CPU, RADIO, DeviceMonitor, _ObservationHistory
from awqm.device_profiles import DeviceProfile
from awqm.diagnostic import collect_readings
from awqm.ssh_shell import ShellError
from tools.fixtures.fixture_session import FixtureSession


class Clock:
    now = 100
    def monotonic(self): return self.now
    def time(self): return self.now + 1000


class CommandIsolationTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.calls = []
        self.profile = DeviceProfile("WLC-1", "192.0.2.1", "fixture")
        self.history = _ObservationHistory()
        self.monitor = DeviceMonitor(lambda *args: None)
        self.monitor._states[self.profile.id] = {}
        self.addCleanup(self.monitor.close)
        self.enterContext(patch.object(device_monitor, "time", self.clock))

        class Wire(FixtureSession):
            def run(wire, command, **kwargs):
                self.calls.append((self.clock.now, command))
                if command == RADIO and wire.failure is not None:
                    if isinstance(wire.failure, Exception):
                        raise wire.failure
                    return wire.failure
                return super().run(command, **kwargs)
        self.wire = Wire(1)
        self.wire.failure = None
        self.enterContext(patch.object(device_monitor, "collect_readings",
                          side_effect=lambda *a, **k: collect_readings(
                              *a, clock=self.clock.monotonic, wall=self.clock.time, **k)))

    def one_round(self, *, once=False):
        class Stop:
            stopped = False
            def is_set(self): return self.stopped
            def wait(self, _): self.stopped = True; return True
        return self.monitor._poll(self.profile, self.wire, Stop(), once, self.history)

    def test_daily_collection_only_reads_current_owner_and_not_one_shot(self):
        def run_with_timing(*args, **kwargs):
            values, at, results = collect_readings(*args, clock=self.clock.monotonic, wall=self.clock.time, **kwargs)
            for result in results:
                if result["command"] == CPU and result["status"] == "parsed":
                    result["diagnostics"].update(source_kind="ssh", prompt_status="matched", elapsed_ms=0)
            return values, at, results

        key = (self.profile.host, self.profile.username, "fixture-key")
        self.wire.host_key_fingerprint = key[2]
        self.monitor._histories[self.profile.id] = key, self.history
        self.monitor._states[self.profile.id].update(profile=self.profile, host_key_fingerprint=key[2])
        with patch.object(device_monitor, "collect_readings", side_effect=run_with_timing):
            self.one_round()
            result = self.monitor.daily_collection_snapshot(self.profile.id)
            beginnings = {row["command"]: row for row in result["commands"]}
            self.assertEqual(beginnings[CPU], {"command": CPU, "attempts": 1, "timed": 1, "average_ms": 0.0})
            self.clock.now += 100
            self.one_round(once=True)
            self.assertEqual(self.monitor.daily_collection_snapshot(self.profile.id), result)
        with self.monitor._lock:
            self.assertIsNone(self.monitor.daily_collection_snapshot(self.profile.id))
        self.assertIsNone(self.monitor.daily_collection_snapshot("WLC-2"))
        changed = DeviceProfile(self.profile.id, "192.0.2.5", self.profile.username)
        self.assertIsNone(self.monitor.daily_collection_snapshot(self.profile.id, expected_profile=changed))
        self.monitor._states[self.profile.id]["host_key_fingerprint"] = "different-fixture-key"
        self.assertIsNone(self.monitor.daily_collection_snapshot(self.profile.id))

    def test_verified_command_history_records_isolation_and_withholds_replaced_owner(self):
        self.wire.host_key_fingerprint = "fixture-key"
        identity = (self.profile.host, self.profile.username, self.wire.host_key_fingerprint)
        self.monitor._histories[self.profile.id] = identity, self.history
        self.monitor._states[self.profile.id].update(profile=self.profile, host_key_fingerprint=identity[2])
        self.wire.failure = "unrecognized table body"
        self.one_round()
        self.assertEqual(self.monitor.command_timeline_source(self.profile.id).readings, ())
        self.clock.now = 160
        self.one_round()
        entries = self.monitor.command_timeline_source(self.profile.id).readings
        self.assertEqual([(event.kind, event.command, event.at) for event in entries],
                         [("command_isolation", RADIO, 1160)])
        self.monitor._states[self.profile.id]["host_key_fingerprint"] = "new-fixture-key"
        self.assertIsNone(self.monitor.command_timeline_source(self.profile.id))

    def test_firmware_change_resets_parser_only_hold_and_has_finite_warning_window(self):
        from awqm.device_monitor import CommandIsolationTracker, FirmwareChangeTracker
        parser="show ap radio-summary"
        wire="show ap association"
        holds=CommandIsolationTracker()
        for now in (100,110):
            holds.record(parser,{"status":"parse_error"},now)
        holds.record(wire,{"status":"transport_error","diagnostics":{"structure":{
            "collection_status":"terminal_uncertain"}}},110)
        self.assertEqual(holds.until(parser),410)
        self.assertEqual(holds.until(wire),410)
        versions=FirmwareChangeTracker()
        self.assertFalse(versions.observe(("8.10.0.10",110)))
        self.assertFalse(versions.observe(("8.10.0.10",120)))
        self.assertFalse(versions.observe(("unsupported text",129)))
        self.assertFalse(versions.observe(("8.10.0.24",119)))
        self.assertTrue(versions.observe(("8.10.0.24",130)))
        holds.reset_parser_only()
        self.assertEqual(holds.until(parser),0)
        self.assertEqual(holds.until(wire),410)
        self.assertFalse(versions.recent_change(129))
        self.assertTrue(versions.recent_change(130+86400-1))
        self.assertFalse(versions.recent_change(130+86400))

    def test_existing_version_observation_links_only_later_parser_failures(self):
        diagnostics=Mock()
        diagnostics.accept.return_value=(False,None)
        self.monitor.diagnostics=diagnostics
        for moment,version,broken,warn in (
                (100,"8.10.0.10",True,False),(160,"8.10.0.24",True,False),
                (220,"8.10.0.24",True,True),(280,"8.10.0.24",False,False)):
            with self.subTest(moment=moment):
                self.clock.now=moment
                diagnostics.desktop_observed_version.return_value=(version,moment+1000)
                self.wire.failure="invalid fixture table" if broken else None
                self.one_round()
                state=self.monitor.state(self.profile.id)
                source=next(r for r in state["sources"] if r["command"]==RADIO)
                self.assertEqual(source["status"],"parse_error" if broken else "parsed")
                self.assertEqual("PARSER_AFTER_FIRMWARE_CHANGE" in source["diagnostics"]["warning_codes"],warn)
                self.assertNotIn(version,str(source))
        self.assertFalse(any(command=="show version" for _,command in self.calls))

    def test_firmware_evidence_requires_current_reply_and_same_session(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from awqm.local_diagnostics import LocalDiagnostics, _BorrowedShell
        from awqm.worker import Reading
        with TemporaryDirectory() as tmp:
            view=LocalDiagnostics(Path(tmp)/"data",profiles=lambda:[])
            wire=object()
            shell=_BorrowedShell(wire)
            current=Reading("show version","success",100,("fixture", "8.10.0.24"),generation=2)
            worker=SimpleNamespace(session=shell,generation=2,outcomes={"show version":current})
            view._runtime=SimpleNamespace(engine=SimpleNamespace(workers={"WLC-1":worker}))
            self.assertIsNone(view.desktop_observed_version("WLC-1",wire))
            shell.confirmed_version=True
            self.assertIsNone(view.desktop_observed_version("WLC-1",object()))
            self.assertEqual(view.desktop_observed_version("WLC-1",wire),("8.10.0.24",100))
            worker.generation=3
            self.assertIsNone(view.desktop_observed_version("WLC-1",wire))
            view._runtime=None

    def test_delay_warning_preserves_real_projection_and_isolated_history(self):
        current_elapsed = 1000

        def timed(*args, **kwargs):
            values, at, attempts = collect_readings(
                *args, clock=self.clock.monotonic, wall=self.clock.time, **kwargs)
            for result in attempts:
                if result["command"] == RADIO and result["status"] == "parsed":
                    result["diagnostics"]["elapsed_ms"] = current_elapsed
            return values, at, attempts

        with patch.object(device_monitor, "collect_readings", side_effect=timed):
            for sample, should_warn in [(1000, False)] * 5 + [
                    (5000, False), (5000, True), (300, False)]:
                current_elapsed = sample
                self.clock.now += 60
                self.one_round()
                state = self.monitor.state(self.profile.id)
                sources = {source["command"]: source for source in state["sources"]}
                radio = sources[RADIO]
                self.assertEqual(radio["status"], "parsed")
                self.assertTrue(state["tables"]["Radio"][1])
                self.assertEqual(
                    "CLI_DELAY_EARLY_WARNING" in radio["diagnostics"]["warning_codes"],
                    should_warn)
                self.assertNotIn("CLI_DELAY_EARLY_WARNING",
                                 sources[CPU]["diagnostics"]["warning_codes"])
            self.history = _ObservationHistory()
            current_elapsed = 5000
            self.clock.now += 60
            self.one_round()
            radio = next(row for row in self.monitor.state(self.profile.id)["sources"]
                         if row["command"] == RADIO)
            self.assertNotIn("CLI_DELAY_EARLY_WARNING", radio["diagnostics"]["warning_codes"])

    def test_delay_warning_windows_threshold_streak_and_no_fake_zero(self):
        from awqm.device_monitor import CommandDelayTracker

        def parsed(ms):
            return {"status": "parsed", "diagnostics": {"elapsed_ms": ms}}

        tracker = CommandDelayTracker()
        for _ in range(10):
            self.assertFalse(tracker.record(RADIO, parsed(3000)))
        self.assertFalse(tracker.record(RADIO, parsed(8999)))
        self.assertFalse(tracker.record(RADIO, parsed(9000)))
        self.assertFalse(tracker.record(RADIO, {"status": "budget_deferred"}))
        self.assertTrue(tracker.record(RADIO, parsed(9000)))
        self.assertFalse(tracker.record(RADIO, {"status": "parse_error"}))
        self.assertFalse(tracker.record(RADIO, parsed(9000)))
        self.assertFalse(tracker.record(RADIO, parsed(None)))
        self.assertFalse(tracker.record(RADIO, parsed(9000)))

        tracker = CommandDelayTracker()
        for _ in range(20):
            self.assertFalse(tracker.record(RADIO, parsed(0)))
        self.assertFalse(tracker.record(RADIO, parsed(5000)))
        tracker = CommandDelayTracker()
        for _ in range(7):
            self.assertFalse(tracker.record(RADIO, parsed(1000), slow_link=True))
        self.assertFalse(tracker.record(RADIO, parsed(7499), slow_link=True))
        self.assertFalse(tracker.record(RADIO, parsed(7500), slow_link=True))
        self.assertTrue(tracker.record(RADIO, parsed(7500), slow_link=True))
        self.assertFalse(tracker.record(CPU, parsed(7500), slow_link=True))

    def test_two_parse_failures_isolate_one_command_and_escalate_until_valid_reply(self):
        self.wire.failure = "unrecognized table body"
        self.one_round()
        self.clock.now = 160
        self.one_round()
        for moment, send in ((220, False), (460, True), (520, False),
                             (1360, True), (1420, False), (3160, True)):
            with self.subTest(moment=moment):
                self.clock.now = moment
                if moment == 3160:
                    self.wire.failure = None
                self.one_round()
                self.assertIn((moment, CPU), self.calls)
                self.assertEqual((moment, RADIO) in self.calls, send)
        self.clock.now = 3220
        self.one_round()
        self.assertIn((3220, RADIO), self.calls)

    def test_uncertain_response_skips_failed_command_on_next_clean_session(self):
        for cause in ("byte_limit", "pager_limit", "terminal_uncertain"):
            with self.subTest(cause=cause):
                self.calls.clear()
                self.history = _ObservationHistory()
                self.clock.now = 100
                diag = ParseDiagnostics(command_key=RADIO, reason_code="CAPTURE_INCOMPLETE",
                                        prompt_status="lost", source_kind="ssh")
                diag.structure = {"collection_status": cause}
                self.wire.failure = ShellError("synthetic interrupted reply", diagnostics=diag)
                failed = self.one_round()
                self.assertTrue(failed["retryable_disconnect"])
                self.assertEqual([cmd for _, cmd in self.calls], [CPU, RADIO])
                self.clock.now = 160
                self.wire.failure = None
                self.one_round()
                self.assertIn((160, CPU), self.calls)
                self.assertNotIn((160, RADIO), self.calls)

    def test_heavy_queries_are_staggered_across_rounds_even_with_early_refresh(self):
        inventory,association,bss=device_monitor.INVENTORY,device_monitor.ASSOCIATION,device_monitor.BSS
        heavy={inventory,association,bss}
        for moment, expected in ((100,inventory),(110,None),(159,None),(160,association),
                                 (219,None),(220,bss),(699,association),(700,None),(759,bss),(819,inventory)):
            self.clock.now=moment
            self.one_round()  # restart-like re-entry uses the authenticated WLC history
            with self.subTest(moment=moment):
                self.assertIn((moment,CPU),self.calls)
                self.assertEqual([cmd for at,cmd in self.calls if at==moment and cmd in heavy],
                                 [] if expected is None else [expected])
                if moment==100:
                    sources={row["command"]:row for row in self.monitor.state(self.profile.id)["sources"]}
                    self.assertEqual(sources[bss]["status"],"not_run")
                    self.assertIsNone(sources[bss]["rows"])
                    self.assertEqual(sources[association]["next_due_at"],1160)
                    self.assertEqual(sources[bss]["next_due_at"],1220)
        self.calls.clear()
        self.one_round(once=True)
        self.assertEqual({cmd for _,cmd in self.calls if cmd in heavy},heavy)

    def test_rejected_or_unsupported_paging_reduces_heavy_cadence_only(self):
        for condition in ("denied", "unsupported", "completed_no_error"):
            with self.subTest(condition=condition):
                self.calls.clear()
                self.history = _ObservationHistory()
                self.clock.now = 100
                self.wire.no_paging_status = condition
                first = self.one_round() or self.monitor.state(self.profile.id)
                if condition == "denied":
                    self.assertEqual(first.get("paging_status"), "denied")
                    self.assertIn("AAA", first["cli"])
                    self.assertIn("읽기 전용", first["cli"])
                if condition == "unsupported":
                    self.assertIn("미지원", first["cli"])
                for moment in range(160, 821, 60):
                    self.clock.now = moment
                    self.one_round()
                    self.assertIn((moment, CPU), self.calls)
                    self.assertIn((moment, RADIO), self.calls)
                degraded = condition != "completed_no_error"
                self.assertEqual([at for at,cmd in self.calls if cmd==device_monitor.ASSOCIATION],
                                 [160,760] if degraded else [160,460,760])
                self.assertEqual([at for at,cmd in self.calls if cmd==device_monitor.BSS],
                                 [220,820] if degraded else [220,520,820])
                self.assertEqual([at for at,cmd in self.calls if cmd==device_monitor.INVENTORY],
                                 [100] if degraded else [100,700])

    def test_once_does_not_create_an_automatic_reconnect(self):
        diag = ParseDiagnostics(command_key=RADIO, reason_code="CAPTURE_INCOMPLETE",
                                prompt_status="lost", source_kind="ssh")
        diag.structure = {"collection_status": "byte_limit"}
        self.wire.failure = ShellError("synthetic interrupted reply", diagnostics=diag)
        self.assertFalse(self.one_round(once=True)["retryable_disconnect"])

    @unittest.skipUnless(shutil.which("node"), "Node required for paging UI check")
    def test_operator_sees_read_only_aaa_guidance_for_paging_denial_only(self):
        app = Path(__file__).resolve().parents[1] / "awqm/static/devices.js"
        script = r"""
const fs=require("fs"), vm=require("vm"), assert=require("assert");
const src=fs.readFileSync(process.argv[1],"utf8");
const start=src.indexOf("function observationText("), end=src.indexOf("function captureSummaryText(",start);
assert(start >= 0 && end > start);
const text=vm.runInNewContext(src.slice(start,end)+"\nobservationText");
const base={observation:"정상 관측",running:true};
assert.match(text({...base,paging_status:"denied"}),/AAA 읽기 전용/);
assert.match(text({...base,paging_status:"unsupported"}),/미지원/);
assert.equal(text({...base,paging_status:"unverified"}),"정상 관측");
"""
        run = subprocess.run(["node", "-e", script, str(app)], capture_output=True,
                             timeout=10, encoding="utf-8", check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
