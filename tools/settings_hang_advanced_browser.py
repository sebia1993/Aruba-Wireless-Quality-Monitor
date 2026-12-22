"""Synthetic S11: folded Hang settings, a denied save, and a true local readback."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.service_config import load_hang_policy
from tools.desktop_http_fixture import server


def run():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp).resolve()
        with server(root) as (base, token, devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","synthetic-only",False,["192.0.2.42"])
            original = devices.profiles.list()
            page = browser.new_page()
            attempts = []

            def record(route):
                req = route.request
                fields = req.post_data_json
                if fields.get("source") == "/api/hang/policy" and "fields" in fields:
                    attempts.append(fields["fields"])
                    if len(attempts) == 1:
                        route.fulfill(status=409,json={"error":"stop_collection_before_policy_change"})
                        return
                route.continue_()

            page.route("**/api/desktop/analysis",record)
            # Only substitute SCM observation; the application keeps its real
            # collection owner guard, storage and same-origin authorization.
            with patch.object(devices.operations,"_service_state",return_value="stopped"), \
                    patch("awqm.desktop_app.service_state",return_value="stopped"):
                page.goto(base + "#settings=" + token)
                page.locator("#nav [data-view=settings]").click()
                page.get_by_role("tab",name="수집 및 알림").click()
                details = page.locator("#v15-hang-advanced-details")
                summary = details.locator(":scope > summary")
                group = details.get_by_role("group",name="AP Hang 관찰 설정")
                heading = details.get_by_role("heading",name="AP Hang 관찰")
                expect(details).not_to_have_attribute("open","")
                expect(heading).to_have_count(0)
                summary.click()
                expect(group.get_by_role("button",name="켜기",exact=True)).to_have_attribute("aria-pressed","true")
                summary.click()
                expect(group).to_be_hidden()
                assert not attempts and load_hang_policy(root).enabled
                summary.click()
                off = group.get_by_role("button",name="끄기",exact=True)
                off.click()
                expect(details.get_by_role("status")).to_have_text("수집을 중지한 뒤 관찰 설정을 변경하세요.")
                expect(off).to_have_attribute("aria-pressed","false")
                expect(off).to_be_focused()
                assert load_hang_policy(root).enabled
                off.click()
                expect(off).to_have_attribute("aria-pressed","true")
                expect(details.get_by_role("status")).to_have_text("설정을 저장했습니다.")
                assert not load_hang_policy(root).enabled
                page.reload()
                page.locator("#nav [data-view=settings]").click()
                page.get_by_role("tab",name="수집 및 알림").click()
                expect(group).to_be_hidden()
                summary.click()
                expect(off).to_have_attribute("aria-pressed","true")
                assert attempts == [{"enabled":"false"},{"enabled":"false"}]
                assert devices.profiles.list() == original
                assert not devices.monitor.requests


if __name__ == "__main__":
    run()
