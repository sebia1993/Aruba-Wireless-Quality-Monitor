"""C06: exact physical identity and observation bounds in Desktop and HTTPS."""
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from urllib.parse import urlencode
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.aos8 import ControllerSnapshot, merge_radios
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.search_filters import maintenance_id
from awqm.storage import Store
from tools.ui3_routes import open_all_ap
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_ap_mode

AP = "fixture:02:00:00:00:00:11"
PEER = "fixture:02:00:00:00:00:12"
WIPS = "fixture:02:00:00:00:00:13"
SHARED_NAME = "Same-display-C06"
OWNER_A, OWNER_B = "WLC-A", "WLC-B"


def excluded_observations(stamp):
    inventory = [
        dict(name="Station-private-monitor", ip="192.0.2.31", mac="02:00:00:00:00:31",
             model="535", switch_ip="192.0.2.1"),
        dict(name="Station-private-wips", ip="192.0.2.32", mac="02:00:00:00:00:32",
             model="505", switch_ip="192.0.2.1"),
    ]
    active = [dict(name=i["name"], ip=i["ip"], roles=["A"],
                   radios=[dict(radio_id=0, band="5GHz", channel=44, clients=97)]) for i in inventory]
    radios = [dict(name=i["name"], ip=i["ip"], service=n == 1,
                   mode="AM" if n == 0 else "AP:44", band="5GHz", channel=44)
              for n, i in enumerate(inventory)]
    rows, unresolved = merge_radios([ControllerSnapshot(OWNER_A, stamp, inventory, active, radios)])
    assert not rows and not unresolved


def make_radio(physical, name, owner, at, count):
    return Radio(physical+":0", physical, name, owner, "5GHz", 44, at, 31, 4, -96, count,
                 source="aos8-cli-unvalidated", client_count_basis="radio_summary")


def publish(view, rows, now, *, paused=False):
    controllers = {}
    for owner in (OWNER_A, OWNER_B):
        count = sum(row.controller == owner for row in rows)
        controllers[owner] = dict(strict_fresh=True, identified_count=count, unidentified_count=0,
            raw_service_count=count, db_status="committed", last_db_commit_at=now,
            pipeline=dict(connected=True, generation=1, radio_worker_instance="fixture",
                commands={RADIO_COMMAND:dict(status="success", last_success_at=now,
                    last_success_generation=1, sample_interval=60, scheduled_interval=60)}))
    view.publish({"radio_observation":{"controllers":controllers}, "wips_ap_ids":[WIPS], "paused":paused},
                 [(r.radio_id,r.observed_at) for r in rows], available=not paused)


@contextmanager
def surface(browser, root, view, *, service):
    if service:
        ids = [SimpleNamespace(id=name, ip=f"192.0.2.{i}") for i,name in enumerate((OWNER_A,OWNER_B),1)]
        with service_fixture(root,view,service_targets=ids) as (url, cert):
            page=browser.new_page(ignore_https_errors=True)
            login(page,url,"operator")
            try:
                yield page
            finally:
                page.close()
    else:
        with server(root) as (url,key,devices), patch.object(devices.operations.diagnostics,"view",return_value=view):
            page=browser.new_page()
            page.goto(url+"#settings="+key)
            try:
                yield page
                assert not devices.monitor.requests
            finally:
                page.close()


def read(page, uri):
    return page.evaluate("""async url=>{
      const headers={'X-AWQM-View': document.body.dataset.sessionView};
      const r=window.AwqmUnified.desktop
        ? await window.AwqmUnified.localResponse(url)
        : await fetch(url,{headers,cache:'no-store'});
      return {status:r.status,data:await r.json()};
    }""",uri)


def collection(page, tokens, maintenance=""):
    response=read(page,"/api/observations/aps?"+urlencode({"size":25,"maintenance":maintenance}))
    assert response["status"]==200,response
    data=response["data"]
    rows={row["id"]:row for row in data["rows"]}
    assert set(rows)==set(tokens),[(r["id"],r["ap_name"]) for r in data["rows"]]
    assert "Station-private" not in json.dumps(data) and "02:00:00:00:00:" not in json.dumps(data)
    return rows


