"""Legacy AP exceptions cannot hide risks. A refreshed list retains a verified route to the AP."""
from tools.ui3_routes import open_ap_mode
from tools.ui3_quality_c06_identity import read
from urllib.parse import parse_qs, urlsplit
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def monitored_view(root):
    view = sample_view(root)
    now = int(view.clock())
    view.publish({"radio_observation":view.radio_observation,
                  "coherent_controllers":1, "expected_controllers":1},
                 current=[(radio_id,now) for radio_id in view.index.values()])
    return view


def verify(page, view):
    errors, requests = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def record(request):
        parsed = urlsplit(request.url)
        if parsed.path == "/api/desktop/analysis" and request.method == "POST":
            parsed = urlsplit(request.post_data_json["source"])
        if parsed.path.startswith("/api/observations/"):
            requests.append((parsed.path, parse_qs(parsed.query)))

    page.on("request", record)
    page.locator("#nav [data-view=overview]").click()
    expect(page.locator("[data-focus-key=overview-quality]")).to_be_visible()
    expect(page).to_have_title(re.compile(r"\(2\) 위험 참고"))
    icon = page.locator("#operator-browser-icon")
    expect(icon).to_have_attribute("href", "/tab-bad.svg")
    assert page.evaluate("""async()=> {
        const r=await fetch(document.querySelector("#operator-browser-icon").href);
        return r.ok && r.headers.get("Content-Type").startsWith("image/svg+xml");
    }""")

    # Write the exact key, physical identity and unexpired deadline used by the old UI.
    result = read(page, "/api/observations/aps?review=review&size=25")
    assert result["status"] == 200
    target = next(item for item in result["data"]["rows"] if item["ap_name"] == "DEMO-RF-4")
    assert target["review"]["status"] == "review"
    page.evaluate("""id=>{
        const suffix=window.AwqmUnified.desktop?"desktop":
          document.body.dataset.preferenceScope+"-"+document.querySelector("#role").dataset.role;
        localStorage.setItem("awqm-display-maintenance-v1-"+suffix, JSON.stringify([[id,Date.now()+3600000]]));
    }""", target["maintenance_id"])
    # Register before loading the test page so every detail lookup uses
    # the same interception path, including the immediate one on Escape.
    desktop = page.evaluate("window.AwqmUnified.desktop")
    pattern = "**/api/desktop/analysis" if desktop else "**/api/observations/ap?*"
    reject = False
    rejections = []

    def check_identity(route):
        path = route.request.post_data_json["source"] if desktop else route.request.url
        parsed = urlsplit(path)
        if not reject or parsed.path != "/api/observations/ap":
            route.continue_()
            return
        rejections.append(parse_qs(parsed.query)["id"])
        if desktop:
            route.fulfill(status=200, json={"id":"0"*32, "identity_verified":True,
                          "ap_name":target["ap_name"], "review":{"status":"normal"}})
        else:
            route.fulfill(status=403, json={})

    page.route(pattern, check_identity)
    page.reload()
    expect(page.locator("[data-focus-key=overview-quality]")).to_be_visible()
    expect(page).to_have_title(re.compile(r"\(2\) 위험 참고"))
    expect(page.locator("#operator-maintenance")).to_have_count(0)
    expect(page.locator(".wlc-coverage")).not_to_contain_text("점검 제외")
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    review = page.locator("[data-ap-review-mode=review]")
    expect(review).to_have_attribute("aria-pressed", "true")
    ap = page.locator('[data-physical-ap="' + target["id"] + '"]')
    expect(ap).to_be_visible()
    ap.press("Enter")
    detail = page.locator("#detailBody")
    expect(detail).to_contain_text("DEMO-RF-4")
    expect(detail.locator(".operator-maintenance-select")).to_have_count(0)
    expect(detail.get_by_label("점검 중 숨김")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(ap).to_be_focused()
    expect(page.locator("#ap-return-notice")).to_have_count(0)

    # A real publication, while the user reads detail, removes the AP from
    # the review list. The drawer must not move to an unrelated AP by name.
    ap.press("Enter")
    expect(detail).to_contain_text("DEMO-RF-4")
    view.publish({"paused": True}, available=False)
    page.clock.fast_forward(20000)
    expect(page.locator("#quality-suspect-count")).to_have_text("0대")
    expect(page.locator("#quality-unknown-count")).to_have_text("5대")
    expect(ap).to_have_count(0)
    expect(detail).to_contain_text("DEMO-RF-4")
    page.keyboard.press("Escape")
    banner = page.locator("#ap-return-notice")
    expect(banner).to_contain_text("판단 불가")
    expect(banner).to_contain_text("수집 일시정지")
    expect(banner).to_contain_text("마지막 측정")
    expect(banner).to_contain_text("사용률 98%")
    reopen = banner.get_by_role("button", name="DEMO-RF-4 다시 보기", exact=True)
    expect(reopen).to_be_focused()
    reopen.press("Enter")
    expect(banner).to_have_count(0)
    expect(detail).to_contain_text("DEMO-RF-4")
    expect(detail.locator(".ap-last-measurement")).to_contain_text("사용률 98%")
    expect(review).to_have_attribute("aria-pressed", "true")

    # Permission loss and a response with another physical ID must neither
    # expose that AP nor widen the original search scope.
    reject = True
    page.keyboard.press("Escape")
    expect(reopen).to_be_focused()
    refusal = "소속을 확인할 수 없습니다" if desktop else "조회할 권한이 없습니다"
    expect(banner).to_contain_text(refusal)
    reopen.press("Enter")
    expect(detail).to_contain_text(refusal)
    expect(detail.get_by_role("region", name="AP 요약", exact=True)).to_have_count(0)
    assert rejections == [[target["id"]], [target["id"]]]
    reject = False
    page.keyboard.press("Escape")
    expect(banner).to_contain_text("판단 불가")
    page.locator("[data-ap-review-mode=unknown]").click()
    expect(ap).to_be_visible()
    expect(banner).to_have_count(0)
    row = ap.locator("xpath=ancestor::tr[1]")
    expect(row.locator(".ap-inactive-state")).to_contain_text("판단 불가")
    expect(row.locator(".ap-last-measurement")).to_contain_text("사용률 98%")
    expect(row.locator("[data-rf-reason]")).to_have_count(0)
    details = [query for path, query in requests if path == "/api/observations/ap"]
    assert len(details) >= 4 and all(q["id"] == [target["id"]] for q in details)
    assert all("maintenance" not in q for _, q in requests)
    assert not errors, errors


if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=monitored_view(root/"records")
        with server(root/"desktop") as (base, token, devices), pw.chromium.launch() as b:
            devices.dispatch(dict(action="configure", username="fixture", password="fixture-only",
                                  remember=False, hosts=["192.0.2.1"]))
            page=b.new_page(viewport={"width":1366,"height":768})
            page.set_default_timeout(6500)
            page.clock.install()
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page.goto(base+"#settings="+token)
                verify(page, view)
            assert not devices.monitor.requests
        view=monitored_view(root/"service-records")
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as b:
                page=b.new_page(viewport={"width":1366,"height":768})
                page.set_default_timeout(6500)
                page.clock.install()
                login(page,url,"operator")
                verify(page, view)
    print("Desktop & HTTPS AP state: legacy exceptions ignored, pause, return notice, same physical detail, focus PASS")
