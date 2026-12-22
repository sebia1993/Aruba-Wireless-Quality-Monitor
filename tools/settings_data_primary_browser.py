"""Data management keeps its backup tools closed and one visible import entry."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw,server(Path(tmp)) as (url,token,devices),pw.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as b:
        page=b.new_page(viewport={'width':1366,'height':768});page.goto(url+'#settings='+token)
        page.locator('#nav [data-view=settings]').click()
        page.get_by_role('tab',name='데이터 관리').click()
        panel=page.locator('#operator-unified-settings-bundle');expect(panel).to_be_hidden()
        expect(page.locator('#v15-unified-backup-panel')).to_be_hidden()
        entry=page.locator('#content [data-open-offline-analysis]');expect(entry).to_have_count(1);expect(entry).to_be_visible()
        backup=page.locator('#settings-backup-primary');backup.locator(':scope > summary').press('Enter')
        expect(panel).to_be_visible();expect(page.locator('#v15-unified-backup-panel')).to_be_visible()
        backup.locator(':scope > summary').press('Enter');expect(panel).to_be_hidden();expect(entry).to_be_visible()
        assert not devices.monitor.requests
    print('Data backup disclosure keyboard operation and one direct import entry PASS')

if __name__=='__main__':main()
