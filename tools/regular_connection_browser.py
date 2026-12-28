"""Real Desktop loopback UI with synthetic regular AP receipts and SQLite history."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import SimpleNamespace as NS
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.ap_client_surge import SurgeSource
from awqm.desktop_client_cohort import DesktopInventoryIdentity
from awqm.diagnostic_view import DiagnosticView
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.regular_connections import RegularConnections
from awqm.storage import Store
from tools.overview_review_browser import open_review_overview
from tools.desktop_http_fixture import server


def fixture(store):
    now = int(time())
    view = DiagnosticView(store, lambda:now, incidents=Incidents(store))
    tracker = RegularConnections(store, "desktop")
    workers = {f"WLC-{idx}":NS(instance_id="fixture", generation=1, session=object(),
                             blocked=False, maintenance_requested=False, schedule=NS(paused=False))
               for idx in (1, 2)}
    names = ("Outage-AP", "Repeat-AP", "Online-AP", "Online-AP")
    macs = [f"02:00:00:00:00:{i:02x}" for i in range(1, 5)]
    radios = []
    for i in (1, 2, 3):
        pid = "desktop:"+macs[i]
        radios.append(Radio(pid+":0", pid, names[i], "WLC-1" if i<3 else "WLC-2",
                            "5GHz", 44, now, 10, 3, -94, 2, source="aos8-cli-unvalidated"))
    store.save_batch(radios)
    for offset, (offline, repeat) in enumerate((("Up","Up"),("Down","Down"),("Down","Up"),
                                               ("Down","Down"),("Down","Up")), -4):
        at = now + offset*600
        for index, slot in enumerate(workers, 1):
            host = f"192.0.2.{index}"
            rows = tuple(dict(name=names[i], mac=macs[i], status=(offline, repeat, "Up", "Up")[i],
                              switch_ip=host, model="535") for i in ((0, 1, 2) if index==1 else (3,)))
            identity = DesktopInventoryIdentity((slot, host, "fixture", 1), 1, str(at), SurgeSource(at,rows,{}))
            tracker.accept(slot, identity, "fixture-key", 600)
        tracker.tick(workers, at)
    pipeline = dict(mode="standard", generation=1, connected=True,
                    commands={"show ap radio-summary":dict(status="success", last_success_at=now,
                        last_success_generation=1, sample_interval=60, scheduled_interval=60)})
    view.publish(dict(registered_controllers=list(workers), expected_controllers=2, coherent_controllers=2,
                      radio_observation={"controllers":{slot:dict(pipeline=pipeline, strict_fresh=True,
                          identified_count=2 if slot=="WLC-1" else 1, last_db_commit_at=now)
                          for slot in workers}}),
                 [(r.radio_id,now) for r in radios], regular_connections=tracker.snapshot)
    return view


def exercise(page, base, token):
    errors, details = [], []
    page.set_default_timeout(8000)
    page.on("pageerror", lambda error: errors.append(error.name))

    def request(req):
        if req.method=="POST" and urlsplit(req.url).path=="/api/desktop/analysis":
            source = urlsplit(req.post_data_json.get("source",""))
            if source.path=="/api/ap-availability":
                details.append(parse_qs(source.query))

    page.on("request",request)
    open_review_overview(page, base, token, 2)
    card = page.locator("[data-focus-key=overview-quality]")
    preview = page.locator("#overview-review-preview")
    body = page.locator("#detailBody")
    expect(card.locator("strong")).to_have_text("2대")
    expect(preview.locator("button")).to_have_text(["Outage-AP","Repeat-AP"])
    down, repeated = preview.locator(".review-preview-row").all()
    expect(down).to_contain_text("연결 끊김")
    expect(down).to_contain_text("마지막 확인")
    expect(down).not_to_contain_text("끊김 2회")
    expect(repeated).to_contain_text("최근 24시간 끊김 2회")
    expect(repeated).not_to_contain_text("사용률")
    preview.get_by_role("button",name="Outage-AP").click()
    expect(body).to_contain_text("Outage-AP · WLC-1")
    expect(body).to_contain_text("최근 24시간 끊김 1회")
    expect(body.locator("tbody tr")).to_have_count(1)
    page.locator("#close").click()
    card.click()
    rows = page.locator('table[data-column-schema="obs-ap"] tbody')
    expect(rows.get_by_role("button",name="Online-AP",exact=True)).to_have_count(0)
    expect(rows.get_by_role("row").filter(has_text="Outage-AP")).to_contain_text("미측정")
    expect(rows.get_by_role("row").filter(has_text="Repeat-AP")).to_contain_text("24시간 2회")
    rows.get_by_role("button",name="Repeat-AP",exact=True).click()
    expect(body).to_contain_text("연결됨 · 최근 24시간 끊김 2회")
    body.get_by_role("button", name="장애 이력·조치",exact=True).click()
    history = body.locator("#availability-detail")
    expect(history).to_contain_text("최근 24시간 끊김 2회")
    expect(history.locator("tbody tr td:last-child")).to_have_text(["재연결","연결 끊김","재연결","연결 끊김"])
    page.locator("#close").click()
    search = page.locator("#obs-hub-query")
    search.fill("02:00:00:00:00:01")
    expect(rows.get_by_role("button",name="Repeat-AP",exact=True)).to_have_count(0)
    rows.get_by_role("button",name="Outage-AP",exact=True).click()
    expect(body).to_contain_text("최근 24시간 끊김 1회")
    page.locator("#close").click()
    page.locator("#global-wlc").select_option("WLC-2")
    search.fill("Online-AP")
    expect(rows.get_by_role("button",name="Online-AP",exact=True)).to_have_count(1)
    expect(rows).not_to_contain_text("WLC-1")
    rows.get_by_role("button",name="Online-AP",exact=True).click()
    expect(body).to_contain_text("연결됨 · 최근 24시간 끊김 미확인")
    body.get_by_role("button", name="장애 이력·조치",exact=True).click()
    expect(history).to_contain_text("Online-AP · WLC-2")
    expect(history).to_contain_text("확인된 연결 상태 변화가 없습니다")
    assert [q["expected_controller"][0] for q in details] == ["WLC-1"]*3+["WLC-2"]
    assert all(q["window"]==["24h"] and q["view"]==["detail"] for q in details)
    assert not errors,errors


def run():
    with TemporaryDirectory() as work, sync_playwright() as pw:
        root = Path(work)
        with Store(root/"samples") as store, server(root/"desktop") as (base,token,devices):
            view = fixture(store)
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            with patch.object(devices.operations.diagnostics, "view", return_value=view), pw.chromium.launch() as browser:
                page = browser.new_page(viewport={"width":1366,"height":768})
                try:
                    exercise(page,base,token)
                    assert not devices.monitor.requests
                finally:
                    page.close()


if __name__ == "__main__":
    run()
