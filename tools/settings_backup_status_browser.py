"""Actual Data backup status view from cached synthetic receipts; never start maintenance."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.maintenance import BackgroundMaintenance
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_settings_category

NOW=1800000000


def cached(core, state):
    def denied():
        raise AssertionError("status display must not start maintenance")
    worker=object.__new__(BackgroundMaintenance)
    worker.maintenance=SimpleNamespace(core_only=core,tick=denied)
    worker.pending=None
    worker.last=dict(state)
    return worker.web_status(False,None)


def data(page):
    page.set_default_timeout(7000)
    open_settings_category(page,"데이터 관리")
    storage = page.locator("details > summary").filter(has_text="고급 저장소 관리")
    if storage.is_visible() and not storage.evaluate("node => node.parentElement.open"):
        storage.click()


def field(page, name):
    return page.locator(f'[data-backup-status="{name}"]')


def main():
    executable=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        local=cached(True,{"status":"ok","last_attempt":NOW,"raw_history_days":14,
                           "raw_history_backup_at":NOW-50,"last_core_backup":NOW-86400,
                           "retention":"disk_protection","backup_disk_level":"limited",
                           "raw_history_backup":"fixture-private-directory"})
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=executable) as browser:
            diagnostics=devices.operations.diagnostics
            baseline=diagnostics.status
            with patch.object(diagnostics,"status",side_effect=lambda:{**baseline(),**local}):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                data(page)
                expect(field(page,"core")).to_contain_text("정기 실행 안 함")
                expect(field(page,"core")).to_contain_text("기록된 최근 성공")
                expect(field(page,"aggregate")).to_contain_text("성공 기록 없음")
                expect(field(page,"protection")).to_contain_text("디스크 보호로 처리 보류")
                expect(field(page,"protection")).to_contain_text("기록된 최근 성공")
                expect(field(page,"manual")).to_contain_text("실제로 저장됐는지 확인하지 않습니다.")
                expect(page.get_by_text("자동 DB 백업에는 일별 Radio 원시 이력과 메모리의 CLI 원문이 포함되지 않습니다.",
                                        exact=True)).to_be_visible()
                assert not devices.monitor.requests
        service=cached(False,{"status":"backup_deferred_disk","last_attempt":NOW,
                              "last_core_backup":NOW-50,"last_aggregate_backup":None,
                              "last_aggregate_backup_name":"fixture-private-directory","backup_disk_level":"critical"})
        with Store(root/"svcstate"/"data",mode="diagnostic") as store:
            view=DiagnosticView(store,lambda:NOW)
            with service_fixture(root/"https",view,maintenance_status=lambda:service) as (url,cert), pw.chromium.launch(
                    executable_path=executable,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"admin")
                data(page)
                page.get_by_role("button",name="백업 상태 및 보존 정책 조회").click()
                expect(field(page,"core")).to_contain_text("1일 목표")
                expect(field(page,"aggregate")).to_contain_text("성공 기록 없음 · 7일 목표")
                expect(field(page,"protection")).to_contain_text("현재 모드에서 별도 지원 안 함")
                expect(field(page,"manual")).to_contain_text("사용자가 실행하는 별도 작업")
                expect(page.get_by_text("디스크 부족으로 백업 보류",exact=False)).to_be_visible()
                result=page.evaluate("""async () => (await (await fetch("/api/admin/status",
                    {headers:{"X-AWQM-View":document.body.dataset.sessionView}})).json()).maintenance""")
                assert result==service and "fixture-private-directory" not in str(result)
    print("Desktop and HTTPS report separate cached scheduled, on-demand protection and manual export status; no backup was invoked")


if __name__=="__main__":
    main()
