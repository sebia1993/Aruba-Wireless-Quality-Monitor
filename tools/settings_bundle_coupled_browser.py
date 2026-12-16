"""Synthetic unified backup/restore rollback on actual Desktop and HTTPS routes."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
import time
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.ap_area_store import APAreaStore
from awqm.collection_policy import POLICY_FILE as COLLECTION_POLICY_FILE, load_collection_policy, save_collection_policy
from awqm.diagnostic_view import DiagnosticView
from awqm.rf_quality_policy import RF_POLICY_FILE, RFQualityPolicy, load_rf_quality_policy, save_rf_quality_policy
from awqm.scheduler import Scheduler
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.settings_bundle_service_browser import settings
from tools.ui3_incident_rf_filters import service_fixture


IDS=("lab:001122334455","lab:001122334466")


def set_areas(store, zone):
    for pid in IDS:
        store.set_assignment(physical_ap_id=pid, site="시험", building="본관",
                             floor="3층", zone=zone, ap_name="합성", source="manual", actor="fixture")


def zones(store):
    return {row["physical_ap_id"]:row["zone"] for row in store.list_assignments()}


def verify(page, root, areas, runtime, set_runtime):
    initial=load_collection_policy(root)
    baseline_rf=load_rf_quality_policy(root)
    source=type(initial).from_dict(dict(initial.to_dict(),business_interval=90))
    rf=RFQualityPolicy.from_dict(dict(baseline_rf.to_dict(),
                                  long_sustained_seconds=baseline_rf.long_sustained_seconds+60))
    save_collection_policy(root,source)
    save_rf_quality_policy(root,rf,actor="fixture",now=123)
    set_areas(areas,"복원 원본")
    panel=settings(page)
    with page.expect_download() as saved:
        panel.get_by_role("button",name="통합 백업 다운로드").click()
    raw=saved.value.path().read_bytes()
    assert {"collection_policy","rf_policy","areas"} <= set(json.loads(raw)["sections"]["policy"]["payload"]["sections"])
    save_collection_policy(root,initial)
    save_rf_quality_policy(root,baseline_rf,actor="fixture",now=124)
    set_areas(areas,"현재 값")
    set_runtime(initial)
    before_runtime=runtime()
    paths=[root/COLLECTION_POLICY_FILE,root/RF_POLICY_FILE]
    before_blobs=[p.read_bytes() for p in paths]
    before_zones=zones(areas)
    panel.locator("input[type=file]").set_input_files({"name":"all.json","mimeType":"application/json","buffer":raw})
    panel.get_by_role("checkbox",name="화면 설정",exact=False).uncheck()
    panel.get_by_label("복원 방식").select_option("replace")
    preview=panel.get_by_role("button",name="선택한 설정 미리보기")
    apply=panel.get_by_role("button",name="미리 본 설정 복원")
    status=panel.get_by_role("status")
    preview.click()
    expect(apply).to_be_enabled()
    assert [p.read_bytes() for p in paths]==before_blobs and zones(areas)==before_zones
    original=APAreaStore.set_assignment
    touched=[]
    def fail_after_second(target, *args, **kwargs):
        result=original(target,*args,**kwargs)
        if kwargs.get("zone")=="복원 원본":
            touched.append(kwargs["physical_ap_id"])
            if len(touched)==2:
                assert runtime()!=before_runtime and all(p.read_bytes()!=b for p,b in zip(paths,before_blobs))
                raise OSError("synthetic after second committed area assignment")
        return result
    with patch.object(APAreaStore,"set_assignment",fail_after_second):
        with page.expect_response(lambda r:r.url.endswith("policy-apply") and r.request.method=="POST") as rejected:
            apply.click()
        result=rejected.value.json()
        expect(status).to_contain_text("실패 후 복구됨")
        for label in ("수집 정책","무선 품질 기준","AP 구역 배정"):
            expect(status).to_contain_text(label+": 복구됨")
    assert set(touched)==set(IDS), touched
    assert result["outcome"]=="rollback_verified", result
    assert {result["sections"][name]["status"] for name in ("collection_policy","rf_policy","areas")}=={"rolled_back"}
    assert [p.read_bytes() for p in paths]==before_blobs
    assert zones(areas)==before_zones and runtime()==before_runtime
    preview.click()
    expect(apply).to_be_enabled()
    with page.expect_response(lambda r:r.url.endswith("policy-apply") and r.request.method=="POST") as accepted:
        apply.click()
    expect(status).to_contain_text("운영 정책 확인 완료")
    for label in ("수집 정책","무선 품질 기준","AP 구역 배정"):
        expect(status).to_contain_text(label+": 적용됨")
    assert accepted.value.json()["ok"]
    assert load_collection_policy(root).business_interval==90 and runtime()[0].business_interval==90
    assert load_rf_quality_policy(root).long_sustained_seconds==rf.long_sustained_seconds
    assert zones(areas)==dict.fromkeys(IDS,"복원 원본")


def main():
    chromium=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=chromium) as browser:
            page=browser.new_page()
            page.set_default_timeout(7000)
            page.goto(url+"#settings="+key)
            state=[(devices.collection_policy,devices.interval,False)]
            def set_runtime(policy):
                state[0]=(policy,policy.business_interval,policy.differentiated)
            devices.monitor.collection_runtime_snapshot=lambda:state[0]
            devices.monitor.restore_collection_runtime=lambda old:state.__setitem__(0,old)
            devices.monitor.configure_collection_policy=set_runtime
            verify(page,devices.profiles.root,devices.operations.v15.area_store,lambda:state[0],set_runtime)
            assert not devices.monitor.requests
            print("Desktop coupled unified backup/restore rollback verified",flush=True)
        service_root=root/"service"
        service_root.mkdir()
        with Store(service_root/"data",mode="diagnostic") as store:
            schedule=Scheduler(start=100,policy=load_collection_policy(service_root))
            worker=SimpleNamespace(lock=RLock(),schedule=schedule,clock=lambda:115)
            view=DiagnosticView(store,time.time)
            with service_fixture(service_root/"https",view,workers={"fixture":worker}) as (url,cert), pw.chromium.launch(
                    executable_path=chromium,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                page.set_default_timeout(7000)
                login(page,url,"admin")
                verify(page,service_root,APAreaStore(service_root),
                       lambda:(schedule.policy,schedule.mode,dict(schedule.due)),
                       lambda policy:schedule.update_policy(policy,115))
                print("Authenticated HTTPS coupled unified backup/restore rollback verified",flush=True)


if __name__=="__main__":
    main()
