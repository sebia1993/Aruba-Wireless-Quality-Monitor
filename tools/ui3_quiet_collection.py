"""Exercise opt-in and effective cadence on the local desktop settings page."""
import os
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.collection_policy import CollectionPolicy
from tools.settings_policy_readback_browser import panel
from tools.ui2_local_scale import local_server


def verify():
    with TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile") as (web,wires,url,token):
        web.operations.diagnostics._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        web.dispatch({"action":"collection_policy","policy":CollectionPolicy(differentiated=False).to_dict()})
        with patch("awqm.device_monitor.time",wraps=time) as clock, sync_playwright() as pw:
            def set_kst(stamp):
                clock.time.return_value=datetime.fromisoformat(stamp+"+09:00").timestamp()
            set_kst("2026-12-12T12:00:00")
            br=pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
            try:
                page=br.new_page()
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.goto(url+"/#settings="+token)
                section=panel(page)
                checkbox=section.locator("#quiet-collection")
                status=section.locator("[data-cadence-effective]")
                button=section.get_by_role("button",name="수집 정책 저장")
                expect(status).to_contain_text("현재 기본 주기 · 60초")
                expect(checkbox).not_to_be_checked()
                checkbox.check()
                section.get_by_label("휴무일",exact=True).fill("2026-12-25")
                expect(button).to_be_enabled()
                button.click()
                expect(section.get_by_role("status")).to_contain_text("수집 주기를 저장했습니다.")
                expect(status).to_contain_text("현재 기본 주기 · 120초")
                for stamp,seconds in (("2026-12-14T07:59:00",120),("2026-12-14T08:00:00",60),
                                      ("2026-12-14T16:59:00",60),("2026-12-14T17:00:00",120),
                                      ("2026-12-19T12:00:00",120),("2026-12-25T12:00:00",120)):
                    set_kst(stamp)
                    page.reload()
                    section=panel(page)
                    expect(checkbox).to_be_checked()
                    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("60")
                    expect(status).to_contain_text(f"현재 기본 주기 · {seconds}초")
                    assert web.collection_cadence()["effective_seconds"]==seconds
                assert not wires,wires
                assert not errors,errors
            finally:
                br.close()
    print("PASS: native desktop settings opt-in, persistence on reload, KST cadence, no added SSH")


if __name__=="__main__":
    verify()
