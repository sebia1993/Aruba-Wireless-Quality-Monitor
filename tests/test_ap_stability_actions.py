"""Non-transport AP investigations and tray delivery against isolated core.db."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm import ap_stability_actions as actions
from awqm import ap_stability_cli as cli
from awqm.collector import command
from awqm.storage import Store


NOW = 1_800_000_000


def sample(i=1, **values):
    uid = f"site:02:00:00:00:{i // 256:02x}:{i % 256:02x}"
    return dict(
        dict(
            uid=uid,
            site="site",
            scope="cluster",
            name=f"AP-{i}",
            controller="w1",
            ip=f"10.0.{i // 256}.{i % 256}",
            incident=f"i-{i}",
            inspection=f"work-{i}",
            family=f"f-{i}",
            kind="STATE_DOWN",
            at=NOW,
            state="UP",
            deadline=NOW + 700000,
            risk="R1",
            severity="normal",
            mandatory=False,
            db_flags="",
            active_flags="",
        ),
        **values,
    )


RESPONSES = {
    "counters": "Reboots: 4\nBootstraps: 2\nTotal: 6\nBoots Sent: 1\nBoots Acked: 1\nCrash: N",
    "lldp": "Chassis ID: 02:11:22:33:44:55\nPort ID: GE1/1",
    "crash": "Signature: watchdog",
    "power": "Requested mW: 30000\nSupplied mW: 25000\nTemperature C: 63",
    "system": "Reason: tunnel",
}


class Gateway:
    """Only test code can supply a source of new field-unqualified responses."""

    def __init__(self, *rows, **overrides):
        self.rows = {r["uid"]: r.copy() for r in rows}
        self.config = dict(
            approved=frozenset(RESPONSES),
            role="WLC_VERIFIED",
            trusted=True,
            peer_complete=True,
            slot=True,
            budget=True,
            cpu=40,
            protected=False,
            basic_due=False,
            model="AP-535",
            aos="8.10",
        )
        self.config.update(overrides)
        self.calls = []
        self.replies = RESPONSES.copy()
        self.callback = None
        self.generation = 1
        self.ages = (0, 0)
        self.roles = "A"

    def context(self, uid, now):
        row = self.rows[uid]

        def reading(age, **item):
            return SimpleNamespace(
                status="success",
                observed_at=now - age,
                generation=self.generation,
                data=[dict(name=row["name"], ip=row["ip"], **item)],
            )

        latest = {
            "show ap active details": reading(self.ages[0], roles=self.roles),
            "show ap database long": reading(self.ages[1], mac=uid.split(":", 1)[1]),
        }
        worker = SimpleNamespace(
            latest=latest,
            outcomes=latest,
            session=True,
            blocked=False,
            maintenance_requested=False,
            schedule=SimpleNamespace(paused=False),
            generation=self.generation,
        )
        return dict(
            self.config, worker=worker, site=row["site"], controller=row["controller"], cpu_at=now
        )

    def read(self, uid, key, target):
        self.calls.append((uid, key, target))
        if self.callback:
            self.callback()
        reply = self.replies[key]
        if isinstance(reply, Exception):
            raise reply
        return f"AP: {target}\n{reply}", 1


class Contracts(unittest.TestCase):
    def test_b03_targeted_typed_evidence_and_no_transport_extension(self):
        for key, response in RESPONSES.items():
            self.assertTrue(cli.parse(key, "AP-01", f"AP: AP-01\n{response}"))
            with self.assertRaises(ValueError):
                command(cli.SOURCES[key], "AP-01")
            with self.assertRaises(ValueError):
                cli.parse(key, "AP-02", f"AP: AP-01\n{response}")
            for target in ("", "a" * 129, "ap\n", "ap|x", "ap;test", "ap\rmore", None):
                with self.assertRaises(ValueError):
                    cli.parse(key, target, response)
        for key in ("arbitrary", "port", "show ap debug counters"):
            with self.assertRaises(ValueError):
                cli.parse(key, "AP", RESPONSES["counters"])
        for bad in ("Crash: Y\nCrash: Y", "Crash: X", "Crash: Y\nToken: SECRET"):
            with self.assertRaises(ValueError):
                cli.parse("counters", "AP", f"AP: AP\n{bad}")
        with self.assertRaises(ValueError):
            cli.parse("lldp", "AP", "AP: AP\n" + RESPONSES["lldp"], 1001)

    def test_b04_categories_no_single_signal_proves_outage(self):
        for field, fact in (
            ("db_flags", "r"),
            ("active_flags", "p"),
            ("db_flags", "F"),
            ("db_flags", "T"),
            ("moved", True),
        ):
            cue = actions.causes({field: fact})[0]
            self.assertTrue(cue["next"])
            self.assertNotEqual(cue["confidence"], "높음")
        cues = actions.causes(
            dict(db_flags="rFt", exclusion="PLANNED_UPGRADE"),
            dict(port_change=True, crash=True, signature="watchdog"),
        )
        self.assertEqual(len({c["category"] for c in cues}), 6)
        self.assertEqual(
            actions.causes({"active_flags": "rT"}, {"bootstraps": 55})[0]["code"],
            "UNKNOWN_REBOOT_REASON",
        )


class Actions(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.open()
        self.configure(enabled=True)

    def open(self):
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.db = self.store.stability

    def configure(self, **changes):
        with self.db.read() as tx:
            version = tx.settings()["version"]
        self.db.configure(changes, version=version, now=NOW, actor="operator", reason="test")

    def observe(self, *rows, now=NOW):
        with self.db.write() as tx:
            for row in rows:
                uid = row["uid"]
                previous = tx.get("watermarks", uid, {})
                tx.put("watermarks", uid, row)
                actions.schedule(tx, previous, row, now)

    def request(self, row, now=NOW):
        with self.db.write() as tx:
            return actions.request(tx, row["uid"], now, "operator", f"request-at-{now}")

    def table(self, name):
        with self.db.read() as tx:
            return tx.rows(name)

    def test_c02_2000_aps_auto_off_on_only_three_and_manual(self):
        rows = [sample(i, risk="R1" if i in (10, 200, 1750) else "R0") for i in range(2000)]
        gateway = Gateway(*rows)
        self.observe(*rows)
        with self.assertRaises(PermissionError):
            self.request(rows[10])
        self.configure(deep=True)
        actions.dispatch(self.db, NOW + 180, gateway=gateway)
        self.assertEqual(gateway.calls, [])
        self.request(rows[10])
        actions.dispatch(self.db, NOW + 180, gateway=gateway)
        self.assertEqual([c[1] for c in gateway.calls], ["counters", "lldp"])
        gateway.calls.clear()
        self.configure(auto=True)
        self.observe(*rows)
        actions.dispatch(self.db, NOW + 3600, gateway=gateway)
        self.assertFalse(gateway.calls)
        promoted = [dict(r, at=NOW + 3600, risk="R2") for r in rows if r["risk"] == "R1"]
        self.observe(*promoted, now=NOW + 3600)
        actions.dispatch(self.db, NOW + 3779, gateway=gateway)
        self.assertFalse(gateway.calls)
        actions.dispatch(self.db, NOW + 3780, gateway=gateway)
        self.assertEqual({c[0] for c in gateway.calls}, {r["uid"] for r in promoted})
        self.assertEqual(len(gateway.calls), 6)

    def test_c03_promotion_crash_move_and_restart(self):
        self.configure(deep=True, auto=True)
        row = sample()
        gateway = Gateway(row)
        gateway.replies["counters"] = RESPONSES["counters"].replace("Crash: N", "Crash: Y")
        self.observe(row, row)
        with patch("awqm.ap_stability_detector.crash_evidence", create=True) as crash:
            actions.dispatch(self.db, NOW + 180, gateway=gateway)
            crash.assert_called_once()
        self.assertEqual([c[1] for c in gateway.calls], ["counters", "crash", "lldp"])
        self.assertEqual(len(self.table("jobs")), 1)
        self.store.close()
        self.open()
        gateway.rows[row["uid"]]["controller"] = "w2"
        moved = dict(row, controller="w2", at=NOW + 1799, risk="R2")
        self.observe(moved, now=NOW + 1799)
        actions.dispatch(self.db, NOW + 1979, gateway=gateway)
        self.assertEqual(len(gateway.calls), 3)
        actions.dispatch(self.db, NOW + 1980, gateway=gateway)
        self.assertEqual([c[1] for c in gateway.calls[3:]], ["counters", "lldp"])
        actions.dispatch(self.db, NOW + 8000, gateway=gateway)
        self.assertEqual(len(gateway.calls), 5)

    def test_c04_flood_concurrency_and_failure_count(self):
        self.configure(deep=True)
        rows = [sample(i) for i in range(11)]
        self.observe(*rows)
        gateway = Gateway(*rows)
        gateway.replies["counters"] = TimeoutError()
        for row in rows:
            self.request(row)

        def concurrent():
            gateway.callback = None
            actions.dispatch(self.db, NOW, gateway=gateway)
            self.assertEqual(len(gateway.calls), 1)

        gateway.callback = concurrent
        actions.dispatch(self.db, NOW, gateway=gateway)
        self.assertEqual(len({c[0] for c in gateway.calls}), 10)
        self.assertIn("timeout", str(self.table("jobs")))
        actions.dispatch(self.db, NOW + 599, gateway=gateway)
        self.assertEqual(len({c[0] for c in gateway.calls}), 10)
        actions.dispatch(self.db, NOW + 600, gateway=gateway)
        self.assertEqual(len({c[0] for c in gateway.calls}), 11)

    def test_c04_guards_hold_without_queries(self):
        self.configure(deep=True)
        for i, options in enumerate(
            (
                dict(cpu=70),
                dict(cpu=None),
                dict(protected=True),
                dict(role="MM_BLOCKED"),
                dict(trusted=False),
                dict(basic_due=True),
                dict(peer_complete=False),
                dict(slot=False),
                dict(budget=False),
                dict(approved=set()),
                dict(role="ROLE_UNKNOWN"),
                {},
                {},
                {},
            )
        ):
            row = sample(i)
            self.observe(row)
            self.request(row)
            gateway = Gateway(row, **options)
            if i == 11:
                gateway.ages = (151, 0)
            if i == 12:
                gateway.ages = (0, 661)
            if i == 13:
                gateway.roles = "S"
            actions.dispatch(self.db, NOW, gateway=gateway)
            self.assertFalse(gateway.calls)
        self.assertTrue(all(j["reason"] for j in self.table("jobs")))

    def test_c05_return_once_off_inflight_and_no_replay(self):
        self.configure(deep=True, auto=True)
        down = sample(state="DOWN")
        gateway = Gateway(down)
        self.observe(down)
        actions.dispatch(self.db, NOW + 180, gateway=gateway)
        self.assertFalse(gateway.calls)
        self.observe(sample(at=NOW + 600), now=NOW + 600)
        gateway.callback = lambda: self.configure(auto=False)
        actions.dispatch(self.db, NOW + 600, gateway=gateway)
        self.assertEqual(len(gateway.calls), 1)
        self.configure(auto=True)
        actions.dispatch(self.db, NOW + 3000, gateway=gateway)
        self.assertEqual(len(gateway.calls), 1)
        self.assertEqual(len(self.table("jobs")), 1)

    def test_b03_binding_change_and_bad_names(self):
        self.configure(deep=True)
        for i, name in enumerate(("", "ap|x", "ap;test", "ap\n", "a" * 129)):
            self.observe(sample(i, name=name))
            with self.assertRaises(ValueError):
                self.request(sample(i))
        row = sample(10)
        self.observe(row)
        self.request(row)
        gateway = Gateway(row)
        gateway.callback = lambda: setattr(gateway, "generation", 2)
        actions.dispatch(self.db, NOW, gateway=gateway)
        self.assertEqual(len(gateway.calls), 1)
        self.assertFalse(self.table("evidence"))
        self.assertIn("binding", self.table("jobs")[0]["reason"])

    def test_b03_denied_and_unsupported_no_retry_until_new_session(self):
        self.configure(deep=True)
        row = sample()
        self.observe(row)
        gateway = Gateway(row)
        gateway.replies.update(counters="% Permission denied", lldp="% Invalid command")
        self.request(row)
        actions.dispatch(self.db, NOW, gateway=gateway)
        self.assertIn("denied", str(self.table("jobs")))
        self.assertIn("unsupported", str(self.table("jobs")))
        self.request(row, NOW + 60)
        actions.dispatch(self.db, NOW + 60, gateway=gateway)
        self.assertEqual(len(gateway.calls), 2)
        gateway.generation += 1
        self.request(row, NOW + 120)
        actions.dispatch(self.db, NOW + 120, gateway=gateway)
        self.assertEqual(len(gateway.calls), 4)

    def test_b04_field_gate_and_port_reuse(self):
        self.configure(deep=True, auto=True)
        row = sample()
        self.observe(row)
        actions.dispatch(
            self.db,
            NOW + 180,
            port_lookup=lambda uid, now: dict(
                uid=uid,
                controller="w1",
                approved=True,
                verified=True,
                at=NOW + 100,
                port_change=True,
                link_errors=1,
                secret="NEVER",
            ),
        )
        self.assertIn("field", self.table("jobs")[0]["reason"])
        self.assertNotIn("NEVER", str(self.table("evidence")))
        self.assertTrue(self.table("evidence")[0]["port_change"])

    def test_b04_power_model_system_and_manual_cooldown(self):
        self.configure(deep=True)
        row = sample(db_flags="r")
        self.observe(row)
        gateway = Gateway(row, model="AP-515")
        self.request(row)
        actions.dispatch(self.db, NOW, gateway=gateway)
        self.request(row, NOW + 59)
        actions.dispatch(self.db, NOW + 59, gateway=gateway)
        self.assertEqual([c[1] for c in gateway.calls], ["counters", "lldp"])
        self.assertIn("unsupported", str(self.table("jobs")))
        gateway.config["model"] = "AP-535"
        actions.dispatch(self.db, NOW + 60, gateway=gateway)
        self.assertEqual([c[1] for c in gateway.calls], ["counters", "lldp", "power"])

    def test_b05_7_days_shadow_urge_recovery_12h_24h_restart(self):
        messages = []

        def tick(seconds):
            actions.dispatch(self.db, NOW + seconds, publish=lambda text: not messages.append(text))

        row = sample(state="DOWN", severity="warning", risk="R2", mandatory=True)
        self.observe(row)
        tick(180)
        self.configure(shadow=False, tray=True)
        tick(300)
        self.assertFalse(messages)
        urgent = dict(row, at=NOW + 600, severity="urgent")
        self.observe(urgent, now=NOW + 600)
        tick(600)
        self.assertEqual(len(messages), 1)
        self.store.close()
        self.open()
        tick(601)
        self.assertEqual(len(messages), 1)
        for day in range(1, 8):
            tick(day * 86400 + 600)
        self.assertEqual(len(messages), 2)
        recovered = dict(
            urgent,
            state="UP",
            risk="R0",
            mandatory=False,
            severity="normal",
            at=NOW + 610000,
            recovered_at=NOW + 610000,
        )
        self.observe(recovered, now=NOW + 610000)
        tick(610000)
        self.assertEqual(len(messages), 3)
        self.assertIn("복구", messages[-1])
        self.observe(dict(row, incident="new", at=NOW + 610001), now=NOW + 610001)
        tick(610200)
        self.assertEqual(len(messages), 4)
        self.observe(dict(row, incident="third", at=NOW + 611000), now=NOW + 611000)
        tick(611200)
        self.assertEqual(len(messages), 4)
        self.observe(dict(urgent, incident="third", at=NOW + 611300), now=NOW + 611300)
        tick(611300)
        self.assertEqual(len(messages), 5)

    def test_b05_batch_snooze_and_ack(self):
        self.configure(shadow=False, tray=True)
        messages = []

        def tick(seconds):
            actions.dispatch(self.db, NOW + seconds, publish=lambda text: not messages.append(text))

        with self.db.write() as tx:
            tx.put("inspections", "work-1", dict(at=NOW, snooze_until=NOW + 7200, state="open"))
            tx.put("inspections", "work-2", dict(at=NOW, state="ack"))
        self.observe(sample(), sample(2), sample(3))
        tick(179)
        self.assertFalse(messages)
        tick(180)
        self.assertEqual(len(messages), 1)
        self.assertNotIn("AP-1", messages[0])
        tick(7200)
        self.assertIn("AP-1", messages[1])
        tick(90000)
        self.assertNotIn("AP-2", messages[-1])

    def test_tray_metrics_distinguish_reconnections_from_completed_work(self):
        from awqm.ap_stability_alerts import _text

        row = sample(1, state="DOWN", severity="urgent")
        row["metrics"] = {"60m": {"occurrences": 3, "cycles": 1}}
        text = _text(row, "alert", 4)
        self.assertIn("최근 60분간 연결 끊김·가동시간 초기화 3건 · 재연결 1회", text)
        self.assertNotIn("완료", text)
        row["metrics"]["60m"] = {"occurrences": 0, "cycles": 0}
        self.assertIn("0건 · 재연결 0회", _text(row, "alert", 4))
        row["metrics"]["60m"]["cycles"] = None
        self.assertNotIn("재연결", _text(row, "alert", 4))

    def test_b05_common_parent_and_stale_suppress(self):
        self.configure(shadow=False, tray=True, deep=True, auto=True)
        rows = [sample(i, common="parent", severity="urgent", state="DOWN") for i in range(3)]
        self.observe(*rows, sample(4, deadline=NOW + 120))
        messages = []
        actions.dispatch(self.db, NOW + 180, publish=lambda t: not messages.append(t))
        self.assertEqual(len(messages), 1)
        self.assertIn("공통", messages[0])
        self.assertEqual(len([j for j in self.table("jobs") if j["uid"] in {r["uid"] for r in rows}]), 0)

    def test_u5_consent_revoked_after_reservation_blocks_pending_popup(self):
        from awqm import ap_stability_alerts as alerts

        self.configure(shadow=False, tray=True)
        self.observe(sample(1, state="DOWN", severity="urgent"))
        reserve = alerts._reserve

        def reserve_then_revoke(stability, now):
            batches = reserve(stability, now)
            self.configure(tray=False)
            return batches

        messages = []
        with patch.object(alerts, "_reserve", side_effect=reserve_then_revoke):
            alerts.deliver(self.db, NOW + 180, lambda text: not messages.append(text))
        self.assertEqual(messages, [])
        with self.db.read() as tx:
            notices = tx.rows("notifications", uid=sample(1)["uid"])
        self.assertEqual([(n["state"], n["reason"]) for n in notices],
                         [("suppressed", "shadow_or_no_consent")])

    def test_u5_restart_does_not_emit_previous_pending_or_uncertain_alerts(self):
        from awqm import ap_stability_alerts as alerts

        self.configure(shadow=False, tray=True)
        with patch.object(alerts,"_TRAY_PROCESS","fixture-original",create=True):
            self.observe(sample(1,state="DOWN",severity="warning"),sample(2,state="DOWN",severity="warning"))
            with self.db.write() as tx:
                uncertain=tx.rows("notifications",uid=sample(2)["uid"])[0]
                tx.put("notifications",uncertain["key"],dict(uncertain,state="sending"))
        self.store.close()
        self.open()
        messages=[]
        with patch.object(alerts,"_TRAY_PROCESS","fixture-restarted",create=True):
            alerts.deliver(self.db,NOW+180,lambda text:not messages.append(text))
            self.assertEqual(messages,[])
            with self.db.read() as tx:
                stale=tx.rows("notifications",uid=sample(1)["uid"])[0]
                self.assertEqual((stale["state"],stale["reason"]),("suppressed","process_restarted"))
                self.assertEqual(tx.get("notifications",uncertain["key"])["state"],"sending")
            self.observe(sample(3,at=NOW+181,state="DOWN",severity="urgent"),now=NOW+181)
            alerts.deliver(self.db,NOW+181,lambda text:not messages.append(text))
            alerts.deliver(self.db,NOW+182,lambda text:not messages.append(text))
        self.assertEqual(len(messages),1)
        self.assertIn("AP-3",messages[0])

    def test_b05_deadline_gap_suppresses_and_no_warning_replay(self):
        self.configure(shadow=False, tray=True)
        messages = []

        def tick(seconds):
            actions.dispatch(self.db, NOW + seconds, publish=lambda t: not messages.append(t))

        first = sample(state="DOWN", severity="warning", risk="R1")
        self.observe(first)
        self.observe(dict(first, at=NOW + 60, state="UP", severity="normal"), now=NOW + 60)
        tick(180)
        self.assertEqual(len(messages), 1)
        self.assertIn("현재 UP", messages[0])
        self.assertNotIn("DOWN 경고", messages[0])
        self.observe(dict(first, at=NOW + 240, state="UNKNOWN", severity="normal"), now=NOW + 240)
        tick(86400 + 180)
        self.assertEqual(len(messages), 1)

    def test_b05_detector_parent_single_approval_and_confirmed_recovery(self):
        from awqm.ap_stability_detector import evaluate, confirm_common

        self.configure(shadow=False, tray=True, auto=True, deep=True)
        messages = []

        def poll(seconds, state):
            with self.db.write() as tx:
                marks = evaluate(
                    tx,
                    [
                        sample(
                            i, state=state, interval=600, at=NOW + seconds, controller_total=5, group="g"
                        )
                        for i in range(5)
                    ],
                    NOW + seconds,
                )
            return marks

        def tick(seconds):
            actions.dispatch(self.db, NOW + seconds, publish=lambda t: not messages.append(t))

        poll(0, "UP")
        parent = poll(600, "DOWN")[0]["common_candidate"]
        with self.db.write() as tx:
            confirm_common(tx, parent, NOW + 601, "operator", "verified")
        tick(601)
        self.assertEqual(len(messages), 1)
        self.assertIn("AP 5대", messages[0])
        self.assertIn("공통 원인 미확인", messages[0])
        self.assertIn("KST", messages[0])
        self.assertNotIn("장애 관리", messages[0])
        for t in (1200, 1800, 2400):
            poll(t, "DOWN")
            tick(t)
        self.assertEqual(len(messages), 1)
        for t in (3000, 3600, 4200):
            poll(t, "UP")
            tick(t)
        self.assertEqual(len(messages), 2)
        self.assertIn("복구", messages[-1])
        self.assertFalse(self.table("jobs"))

    def test_c05_policy_cancel_before_send_and_session_role_tokens(self):
        self.configure(deep=True, auto=True)
        row = sample()
        gateway = Gateway(row)
        gateway.roles = "STANDBY"
        self.observe(row)
        actions.dispatch(self.db, NOW + 180, gateway=gateway)
        self.assertFalse(gateway.calls)
        self.configure(auto=False)
        self.configure(auto=True)
        gateway.roles = "A"
        actions.dispatch(self.db, NOW + 600, gateway=gateway)
        self.assertFalse(gateway.calls)
        self.assertEqual(self.table("jobs")[0]["state"], "cancelled")

    def test_b03_offline_hold_and_optional_d07_counter(self):
        self.configure(deep=True)
        row = sample()
        self.observe(row)
        self.request(row)
        actions.dispatch(
            self.db,
            NOW,
            port_lookup=lambda uid, now: dict(
                uid=uid, controller="w1", approved=True, verified=True, at=NOW, port_change=False
            ),
        )
        self.assertEqual(len(self.table("evidence")), 1)
        self.assertIsNone(self.table("evidence")[0].get("link_errors"))
        self.assertEqual(self.table("jobs")[0]["reason"], "field_approval")

    def test_b03_budget_rechecked_only_manual_support_and_field_floor(self):
        self.configure(deep=True, auto=True)
        row = sample(db_flags="r")
        gateway = Gateway(row, support_case=True, aos="8.5")
        self.observe(row)
        actions.dispatch(self.db, NOW + 180, gateway=gateway)
        self.assertEqual([c[1] for c in gateway.calls], ["counters", "lldp"])
        self.request(row, NOW + 800)
        actions.dispatch(self.db, NOW + 800, gateway=gateway)
        self.assertEqual([c[1] for c in gateway.calls[2:]], ["counters", "lldp", "system"])
        gateway.callback = lambda: gateway.config.update(cpu=70)
        self.request(row, NOW + 1600)
        actions.dispatch(self.db, NOW + 1600, gateway=gateway)
        self.assertEqual(len(gateway.calls), 6)
        self.assertIn("cpu_protection", str(self.table("jobs")))
