from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from awqm.ap_detail_target import binding_from_physical_id
from awqm.hang_observations import ACTIVE, AP, Frame
from awqm.hang_support import DetailEvidence, DetailSample, public_measurements
from awqm.selected_history import PORT


AP_KEY = "lab:02:00:00:00:00:02"


class DetailEvidenceTests(TestCase):
    def test_measurement_projection_keeps_only_known_valid_numeric_fields(self):
        evidence = {"radio_name":"private", "baseline":8.5, "port":0, "rx_packets":"sensitive",
                    "tx_packets":2**63+1,
                    "before":float("nan"), "distinct_clients":True, "client_count":3, "roster_present":False,
                    "counter_changes":{"beacon_fail_resets":[0,2**64-1], "tx_timeouts":[0,"private"],
                                       "private_metric":[0,1], "radio_resets":[False,3]}}
        self.assertEqual(public_measurements(evidence), {"baseline":8.5,"client_count":3,"port":0,
                         "tx_packets":str(2**63+1), "roster_present":False,
                         "counter_changes":{"beacon_fail_resets":["0",str(2**64-1)]}})

    def test_attachment_counts_projection_accepts_only_bounded_anonymous_counts(self):
        rows=[{"distinct_clients":2,"failed_attempts":3},{"distinct_clients":1}]
        self.assertEqual(public_measurements({"attachment_counts":rows}),{"attachment_counts":rows})
        for malformed in ([{"distinct_clients":1,"bssid":"private"}],
                         [{"distinct_clients":True}], [{"distinct_clients":2,"failed_attempts":1}],
                         [{"distinct_clients":1}]*65):
            self.assertNotIn("attachment_counts",public_measurements({"attachment_counts":malformed}))

    def setUp(self):
        self.rules = DetailEvidence()
        self.base = DetailSample(owner="192.0.2.3", session="session-1", ap=AP_KEY,
                                 source="port_status", port=0, context="uplink-epoch",
                                 counters={"rx_packets":"150", "tx_packets":"112"}, verified=True,
                                 run="0",utc=0,mono=0)

    def observe(self, at, **kw):
        return self.rules.observe(replace(self.base,run=str(at),utc=at,mono=at,**kw))

    def test_short_queries_do_not_replace_last_eligible_uplink_sample(self):
        for at in (0,55,119,125):
            self.assertIsNone(self.observe(at))
        row = self.observe(250)
        self.assertEqual(row["event_type"], "UPLINK_COUNTER_STALL")
        self.assertEqual(row["evidence"]["unchanged_intervals"], 2)
        self.assertNotIn("entry_reason", row)
        self.assertIsNone(self.observe(375))

    def test_failover_counter_boundary_missing_fields_and_unverified_port(self):
        self.observe(0)
        self.observe(125)
        self.assertIsNone(self.observe(250,port=1))
        self.assertIsNone(self.observe(375,port=1,counters={"rx_packets":140,"tx_packets":110}))
        self.assertIsNone(self.observe(500,port=1,counters={"tx_packets":110}))
        self.assertIsNone(self.observe(625,port=1,verified=False))
        self.assertIsNone(self.observe(750,port=1))
        self.assertIsNone(self.observe(875,port=1))

    def test_radio_counter_classification_requires_bound_samples(self):
        self.base = replace(self.base, source="radio_stats", radio="0", port=None)
        counts = dict(radio_resets=0,chainmask_resets=0,poe_resets=0,fast_recovery=0,tx_timeout_resets=0)
        self.assertIsNone(self.observe(0,counters=counts))
        for idx, k in enumerate(("radio_resets","chainmask_resets","poe_resets","fast_recovery"),1):
            counts = dict(counts, **{k:1})
            event = self.observe(idx*60,counters=counts)
            self.assertNotIn("entry_reason", event)
            self.assertEqual(event["evidence"]["counter_changes"], {k:[0,1]})
        self.assertIsNone(self.observe(260,counters=dict(counts,tx_timeout_resets=1)))
        issue = self.observe(300,counters=dict(counts,tx_timeout_resets=2))
        self.assertEqual(issue["entry_reason"], "H04_RADIO_ERROR")
        self.assertIsNone(self.observe(360,counters=counts))
        self.assertIsNone(self.observe(500,verified=False,counters=counts))

    def test_crash_requires_a_new_edge_in_same_context(self):
        self.base = replace(self.base, source="crash_marker", port=None)
        self.assertIsNone(self.observe(0,crash="Y"))
        self.assertIsNone(self.observe(60,crash="Y"))
        self.assertIsNone(self.observe(120,crash="N"))
        self.assertIsNone(self.observe(180,crash="Y",session="new"))
        self.assertIsNone(self.observe(240,crash="N",session="new"))
        self.assertEqual(self.observe(300,crash="Y",session="new")["event_type"], "CRASH_EDGE")
        self.assertIsNone(self.observe(360,crash="Y",session="new"))

    def test_cached_receiver_needs_verified_active_port_and_reuses_existing_frame(self):
        binding = binding_from_physical_id(AP_KEY)
        target = ("synthetic-ap", binding)
        engine = SimpleNamespace(site="lab",normalized_cause_inputs=Mock(),
                                 hang_detector=SimpleNamespace(targets={"WLC":"192.0.2.3"}))
        approval = Mock(tag="verified",approved_at=0,uplink_ports={target:{0}})
        approval.permits.return_value = True
        engine.normalized_cause_inputs.approvals = {"WLC":approval}
        worker = Mock(generation=1, outcomes={ACTIVE:object()})
        roster = Frame("192.0.2.3","session-1",ACTIVE,"active",100,100,60,
                       {AP_KEY:AP(radios=(("0","5GHz",44),),name=target[0])},True)
        row = dict(port=0,admin="enabled",oper="up",tx_packets="112",rx_packets="150")
        with patch("awqm.hang_observations.source_frame",return_value=roster), \
                patch("awqm.hang_observations.cluster_peers",return_value=()):
            for at in (100,225,350):
                worker.validated_detail_frame.return_value = dict(
                    connection="session-1",radio_tag="approved",
                    d07={target:dict(received_at=at,connection="session-1",ports=[row],
                                     port_contexts={0:("private-bound-port",)})})
                reading = SimpleNamespace(command=PORT,status="success",observed_at=at,received_mono=at,
                                          run_id=str(at),generation=1)
                events = self.rules.cached(engine,"WLC",worker,None,("192.0.2.3","test-key"),reading,at)
            self.assertEqual(events[0]["event_type"], "UPLINK_COUNTER_STALL")
            approval.uplink_ports = {}
            self.assertEqual(self.rules.cached(engine,"WLC",worker,None,("192.0.2.3","key"),reading,at), [])
            worker.session.run.assert_not_called()
