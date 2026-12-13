"""Exercise opt-in and effective cadence on the local desktop settings page."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import _KST
from tools.ui2_local_scale import local_server


def verify():
    with TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile") as (web,wires,url,token):
        web.operations.diagnostics._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        actual_datetime = datetime
        class Saturday(datetime):
            @classmethod
            def fromtimestamp(cls, timestamp, tz=None):
                if tz is _KST:
                    return actual_datetime(2026,12,12,12,tzinfo=_KST)
                return actual_datetime.fromtimestamp(timestamp, tz)
        with patch("awqm.device_monitor.datetime", Saturday), sync_playwright() as pw:
            br=pw.chromium.launch()
            try:
                page=br.new_page()
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.goto(url+"/#settings="+token)
                page.locator("#nav [data-view=settings]").click()
                page.locator("[data-settings-tab=collection]").click()
                checkbox=page.locator("#quiet-collection")
                status=page.locator("#quiet-collection-status")
                button=page.locator("#save-quiet-collection")
                expect(status).to_contain_text("설정 꺼짐")
                expect(checkbox).not_to_be_checked()
                checkbox.check()
                expect(button).to_be_enabled()
                button.click()
                expect(status).to_contain_text("유효 기본 간격 120초")
                page.reload()
                page.locator("#nav [data-view=settings]").click()
                page.locator("[data-settings-tab=collection]").click()
                expect(checkbox).to_be_checked()
                expect(page.locator("#interval")).to_have_value("60")
                expect(status).to_contain_text("유효 기본 간격 120초")
                assert not wires,wires
                assert not errors,errors
            finally:
                br.close()
    print("PASS: native desktop settings opt-in, persistence on reload, KST cadence, no added SSH")


if __name__=="__main__":
    verify()
