import unittest
from unittest.mock import patch

from awqm.repeat_rf_aps import rank_repeat_rf_aps
from awqm.storage import day_start

END=day_start("20261213")
BASE=day_start("20261211")+9*3600


def rf(ap="private-ap-a", radio="private-radio-a", label="Fixture AP", seen=120, busy=60):
    return ap, radio, label, seen, busy


class RepeatRfApsTests(unittest.TestCase):
    def test_one_ap_per_hour_and_separate_equal_names(self):
        out=rank_repeat_rf_aps(END,[(BASE,[rf(),rf(radio="radio-other"),rf(ap="b",radio="r-b",busy=100)]),
                            (BASE+3600,[rf(label="Later AP"),rf(ap="b",radio="r-b",busy=40)])])
        self.assertEqual(out["coverage"]["observed_hours"],2)
        self.assertEqual([r["congested_hours"] for r in out["rows"]],[2,2])
        self.assertEqual([r["congested_radio_seconds"] for r in out["rows"]],[180,140])
        self.assertEqual([r["ap_name"] for r in out["rows"]],["Later AP","Fixture AP"])
        self.assertNotIn("private-",str(out))

    def test_repeat_frequency_first_and_five_cap(self):
        many=[rf(ap=f"key-{i}", radio=f"radio-{i}", label=f"AP-{i}", busy=30) for i in range(7)]
        high_once=rf(ap="once",radio="r-once",label="Single",seen=3600,busy=3600)
        out=rank_repeat_rf_aps(END,[(BASE,[*many,high_once]),(BASE+3600,many)])
        self.assertEqual(out["candidate_count"],7)
        self.assertEqual([r["ap_name"] for r in out["rows"]],[f"AP-{i}" for i in range(5)])

    def test_true_zero_and_unknown_have_separate_coverage(self):
        out=rank_repeat_rf_aps(END,[(BASE,[rf(busy=0)]),(BASE+3600,None),(BASE+2*3600,[])])
        self.assertEqual(out["status"],"partial_coverage")
        self.assertEqual(out["coverage"],{"eligible_hours":168,"observed_hours":1,
                                          "unknown_hours":166,"withheld_hours":1})
        self.assertEqual(out["candidate_count"],0)

    def test_duplicate_radio_contradiction_withholds_whole_hour(self):
        entries=[(BASE,[rf(),rf()]),(BASE+3600,[rf()]),(BASE+7200,[rf()])]
        out=rank_repeat_rf_aps(END,entries)
        self.assertEqual(out["coverage"]["withheld_hours"],1)
        self.assertEqual(out["rows"][0]["observed_hours"],2)
        self.assertEqual(out["rows"][0]["congested_radio_seconds"],120)

    def test_business_hours_and_scope_limit(self):
        out=rank_repeat_rf_aps(END,[(BASE-3600,[rf()]),(BASE,[rf()]),(BASE+8*3600,[rf()]),
                                   (BASE+9*3600,[rf()])],business_hours=True)
        self.assertEqual(out["coverage"]["eligible_hours"],45)
        self.assertEqual(out["rows"][0]["congested_hours"],2)
        self.assertEqual(out["rows"][0]["latest_congested_hour"],BASE+8*3600)
        with patch("awqm.repeat_rf_aps._MAX_IDENTITIES",1):
            out=rank_repeat_rf_aps(END,[(BASE,[rf()]),(BASE+3600,[rf()]),
                        (BASE+7200,[rf(ap="another",radio="different",label="Other AP")])])
            self.assertEqual(out["status"],"capacity")
            self.assertEqual(out["rows"],[])
            self.assertIsNone(out["candidate_count"])

    def test_unproven_shape_and_invalid_range(self):
        for bad in ((BASE+1,[rf()]),(END,[rf()]),(True,[rf()])):
            with self.assertRaises(ValueError):
                rank_repeat_rf_aps(END,[bad])
        for b in (rf(busy=121), rf(seen=True),rf(label="\x00"),rf(label="name\nsecond")):
            out=rank_repeat_rf_aps(END,[(BASE,[b])])
            self.assertEqual(out["coverage"]["withheld_hours"],1)
