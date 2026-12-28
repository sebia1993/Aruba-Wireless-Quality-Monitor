"""N-T05: actual AP radio maximum and independently scoped browser preferences."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import PASSWORD, fixture_spki, login, submit_form
from tools.ui3_incident_rf_filters import ROLES, service_fixture
from tools.ui3_reference_thresholds import open_settings
from tools.ui3_routes import open_ap_mode, open_all_ap


def seed(store):
    now = int(time())
    ap = "fixture:02:00:00:00:00:01"
    for idx, (band, channel, clients) in enumerate((("2.4GHz",6,30),("5GHz",44,35))):
        store.save(Radio(ap + ":" + str(idx), ap, "DEMO-PAIR-35", "WLC-1", band, channel, now,
                         24, 3, -94, clients, source="aos8-cli-unvalidated"))
    view = DiagnosticView(store, lambda: now, key=b"settings-rf-local-proof")
    pipeline = {"mode":"standard","generation":1,"connected":True,"commands":{"show ap radio-summary":{
        "status":"success","last_success_at":now,"last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
    view.publish({"radio_observation":{"controllers":{"WLC-1":{"pipeline":pipeline,"strict_fresh":True,
        "identified_count":2,"last_db_commit_at":now}},"coherent_controllers":1,"expected_controllers":1}}, current=[])
    return view


def expect_pair(page, crowded=False):
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    row = page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(has_text="DEMO-PAIR-35")
    expect(row).to_have_count(1)
    # Combined clients and the busiest Radio use different scopes.
    expect(row).to_contain_text("65대")
    expect(row).not_to_contain_text("Radio 합산")
    badge = row.locator(".ap-client-alert-badge")
    if crowded:
        expect(badge).to_contain_text("과밀 참고")
        expect(badge).to_contain_text("35대")
        expect(badge).not_to_contain_text("65대")
    else:
        expect(badge).to_have_count(0)


def change_client_thresholds(page):
    form = open_settings(page)
    expect(form.get_by_label("단말 주의 (대)", exact=True)).to_have_value("40")
    expect(form.get_by_label("단말 과밀 (대)", exact=True)).to_have_value("60")
    form.get_by_label("단말 주의 (대)", exact=True).fill("25")
    form.get_by_label("단말 과밀 (대)", exact=True).fill("32")
    form.get_by_role("button", name="표시 기준 저장").click()
    page.locator("#reference-threshold-confirm").get_by_role("button", name="적용").click()
    expect(form.get_by_role("status")).to_contain_text("이 브라우저에 표시 기준을 저장했습니다")


def main():
    executable = os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        with Store(root/"svcstate"/"data", mode="diagnostic") as store:
            with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=executable) as browser:
                devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
                with patch.object(devices.operations.diagnostics,"view",return_value=seed(store)):
                    page = browser.new_page()
                    page.goto(url+"#settings="+key)
                    expect_pair(page)
                    change_client_thresholds(page)
                    expect_pair(page, crowded=True)
                    isolated = browser.new_page()
                    isolated.goto(url+"#settings="+key)
                    expect_pair(isolated)
                assert not devices.monitor.requests
            with patch.dict(ROLES, {"fixture-other": "operator"}), service_fixture(root/"https", seed(store)) as (url,cert), pw.chromium.launch(
                    executable_path=executable,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page = browser.new_page()
                login(page,url,"operator")
                expect_pair(page)
                change_client_thresholds(page)
                expect_pair(page, crowded=True)
                isolated = browser.new_page()
                login(isolated,url,"operator")
                expect_pair(isolated)
                submit_form(page,url,"/auth/logout",page.get_by_role("button",name="로그아웃",exact=True))
                page.goto(url)
                page.locator('input[name="username"]').fill("fixture-other")
                page.locator('input[name="password"]').fill(PASSWORD)
                submit_form(page,url,"/auth/login",page.get_by_role("button",name="로그인",exact=True))
                expect(page.locator("#role")).to_have_text("권한: 운영자")
                expect_pair(page)
                submit_form(page,url,"/auth/logout",page.get_by_role("button",name="로그아웃",exact=True))
                login(page,url,"operator")
                expect_pair(page, crowded=True)
                assert not (root/"svcstate"/"config"/"rf-quality-policy.json").exists()
    print("Same-sample 30/35 AP shows 35 without default warning; personal scope isolated by browser and HTTPS account")


if __name__ == "__main__":
    main()
