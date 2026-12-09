"""Test the shipped desktop WLC memory display through synthetic loopback."""
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace

from playwright.sync_api import expect,sync_playwright

from awqm.controller_resources import MEMORY
from tools.ui2_local_scale import local_server


def run():
    with tempfile.TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile", extended=True) as (devices,wires,base,token):
        assert not devices.core_only, "explicit synthetic extended opt-in was not loaded"
        devices.operations.diagnostics._usage=lambda _:SimpleNamespace(total=500*2**30,free=100*2**30)
        devices.dispatch({"action":"memory_collection","id":"WLC-2","enabled":False})
        devices.dispatch({"action":"start_all"})
        deadline=time.monotonic()+45
        while not ((devices.monitor.state("WLC-1").get("memory") or {}).get("status")=="parsed" and
                   (devices.monitor.state("WLC-2").get("memory") or {}).get("status")=="disabled"):
            if time.monotonic()>deadline:
                raise RuntimeError("first WLC memory sample / explicit off not observed")
            time.sleep(.1)
        with sync_playwright() as p:
            target=os.environ.get("AWQM_VALIDATION_CHROMIUM")
            br=p.chromium.launch(**({"executable_path":target} if target else {}))
            try:
                page=br.new_page()
                errors=[]
                page.on("pageerror",lambda e:errors.append(e.message))
                page.goto(base+"/#settings="+token)
                page.locator("#nav [data-view=observations]").click()
                page.locator('[data-obs-tab="wlc"]').click()
                wlc=page.locator('[data-focus-key="obs-wlc-WLC-1"]')
                table=page.locator(".obs-hub-body")
                expect(table).to_contain_text("60% · 마지막 성공")
                expect(table).to_contain_text("수집 OFF")
                expect(table).not_to_contain_text("1000 Kb")
                wlc.click()
                panel=page.locator("#wlc-memory-detail")
                expect(panel).to_contain_text("1000 Kb")
                expect(panel).to_contain_text("600 Kb")
                expect(panel).to_contain_text("400 Kb")
                expect(panel).to_contain_text("60%")
                button=panel.get_by_role("button",name="메모리 수집 끄기")
                button.click()
                expect(panel).to_contain_text("수집 OFF")
                expect(panel).not_to_contain_text("1000 Kb")
                assert not devices.profiles.memory_enabled(devices.profiles.list()[0])
                assert sum(any(x.startswith(MEMORY+"\n") for x in w.sent) for w in wires)>=1
                assert not errors, errors
                return dict(synthetic=True,browser=br.version,desktop=True,installed=False,
                            memory_percent=60,unit="Kb",persistent_opt_out=True,field_validated=False)
            finally:
                br.close()


if __name__=="__main__":
    print(json.dumps(run(),indent=2))
