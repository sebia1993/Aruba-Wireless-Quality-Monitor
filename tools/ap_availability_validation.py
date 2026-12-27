"""B07/C09. Offline synthetic desktop and authenticated TLS service."""

from contextlib import ExitStack
from pathlib import Path
import os
import argparse
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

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
    stability.configure({"enabled": True, "scopes":[
        dict(site=site, scope="east", controllers=["WLC-1"], skew=30, uptime_verified=False),
    ]}, version=0, actor="fixture", reason="synthetic", now=now)
    uid = site + ":02:00:00:00:00:01"
    with stability.write() as tx:
        tx.put("peers", "east", dict(at=now, state="success", scope="east"))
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
                risk_reasons=["E24>=3"],
                severity="normal",
                started_at=now - 10_000,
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
        for index, (kind, info) in enumerate((
            ("ACTIVE_MISSING", {}),
            ("ACTIVE_RETURN", {}),
            ("RESET_CLUE", dict(before=300, after=90, source="active_uptime", weight=0)),
            ("UPTIME_RESET", dict(before=600, after=30, source="database_status", weight=1)),
            ("GAP", dict(reason="PEER_MISSING")),
        )):
            tx.add("events", f"u2-{index}", dict(at=now-600+index*30, uid=uid,
                kind=kind, incident="case", scope="east", controller="WLC-1", **info))
        for index, (delta, length) in enumerate(((9000, 600), (5400, 600), (1800, 1200))):
            onset = now - delta
            bind = dict(uid=uid, scope="east", controller="WLC-1", segment=f"t10-{index}")
            tx.add("events", f"t10-start-{index}", dict(**bind, at=onset, kind="STATE_DOWN",
                                                         weight=1, previous_at=onset-120))
            tx.add("events", f"t10-end-{index}", dict(**bind, at=onset+length+120,
                    kind="RANGE_END", start=onset, end=onset+length))
    return view


