"""S04: actual registration, role and collector handoff in a synthetic ten-device browser fixture.

Only SSH open/read is substituted. Every address is TEST-NET-1; a second
connection attempt is an assertion failure. No field equipment is contacted.
"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright
import paramiko
from unittest.mock import patch

from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.device_monitor import DeviceMonitor
from awqm.hang_roles import RoleGate, MM, MD
from awqm.hang_role_scope import literal_hash, load_field_role_probe
from tools.desktop_http_fixture import server
from tools.fixtures.fixture_session import FixtureSession
from tools.ui3_settings_three_tabs import verify

HOSTS = tuple(f'192.0.2.{n}' for n in range(11,21))
PINS = {h:'SHA256:'+chr(65+i)*42+"A" for i,h in enumerate(HOSTS)}
BANNER = 'SSH-2.0-AWQM_fixture 8.10.0.24'
USER='fixture'
PASSWORD='fixture-only'

class Shell(FixtureSession):
    def __init__(self, host):
        super().__init__(HOSTS.index(host)+1)
        self.host=host;self.host_key_fingerprint=PINS[host];self.prompt_mode='#'
        self.no_paging_status='accepted'
        self.calls=[];self.lock=Lock();self.close_count=0;self.cpu_seen=Event()
        wire=SimpleNamespace(remote_version=BANNER,is_authenticated=lambda:True,get_username=lambda:USER)
        self.transport=SimpleNamespace(client=SimpleNamespace(get_transport=lambda:wire))

    def run(self,name,target=None,**kwargs):
        with self.lock:
            self.calls.append(name)
            if name=="show cpuload":self.cpu_seen.set()
            if name=='show roleinfo':return 'fixture-role:'+('mm' if self.host in HOSTS[:2] else 'md')
            if name=='show version':return 'AOS unknown'
            if name not in self.responses:return '% Invalid input'
            return super().run(name,target,**kwargs)

    def run_response(self,name,target=None,**kwargs):
        body=self.run(name,target,**kwargs)
        return CliReply(body,ReceiveEvidence(name,source='ssh',sequence=len(self.calls),
                         received_bytes=len(body.encode()),prompt_status='matched',echo_status='matched'))

    def close(self):
        with self.lock:
            self.close_count+=1
            super().close()


def main():
    evidence=Path(os.environ["AWQM_SETTINGS_EVIDENCE"]) if os.environ.get("AWQM_SETTINGS_EVIDENCE") else None
    if evidence:
        evidence.mkdir(parents=True,exist_ok=True)
    def capture(page,name):
        if evidence: page.screenshot(path=str(evidence/(name+".png")),full_page=True)
    with TemporaryDirectory() as temp, sync_playwright() as pw:
        root=Path(temp);(root/'config').mkdir()
        (root/'config/hang-role-scope.json').write_text(json.dumps({'version':1,'nodes':[
            {'ip':h,'fingerprint':PINS[h],'approved_build':'8.10.0.24','account':USER,
             'ssh_banner':BANNER,'prompt_mode':'#',
             'roleinfo':{literal_hash('fixture-role:'+('mm' if h in HOSTS[:2] else 'md')):
                         MM if h in HOSTS[:2] else MD}}
            for h in HOSTS[:8]]}),encoding='utf-8')
        attempts=[];shells={}
        def open_fixture(profile,password,*,port,stopped,connect_timeout,_pin_store):
            host=profile.host
            assert host in HOSTS and profile.username==USER and password==PASSWORD
            assert not stopped.is_set() and port==22 and host not in attempts
            attempts.append(host)
            if host==HOSTS[-1]:raise paramiko.AuthenticationException('synthetic rejection')
            with _pin_store._database() as db:
                db.execute('INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)',(host,PINS[host]))
            shells[host]=Shell(host)
            return shells[host]
        def forbid(*args,**kwargs):raise AssertionError('second login prohibited')
        def factory(profiles):
            gate=RoleGate(root/'controller-roles.sqlite3',trusted_keys=profiles.trusted_role_keys,
                          probe=load_field_role_probe(root),allow_passive_unmapped=True,allow_tofu=True)
            return DeviceMonitor(session_factory=forbid,role_gate=gate,role_policy=profiles.device_role)
        with (server(root,monitor_factory=factory) as (base,token,devices),
              pw.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser,
              patch('awqm.registration_preview.open_session',side_effect=open_fixture)):
            page=browser.new_page(viewport={'width':1366,'height':768});page.goto(base+'#settings='+token);verify(page)
            capture(page,'first-connection')
            page.locator('#hosts').fill(',\t'.join(HOSTS));page.locator('#wizard-next').click()
            page.locator('#username').fill(USER);page.locator('#password').fill(PASSWORD)
            page.get_by_role('button',name='연결 확인',exact=True).click()
            expect(page.locator('#wizard-review-summary')).to_contain_text('연결 확인 10대 · 확인 필요 2대')
            expect(page.locator('#wizard-start')).to_have_text('10대 등록 · 확인된 8대 수집 시작')
            assert not devices.profiles.list() and attempts==list(HOSTS)
            assert shells[HOSTS[-2]].close_count==1 and all(shells[h].close_count==0 for h in HOSTS[:8])
            page.locator('#wizard-start').click()
            expect(page.locator('#notice')).to_contain_text('장비 10대를 등록했습니다')
            expect(page.locator('#test-summary')).to_contain_text('수집 중 8대 · 확인 필요 2대',timeout=15000)
            rows=page.locator('#test-results tr[data-id]');expect(rows).to_have_count(10)
            expect(rows.first).to_contain_text('유형 확인 필요')
            expect(rows.nth(1)).to_contain_text('로그인 거부')
            profiles=devices.profiles.list();assert len(profiles)==10
            for p in profiles[:8]:
                expect(page.locator(f'#test-results tr[data-id="{p.id}"]')).to_have_attribute('data-connected','true',timeout=15000)
                assert devices.monitor.state(p.id)['running']
                assert devices.profiles.device_role(p)==('mm' if p.host in HOSTS[:2] else 'wlc')
            for p in profiles[8:]:assert not devices.monitor.state(p.id)['running']
            assert attempts==list(HOSTS)
            assert all('show hostname' in shells[h].calls for h in HOSTS[:8])
            assert all(shells[h].cpu_seen.wait(8) for h in HOSTS[:8])
            assert all(not any(cmd.startswith('show ap ') for cmd in shells[h].calls) for h in HOSTS[:2])
            assert shells[HOSTS[-2]].calls==['show version']
            capture(page,'ten-device-completed')
            page.reload();verify(page)
            expect(page.locator('#test-summary')).to_contain_text('수집 중 8대 · 확인 필요 2대')
            assert attempts==list(HOSTS)
            page.get_by_role('tab',name='수집 및 알림').click()
            capture(page,'collection-alerts')
            page.get_by_role('tab',name='데이터 관리').click()
            capture(page,'data-management')
            page.close()
        assert all(shell.close_count==1 for shell in shells.values()),{h:s.close_count for h,s in shells.items()}
        # New process-equivalent Desktop server and monitor over the same
        # persisted profile; no auto-login after app/session termination.
        with server(root,monitor_factory=factory) as (base,token,devices), pw.chromium.launch(
                executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser:
            page=browser.new_page(viewport={'width':1366,'height':768})
            page.goto(base+'#settings='+token);verify(page)
            rows=page.locator('#test-results tr[data-id]')
            expect(rows).to_have_count(10)
            expect(rows.first).to_contain_text('유형 확인 필요')
            expect(rows.nth(1)).to_contain_text('로그인 거부')
            expect(page.locator('#slot')).to_have_value(rows.first.get_attribute('data-id'))
            detail=page.get_by_role('region',name='선택 장비 상세')
            expect(detail).to_contain_text('유형 확인 필요')
            assert tuple(p.host for p in devices.profiles.list())==HOSTS
            assert attempts==list(HOSTS)
            capture(page,'after-relaunch')
            page.set_viewport_size({"width":390,"height":840})
            expect(detail).to_be_hidden()
            watch_row=rows.nth(1);choice=watch_row.locator(".settings-device-choice")
            chosen=watch_row.get_attribute("data-id")
            choice.click()
            expect(detail).to_be_visible()
            expect(detail).to_contain_text("로그인 거부")
            expect(page.locator("#slot")).to_have_value(chosen)
            expect(rows.first).to_be_hidden()
            expect(detail.get_by_role("button",name="장비 목록으로",exact=True)).to_be_in_viewport()
            expect(detail.locator("#settings-device-selected-title")).to_be_in_viewport()
            capture(page,"narrow-detail")
            detail.get_by_role("button",name="장비 목록으로",exact=True).click()
            expect(detail).to_be_hidden()
            expect(choice).to_be_visible()
            expect(choice).to_be_focused()
            capture(page,"narrow-roster")
            page.close()
        print('S04 actual worker adoption: 10 registered, 8 connected, 2 held, 10 single attempts, 9 shells closed once')

if __name__=='__main__':main()
