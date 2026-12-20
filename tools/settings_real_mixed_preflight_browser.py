"""Combined N-T01 browser test: real DeviceMonitor, entirely synthetic shells."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import ACTIVE, CPU, RADIO, DeviceMonitor, _initial
from tools.desktop_http_fixture import server
from tools.fixtures.fixture_session import FixtureSession


def main():
    shells = {}
    gate = Event()

    class SyntheticShell(FixtureSession):
        def __init__(self, index):
            super().__init__(index)
            self.calls = []
            if index == 4:
                self.responses[ACTIVE] = "% Permission denied"
            if index == 5:
                self.responses[CPU] = "user 65%, system 15%, idle 20%"
        def run(self, name, **kwargs):
            self.calls.append(name)
            if self.index == 3 and name == CPU:
                if not gate.wait(7):
                    raise TimeoutError("Synthetic probe not released")
            return super().run(name, **kwargs)

    def connect(profile, password, *, stopped):
        index = int(profile.host.rsplit(".",1)[1])
        assert profile.host == f"192.0.2.{index}" and 3 <= index <= 6
        assert password == "fixture-only"
        shell = SyntheticShell(index)
        shells.setdefault(index, []).append(shell)
        return shell

    def factory(profiles):
        return DeviceMonitor(session_factory=connect, role_policy=profiles.device_role)

    with TemporaryDirectory() as root, sync_playwright() as pw, server(
            Path(root), monitor_factory=factory) as (url,key,devices), pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        profiles, monitor = devices.profiles, devices.monitor
        profiles.configure_shared("fixture","fixture-only",False,[f"192.0.2.{i}" for i in range(1,7)])
        running, paused, normal, denied, protected, mobility = profiles.list()
        profiles.set_collection_paused(paused, True)
        profiles.set_device_role(mobility,"mm")
        with monitor._lock:
            monitor._states[running.id] = {**_initial(), "profile":running, "running":True}
        page = browser.new_page()
        page.goto(url+"#settings="+key)
        page.locator('#nav [data-view="settings"]').click()
        page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
        page.locator('[data-settings-tab="devices"]').click()
        start = page.locator("#preflight")
        post = []
        page.on("request", lambda req: post.append(json.loads(req.post_data or "{}"))
                if req.method=="POST" and req.url.endswith("/api/desktop/devices") else None)
        try:
            with page.expect_response(lambda rsp: rsp.url.endswith("/api/desktop/devices")
                                      and rsp.request.method=="POST") as reply:
                start.click()
            assert reply.value.json()["check_scope"] == {"scheduled":4,"paused":1,"running":1}
            expect(page.locator("#saved-check-scope")).to_contain_text("수집 중 1대 · 일시정지 1대")
            expect(start).to_be_disabled()
            start.evaluate("(button)=>button.click()")
        finally:
            gate.set()
        expect(start).to_be_enabled(timeout=12000)
        for profile in (normal,denied,protected,mobility):
            expect(page.locator(f'#test-results tr[data-id="{profile.id}"]')).to_have_attribute("data-test-status","success")
            assert not monitor.state(profile.id)["running"]
        expected = {
            normal.id:("parsed","parsed","parsed"),
            denied.id:("parsed","parsed","permission_denied"),
            protected.id:("parsed","cpu_protection","cpu_protection"),
            mobility.id:("parsed","not_run","not_run"),
        }
        for slot, statuses in expected.items():
            observed = monitor.state(slot)["preflight"]
            assert tuple(observed[k] for k in ("cpu","radio","active"))==statuses, observed
        for profile, expected_label in (
            (normal, "활성 AP 조회 · 조회 성공"), (denied, "활성 AP 조회 · 조회 권한 부족"),
            (protected, "활성 AP 조회 · CPU 보호로 미실행"), (mobility, "CPU 조회 · 조회 성공"),
        ):
            page.locator("#slot").select_option(profile.id)
            expect(page.locator("#wlc-connection-stages")).to_contain_text(expected_label)
        assert [req for req in post if req.get("action") != "read"] == [{"action":"preflight_all"}], post
        names = {i: rows[0].calls for i,rows in shells.items() if len(rows)==1 and rows[0].closed}
        assert names == {3:["show hostname",CPU,RADIO,ACTIVE], 4:["show hostname",CPU,RADIO,ACTIVE],
                         5:["show hostname",CPU], 6:["show hostname",CPU]}, names
        assert not (profiles.root/"data"/"core.db").exists()
    print("N-T01 mixed Browser: four synthetic connections, exactly one preflight, distinct WLC and MM results, skips and CPU gate")


if __name__=="__main__":
    main()
