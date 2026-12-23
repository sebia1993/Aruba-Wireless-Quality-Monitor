"""N01: scope and freshness before joining a Hang warning to the NOC list."""
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from awqm.hang_web import noc_current,noc_hang_projection


class NOCHangProjection(unittest.TestCase):
    def setUp(self):
        self.phys = {"r1":"private-ap-a","r2":"private-ap-b","r3":"private-ap-c"}
        self.rows = [dict(id=key,controller="WLC-1",ap_name="공통 이름",freshness="observed",observed_at=995)
                     for key in self.phys]
        self.view = SimpleNamespace(lock=RLock(), clock=lambda:1000,
            meta={"available":True,"published_at":998},rows=self.rows,ap_index=self.phys,store=object(),
            token=lambda key:"opaque-a" if key=="noc-ap-owner\0private-ap-a\0WLC-1" else "opaque-other")
        self.owners = {"WLC-1":"192.0.2.1"}
        self.eligible = {"ap_key":"private-ap-a","owner_wlc_ip":"192.0.2.1","last_valid_utc":992,
                         "active_incident_id":"a"*32,"stage":"SUSPECTED"}

    def project(self,*rows, admin=False):
        return noc_hang_projection(self.view,rows,owner_addresses=self.owners,admin=admin)

    def test_exact_fresh_ap_owner_reuses_one_join_key_and_never_exports_raw_identity(self):
        output=self.project(self.eligible)
        self.assertEqual(len(output),1)
        row=output[0]
        self.assertEqual((row["noc_match"],row["controller"],row["state"]),
                         ("opaque-a","WLC-1","hang_suspected"))
        self.assertEqual(row["incident_id"],"a"*32)
        self.assertNotIn("incident_id",self.project(dict(self.eligible,active_incident_id="unverified"))[0])
        self.assertNotIn("private-ap",repr(output))
        self.assertNotIn("192.0.2.",repr(output))
        self.assertNotIn("공통 이름",repr(output))
        self.assertEqual(self.project(self.eligible,admin=True)[0]["name"],"공통 이름")

    def test_sqlite_real_whole_seconds_are_normalized_without_rounding(self):
        read = self.project(dict(self.eligible,last_valid_utc=992.0))
        self.assertEqual(read[0]["observed_at"],992)
        self.assertIs(type(read[0]["observed_at"]),int)
        self.assertFalse(self.project(dict(self.eligible,last_valid_utc=992.5)))

    def test_review_elapsed_is_exact_valid_observation_interval_not_wall_time(self):
        row=dict(self.eligible,first_observed_utc=332,last_valid_utc=992)
        result=noc_hang_projection(self.view,[row],owner_addresses=self.owners,admin=False,review=True)[0]
        self.assertEqual(result["first_observed_at"],332)
        self.assertEqual(result["observed_seconds"],660)
        result=noc_hang_projection(self.view,[dict(row,first_observed_utc=993)],
                                   owner_addresses=self.owners,admin=False,review=True)[0]
        self.assertNotIn("observed_seconds",result)
        self.assertNotIn("first_observed_at",result)

    def test_conflicting_owner_old_scope_and_nonmatch_cannot_link_by_shared_name(self):
        self.assertFalse(self.project(dict(self.eligible,owner_wlc_ip="192.0.2.9")))
        self.assertFalse(self.project(dict(self.eligible,ap_key="different-ap-name")))
        self.assertFalse(self.project(dict(self.eligible,last_valid_utc=200)))
        self.assertFalse(self.project(dict(self.eligible,last_valid_utc=1001)))
        self.rows.append(dict(self.rows[0],id="r4",controller="WLC-2"))
        self.phys["r4"]="private-ap-a"
        self.assertFalse(self.project(self.eligible))

    def test_same_physical_duplicate_incident_or_ambiguous_owner_map_cannot_link(self):
        duplicate=dict(self.eligible,active_incident_id="b"*32)
        self.assertFalse(self.project(self.eligible,duplicate))
        self.owners["WLC-2"]="192.0.2.1"
        self.assertFalse(self.project(self.eligible))

    def test_paused_or_stale_publication_withholds_connection_evidence(self):
        self.view.meta["paused"]=True
        self.assertFalse(self.project(self.eligible))
        self.view.meta.update(paused=False,published_at=979)
        self.assertFalse(self.project(self.eligible))


    def test_scoped_outside_collision_is_not_a_positive_current_badge(self):
        self.view.outside_owner_conflicts = {"private-ap-a"}
        self.assertFalse(self.project(self.eligible))

    def test_read_needs_opt_in_and_exact_proven_intervals(self):
        with patch("awqm.service_config.load_hang_policy",return_value=SimpleNamespace(enabled=True)), \
                patch("awqm.hang_web.HangStore") as store, patch("awqm.observation_scope._history_windows") as paths:
            def read(filters):
                return noc_current(self.view,None,filters,owners=self.owners,admin=False)
            self.assertEqual(read({}),{})
            self.assertEqual(read({"noc_current":"1","q":"another AP"})["hang_noc"]["state"],"unavailable")
            self.view.observation_scope = SimpleNamespace(slots={"WLC-1"})
            paths.return_value = (), "membership_unconfirmed"
            self.assertEqual(read({"noc_current":"1"})["hang_noc"]["state"],"unavailable")
            store.assert_not_called()
            paths.return_value = (("WLC-1",991.5,1100.1),),"confirmed_intervals"
            query = store.return_value.noc_current_rows
            query.return_value = [self.eligible]
            self.assertEqual(read({"noc_current":"1"})["hang_noc"]["rows"][0]["noc_match"],"opaque-a")
            query.assert_called_once_with(now=1000,owner_windows=[("192.0.2.1",992,1001)])
            query.return_value = None
            self.assertEqual(read({"noc_current":"1"})["hang_noc"],{"state":"unavailable","rows":[]})


    def test_review_global_recorded_controller_keeps_exact_current_hang_without_claiming_group_history(self):
        with patch("awqm.service_config.load_hang_policy",return_value=SimpleNamespace(enabled=True)), \
                patch("awqm.hang_web.HangStore") as store, patch("awqm.observation_scope._history_windows") as paths:
            self.view.observation_scope=SimpleNamespace(slots={"WLC-1"},mode="all",
                configured="",observed="",management_area="")
            paths.return_value=(("WLC-1",0,1001),),"recorded_controller"
            query=store.return_value.noc_current_rows
            query.return_value=[dict(self.eligible,first_observed_utc=100)]
            result=noc_current(self.view,None,{"noc_current":"1"},owners=self.owners,admin=False,review=True)
            self.assertEqual(result["hang_noc"]["rows"][0]["first_observed_at"],100)
            query.assert_called_once_with(now=1000,owner_windows=[("192.0.2.1",0,1001)],review=True)
            self.view.observation_scope.configured="other-group"
            self.assertEqual(noc_current(self.view,None,{"noc_current":"1"},owners=self.owners,admin=False,review=True)["hang_noc"],{"state":"unavailable","rows":[]})
            self.assertEqual(query.call_count,1)
