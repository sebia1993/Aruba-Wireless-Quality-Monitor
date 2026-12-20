"""Verify account-local advice settings and their effect on visible Radio metrics."""
from tools.ui3_routes import open_ap_mode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def open_settings(page):
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="quality"]').click()
    form = page.locator("#operator-reference-thresholds")
    expect(form).to_be_visible()
    return form


def check(page):
    page.set_default_timeout(6500)
    form = open_settings(page)
    labels = ["단말 주의 (대)", "단말 과밀 (대)", "채널 사용률 주의 (%)", "채널 사용률 위험 (%)"]
    fields = [form.get_by_label(label, exact=True) for label in labels]
    for field, value in zip(fields,("40","60","50","75")):
        expect(field).to_have_value(value)
    form.get_by_label("채널 사용률 위험 (%)").fill("40")
    form.get_by_role("button",name="표시 기준 저장").click()
    expect(form.locator('[role="status"]')).to_contain_text("낮아야")
    for field, value in zip(fields,("8","17","20","25")):
        field.fill(value)
    def preference_key():
        return page.evaluate("Object.keys(localStorage).find(k=>k.startsWith('awqm_ui_prefs_v1-'))")
    page.evaluate("()=>{const k=Object.keys(localStorage).find(x=>x.startsWith('awqm_ui_prefs_v1-'));if(!k)throw Error('missing preference fixture')}")
    before = page.evaluate("k=>localStorage.getItem(k)", preference_key())
    preview = page.locator("#reference-threshold-confirm")
    form.get_by_role("button",name="표시 기준 저장").click()
    expect(preview).to_be_visible()
    expect(preview).to_contain_text("40 → 8")
    expect(preview).to_contain_text("75 → 25")
    assert page.evaluate("k=>localStorage.getItem(k)", preference_key()) == before
    preview.get_by_role("button",name="취소").click()
    expect(preview).to_have_count(0)
    assert page.evaluate("k=>localStorage.getItem(k)", preference_key()) == before
    expect(fields[0]).to_have_value("8")
    form.get_by_role("button",name="표시 기준 저장").click()
    key = preference_key()
    page.evaluate("k=>{const p=JSON.parse(localStorage.getItem(k));p.referenceThresholds={clientWatch:10,clientDanger:40,rfWatch:45,rfDanger:80};localStorage.setItem(k,JSON.stringify(p))}",key)
    preview.get_by_role("button",name="적용").click()
    expect(form.locator('[role="status"]')).to_contain_text("다른 탭")
    assert page.evaluate("k=>JSON.parse(localStorage.getItem(k)).referenceThresholds.clientWatch",key)==10
    form.get_by_role("button",name="표시 기준 저장").click()
    expect(preview).to_contain_text("10 → 8")
    preview.get_by_role("button",name="적용").click()
    expect(form.locator('[role="status"]')).to_contain_text("저장했습니다")
    expect(form).to_contain_text("수집 보호, 장애 판정, 알림 기준은 바뀌지 않습니다.")

    def radio():
        page.locator('#nav [data-view="observations"]').click()
        open_ap_mode(page, "radios")
        row = page.locator('table[data-column-schema="obs-radios"] tbody tr').filter(has_text="DEMO-RF-1")
        expect(row).to_be_visible()
        return row
    row = radio()
    expect(row.locator('progress[value="28"]')).to_have_attribute("data-tone","bad")
    expect(row.locator('[data-radio-crowd="true"]')).to_have_text("단말 과밀")
    expect(row.locator('[data-radio-crowd="true"]')).to_have_attribute("title",
        "이 Radio의 동시 관측 단말이 화면 기준(8대 주의 / 17대 과밀)에 도달했습니다. AP 전체 단말 수나 장애 판정이 아닙니다.")
    page.reload()
    form = open_settings(page)
    for field, value in zip(fields,("8","17","20","25")):
        expect(field).to_have_value(value)
    form.get_by_role("button",name="표시 기준 기본값 복원").click()
    expect(preview).to_contain_text("8 → 40")
    preview.get_by_role("button",name="적용").click()
    expect(form.locator('[role="status"]')).to_contain_text("기본 표시 기준")
    history=form.locator("#operator-threshold-history")
    history.locator("summary").click()
    rows=history.locator("tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("기본 표시 기준 복원")
    expect(rows.nth(1)).to_contain_text("표시 기준 변경")
    expect(history).not_to_contain_text("10 → 8")
    for field, value in zip(fields,("40","60","50","75")):
        expect(field).to_have_value(value)
    row = radio()
    expect(row.locator('progress[value="28"]')).to_have_attribute("data-tone","good")
    expect(row.locator('[data-radio-crowd="true"]')).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840})
                page.goto(url+"#settings="+token)
                check(page)
            assert not devices.monitor.requests
            print("Desktop reference settings PASS",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as browser:
            page=browser.new_page(viewport={"width":1200,"height":840})
            login(page,url,"operator")
            check(page)
            print("Authenticated Service reference settings PASS",flush=True)


if __name__=="__main__":
    main()
