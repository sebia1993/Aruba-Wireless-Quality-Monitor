"""Desktop storage warning exercised with synthetic data and a local UI."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.local_diagnostics import _LocalStore
from tools.ui2_local_scale import local_server


def verify():
    with TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile") as (web,wires,url,token):
        diag=web.operations.diagnostics
        diag._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        one=web.profiles.list()[0]
        with sync_playwright() as pw:
            browser=pw.chromium.launch()
            try:
                page=browser.new_page()
                errors=[]
                page.on("pageerror",lambda err:errors.append(str(err)))
                page.goto(url+"/#settings="+token)
                notice=page.locator("#operator-history-storage-warning")
                expect(notice).to_be_hidden()
                with patch.object(_LocalStore,"save_batch",side_effect=sqlite3.OperationalError("SYNTHETIC_DB_PRIVATE")):
                    web.monitor.start(one,"fixture",once=True)
                    cutoff=time.monotonic()+8
                    while web.monitor.ownership_state()!="idle" and time.monotonic()<cutoff:
                        time.sleep(.01)
                    assert web.monitor.ownership_state()=="idle"
                page.reload()
                expect(notice).to_be_visible()
                expect(notice).to_contain_text("이력 저장 일시 중단")
                expect(notice).to_contain_text("저장소 쓰기·접근 확인 필요")
                expect(notice).not_to_contain_text("SYNTHETIC_DB_PRIVATE")
                obs=web.dispatch({"action":"read","id":one.id,"table":"Radio","page":0})
                assert obs["table"]["total"]>0
                item=next(slot for slot in obs["slots"] if slot["id"]==one.id)
                assert item["stale"] is True and item["running"] is False
                assert diag.view().page()["total"]==0
                diag._usage=lambda _:SimpleNamespace(total=500*2**30,free=1)
                try:
                    web.monitor.start(one,"fixture")
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("critical disk allowed a new collection")
                page.reload()
                expect(notice).to_contain_text("디스크 여유 공간 부족")
                obs_again=web.dispatch({"action":"read","id":one.id,"table":"Radio","page":0})
                assert obs_again["table"]["rows"]==obs["table"]["rows"]
                assert len(wires)==1,len(wires)
                assert not errors,errors
            finally:
                browser.close()
    print("PASS: desktop storage notices, stale retained data, no false history, critical disk no extra wire")


if __name__=="__main__":
    verify()
