"""Actual Desktop/HTTPS watch summary using synthetic committed/current proof only."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.ap_stability_runtime import ACTIVE, DB, StabilityRuntime
from awqm.diagnostic_view import DiagnosticView
from awqm.service_config import Target
from awqm.storage import Store
from awqm.worker import ControllerWorker
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def seed(store, records, now):
    sample = records[:2]
    workers={slot:ControllerWorker(slot,None,wall=lambda:now) for slot,_ in records}
    store.stability.configure({"enabled":True,"scopes":[{"site":"synthetic","scope":"approved",
        "controllers":[slot for slot,_ in sample],"skew":30,"uptime_verified":True}]},
        version=0,now=now-10,actor="fixture",reason="synthetic only")
    for slot, host in sample:
        worker=workers[slot]
        worker.session=host
        for cmd in (DB,ACTIVE):
            worker._record(cmd,"success",[],observed_at=now,run_id=f"synthetic-{slot}-{cmd}")
        worker.sync_desktop_observation(schedule={cmd:{"interval":60,"next_due_at":now+60} for cmd in (DB,ACTIVE)})
    StabilityRuntime(store).tick(workers,now)
    return workers


def show(page):
    page.set_default_timeout(7000)
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="quality"]').click()
    status=page.locator('[data-ap-watch-readiness]')
    expect(status).to_contain_text("등록 3대 / 저장 승인 2대 / 검증된 현재 자료 2대 / 저장 관측 확인 2대")
    expect(status).to_contain_text("정상 또는 장애 확정이 아닙니다")


def main():
    exe=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw, patch(
            "awqm.ap_stability_runtime.confirmed_md_strict",
            side_effect=lambda s:(s,"strict-fixture") if isinstance(s,str) else None):
        root=Path(tmp)
        now=int(time())
        with Store(root/"deskstore") as store, server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=exe) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2","192.0.2.3"])
            diagnostics=devices.operations.diagnostics
            original=diagnostics.status
            workers=seed(store,[(p.id,p.host) for p in devices.profiles.list()],now)
            view=DiagnosticView(store,lambda:now)
            with patch.object(diagnostics,"view",return_value=view), patch.object(
                    diagnostics,"ap_watch_workers",return_value=workers), patch.object(
                    diagnostics,"status",side_effect=lambda:{**original(),"writer_active":True}):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                show(page)
                states=devices.monitor.requests
                assert not states
        records=[(f"Fixture-WLC-{i}",f"192.0.2.{i}") for i in range(1,4)]
        with Store(root/"svcstate"/"data") as store:
            workers=seed(store,records,now)
            view=DiagnosticView(store,lambda:now)
            targets=tuple(Target(slot,host,"fixture",root/"unused") for slot,host in records)
            with service_fixture(root/"https",view,workers=workers,service_targets=targets) as (url,cert), pw.chromium.launch(
                    executable_path=exe,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"operator")
                show(page)
                data=page.evaluate("""async () => (await (await fetch("/api/ap-availability?view=watch_readiness",
                    {headers:{"X-AWQM-View":document.body.dataset.sessionView}})).json())""")
                assert data=={"state":"observed","registered":3,"approved":2,"verified":2,"observed":2,"shadow":True},data
                assert all(slot not in str(data) and host not in str(data) for slot,host in records)
    print("Desktop and read-only HTTPS AP watch aggregate verifies 2/3 current approved committed scope and never serializes identifiers")


if __name__=="__main__":
    main()
