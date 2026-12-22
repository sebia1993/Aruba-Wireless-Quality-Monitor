"""C01: exact confirmed AP total and selected-band subtotal in real Desktop."""
from datetime import datetime
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server

sys.path.append(str(Path(__file__).resolve().parents[1]/"tests"))
from test_ap_client_count_evidence import QualityListFallbackRegression

def main():
    fixture=QualityListFallbackRegression()
    view,evidence=fixture.publication()
    assert evidence["total_clients"]==16
    try:
        with TemporaryDirectory() as root,sync_playwright() as p:
            with server(Path(root)) as (url,key,devices),p.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as b:
                devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
                with patch.object(devices.operations.diagnostics,"view",return_value=view):
                    page=b.new_page(viewport={"width":1366,"height":768})
                    page.clock.install(time=datetime.fromtimestamp(2002))
                    page.goto(url+"#settings="+key)
                    page.locator("#nav [data-view=observations]").click()
                    row=page.locator('table[data-column-schema="obs-ap"] tbody tr')
                    expect(row).to_have_count(1)
                    expect(row).to_contain_text("16대")
                    page.locator("#obs-radio-filter-details > summary").click()
                    page.locator('[data-operator-band="5GHz"]').click()
                    for text in ("16대","5GHz 12대","ch44","91%","5%"):
                        expect(row).to_contain_text(text)
                    page.locator('[data-focus-key^="obs-ap-"]').first.click()
                    expect(page.locator(".ap-summary-total")).to_contain_text("16대")
                    page.close()
                assert not devices.monitor.requests
        print("C01: 16 overall, 5GHz 12, ch44/91%/5%, summary 16; no extra SSH")
    finally:
        fixture.doCleanups()
if __name__=="__main__":
    main()
