"""Loopback and Chromium verification of separate capacity and actual-state labels."""
import os
from contextlib import nullcontext
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.operations_capacity import Capacity
from awqm.storage_growth_ledger import StorageGrowthLedger
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        collection, backup = root / "collection fixture", root / "backup fixture"
        collection.mkdir()
        backup.mkdir()

        def usage(path):
            assert path in (collection, backup)
            free = 120_000_000_000 if path == collection else 1_000_000_000
            return SimpleNamespace(total=1_000_000_000_000, free=free)

        ledger=StorageGrowthLedger(root)
        now=datetime(2026,12,22,9,tzinfo=timezone(timedelta(hours=9)))
        for delta in range(7,-1,-1):
            assert ledger.observe(collection,0,now=(now-timedelta(days=delta)).timestamp(),owned=lambda:True,
                usage=lambda _:SimpleNamespace(total=1_000_000_000_000,free=(120+delta*10)*1_000_000_000))
        capacity = Capacity(collection, backup_root=backup, usage=usage,growth=ledger,wall_clock=now.timestamp)
        with server(root / "desktop") as (url, key, devices):
            ops = devices.operations
            devices.monitor._owner_factory = nullcontext
            legacy = ops.root / "config/storage-stop-percent"
            legacy.parent.mkdir(parents=True,exist_ok=True)
            original = b"5 " + b"a"*32 + b"\n"
            legacy.write_bytes(original)
            marker = ops.root / "config/collection-space-notice-v1"
            state = {"storage_error": "disk_protection", "writer_active":True,
                     "resume_state":"checking_storage"}
            with (patch.object(ops, "capacity", capacity),
                  patch.object(ops.diagnostics, "_storage_status", side_effect=lambda *_: dict(state)),
                  pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
                page = browser.new_context().new_page()
                page.goto(url + "#settings=" + key)
                data(page)
                storage = page.locator("#desktop-storage")
                expect(storage).to_contain_text("수집 볼륨")
                expect(storage).to_contain_text("백업 볼륨")
                expect(storage).to_contain_text("용량 보호 기준 도달")
                expect(storage).to_contain_text("보호 중지 유지 · 저장소 복구 확인 대기")
                expect(storage).to_contain_text("수집 보호 중지 예상")
                expect(storage).to_contain_text("약 11.5일 후 · 2027-01-02")
                expect(storage).to_contain_text("디스크 소진 예상")
                expect(storage).to_contain_text("약 12일 후 · 2027-01-03")
                expect(storage).to_contain_text("합성 기준 Radio 이력 크기")
                policy=page.locator("#desktop-storage-threshold")
                for text in ("20 GB 이하", "5 GB 이하", "10 GB를 초과"):
                    expect(policy).to_contain_text(text)
                expect(policy.locator("select,input,button")).to_have_count(0)
                assert not marker.exists()
                state.update(storage_error=None, resume_state=None)
                page.reload()
                data(page)
                expect(storage).to_contain_text("저장소 열림")
                expect(storage).to_contain_text("용량 보호 기준 도달")
                expect(storage).not_to_contain_text("저장소 복구 확인 대기")
                assert not marker.exists()
                hosts = ["192.0.2.1"]
                devices.profiles.configure_shared("fixture","fixture-only-password",False,hosts)
                devices.monitor.provision_existing_trust(hosts)
                page.reload()
                page.locator("#nav [data-view=overview]").click()
                title=page.locator("#collection-target-title")
                panel=page.locator("#overview-device-control")
                expect(panel).to_be_visible()
                if not panel.evaluate("node=>node.open"):
                    panel.locator("summary").first.click()
                title.scroll_into_view_if_needed()
                notice=page.locator("#collection-space-notice")
                expect(notice).to_contain_text("기존 비율 설정은 적용되지 않습니다")
                notice.scroll_into_view_if_needed()
                expect(notice).to_be_in_viewport()
                if os.environ.get("AWQM_STORAGE_PROOF"):
                    page.screenshot(path=os.environ["AWQM_STORAGE_PROOF"],animations="disabled")
                for _ in range(100):
                    if marker.exists():
                        break
                    page.wait_for_timeout(30)
                assert marker.exists() and legacy.read_bytes()==original
                # Keep the original panel open while a second tab opens the
                # same collection screen. Only the first tab may show notice.
                peer = page.context.new_page()
                try:
                    peer.goto(url + "#settings=" + key)
                    peer.locator("#nav [data-view=overview]").click()
                    peer_panel = peer.locator("#overview-device-control")
                    expect(peer_panel).to_be_visible()
                    if not peer_panel.evaluate("node=>node.open"):
                        peer_panel.locator("summary").first.click()
                    peer_title = peer.locator("#collection-target-title")
                    expect(peer_title).to_have_attribute("data-mode", "start")
                    peer_title.scroll_into_view_if_needed()
                    expect(peer_title).to_be_in_viewport()
                    peer.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                    peer.evaluate("() => navigator.locks.request('awqm-storage-notice', () => true)")
                    expect(peer.locator("#collection-space-notice")).to_have_count(0)
                    expect(notice).to_have_count(1)
                finally:
                    peer.close()
                page.bring_to_front()
                page.reload()
                expect(panel).to_be_visible()
                title.scroll_into_view_if_needed()
                expect(title).to_be_in_viewport()
                page.wait_for_timeout(250)
                expect(notice).to_have_count(0)
                assert not devices.monitor.requests
    print("desktop storage capacity: Chromium/loopback, independent volumes, measured 11.5/12-day forecasts, one migration notice across two tabs and reload, owned recovery state")


if __name__ == "__main__":
    main()
