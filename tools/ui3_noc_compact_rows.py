"""Show four representative APs as scannable rows, preserving the history action."""
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import urlsplit,parse_qs
from awqm.hang_store import HangStore
from playwright.sync_api import expect,sync_playwright
from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.ui3_noc_pager import publish_exact_demo_case,show_source_evidence


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp);at=int(time())-10
        with Store(root/'data',mode='diagnostic') as store,server(root/'desktop') as (url,key,devices),pw.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser:
            devices.profiles.configure_shared('fixture','fixture-only',False,['192.0.2.1'])
            view=DiagnosticView(store,lambda:at);publish_exact_demo_case(view,at)
            with patch.object(devices.operations.diagnostics,'view',return_value=view):
                page=browser.new_page(viewport={'width':1366,'height':768});page.clock.install(time=datetime.fromtimestamp(at+1));page.goto(url+'#settings='+key)
                page.locator('#noc-mode').click();page.evaluate('() => window.awqmRefreshOverview()')
                show_source_evidence(page)
                cards=page.locator('.operator-noc-card');expect(cards).to_have_count(4)
                boxes=cards.evaluate_all('rows=>rows.map(row=>{const b=row.getBoundingClientRect();return [b.x,b.y,b.right,b.bottom]})')
                assert all(abs(b[0]-boxes[0][0])<1 for b in boxes),boxes
                assert all(a[3]<=b[1]+1 for a,b in zip(boxes,boxes[1:])),boxes
                expect(page.locator('[aria-label="관제 현황 집계"] dd')).to_have_text(['4 / 4대','126 / 128대','1대','1대','1대','1대'])
                cards.first.get_by_text('최근 24시간 연결 이력',exact=True).press('Enter')
                expect(cards.first.get_by_role('cell',name='끊김 확인')).to_be_visible()
                page.evaluate('() => window.awqmRefreshOverview()')
                expect(cards.first.get_by_role('cell',name='끊김 확인')).to_be_visible()
                hang=cards.filter(has=page.locator("strong",has_text="TEST-AP-01"))
                rf=cards.filter(has=page.locator("strong",has_text="TEST-AP-02"))
                case_id=HangStore(store,readonly=True).list_incidents(ap_key="test:02:00:00:00:00:01")[0]["incident_id"]
                def requested(path):
                    return lambda r: r.url.endswith("/api/desktop/analysis") and urlsplit(r.request.post_data_json["source"]).path==path
                with page.expect_response(requested("/api/hang/detail")) as received:
                    hang.get_by_role("button",name="Hang 근거 보기").press("Enter")
                assert parse_qs(urlsplit(received.value.request.post_data_json["source"]).query)=={"id":[case_id]}
                expect(page.locator("#detailBody").get_by_role("region",name="AP 상태 요약")).to_be_visible()
                expect(page.locator("#detailBody")).to_contain_text("TEST-AP-01")
                page.locator("#close").click()
                expected=view.token("obs-ap\0test:02:00:00:00:00:02")
                with page.expect_response(requested("/api/observations/ap")) as received:
                    rf.get_by_role("button",name="AP 요약 보기").click()
                qs=parse_qs(urlsplit(received.value.request.post_data_json["source"]).query)
                assert qs["id"]==[expected] and qs["controller"]==["WLC-1"] and qs["summary"]==["1"]
                expect(page.locator("#detailBody").get_by_text("TEST-AP-02 · AP 요약",exact=True)).to_be_visible()
                expect(page.locator("#detailBody").get_by_role("button")).to_have_count(0)
                page.locator("#close").click()
                page.close()
                narrow=browser.new_page(viewport={'width':360,'height':800});narrow.clock.install(time=datetime.fromtimestamp(at+1))
                narrow.goto(url+'#settings='+key);narrow.locator('#noc-mode').click();narrow.evaluate('() => window.awqmRefreshOverview()')
                show_source_evidence(narrow)
                expect(narrow.locator('.operator-noc-card')).to_have_count(4)
                assert narrow.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            assert not devices.monitor.requests
    print('Four representative AP rows, responsive width, persistent connection history PASS')

if __name__=='__main__':main()
