"""S07 browser path for one rejected new device, using synthetic probes only."""
from concurrent.futures import Future
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import DeviceMonitor,_initial
from tools.desktop_http_fixture import server
from tools.ui3_settings_three_tabs import verify

PIN="SHA256:"+"A"*43
HOSTS=("192.0.2.71","192.0.2.72")


def exercise():
    probes=[]; starts=[]

    def never(*args,**kwargs):
        raise AssertionError("No network or actual collection in this fixture")

    def review(profiles,host,*args,**kwargs):
        assert host==HOSTS[0]
        with profiles._database() as db:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)",(host,PIN))
        return "auth_failed",None

    def check(watch,profile,password,*,isolated_account):
        assert isolated_account and profile.host==HOSTS[0] and profile.username=="fixture-alt"
        probes.append(profile.host)
        future=Future()
        if password!="fixture-valid":
            future.set_result("auth_failed")
        else:
            with watch._lock:
                watch._states[profile.id]={**_initial(profile),"profile":profile,
                    "registration_authenticated":True,"registration_fingerprint":PIN,
                    "role_check":{"reason":"verified","observed":"wlc"}}
            future.set_result("success")
        return future

    def start(watch,profile,password,*,isolated_account):
        starts.append(profile.host)
        assert isolated_account and profile.host==HOSTS[0] and profile.username=="fixture-alt"
        assert password=="fixture-valid"
        future=Future(); future.set_result("failed")
        return future

    with (TemporaryDirectory() as root,sync_playwright() as pw,
          server(Path(root),monitor_factory=lambda _:DeviceMonitor(session_factory=never)) as (base,token,devices),
          pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser,
          patch("awqm.device_web.inspect_unregistered_connection",side_effect=review),
          patch.object(DeviceMonitor,"inspect_registration",check),
          patch.object(DeviceMonitor,"start",start)):
        page=browser.new_page(viewport={"width":960,"height":1000})
        page.goto(base+"#settings="+token)
        verify(page)
        page.locator("#hosts").fill("\n".join(HOSTS))
        page.locator("#wizard-next").click()
        page.locator("#username").fill("fixture-shared")
        page.locator("#password").fill("fixture-common")
        page.get_by_role("button",name="연결 한 번 확인",exact=True).click()
        expect(page.locator("#wizard-start")).to_have_text("2대 목록에 저장")
        page.locator("#wizard-start").click()
        expect(page.locator("#notice")).to_contain_text("장비 2대를 등록했습니다")
        focus=page.locator("#wlc-exception-slot")
        panel=page.locator("#wlc-exception-panel")
        panel.locator(":scope > summary").click()
        selected, untouched=devices.profiles.list()
        focus.select_option(untouched.id)
        expect(panel.locator("#wlc-exception-apply")).to_be_disabled()
        devices.profiles.set_collection_paused(untouched,True)
        focus.select_option(selected.id)
        expect(panel.locator("#wlc-exception-apply")).to_be_enabled()
        status=panel.locator("#wlc-exception-scope")
        panel.locator("#wlc-exception-user").fill("fixture-alt")
        panel.locator("#wlc-exception-password").fill("fixture-wrong")
        panel.locator("#wlc-exception-apply").click()
        expect(status).to_contain_text("인증 실패 · 기존 설정 유지")
        expect(panel.locator("#wlc-exception-password")).to_have_value("")
        assert devices.profiles.exception_metadata()=={}
        panel.locator("#wlc-exception-password").fill("fixture-valid")
        panel.locator("#wlc-exception-apply").click()
        expect(status).to_contain_text("인증 성공 · 현황에서 정기 수집 시작 가능")
        assert devices.profiles.account_override(selected)[0].username=="fixture-alt"
        expect(panel.locator("#wlc-exception-revert")).to_be_enabled()
        panel.locator("#wlc-exception-revert").click()
        expect(status).to_contain_text("공통 계정")
        expect(panel.locator("#wlc-exception-revert")).to_be_disabled()
        assert devices.profiles.account_override(selected) is None
        assert devices.profiles.account_override(untouched) is None
        assert devices.profiles.paused_hosts()=={untouched.host}
        assert probes==[selected.host,selected.host]
        assert not starts and not devices.monitor.state(selected.id)["running"]
        print("S07 Desktop browser: isolated refusal, same-target apply and revert, unrelated pause preserved; zero real connections")


if __name__=="__main__":
    exercise()
