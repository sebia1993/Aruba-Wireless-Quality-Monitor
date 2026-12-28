"""U4/T11 browser path on Desktop and authenticated local HTTPS, with no SSH."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from awqm.ap_stability_detector import evaluate
from tools.ap_availability_validation import populate
from tools.browser_device_validation import server
from tools.browser_validation import login
from tools.ui3_hang_validation import service_server


TARGETS = tuple(SimpleNamespace(id=f"WLC-{i}", ip=f"192.0.2.{i}") for i in (1,2))
RAW_SWITCH = "private-fixture-chassis"


def create(root, stale):
    view = populate(root)
    now = int(view.clock())
    view.store.stability.configure({"scopes":[
        dict(site="fixture",scope="west",controllers=["WLC-1","WLC-2"],skew=30,uptime_verified=False)
    ]}, version=1, actor="fixture", reason="synthetic T11", now=now)
    with view.store.stability.write() as tx:
        for offset, state in ((-600,"UP"),(0,"DOWN")):
            batch = [dict(uid=f"fixture:02:00:00:00:01:{n:02x}", name=f"Synthetic-West-{n}",
                          site="fixture", scope="west", state=state, at=now+offset,
                          deadline=now+offset+630, interval=600, group="fixture-west",
                          controller=TARGETS[(n-1)//2].id, group_total=8,
                          chassis=RAW_SWITCH, port=f"1/1/{n}", switch_total=8,
                          lldp_at=now-(901 if stale else 610), uptime=None,
                          uptime_source="database", uptime_verified=False)
                     for n in range(1,5)]
            evaluate(tx,batch,now+offset)
    return view


def exercise(page, stale):
    overview = page.locator("#availability-board")
    more = overview.locator("details").filter(has=page.locator("summary",has_text="기존 가용성 조회"))
    more.locator(":scope > summary").click()
    overview.locator('[data-availability="common"]').click()
    listing = page.locator("#availability-list")
    expect(listing.locator("tbody tr")).to_have_count(4)
    listing.locator("tbody button").first.press("Enter")
    detail = page.locator("#availability-common-links")
    expect(detail.get_by_role("heading", name="같은 시간대의 연결 근거")).to_be_visible()
    expect(detail).not_to_contain_text(RAW_SWITCH)
    expect(detail).to_contain_text("원인은 아직 확정할 수 없습니다.")
    if stale:
        expect(detail).to_contain_text("당시 연결 확인 0대 / 4대")
        expect(detail).to_contain_text("유효한 스위치·포트 근거가 없습니다.")
        expect(detail.get_by_role("table")).to_have_count(0)
    else:
        expect(detail).to_contain_text("당시 연결 확인 4대 / 4대")
        expect(detail).to_contain_text("먼저 공통 스위치의 전원과 업링크")
        expect(detail.locator("tbody tr")).to_have_count(4)
        for port in range(1,5):
            expect(detail.get_by_role("cell",name=f"1/1/{port}",exact=True)).to_be_visible()
        detail.get_by_role("cell",name="WLC-2",exact=True).last.locator("..").get_by_role("button").click()
        expect(page.locator("#availability-detail")).to_contain_text("담당 WLC-2")


def run():
    with ExitStack() as stack:
        work = Path(stack.enter_context(TemporaryDirectory()))
        desktop = create(work/"desktop", False)
        service = create(work/"service", True)
        for view in (desktop,service):
            stack.callback(view.store.close)
        base, token, devices = stack.enter_context(server(work/"desktop"))
        devices.profiles.configure_shared("fixture","fixture",False,[t.ip for t in TARGETS])
        devices.operations.diagnostics._view = desktop
        url, key = stack.enter_context(service_server(work/"service",service,service_targets=TARGETS))
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                                     args=["--ignore-certificate-errors-spki-list="+key])
        stack.callback(browser.close)
        page = browser.new_page(viewport={"width":1366,"height":768})
        page.goto(base+"#settings="+token)
        page.locator("#ap-connection-archive > summary").click()
        exercise(page, False)
        page.close()
        for role in ("operator","admin"):
            page = browser.new_page(viewport={"width":1366,"height":768})
            login(page,url,role)
            exercise(page, True)
            page.close()
        assert not devices.monitor.requests
        return {"result":"pass","valid":"desktop,4 AP,2 WLC","stale":"HTTPS admin/operator",
                "desktop_ssh":0}


if __name__ == "__main__":
    print(json.dumps(run()))
