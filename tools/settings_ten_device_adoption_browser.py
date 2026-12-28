"""S04: actual registration, role and collector handoff in a synthetic ten-device browser fixture.

Each TEST-NET-1 address is tried once during registration. A fresh collection
connection is allowed only after explicit selection in the overview.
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
from tools.settings_first_registration_review_browser import review_ten_devices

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


def scenario(*,refused,early=False):
    assert not early or refused
    expected_attempts=list(HOSTS[:-1] if early else HOSTS)
    first_issue='로그인 거부' if early else '유형 확인 필요'
    second_issue='아직 연결을 확인하지 않음' if early else '로그인 거부' if refused else '응답 없음'
    suffix="-held" if early else "-blocked" if refused else ""
    evidence=Path(os.environ["AWQM_SETTINGS_EVIDENCE"]) if os.environ.get("AWQM_SETTINGS_EVIDENCE") else None
    if evidence:
        evidence.mkdir(parents=True,exist_ok=True)
    def capture(page,name):
        if evidence: page.screenshot(path=str(evidence/(name+suffix+".png")))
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
            if host==HOSTS[-2 if early else -1]:
                if refused:raise paramiko.AuthenticationException("synthetic rejection")
                raise TimeoutError("synthetic timeout")
            with _pin_store._database() as db:
                db.execute('INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)',(host,PINS[host]))
            shells[host]=Shell(host)
            return shells[host]
        collected={}
        selection=(HOSTS[0],HOSTS[2],HOSTS[7])
        def connect(profile,password,*,stopped):
            host=profile.host
            assert not refused and host in selection and host not in collected
            assert profile.fingerprint==PINS[host] and password==PASSWORD
            assert shells[host].close_count==1
            collected[host]=Shell(host)
            return collected[host]
        def factory(profiles):
            gate=RoleGate(root/'controller-roles.sqlite3',trusted_keys=profiles.trusted_role_keys,
                          probe=load_field_role_probe(root),allow_passive_unmapped=True,allow_tofu=True)
            return DeviceMonitor(session_factory=connect,role_gate=gate,role_policy=profiles.device_role)
        with (server(root,monitor_factory=factory) as (base,token,devices),
              pw.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser,
              patch('awqm.registration_preview.open_session',side_effect=open_fixture)):
            page=browser.new_page(viewport={'width':1366,'height':768});page.goto(base+'#settings='+token);verify(page)
            expect(page.locator('#wizard-next')).to_be_in_viewport(ratio=.99)
            capture(page,'first-connection')
            page.locator('#hosts').fill(',\t'.join(HOSTS))
            expect(page.locator('#wizard-next')).to_be_in_viewport(ratio=.99)
            page.locator('#wizard-next').click()
            page.locator('#username').fill(USER);page.locator('#password').fill(PASSWORD)
            review_ten_devices(page)
            expect(page.locator('#wizard-start')).to_have_text('10대 목록에 저장')
            capture(page,'registration-preview')
            assert not devices.profiles.list() and attempts==expected_attempts
            if early:
                assert HOSTS[-2] not in shells and HOSTS[-1] not in attempts
            else:
                assert shells[HOSTS[-2]].close_count==1
            assert all(shells[h].close_count==0 for h in HOSTS[:8])
            page.locator('#wizard-start').click()
            expect(page.locator('#notice')).to_contain_text('장비 10대를 등록했습니다')
            expect(page.locator('#test-summary')).to_contain_text('연결 확인 완료 8대 · 확인 필요 2대 · 수집 중 0대',timeout=15000)
            rows=page.locator('#test-results tr[data-id]');expect(rows).to_have_count(10)
            expect(rows.first).to_contain_text(first_issue)
            expect(rows.nth(1)).to_contain_text(second_issue)
            profiles=devices.profiles.list();assert len(profiles)==10
            assert not collected and all(shell.close_count==1 for shell in shells.values())
            assert all(not devices.monitor.state(p.id)['running'] for p in profiles)
            receipt=page.locator("#registration-complete")
            expect(page.locator("#registration-counts")).to_contain_text("연결 확인 완료 8대")
            expect(page.locator("#registration-counts")).to_contain_text(f"수집 시작 가능 {0 if refused else 8}대")
            expect(page.locator("#registration-breakdown")).to_contain_text("연결 확인 8대")
            account=page.locator("#registration-account")
            capture(page,'ten-device-completed')
            if refused:
                denied=8 if early else 9
                expect(receipt).to_contain_text("로그인 거부 1대")
                if early:
                    expect(receipt).to_contain_text("미시도 1대")
                expect(account).to_have_text(f"{denied+1}번 장비 계정 확인")
                # The first problem in the list may be a different device.
                page.set_viewport_size({"width":390,"height":840})
                account.click()
                expect(page.locator("#slot")).to_have_value(profiles[denied].id)
                title=page.locator("#settings-device-selected-title")
                expect(title).to_be_focused()
                expect(title).to_contain_text(HOSTS[denied])
                expect(title).to_be_in_viewport()
                capture(page,"refused-device")
                page.locator("#review-shared-account").click()
                expect(page.locator("#username")).to_be_focused()
                page.locator("#username").fill("fixture-draft")
                page.locator("#shared-account-back").click()
                expect(title).to_be_focused()
                expect(page.locator("#username")).to_have_value("fixture-draft")
                page.locator("#username").fill(USER)
                page.locator("#review-individual-account").click()
                expect(page.locator("#wlc-exception-slot")).to_have_value(profiles[denied].id)
                expect(page.locator("#wlc-exception-user")).to_be_focused()
                page.locator("#wlc-exception-user").fill("fixture-alternate")
                page.locator("#individual-account-back").click()
                expect(title).to_be_focused()
                expect(page.locator("#wlc-exception-user")).to_have_value("fixture-alternate")
                page.locator(".settings-device-back").click()
                expect(rows.locator(f'[data-setting-device-id="{profiles[denied].id}"].settings-device-choice')).to_be_focused()
                page.set_viewport_size({"width":1366,"height":768})
                assert attempts==expected_attempts and not collected and devices.monitor.login_blocked
                expect(page.locator("#registration-overview")).to_be_hidden()
                expect(receipt).to_contain_text("추가 로그인")
                page.locator("#registration-attention").click()
                expect(rows).to_have_count(2)
                page.locator("#settings-device-overview").click()
            else:
                expect(account).to_be_hidden()
                page.locator("#registration-overview").click()
            options=page.locator("#overview-start-options input:enabled")
            expect(options).to_have_count(0 if refused else 8)
            expect(page.locator("#overview-start-options input")).to_have_count(10)
            expect(page.locator("#overview-start-options input:checked")).to_have_count(0)
            expect(page.locator("#collection-slot")).to_be_in_viewport()
            assert not collected
            if refused:
                expect(page.locator("#overview-start-hold")).to_contain_text("추가 로그인")
                expect(page.locator("#start-selected")).to_be_disabled()
            else:
                for index in (0,2,7):
                    options.nth(index).check()
                expect(page.locator("#start-selected")).to_have_text("선택한 3대 수집 시작")
                first_target = page.locator("#overview-start-options label strong").first
                expect(first_target).to_contain_text(HOSTS[0]+" · MM")
                expect(first_target).not_to_contain_text("WLC-1")
                page.locator("#collection-slot").select_option(profiles[0].id)
                expect(page.locator("#collection-slot option:checked")).to_have_text(first_target.inner_text())
                for control in ("#pause-wlc", "#collection-focus", "#stop", "#manual-wlc-refresh"):
                    expect(page.locator(control)).to_be_hidden()
                capture(page,"ten-device-selection")
                assert not collected
                with page.expect_request(lambda req:req.url.endswith("/api/desktop/devices") and
                        req.post_data_json.get("action")=="start_selected") as start:
                    page.locator("#start-selected").click()
                assert start.value.post_data_json["ids"]==[p.id for p in profiles if p.host in selection]
                expect(page.locator("#test-summary")).to_contain_text("수집 중 3대",timeout=20000)
                for p in profiles:
                    if p.host not in selection:
                        assert not devices.monitor.state(p.id)["running"]
                        continue
                    expect(page.locator(f'#test-results tr[data-id="{p.id}"]')).to_have_attribute('data-connected','true',timeout=15000)
                    assert devices.monitor.state(p.id)['running']
                    assert devices.profiles.device_role(p)==('mm' if p.host in HOSTS[:2] else 'wlc')
                assert tuple(collected)==selection
                assert all('show hostname' in collected[h].calls for h in selection)
                assert all(collected[h].cpu_seen.wait(8) for h in selection)
                assert not any(cmd.startswith('show ap ') for cmd in collected[HOSTS[0]].calls)
            if not early: assert shells[HOSTS[-2]].calls==['show version']
            assert attempts==expected_attempts
            capture(page,'overview-targets')
            page.reload();verify(page)
            expect(page.locator('#test-summary')).to_contain_text('수집 중 0대' if refused else '수집 중 3대')
            assert attempts==expected_attempts
            page.get_by_role('tab',name='감시 및 알림').click()
            capture(page,'collection-alerts')
            page.get_by_role('tab',name='데이터 및 백업').click()
            capture(page,'data-management')
            page.close()
        assert all(shell.close_count==1 for shell in shells.values()),{h:s.close_count for h,s in shells.items()}
        assert all(shell.close_count==1 for shell in collected.values())
        # New process-equivalent Desktop server and monitor over the same
        # persisted profile; no auto-login after app/session termination.
        with server(root,monitor_factory=factory) as (base,token,devices), pw.chromium.launch(
                executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser:
            page=browser.new_page(viewport={'width':1366,'height':768})
            page.goto(base+'#settings='+token);verify(page)
            rows=page.locator('#test-results tr[data-id]')
            expect(rows).to_have_count(10)
            expect(rows.first).to_contain_text(first_issue)
            expect(rows.nth(1)).to_contain_text(second_issue)
            expect(page.locator('#slot')).to_have_value(rows.first.get_attribute('data-id'))
            detail=page.get_by_role('region',name='선택 장비 상세')
            expect(detail).to_contain_text(first_issue)
            assert tuple(p.host for p in devices.profiles.list())==HOSTS
            assert attempts==expected_attempts
            capture(page,'after-relaunch')
            page.set_viewport_size({"width":390,"height":840})
            expect(detail).to_be_hidden()
            watch_row=rows.nth(1);choice=watch_row.locator(".settings-device-choice")
            chosen=watch_row.get_attribute("data-id")
            choice.click()
            expect(detail).to_be_visible()
            expect(detail).to_contain_text(second_issue)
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
            page.set_viewport_size({"width":1366,"height":768})
            page.locator("#slot").select_option(profiles[1].id)
            page.locator("#settings-device-overview").click()
            expect(page.locator("#collection-slot")).to_have_value(profiles[1].id)
            if not refused:
                page.locator("#start-clear").click()
                page.locator(f'#overview-start-options input[value="{profiles[1].id}"]').check()
                page.locator("#start-selected").click()
                prompt=page.locator("#start-selected-credential")
                expect(prompt).to_be_visible()
                page.locator("#selected-password").fill(PASSWORD)
                page.keyboard.press("Escape")
                expect(prompt).to_be_hidden()
                expect(page.locator("#selected-password")).to_have_value("")
            page.locator("#open-device-account").click()
            expect(page.locator("#wlc-exception-panel summary")).to_be_focused()
            expect(page.locator("#slot")).to_have_value(profiles[1].id)
            expect(page.locator("#wlc-exception-slot")).to_have_value(profiles[1].id)
            assert attempts==expected_attempts
            assert not any(devices.monitor.state(p.id)["running"] for p in profiles)
            page.close()
        print("S04: 10 registered, 8 verified, 2 held. Explicit starts:",len(collected),"protected:",refused)

def main():
    scenario(refused=True,early=True)
    scenario(refused=True)
    scenario(refused=False)

if __name__=='__main__':main()
