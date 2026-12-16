"""Desktop star → existing slot → scoped evidence, with and without site manifests."""
from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from awqm.ap_detail_host import READ, CANCEL
from awqm.collector import command
from awqm.ssh_shell import ShellSession
from test_cli_response import InteractiveChannel
from test_scheduler import Clock, Transport
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
from awqm.diagnostic import COMMANDS, collect_readings
from awqm.field_validation import CHECKS, load_approvals
from awqm.live_clients import CHECKS as CLIENT_CHECKS, load_client_approvals
from awqm.service_config import Config, Target
from test_local_manual_jobs import Shell
from tools.fixtures.fixture_session import table

D01 = "show ap debug client-table"


class Session(Shell):
    """Use the real prompt, echo, sequence and command path on a scripted channel."""
    byte_counters = False

    def __init__(self):
        super().__init__()
        self.prompt = b"(WLC-1) [md] # "
        self.wire = InteractiveChannel([self.prompt], {"no paging\n":[b"no paging\r\n"+self.prompt]})
        clock = Clock()
        transport = Transport(self.wire)
        transport.get_transport = self.transport.client.get_transport
        self.transport = transport
        self.ssh = ShellSession(transport,clock.now,clock.sleep)
        self.ssh.open()

    def run_response(self, name, **kw):
        reply = super().run_response(name, **kw)
        # A quiet AP cannot trigger the independent congestion investigation path.
        if name == "show ap radio-summary":
            reply = replace(reply, text=reply.text.replace("-94/ 94/", "-94/ 24/"))
        if name == "show ap association":
            fields = ["Name","bssid","mac","auth","assoc","aid","essid","assoc. time","num assoc","Flags"]
            rows = []
            for band in range(2):
                for n in range(1, 5):
                    rows.append([self.ap, f"02:ff:00:01:0{band}:0{min(n,2)}", f"02:00:00:01:0{band}:0{n}",
                                 "y", "y", n, "DEMO-GUEST" if n == 1 else "DEMO-STAFF", f"{self.age}s", 1, "WAB"])
            reply = replace(reply, text=table("Association Table", fields, rows, "Num Clients:8"))
        if name == D01 and self.byte_counters:
            fields = ["MAC","ESSID","BSSID","Assoc_State","Tx_Pkts","Rx_Pkts","Tx_Rate","Rx_Rate","Tx_Bytes","Rx_Bytes"]
            rows = []
            for i in range(8):
                band, station = divmod(i, 4)
                n = station + 1
                tx, rx = (800000, 20000) if i == 0 else (125000, 62500)
                packets = self.age if i != 1 else 0
                counters = [2**53 + 1 + packets * tx, packets * rx] if n != 4 else ["-", "-"]
                rows.append([f"02:00:00:01:0{band}:0{n}", "DEMO-GUEST" if n == 1 else "DEMO-STAFF",
                             f"02:ff:00:01:0{band}:0{min(n,2)}", "Associated", packets, packets, 600, 54, *counters])
            legend = "UAPSD:" + reply.text.split("UAPSD:", 1)[1]
            reply = replace(reply, text=table("Client Table", fields, rows, legend))
        cmd = command(name,kw.get("target"))
        self.wire.script[cmd+"\n"] = [(cmd+"\r\n"+reply.text.replace("\n","\r\n")+"\r\n").encode()+self.prompt]
        return self.ssh.run_response(name, **kw)


