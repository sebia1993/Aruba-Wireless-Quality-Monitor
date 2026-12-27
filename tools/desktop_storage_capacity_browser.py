"""Loopback and Chromium verification of separate capacity and actual-state labels."""
import os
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
            capacity.stop_policy=ops.diagnostics.storage_threshold.current
            state = {"storage_error": "disk_protection", "writer_active":True,
                     "resume_state":"checking_storage"}
            with (patch.object(ops, "capacity", capacity),
                  patch.object(ops.diagnostics, "_storage_status", side_effect=lambda *_: dict(state)),
                  pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
                page = browser.new_page()
                page.goto(url + "#settings=" + key)
                data(page)
                storage = page.locator("#desktop-storage")
                expect(storage).to_contain_text("수집 볼륨")
                expect(storage).to_contain_text("백업 볼륨")
                expect(storage).to_contain_text("용량 보호 기준 도달")
                expect(storage).to_contain_text("보호 중지 유지 · 저장소 복구 확인 대기")
                expect(storage).to_contain_text("수집 보호 중지 예상")
                expect(storage).to_contain_text("약 7일 후 · 2026-12-29")
                expect(storage).to_contain_text("디스크 소진 예상")
                expect(storage).to_contain_text("약 12일 후 · 2027-01-03")
                expect(storage).to_contain_text("합성 기준 Radio 이력 크기")
                policy=page.locator("#desktop-storage-threshold")
                expect(policy.get_by_role("status")).to_contain_text("5% 이하")
                policy.get_by_label("수집 보호 비율").select_option("7")
                page.once("dialog",lambda dialog:dialog.dismiss())
                policy.get_by_role("button",name="중지 기준 저장").click()
                assert ops.diagnostics.storage_threshold.current()==5
                page.once("dialog",lambda dialog:dialog.accept())
                policy.get_by_role("button",name="중지 기준 저장").click()
                expect(policy.get_by_role("status")).to_contain_text("7% 이하")
                expect(storage).to_contain_text("약 5일 후 · 2026-12-27")
                expect(storage).to_contain_text("약 12일 후 · 2027-01-03")
                state.update(storage_error=None, resume_state=None)
                page.reload()
                data(page)
                expect(storage).to_contain_text("저장소 열림")
                expect(storage).to_contain_text("용량 보호 기준 도달")
                expect(storage).not_to_contain_text("저장소 복구 확인 대기")
                assert not devices.monitor.requests
    print("desktop storage capacity: Chromium/loopback, independent volumes, measured 7/12-day forecasts, owned recovery state")


if __name__ == "__main__":
    main()