def exercise(page, role):
    panel = page.locator("#availability-board")
    expect(panel.get_by_role("heading", name="AP 연결 상태", exact=True)).to_be_visible()
    watch = panel.get_by_role("button", name="AP 연결 감시", exact=True)
    popup = panel.get_by_role("button", name="AP 장애·복구 팝업 받기", exact=True)
    expect(watch).to_have_attribute("aria-pressed", "true")
    if role != "desktop":
        expect(popup).to_have_count(0)
    if role == "operator":
        expect(watch).to_be_disabled()
        expect(panel.get_by_text("관리자만 변경할 수 있습니다.", exact=True)).to_be_visible()
    if role == "desktop":
        expect(popup).to_be_disabled()
        expect(watch).to_be_disabled()
        expect(panel.get_by_text("현황에서 정기 수집을 시작한 뒤", exact=False)).to_be_visible()
    if role == "admin":
        watch.click()
        expect(watch).to_have_attribute("aria-pressed", "false")
        expect(panel.get_by_text("AP 연결 감시가 꺼져 있습니다.", exact=True)).to_be_visible()
        watch.click()
        expect(watch).to_have_attribute("aria-pressed", "true")
    expect(panel.get_by_text("반복 이력 확인", exact=False)).to_be_visible()
    row = panel.locator(".ap-connection-row").first
    expect(row.get_by_text("연결됨", exact=True)).to_be_visible()
    assert not row.evaluate("node => node.open")
    row.locator(":scope > summary").press("Enter")
    expect(row.get_by_text("연결 확인", exact=True)).to_be_visible()
    expect(row.get_by_text("활성 목록에서 처음 빠짐", exact=True)).to_be_visible()
    expect(row.get_by_text("다시 감지됨", exact=True)).to_be_visible()
    expect(row.get_by_text("재시작 단서 · 미확인", exact=False)).to_be_visible()
    expect(row.get_by_text("검증된 가동시간 감소 · 재시작 근거", exact=False)).to_be_visible()
    expect(row.get_by_text("끊김 확인 3회 · 재시작 근거 1회 · 미확인 단서 1건", exact=False)).to_be_visible()
    expect(page.locator("#availability-list")).to_have_count(0)
    if role == "desktop":
        summary = row.locator(":scope > summary")
        expect(summary).to_be_focused()
        first_row = row.element_handle()
        page.wait_for_function("() => document.querySelector('#content')?.getAttribute('aria-busy') !== 'true'")
        page.evaluate("() => refresh()")
        page.wait_for_function("() => document.querySelector('#content')?.getAttribute('aria-busy') !== 'true'")
        expect(row.get_by_text("연결 확인", exact=True)).to_be_visible()
        expect(summary).to_be_focused()
        assert first_row.evaluate("(node) => node.isConnected"), "passive refresh replaced the active row"
        page.locator("#nav [data-view=observations]").click()
        page.locator("#nav [data-view=overview]").click()
        expect(row.get_by_text("연결 확인", exact=True)).to_be_visible(timeout=2500)
        expect(summary).not_to_be_focused()
        only_wlc = page.locator("#global-wlc")
        only_wlc.select_option("WLC-1")
        expect(only_wlc).to_have_value("WLC-1")
        expect(row).to_be_visible()
        assert not row.evaluate("node => node.open"), "a different scope reopened a former history"
        all_wlcs = page.locator("#global-wlc")
        all_wlcs.select_option("")
        expect(all_wlcs).to_have_value("")
        expect(row).to_be_visible()
        assert not row.evaluate("node => node.open"), "a cleared selection reappeared"
    more = panel.locator("details").filter(has=page.locator("summary",has_text="기존 가용성 조회"))
    more.locator(":scope > summary").click()
    expect(panel.locator('[data-availability="repeat"]')).to_contain_text("1")
    if role == "desktop":
        page.locator("#noc-mode").click()
        expect(page.locator(".operator-noc-signal")).to_be_visible()
        expect(panel).to_have_count(0)
        # The new default is the incident-review cohort. The original
        # availability candidate is still available through explicit evidence.
        page.get_by_role("button",name="RF·연결 전체 근거 보기",exact=True).click()
        expect(page.locator(".operator-noc")).to_have_attribute("data-evidence-mode","true")
        expect(page.get_by_text("B07-test",exact=True)).to_be_visible()
        # The compact NOC has one combined list. The full availability
        # panel is still available on the explicitly chosen detailed board.
        page.get_by_role("button",name="관제 상세",exact=True).click()
        expect(panel.get_by_role("heading", name="AP 연결 상태", exact=True)).to_be_visible()
        page.locator("#noc-mode").click()
    if not more.evaluate("node => node.open"):
        more.locator(":scope > summary").click()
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
    expect(details.get_by_role("cell", name="연결 확인", exact=True)).to_be_visible()
    repeat = details.locator("#availability-repeat-detail")
    expect(repeat.get_by_role("heading", name="24시간 반복 끊김")).to_be_visible()
    expect(repeat).to_contain_text("현재 연결됨 · 반복 위험 우선 점검")
    expect(repeat).to_contain_text("유효 끊김 3회 · 관측 누적 40분")
    expect(repeat).to_contain_text("발생 시작 간격: 60분 · 60분")
    expect(repeat).to_contain_text("최근 24시간에 유효 사건 3회 이상")
    expect(repeat.locator("tbody tr")).to_have_count(3)
    focus = details.get_by_role("button", name="AP 전체 분석·집중 관측")
    if role == "desktop":
        expect(focus).to_have_count(0)
        expect(details).to_contain_text("사이트·AP·담당 WLC")
    else:
        expect(focus).to_be_visible()
    if role == "operator":
        expect(details.get_by_label("점검 메모·사유")).to_be_hidden()
        details.get_by_text("현장 기록", exact=True).click()
        details.get_by_text("담당자와 점검 상태", exact=True).click()
        details.get_by_label("점검 메모·사유").fill("확인했습니다")
        details.get_by_role("button", name="확인 기록").click()
        expect(details).to_contain_text("확인 완료")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    page.locator("#nav [data-view=observations]").click()
    expand_ap_secondary(page)
    expect(page.locator("#availability-observations")).to_be_visible()
    open_secondary(page, "diagnostics")
    expect(page.locator("#availability-diagnostics")).to_be_visible()
    open_settings_category(page, "감시 및 알림")
    page.locator("#ap-watch-conditions > summary").click()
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
        expect(settings).to_contain_text("AWQM 전체 알림")
    open_settings_category(page, "데이터 관리")
    page.locator("#settings-retention-reference > summary").click()
    retention = page.locator("#availability-retention")
    expect(retention.get_by_label("장애 이력 보존일")).to_have_value("90")
    expect(retention.get_by_label("장애 이력 보존일")).to_be_disabled()
    expect(retention.get_by_label("상세 진단 보존일")).to_be_disabled()
    expect(retention).to_contain_text("자동 정리하지 않습니다")
    expect(retention.get_by_label("장애 데이터 자동 정리")).to_have_count(0)
    expect(retention.get_by_role("button",name="AP 보관 정책 저장")).to_have_count(0)
    page.reload()
    open_settings_category(page,"데이터 및 백업")
    page.locator("#settings-retention-reference > summary").click()
    expect(retention.get_by_label("장애 이력 보존일")).to_have_value("90")
    if not page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"):
        # Privacy-bounded geometry only, preserve exactly the original no-overflow gate.
        geometry=page.evaluate("""() => {
          const root=document.documentElement; const w=innerWidth;
          const offenders=Array.from(document.querySelectorAll("body *")).filter(e=>{
            const r=e.getBoundingClientRect(); return r.width>0&&r.right>w+1;
          }).sort((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right).slice(0,8)
          .map(e=>({tag:e.tagName,id:/^[a-zA-Z0-9_-]{1,80}$/.test(e.id)?e.id:"",
            right:Math.round(e.getBoundingClientRect().right),width:Math.round(e.getBoundingClientRect().width)}));
          return {viewport:w,scrollWidth:root.scrollWidth,offenders};
        }""")
        print("AP_DATA_OVERFLOW "+json.dumps({"role":role,"geometry":geometry},sort_keys=True),flush=True)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")