class DesktopFixture:
    def configure(self, stack, *, approvals=True):
        tmp = tempfile.TemporaryDirectory()
        stack.callback(tmp.cleanup)
        root = Path(tmp.name) / "desktop"
        self.profile = p = DeviceProfile("WLC-1","192.0.2.1","fixture-reader")
        self.shell = Session()
        self.now = self.base = int(time.time()) - 10
        self.config = root / "config"
        self.config.mkdir(parents=True)
        if approvals:
            cfg = Config(root,"desktop","desktop",root/"unused",(Target(p.id,p.host,p.username,root/"unused"),))
            common = dict(version=1,enabled=True,site="desktop")
            grant = dict(controller=p.id,approved_at=self.now-60,valid_until=self.now+3600,reviewed_by="fixture")
            def write(name, contract, checks, extra, **fields):
                item = dict(grant,checks=dict.fromkeys(checks,True),**extra)
                (self.config/name).write_text(json.dumps(dict(common,contract=contract,controllers=[item],**fields)),encoding="utf8")
            write("radio-validation.json","aos8-radio-v1",CHECKS,
                  dict(ip=p.host,model="Fixture",firmware="8.10.0.0",host_key=self.shell.fingerprint))
            radios = load_approvals(cfg)
            write("client-validation.json","aos8-client-table-v1",CLIENT_CHECKS,
                  dict(radio_tag=radios[p.id].tag,automatic=True))
            client = load_client_approvals(cfg,radios)[p.id]
            write("ap-focus.json","aos8-ap-focus-v1",
                  ["selected_ap_only","read_only_permission","poll_budget","privacy_approval"],
                  dict(client_tag=client.tag),direction=None,
                  poll=dict(per_controller=1,max_targets=2,cadence=60,max_gap=180,max_duration=3600,
                            rf_skew=30,slow_after=10,backoff=120))
        profiles = Profiles(root)
        profiles.save(p,"",False)
        # Normal desktop SSH pins the key at first connection, independent of a field manifest.
        with profiles._database() as db:
            db.execute("INSERT INTO ssh_host_keys(host, port, fingerprint) VALUES(?,22,?)",
                       (p.host, self.shell.fingerprint))
        self.web = DeviceWeb(profiles, core_only=False)
        stack.callback(self.web.close)
        self.api = self.web.operations
        self.diag = self.api.diagnostics
        stack.callback(self.diag.close_writer)
        self.diag._usage = lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        self.stop = threading.Event()

    def start(self):
        self.diag.open_writer(self.profile)
        engine = self.diag._runtime.engine
        self.worker = engine.workers[self.profile.id]
        engine.wall = self.worker.wall = self.diag.view().clock = lambda:self.now
        for _ in range(4):
            self.round(1)
        row = self.diag.view().page()["rows"][0]
        self.token = row["ap_token"]
        self.anchor = row["id"]
        assert self.details() == []

    def round(self, seconds=61, *, commands=COMMANDS):
        self.now += seconds
        self.shell.age = self.now - self.base + 200
        started = time.monotonic()
        readings, at, attempted = collect_readings(self.shell,commands=commands,wall=lambda:self.now,continue_on_denied=True)
        return self.diag.accept(self.profile.id,self.shell,readings,at,attempted,[],None,0,
                                started=started,stopped=self.stop,supplemental=True)

    def details(self):
        return [target for command,target in self.shell.calls if command == D01]


class FocusActions(DesktopFixture):
    approvals = True
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.configure(stack, approvals=self.approvals)

    def focus(self):
        code, item = self.api.dispatch(dict(source="/api/ap-focus/start",fields={"anchor":self.anchor}))
        self.assertEqual(code,201)
        self.eid = item["id"]
        return item["measurement"]

    def read(self):
        code, item = self.api.dispatch(dict(source=f"{READ}?id={self.token}&window=300"))
        self.assertEqual(code,200)
        return item

    def measurement(self):
        return self.api.dispatch(dict(source="/api/ap-focus/detail?id="+str(self.eid)))[1]["measurement"]


