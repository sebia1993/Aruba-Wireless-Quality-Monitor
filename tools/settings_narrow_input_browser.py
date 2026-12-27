"""S15 subset: synthetic Desktop browser keyboard/touch, not native Windows DPI."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


def fit(item):
    item.scroll_into_view_if_needed()
    expect(item).to_be_in_viewport(ratio=0.98)
    assert item.evaluate("""el => {
      const box=el.getBoundingClientRect();
      return box.left>=-1 && box.right<=document.documentElement.clientWidth+1;
    }""")


def exercise(page, *, touch):
    def activate(target):
        # Keyboard press does not wait for a disabled control. In that case
        # Enter would go to the previous tab instead of the requested button.
        expect(target).to_be_visible()
        expect(target).to_be_enabled()
        target.tap() if touch else target.press("Enter")

    nav = page.locator("#nav [data-view=settings]")
    if not nav.is_visible():
        activate(page.locator("#menu-toggle"))
    activate(nav)
    toggle = page.locator("#settings-menu-toggle")
    def expand_menu():
        if toggle.is_visible() and toggle.get_attribute("aria-expanded")=="false":
            activate(toggle)
    expand_menu()
    tabs = page.get_by_role("tablist", name="환경 설정 분류")
    devices = tabs.get_by_role("tab", name="장비 및 계정")
    collect = tabs.get_by_role("tab", name="수집 주기")
    data = tabs.get_by_role("tab", name="데이터 및 백업")
    expect(devices).to_have_attribute("aria-selected", "true")
    quality = tabs.get_by_role("tab",name="감시 및 알림")
    display = tabs.get_by_role("tab",name="화면 표시")
    for tab in (devices,collect,quality,data,display):
        fit(tab)
    activate(devices)
    expect(page.locator("#test-results tr[data-id]")).to_have_count(1, timeout=15000)
    append = page.locator("#show-append")
    activate(append)
    expect(append).to_have_attribute("aria-expanded", "true")
    field = page.locator("#append-device-hosts")
    expect(field).to_be_focused()
    fit(field)
    field.fill("192.0.2.10\ninvalid-address")
    preview = page.get_by_role("button", name="주소 먼저 확인")
    fit(preview)
    activate(preview)
    warning = page.locator("#append-device-result")
    expect(warning).to_contain_text("형식 오류 1건: 2행 1번째")
    fit(warning)

    expand_menu()
    if touch:
        activate(collect)
        expect(page.locator("#settings-tab-collection")).to_have_attribute("aria-selected","true")
        expand_menu()
        activate(data)
    else:
        devices.press("ArrowRight")
        expand_menu()
        expect(collect).to_be_focused()
        collect.press("ArrowRight")
        expand_menu()
        expect(quality).to_be_focused()
        quality.press("ArrowRight")
        expand_menu()
        expect(data).to_be_focused()
    expect(page.locator("#settings-tab-data")).to_have_attribute("aria-selected", "true")
    importer = page.get_by_role("button", name="수집 데이터 불러오기", exact=True)
    expect(importer).to_have_count(1)
    fit(importer)
    activate(importer)
    dialog = page.get_by_role("dialog",name="오프라인 분석 모드")
    expect(dialog).to_be_visible()
    fit(dialog)
    if touch:
        exit_button = dialog.get_by_role("button", name="분석 종료")
        fit(exit_button)
        activate(exit_button)
    else:
        page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(importer).to_be_focused()


def run():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        with server(Path(tmp).resolve()) as (url, key, devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.dispatch({"action":"configure","username":"fixture","password":"fixture-only",
                              "remember":False,"hosts":["192.0.2.10"]})
            for width,height,dpr,touch in ((1920,1080,1,False),(1366,768,1.25,False),
                                           (768,900,1.5,True),(430,800,1,True)):
                page = browser.new_page(viewport={"width":width,"height":height},
                                        device_scale_factor=dpr,has_touch=touch)
                try:
                    page.goto(url+"#settings="+key)
                    exercise(page,touch=touch)
                    print(f"PASS: {width}x{height} / DPR {dpr} / {'touch' if touch else 'keyboard'}",flush=True)
                finally:
                    page.close()
            assert not devices.monitor.requests


if __name__ == "__main__":
    run()
