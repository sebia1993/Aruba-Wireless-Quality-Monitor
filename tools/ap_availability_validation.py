"""B07/C09. Offline synthetic desktop and authenticated TLS service."""

from contextlib import ExitStack
from pathlib import Path
import os
import argparse
import json
import tempfile
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright
from tools.ui3_routes import open_settings_category
from tools.browser_device_validation import server
from tools.browser_validation import fixture, login
from tools.ui3_hang_validation import service_server
from tools.ui3_routes import open_secondary, expand_ap_secondary


def populate(root, site="fixture"):
    root.mkdir()
    view = fixture(root)
    stability = view.store.stability
    # The synthetic RF view freezes time before creating its database.
    # A slow host must not put this observation in the view's future.
    now = int(view.clock())
    stability.configure({"enabled": True}, version=0, actor="fixture", reason="synthetic", now=now)
    uid = site + ":02:00:00:00:00:01"
    with stability.write() as tx:
        tx.put(
            "watermarks",
            uid,
            dict(
                at=now,
                scope="east",
                uid=uid,
                controller="WLC-1",
                name="B07-test",
                state="UP",
                risk="R2",
                severity="normal",
                started_at=now - 3600,
                last_valid=now,
                inspection="work",
                incident="case",
                metrics={
                    "60m": {"occurrences": 2, "transitions": 4, "cycles": 2},
                    "24h": {"occurrences": 2},
                },
            ),
        )
        tx.put("inspections", "work", dict(at=now, uid=uid, incident="case", state="open"))
        tx.put("incidents", "case", dict(at=now, uid=uid, incident="case", state="open",
                                         controller="WLC-1", started_at=now-60))
        tx.add("events", "event", dict(at=now - 60, uid=uid, kind="STATE_UP", incident="case"))
    return view