class DesktopFocusTests(FocusActions, unittest.TestCase):
    def test_configured_desktop_collects_only_on_slot_and_stops_with_star(self):
        self.start()
        def radio_in_ap_detail():
            status, detail = self.api.dispatch(dict(source="/api/observations/ap?id="+self.token))
            self.assertEqual(status, 200)
            return next(r for r in detail["radios"] if r["id"] == self.anchor)
        self.assertIsNone(radio_in_ap_detail()["focus_id"])
        self.assertEqual(self.focus(),"local_provider")
        detail = radio_in_ap_detail()
        self.assertEqual(detail["focus_id"], self.eid)
        self.assertIn("focus_generation", detail)
        self.assertIsNone(self.web._ap_thread)
        self.web.poll_ap_detail()
        self.assertEqual(self.read()["phase"],"waiting")
        self.assertEqual(self.details(),[])
        self.round()
        self.assertEqual(self.details(),[self.shell.ap])
        self.assertEqual(self.shell.wire.sent.count(D01+" ap-name "+self.shell.ap+"\n"),1)
        self.assertEqual(self.read()["phase"],"first_sample")
        self.round(1)
        self.assertEqual(len(self.details()),1)
        self.round()
        item = self.read()
        self.assertEqual(item["phase"],"measured")
        self.assertIsNone(item["rf"])
        self.assertIsNone(item["traffic"]["total_bytes"])
        self.assertIn("packet_activity",{r["state"] for r in item["traffic"]["devices"]})
        self.assertNotIn("02:00:",json.dumps(item))
        self.assertEqual(self.api.dispatch(dict(source="/api/ap-focus/end",fields={"id":str(self.eid)}))[0],200)
        self.assertIsNone(radio_in_ap_detail()["focus_id"])
        self.round()
        self.assertEqual(len(self.details()),2)

    def test_optional_policy_without_direction_uses_ap_convention(self):
        self.shell.byte_counters = True
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        self.round()
        self.round()
        window = self.read()["traffic"]["simultaneous"]
        top = window["ranks"][0]
        self.assertEqual((window["direction_basis"], top["up"], top["down"]), ("aos8_ap", 0.16, 6.4))

    def test_explicit_site_direction_takes_precedence(self):
        path = self.config / "ap-focus.json"
        policy = json.loads(path.read_text(encoding="utf8"))
        policy["direction"] = "rx_down"
        policy["controllers"][0]["checks"]["byte_direction"] = True
        path.write_text(json.dumps(policy), encoding="utf8")
        self.shell.byte_counters = True
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        self.round()
        self.round()
        window = self.read()["traffic"]["simultaneous"]
        top = window["ranks"][0]
        self.assertEqual((window["direction_basis"], top["up"], top["down"]), ("configured", 6.4, 0.16))

    def test_explicit_opt_out_keeps_record_only_mode(self):
        (self.config/"ap-focus.json").write_text('{"version":1,"enabled":false}',encoding="utf8")
        self.start()
        self.assertEqual(self.focus(),"not_available")
        self.assertFalse(self.read()["enabled"])
        self.round()
        self.assertEqual(self.details(),[])

    def test_revoked_approval_disables_existing_episode(self):
        self.start()
        self.assertEqual(self.focus(),"local_provider")
        (self.config/"client-validation.json").unlink()
        self.assertEqual(self.measurement(),"not_available")
        self.round()
        self.assertEqual(self.details(),[])

    def test_disconnect_reconnect_requires_a_new_designation(self):
        self.start()
        self.assertEqual(self.focus(),"local_provider")
        self.diag.disconnect(self.profile.id,self.shell)
        self.assertEqual(self.measurement(),"not_available")
        self.shell = Session()
        self.round()
        self.assertEqual(self.details(),[])
        self.assertEqual(self.measurement(),"not_available")

    def test_cancelled_detail_is_not_exposed_by_focus_history(self):
        self.start()
        self.assertEqual(self.focus(),"local_provider")
        generation = self.read()["generation"]
        self.api.dispatch(dict(source=CANCEL,fields=dict(id=self.token,generation=str(generation))))
        self.assertEqual(self.measurement(),"not_available")
        self.round()
        self.assertEqual(self.details(),[])

    def test_stale_tab_cannot_cancel_after_writer_restart(self):
        from awqm.ap_detail_host import DESIGNATE
        self.start()
        first = self.api.dispatch(dict(source=DESIGNATE, fields=dict(id=self.token)))[1]
        self.diag.close_writer()
        self.shell = Session()
        self.start()
        second = self.api.dispatch(dict(source=DESIGNATE, fields=dict(id=self.token)))[1]
        code, _ = self.api.dispatch(dict(source=CANCEL, fields=dict(id=self.token,generation=str(first["generation"]))))
        self.assertEqual(code,409)
        self.assertEqual(self.read()["generation"],second["generation"])

    def test_observed_revocation_cannot_resume_after_file_restore(self):
        self.start()
        self.focus()
        path = self.config/"ap-focus.json"
        original = path.read_bytes()
        path.unlink()
        self.assertEqual(self.measurement(),"not_available")
        path.write_bytes(original)
        self.round()
        self.assertEqual(self.measurement(),"not_available")
        self.assertEqual(self.details(),[])

    def test_periodic_version_after_radio_waits_for_next_radio(self):
        self.start()
        self.focus()
        self.round()
        self.worker.schedule.due["show version"] = 0
        run = self.shell.run_response
        def advance(name, **kwargs):
            if name == "show version":
                self.now += 1
            return run(name, **kwargs)
        self.shell.run_response = advance
        self.round()
        self.assertGreater(self.worker.latest["show version"].observed_at,
                           self.worker.latest["show ap radio-summary"].observed_at)
        self.assertEqual(len(self.details()),1)
        self.round()
        self.assertEqual(len(self.details()),2)
        self.assertEqual(self.measurement(),"local_provider")

    def test_session_change_during_star_cannot_leave_an_orphan(self):
        self.start()
        host = self.web.ap_detail
        resolve = host.active_receipt
        def reconnect(token):
            old = resolve(token)
            self.diag.disconnect(self.profile.id,self.shell)
            self.shell = Session()
            for _ in range(3):
                self.round(1)
            return old
        host.active_receipt = reconnect
        code, _ = self.api.dispatch(dict(source="/api/ap-focus/start",fields={"anchor":self.anchor}))
        self.assertEqual(code,403)
        self.assertEqual(host.policy_view()["active"],0)
        self.round()
        self.assertEqual(self.details(),[])

    def test_stop_while_command_in_flight_discards_reply(self):
        self.start()
        self.focus()
        run = self.shell.run_response
        def cancel(name, **kwargs):
            if name == D01:
                self.api.dispatch(dict(source="/api/ap-focus/end",fields={"id":str(self.eid)}))
            return run(name, **kwargs)
        self.shell.run_response = cancel
        self.round()
        self.assertEqual(self.details(),[self.shell.ap])
        self.assertEqual(self.read()["phase"],"before_detail")
        self.round()
        self.assertEqual(len(self.details()),1)

    def test_normal_slot_refreshes_older_association_and_bss_in_memory_only(self):
        self.start()
        self.focus()
        before = len(self.shell.calls)
        u01, b01 = "show ap association", "show ap bss-table"
        cached = self.worker.latest[u01], self.worker.latest[b01]
        self.round(commands=COMMANDS[:2])
        self.assertEqual(self.shell.calls[before:][-3:],[(u01,None),(b01,None),(D01,self.shell.ap)])
        self.assertIs(self.worker.latest[u01],cached[0])
        self.assertIs(self.worker.latest[b01],cached[1])
        self.assertEqual(self.read()["phase"],"first_sample")
        self.round(commands=COMMANDS[:3])
        self.assertEqual(self.read()["phase"],"measured")

    def test_handoff_and_registration_change_do_not_renew_the_lease(self):
        self.start()
        self.focus()
        self.web.handoff_pending = True
        self.assertEqual(self.measurement(),"not_available")
        self.assertFalse(self.read()["enabled"])
        self.web.handoff_pending = False
        self.web.profiles.save(replace(self.profile,host="192.0.2.77"),"",False)
        self.round()
        self.assertEqual(self.details(),[])
        self.assertEqual(self.measurement(),"not_available")

    def test_durable_star_does_not_retain_closed_runtime(self):
        import gc
        import weakref
        self.start()
        self.focus()
        host = weakref.ref(self.web.ap_detail)
        self.diag.close_writer()
        gc.collect()
        self.assertIsNone(host())
        self.assertEqual(self.measurement(),"not_available")
        self.assertEqual(self.api.dispatch(dict(source="/api/ap-focus/end",fields={"id":str(self.eid)}))[0],200)


