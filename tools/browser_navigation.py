"""Follow the visible primary and secondary routes in the four-screen interface."""

_PARENT = {
    "radios": "observations", "clients": "observations", "rf": "observations",
    "history": "workbench", "settings": "settings", "operations": "settings", "admin": "settings",
}


def open_view(page, view):
    parent = _PARENT.get(view)
    if parent is None:
        button = page.locator(f'#nav [data-view="{view}"]')
    else:
        button = page.locator(f'#section-links [data-view="{view}"]')
        if not button.is_visible():
            entry = "#settings-entry" if parent == "settings" else f'#nav [data-view="{parent}"]'
            page.locator(entry).click()
    button.click()
    return button


def open_stored_tables(page):
    """Expand the saved WLC output reached from the observation screen."""
    page.locator(".observation-console").wait_for(state="visible")
    pane = page.locator("#local-observation-pane")
    if not pane.evaluate("element => element.open"):
        pane.locator("summary").first.click()
