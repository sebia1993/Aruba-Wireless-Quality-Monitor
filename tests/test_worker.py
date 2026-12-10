import unittest
from awqm.worker import ControllerWorker, ClusterWorkers
from test_aos8 import sample

class Clock:
    def __init__(self):self.t=0
    def now(self):return self.t

class Session:
    def __init__(self,responses):
        self.responses=responses;self.calls=[];self.closed=False
    def open(self):pass
    def run(self,name,timeout=30):
        self.calls.append(name)
        result=self.responses[name]
        if isinstance(result,Exception):raise result
        return result
    def close(self):self.closed=True

def setup():
    inv,active,radio,assoc=sample()
    clock=Clock()
    responses={"show cpuload":"user 10%, system 10%, idle 80%",
               "show ap radio-summary":radio,"show ap database long":inv,
               "show ap active details":active,"show ap association":assoc}
    session=Session(responses)
    w=ControllerWorker("W1",lambda:session,clock.now,clock.now,mode="standard")
    return clock,session,w

class WorkerTests(unittest.TestCase):
    def test_core_only_filters_optional_polls_and_queues(self):
        clock, session, _=setup()
        opts={name:object() for name in ("neighbor_approval","station_approval","resource_approval",
                   "anchor_approval","port_approval","rf_approval","arm_approval","stats_approval",
                   "monitor_approval","cluster_peer_approval","client_approval","client_trail_approval")}
        w=ControllerWorker("W1",lambda:session,clock.now,clock.now,enable_bss=True,
                           enable_cluster=True,live_detail=True,manual_detail=True,core_only=True,**opts)
        self.assertEqual(set(w.schedule.polls),{
            "show cpuload","show ap radio-summary","show ap active details",
            "show ap database long","show ap association","show ap bss-table"})
        self.assertFalse(w.has_due_cluster_load())
        self.assertFalse(w.admits_automatic_detail("DEMO", "fixture"))
        with self.assertRaisesRegex(ValueError,"core_only"):
            w.submit_detail("test","show ap debug client-table","DEMO")
        w.tick()
        self.assertEqual(session.calls,["show cpuload"])
        self.assertIsNone(w.tick(detail_only=True))

    def test_core_only_does_not_bypass_user_table_attestation(self):
        clock, session, _=setup()
        for history,field in ((None,None),(object(),None),(None,object()),(object(),object())):
            w=ControllerWorker("W1",lambda:session,clock.now,clock.now,core_only=True,
                               history_approval=history,field_approval=field)
            self.assertEqual("show user-table" in w.schedule.polls, history is not None and field is not None)
            self.assertNotIn("show user-table standby",w.schedule.polls)

    def test_complete_pipeline(self):
        clock,session,w=setup()
        for _ in range(5):
            self.assertEqual(w.tick().status,"success")
        self.assertIsNone(w.tick())
        data=ClusterWorkers([w]).coherent()
        self.assertEqual(data["coverage"],1)
        self.assertEqual(len(data["radios"]),2)
        self.assertEqual(len(data["clients"]),1)
        clock.t=46
        self.assertIsNotNone(w.snapshot())
        clock.t=61
        w.tick();w.tick()
        snap=w.snapshot()
        self.assertIsNotNone(snap)
        self.assertEqual(snap.observed_at,61)
        self.assertEqual(snap.inventory_at,0)
        clock.t=212
        self.assertIsNone(w.snapshot())
    def test_partial_failure_is_not_empty(self):
        clock,session,w=setup()
        for _ in range(5):w.tick()
        clock.t=61
        session.responses["show ap radio-summary"]="Total Radios: 0"
        w.tick();r=w.tick()
        self.assertEqual(r.status,"parse_error")
        self.assertIn("show ap radio-summary",w.latest)
        self.assertIsNone(w.snapshot())
    def test_unsupported_disables(self):
        clock,session,w=setup()
        session.responses["show ap radio-summary"]="% Invalid command"
        w.tick()
        self.assertEqual(w.tick().status,"unsupported")
        self.assertIn("show ap radio-summary",w.disabled)
        self.assertEqual(w.schedule.due["show ap radio-summary"],float("inf"))
    def test_cpu_denied_invalidates_protection(self):
        clock,session,w=setup()
        self.assertEqual(w.tick().status,"success")
        self.assertEqual(w.schedule.protection.level,"normal")
        clock.t=31
        session.responses["show cpuload"]="Permission denied"
        self.assertEqual(w.tick().status,"permission_denied")
        self.assertEqual(w.schedule.protection.level,"unknown")
    def test_staggered_radio_slots_do_not_follow_one_workers_backoff(self):
        from awqm.scheduler import stagger_offsets
        self.assertEqual(stagger_offsets(0, 60), ())
        self.assertEqual(stagger_offsets(2, 60), (0, 30))
        self.assertEqual(stagger_offsets(4, 60), (0, 15, 30, 45))
        self.assertEqual(stagger_offsets(4, 120), (0, 30, 60, 90))
        clock = Clock()
        _, _, radio, _ = sample()
        observations = [[], [], [], []]
        missing_attempts = []

        class TimedSession(Session):
            def __init__(self, index):
                self.index = index
                super().__init__({"show cpuload": "user 10%, system 10%, idle 80%",
                                  "show ap radio-summary": radio})

            def run(self, name, timeout=30):
                if name == "show ap radio-summary":
                    observations[self.index].append(clock.t)
                return super().run(name, timeout)

        def connect(index):
            if index == 1:
                missing_attempts.append(clock.t)
                raise TimeoutError()
            return TimedSession(index)

        workers = [ControllerWorker(str(i), lambda i=i: connect(i), clock.now, clock.now,
                                    mode="standard", offset=offset)
                   for i, offset in enumerate(stagger_offsets(4, 60))]
        for worker in workers:
            for name in worker.schedule.due:
                if name not in {"show cpuload", "show ap radio-summary"}:
                    worker.disabled.add(name)
        for second in range(166):
            clock.t = second
            for worker in workers:
                worker.tick()
                worker.tick()
        self.assertEqual(observations, [[0, 60, 120], [], [30, 90, 150], [45, 105, 165]])
        self.assertGreaterEqual(len(missing_attempts), 3)
        self.assertEqual(missing_attempts[0], 15)

    def test_transport_backoff(self):
        clock,session,w=setup()
        session.responses["show cpuload"]=TimeoutError()
        self.assertEqual(w.tick().status,"transport_error")
        self.assertTrue(session.closed)
        self.assertEqual(w.next_connect,15)
        self.assertIsNone(w.tick())
    def test_reconnect_cannot_use_old_anchor(self):
        clock,session,w=setup()
        for _ in range(5):w.tick()
        clock.t=31
        session.responses["show cpuload"]=TimeoutError()
        self.assertEqual(w.tick().status,"transport_error")
        self.assertIsNone(w.snapshot())
        session.responses["show cpuload"]="user 10%, system 10%, idle 80%"
        clock.t=46
        self.assertEqual(w.tick().status,"success")
        self.assertIsNone(w.snapshot())
        for _ in range(4):w.tick()
        self.assertIsNotNone(w.snapshot())
    def test_partial_cluster_coverage(self):
        c,s,w=setup()
        for _ in range(5):w.tick()
        other=ControllerWorker("W2",lambda:Session({}),c.now,c.now)
        result=ClusterWorkers([w,other]).coherent()
        self.assertEqual((result["coverage"],result["expected"]),(1,2))

    def test_local_and_worker_share_parse_decision(self):
        from pathlib import Path
        from awqm.cli_response import CliReply, ReceiveEvidence
        from awqm.diagnostic import COMMANDS, collect_readings

        root = Path(__file__).resolve().parent / "fixtures" / "aruba_cli"
        paged_radio = (root / "radio_paged_repeat_01.txt").read_text(encoding="utf-8")
        paged_offset = paged_radio.index("\nAPs Radios information\n") + 1
        two_tables = (root / "radio_two_tables_01.txt").read_text(encoding="utf-8")
        bss_warn = (root / "bss_secondary_mismatch_warn_01.txt").read_text(encoding="utf-8")
        assoc_empty = (root / "assoc_empty_01.txt").read_text(encoding="utf-8")
        active_6g = (root / "active_6ghz_sparse_01.txt").read_text(encoding="utf-8")
        db_long = (root / "db_long_normal_01.txt").read_text(encoding="utf-8")

        class ReplySession:
            def __init__(self, replies):
                self._replies = replies
                self.closed = False

            def open(self):
                pass

            def run_response(self, name, target=None, timeout=30, idle_timeout=10):
                return self._replies[name]

            def close(self):
                self.closed = True

        def make_reply(cmd, text, offsets=()):
            return CliReply(
                text=text,
                evidence=ReceiveEvidence(
                    command_key=cmd,
                    source="ssh",
                    sequence=1,
                    received_bytes=len(text.encode("utf-8")),
                    elapsed_ms=5,
                    pager_break_offsets=offsets,
                    prompt_status="matched",
                    echo_status="matched",
                    no_paging_status="denied" if offsets else "completed_no_error",
                ),
            )

        # Case 1: paged repeated header accepted, BSS secondary mismatch warning, normal 0-row association.
        replies = {
            "show cpuload": make_reply("show cpuload", "user 10%, system 5%, idle 85%"),
            "show ap radio-summary": make_reply("show ap radio-summary", paged_radio, (paged_offset,)),
            "show ap active details": make_reply("show ap active details", active_6g),
            "show ap database long": make_reply("show ap database long", db_long),
            "show ap association": make_reply("show ap association", assoc_empty),
            "show ap bss-table": make_reply("show ap bss-table", bss_warn),
        }
        local_results, _, local_rows = collect_readings(ReplySession(replies), wall=lambda: 1700000000)
        local_by_cmd = {r["command"]: r for r in local_rows}

        clock = Clock()
        clock.t = 1700000000
        worker = ControllerWorker("W1", lambda: ReplySession(replies), clock.now, clock.now, mode="standard", enable_bss=True)
        for _ in range(6):
            worker.tick()

        for cmd, _, _ in COMMANDS:
            with self.subTest(command=cmd):
                self.assertEqual(worker.outcomes[cmd].status, "success")
                self.assertEqual(local_by_cmd[cmd]["status"], "parsed")
                self.assertEqual(worker.outcomes[cmd].data, local_results[cmd])
                for key in ("parser_contract", "reason_code", "warning_codes", "title_count",
                            "repeated_headers_accepted", "received_row_count", "declared_row_count",
                            "secondary_consistency", "page_transition_count", "prompt_status", "field_validated"):
                    self.assertEqual(worker.outcomes[cmd].diagnostics[key], local_by_cmd[cmd]["diagnostics"][key])

        # Case 2: missing counts and mixed-command blocks produce the same reason in both paths.
        for bad_name, bad_text, expected_code in (
            ("incomplete_repeat", paged_radio.replace("Total Radios:2",""), "AMBIGUOUS_TABLE_BLOCKS"),
            ("mixed_commands", two_tables, "AMBIGUOUS_TABLE_BLOCKS"),
        ):
            with self.subTest(case=bad_name):
                bad_replies = dict(replies, **{"show ap radio-summary": make_reply("show ap radio-summary", bad_text)})
                _, _, lrows = collect_readings(ReplySession(bad_replies), wall=lambda: 1700000000)
                lradio = next(r for r in lrows if r["command"] == "show ap radio-summary")
                wc = Clock()
                wc.t = 1700000000
                ww = ControllerWorker("W1", lambda: ReplySession(bad_replies), wc.now, wc.now, mode="standard")
                ww.tick()  # cpuload
                wradio = ww.tick()  # radio-summary
                self.assertEqual(lradio["reason_code"], expected_code)
                self.assertEqual(wradio.reason, expected_code)
                self.assertEqual(wradio.diagnostics["reason_code"], expected_code)
                self.assertEqual(lradio["diagnostics"]["reason_code"], expected_code)

    def test_failed_update_preserves_last_success(self):
        clock, session, w = setup()
        for _ in range(5):
            w.tick()
        original = w.latest["show ap radio-summary"]
        self.assertEqual(len(original.data), 2)
        self.assertEqual(original.observed_at, 0)

        clock.t = 61
        session.responses["show ap radio-summary"] += "\n(LAB) #show ap database long\n" + session.responses["show ap database long"]
        w.tick()  # cpuload
        failed = w.tick()  # radio-summary
        self.assertEqual(failed.status, "parse_error")
        self.assertEqual(failed.reason, "CLI_RESPONSE_MIXED")
        self.assertEqual(failed.diagnostics["reason_code"], "CLI_RESPONSE_MIXED")
        self.assertEqual(failed.diagnostics["last_success_at"], 0)
        self.assertEqual(failed.diagnostics["attempt_at"], 61)
        # Previous successful data and timestamp remain untouched (not replaced with 0 rows).
        self.assertIs(w.latest["show ap radio-summary"], original)
        self.assertEqual(len(w.latest["show ap radio-summary"].data), 2)
        self.assertIsNone(w.snapshot())