def assert_reading(page, row, count, owner, maintenance=""):
    assert row["controller"]==owner and row["operator_reading"]["total_clients"]==count,row
    detail=read(page,"/api/observations/ap?"+urlencode({"id":row["id"],"maintenance":maintenance}))
    assert detail["status"]==200,detail
    data=detail["data"]
    assert data["id"]==row["id"] and data["controller"]==owner,data
    assert data["operator_reading"]["total_clients"]==count,data["operator_reading"]
    if maintenance and row["maintenance_id"]==maintenance:
        for reading in (row["operator_reading"],data["operator_reading"]):
            assert reading.get("total_clients")==count and count==22,reading
    assert "02:00:00:00:00:" not in json.dumps(data)
    summary=read(page,"/api/observations/ap?"+urlencode({"id":row["id"],"maintenance":maintenance,"summary":"1"}))
    assert summary["status"]==200,summary
    assert summary["data"]["operator_reading"]["total_clients"]==count,summary["data"]["operator_reading"]


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        root=Path(tmp)
        for service in (False,True):
            folder=root/("https" if service else "desktop")
            folder.mkdir()
            now=[int(time.time())-2]
            key=b"isolated-c06-fixture-view-key"
            excluded_observations(now[0])
            with Store(folder/"storage",mode="diagnostic") as store:
                view=DiagnosticView(store,lambda:now[0],key=key)
                original=make_radio(AP,SHARED_NAME,OWNER_A,now[0],11)
                peer=make_radio(PEER,SHARED_NAME,OWNER_A,now[0],None)
                legacy_wips=make_radio(WIPS,"Station-private-wips",OWNER_A,now[0],97)
                store.save_batch([original,peer,legacy_wips])
                publish(view,[original,peer,legacy_wips],now[0])
                tokens=[view.token("obs-ap\0"+p) for p in (AP,PEER)]
                with surface(browser,folder/"first",view,service=service) as page:
                    page.locator("#nav [data-view=observations]").click()
                    open_ap_mode(page, "ap")
                    open_all_ap(page)
                    for token in tokens:
                        expect(page.locator(f'[data-physical-ap="{token}"]')).to_have_text(SHARED_NAME)
                    first=collection(page,tokens)
                    assert_reading(page,first[tokens[0]],11,OWNER_A)
                    assert_reading(page,first[tokens[1]],None,OWNER_A)
                    now[0]+=1
                    moved=replace(original,controller=OWNER_B,clients=22,observed_at=now[0])
                    peer=replace(peer,observed_at=now[0])
                    store.save_batch([moved,peer])
                    publish(view,[moved,peer],now[0])
                    changed=collection(page,tokens)
                    assert_reading(page,changed[tokens[0]],22,OWNER_B)
                    assert_reading(page,changed[tokens[1]],None,OWNER_A)
                    mute=maintenance_id(view,AP)
                    maintained=collection(page,tokens,mute)
                    assert_reading(page,maintained[tokens[0]],22,OWNER_B,mute)
                    assert maintained[tokens[0]]["operator_reading"]==changed[tokens[0]]["operator_reading"]
                    assert_reading(page,maintained[tokens[1]],None,OWNER_A,mute)
                    assert_reading(page,collection(page,tokens)[tokens[0]],22,OWNER_B)
                    page.locator(f'[data-physical-ap="{tokens[0]}"]').click()
                    drawer=page.locator("#detailBody")
                    expect(drawer.locator(".ap-summary-total")).to_contain_text("22대")
                    expect(drawer.locator(".operator-maintenance-select")).to_have_count(0)
                    page.locator("#detail #close").click()
                    page.locator(f'[data-physical-ap="{tokens[0]}"]').click()
                    expect(drawer.locator(".ap-summary-total")).not_to_contain_text("점검 중")
                    expect(drawer.locator(".ap-summary-total")).to_contain_text("22대")
                    publish(view,[],now[0],paused=True)
                    stopped=collection(page,tokens)
                    assert_reading(page,stopped[tokens[0]],None,OWNER_B)
            with Store(folder/"storage",mode="diagnostic") as reopened:
                restored=DiagnosticView(reopened,lambda:now[0],key=key)
                publish(restored,[],now[0])
                publish(restored,[],now[0],paused=True)
                with surface(browser,folder/"restart",restored,service=service) as page:
                    stale=collection(page,tokens)
                    assert_reading(page,stale[tokens[0]],None,OWNER_B)
                    assert_reading(page,stale[tokens[1]],None,OWNER_A)
                    assert any(row["clients"]==22 for row in reopened.snapshot()["radios"])
            print("C06 PASS", "HTTPS Service" if service else "Desktop",
                  "same-name exact scopes, moved 11 to 22, other unknown, AM/WIPS excluded, legacy marker ignored, stop/restart withheld")


if __name__=="__main__":
    main()
