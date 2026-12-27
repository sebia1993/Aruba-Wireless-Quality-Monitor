"""Data management keeps its backup tools closed and one visible import entry."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from tools.ui3_routes import open_settings_category


def check_restore_disclosure(page):
    from tools.ui3_routes import open_settings_backup
    open_settings_backup(page)
    backup=page.locator('#settings-backup-primary')
    panel=page.locator('#operator-backup-preview')
    expect(backup).to_have_js_property('open',True)
    panel.get_by_label('설정 백업 JSON 파일').set_input_files({
        'name':'display.json','mimeType':'application/json',
        'buffer':b'{"version":1,"settings":{"display":{"density":"roomy","font":"lg"}}}'})
    panel.get_by_label('미리보기 방식').select_option('replace')
    panel.get_by_role('button',name='이 브라우저에 적용').click()
    page.get_by_role('dialog',name='화면 설정 복원 확인').get_by_role('button',name='적용',exact=True).click()
    expect(page.locator('#notice')).to_contain_text('이 브라우저의 화면 설정을 복원했습니다.')
    print('after restore disclosure open:',backup.evaluate('(element)=>element.open'),flush=True)
    expect(backup).to_have_js_property('open',True)
    expect(panel.get_by_role('button',name='필터 프리셋만 백업 다운로드')).to_be_visible()
    open_settings_category(page,'수집 주기')
    open_settings_category(page,'데이터 및 백업')
    expect(backup).to_have_js_property('open',False)
    expect(page.locator('#content [data-open-offline-analysis]')).to_have_count(1)


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw,server(Path(tmp)) as (url,token,devices),pw.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as b:
        page=b.new_page(viewport={'width':1366,'height':768});page.goto(url+'#settings='+token)
        page.locator('#nav [data-view=settings]').click()
        open_settings_category(page,'데이터 및 백업')
        panel=page.locator('#operator-unified-settings-bundle');expect(panel).to_be_hidden()
        expect(page.locator('#v15-unified-backup-panel')).to_be_hidden()
        entry=page.locator('#content [data-open-offline-analysis]');expect(entry).to_have_count(1);expect(entry).to_be_visible()
        expect(page.locator("#settings-offline-analysis")).to_contain_text("오프라인 분석")
        backup=page.locator('#settings-backup-primary')
        observation=page.locator('#settings-observation-backup')
        expect(backup.locator(":scope > summary")).to_have_text("설정 백업 및 복원")
        expect(observation.locator(":scope > summary")).to_have_text("수집 데이터 백업 및 복원")
        expect(observation).to_have_js_property("open",False)
        expect(backup.locator("#local-manual-backup, #local-backup-schedule")).to_have_count(0)
        expect(observation.locator("#operator-unified-settings-bundle, #operator-backup-preview")).to_have_count(0)
        backup.locator(':scope > summary').press('Enter')
        expect(panel).to_be_visible();expect(page.locator('#v15-unified-backup-panel')).to_be_visible()
        backup.locator(':scope > summary').press('Enter');expect(panel).to_be_hidden();expect(entry).to_be_visible()
        observation.locator(":scope > summary").press("Enter")
        expect(observation.locator("#local-backup-schedule")).to_be_visible()
        expect(observation.locator("#local-manual-backup")).to_be_visible()
        expect(panel).to_be_hidden()
        page.set_viewport_size({"width":390,"height":840})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        observation.locator(":scope > summary").press("Enter")
        check_restore_disclosure(page)
        assert not devices.monitor.requests
    print('Data backup disclosure keyboard operation and one direct import entry PASS')

if __name__=='__main__':main()
