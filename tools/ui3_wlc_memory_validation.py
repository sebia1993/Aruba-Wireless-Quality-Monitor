"""Test the desktop WLC memory and slow-link panels through synthetic loopback."""
import json
import os
import re
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace

from playwright.sync_api import expect,sync_playwright

from awqm.controller_resources import MEMORY
from tools.ui3_routes import open_settings_category
from tools.ui2_local_scale import local_server


def run(*, extended=True):
    with tempfile.TemporaryDirectory() as tmp, local_server(Path(tmp)/"profile", extended=extended) as (devices,wires,base,token):
        assert devices.core_only is not extended, "unexpected synthetic runtime scope"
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
                page.locator("#nav [data-view=overview]").click()
                on = page.locator('.controller-card[data-controller="WLC-1"]')
                off = page.locator('.controller-card[data-controller="WLC-2"]')
                expect(on).to_contain_text("MEM 60%")
                bar = on.locator(".cmd-status-bar")
                expect(bar).to_contain_text(re.compile(r"정상 [5-7]/7"))
                expect(bar).not_to_have_attribute("data-tone", "issue")
                expect(off.locator(".cmd-status-bar")).to_contain_text(re.compile(r"정상 [4-6]/6"))
                bar.click()
                dialog = page.locator("#awqm-cmd-diag-modal")
                expect(dialog).to_be_visible()
                expect(dialog.locator("tr").filter(has_text="show memory")).to_contain_text("정상")
                expect(dialog.locator("tbody tr")).to_have_count(7)
                cpu = dialog.locator('tr[data-command="show cpuload"]')
                expect(cpu).to_contain_text("KST")
                expect(cpu.locator("td").nth(4)).to_contain_text("KST")
                expect(cpu.locator("td").nth(5)).to_contain_text("KST")
                expect(cpu.locator("td").nth(6)).to_contain_text("KST")
                # The later WLCs may still be in their initial serial startup.
                wire = next(w for w in wires if w.prompt.startswith(b"(WLC-1) "))
                calls = tuple(wire.sent)
                assert "show cpuload\n" in calls
                cpu.locator(".cmd-diag-raw").click()
                expect(page.locator("#capture-data .capture-raw-console__value")).to_have_text("show cpuload")
                page.locator("#capture-close").click()
                assert tuple(wire.sent) == calls
                off.locator(".cmd-status-bar").focus()
                page.keyboard.press("Enter")
                expect(dialog.locator('tr[data-command="show memory"]')).to_contain_text("비활성화")
                dialog.get_by_role("button", name="닫기").click()
                expect(off).to_contain_text("MEM OFF")
                expect(off.locator(".wlc-values")).to_have_attribute("title", "메모리: 수집 OFF")
                on.click()
                expect(page.locator("#detailBody .wlc-peer-detail")).to_contain_text("논리 멤버십")
                page.keyboard.press("Escape")
                open_settings_category(page, "모니터링")
                page.locator("#settings-device-collection-advanced > summary").click()
                page.locator("#v15-per-wlc-select").select_option("WLC-1")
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
                link=page.locator("#wlc-link-settings")
                expect(link).to_contain_text("저속망 꺼짐")
                link.get_by_role("button",name="저속망 켜기").click()
                expect(link).to_contain_text("1.5배 (회차 한도 90초)")
                first,second=devices.profiles.list()[:2]
                assert devices.profiles.wan_slow_link(first)
                assert not devices.profiles.wan_slow_link(second)
                # Reopen from a fresh page and prove the setting was persisted.
                page.reload()
                open_settings_category(page, "모니터링")
                page.locator("#settings-device-collection-advanced > summary").click()
                page.locator("#v15-per-wlc-select").select_option("WLC-1")
                expect(link).to_contain_text("저속망 켜짐")
                link.get_by_role("button",name="저속망 끄기").click()
                expect(link).to_contain_text("저속망 꺼짐")
                assert not devices.profiles.wan_slow_link(first)
                assert not errors, errors
                return dict(synthetic=True,browser=br.version,desktop=True,installed=False,
                            memory_percent=60,unit="Kb",core_only=devices.core_only,persistent_opt_out=True,per_wlc_slow_link_verified=True,field_validated=False)
            finally:
                br.close()


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--core-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(extended=not args.core_only),indent=2))
