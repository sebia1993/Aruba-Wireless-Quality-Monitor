"""Saved values, loaded worker revision and successful routine receipt are separate."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.collection_policy import CollectionPolicy, POLICY_FILE, load_collection_policy, read_saved_collection_policy, save_collection_policy
from awqm.diagnostic_view import DiagnosticView
from awqm.service_config import Target
from awqm.storage import Store
from awqm.worker import ControllerWorker
from tools.browser_validation import fixture_spki, login
from tools.settings_policy_readback_browser import panel
from tools.ui3_incident_rf_filters import service_fixture


def main():
    chrome=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        now=int(time())
        state=root/"svcstate"
        saved=save_collection_policy(state,CollectionPolicy(),now=now-100)
        targets=(Target("fixture-a","192.0.2.1","fixture",root/"unset"),
                 Target("fixture-b","192.0.2.2","fixture",root/"unset"))
        def worker(target, policy):
            value=ControllerWorker(target.id,None,collection_policy=policy,ap_surge_host=target.ip)
            value.session=object()  # No real shell, network or scheduled execution.
            return value
        a=worker(targets[0],saved)
        def completed(current, started):
            command="show ap radio-summary"
            current._scheduled_collection.record_outcome(
                f"{current.controller}:{command}:{started}:{current.generation}",command=command,
                scheduled_at=started,started_at=started,finished_at=started+1,policy_version=current.schedule.policy.policy_version,
                status="success")
        completed(a,now-60)
        workers={targets[0].id:a}  # second slot is genuinely missing evidence
        with Store(state/"data",mode="diagnostic") as store:
            with service_fixture(root/"https",DiagnosticView(store,lambda:now),workers=workers,service_targets=targets) as (url,cert),pw.chromium.launch(
                    executable_path=chrome,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"admin")
                section=panel(page)
                status=section.get_by_role("status")
                expect(status).to_contain_text("Service 일정에 읽힌 저장 버전 일치 1/2대")
                expect(status).to_contain_text("일정 미확인 1대")
                expect(status).to_contain_text("최근 1시간 정기 Radio 성공 기록 1/1대")
                section.get_by_label("업무 주기",exact=True).select_option("120")
                section.get_by_label("비업무 주기",exact=True).select_option("180")
                path=state/POLICY_FILE
                before=path.read_bytes()
                with patch("awqm.collection_policy.atomic_write_text", side_effect=OSError("synthetic disk write failure")) as failed:
                    section.get_by_role("button",name="수집 정책 저장").click()
                    expect(status).to_contain_text("저장 결과를 확정할 수 없습니다.")
                    expect(status).not_to_contain_text("수집 정책 저장 확인")
                    assert failed.call_count==1
                assert path.read_bytes()==before
                assert read_saved_collection_policy(state)==saved and a.schedule.policy==saved
                page.reload()
                section=panel(page)
                status=section.get_by_role("status")
                expect(section.get_by_label("업무 주기",exact=True)).to_have_value("60")
                section.get_by_label("업무 주기",exact=True).select_option("120")
                section.get_by_label("비업무 주기",exact=True).select_option("180")
                section.get_by_role("button",name="수집 정책 저장").click()
                expect(status).to_contain_text("수집 정책 저장 확인")
                expect(status).to_contain_text("저장 버전 일치 0/2대")
                expect(status).to_contain_text("다른 버전 1대")
                expect(status).to_contain_text("실행 기록 미확인")
                assert a.schedule.policy.policy_version==saved.policy_version
                changed=read_saved_collection_policy(state)
                assert changed.business_interval==120 and changed.policy_version!=saved.policy_version
                # Test seam: an existing worker already holds the new configuration;
                # the application itself must not reload or restart from the status read.
                workers[targets[0].id]=worker(targets[0],changed)
                page.reload()
                section=panel(page)
                status=section.get_by_role("status")
                expect(status).to_contain_text("저장 버전 일치 1/2대")
                expect(status).to_contain_text("정기 Radio 성공 기록 0/1대")
                assert workers[targets[0].id].schedule.policy.policy_version==changed.policy_version
                viewer=browser.new_page()
                login(viewer,url,"operator")
                readonly=panel(viewer)
                expect(readonly.get_by_role("status")).to_contain_text("정기 Radio 성공 기록 0/1대")
                expect(readonly.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
                for _ in range(40):
                    if int(time())>=changed.updated_at+2:
                        break
                    page.wait_for_timeout(100)
                completed(workers[targets[0].id],changed.updated_at+1)
                page.reload()
                expect(panel(page).get_by_role("status")).to_contain_text("정기 Radio 성공 기록 1/1대")
        # Restart the synthetic HTTPS server and worker against the same persisted state.
        persisted=load_collection_policy(state)
        assert persisted==changed
        restarted=worker(targets[0],persisted)
        with Store(state/"data",mode="diagnostic") as reopened:
            with service_fixture(root/"https-restarted",DiagnosticView(reopened,lambda:now),
                    workers={targets[0].id:restarted},service_targets=targets) as (url,cert), pw.chromium.launch(
                    executable_path=chrome,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"admin")
                section=panel(page)
                expect(section.get_by_label("업무 주기",exact=True)).to_have_value("120")
                expect(section.get_by_role("status")).to_contain_text("저장 버전 일치 1/2대")
                expect(section.get_by_role("status")).to_contain_text("정기 Radio 성공 기록 0/1대")
    print("HTTPS cadence: failed disk write preserved prior policy, restart loaded durable policy without assuming a successful collection")


if __name__=="__main__":
    main()
