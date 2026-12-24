"""Synthetic parser -> Desktop Hang ledger -> timer -> native alert API."""
from dataclasses import replace
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from awqm.cli_response import CliReply, ParseContext, ReceiveEvidence
from awqm.desktop_app import DesktopWindow
from awqm.device_profiles import DeviceProfile, Profiles
from awqm.device_web import DeviceWeb
from awqm.engine import Engine
from awqm.hang_detection import PassiveMonitor
from awqm.hang_observations import ACTIVE, INVENTORY, RADIO
from awqm.service_config import HangPolicy
from awqm.storage import Store
from awqm.worker import ControllerWorker, PARSERS
from test_aos8 import table


OWNER = "192.0.2.1"


def replies(missing):
    identities = [(f"LAB-AP-{i}", f"192.0.2.{10+i}", f"02:00:00:00:00:{10+i:02x}")
                  for i in range(3)]
    yield INVENTORY, table("AP Database",
        ["Name", "Group", "AP Type", "IP Address", "Status", "Switch IP", "Wired MAC Address"],
        [[name, "demo", "535", address, "Up 1d", OWNER, wired]
         for name, address, wired in identities], "Total APs:3")
    yield ACTIVE, table("Active AP Table",
        ["Name", "IP Address", "Cluster Role", "Radio 0 Band Ch/EIRP/MaxEIRP/Clients",
         "Radio 1 Band Ch/EIRP/MaxEIRP/Clients"],
        [[name, address, "A", "AP:5GHz-HE:44+/18/24/12", "AP:2.4GHz-HE:6/12/20/4"]
         for name, address, _ in identities], "Num APs:3")
    radios = [[name, "demo", "535", address, band, channel, "18/24", "-94/ 91/ 5",
               "1/2/3/4/5/6", "0/0/0/0/0/0", "0/0/0/0/0/0"]
              for i, (name, address, _) in enumerate(identities)
              for band, channel in (("5", "AP:44+"), ("2.4", "AP:6"))
              if band == "5" or i not in missing]
    yield RADIO, table("APs Radios information",
        ["Name","Group","AP Type","IP Address","Band","Mode","EIRP/MaxEIRP","NF/U/I","TD","TM","TC"],
        radios, f"Total Radios:{len(radios)}")


