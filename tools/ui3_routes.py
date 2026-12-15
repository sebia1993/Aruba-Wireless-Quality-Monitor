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
