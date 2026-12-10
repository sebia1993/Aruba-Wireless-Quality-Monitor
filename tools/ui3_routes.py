"""Exercise the actual two-step paths for secondary operations views."""


def expand_advanced_settings(page):
    panel = page.locator("#settings-advanced")
    if not panel.is_visible():
        page.locator("#nav [data-view=settings]").click()
    if panel.get_attribute("open") is None:
        panel.locator("summary").click()


def open_secondary(page, view):
    if view == "incidents":
        if not page.locator("#quality-pages").is_visible():
            page.locator("#nav [data-view=observations]").click()
        page.locator("#quality-incidents").click()
    elif view == "diagnostics":
        expand_advanced_settings(page)
        page.locator("#advanced-diagnostics").click()
    else:
        raise ValueError("unknown secondary view")
