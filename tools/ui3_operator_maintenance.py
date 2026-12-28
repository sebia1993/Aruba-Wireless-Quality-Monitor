"""Loopback DOM regression for temporary AP display separation."""
from tools.ui3_routes import open_ap_mode, open_all_ap
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def apply_in_ap_detail(page, choice="hour"):
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    rows=page.locator('table[data-column-schema="obs-ap"] tbody tr')
    row=rows.filter(has_text="DEMO-RF-4")
    row.get_by_role("button",name="DEMO-RF-4",exact=True).click()
    page.locator("#detailBody").get_by_label("점검 중 숨김").select_option(choice)
    expect(row).to_contain_text("점검 중")
    expect(rows.last).to_contain_text("DEMO-RF-4")
    page.keyboard.press("Escape")
    page.locator("#nav [data-view=overview]").click()


def verify(page):
    page.locator("#nav [data-view=overview]").click()
    overview=page.locator(".wlc-coverage")
    expect(page.locator("[data-focus-key=overview-quality]")).to_be_visible()
    expect(page).to_have_title(re.compile(r"\(2\) 위험 참고"))
    icon=page.locator("#operator-browser-icon")
    expect(icon).to_have_attribute("href","/tab-bad.svg")
    assert page.evaluate("""async()=> {
        const r=await fetch(document.querySelector("#operator-browser-icon").href);
        return r.ok && r.headers.get("Content-Type").startsWith("image/svg+xml");
    }""")
    apply_in_ap_detail(page)
    expect(overview).not_to_contain_text("DEMO-RF-4")
    expect(overview).to_contain_text("점검 제외 1대")
    expect(overview).to_contain_text("DEMO-RF-2")
    expect(page).to_have_title(re.compile(r"\(1\) 위험 참고"))
    chip=page.locator("#operator-maintenance")
    expect(chip.locator("summary")).to_have_text("점검 중 1대")
    page.reload()
    expect(chip.locator("summary")).to_have_text("점검 중 1대")
    expect(overview).not_to_contain_text("DEMO-RF-4")
    key=page.evaluate("Object.keys(localStorage).find(k=>k.startsWith('awqm-display-maintenance-v1-'))")
    original=page.evaluate("k=>JSON.parse(localStorage.getItem(k))",key)
    chip.locator("summary").click()
    chip.get_by_role("button",name="해제").click()
    expect(chip).to_be_hidden()
    expect(overview).to_contain_text("DEMO-RF-4")
    expect(page).to_have_title(re.compile(r"\(2\) 위험 참고"))
    undo=page.get_by_role("button",name="점검 표시 변경 실행 취소")
    expect(undo).to_be_visible()
    undo.click()
    expect(chip).to_be_visible()
    assert page.evaluate("k=>JSON.parse(localStorage.getItem(k))",key)==original
    expect(overview).not_to_contain_text("DEMO-RF-4")
    if chip.get_attribute("open") is None:
        chip.locator("summary").click()
    chip.get_by_role("button",name="해제").click()
    expect(chip).to_be_hidden()
    other=[[original[0][0],original[0][1]-60000]]
    page.evaluate("([k,entries])=>localStorage.setItem(k,JSON.stringify(entries))",[key,other])
    undo.click()
    expect(page.locator("#notice")).to_contain_text("되돌리지 않았습니다")
    assert page.evaluate("k=>JSON.parse(localStorage.getItem(k))",key)==other
    page.evaluate("k=>localStorage.removeItem(k)",key)
    expect(overview).to_contain_text("DEMO-RF-4")



if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (base, token, devices), pw.chromium.launch() as b:
            devices.dispatch(dict(action="configure", username="fixture", password="fixture-only",
                                  remember=False, hosts=["192.0.2.1"]))
            page=b.new_page(viewport={"width":1366,"height":768})
            page.set_default_timeout(6500)
            page.clock.install()
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page.goto(base+"#settings="+token)
                verify(page)
                apply_in_ap_detail(page)
                expect(page.locator("#operator-maintenance")).to_be_visible()
                page.clock.fast_forward(6000)
                expect(page.get_by_role("button",name="점검 표시 변경 실행 취소")).to_have_count(0)
                page.clock.fast_forward(3601000)
                expect(page.locator("#operator-maintenance")).to_be_hidden()
                expect(page.locator(".wlc-coverage")).to_contain_text("DEMO-RF-4")
            assert not devices.monitor.requests
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as b:
                page=b.new_page(viewport={"width":1366,"height":768})
                page.set_default_timeout(6500)
                login(page,url,"operator")
                verify(page)
                apply_in_ap_detail(page, "today")
                expect(page.locator("#operator-maintenance")).to_be_visible()
                page.get_by_role("button",name="로그아웃",exact=True).click()
                login(page,url,"admin")
                expect(page.locator(".wlc-coverage")).to_contain_text("DEMO-RF-4")
                expect(page.locator("#operator-maintenance")).to_be_hidden()
    print("Operator maintenance Chromium: PASS (Desktop & TLS overview, marking, ordering, reload and unmask)")
