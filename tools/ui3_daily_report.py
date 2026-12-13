"""Print a one-page daily report from the already admitted hourly observation view."""
from datetime import datetime, timezone
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.operator_hourly_rf import kst_day
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_overview_history_lazy import path_of
from tools.ui3_wlc_scope_tabs import synthetic_view


def exercise(page, root, filename):
    page.set_default_timeout(7000)
    hourly_reads = []
    page.on("request", lambda req: hourly_reads.append(req.url) if path_of(req)=="/api/rf/hourly" else None)
    report_button=page.get_by_role("button",name="일일 요약 보고서")
    expect(report_button).to_have_count(0)
    assert not hourly_reads
    page.locator("#operator-overview-history > summary").press("Enter")
    expect(report_button).to_be_visible()
    assert len(hourly_reads)==1, hourly_reads
    report_button.click()
    report=page.get_by_role("dialog",name="AWQM 일일 무선 요약")
    expect(report).to_be_visible()
    expect(report).to_contain_text("KST")
    expect(report).to_contain_text("기준 초과 관측 시간")
    expect(report).to_contain_text("위험 1 / 주의 0")
    expect(report).to_contain_text("미측정")
    expect(report).to_contain_text("미도래")
    expect(report.locator("tbody tr")).to_have_count(12)
    assert "192.0.2." not in report.inner_text()
    page.evaluate("() => { window.reportPrints=0; window.print=()=>{window.reportPrints++}; }")
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    report.get_by_role("button",name="인쇄 / PDF 저장").click()
    assert page.evaluate("window.reportPrints")==1, errors
    for paper in ("A4","Letter"):
        path=root/(filename+"-"+paper+".pdf")
        page.pdf(path=path,format=paper,print_background=True)
        metadata=subprocess.check_output(["pdfinfo",str(path)],text=True)
        text=subprocess.check_output(["pdftotext",str(path),"-"],text=True)
        assert any(line.split()==["Pages:","1"] for line in metadata.splitlines()),metadata
        assert "AWQM 일일 무선 요약" in " ".join(text.split()) and "23:00" in text and "미측정" in text,text
        assert "최근 수집" not in text and "PDF 저장" not in text,text
    assert len(hourly_reads)==1, hourly_reads
    report.get_by_role("button",name="닫기").click()
    expect(report).to_have_count(0)
    expect(report_button).to_be_focused()
    assert page.evaluate("!document.body.dataset.dailyReportPrint")
    assert not errors, errors


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        now=kst_day(int(view.clock()))+10*3600+600
        view.clock=lambda:now
        fixed=datetime.fromtimestamp(now,timezone.utc)
        view.operator_hourly_rf.ingest(now,[("synthetic-ap",{
            "controller":"WLC-1","band":"5GHz","ap_name":"SYNTHETIC-AP","observed_at":now,
            "utilization":95,"interference":30,"noise":-100,
        })])
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840})
                page.clock.set_fixed_time(fixed)
                page.goto(url+"#settings="+token)
                exercise(page,root,"desktop")
                assert not devices.monitor.requests
        with service_fixture(root/"service",view,service_targets=[SimpleNamespace(id="WLC-1",ip="192.0.2.1")]) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page=browser.new_page(viewport={"width":1200,"height":850})
            page.clock.set_fixed_time(fixed)
            login(page,url,"operator")
            exercise(page,root,"service")
    print("Daily RF report PASS: 1-page A4/Letter PDF, Desktop and HTTPS operator, one explicit existing read")


if __name__=="__main__":
    main()