class UnconfiguredFocusTests(FocusActions, unittest.TestCase):
    approvals = False

    def test_default_star_measures_each_client_without_approvals_or_extra_commands(self):
        self.shell.byte_counters = True
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        self.round()
        first = self.read()["traffic"]
        self.assertEqual(len(first["devices"]), 8)
        self.assertTrue(all(d["down_mbps"] is d["up_mbps"] is None for d in first["devices"]))
        self.round()
        report = self.read()["traffic"]
        rates = [(d["state"], d["down_mbps"], d["up_mbps"]) for d in report["devices"]]
        self.assertCountEqual(rates, [("traffic", 6.4, 0.16), ("zero", 0, 0)]
                              + [("traffic", 1, 0.5)] * 4 + [("packet_activity", None, None)] * 2)
        window = report["simultaneous"]
        self.assertEqual((window["measured"], window["visible"], window["at"] - window["start"]), (6, 8, 61))
        self.assertEqual(report["direction_basis"], "aos8_ap")
        self.assertEqual(window["direction_basis"], "aos8_ap")
        self.assertEqual(self.details(), [self.shell.ap]*2)
        self.assertFalse(list(self.config.glob("*.json")))
        self.assertNotIn("02:00:", json.dumps(report))

    def test_fresh_install_star_reads_only_on_slot_and_never_attests(self):
        self.start()
        self.assertTrue(self.worker.field_approval.tag.startswith("auto:"))
        self.assertTrue(self.worker.client_approval.tag.startswith("auto:"))
        self.assertTrue(self.worker.manual_detail)
        self.assertEqual(self.diag.view().page()["rows"][0]["quality"], "aos8_observed")
        self.assertEqual(self.focus(), "local_provider")
        self.assertEqual(self.read()["phase"], "waiting")
        self.assertEqual(self.shell.calls.count(("show version",None)), 1)
        self.assertFalse(self.details())
        self.round()
        self.assertEqual(self.details(), [self.shell.ap])
        self.assertEqual(self.read()["phase"], "first_sample")
        self.round()
        result = self.read()
        self.assertEqual(result["phase"], "measured")
        self.assertIsNone(result["traffic"]["total_bytes"])
        self.assertIn("packet_activity", {r["state"] for r in result["traffic"]["devices"]})
        self.assertNotIn("02:00:",json.dumps(result))
        self.assertEqual(self.shell.calls.count(("show version",None)),1)
        self.assertEqual(self.api.dispatch(dict(source="/api/ap-focus/end",fields={"id":str(self.eid)}))[0],200)
        self.round()
        self.assertEqual(self.details(), [self.shell.ap]*2)
        self.assertFalse(list(self.config.glob("*.json")))

    def test_no_config_directory_and_version_cache_expires_on_the_same_slot(self):
        self.config.rmdir()
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        self.round()
        self.round(600)
        self.assertEqual(self.shell.calls.count(("show version",None)),2)
        self.assertEqual(self.details(),[self.shell.ap]*2)

    def test_opt_out_during_version_check_blocks_follow_up_reads(self):
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        run = self.shell.run_response
        def disable(name, **kw):
            reply = run(name, **kw)
            if name=="show version":
                (self.config/"ap-focus.json").write_text('{"version":1,"enabled":false}',encoding="utf8")
            return reply
        self.shell.run_response = disable
        self.round(601)  # Expire the periodic version observation before the focus read.
        self.assertFalse(self.details())
        self.assertEqual(self.measurement(), "not_available")

    def test_no_approval_never_skips_cli_denial(self):
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        run = self.shell.run_response
        def deny(name, **kw):
            reply = run(name, **kw)
            return replace(reply, text="Permission denied") if name==D01 else reply
        self.shell.run_response = deny
        self.round()
        self.assertEqual(self.read()["phase"], "error")
        self.round(121)
        self.assertEqual(self.details(), [self.shell.ap])
        self.assertIn(D01, self.worker.detail_disabled)

    def test_missing_pin_cannot_start_detail(self):
        self.start()
        with self.web.profiles._database() as db:
            db.execute("DELETE FROM ssh_host_keys")
        self.assertEqual(self.focus(), "not_available")
        self.round()
        self.assertFalse(self.details())

    def test_lost_authentication_stops_detail(self):
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        self.round()
        session = self.shell.transport.get_transport()
        session.is_authenticated = lambda:False
        self.shell.transport.get_transport = lambda:session
        self.round()
        self.assertEqual(self.details(), [self.shell.ap])
        self.assertEqual(self.measurement(), "not_available")

    def test_changed_key_blocks_first_dispatch(self):
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        with self.web.profiles._database() as db:
            db.execute("UPDATE ssh_host_keys SET fingerprint=?", ("SHA256:"+"A"*43,))
        self.round()
        self.assertFalse(self.details())
        self.assertEqual(self.measurement(), "not_available")

    def test_opt_out_after_start_never_resumes_the_old_star(self):
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        path = self.config/"ap-focus.json"
        path.write_text('{"version":1,"enabled":false}',encoding="utf8")
        self.round()
        path.unlink()
        self.round()
        self.assertFalse(self.details())
        self.assertEqual(self.measurement(), "not_available")

    def test_unsupported_os_never_reaches_client_table(self):
        self.start()
        self.assertEqual(self.focus(), "local_provider")
        run = self.shell.run_response
        def other_os(name, **kw):
            reply = run(name, **kw)
            return replace(reply, text="unsupported version") if name=="show version" else reply
        self.shell.run_response = other_os
        self.round(601)  # Expire the periodic version observation before the focus read.
        self.assertIn(("show version",None), self.shell.calls)
        self.assertFalse(self.details())
        self.assertEqual(self.read()["phase"], "error")


