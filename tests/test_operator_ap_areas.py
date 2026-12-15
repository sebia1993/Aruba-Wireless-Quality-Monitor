"""Name-derived area grouping is scoped, physical and explicitly not a location proof."""
import tempfile
import unittest

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.observations_view import ap_detail, summarize_aps
from awqm.operator_ap_areas import area_prefix
from awqm.operations_queries import local_path, read_query
from awqm.storage import Store


class OperatorAreaTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(self.root, mode="diagnostic")
        self.now = 2_000
        self.view = DiagnosticView(self.store, lambda: self.now)

    def seed(self, rows, clients=None):
        radios = []
        for seq, (name, site, wlc, band, channel, util, live, physical) in enumerate(rows):
            ap = f"{site}:02:00:00:00:00:{physical:02x}"
            radio = Radio(f"{ap}:{seq}", ap, name, wlc, band, channel, self.now,
                          util, 20 if util >= 50 else 1, -96, 3 if clients is None else clients[seq], source="aos8-cli-unvalidated")
            radios.append((radio, live))
        self.store.save_batch([r for r,_ in radios])
        self.view.publish({}, [(r.radio_id,r.observed_at) for r,l in radios if l])

    def ap(self, **kwargs):
        return summarize_aps(self.view, source="service", size=1, **kwargs)

    def test_prefix_requires_recognizable_pattern_and_numeric_ap_suffix(self):
        self.assertEqual(area_prefix("AP-3F-01"), "AP-3F")
        self.assertEqual(area_prefix("bldg2_5f_07"), "BLDG2-5F")
        self.assertEqual(area_prefix("B1-LOBBY-02"), "B1-LOBBY")
        for bad in ("AP-101", "name-04", "AP-3F", "AP-3F-GUEST", "BLDG2-5F-99-ARCHIVE", "AP-3F--01"):
            self.assertIsNone(area_prefix(bad), bad)

    def test_area_counts_precede_paging_and_preserve_opaque_site_boundaries(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",36,80,True,1),
            ("AP-3F-01","East","C1","2.4GHz",1,80,True,1),
            ("AP-3F-02","East","C1","5GHz",36,60,True,2),
            ("AP-3F-03","West","C1","5GHz",36,10,True,3),
            ("AP-3F-04","East","C2","5GHz",36,10,True,4),
            ("unassigned","East","C1","5GHz",36,0,False,5),
        ])
        data=self.ap(areas=True)
        self.assertEqual(data["areas"]["matched_total"], 5)
        groups=data["areas"]["groups"]
        first=groups[0]
        # V141-05: East AP-3F on C1 and C2 share one site-scoped area (3 APs), while West stays separate.
        self.assertEqual((first["label"],first["total"],first["attention"]),("AP-3F",3,2))
        self.assertEqual(len(data["rows"]),1)
        self.assertEqual(data["total"],3)
        self.assertEqual(self.ap(areas=True,area=first["id"],page=2)["rows"][0]["ap_name"],"AP-3F-02")
        self.assertEqual(len({g["id"] for g in groups if g["label"]=="AP-3F"}),2)
        self.assertEqual(groups[-1]["label"],"구역 미확인")
        self.assertNotIn("East", str(groups))
        self.assertEqual(self.ap(areas=True,controller="C2")["areas"]["matched_total"],1)

    def test_flat_chips_count_distinct_aps_before_paging_and_do_not_widen_scope(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",36,80,True,1),
            ("AP-3F-01","East","C1","2.4GHz",1,80,True,1),
            ("AP-3F-02","East","C1","5GHz",36,60,True,2),
            ("AP-3F-03","West","C1","5GHz",36,10,True,3),
            ("AP-3F-04","East","C2","5GHz",36,10,True,4),
            ("AP-4F-01","East","C1","5GHz",36,10,True,5),
            ("unassigned","East","C1","5GHz",36,0,False,6),
        ])
        self.assertNotIn("area_chips", self.ap())
        flat = self.ap(area_chips=True)
        self.assertEqual(flat["total"], 6)
        self.assertEqual(len(flat["rows"]), 1)
        self.assertEqual(flat["area_chips"]["eligible_total"], 1)
        chip, = flat["area_chips"]["items"]
        self.assertEqual((chip["label"],chip["total"]), ("AP-3F",3))
        self.assertNotIn("East", str(chip))
        selected = self.ap(area_chips=True,chip=chip["id"],page=2)
        self.assertEqual(selected["total"], 3)
        self.assertEqual(selected["rows"][0]["ap_name"], "AP-3F-02")
        self.assertEqual(selected["area_chips"]["selected"], chip["id"])
        self.assertNotIn("unidentified", selected)
        self.assertEqual(self.ap(area_chips=True,controller="C2")["area_chips"]["items"], [])
        broadened = self.ap(area_chips=True,chip=chip["id"],query="AP-4F")
        self.assertEqual(broadened["total"], 0)
        self.assertTrue(broadened["area_chips"]["selection_unavailable"])
        route = local_path("/api/observations/aps?area_chips=1&chip=" + chip["id"] + "&size=1")
        code, routed = read_query(route, self.view, None)
        self.assertEqual((code, routed["total"]), (200, 3))
        with self.assertRaises(ValueError):
            read_query(local_path("/api/observations/aps?area_chips=0"), self.view, None)
        for args in ({"chip":chip["id"]},{"area_chips":True,"areas":True},
                     {"area_chips":True,"chip":"not-a-token"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.ap(**args)

    def test_chips_bounded_and_active_group_kept_without_broadening(self):
        self.seed([(f"AP-{floor}F-{pos}","East","C1","5GHz",36,20,True,2*floor+pos)
                   for floor in range(1,14) for pos in (1,2)])
        full = self.ap(areas=True)["areas"]["groups"]
        last = full[-1]["id"]
        chips = self.ap(area_chips=True)["area_chips"]
        self.assertEqual((chips["eligible_total"], len(chips["items"])), (13,12))
        self.assertNotIn(last, {item["id"] for item in chips["items"]})
        selected = self.ap(area_chips=True,chip=last)
        self.assertEqual(selected["total"],2)
        self.assertIn(last,{item["id"] for item in selected["area_chips"]["items"]})

    def test_same_channel_distinct_active_aps_and_exact_filter(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",36,80,True,1),
            ("AP-3F-02","East","C1","5GHz",36,10,True,2),
            ("AP-3F-02","East","C1","5GHz",36,20,True,2),
            ("AP-3F-02","East","C1","5GHz",40,99,True,2),
            ("AP-3F-03","East","C1","5GHz",44,90,True,3),
            ("AP-3F-04","West","C1","5GHz",36,90,True,4),
            ("AP-3F-05","East","C2","5GHz",36,90,True,5),
            ("AP-3F-06","East","C1","5GHz",36,90,False,6),
            ("AP-3F-07","East","C1","2.4GHz",36,90,True,7),
        ])
        source = self.ap(query="AP-3F-01")["rows"][0]
        detail=ap_detail(self.view,source["id"],source="service",role="operator",area_reference=True)
        item=detail["cochannel_reference"]
        self.assertEqual((item["count"],item["band"],item["channel"],item["controller"]),(2,"5GHz",36,"C1"))
        filtered = self.ap(areas=True,area=item["area"],controller="C1",band="5GHz",channel=36)
        self.assertEqual(filtered["total"],2)
        compared = self.ap(areas=True,area=item["area"],controller="C1",band="5GHz",channel=36,
                           channel_at=self.now,page=2)["rows"][0]
        self.assertEqual(compared["ap_name"],"AP-3F-02")
        self.assertEqual((compared["operator_reading"]["utilization"],compared["max_utilization"]),(20,20))
        self.assertEqual(self.ap(areas=True,area=item["area"],controller="C1",band="5GHz",channel=36,
                                 channel_at=self.now-1)["total"],0)
        with self.assertRaises(ValueError):
            self.ap(areas=True,area=item["area"],band="5GHz",channel=36)
        paused=self.ap(query="AP-3F-02")["rows"][0]["maintenance_id"]
        self.assertIsNone(ap_detail(self.view,source["id"],source="service",role="operator",
                                   area_reference=True,maintenance=paused).get("cochannel_reference"))

    def test_alias_conflict_is_not_used_for_same_channel_corroboration(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",36,80,True,1),
            ("AP-4F-01","East","C1","2.4GHz",1,60,True,1),
            ("AP-3F-02","East","C1","5GHz",36,90,True,2),
        ])
        disguised=self.ap(query="AP-4F-01")["rows"][0]
        self.assertEqual(self.ap(areas=True,query="AP-4F-01")["areas"]["groups"][0]["label"],"구역 미확인")
        self.assertIsNone(ap_detail(self.view,disguised["id"],source="service",role="operator",
                                   area_reference=True).get("cochannel_reference"))

    def test_detail_neighbors_prioritize_distinct_verified_same_area_physical_aps(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",36,80,True,1),
            ("AP-3F-02","East","C1","5GHz",36,10,True,2),
            ("AP-3F-03","East","C1","5GHz",36,65,True,3),
            ("AP-3F-04","East","C1","5GHz",36,95,True,4),
            ("AP-3F-04","East","C1","2.4GHz",1,95,True,4),
            ("AP-3F-05","East","C1","5GHz",36,99,False,5),
            ("AP-3F-06","West","C1","5GHz",36,100,True,6),
            ("AP-3F-07","East","C2","5GHz",36,100,True,7),
            ("AP-3F-08","East","C1","5GHz",36,90,True,8),
            ("AP-4F-08","East","C1","2.4GHz",1,90,True,8),
        ])
        src=self.ap(query="AP-3F-01")["rows"][0]
        hidden=self.ap(query="AP-3F-04")["rows"][0]["maintenance_id"]
        def neighbors(**kwargs):
            return ap_detail(self.view,src["id"],source="service",role="operator",**kwargs).get("area_neighbors", [])
        self.assertEqual(neighbors(),[])
        result=neighbors(area_reference=True)
        # V141-05: AP-3F-07 in East on C2 is in the same site-scoped AP-3F area (no WLC demotion).
        self.assertEqual([(x["ap_name"],x["level"]) for x in result],
                         [("AP-3F-04","danger"),("AP-3F-07","danger"),("AP-3F-03","watch")])
        self.assertTrue(all(set(x)=={"ap_name","level","id"} for x in result))
        self.assertNotIn("East",str(result))
        self.assertNotIn(hidden,str(result))
        self.assertEqual([x["ap_name"] for x in neighbors(area_reference=True,maintenance=hidden)],
                         ["AP-3F-07","AP-3F-03","AP-3F-02"])
        self.assertEqual(neighbors(area_reference=True,maintenance=hidden)[-1]["level"], "normal_reference")
        self.now+=21
        self.assertEqual(neighbors(area_reference=True),[])


    def test_exact_named_channel_query_for_radio_and_physical_ap(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",44,90,True,1),
            ("AP-3F-02","East","C1","5GHz",40,50,True,2),
            ("AP-3F-02","East","C1","6GHz",44,50,True,2),
            ("AP-3F-03","West","C2","5GHz",144,50,True,3),
        ])
        self.assertEqual(self.ap(query="CH44",band="5GHz")["total"],1)
        self.assertEqual(self.ap(query="CH44",band="5GHz")["rows"][0]["ap_name"],"AP-3F-01")
        self.assertEqual(self.ap(query="ch44",band="6GHz")["rows"][0]["ap_name"],"AP-3F-02")
        self.assertEqual(self.ap(query="ch44",controller="C2")["total"],0)
        radios=self.view.page(query="CH 44",band="5GHz")
        self.assertEqual([r["ap_name"] for r in radios["rows"]],["AP-3F-01"])
        self.assertEqual(self.view.page(query="ch4")["total"],0)
        self.assertEqual(self.view.page(query="ch444")["total"],0)

    def test_area_health_counts_each_current_scoped_physical_ap_once(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",36,80,True,1),
            ("AP-3F-01","East","C1","2.4GHz",1,80,True,1),
            ("AP-3F-02","East","C1","5GHz",36,60,True,2),
            ("AP-3F-03","East","C1","5GHz",36,10,True,3),
            ("AP-3F-04","East","C1","5GHz",36,80,False,4),
            ("AP-3F-05","East","C1","5GHz",36,80,True,5),
            ("AP-3F-06","West","C1","5GHz",36,80,True,6),
        ])
        muted = self.ap(query="AP-3F-05")["rows"][0]["maintenance_id"]
        data = self.ap(areas=True, band="5GHz", maintenance=muted)
        group = next(g for g in data["areas"]["groups"] if g["total"] == 5)
        self.assertEqual(group["rf_counts"], dict(normal=1, watch=1, congestion=1, unknown=1, maintenance=1))
        self.assertEqual(group["total"], sum(group["rf_counts"].values()))
        self.assertEqual(group["attention"], 2)
        self.assertNotIn("West", str(data["areas"]))
        other_band = self.ap(areas=True, band="2.4GHz")["areas"]["groups"][0]
        self.assertEqual(other_band["rf_counts"], dict(normal=0, watch=0, congestion=1, unknown=0, maintenance=0))

    def test_area_top_client_reference_before_paging_and_within_scope(self):
        self.seed([
            ("AP-3F-01","East","C1","5GHz",36,80,True,1),
            ("AP-3F-01","East","C1","2.4GHz",1,80,True,1),
            ("AP-3F-02","East","C1","5GHz",36,60,True,2),
            ("AP-3F-03","East","C1","5GHz",36,10,False,3),
            ("AP-3F-04","East","C1","5GHz",36,10,True,4),
            ("AP-3F-04","East","C1","2.4GHz",1,10,True,4),
            ("AP-4F-01","East","C1","5GHz",36,10,True,5),
        ], [7, 8, 12, 99, 20, None, 0])
        def top(**kwargs):
            data = self.ap(areas=True, **kwargs)
            return next(g for g in data["areas"]["groups"] if g["label"]=="AP-3F")["top_client_reference"]
        data = self.ap(areas=True)
        self.assertEqual(data["rows"][0]["ap_name"], "AP-3F-01")
        self.assertEqual(top(), {"ap_name":"AP-3F-02","clients":12,"observed_at":self.now})
        self.assertEqual(top(band="5GHz")["ap_name"], "AP-3F-04")
        self.assertEqual(top(query="AP-3F-01")["clients"], 8)
        muted = self.ap(query="AP-3F-02")["rows"][0]["maintenance_id"]
        self.assertEqual(top(maintenance=muted)["ap_name"], "AP-3F-01")
        self.assertEqual(next(g for g in data["areas"]["groups"] if g["label"]=="AP-4F")
                         ["top_client_reference"]["clients"],0)
        self.now += 21
        self.assertIsNone(top())
