import unittest

from awqm.ap_stability import APStatusHistory

MAC = "02:00:00:00:00:01"


def ap(status, mac=MAC, model="535"):
    return {"mac": mac, "status": status, "model": model}


class APStatusHistoryTests(unittest.TestCase):
    def test_two_explicit_transitions_in_window(self):
        t = APStatusHistory()
        for stamp, status in ((0, "Up 1d"), (500, "Down"), (1000, "Up 2m")):
            t.record([ap(status)], stamp)
        self.assertEqual(t.alert(MAC, 1000), 2)
        self.assertIsNone(t.alert(MAC, 2301))

    def test_missing_unknown_and_ambiguous_rows_break_continuity(self):
        for rows in ([], [ap("Initializing")], [ap("Down"), ap("Up")], [ap("Down", None)], [ap("Down", model="AP-505")]):
            with self.subTest(rows=rows):
                t = APStatusHistory()
                t.record([ap("Up")], 0)
                t.record(rows, 200)
                t.record([ap("Down")], 400)
                t.record([ap("Up")], 600)
                self.assertIsNone(t.alert(MAC, 600))

    def test_failed_round_and_large_gap_break_continuity(self):
        for gap in (None, 1900):
            t = APStatusHistory()
            t.record([ap("Up")], 1)
            t.record([ap("Down")], 2)
            if gap is None:
                t.reset()
                gap = 3
            t.record([ap("Up")], gap)
            self.assertIsNone(t.alert(MAC, gap))

    def test_duplicate_stamp_and_state_do_not_count(self):
        t = APStatusHistory()
        t.record([ap("Up")], 1)
        t.record([ap("Down")], 2)
        t.record([ap("Up")], 2)
        t.record([ap("Down")], 3)
        self.assertIsNone(t.alert(MAC, 3))


class APClientDropTests(unittest.TestCase):
    def setUp(self):
        from awqm.ap_stability import APClientDropHistory, comparable_client_counts

        self.tracker = APClientDropHistory()
        self.project = comparable_client_counts
        self.host = "192.0.2.10"
        self.ip = "192.0.2.11"
        self.inv = [{**ap("Up 1m"), "name": "A", "ip": self.ip, "switch_ip": self.host}]

    def measures(self, n, *, asserted=None, owner="A", band="5GHz", inv=None, other=()):
        active = [{"name":"A", "ip":self.ip, "roles":[owner], "radios":[
            {"radio_id":1, "band":band, "clients": n if asserted is None else asserted}]}]
        clients = [{"client_mac": f"02:01:02:03:04:{i:02x}", "ap_name":"A",
                    "bssid":"02:00:00:00:00:11", "ssid":"example", "active":True} for i in range(n)]
        return self.project(self.inv if inv is None else inv, active, [*clients, *other], self.host)

    def test_uses_exact_integer_threshold_and_explicit_zero(self):
        for i, (n1, n2, expected) in enumerate(((10,5,(10,5)),(11,6,None),(9,1,None),(10,0,(10,0)))):
            with self.subTest(n1=n1,n2=n2):
                self.tracker.reset()
                self.tracker.record(self.measures(n1), 300+i*500)
                self.tracker.record(self.measures(n2), 400+i*500)
                self.assertEqual(self.tracker.alert(MAC, 401+i*500), expected)

    def test_unknown_zero_ambiguous_owner_and_mixed_client_claims_fail_closed(self):
        conflict={"client_mac":"02:01:02:03:04:00","ap_name":"OTHER","bssid":"02:00:00:00:00:12",
                  "ssid":"example","active":True}
        for sample in (self.measures(0,asserted=1), self.measures(5,owner="SA"), self.measures(5,inv=self.inv*2),
                       self.measures(5,other=[conflict]), self.measures(5,inv=[{**self.inv[0],"switch_ip":"192.0.2.21"}])):
            self.assertEqual(sample, {})

    def test_duplicate_expiring_and_changed_coverage_not_compared(self):
        self.tracker.record(self.measures(10), 1000)
        self.tracker.record(self.measures(1), 1000)
        self.assertIsNone(self.tracker.alert(MAC, 1000))
        self.tracker.record(self.measures(5,band="2.4GHz"), 1100)
        self.assertIsNone(self.tracker.alert(MAC, 1100))
        self.tracker.record(self.measures(10), 1200)
        self.tracker.record(self.measures(0), 3201)
        self.assertIsNone(self.tracker.alert(MAC, 3201))

    def test_unknown_round_breaks_continuity_and_alert_expires(self):
        self.tracker.record(self.measures(10), 1000)
        self.tracker.record({}, 1050)
        self.tracker.record(self.measures(2), 1100)
        self.assertIsNone(self.tracker.alert(MAC, 1100))
        self.tracker.record(self.measures(10), 1200)
        self.tracker.record(self.measures(5), 1250)
        self.assertEqual(self.tracker.alert(MAC, 1250), (10,5))
        self.assertIsNone(self.tracker.alert(MAC, 3051))
