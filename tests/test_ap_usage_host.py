import unittest
from urllib.parse import urlsplit

from awqm.ap_client_usage import ap_summary, unique_ssid_counts
from awqm.ap_detail_cycle import DetailCycle, Packet, PollPolicy
from awqm.ap_detail_evidence import AP, Sample
from awqm.ap_detail_host import LocalAPDetailHost, Target, USAGE
from awqm.aos8 import merge_association_tables


class UsageHostTests(unittest.TestCase):
    def setUp(self):
        self.ap=AP("site","physical")
        self.token="a"*32
        self.view="b"*32
        self.owner="session"
        self.target=Target(self.ap,"slot",frozenset({"r"}))
        self.now=100
        self.total=2**63
        self.calls=[]
        def reader(ap, controller):
            self.calls.append((ap,controller))
            row=Sample(self.ap,"r","opaque-bss","hidden-device","opaque-join","bytes",
                       self.now,self.total,0,bytes_verified=True)
            return Packet(self.now,(row,),None,(),False,frozenset(),(0,0))
        self.c=DetailCycle(PollPolicy(1,2,60,180,3600,30,10,120),reader,lambda:self.now,permitted=lambda *a:self.target is not None)
        self.host=LocalAPDetailHost(lambda t:self.target if t==self.token else None,self.c)

    def op(self, action="", *, owner=None, tab=None, **scope):
        tab=tab or self.view
        fields={"id":self.token,"view":tab}
        path=urlsplit(USAGE+"/"+action if action else USAGE+"?id="+self.token+"&view="+tab)
        return self.host.usage(path,fields if action else None,owner or self.owner,**scope)

    def test_explicit_start_exact_delta_is_anonymous_and_private(self):
        self.assertEqual(self.op()[1]["status"],"idle")
        self.c.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.op("start")[1]["status"],"waiting")
        self.assertEqual(self.calls,[])
        self.c.tick()
        self.assertEqual(self.op()[1]["status"],"first_sample")
        for step in (120,140):
            self.now=step
            self.assertEqual(self.op()[1]["status"],"first_sample")
        self.now=160
        self.total+=6_000_000
        self.c.tick()
        result=self.op()[1]
        self.assertEqual(result["rows"],[{"label":"단말 01","bytes":"6000000","average_mbps":0.8,"seconds":60}])
        self.assertEqual(self.op(owner="other")[1]["status"],"idle")
        self.assertEqual(self.op("stop")[1]["rows"],result["rows"])
        self.assertTrue(self.op()[1]["ended"])
        self.assertNotIn("hidden-device",repr(result))
        self.target=None
        self.assertEqual(self.op()[0],404)

    def test_idle_or_discard_stops_owner_only_and_rejects_late_results(self):
        self.op("start")
        self.c.tick()
        other="c"*32
        self.assertEqual(self.op("start",tab=other)[0],200)
        self.op("discard",tab=other)
        self.assertTrue(self.c.controller_active("slot"))
        self.assertEqual(self.op("discard")[1]["status"],"discarded")
        self.now=160
        self.c.tick()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.op()[1]["status"],"idle")
        self.view="d"*32
        self.op("start")
        self.c.tick()
        self.now=460
        self.c.tick()
        self.assertEqual(len(self.calls),2)
        self.assertTrue(self.op()[1]["ended"])

    def test_discard_winning_http_race_does_not_allow_late_start(self):
        self.assertEqual(self.op("discard"),(200,{"status":"discarded"}))
        self.assertEqual(self.op("start"),(409,{"error":"ap_usage_discarded"}))
        self.c.tick()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.op("start",tab="e"*32)[0],200)
        self.c.tick()
        self.assertEqual(len(self.calls),1)

    def test_view_cannot_drop_scope_and_membership_loss_cancels_owned_lease(self):
        settings = {"allowed": frozenset({"slot"}), "scope_key": ("all", "rf-test", "area-test")}
        self.assertEqual(self.op("start", allowed=frozenset(), scope_key=settings["scope_key"])[0], 404)
        self.assertEqual(self.op("start", **settings)[0], 200)
        self.assertEqual(self.op()[0], 404)
        self.assertTrue(self.c.controller_active("slot"))
        self.assertEqual(self.op(allowed=frozenset(), scope_key=settings["scope_key"])[0], 404)
        self.assertFalse(self.c.controller_active("slot"))
        self.c.tick()
        self.assertEqual(self.calls, [])

    def test_deadline_keeps_last_valid_two_samples_at_120_and_240_seconds(self):
        self.op("start")
        self.now=220
        self.c.tick()
        self.now=340
        self.total+=120_000_000
        self.c.tick()
        self.now=400
        self.c.tick()
        result=self.op()[1]
        self.assertEqual(len(self.calls),2)
        self.assertTrue(result["ended"])
        self.assertEqual(result["rows"][0]["seconds"],120)
        self.assertEqual(result["rows"][0]["bytes"],"120000000")
        self.assertEqual(self.op("discard")[1]["status"],"discarded")
        self.assertEqual(self.op()[1]["status"],"idle")


