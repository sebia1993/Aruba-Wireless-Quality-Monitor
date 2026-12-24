"""Exercise the actual two-step paths for secondary operations views."""


def open_settings_category(page, label):
    """Enter through the visible Desktop tabs or the unchanged Service hub."""
    if page.locator('body[data-host="desktop"]').count():
        tabs = {"장비 관리":"devices", "모니터링":"collection", "데이터 관리":"data", "고급 설정":"collection"}
        if label not in tabs:
            raise ValueError("unknown Desktop settings category")
        target = page.locator(f'#settings-tabs [data-settings-tab="{tabs[label]}"]')
        if not target.is_visible():
            page.locator("#nav [data-view=settings]").click()
        target.click()
        if label=="고급 설정":
            panel = page.locator("#settings-collection-quality")
            if not panel.evaluate("node=>node.open"):
                panel.locator(":scope > summary").click()
        return
    menu = page.get_by_role("navigation", name="설정 바로가기", exact=True)
    if not menu.is_visible():
        back = page.get_by_role("button", name="설정으로 돌아가기", exact=True)
        if back.is_visible():
            back.click()
        else:
            page.locator("#nav [data-view=settings]").click()
    menu.get_by_role("button", name=label, exact=True).click()


def expand_settings_backup(page):
    """Open the real Desktop data backup disclosure, preserving Service layout."""
    panel=page.locator("#settings-backup-primary")
    if panel.count() and not panel.evaluate("node=>node.open"):
        panel.locator(":scope > summary").click()
    return page.locator("#operator-unified-settings-bundle")


def open_settings_backup(page):
    open_settings_category(page,"데이터 관리")
    return expand_settings_backup(page)


def expand_advanced_settings(page):
    open_settings_category(page,"모니터링")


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
    if not page.locator("#ap-interest-menu").count():
        page.locator("#nav [data-view=observations]").click()
        page.locator("#quality-ap").click()
    expand_ap_secondary(page)
    menu = page.locator("#ap-interest-menu")
    menu.wait_for()
    if not menu.evaluate("n=>n.open"):
        menu.locator(":scope > summary").click()
    menu.get_by_role("button", name="내 관심 장비" if pinned else "관심 대상", exact=True).click()


def open_display_options(page):
    if not page.locator("#settings-tabs").is_visible():
        open_settings_category(page,"장비 관리")
    panel = page.locator("#operator-display-settings")
    if not panel.evaluate("n=>n.open"):
        panel.locator(":scope > summary").click()
    return panel


def open_wlc_card(page, slot="WLC-1"):
    page.locator("#nav [data-view=overview]").click()
    page.get_by_role("button", name=f"{slot} 관측 조회", exact=True).click()
    return page.locator("#detailBody")


def expand_ap_secondary(page):
    """Open the native AP disclosure only when needed."""
    details = page.locator("#ap-secondary-tools")
    if details.count() and not details.evaluate("n=>n.open"):
        details.locator(":scope > summary").click()


def expand_ap_filters(page):
    """Keep existing browser scenarios operating the genuine AP filter UI."""
    panel = page.locator("#obs-radio-filter-details")
    active = page.locator('#ap-mode-ap[aria-pressed="true"]')
    if active.count() and panel.count() and not panel.evaluate("n=>n.open"):
        panel.locator(":scope > summary").click()


def open_data_management(page):
    """Use the visible settings route and return the body-only import control."""
    tab = page.locator('#settings-tabs [data-settings-tab="data"]')
    if not tab.is_visible():
        page.locator('#nav [data-view="settings"]').click()
    tab.click()
    tab.wait_for()
    entry = page.locator("#content [data-open-offline-analysis]")
    entry.wait_for()
    return entry


def expand_incident_tools(page):
    """Use the visible investigation disclosure before opening an older tool."""
    tools = page.locator("#incident-investigation-tools")
    tools.wait_for()
    if not tools.evaluate("node => node.open"):
        tools.locator(":scope > summary").click()


def open_ap_equipment(surface):
    """Reveal the AP equipment editor via its native keyboard disclosure."""
    panel = surface.locator(".ap-summary-equipment")
    summary = panel.locator(":scope > summary")
    summary.wait_for(state="visible")
    if panel.get_attribute("open") is None:
        summary.press("Enter")


def open_all_ap(page):
    """Explicitly select the complete inventory for existing AP list tests.

    AP incident review is intentionally the default and can be empty.
    Preserve each inventory assertion by navigating the actual All AP control.
    """
    from playwright.sync_api import expect
    card=page.locator('#obs-hub [data-ap-review-mode="all"]')
    expect(card).to_be_visible()
    expect(page.locator("#obs-hub .obs-hub-body")).to_have_attribute("aria-busy","false")
    if card.get_attribute("aria-pressed")!="true":
        card.click()
    expect(card).to_have_attribute("aria-pressed","true")
    expect(page.locator("#obs-hub .obs-hub-body")).to_have_attribute("aria-busy","false")