class ConcurrentSlotTests(unittest.TestCase):
    def test_two_controller_passes_are_independent_and_each_slot_is_serial(self):
        from awqm.ap_detail_cycle import DetailCycle, Packet, PollPolicy
        from awqm.ap_detail_evidence import AP
        from concurrent.futures import ThreadPoolExecutor
        barrier = threading.Barrier(2, timeout=5)
        jobs = {AP("group","first"):"one",AP("group","second"):"two"}
        cycle = DetailCycle(PollPolicy(1,2,60,120,900,10,5,90),None,lambda:100,
                            permitted=lambda ap,wlc:jobs[ap] == wlc)
        for ap,wlc in jobs.items():
            cycle.designate(ap,wlc,"manual")
        def collect(slot):
            def read(ap,wlc,generation):
                self.assertEqual(wlc,slot)
                self.assertTrue(cycle.current(ap,wlc,generation))
                barrier.wait()
                cycle.tick(controller=slot,slot_reader=lambda *_:self.fail("reentrant read"))
                return Packet(100,(),None,(),False,frozenset(),(0,0))
            cycle.tick(controller=slot,slot_reader=read)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(collect,jobs.values()))
        for ap,wlc in jobs.items():
            self.assertEqual(cycle.view(ap,60,controller=wlc)["phase"],"first_sample")
