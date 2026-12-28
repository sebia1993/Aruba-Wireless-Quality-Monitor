"""Desktop per-device session controls against synthetic local WLCs."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from playwright.sync_api import expect,sync_playwright

from tools.ui2_local_scale import local_server


def verify():
    with TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile") as (web,wires,url,token):
        web.operations.diagnostics._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        web.dispatch({"action":"start_all"})
        with sync_playwright() as pw:
            br=pw.chromium.launch()
            try:
                page=br.new_page()
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.goto(url+"/#settings="+token)
                page.locator("#nav [data-view=settings]").click()
                active=page.locator("#test-results [data-id='WLC-1']")
                peer=page.locator("#test-results [data-id='WLC-2']")
                expect(active).to_contain_text("SSH 1/1")
                expect(peer).to_contain_text("SSH 1/1")
                page.locator("#slot").select_option("WLC-1")
                page.locator("#settings-device-overview").click()
                expect(page.locator("#collection-slot")).to_have_value("WLC-1")
                button=page.locator("#pause-wlc")
                expect(button).to_have_text("이 장비만 수집 일시정지")
                button.click()
                expect(active).to_contain_text("사용자 일시정지")
                expect(active).to_contain_text("SSH 0/1")
                expect(active).to_contain_text("직전 정상 종료")
                expect(peer).to_contain_text("SSH 1/1")
                expect(button).to_have_text("이 장비만 수집 재개")
                button.click()
                expect(active).to_contain_text("SSH 1/1")
                expect(peer).to_contain_text("SSH 1/1")
                with web.operations.audit_log()._db() as db:
                    audit=db.execute("SELECT event,target FROM audit WHERE event IN (?,?) ORDER BY id",
                        ("wlc_pause_requested","wlc_resume_requested")).fetchall()
                assert audit==[("wlc_pause_requested","WLC-1"),("wlc_resume_requested","WLC-1")],audit
                assert len(wires)==5,len(wires)  # four initial sessions and one explicit replacement
                assert not errors,errors
            finally:
                br.close()
    print("PASS: one WLC drains on pause; peer stays active; resume and audit verified.")


if __name__=="__main__":
    verify()