def exercise(page, role):
    panel = page.locator("#availability-board")
    expect(panel.locator('[data-availability="repeat"]')).to_contain_text("1")
    if role == "desktop":
        page.locator("#noc-mode").click()
        expect(page.locator(".operator-noc-signal")).to_be_visible()
        expect(panel.locator('[data-availability="repeat"]')).to_be_visible()
        page.locator("#noc-mode").click()
    panel.locator('[data-availability="repeat"]').click()
    area = page.locator("#availability-list")
    expect(area.locator("tbody tr")).to_have_count(1)
    expect(area.locator("select").first).to_have_value("repeat")
    expect(area.locator("tbody tr").first.locator("td").nth(3)).to_contain_text("UP")
    first_ap = area.locator("tbody button").first
    expect(first_ap).to_be_in_viewport(ratio=0.95)
    if role == "operator":
        expect(area).not_to_contain_text("B07-test")
        # Leave DOWN in flight, finish the later UP request first, then release DOWN.
        pending = []
        pattern = "**/api/ap-availability?*filter=DOWN*"
        page.route(pattern, lambda route: pending.append(route))
        with page.expect_request(pattern):
            area.locator("select").first.select_option("DOWN")
        with page.expect_response("**/api/ap-availability?*filter=UP*") as current:
            area.locator("select").first.select_option("UP")
        assert current.value.ok and current.value.json()["total"] == 1
        expect(area.locator("tbody tr")).to_have_count(1)
        assert len(pending) == 1
        with page.expect_response(pattern) as late:
            pending[0].continue_()
        assert late.value.ok and late.value.json()["total"] == 0
        page.unroute(pattern)
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))"
        )
        expect(area.locator("select").first).to_have_value("UP")
        expect(area.locator("tbody tr")).to_have_count(1)
    for fmt in ("CSV", "Markdown"):
        with page.expect_download() as action:
            area.get_by_role("button", name=fmt, exact=True).click()
        data = action.value.path().read_text(encoding="utf-8-sig")
        assert "02:00:00" not in data and "R2" in data and "전이" in data
        if role == "operator":
            assert "B07-test" not in data
    first_ap.click()
    details = page.locator("#availability-detail")
    expect(details).to_contain_text("STATE_UP")
    focus = details.get_by_role("button", name="AP 전체 분석·집중 관측")
    if role == "desktop":
        expect(focus).to_have_count(0)
        expect(details).to_contain_text("사이트·AP·담당 WLC")
    else:
        expect(focus).to_be_visible()
    if role == "operator":
        details.get_by_label("점검 메모·사유").fill("확인했습니다")
        details.get_by_role("button", name="확인 기록").click()
        expect(details).to_contain_text("확인 완료")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    page.locator("#nav [data-view=observations]").click()
    expand_ap_secondary(page)
    expect(page.locator("#availability-observations")).to_be_visible()
    open_secondary(page, "diagnostics")
    expect(page.locator("#availability-diagnostics")).to_be_visible()
    open_settings_category(page, "고급 설정")
    page.get_by_role("navigation", name="고급 설정 바로가기", exact=True).get_by_role(
        "button", name="RF·장애 판정 기준", exact=True).click()
    settings = page.locator("#availability-settings")
    expect(settings.get_by_label("장애 이력 보존일")).to_have_count(0)
    if role == "admin":
        settings.get_by_label("관리자 상세 조회 허용").check()
        settings.get_by_label("의심 AP 자동 상세 진단").check()
        settings.get_by_label("변경 사유").fill("합성 검증")
        settings.get_by_role("button", name="AP 설정 저장").click()
        expect(settings).to_contain_text("저장 완료")
        expect(settings.get_by_label("의심 AP 자동 상세 진단")).to_be_checked()
    elif role == "desktop":
        expect(settings).to_contain_text("데스크톱 전체 알림")
    open_settings_category(page, "데이터 관리")
    retention = page.locator("#availability-retention")
    expect(retention.get_by_label("장애 이력 보존일")).to_have_value("90")
    if role == "admin":
        retention.get_by_label("장애 이력 보존일").fill("100")
        retention.get_by_label("장애 데이터 자동 정리").check()
        retention.get_by_label("변경 사유").fill("독립 보관 정책 합성 검증")
        retention.get_by_role("button", name="정리 미리보기").click()
        expect(retention).to_contain_text("미리보기 완료")
        retention.get_by_role("button", name="AP 보관 정책 저장").click()
        expect(retention).to_contain_text("AP 보관 정책 저장 확인")
        page.reload()
        open_settings_category(page, "데이터 관리")
        expect(retention.get_by_label("장애 이력 보존일")).to_have_value("100")
        expect(retention.get_by_label("장애 데이터 자동 정리")).to_be_checked()
    else:
        expect(retention.get_by_label("장애 이력 보존일")).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")


def run():
    with ExitStack() as resources:
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        desktop = populate(root / "desktop", site="different-site")
        view = populate(root / "service")
        resources.callback(view.store.close)
        resources.callback(desktop.store.close)
        base, token, devices = resources.enter_context(server(root / "desktop"))
        devices.profiles.configure_shared("fixture", "fixture", False, ["192.0.2.1"])
        devices.operations.diagnostics._view = desktop
        targets = (SimpleNamespace(id="WLC-1", ip="192.0.2.1"),)
        url, key = resources.enter_context(service_server(root / "service", view, service_targets=targets))
        pw = resources.enter_context(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),args=["--ignore-certificate-errors-spki-list=" + key])
        resources.callback(browser.close)
        errors = []
        for role, width, height, mode in [
            ("desktop", 1366, 768, "dark"),
            ("operator", 1920, 1080, "light"),
            ("admin", 1366, 768, "light"),
        ]:
            page = browser.new_page(viewport={"width": width, "height": height}, color_scheme=mode)
            page.on("pageerror", lambda err: errors.append(str(err)))
            if role == "desktop":
                page.goto(base + "#settings=" + token)
            else:
                login(page, url, role)
            exercise(page, role)
            page.close()
        assert not errors, errors
        assert not devices.monitor.requests
        return {
            "result": "pass",
            "desktop_ssh": 0,
            "hosts": ["desktop", "operator", "admin"],
            "input": "synthetic",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = json.dumps(run())
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)