def exercise_storage_path_wrapping(page):
    """Render realistic Windows path strings through the actual Desktop UI."""
    collection = r"C:\Users\SyntheticRunner\AppData\Local\Temp\tmp12345678\desktop\AWQM"
    backup = collection + r"\backup"
    pattern = "**/api/desktop/analysis"

    def paths(route):
        body = route.request.post_data_json
        if (body.get("source") not in ("/api/operations/backup-location",
                                       "/api/operations/collection-location") or "fields" in body):
            return route.continue_()
        result = route.fetch()
        value = result.json()
        value.update(collection=collection, backup=backup)
        route.fulfill(response=result, json=value)

    page.route(pattern, paths)
    original = page.viewport_size
    try:
        page.reload()
        open_settings_category(page, "데이터 관리")
        storage = page.locator("#settings-storage-details")
        if storage.is_visible() and not storage.evaluate("node => node.open"):
            storage.locator(":scope > summary").click()
        from tools.ui3_routes import expand_observation_backup
        expand_observation_backup(page)
        backup_panel = page.locator("#desktop-backup-location")
        collection_panel = page.locator("#desktop-collection-location")
        collection_panel.locator("summary").click()
        for panel in (backup_panel, collection_panel):
            expect(panel).to_contain_text(collection)
            expect(panel).to_contain_text(backup)
        for width in (1366, 980, 1920):
            page.set_viewport_size({"width": width, "height": original["height"]})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"), width
            for panel in (backup_panel, collection_panel):
                assert panel.locator(":scope > p").evaluate_all(
                    "nodes => nodes.every(n => n.scrollWidth <= n.clientWidth+1)"), width
    finally:
        page.unroute(pattern, paths)
        page.set_viewport_size(original)


def exercise_simultaneous_down(page, base, token, view):
    now = int(view.clock())
    with view.store.stability.write() as tx:
        prototype = tx.rows("watermarks")[0]
        for index, offset in ((2, 60), (3, 60), (4, 120)):
            uid = f"different-site:02:00:00:00:00:{index:02x}"
            onset = now - offset
            tx.put("watermarks", uid, dict(
                prototype, uid=uid, name=f"AP-simultaneous-{index}", state="DOWN",
                severity="warning", risk="R0", inspection="", incident="", metrics={},
                at=now, deadline=now+660, started_at=now-360,
                last_valid=now, first_down=onset, last_down=now,
            ))
            tx.add("events", f"onset-fixture-{index}", dict(
                at=onset, uid=uid, kind="STATE_DOWN", controller="WLC-1",
                segment=f"segment-fixture-{index}", previous_at=onset-60,
            ))
    page.goto(base + "#settings=" + token)
    panel = page.locator("#availability-board")
    heading = panel.get_by_role("heading", name="같은 시각에 확인된 끊김 2대", exact=False)
    expect(heading).to_have_count(1)
    expect(heading).to_contain_text("원인은 각각 확인")
    expect(panel.get_by_role("heading", name="같은 시각에 확인된 끊김 3대", exact=False)).to_have_count(0)
    first = panel.locator(".ap-connection-row").filter(has_text="AP-simultaneous-2")
    second = panel.locator(".ap-connection-row").filter(has_text="AP-simultaneous-3")
    different = panel.locator(".ap-connection-row").filter(has_text="AP-simultaneous-4")
    expect(different).to_be_visible()
    first.locator(":scope > summary").press("Enter")
    expect(first.get_by_text("끊김 확인", exact=True)).to_be_visible()
    assert not second.evaluate("node => node.open")
    page.wait_for_function("() => document.querySelector('#content')?.getAttribute('aria-busy') !== 'true'")
    page.evaluate("() => refresh()")
    page.wait_for_function("() => document.querySelector('#content')?.getAttribute('aria-busy') !== 'true'")
    expect(first.get_by_text("끊김 확인", exact=True)).to_be_visible()
    expect(first.locator(":scope > summary")).to_be_focused()
    assert not second.evaluate("node => node.open")


