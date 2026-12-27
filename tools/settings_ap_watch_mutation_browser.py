"""Synthetic AP watch scope and read/write ownership via the real Desktop page."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from awqm.ap_stability_runtime import ACTIVE, DB, StabilityRuntime
from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from awqm.worker import ControllerWorker
from tools.desktop_http_fixture import server


def main():
    clock = [1797472800]
    workers = {}
    with TemporaryDirectory() as tmp, sync_playwright() as pw, patch(
            "awqm.ap_stability_runtime.confirmed_md_strict",
            side_effect=lambda s:(s,"strict-fixture") if isinstance(s,str) else None):
        root=Path(tmp)
        with Store(root/"deskstore") as store, server(root/"settings") as (url,key,devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,[f"192.0.2.{i}" for i in range(1,7)])
            profiles=devices.profiles.list()
            diag=devices.operations.diagnostics
            view=DiagnosticView(store,lambda:clock[0])
            fixture=SimpleNamespace(engine=SimpleNamespace(store=store))
            policy=store.stability
            original_status=diag.status()
            def snapshot():
                with policy.read() as tx:
                    return tx.settings()
            with patch.object(diag,"view",return_value=view), patch.object(diag,"_runtime",fixture), patch.object(
                    diag,"check_ready",return_value=None), patch.object(diag,"ap_watch_workers",return_value=workers), patch.object(
                    diag,"status",return_value={**original_status,"writer_active":True}):
                page,stale=browser.new_page(),browser.new_page()
                base=url.rstrip("/")
                headers={"Origin":base,"X-AWQM-Settings":key,"Content-Type":"application/json"}
                def open_watch(p):
                    p.goto(url+"#settings="+key)
                    p.locator('#nav [data-view="settings"]').click()
                    p.locator('[data-settings-tab="quality"]').click()
                    panel=p.locator("#availability-settings")
                    advanced=panel.locator("#ap-watch-conditions")
                    expect(panel.get_by_role("button",name="AP 설정 저장")).not_to_be_visible()
                    advanced.locator(":scope > summary").click()
                    expect(panel.get_by_role("button",name="AP 설정 저장")).to_be_enabled(timeout=10000)
                    return panel
                def send(payload, p=page, credential=key):
                    return p.request.post(base+"/api/desktop/analysis",
                        data=json.dumps({"source":"/api/ap-availability","fields":{"payload":json.dumps(payload)}}),
                        headers={**headers,"X-AWQM-Settings":credential})
                def state():
                    r=page.request.post(base+"/api/desktop/analysis",
                       data=json.dumps({"source":"/api/ap-availability?view=watch_readiness"}),headers=headers)
                    assert r.status==200
                    return r.json()
                first=snapshot()
                assert not first["enabled"] and not first["scopes"]
                panel=open_watch(page)
                expect(panel.locator("[data-ap-watch-readiness]")).to_contain_text("감시 꺼짐")
                expect(panel.get_by_label("기록만 남기고 팝업 끄기",exact=True)).to_be_visible()
                expect(panel.get_by_label("AP 장애·복구 팝업 받기",exact=True)).to_be_visible()
                panel.get_by_label("AP 연결 감시",exact=True).check()
                panel.get_by_label("변경 사유").fill("synthetic enable without scope")
                panel.get_by_role("button",name="AP 설정 저장").click()
                expect(panel.locator("[data-ap-watch-readiness]")).to_contain_text("감시 준비 필요")
                assert state()["approved"]==0 and state()["state"]=="approval_required"

                panel.get_by_role("button",name="범위 추가").click()
                panel.get_by_label("사이트",exact=True).fill("synthetic")
                panel.get_by_label("담당 WLC 그룹 이름",exact=True).fill("approved")
                panel.get_by_label("WLC ID (쉼표 구분)").fill(",".join(p.id for p in profiles[:4]))
                panel.get_by_label("같은 회차의 WLC 간 수집 시각 차이 허용값(초)").fill("30")
                panel.get_by_label("이 값이 AP 자체 가동시간임을 확인했습니다").check()
                panel.get_by_label("변경 사유").fill("synthetic four-slot evidence")
                clock[0]+=2
                panel.get_by_role("button",name="AP 설정 저장").click()
                expect(panel.locator("[data-ap-watch-readiness]")).to_contain_text("등록 6대 / 저장 승인 4대")
                assert state()["state"]=="pending"
                clock[0]+=60
                for p in profiles[:4]:
                    worker=workers[p.id]=ControllerWorker(p.id,None,wall=lambda:clock[0])
                    worker.session=p.host
                    for cmd in (DB,ACTIVE):
                        worker._record(cmd,"success",[],observed_at=clock[0],run_id=f"synthetic-{p.id}-{cmd}")
                    worker.sync_desktop_observation(schedule={cmd:{"interval":60,"next_due_at":clock[0]+60}
                                                               for cmd in (DB,ACTIVE)})
                StabilityRuntime(store).tick(workers,clock[0])
                page.reload()
                panel=open_watch(page)
                expect(panel.locator("[data-ap-watch-readiness]")).to_contain_text("등록 6대 / 저장 승인 4대 / 검증된 현재 자료 4대 / 저장 관측 확인 4대")
                other=open_watch(stale)
                retention=browser.new_page()
                open_watch(retention)
                retention.locator('[data-settings-tab="data"]').click()
                retention.locator("#settings-retention-reference > summary").click()
                data_panel=retention.locator("#availability-retention")
                expect(data_panel.get_by_label("장애 이력 보존일")).to_have_value("90")
                expect(data_panel.get_by_label("장애 이력 보존일")).to_be_disabled()
                expect(data_panel.get_by_role("button",name="AP 보관 정책 저장")).to_have_count(0)
                before=snapshot()
                requests=[]
                page.on("request",lambda r:requests.append(json.loads(r.post_data_json["fields"]["payload"]))
                        if r.method=="POST" and r.url.endswith("/api/desktop/analysis")
                        and "fields" in (r.post_data_json or {})
                        and r.post_data_json.get("source")=="/api/ap-availability" else None)
                panel.get_by_label("AP 연결 감시",exact=True).uncheck()
                expect(panel.get_by_label("변경 사유")).to_have_value("")
                panel.get_by_role("button",name="AP 설정 저장").click()
                expect(panel.locator("[data-ap-watch-readiness]")).to_contain_text("감시 꺼짐")
                assert len(requests)==1 and requests[0]["changes"]=={"enabled":False}
                assert "감시 끄기" in requests[0]["reason"]
                after=snapshot()
                assert after["version"]==before["version"]+1 and not after["enabled"]
                assert all(after[k]==before[k] for k in ("scopes","shadow","auto","deep","tray","retention"))
                payload=requests[0]
                assert send(payload).status==200 and snapshot()==after
                assert send({**payload,"changes":{"enabled":True}}).status==409 and snapshot()==after
                assert send({**payload,"request_id":uuid4().hex,"version":after["version"],
                             "changes":{"scopes":[{**after["scopes"][0],"controllers":["unregistered-fixture"]}]}}).status==400
                assert send({**payload,"request_id":uuid4().hex},credential="invalid").status in (401,403)
                other.get_by_label("AP 연결 감시",exact=True).uncheck()
                other.get_by_role("button",name="AP 설정 저장").click()
                expect(other.get_by_role("status")).to_contain_text("대상이나 설정이 변경되었습니다")
                # A stale legacy client still cannot overwrite the changed
                # AP watch version. It no longer has a retention save control.
                stale=send({**payload,"request_id":uuid4().hex,
                            "changes":{"history_days":100}})
                assert stale.status==409
                expect(data_panel.get_by_label("장애 이력 보존일")).to_have_value("90")
                expect(data_panel).to_contain_text("자동 정리하지 않습니다")
                assert snapshot()==after
                assert not devices.monitor.requests
                with policy.read() as tx:
                    assert not tx.rows("jobs") and not tx.rows("notifications")
    print("AP watch: disabled/zero-scope/pending/observed 4 of 6; enabled-only reason, replay/stale/outside scope rejected, no expanded consent")


if __name__=="__main__":
    main()