class DesktopHangAlertPath(TestCase):
    def test_parsed_radio_signal_publishes_only_eligible_unexpired_incident(self):
        tmp = self.enterContext(TemporaryDirectory())
        store = self.enterContext(Store(Path(tmp) / "observations", recover=False))
        profiles = Profiles(Path(tmp) / "desktop")
        device = DeviceWeb(profiles)
        self.addCleanup(device.close)
        diagnostics = device.operations.diagnostics
        now = [1_800_000_000]
        policy = [HangPolicy(enabled=True, mode="shadow")]
        worker = ControllerWorker("W1", Mock(), clock=lambda: now[0], wall=lambda: now[0], mode="standard")
        worker.session = Mock()
        idle_transport = worker.session
        detector = PassiveMonitor(store, {"W1": OWNER}, lambda: policy[0])
        detector.alert_publish = diagnostics.hang_publish
        engine = Engine([worker], store, site="test", clock=lambda: now[0],
                        wall=lambda: now[0], hang_detector=detector)
        self.addCleanup(engine.close)

        window = object.__new__(DesktopWindow)
        window.dashboard = SimpleNamespace(devices=device)
        window._shutting_down = False
        window.manager = window.panels = window._tray_sync = None
        window._sync_tray = Mock()
        window.tray_icon = Mock(registered=True)
        window.tray_icon.show_alert.return_value = True
        window.open = Mock()  # native-launch boundary, not a device action

        def round(missing):
            readings = []
            for cmd, body in replies(missing):
                context = ParseContext.from_reply(CliReply(body, ReceiveEvidence(
                    cmd, source="ssh", sequence=now[0], prompt_status="matched")))
                readings.append(worker._record(cmd, "success", PARSERS[cmd](body, context=context),
                    diagnostics=context.diagnostics.to_dict(), run_id=str(now[0])))
            engine._accept_frame("W1", (readings[-1], None, None, None, None, None))
            self.assertFalse(engine.hang_errors)
            now[0] += 60

        os_modules = {name: SimpleNamespace() for name in ("win32event", "win32gui", "win32process")}
        with patch("awqm.hang_roles.confirmed_md", return_value=(OWNER, "synthetic")), \
                patch.dict("sys.modules", os_modules), \
                patch("awqm.device_web.time.time", side_effect=lambda: now[0]):
            device.alerts_enabled = True
            for missing in ((), (), (0,), (0,), (0,), (0,)):
                round(missing)
            # Shadow mode records the incident but does not enqueue a balloon.
            first = store.hang.list_incidents()[0]
            self.assertEqual(first["stage"], "SUSTAINED")
            window.tick()
            window.tray_icon.show_alert.assert_not_called()

            policy[0] = replace(policy[0], mode="alert")
            round((0,))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 1)
            text = window.tray_icon.show_alert.call_args.args[1]
            self.assertIn("Radio/BSSID 관측 소실", text)
            self.assertIn("대상 AP 1대", text)
            self.assertIn("KST", text)
            self.assertRegex(window._last_balloon_fragment, r"^hang_incident=[a-f0-9]{32}&ap=$")
            self.assertEqual(window._last_balloon_fragment.split("&", 1)[0].split("=", 1)[1], first["incident_id"])
            window._open_balloon_deep_link()
            window.open.assert_called_once_with(hang_incident=first["incident_id"])
            self.assertIsNone(window._last_balloon_fragment)
            for _ in range(4):
                round((0, 1))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)
            self.assertNotIn(first["incident_id"], window._last_balloon_fragment)
            round((0, 1))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)

            for _ in range(4):
                round((0, 1, 2))
            now[0] += 1  # step beyond the third notice's 60s TTL
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)
            device.alerts_enabled = False
            now[0] += 1800
            for _ in range(4):
                round((0, 1, 2))
            window.tick()
            self.assertEqual(window.tray_icon.show_alert.call_count, 2)
            self.assertFalse(device._stability_notices)
            self.assertEqual(len(store.hang.list_incidents()), 3)
            self.assertFalse(re.search(r"192\.0\.2\.|02:00:00:|LAB-AP",
                repr(window.tray_icon.show_alert.call_args_list)))
        worker.session_factory.assert_not_called()
        self.assertFalse(any(call[0].startswith("run") for call in idle_transport.mock_calls))

    def test_masked_tray_projects_only_allowlisted_reason_and_verified_count(self):
        from awqm.hang_investigation import build_hang_balloon_payload

        source = dict(masked_tray=True, incident_id="a"*32, observed_at=1_800_000_000,
                      ap_name="PRIVATE-NAME", owner_wlc_id="PRIVATE-HOST",
                      physical_ap_id="PRIVATE-ID", evidence_summary="PRIVATE-EVIDENCE",
                      observed_clients=6, symptom_type="comm_stall")
        masked = build_hang_balloon_payload(source)
        self.assertNotIn("PRIVATE", repr(masked))
        self.assertIn("기존 단말 송수신 정체 · 정체 관측 6대", masked["text"])
        self.assertIn("KST", masked["text"])
        self.assertEqual(masked["deep_link_fragment"],"hang_incident="+"a"*32+"&ap=")
        invalid = build_hang_balloon_payload(dict(source, observed_clients=True,
                                                 observed_at=10**100, symptom_type="PRIVATE",
                                                 incident_id="a"*16+"!"+"a"*16))
        self.assertEqual(invalid["deep_link_fragment"],"ap=")
        self.assertIn("시각 미확인",invalid["text"])
        self.assertNotIn("정체 관측",invalid["text"])
        self.assertNotIn("PRIVATE",repr(invalid))

    def test_rejected_native_balloon_cannot_replace_the_current_read_only_link(self):
        window = object.__new__(DesktopWindow)
        window.dashboard = SimpleNamespace(devices=Mock())
        window.tray_icon = Mock(registered=True)
        window.tray_icon.show_alert.side_effect = (True, False, False)
        window.open = Mock()
        def hang(incident):
            return dict(kind="hang_suspect", incident_id=incident,
                        observed_at=1_800_000_000, expires_at=1_800_000_060,
                        symptom_type="join_fail")
        current = hang("a"*32)
        window.show_alert(current)
        window.show_alert(hang("b"*32))
        window.show_alert(dict(id="W1",status="수집 지연"))
        window._open_balloon_deep_link()
        window.open.assert_called_once_with(hang_incident="a"*32)
        window.dashboard.devices.note_hang_tray_accepted.assert_called_once_with(current)

    def test_recent_hang_never_falls_back_to_unrelated_service_dashboard(self):
        window = object.__new__(DesktopWindow)
        window._browser_pending = window._shutting_down = window._first_controller = False
        window.live = True
        window.url = "https://service.invalid/"
        window.dashboard = SimpleNamespace(browser_url=Mock(return_value=window.url))
        window.refresh, window.show_window, window._set_notice = Mock(), Mock(), Mock()
        with patch.dict("sys.modules", pywintypes=SimpleNamespace(), win32gui=SimpleNamespace()), \
                patch("awqm.desktop_app.threading.Thread") as launch:
            window.open(hang_incident="a"*32)
        launch.assert_not_called()
        window.show_window.assert_called_once()
        self.assertIn("로컬 대시보드",window._set_notice.call_args.args[0])

    def test_pause_resume_does_not_replay_pending_hang_notice(self):
        tmp = self.enterContext(TemporaryDirectory())
        device = DeviceWeb(Profiles(Path(tmp) / "desktop"))
        self.addCleanup(device.close)
        profile = DeviceProfile("W1", OWNER, "fixture")
        device.alerts_enabled = True
        device.monitored.add(profile.id)
        with patch("awqm.device_web.time.time", return_value=1_800_000_000), \
                patch.object(device, "_saved", return_value={"W1": profile}), \
                patch.object(device, "_ownership", return_value="idle"), \
                patch.object(device, "_begin_sequence") as resume, \
                patch.object(device, "_record_intervention"), \
                patch.object(device.monitor, "stop_all"):
            self.assertTrue(device._accept_hang_notice({
                "kind": "hang_suspect", "expires_at": 1_800_000_060,
            }))
            self.assertTrue(device._accept_stability_notice("fixture stability"))
            device.toggle_collection_pause()
            device.toggle_collection_pause()
            resume.assert_called_once_with("resume", None, targets=[profile])
            self.assertEqual([event["kind"] for event in device.poll_alerts()], ["ap_stability"])
            self.assertEqual(device.poll_alerts(), [])

    def test_t13_confirmed_down_keeps_hang_evidence_but_suppresses_second_action(self):
        from awqm.ap_stability_store import digest

        directory = self.enterContext(TemporaryDirectory())
        store = self.enterContext(Store(Path(directory)/"observations", recover=False))
        now = 1_800_000_000
        proof = (OWNER, "synthetic-trusted-fingerprint")
        worker = SimpleNamespace(instance_id="mock-owner",generation=4,controller="W1",
                                 session=object(),wall=lambda:now)
        uid = "fixture:02:00:00:00:00:10"
        generation = "mock-owner:4"
        episode = "c"*32
        store.stability.configure(dict(enabled=True, scopes=[
            dict(site="fixture",scope="east",controllers=["W1"],skew=30,uptime_verified=False),
        ]), version=0, actor="fixture", now=now-500, reason="synthetic")
        payload = dict(ap_key=uid,owner_wlc_ip=OWNER,session_gen=generation,source_cmd="AP_RADIO",
                        run_id="synthetic-radio",observed_utc=now,observation_quality="OBSERVED",
                        entry_reason="H02_RADIO_BSSID_MISSING",stage="SUSTAINED",
                        snapshot={"ap_name":"synthetic"},evidence={})
        with store.stability.write() as tx:
            tx.put("watermarks",uid,dict(uid=uid,site="fixture",scope="east",controller="W1",
                   at=now-20,deadline=now+30,state="DOWN",trusted=True,service="service",
                   generation=generation,epoch=digest(list(proof)),kind="STATE_DOWN",
                   segment="segment",incident=episode,first_down=now-20,last_down=now-20))
            tx.add("events","down",dict(uid=uid,at=now-20,kind="STATE_DOWN",weight=1,controller="W1",
                                      incident=episode,segment="segment"))
        monitor = PassiveMonitor(store,{"W1":OWNER},lambda: HangPolicy(enabled=True, mode="alert"))
        monitor.optional = Mock()
        monitor.alert_publish = Mock(return_value=True)
        with patch("awqm.hang_roles.confirmed_md_strict", return_value=proof), \
                patch.object(store.hang,"record_observations",wraps=store.hang.record_observations) as record:
            monitor._commit([payload],worker,proof,now)
        self.assertEqual(record.call_args.args[0][0]["evidence"]["connection_incident"],episode)
        monitor.optional.observe_candidate.assert_not_called()
        monitor.alert_publish.assert_not_called()
        self.assertNotIn("connection_incident", payload["evidence"])
        header = store.hang.list_incidents(ap_key=uid)[0]
        detail = store.hang.detail(header["incident_id"])
        self.assertEqual(detail["events"][0]["evidence"]["connection_incident"],episode)
        # A later Hang from a new session must not inherit the old Down link.
        new_worker = SimpleNamespace(instance_id="new-owner",generation=5,controller="W1",
                                     session=object(),wall=lambda:now+1)
        new = dict(payload,session_gen="new-owner:5",run_id="another-run",observed_utc=now+1)
        with patch("awqm.hang_roles.confirmed_md_strict", return_value=proof):
            self.assertEqual(monitor._connection_links([new],new_worker,proof,now+1),{})

    def test_t13_late_precursor_links_only_to_its_confirmed_missing_edge(self):
        from awqm.ap_stability_detector import evaluate
        from awqm.ap_stability_store import digest
        from test_ap_stability_detector import sample

        directory = self.enterContext(TemporaryDirectory())
        store = self.enterContext(Store(Path(directory)/"observations", recover=False))
        t = 1_800_000_000
        proof = (OWNER, "synthetic-trusted-fingerprint")
        generation, epoch = "mock:4", digest(list(proof))
        worker = SimpleNamespace(instance_id="mock",generation=4,controller="C",
                                 session=object(),wall=lambda:t+45)
        up = sample(0, "UP", epoch=epoch, generation=generation, trusted=True, service="service")
        uid, edge = up["uid"], "e"*64
        store.stability.configure(dict(enabled=True,shadow=False,tray=True,scopes=[
            dict(site="lab",scope="alpha",controllers=["C"],skew=30,uptime_verified=False),
        ]), version=0, actor="fixture", now=t-500, reason="synthetic")
        with store.stability.write() as tx:
            evaluate(tx,[up],t)
            mark = tx.get("watermarks",uid)
            tx.put("watermarks",uid,dict(mark,active_edge=dict(at=t+18,last=t+18,
                incident=edge,closed=False,expires=t+80,binding=["C",generation,epoch])))
            tx.add("events",digest([edge,"ACTIVE_MISSING"]),dict(uid=uid,at=t+18,kind="ACTIVE_MISSING",
                   site="lab",scope="alpha",controller="C",incident=edge,coverage_id="synthetic-active"))
            evaluate(tx,[sample(40,"DOWN",epoch=epoch,generation=generation,trusted=True,service="service")],t+40)
            episode=tx.get("watermarks",uid)["incident"]
            self.assertEqual(tx.get("watermarks",uid)["connection_episode"],edge)
        row=dict(ap_key=uid,owner_wlc_ip=OWNER,session_gen=generation,source_cmd="AP_RADIO",
                 run_id="late-unique-radio",observed_utc=t+22,observation_quality="OBSERVED",
                 entry_reason="H02_RADIO_BSSID_MISSING",stage="SUSTAINED",
                 snapshot={"ap_name":"synthetic"},evidence={})
        monitor=PassiveMonitor(store,{"C":OWNER},lambda: HangPolicy(enabled=True,mode="alert"))
        monitor.optional=Mock()
        monitor.alert_publish=Mock(return_value=True)
        with patch("awqm.hang_roles.confirmed_md_strict",return_value=proof):
            self.assertEqual(monitor._connection_links([row,dict(row,observed_utc=t+10),
                dict(row,entry_reason="H04_RADIO_ERROR"),dict(row,ap_key="lab:02:00:00:00:00:99"),
                dict(row,session_gen="old:3")],worker,proof,t+45),{0:episode})
            monitor._commit([row,row],worker,proof,t+45)
        monitor.optional.observe_candidate.assert_not_called()
        monitor.alert_publish.assert_not_called()
        header=store.hang.list_incidents(ap_key=uid)[0]
        detail=store.hang.detail(header["incident_id"])
        self.assertEqual(detail["events"][0]["evidence"]["connection_incident"],episode)
        self.assertNotIn("connection_incident",row["evidence"])

    def test_t13_preceding_hang_evidence_links_only_to_the_confirmed_same_edge(self):
        from awqm.ap_stability_detector import evaluate
        from awqm.ap_stability_store import digest
        from test_ap_stability_detector import sample

        directory = self.enterContext(TemporaryDirectory())
        store = self.enterContext(Store(Path(directory)/"observations", recover=False))
        t = 1_800_000_000
        proof = (OWNER, "synthetic-trusted-fingerprint")
        generation, epoch = "mock:4", digest(list(proof))
        worker = SimpleNamespace(instance_id="mock",generation=4,controller="C",
                                 session=object(),wall=lambda:t+30)
        up = sample(0, "UP", epoch=epoch, generation=generation, trusted=True, service="service")
        uid = up["uid"]
        edge = "d"*64
        store.stability.configure(dict(enabled=True,shadow=False,tray=True,scopes=[
            dict(site="lab",scope="alpha",controllers=["C"],skew=30,uptime_verified=False),
        ]), version=0, actor="fixture", now=t-500, reason="synthetic")
        with store.stability.write() as tx:
            evaluate(tx,[up],t)
            mark = tx.get("watermarks", uid)
            tx.put("watermarks", uid, dict(mark,active_edge=dict(at=t+18,last=t+18,
                incident=edge,closed=False,expires=t+80,binding=["C",generation,epoch])))
            tx.add("events",digest([edge,"ACTIVE_MISSING"]),dict(uid=uid,at=t+18,kind="ACTIVE_MISSING",
                site="lab",scope="alpha",controller="C",incident=edge,coverage_id="synthetic-active"))
            from awqm.ap_stability_detector import _matching_open_edge
            current = tx.get("watermarks",uid)
            self.assertIsNone(_matching_open_edge(tx,current,t+81))
            self.assertIsNone(_matching_open_edge(tx,dict(current,generation="different"),t+22))
            self.assertIsNone(_matching_open_edge(tx,dict(current,scope="other"),t+22))
        payload = dict(ap_key=uid,owner_wlc_ip=OWNER,session_gen=generation,source_cmd="AP_RADIO",
                       run_id="synthetic-radio-before",observed_utc=t+22,observation_quality="OBSERVED",
                       entry_reason="H02_RADIO_BSSID_MISSING",stage="SUSTAINED",
                       snapshot={"ap_name":"synthetic"},evidence={})
        monitor = PassiveMonitor(store,{"C":OWNER},lambda: HangPolicy(enabled=True, mode="alert"))
        monitor.alert_publish = Mock(return_value=True)
        with patch("awqm.hang_roles.confirmed_md_strict", return_value=proof):
            monitor._commit([dict(payload, observed_utc=t+10, run_id="older"), payload, payload],
                            worker,proof,t+30)
        case = store.hang.list_incidents(ap_key=uid)[0]["incident_id"]
        with store.stability.write() as tx:
            self.assertEqual(tx.rows("events",kind="HANG_EVIDENCE_LINK"), [])
            self.assertEqual(len(tx.rows("receipts",incident=edge)),1)
            self.assertEqual(tx.get("watermarks",uid)["state"],"UP")
            other = sample(35,"DOWN",n=2,epoch=epoch,generation=generation,trusted=True,service="service")
            evaluate(tx,[other],t+35)
            self.assertEqual(tx.rows("events",kind="HANG_EVIDENCE_LINK"), [])
            down = sample(40,"DOWN",epoch=epoch,generation=generation,trusted=True,service="service")
            evaluate(tx,[down],t+40)
            evaluate(tx,[sample(25,"UP",epoch=epoch,generation=generation,trusted=True,service="service"),
                         down],t+41)
            links = tx.rows("events",kind="HANG_EVIDENCE_LINK")
            self.assertEqual(len(links),1)
            self.assertEqual((links[0]["uid"],links[0]["hang_incident"],links[0]["connection_episode"]),
                             (uid,case,edge))
            self.assertEqual(links[0]["incident"],tx.get("watermarks",uid)["incident"])
            self.assertEqual(links[0]["at"],t+40)
            evaluate(tx,[sample(345,"DOWN",n=n,epoch=epoch,generation=generation,
                                trusted=True,service="service") for n in (1,2)],t+345)
        from awqm.ap_stability_alerts import deliver
        exact, fallback = Mock(return_value=True), Mock(return_value=True)
        deliver(store.stability, t+541, fallback, publish_connection=exact)
        exact.assert_called_once()
        fallback.assert_called_once()
        self.assertIn("AP-2",fallback.call_args.args[0])
        self.assertNotIn("AP-1",fallback.call_args.args[0])
        self.assertNotIn("외 1건",fallback.call_args.args[0])
        routed = exact.call_args.args[0]
        self.assertEqual((routed.incident_id,routed.down_at,routed.hang_refs),
                         (links[0]["incident"],t+40,((case,t+22),)))
        deliver(store.stability, t+542, fallback, publish_connection=exact)
        exact.assert_called_once()

        # Drive the exact ledger-derived notice through the production
        # Desktop queue, panel log, and balloon navigation, not a hand-built
        # Down event. The shell itself is a test double.
        from collections import deque
        from awqm.desktop_panels import DesktopPanels

        device = DeviceWeb(Profiles(Path(directory)/"desktop"))
        self.addCleanup(device.close)
        device.alerts_enabled = True
        panel = object.__new__(DesktopPanels)
        panel.latest_hang = None
        panel.hang_log_keys = deque(maxlen=200)
        panel.record = Mock()
        panel._sync_hang_actions = Mock()
        window = object.__new__(DesktopWindow)
        window.dashboard = SimpleNamespace(devices=device)
        window.tray_icon = Mock(registered=True)
        window.tray_icon.show_alert.return_value = True
        window.open = Mock()
        with patch("awqm.device_web.time.time", return_value=t+541):
            self.assertTrue(device._accept_connection_tray_notice(routed))
            events = device.poll_alerts()
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertEqual((event["incident_id"], event["at"]), (links[0]["incident"], t+40))
            panel.record_linked_connection_notice(event)
            panel.record_linked_connection_notice(event)
            panel.record.assert_called_once_with("AP 연결 장애 확인 · 연결된 Hang 근거", t+40)
            self.assertEqual(panel.latest_hang, (t+40, case))
            window.show_alert(event)
            window._open_balloon_deep_link()
            window.open.assert_called_once_with(hang_incident=case)
            self.assertEqual(device.poll_alerts(), [])
        self.assertEqual(store.hang.detail(case)["incident_id"], case)


    def test_t13_replaces_only_the_exact_queued_hang_with_representative_down(self):
        from awqm.ap_stability_alerts import ConnectionTrayNotice

        tmp = self.enterContext(TemporaryDirectory())
        device = DeviceWeb(Profiles(Path(tmp)/"desktop"))
        self.addCleanup(device.close)
        now = 1_800_000_000
        device.alerts_enabled = True
        hang_a = dict(kind="hang_suspect", incident_id="a"*32, observed_at=now-10,
                      expires_at=now+20)
        hang_b = dict(kind="hang_suspect", incident_id="b"*32, observed_at=now-10,
                      expires_at=now+20)
        with patch("awqm.device_web.time.time", return_value=now):
            self.assertTrue(device._accept_hang_notice(hang_a))
            self.assertTrue(device._accept_hang_notice(hang_b))
            notice = ConnectionTrayNotice("c"*32, now-5, now+20, ((hang_a["incident_id"],now-10),),"fixture down")
            self.assertTrue(device._accept_connection_tray_notice(notice))
            result = [*device.poll_alerts(), *device.poll_alerts(), *device.poll_alerts()]
        self.assertEqual([event["kind"] for event in result], ["ap_stability","hang_suspect"])
        self.assertEqual([event["incident_id"] for event in result], ["c"*32,"b"*32])
        self.assertEqual(result[0]["hang_refs"], (("a"*32,now-10),))

    def test_confirmed_down_popup_opens_only_its_unambiguous_local_evidence(self):
        now=1800000000
        event=dict(kind="ap_stability",id="AP",status="Down",incident_id="d"*32,
                   at=now-5,expires_at=now+60,hang_refs=(("a"*32,now-6),))
        window=object.__new__(DesktopWindow)
        window.tray_icon=Mock(registered=True)
        window.tray_icon.show_alert.return_value=True
        window.open=Mock()
        with patch("awqm.desktop_app.time.time",return_value=now):
            window.show_alert(event)
            window._open_balloon_deep_link()
            window.show_alert(dict(event,hang_refs=event["hang_refs"]+(("b"*32,now-7),)))
            window._open_balloon_deep_link()
        self.assertEqual([c.kwargs for c in window.open.call_args_list],[{"hang_incident":"a"*32},{}])


    def test_t13_same_hang_id_at_different_observation_does_not_hide_new_popup(self):
        from awqm.ap_stability_alerts import ConnectionTrayNotice

        tmp = self.enterContext(TemporaryDirectory())
        device = DeviceWeb(Profiles(Path(tmp)/"desktop"))
        self.addCleanup(device.close)
        now = 1_800_000_000
        device.alerts_enabled = True
        hang = dict(kind="hang_suspect", incident_id="a"*32, observed_at=now-4,
                    expires_at=now+20)
        with patch("awqm.device_web.time.time", return_value=now):
            self.assertTrue(device._accept_hang_notice(hang))
            notice = ConnectionTrayNotice("c"*32,now-2,now+20,(("a"*32,now-5),),"fixture down")
            self.assertTrue(device._accept_connection_tray_notice(notice))
            result = [*device.poll_alerts(), *device.poll_alerts()]
        self.assertEqual([event["kind"] for event in result], ["hang_suspect","ap_stability"])

    def test_t13_delivered_exact_hang_consumes_down_popup_but_failed_native_delivery_does_not(self):
        from awqm.ap_stability_alerts import ConnectionTrayNotice

        tmp = self.enterContext(TemporaryDirectory())
        device = DeviceWeb(Profiles(Path(tmp)/"desktop"))
        self.addCleanup(device.close)
        t = 1_800_000_000
        device.alerts_enabled = True
        event = dict(kind="hang_suspect", incident_id="a"*32, observed_at=t-15,expires_at=t+60)
        payload = dict(kind="hang_suspect", incident_id="b"*32, observed_at=t-12,expires_at=t+60)
        window = object.__new__(DesktopWindow)
        window.dashboard = SimpleNamespace(devices=device)
        window.tray_icon = Mock()
        window.tray_icon.show_alert.side_effect = (True,False)
        window.tray_icon.registered = True
        with patch("awqm.device_web.time.time", return_value=t):
            window.show_alert(event)
            window.show_alert(payload)
        later = t+480
        with patch("awqm.device_web.time.time", return_value=later):
            self.assertTrue(device._accept_connection_tray_notice(
                ConnectionTrayNotice("c"*32,t+30,later+20,(("a"*32,t-15),),"later linked down")))
            self.assertEqual(device.poll_alerts(),[])
            [evidence] = device.poll_linked_connection_evidence()
            self.assertEqual((evidence["incident_id"],evidence["hang_refs"]),("c"*32,(("a"*32,t-15),)))
            self.assertEqual(device.poll_linked_connection_evidence(),())
            self.assertNotIn("hang_refs",device.alert_history[0])
            self.assertTrue(device._accept_connection_tray_notice(
                ConnectionTrayNotice("d"*32,t+31,later+20,(("b"*32,t-12),),"native failure fallback")))
            [fallback] = device.poll_alerts()
            self.assertEqual(fallback["incident_id"],"d"*32)