def exercise_desktop_popup_consent(page, base, token, view, devices):
    """Real local HTTP and ledger; synthetic active writer, no WLC transport."""
    diagnostics = devices.operations.diagnostics
    store = view.store
    runtime = SimpleNamespace(
        engine=SimpleNamespace(store=store, workers={}),
        maintenance=SimpleNamespace(maintenance=SimpleNamespace(hold_reason=None)),
    )
    stability = store.stability
    now = int(view.clock())
    with stability.read() as tx:
        version = tx.settings()["version"]
    before = stability.configure({"shadow": False, "tray": False}, version=version,
                                 actor="fixture", reason="synthetic consent setup", now=now)
    devices.dispatch({"action": "alerts", "enabled": False})
    with patch.object(diagnostics, "_runtime", runtime), patch.object(diagnostics, "check_ready"):
        page.goto(base + "#settings=" + token)
        panel = page.locator("#availability-board")
        popup = panel.get_by_role("button", name="AP 장애·복구 팝업 받기", exact=True)
        expect(popup).to_be_disabled()
        expect(panel.get_by_text("AWQM 전체 알림을 먼저 켜세요", exact=False)).to_be_visible()
        devices.dispatch({"action": "alerts", "enabled": True})
        page.reload()
        expect(popup).to_be_enabled()
        expect(popup).to_have_attribute("aria-pressed", "false")

        def quick_response(response):
            request = response.request
            if request.method != "POST" or not request.url.endswith("/api/desktop/analysis"):
                return False
            try:
                envelope = request.post_data_json
                return json.loads(envelope.get("fields", {}).get("payload", "{}")).get("action") == "quick_settings"
            except (TypeError, ValueError):
                return False

        with page.expect_response(quick_response) as opted_in:
            popup.press("Enter")
        assert opted_in.value.ok
        expect(popup).to_have_attribute("aria-pressed", "true")
        with stability.read() as tx:
            after = tx.settings()
            assert after["tray"] is True and after["version"] == before["version"] + 1
            assert all(after[key] == before[key] for key in before
                       if key not in {"tray", "version", "updated_at"})
            assert not tx.rows("notifications")

        devices.dispatch({"action": "alerts", "enabled": False})
        page.reload()
        expect(popup).to_have_attribute("aria-pressed", "true")
        expect(popup).to_be_enabled()  # Always allow withdrawing saved consent.
        with page.expect_response(quick_response) as opted_out:
            popup.click()
        assert opted_out.value.ok
        expect(popup).to_have_attribute("aria-pressed", "false")
        expect(popup).to_be_disabled()
        with stability.read() as tx:
            assert tx.settings()["tray"] is False
            assert not tx.rows("notifications")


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
            if role == "desktop":
                exercise_storage_path_wrapping(page)
            page.close()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.on("pageerror", lambda err: errors.append(str(err)))
        exercise_simultaneous_down(page, base, token, desktop)
        page.close()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.on("pageerror", lambda err: errors.append(str(err)))
        exercise_desktop_popup_consent(page, base, token, desktop, devices)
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
    # The Windows browser job already invokes this entry point. Keep the
    # existing full validation and include the U4/T11 synthetic topology path.
    from tools.ap_common_topology_browser import run as check_common_topology

    result = run()
    result["common_topology"] = check_common_topology()
    report = json.dumps(result)
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)
