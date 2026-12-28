import unittest

from awqm.operator_rf_episodes import OperatorRFContinuity


def data(level=0, cohort=1):
    return {"private-physical":((("radio-id",cohort),),level,"private AP","private token")}


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.state=OperatorRFContinuity()
        self.at=10_000

    def advance(self, offset, level=0, *, controller="C1", continuous=True, complete=True, cohort=1):
        self.state.advance(controller,self.at+offset,60,data(level,cohort),
                           continuous=continuous,complete=complete)

    def read(self, minutes=60, slots=("C1",), **kw):
        return self.state.read(self.at+minutes*60,slots,**kw)

    def test_all_slots_must_have_continuous_complete_hour_and_no_current_alert(self):
        for i in range(61):
            self.advance(i*60,continuous=i>0)
            if i:self.advance(i*60,controller="C2",continuous=i>1)
        self.assertEqual(self.read(),{"verified_at":self.at+3600,"recoveries":0})
        self.assertIsNone(self.read(slots=("C1","C2")))
        self.advance(3660,controller="C2")
        self.advance(3660,level=1)
        self.assertIsNone(self.read(61,slots=("C1","C2")))
        self.assertIsNone(self.read(63))
        self.state.retain(())
        self.assertIsNone(self.read())

    def test_counts_verified_normal_returns_before_hour_and_ages_out(self):
        for i in range(121):
            self.advance(i*60,level=2 if i==30 else 1 if i==40 else 0,continuous=i>0)
            if i==60:self.assertEqual(self.read()["recoveries"],2)
        self.assertEqual(self.read(120)["recoveries"],0)

    def test_missing_bad_previous_or_changed_cohort_never_produces_normal(self):
        for i in range(61):self.advance(i*60,level=2 if i==59 else 0,continuous=i>0)
        self.advance(3660,complete=False)
        self.assertIsNone(self.read(61))
        self.advance(3720,cohort=2,continuous=False)
        self.assertIsNone(self.read(62))
        self.advance(3720,cohort=2)
        self.assertIsNone(self.read(62))

    def test_incomplete_metrics_break_continuity_even_if_complete_flag_true(self):
        for i in range(61):self.advance(i*60,level=None if i==10 else 0)
        self.assertIsNone(self.read())
        self.assertIsNone(self.read(slots=()))

    def test_publication_path_exposes_only_aggregate_complete_hour_and_recovery(self):
        from tempfile import TemporaryDirectory

        from awqm.diagnostic_view import DiagnosticView
        from awqm.model import Radio
        from awqm.operations_overview import summarize
        from awqm.radio_observation_status import RADIO_COMMAND
        from awqm.storage import Store

        store=Store(self.enterContext(TemporaryDirectory()),mode="diagnostic")
        stamp=self.at
        view=DiagnosticView(store,lambda:stamp)
        def publish(at, util, status="success", configured=("C1",)):
            nonlocal stamp
            prior=stamp
            stamp=at
            ap="fixture:02:00:00:00:00:01"
            r=Radio(ap+":0",ap,"Private AP","C1","5GHz",44,stamp,util,2,-96,3,
                    source="aos8-cli-unvalidated",epoch="same-fixture")
            store.save_batch([r])
            info={"strict_fresh":True,"identified_count":1,"unidentified_count":0,"raw_service_count":1,
                "db_status":"committed","last_db_commit_at":stamp,
                "pipeline":{"connected":True,"generation":1,"radio_worker_instance":"same-fixture",
                 "commands":{RADIO_COMMAND:{"status":status,"last_success_at":stamp,
                "last_success_generation":1,"previous_success_at":prior,"sample_interval":60,
                "scheduled_interval":60}}}}
            view.publish({"coherent_controllers":1,"expected_controllers":len(configured),
                          "radio_observation":{"controllers":{"C1":info}}},
                         [(r.radio_id,stamp)])
        def quiet(filters=None, configured=("C1",)):
            result=summarize(view,filters or {},source="service",registered_controllers=configured)
            return result["operator_quiet"]
        for i in range(61):
            publish(self.at+i*60,90 if i==30 else 25)
            if i in (0,30,59):self.assertIsNone(quiet())
        self.assertEqual(quiet(),{"verified_at":self.at+3600,"recoveries":1})
        self.assertIsNone(quiet({"controller":"C1"}))
        self.assertIsNone(quiet(configured=("C1","C2")))
        self.assertEqual(quiet({"maintenance":"a"*32}), quiet())
        publish(self.at+3660,25,status="parse_error")
        self.assertIsNone(quiet())
        publish(self.at+3720,25)
        self.assertIsNone(quiet())
