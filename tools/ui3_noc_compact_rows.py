"""Show four representative APs as scannable rows, preserving the history action."""
import os
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from playwright.sync_api import expect,sync_playwright
from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.ui3_noc_pager import publish_exact_demo_case


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp);at=int(time())-10
        with Store(root/'data',mode='diagnostic') as store,server(root/'desktop') as (url,key,devices),pw.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser:
            devices.profiles.configure_shared('fixture','fixture-only',False,['192.0.2.1'])
            view=DiagnosticView(store,lambda:at);publish_exact_demo_case(view,at)
            with patch.object(devices.operations.diagnostics,'view',return_value=view):
                page=browser.new_page(viewport={'width':1366,'height':768});page.clock.install(time=datetime.fromtimestamp(at+1));page.goto(url+'#settings='+key)
                page.locator('#noc-mode').click();page.evaluate('() => window.awqmRefreshOverview()')
                cards=page.locator('.operator-noc-card');expect(cards).to_have_count(4)
                boxes=cards.evaluate_all('rows=>rows.map(row=>{const b=row.getBoundingClientRect();return [b.x,b.y,b.right,b.bottom]})')
                assert all(abs(b[0]-boxes[0][0])<1 for b in boxes),boxes
                assert all(a[3]<=b[1]+1 for a,b in zip(boxes,boxes[1:])),boxes
                expect(page.locator('.operator-noc-counts dd')).to_have_text(['4 / 4대','126 / 128대','1대','1대','1대','1대'])
                cards.first.get_by_text('최근 24시간 연결 이력',exact=True).press('Enter')
                expect(cards.first.get_by_role('cell',name='끊김 확인')).to_be_visible()
                page.evaluate('() => window.awqmRefreshOverview()')
                expect(cards.first.get_by_role('cell',name='끊김 확인')).to_be_visible()
                page.close()
                narrow=browser.new_page(viewport={'width':360,'height':800});narrow.clock.install(time=datetime.fromtimestamp(at+1))
                narrow.goto(url+'#settings='+key);narrow.locator('#noc-mode').click();narrow.evaluate('() => window.awqmRefreshOverview()')
                expect(narrow.locator('.operator-noc-card')).to_have_count(4)
                assert narrow.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            assert not devices.monitor.requests
    print('Four representative AP rows, responsive width, persistent connection history PASS')

if __name__=='__main__':main()