class SsidSummaryTests(unittest.TestCase):
    def setUp(self):
        self.ap = {"name": "ap", "ip": "192.0.2.1", "mac": "02:00:00:00:00:01", "roles": ["A"]}

    def row(self, client, bss, ssid):
        return dict(ap_name=self.ap["name"], client_mac=client, bssid=bss, ssid=ssid, active=True)

    def summary(self, bsses, associations, *, radios=None, source="desktop", available=True):
        if radios is None:
            radios=[dict(band="5GHz",controller="wlc",freshness="observed",display_fresh=True)]
        aggregate = unique_ssid_counts(
            [self.ap], [self.ap], bsses, merge_association_tables([associations]), 100,
        )
        target = dict(
            id="a"*32, physical_id="site:"+self.ap["mac"], ap_name=self.ap["name"], controller="wlc",
            _radios=radios, _bsses=[dict(row, controller="wlc", bss_at="fixture timestamp") for row in bsses],
        )
        cache = {
            "ssid_counts": {"wlc": aggregate},
            "slots": {"wlc": {"running": True, "sources": [
                {"command": "show ap bss-table", "status": "parsed", "last_success_at": 100},
            ]}},
        }
        return ap_summary(target, {"published_at": 100}, source=source, available=available, cache=cache, now=105)

    def test_no_bss_sum_roaming_conflict_hidden_and_exact_names(self):
        row = self.row
        bsses = [row(None, "b1", "Guest"), row(None, "b2", "Guest"), row(None, "b3", "guest "),
                 row(None, "b4", ""), row(None, "b5", "Conflict")]
        assoc = [row("dup", "b1", "Guest"), row("dup", "b1", "Guest"), row("second", "b2", "Guest"),
                 row("roam", "b4", ""), row("roam", "b5", "Conflict")]
        result = self.summary(bsses, assoc)
        self.assertEqual([(r["name"], r["clients"]) for r in result["ssids"]],
                         [("Guest", 2), ("guest ", 0), (None, None), ("Conflict", None)])
        self.assertNotIn("dup", repr(result))
        self.assertEqual(self.summary(bsses, assoc, source="service")["ssids"], [])
        self.assertTrue(all(r["clients"] is None for r in self.summary(bsses, assoc, available=False)["ssids"]))

    def test_same_name_ssid_new_bssid_or_unverified_owner_does_not_reuse_count(self):
        row=self.row
        bsses=[row(None,"old-bss","Staff")]
        aggregate=unique_ssid_counts([self.ap],[self.ap],bsses,
                                     merge_association_tables([[row("hidden-client","old-bss","Staff")]]),100)
        radio=dict(band="5GHz",controller="wlc",freshness="observed",display_fresh=True)
        target=dict(id="a"*32,physical_id="site:"+self.ap["mac"],ap_name=self.ap["name"],controller="wlc",
                    _radios=[radio],_bsses=[dict(bsses[0],controller="wlc",bss_at="fixture")])
        cache={"ssid_counts":{"wlc":aggregate},"slots":{"wlc":{"running":True,"sources":[
            {"command":"show ap bss-table","status":"parsed","last_success_at":100}]}}}
        def count(**updates):
            return ap_summary(dict(target,**updates),{"published_at":100},
                              source="desktop",available=True,cache=cache,now=105)["ssids"][0]["clients"]
        self.assertEqual(count(),1)
        self.assertIsNone(count(_bsses=[dict(target["_bsses"][0],bssid="new-bss")]))
        self.assertIsNone(count(_radios=[]))
        self.assertIsNone(count(_client_owner_conflict=True))

    def test_four_bss_two_ssid_counts_and_two_independent_radios(self):
        bands = (("5GHz", 44, 94, 5), ("2.4GHz", 6, 24, 2))
        radios = [
            dict(band=band, channel=channel, utilization=util, interference=interference,
                 observed_at=100, freshness="observed", display_fresh=True, controller="wlc")
            for band, channel, util, interference in bands
        ]
        bsses = [
            self.row(None, f"b{index}", label)
            for index, label in enumerate(("Staff", "Staff", "Guest", "Guest"))
        ]
        assoc = [
            dict(bsses[bss], client_mac=f"fixture-station-{bss}-{station}")
            for bss, count in enumerate((3, 3, 1, 1))
            for station in range(count)
        ]
        result = self.summary(bsses, assoc + [assoc[0], assoc[-1]], radios=radios)
        self.assertEqual([(row["name"], row["clients"]) for row in result["ssids"]], [("Staff", 6), ("Guest", 2)])
        self.assertEqual(
            [(row["band"], row["channel"], row["utilization"], row["interference"]) for row in result["radios"]],
            list(bands),
        )
        self.assertNotIn("fixture-station-", repr(result))

        conflicting_radios = radios + [dict(radios[0], controller="peer")]
        conflict = self.summary(bsses, assoc, radios=conflicting_radios)
        self.assertTrue(all(row["clients"] is None for row in conflict["ssids"]))
