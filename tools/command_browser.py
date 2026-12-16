"""Open local command evidence through the visible Desktop control."""
from playwright.sync_api import expect


def open_command_browser(page):
    button = page.locator("#command-browser")
    expect(button).to_be_visible()
    if button.get_attribute("aria-expanded") == "false":
        expect(page.locator("#observations")).to_be_hidden()
        expect(page.locator("#readings tr, #source-results tr")).to_have_count(0)
        button.click()
    expect(page.locator("#observations")).to_be_visible()
