"""Prove the geometry assertion does not accept a real visible scroll jump."""
import unittest
from tools.overview_anchor_geometry import assert_overview_anchors

class OverviewAnchorValidation(unittest.TestCase):
    def test_content_growth_above_visible_anchors_is_not_a_jump(self):
        before=dict(scroll=1961,viewport=700,documentHeight=3179,anchors=[[333.921875,32],[29.09375,28]])
        after=dict(scroll=2043,viewport=700,documentHeight=3261,anchors=[[333.890625,32],[29.0625,28]])
        assert_overview_anchors(before,after)

    def test_real_jump_and_unchanged_layout_drift_are_rejected(self):
        before=dict(scroll=100,viewport=700,documentHeight=1500,anchors=[[333,32],[29,28]])
        for after in (
            dict(scroll=182,viewport=700,documentHeight=1582,anchors=[[251,32],[-53,28]]),
            dict(scroll=100,viewport=700,documentHeight=1582,anchors=[[415,32],[111,28]]),
            dict(scroll=101,viewport=700,documentHeight=1500,anchors=[[332,32],[28,28]]),
            dict(scroll=100,viewport=700,documentHeight=1500,anchors=[[333,34],[29,28]])):
            with self.subTest(after=after),self.assertRaises(AssertionError):
                assert_overview_anchors(before,after)

    def test_absolute_stability_is_retained_when_layout_unchanged(self):
        before=dict(scroll=100,viewport=700,documentHeight=1500,anchors=[[333,32],[29,28]])
        assert_overview_anchors(before,dict(before))
