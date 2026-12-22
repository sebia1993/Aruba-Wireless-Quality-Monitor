"""Actual loopback Desktop review with real verified backups and no activation."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from awqm.maintenance import verified_backup
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp).resolve()
        usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
        with Store(root/"data",mode="diagnostic") as store:
            for index,hour in enumerate((7,8,9)):
                backup=verified_backup(store,root/"backup"/("manual-"+str(index)*32),
                                       include_raw=index!=0,usage=usage)
                marker=backup/"manifest.json"
                manifest=json.loads(marker.read_text(encoding="utf-8"))
                manifest["created_at"]=datetime(2026,12,22,hour,tzinfo=timezone.utc).isoformat()
                marker.write_text(json.dumps(manifest),encoding="utf-8")
                if hour==9:
                    with (backup/"core.db").open("ab") as stream:
                        stream.write(b"fixture failed backup")
        read_files=lambda:{str(p.relative_to(root)):p.read_bytes() for d in ("data","backup")
                           for p in (root/d).rglob("*") if p.is_file()}
        before=read_files()
        with server(root) as (base,key,devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page=browser.new_page()
            page.goto(base+"#settings="+key)
            data(page)
            panel=page.locator("#desktop-restore-review")
            field=panel.get_by_label("희망 복원 시각 (한국 시간)")
            review=panel.get_by_role("button",name="검증된 백업 시점 확인")
            outcome=panel.get_by_role("status")
            field.fill("2026-12-22T18:30")
            review.click()
            expect(outcome).to_contain_text("요청보다 90분 이전")
            expect(outcome).to_contain_text("제한 보호본 1개 · 확인 실패 1개")
            expect(panel.get_by_role("button",name="복원 실행")).to_have_count(0)
            field.fill("2026-12-22T16:00")
            review.click()
            expect(outcome).to_contain_text("요청 시각 이전에 확인된 전체 관측 이력 백업이 없습니다.")
            assert not devices.monitor.requests
        assert read_files()==before
        assert not (root/"config/storage-locations.json").exists()
    print("desktop restore review: Chromium/loopback, KST previous verified point, protected/failure, no writes")


if __name__=="__main__":
    main()
