"""Exercise AP scoped RF grade and evidence in synthetic Desktop and Service."""
from tools.ui3_routes import open_all_ap, open_ap_mode, expand_ap_filters
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def check(page):
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    rows=page.locator('table[data-column-schema="obs-ap"] tbody tr')

    def row(idx):
        return rows.filter(has_text=f"DEMO-RF-{idx}")

    for idx, label, evidence in (
        (1, "기준 이내", "모두 참고 기준선 이내"),
        (2, "무선 위험 기준 도달", "사용률 75%"),
        (3, "주의 기준 도달", "사용률 62%"),
    ):
        badge=row(idx).locator(".ap-rf-grade")
        expect(badge).to_have_text(label)
        expect(badge).to_have_attribute("title", re.compile(re.escape(evidence)))
        button=row(idx).get_by_role("button", name=f"DEMO-RF-{idx}", exact=True)
        expect(button).to_have_attribute("aria-description", re.compile("서비스 품질 판정 아님"))
    expand_ap_filters(page)
    page.locator('[data-operator-band="5GHz"]').click()
    expect(row(4)).to_have_count(0)
    expect(row(2).locator(".ap-rf-grade")).to_have_text("무선 위험 기준 도달")
    expand_ap_filters(page)
    page.locator('[data-operator-band=""]').click()
    expect(row(4).locator(".ap-rf-grade")).to_have_text("무선 위험 기준 도달")
    row(4).get_by_role("button", name="DEMO-RF-4", exact=True).click()
    expect(page.locator("#detailBody").get_by_label("점검 중 숨김")).to_have_count(0)
    expect(row(4)).not_to_contain_text("점검 중")
    expect(row(4).locator(".ap-rf-grade")).to_have_text("무선 위험 기준 도달")
    expect(row(2).locator(".ap-rf-grade")).to_have_text("무선 위험 기준 도달")


if __name__=="__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":760})
                page.goto(base+"#settings="+token)
                check(page)
            assert not devices.monitor.requests
            browser_version=br.version
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as br:
                page=br.new_page(viewport={"width":1366,"height":768})
                login(page,url,"operator")
                check(page)
        print("AP RF grades Desktop and authenticated Service Chromium PASS:",browser_version)
