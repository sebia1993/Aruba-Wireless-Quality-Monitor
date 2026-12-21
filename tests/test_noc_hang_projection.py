"""N01: scope and freshness before joining a Hang warning to the NOC list."""
from threading import RLock
from types import SimpleNamespace
import unittest

from awqm.hang_web import noc_hang_projection


class NOCHangProjection(unittest.TestCase):
    def setUp(self):
        self.phys = {"r1":"private-ap-a","r2":"private-ap-b","r3":"private-ap-c"}
        self.rows = [dict(id=key,controller="WLC-1",ap_name="공통 이름",freshness="observed",observed_at=995)
                     for key in self.phys]
        self.view = SimpleNamespace(lock=RLock(), clock=lambda:1000,
            meta={"available":True,"published_at":998},rows=self.rows,ap_index=self.phys,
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
        self.assertNotIn("private-ap",repr(output))
        self.assertNotIn("192.0.2.",repr(output))
        self.assertNotIn("공통 이름",repr(output))
        self.assertEqual(self.project(self.eligible,admin=True)[0]["name"],"공통 이름")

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
