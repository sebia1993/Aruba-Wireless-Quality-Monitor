"""Exercise the actual two-step paths for secondary operations views."""


SETTINGS_LABELS = ["장비 및 계정", "수집 주기", "감시 및 알림", "데이터 및 백업", "화면 표시"]


def open_settings_category(page, label):
    """Follow the visible shared menu, including the compact disclosure."""
    aliases = {"장비 관리":"장비 및 계정", "모니터링":"수집 주기", "데이터 관리":"데이터 및 백업"}
    label = aliases.get(label, label)
    if label not in SETTINGS_LABELS:
        raise ValueError("unknown settings category")
    if not page.locator("#settings-menu").is_visible():
        page.locator("#nav [data-view=settings]").click()
    toggle = page.locator("#settings-menu-toggle")
    if toggle.is_visible() and toggle.get_attribute("aria-expanded")=="false":
        toggle.click()
    page.locator("#settings-tabs").get_by_role("tab", name=label, exact=True).click()


def expand_observation_backup(page):
    panel = page.locator("#settings-observation-backup")
    panel.wait_for()
    if panel.evaluate("node=>node.tagName==='DETAILS'&&!node.open"):
        panel.locator(":scope > summary").click()
    return panel


def open_service_control(page):
    page.locator("#nav [data-view=overview]").click()
    # The HTTPS test fixture retains the legacy operations API for its
    # permission checks. No corresponding route is exposed in Desktop.
    assert page.url.startswith("https://")
    page.evaluate("window.awqmNavigate('operations',true,true)")


def expand_settings_backup(page):
    """Open the settings-only backup disclosure."""
    panel=page.locator("#settings-backup-primary")
    if panel.count() and panel.evaluate("node=>node.tagName==='DETAILS'&&!node.open"):
        panel.locator(":scope > summary").click()
    return page.locator("#operator-unified-settings-bundle")


def open_settings_backup(page):
    open_settings_category(page,"데이터 관리")
    return expand_settings_backup(page)


def expand_advanced_settings(page):
    open_settings_category(page,"모니터링")


def open_secondary(page, view):
    if view == "incidents":
        page.locator("#nav [data-view=observations]").click()
        expand_ap_secondary(page)
        page.locator("#ap-record-search").click()
        page.locator("#obs-hub #incident-index").wait_for()
    elif view == "diagnostics":
        page.locator("#nav [data-view=overview]").click()
        page.locator("[data-focus-key=overview-collection]").click()
    else:
        raise ValueError("unknown secondary view")


def open_ap_mode(page, key):
    """Use visible AP actions, including the collapsed comparison tools."""
    if key not in ("ap", "radios", "ssids"):
        raise ValueError("unknown AP view")
    active = page.locator("#ap-mode-" + key)
    active.wait_for(state="attached")
    if active.get_attribute("aria-pressed") == "true":
        return
    if key != "ap":
        expand_ap_secondary(page)
        menu = page.locator("#ap-compare-search")
        menu.wait_for()
        if not menu.evaluate("n=>n.open"):
            menu.locator(":scope > summary").click()
    page.locator("#ap-mode-" + key).click()


def open_interest(page, pinned=False):
    if not page.locator("#ap-interest-menu").count():
        page.locator("#nav [data-view=observations]").click()
    expand_ap_secondary(page)
    menu = page.locator("#ap-interest-menu")
    menu.wait_for()
    if not menu.evaluate("n=>n.open"):
        menu.locator(":scope > summary").click()
    menu.get_by_role("button", name="내 관심 장비" if pinned else "관심 대상", exact=True).click()


def open_display_options(page):
    open_settings_category(page,"화면 표시")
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
    open_settings_category(page, "데이터 및 백업")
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


def open_device_control(page, device):
    """Select a single device from the overview without starting a collection."""
    page.locator("#nav [data-view=overview]").click()
    control = page.locator("#overview-device-control")
    control.wait_for()
    if control.get_attribute("open") is None:
        control.locator(":scope > summary").click()
    page.locator("#collection-slot").select_option(device)


def start_existing_devices(page):
    """Start previously admitted Desktop devices, then enter command evidence."""
    from playwright.sync_api import expect
    page.locator("#nav [data-view=overview]").click()
    start = page.locator("#header-collection-action")
    expect(start).to_contain_text("정기 수집 시작")
    start.click()
    confirm = page.locator("#start-selected")
    # A stop or account change clears checkboxes. Select only existing devices
    # in that case, never a newly verified registration.
    if not page.locator("#overview-start-options input:checked").count():
        ids = page.evaluate("snapshot.slots.filter(s=>s.can_start_selected&&!s.registration_review).map(s=>s.id)")
        for ident in ids:
            page.locator(f'#overview-start-options input[value="{ident}"]').check()
    expect(confirm).to_be_enabled()
    with page.expect_response(lambda r: r.request.method == "POST"
            and r.url.endswith("/api/desktop/devices")
            and r.request.post_data_json.get("action") == "start_selected") as pending:
        confirm.click()
    assert pending.value.ok and pending.value.json()["ok"]
    page.locator("#nav [data-view=observations]").click()
