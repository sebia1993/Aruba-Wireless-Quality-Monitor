"""Strict viewport geometry assertions used by Chromium acceptance fixtures."""

def assert_overview_anchors(before, after):
    """No visible jump; absolute scroll is meaningful only for fixed layout.

    Two independently retained, visible controls must keep their viewport
    positions and dimensions, even if real content above grows. A 1px
    tolerance accommodates subpixel browser layout only, not a scroll jump.
    """
    assert before["viewport"] == after["viewport"], (before, after)
    assert len(before["anchors"]) == len(after["anchors"]) == 2, (before, after)
    delta_scroll = after["scroll"] - before["scroll"]
    unchanged = True
    for (top0, height0), (top1, height1) in zip(before["anchors"], after["anchors"], strict=True):
        assert 0 <= top0 < before["viewport"] and 0 <= top1 < after["viewport"], (before, after)
        assert top0 + height0 <= before["viewport"] and top1 + height1 <= after["viewport"], (before, after)
        assert height0 > 0 and abs(height1 - height0) <= 1, (before, after)
        assert abs(top1 - top0) <= 1, (before, after)
        delta_document_top = (after["scroll"] + top1) - (before["scroll"] + top0)
        assert abs(delta_scroll - delta_document_top) <= 1, (before, after)
        unchanged = unchanged and abs(delta_document_top) < 0.5
    # Do not replace the unchanged-layout absolute check with a tolerance:
    # the application must not drift when the anchor's document position
    # stays the same. Changes below the anchor also cannot excuse movement.
    if unchanged:
        assert after["scroll"] == before["scroll"], (before, after)

