"""Exercise the actual two-step paths for secondary operations views."""


def expand_advanced_settings(page):
    if not page.locator("#settings-tabs").is_visible():
        page.locator("#nav [data-view=settings]").click()
    page.locator('[data-settings-tab="collection"]').click()


def open_secondary(page, view):
    if view == "incidents":
        if not page.locator("#quality-pages").is_visible():
            page.locator("#nav [data-view=observations]").click()
        page.locator("#quality-incidents").click()
    elif view == "diagnostics":
        expand_advanced_settings(page)
        page.get_by_role("button", name="수집 진단 화면 열기", exact=True).click()
    else:
        raise ValueError("unknown secondary view")


def open_ap_mode(page, key):
    """Use visible AP actions, including the collapsed comparison tools."""
    if key not in ("ap", "radios", "ssids"):
        raise ValueError("unknown AP view")
    if key != "ap":
        menu = page.locator("#ap-compare-search")
        menu.wait_for()
        if not menu.evaluate("n=>n.open"):
            menu.locator(":scope > summary").click()
    page.locator("#ap-mode-" + key).click()


def open_interest(page, pinned=False):
    if not page.locator("#ap-interest-menu").is_visible():
        page.locator("#nav [data-view=observations]").click()
        page.locator("#quality-ap").click()
    menu = page.locator("#ap-interest-menu")
    menu.wait_for()
    if not menu.evaluate("n=>n.open"):
        menu.locator(":scope > summary").click()
    menu.get_by_role("button", name="내 관심 장비" if pinned else "관심 대상", exact=True).click()


def open_display_options(page):
    if not page.locator("#settings-tabs").is_visible():
        page.locator("#nav [data-view=settings]").click()
    panel = page.locator("#operator-display-settings")
    if not panel.evaluate("n=>n.open"):
        panel.locator(":scope > summary").click()
    return panel


def open_wlc_card(page, slot="WLC-1"):
    page.locator("#nav [data-view=overview]").click()
    page.get_by_role("button", name=f"{slot} 관측 조회", exact=True).click()
    return page.locator("#detailBody")
