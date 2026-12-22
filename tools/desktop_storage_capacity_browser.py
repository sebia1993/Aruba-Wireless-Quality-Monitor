"""Loopback and Chromium verification of separate capacity and actual-state labels."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.operations_capacity import Capacity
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

        capacity = Capacity(collection, backup_root=backup, usage=usage)
        with server(root / "desktop") as (url, key, devices):
            ops = devices.operations
            state = {"storage_error": "disk_protection", "writer_active":True,
                     "resume_state":"checking_storage"}
            with (patch.object(ops, "capacity", capacity),
                  patch.object(ops.diagnostics, "status", side_effect=lambda: dict(state)),
                  pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
                page = browser.new_page()
                page.goto(url + "#settings=" + key)
                data(page)
                storage = page.locator("#desktop-storage")
                expect(storage).to_contain_text("수집 볼륨")
                expect(storage).to_contain_text("백업 볼륨")
                expect(storage).to_contain_text("용량 보호 기준 도달")
                expect(storage).to_contain_text("보호 중지 유지 · 저장소 복구 확인 대기")
                state.update(storage_error=None, resume_state=None)
                page.reload()
                data(page)
                expect(storage).to_contain_text("저장소 열림")
                expect(storage).to_contain_text("용량 보호 기준 도달")
                expect(storage).not_to_contain_text("저장소 복구 확인 대기")
                assert not devices.monitor.requests
    print("desktop storage capacity: actual Chromium/loopback, independent volumes and owned recovery state")


if __name__ == "__main__":
    main()
