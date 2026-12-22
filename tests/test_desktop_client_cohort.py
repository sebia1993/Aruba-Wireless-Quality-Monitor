import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from dataclasses import replace
from tempfile import TemporaryDirectory

from awqm.ap_client_count_evidence import Receipt
from awqm.desktop_client_cohort import (
    ACTIVE, ASSOCIATION, RADIO, DesktopAttempt, DesktopScope, verify_desktop_cohort,
)
from awqm.local_capture import CaptureMetadata, CaptureStore
from awqm.local_diagnostics import _LocalStore
from awqm.model import Radio
from awqm.storage import Store
from test_ap_client_surge import APClientSurgeSourceTests, MAC


class DesktopClientCohortTests(unittest.TestCase):
    def setUp(self):
        producer = APClientSurgeSourceTests()
        self.owner = ("WLC-1", producer.host, "fixture-current-session", 1)
        self.scope = DesktopScope(self.owner, 3, "a"*32, "b"*32, "fixture:"+MAC)
        self.inventory, active, assoc = producer.fixtures(2, 700)
        radio = producer.source("radio_summary", [{
            "name": "LAB-AP-1", "ip": "192.0.2.1", "band": "5GHz", "channel": 36,
            "clients": 2, "clients_reported": True, "mode": "AP:36", "service": True,
            "utilization": 30, "interference": 2, "noise": -96,
        }], 701)
        self.attempts = tuple(DesktopAttempt(self.scope, CaptureMetadata(
            str(i)*32, self.scope.run_id, 702, "available", "same_attempt", "routine",
            command=command, transport_status="complete", parse_status="parsed",
        ), source) for i, (command, source) in enumerate(((ACTIVE, active), (ASSOCIATION, assoc), (RADIO, radio)), 1))
        self.row = Radio(self.scope.ap_id+":1", self.scope.ap_id, "LAB-AP-1",
                         self.owner[0], "5GHz", 36, 701, 30, 2, -96, 2,
                         source="aos8-cli-unvalidated", client_count_basis="radio_summary")
        root = self.enterContext(TemporaryDirectory())
        self.root = Path(root)
        self.store = self.enterContext(Store(root, mode="diagnostic"))
        self.encode = lambda row: self.store._encode(row)[2]
        self.accepted = (self.encode(self.row),)

    def verify(self, *, attempts=None, scope=None, committed=None, pending=0, now=703, accepted=None):
        return verify_desktop_cohort(
            self.scope, self.scope if scope is None else scope,
            Receipt(self.owner, "inventory-frame", self.inventory),
            self.attempts if attempts is None else attempts,
            accepted=self.accepted if accepted is None else accepted,
            committed=self.accepted if committed is None else committed,
            pending_writes=pending, now=now,
        )

    def test_same_recent_run_and_exact_durable_bytes_confirm_only_redacted_total(self):
        self.assertEqual(self.verify(), {
            "state": "confirmed", "expected_radios": 1, "total_clients": 2, "observed_at": 701,
        })

    def test_missing_scheduled_source_or_wrong_recent_receipt_never_confirms(self):
        for i in range(3):
            self.assertIsNone(self.verify(attempts=self.attempts[:i]+self.attempts[i+1:]))
            for fields in ({"run_id":"d"*32},{"relation":"previous_attempt"},{"parse_status":"partial"},
                           {"truncated":True},{"mode":"detail"},{"availability":"revoked"}):
                updated = replace(self.attempts[i], meta=replace(self.attempts[i].meta, **fields))
                self.assertIsNone(self.verify(attempts=self.attempts[:i]+(updated,)+self.attempts[i+1:]))
        self.assertIsNone(self.verify(attempts=self.attempts+(self.attempts[0],)))
        self.assertIsNone(self.verify(now=852))

    def test_owner_ap_generation_and_exact_committed_rows_cannot_be_substituted(self):
        for fields in ({"owner":("WLC-2",*self.owner[1:])},{"owner":(*self.owner[:3],2)},
                       {"identity_epoch":4},{"request_token":"e"*32},{"ap_id":"fixture:02:00:00:00:00:04"}):
            self.assertIsNone(self.verify(scope=replace(self.scope,**fields)))
        bad = replace(self.attempts[0],scope=replace(self.scope,identity_epoch=4))
        self.assertIsNone(self.verify(attempts=(bad,*self.attempts[1:])))
        for rows in ((),self.accepted*2,(self.encode(replace(self.row, observed_at=702)),),
                     (self.encode(replace(self.row, utilization=40)),)):
            self.assertIsNone(self.verify(committed=rows))
        self.assertIsNone(self.verify(pending=1))

    def test_unreported_radio_or_incomplete_radio_parser_never_confirms(self):
        record = self.attempts[-1]
        rows = [dict(record.source.rows[0],clients_reported=False)]
        radio = replace(record, source=record.source._replace(rows=rows))
        self.assertIsNone(self.verify(attempts=(*self.attempts[:2],radio)))
        diagnostics = dict(record.source.diagnostics,declared_row_count=2)
        radio = replace(record, source=record.source._replace(diagnostics=diagnostics))
        self.assertIsNone(self.verify(attempts=(*self.attempts[:2],radio)))

    def test_zero_and_complete_mismatch_stay_distinct_from_missing(self):
        producer = APClientSurgeSourceTests()
        for n, claim, state in ((0, 0, "confirmed"), (3, 2, "mismatch")):
            _, active, assoc = producer.fixtures(n, 700, claimed=claim)
            original = self.attempts[-1].source
            radio = original._replace(rows=[dict(original.rows[0],clients=claim)])
            attempts = tuple(replace(a,source=src) for a,src in zip(self.attempts,(active,assoc,radio)))
            stored = (self.encode(replace(self.row,clients=claim)),)
            out = self.verify(attempts=attempts,accepted=stored,committed=stored)
            self.assertEqual(out["state"],state)
            self.assertEqual(out["total_clients"],0 if state=="confirmed" else None)
            self.assertIsNone(self.verify(attempts=(attempts[0],attempts[-1]),accepted=stored,committed=stored))

    def test_batched_evidence_matches_single_ap_contract_and_hides_unqualified_counts(self):
        from awqm.desktop_client_cohort import verify_corroborated_batch
        producer = APClientSurgeSourceTests()
        inventory = Receipt(self.owner,"verified-inventory",self.inventory)
        for observed, claimed, expected in (
            (2,2,("confirmed",1,2,701)), (0,0,("confirmed",1,0,701)),
            (3,2,("mismatch",1,None,701)),
        ):
            _, active, assoc = producer.fixtures(observed, 700, claimed=claimed)
            original = self.attempts[-1].source
            radio = original._replace(rows=[dict(original.rows[0],clients=claimed)])
            attempts = tuple(replace(a,source=src) for a,src in zip(self.attempts,(active,assoc,radio)))
            stored = {self.scope.ap_id:(self.encode(replace(self.row,clients=claimed)),)}
            args = {"site":"fixture","now":703}
            self.assertEqual(verify_corroborated_batch(self.scope,inventory,attempts,stored,**args),
                             {self.scope.ap_id:expected})
            self.assertEqual(verify_corroborated_batch(self.scope,inventory,attempts[:-1],stored,**args), {})
            self.assertEqual(verify_corroborated_batch(self.scope,inventory,attempts,stored,site="other",now=703), {})
            self.assertEqual(verify_corroborated_batch(self.scope,inventory,attempts,stored,site="fixture",now=852), {})

    def test_true_missing_radio_count_can_be_proven_by_the_same_current_active_and_associations(self):
        from awqm.desktop_client_cohort import verify_corroborated_batch
        record = self.attempts[-1]
        missing = dict(record.source.rows[0], clients=None, clients_reported=False)
        radio = replace(record,source=record.source._replace(rows=[missing]))
        inventory = Receipt(self.owner,"verified-inventory",self.inventory)
        attempts = (*self.attempts[:2],radio)
        payload = self.encode(replace(self.row,client_count_basis="active_fallback"))
        self.assertEqual(verify_corroborated_batch(
            self.scope,inventory,attempts,{self.scope.ap_id:(payload,)},site="fixture",now=703),
            {self.scope.ap_id:("confirmed",1,2,701)})
        for wrong in (replace(self.row,clients=3),replace(self.row,utilization=99)):
            self.assertEqual(verify_corroborated_batch(
                self.scope,inventory,attempts,{self.scope.ap_id:(self.encode(wrong),)},site="fixture",now=703),{})

    def test_positive_incompatible_evidence_reaches_all_current_projections(self):
        from hashlib import sha256
        from awqm.desktop_client_cohort import verify_corroborated_batch
        from awqm.diagnostic_view import DiagnosticView
        from awqm.observations_view import ap_detail, summarize_aps

        active, association, radio = self.attempts
        current = 13*3600+19*60+58
        stale = 13*3600+16*60+10
        active, association, radio = tuple(
            replace(a, meta=replace(a.meta,captured_at=current), source=a.source._replace(at=current))
            for a in self.attempts)
        inv = Receipt(self.owner,"inventory",self.inventory._replace(at=current-300))
        missing = dict(radio.source.rows[0],clients=None,clients_reported=False)
        for attempt, reason in (
            (replace(association,source=association.source._replace(at=stale)), "association_stale"),
            (replace(association,scope=replace(self.scope,run_id="d"*32),
                     meta=replace(association.meta,run_id="d"*32)), "association_different_round"),
            (replace(association,scope=replace(self.scope,owner=(*self.owner[:3],2))),
             "association_different_owner"),
            (replace(association,meta=replace(association.meta,parse_status="unsupported")), None),
            (replace(association,source=association.source._replace(at=stale,rows=[
                dict(row,ap_name="OTHER") for row in association.source.rows])), None),
            (None,None),
        ):
            for direct in (False, True):
                with self.subTest(reason=reason,direct=direct):
                    r = radio if direct else replace(radio,source=radio.source._replace(rows=[missing]))
                    attempts = (active,attempt,r) if attempt else (active,r)
                    stored = replace(self.row, observed_at=current,
                                     client_count_basis="radio_summary" if direct else "active_fallback")
                    with TemporaryDirectory() as case_root, Store(Path(case_root),mode="diagnostic") as case_store:
                        case_store.save(stored)
                        encoded = case_store._encode(stored)[2]
                        results = verify_corroborated_batch(self.scope,inv,attempts,
                            {stored.ap_id:(encoded,)},site="fixture",now=current)
                        self.assertEqual(results, {stored.ap_id:(reason,None,None,current)} if reason else {})
                        view = DiagnosticView(case_store, lambda: current)
                        envelope = {stored.ap_id:(stored.controller,results[stored.ap_id],
                                    ((stored.radio_id,sha256(encoded.encode()).digest()),))} if results else {}
                        view.publish({}, [(stored.radio_id,current)], desktop_ap_clients=envelope)
                        [listing] = summarize_aps(view,source="desktop")["rows"]
                        for item in (listing, *(ap_detail(view,listing["id"],source="desktop",role="admin",
                                                          summary_only=summary) for summary in (False,True))):
                            reading = item["operator_reading"]
                            self.assertEqual(reading["total_clients"],2 if direct else None)
                            expected = (reason or "radio_count_unaligned") if not direct else "same_round_observed_radios"
                            self.assertEqual(reading["client_total"]["reason"],expected)
                            self.assertNotIn("fixture-current-session",repr(reading))

    def test_same_round_duplicate_is_not_a_conflicting_association(self):
        producer = APClientSurgeSourceTests()
        active, association, radio = self.attempts
        rows = association.source.rows
        for extra, state, count in (
            (dict(rows[0]), "confirmed", 2),
            (dict(rows[0], ap_name="LAB-OTHER"), "association_conflict", None),
        ):
            with self.subTest(state=state):
                source = producer.source("association", [*rows, extra], association.source.at)
                result = self.verify(attempts=(active, replace(association, source=source), radio))
                self.assertEqual(result, {
                    "state": state, "expected_radios": 1, "total_clients": count,
                    "observed_at": 701,
                })

    def test_missing_one_verified_active_radio_keeps_direct_count_partial(self):
        from hashlib import sha256
        from awqm.diagnostic_view import DiagnosticView
        from awqm.observations_view import ap_detail, summarize_aps

        producer = APClientSurgeSourceTests()
        _, active, association = producer.fixtures(16, 700, claimed=12)
        active.rows[0]["radios"].append({"radio_id":0,"band":"2.4GHz","clients":4})
        record = self.attempts[-1]
        radio = record.source._replace(rows=[dict(record.source.rows[0],clients=12)])
        attempts = tuple(replace(a,source=src) for a,src in zip(self.attempts,(active,association,radio)))
        row = replace(self.row,clients=12)
        exact = self.encode(row)
        expected = self.verify(attempts=attempts,accepted=(exact,),committed=(exact,))
        self.assertEqual(expected, {
            "state":"coverage", "expected_radios":2, "total_clients":None, "observed_at":701,
        })
        self.store.save(row)
        view = DiagnosticView(self.store, lambda: 703)
        digest = sha256(exact.encode("utf-8")).digest()
        view.publish({}, [(row.radio_id,row.observed_at)], desktop_ap_clients={
            row.ap_id:(row.controller,("coverage",2,None,701),((row.radio_id,digest),)),
        })
        [ap] = summarize_aps(view, source="desktop", band="5GHz")["rows"]
        for projection in (ap, ap_detail(view,ap["id"],source="desktop",role="admin")):
            reading = projection["operator_reading"]
            self.assertIsNone(reading["total_clients"])
            self.assertEqual(reading["partial_clients"],12)
            self.assertEqual(reading["client_total"], {"state":"partial","reason":"radio_count_missing",
                         "valid_radios":1,"expected_radios":2,"observed_at":701})
        unrelated = self.encode(replace(row, radio_id=row.ap_id+":8"))
        self.assertIsNone(self.verify(attempts=attempts,accepted=(unrelated,),committed=(unrelated,)))

    def test_publication_rechecks_exact_payload_and_complete_ap_set(self):
        from hashlib import sha256
        from awqm.diagnostic_view import DiagnosticView
        view = DiagnosticView(self.store, lambda: 703)
        self.store.save(self.row)
        key = (self.row.radio_id, self.row.observed_at)
        digest = sha256(self.accepted[0].encode("utf-8")).digest()
        proof = {self.row.ap_id:(self.row.controller, ("confirmed",1,2,key[1]), ((key[0],digest),))}
        view.publish({}, [key], desktop_ap_clients=proof)
        self.assertEqual(view._desktop_ap_clients[self.row.ap_id],
                         (self.row.controller, ("confirmed",1,2,key[1])))
        # Identical identity and timestamp, but different bytes, must not qualify.
        with self.store._db(self.root/"core.db") as db:
            db.execute("UPDATE latest SET payload=?",(self.encode(replace(self.row, clients=9)),))
        view.publish({}, [key], desktop_ap_clients=proof)
        self.assertEqual(view._desktop_ap_clients, {})
        with self.store._db(self.root/"core.db") as db:
            db.execute("UPDATE latest SET payload=?",self.accepted)
        self.store.save(replace(self.row, radio_id=self.row.ap_id+":2", observed_at=700))
        view.publish({}, [key], desktop_ap_clients=proof)
        self.assertEqual(view._desktop_ap_clients, {})

    def test_writer_snapshot_requires_complete_exact_ap_and_empty_queue(self):
        root = self.root/"desktop"
        with _LocalStore(root, mode="diagnostic") as store:
            other = "fixture:02:00:00:00:ee:ff"
            store.save(replace(self.row, ap_id=other, radio_id=other+":1"))
            self.assertIsNone(store.committed_ap_round(self.scope.ap_id,701))
            store.save(self.row)
            self.assertEqual(store.committed_ap_round(self.scope.ap_id,701),self.accepted)
            self.assertIsNone(store.committed_ap_round(self.scope.ap_id,702))
            sibling = replace(self.row, radio_id=self.scope.ap_id+":2", observed_at=700)
            store.save(sibling)
            self.assertIsNone(store.committed_ap_round(self.scope.ap_id,701))
            current = replace(sibling, observed_at=701)
            store.save(current)
            self.assertEqual(store.committed_ap_round(self.scope.ap_id,701),
                             (*self.accepted,self.encode(current)))
            with store._db(root/"core.db") as db:
                db.execute("INSERT INTO pending VALUES (?,?,?,?)",
                           (other+":1",703,self.encode(replace(self.row,observed_at=703)),0))
            self.assertIsNone(store.committed_ap_round(self.scope.ap_id,701))

    def test_canonical_writer_stage_never_qualifies_replays_or_altered_values(self):
        with _LocalStore(self.root/"stage", mode="diagnostic") as store:
            ap, observed_at = self.row.ap_id, self.row.observed_at
            with store.capture_radio_stage(observed_at) as stage:
                store.save(self.row)
                self.assertEqual(store.corroborated_ap_round(ap, observed_at, stage), self.accepted)
                site = ap.partition(":")[0]
                site_proof = store.corroborated_site_round(site, observed_at, stage)
                self.assertEqual(set(site_proof), {ap})
                self.assertEqual(site_proof[ap], ((self.row.radio_id, stage[self.row.radio_id]),))
                self.assertIsNone(store.corroborated_ap_round(ap, observed_at, dict(stage)))
                self.assertEqual(store.corroborated_site_round(site, observed_at, dict(stage)), {})
                with store._db(store.root/"core.db") as db:
                    db.execute("UPDATE latest SET payload=?", (store._encode(replace(self.row, clients=99))[2],))
                self.assertIsNone(store.corroborated_ap_round(ap, observed_at, stage))
                self.assertEqual(store.corroborated_site_round(site, observed_at, stage), {})
                with store._db(store.root/"core.db") as db:
                    db.execute("UPDATE latest SET payload=?", self.accepted)
                    db.execute("INSERT INTO pending VALUES (?,?,?,?)",
                               ("fixture:other:1",observed_at,self.accepted[0],0))
                self.assertIsNone(store.corroborated_ap_round(ap, observed_at, stage))
                self.assertEqual(store.corroborated_site_round(site, observed_at, stage), {})
                with store._db(store.root/"core.db") as db:
                    db.execute("DELETE FROM pending")
            self.assertEqual(dict(stage), {})
            self.assertIsNone(store.corroborated_ap_round(ap, observed_at, stage))
            with store.capture_radio_stage(observed_at) as replay:
                store.save(self.row)
                self.assertIsNone(store.corroborated_ap_round(ap, observed_at, replay))

    def test_prior_inventory_is_stripped_and_never_crosses_a_session(self):
        from awqm.desktop_client_cohort import desktop_inventory_identity
        captures=CaptureStore(wall=lambda:702)
        self.addCleanup(captures.close)
        cmd="show ap database long"
        scope=replace(self.scope,identity_epoch=captures.identity_epoch(self.owner[0]))
        run=captures.begin_recent(self.owner[0],scope.identity_epoch,scope.request_token)
        diag={**self.inventory.diagnostics,"source_kind":"ssh","prompt_status":"matched","command_key":cmd}
        run.receive(cmd,raw=b"fixture",normalized="fixture",status="complete",
                    page_transitions=0,prompt_seen=True,truncated=False)
        run.finish(cmd,"fixture",{"blocks":[]},diag,status="parsed")
        installed=captures.publish_recent(run)
        raw=tuple({**row,"clients":999,"unrelated_label":"do-not-persist"} for row in self.inventory.rows)
        def seal(owner=self.owner,at=700,now=702):
            return desktop_inventory_identity(self.owner,owner,captures,run,installed,raw,at,diag,now=now)
        identity=seal()
        self.assertEqual(identity.owner,self.owner)
        self.assertEqual(identity.source.rows[0]["mac"],raw[0]["mac"])
        self.assertNotIn("clients",identity.source.rows[0])
        self.assertNotIn("unrelated_label",identity.source.rows[0])
        self.assertIsNotNone(identity.current_receipt(scope,702))
        self.assertIsNone(identity.current_receipt(replace(scope,identity_epoch=scope.identity_epoch+1),702))
        self.assertIsNone(identity.current_receipt(scope,1361))
        self.assertIsNone(seal(owner=(*self.owner[:3],2)))
        self.assertIsNone(seal(owner=("WLC-2",*self.owner[1:])))
        self.assertIsNone(seal(now=1361))
        self.assertIsNone(seal(at=703))
        captures.invalidate_owner(self.owner[0])
        self.assertIsNone(seal())

    def test_local_diagnostics_retains_only_authenticated_inventory_and_drops_on_invalidation(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from awqm.local_diagnostics import LocalDiagnostics

        slot, host, instance, generation = self.owner
        captures = CaptureStore(wall=lambda: 702)
        self.addCleanup(captures.close)
        runtime = LocalDiagnostics(self.root/"data", profiles=lambda: (), core_only=True)
        self.addCleanup(runtime.close_writer)
        worker = SimpleNamespace(controller=slot, _ap_surge_host=host, instance_id=instance,
                                 generation=generation)
        session = SimpleNamespace(host_key_fingerprint="fixture-key")
        cmd = "show ap database long"
        epoch = captures.identity_epoch(slot)
        run = captures.begin_recent(slot, epoch, self.scope.request_token)
        diag = {**self.inventory.diagnostics, "source_kind":"ssh", "prompt_status":"matched",
                "command_key":cmd}
        run.receive(cmd, raw=b"fixture", normalized="fixture", status="complete",
                    page_transitions=0, prompt_seen=True)
        run.finish(cmd, "fixture", {"blocks":[]}, diag, status="parsed")
        installed = captures.publish_recent(run)
        rows = tuple({**row, "clients":999} for row in self.inventory.rows)
        attempted = [{"command":cmd, "status":"parsed", "diagnostics":diag}]
        def retain(receipt_host=host):
            runtime._remember_routine_inventory(worker, session, {cmd:rows}, {cmd:700},
                                                attempted, captures, epoch,
                                                (receipt_host, run, installed))
        def tick():
            runtime._remember_routine_inventory(worker, session, {}, {}, (), captures, epoch, None)
        with patch("awqm.local_diagnostics.time.time", return_value=702), patch(
                "awqm.local_diagnostics.fingerprint", return_value="fixture-key") as auth:
            retain("wrong-host")
            self.assertEqual(runtime._desktop_inventory, {})
            retain()
            identity = runtime._desktop_inventory[slot]
            self.assertNotIn("clients", identity.source.rows[0])
            tick()
            self.assertIs(runtime._desktop_inventory[slot], identity)
            worker.generation += 1
            tick()
            self.assertEqual(runtime._desktop_inventory, {})
            retain()
            auth.return_value = None
            tick()
            self.assertEqual(runtime._desktop_inventory, {})
            auth.return_value = "fixture-key"
            retain()
            self.assertIn(slot, runtime._desktop_inventory)
            captures.invalidate_owner(slot)
            tick()
            self.assertEqual(runtime._desktop_inventory, {})

    def test_collector_round_adapter_uses_only_current_parsed_commands(self):
        captures=CaptureStore(wall=lambda:702)
        self.addCleanup(captures.close)
        scope=replace(self.scope,identity_epoch=captures.identity_epoch(self.owner[0]))
        run=captures.begin_recent(self.owner[0],scope.identity_epoch,scope.request_token)
        scope=replace(scope,run_id=run.run_id)
        readings,stamps,attempted={},{},[]
        for item in self.attempts:
            cmd=item.meta.command
            run.receive(cmd,raw=b"fixture",normalized="fixture",status="complete",
                        page_transitions=0,prompt_seen=True,truncated=False)
            diag={**item.source.diagnostics,"source_kind":"ssh","prompt_status":"matched","command_key":cmd,
                  "last_success_at":item.source.at}
            run.finish(cmd,"fixture",{"blocks":[]},diag,status="parsed")
            readings[cmd]=item.source.rows
            stamps[cmd]=item.source.at
            attempted.append({"command":cmd,"status":"parsed","diagnostics":diag})
        installed=captures.publish_recent(run)
        from awqm.desktop_client_cohort import desktop_round_attempts
        def verify(attempts=attempted,current=scope,values=readings):
            return desktop_round_attempts(scope,current,captures,run,installed,values,stamps,attempts)
        self.assertEqual({x.meta.command for x in verify()},{ACTIVE,ASSOCIATION,RADIO})
        self.assertIsNone(verify(attempted[:-1]))
        self.assertIsNone(verify(attempted+[attempted[0]]))
        self.assertIsNone(verify(current=replace(scope,owner=(*self.owner[:3],2))))
        self.assertIsNone(verify(values={k:v for k,v in readings.items() if k!=ASSOCIATION}))
        unauth={**attempted[0],"diagnostics":{**attempted[0]["diagnostics"],"prompt_status":"missing"}}
        self.assertIsNone(verify([unauth,*attempted[1:]]))
        command=attempted[0]["command"]
        stamps[command]-=1
        attempted[0]["diagnostics"]["last_success_at"]=stamps[command]
        self.assertIsNone(verify())  # matching forged copies cannot change immutable receipt
        captures.invalidate_owner(self.owner[0])
        self.assertIsNone(verify())

    def test_live_capture_store_attests_exact_routine_handles_and_revokes(self):
        captures = CaptureStore(wall=lambda:702)
        self.addCleanup(captures.close)
        slot=self.owner[0]
        def install(mode="routine"):
            run=captures.begin_recent(slot,captures.identity_epoch(slot),self.scope.request_token,mode=mode)
            for attempt in self.attempts:
                command=attempt.meta.command
                run.receive(command,raw=b"fixture",normalized="fixture",status="complete",
                            page_transitions=0,prompt_seen=True,truncated=False)
                run.finish(command,"fixture",{"blocks":[]},attempt.source.diagnostics,status="parsed")
            return run,captures.publish_recent(run)
        required=(ACTIVE,ASSOCIATION,RADIO)
        run,installed=install()
        self.assertTrue(captures.matches_routine_receipt(run,installed,required))
        self.assertFalse(captures.matches_routine_receipt(run,{**installed,RADIO:replace(installed[RADIO])},required))
        self.assertFalse(captures.matches_routine_receipt(run,installed,(RADIO,RADIO)))
        newer,fresh=install()
        self.assertFalse(captures.matches_routine_receipt(run,installed,required))
        self.assertTrue(captures.matches_routine_receipt(newer,fresh,required))
        captures.invalidate_owner(slot)
        self.assertFalse(captures.matches_routine_receipt(newer,fresh,required))
        once,ad_hoc=install("once")
        self.assertFalse(captures.matches_routine_receipt(once,ad_hoc,required))

    def test_receipt_shape_with_real_recent_capture_and_committed_sqlite(self):
        captures = CaptureStore(wall=lambda:702)
        self.addCleanup(captures.close)
        epoch = captures.identity_epoch(self.owner[0])
        run = captures.begin_recent(self.owner[0], epoch, self.scope.request_token)
        scope = replace(self.scope, identity_epoch=epoch, run_id=run.run_id)
        for attempt in self.attempts:
            command = attempt.meta.command
            run.receive(command, raw=b"fixture-output", normalized="fixture-output",
                        status="complete", page_transitions=0, prompt_seen=True, truncated=False)
            run.finish(command, "fixture-output", {"blocks": []}, attempt.source.diagnostics, status="parsed")
        installed = captures.publish_recent(run)
        attempts = tuple(DesktopAttempt(scope, installed[item.meta.command], item.source) for item in self.attempts)
        self.store.save(self.row)
        with closing(sqlite3.connect(self.root/"core.db")) as db:
            committed = tuple(row[0] for row in db.execute("SELECT payload FROM latest"))
            pending = db.execute("SELECT count(*) FROM pending").fetchone()[0]
        inventory = Receipt(self.owner, "inventory-frame", self.inventory)
        args = dict(accepted=self.accepted, committed=committed, pending_writes=pending, now=703)
        output = verify_desktop_cohort(scope, scope, inventory, attempts, **args)
        self.assertEqual(output, {"state":"confirmed","expected_radios":1,"total_clients":2,"observed_at":701})
        captures.invalidate_owner(self.owner[0])
        current = replace(scope, identity_epoch=captures.identity_epoch(self.owner[0]))
        self.assertIsNone(verify_desktop_cohort(scope, current, inventory, attempts, **args))
