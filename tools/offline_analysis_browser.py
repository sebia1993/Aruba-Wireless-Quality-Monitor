"""Verify the actual Desktop-only offline browser mode using synthetic records."""
import os
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from awqm.offline_analysis_package import RAW_RADIO_UNIT, encode_package
from tools.browser_device_validation import server
from tools.ui3_routes import open_data_management


def package(name, password=None):
    at = "2026-01-01T00:00:00+09:00"
    end = "2026-01-02T00:00:00+09:00"
    manifest = dict(created_at=end, requested_start=at, requested_end=end, actual_start=at,
                    actual_end=end, cutoff=end, app_version="1.0.44", timezone="Asia/Seoul",
                    policy_source="fixture", group_source="fixture",
                    items={"wlc":{"status":"measured","unit":"device"},
                           "client_totals":{"status":"measured","unit":"count"},
                           "ap_availability":{"status":"measured","unit":"device"},
                           "radio":{"status":"not_collected","unit":"radio"}})
    return encode_package(manifest, {"wlc":[{"at":at,"wlc_id":"fixture-1","name":name}],
                                    "ap_availability":[
                                        {"at":"2026-01-01T00:05:00+09:00","wlc_id":"fixture-1",
                                         "ap_id":"ap-1","name":"동명 AP","state":"up"},
                                        {"at":"2026-01-01T01:05:00+09:00","wlc_id":"fixture-2",
                                         "ap_id":"ap-2","name":"동명 AP","state":"down"}],
                                    "client_totals":[]}, encrypt=password is not None,password=password)


def select(dialog, data):
    dialog.locator("input[type=file]").set_input_files(
        {"name":"fixture.awqmdata","mimeType":"application/octet-stream","buffer":data})


def logical_sqlite_state(path):
    """Hash committed schema/rows; checkpointing WAL into the DB is not a write."""
    digest = hashlib.sha256()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        for pragma in ("application_id", "user_version"):
            digest.update(f"{pragma}={conn.execute(f'PRAGMA {pragma}').fetchone()[0]}\n".encode())
        for line in conn.iterdump():
            digest.update(line.encode("utf-8") + b"\n")
    return digest.digest()


def device_state(devices):
    """Compare the whole fixture's registered profiles, collector and committed DBs."""
    profiles = devices.profiles.list()
    root = devices.profiles.root
    disk = {
        path.relative_to(root): logical_sqlite_state(path)
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix in (".db", ".sqlite", ".sqlite3")
    }
    return profiles, tuple(devices.monitor.requests), disk


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, server(Path(tmp)/"desktop") as (url, token, devices):
        with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page=browser.new_page()
            page.set_default_timeout(7000)
            devices.dispatch({"action":"configure","username":"fixture","password":"fixture-only",
                              "remember":False,"hosts":["192.0.2.1"]})
            # Initial shell navigation records an unrelated release notice
            # asynchronously (including a real SQLite write). Synchronize on
            # its response before arming the offline no-write assertion.
            with page.expect_response(lambda response:
                    response.url == url+"api/desktop/devices"
                    and response.request.method == "POST"
                    and response.request.post_data_json.get("action") == "dashboard_release_notice") as boot:
                page.goto(url+"#settings="+token)
            assert boot.value.status == 200
            initial=open_data_management(page)
            before=device_state(devices)
            assert len(before[0]) == 1 and before[2], "I03 requires an existing live profile database"
            initial.click()
            dialog=page.get_by_role("dialog",name="오프라인 분석 모드")
            expect(dialog).to_be_visible()
            opener=dialog.get_by_role("button",name="선택한 파일 열기")
            chooser=dialog.get_by_label("다른 데이터 열기")
            with page.expect_file_chooser() as event:
                chooser.click()
            event.value.set_files([])
            expect(chooser).to_be_focused()
            page.keyboard.press("Escape")
            expect(dialog).not_to_be_visible()
            expect(initial).to_be_focused()
            initial.click()
            expect(dialog).to_be_visible()
            select(dialog,package("첫 번째", "시험"))
            opener.click()
            expect(dialog.get_by_role("status")).to_contain_text("파일 암호")
            dialog.get_by_label("파일 암호").fill("잘못된 암호")
            opener.click()
            expect(dialog.get_by_role("status")).to_contain_text("암호가 맞지 않거나")
            dialog.get_by_label("파일 암호").fill("시험")
            opener.click()
            expect(dialog.get_by_role("cell",name="첫 번째")).to_be_visible()
            expect(dialog.get_by_label("파일 암호")).to_have_value("")
            dialog.get_by_label("파일 항목").select_option("radio")
            expect(dialog.get_by_text("수집하지 않은 항목")).to_be_visible()
            dialog.get_by_label("파일 항목").select_option("client_totals")
            expect(dialog.get_by_text("측정 자료 0건")).to_be_visible()
            dialog.get_by_label("파일 항목").select_option("ap_availability")
            expect(dialog.get_by_role("cell",name="동명 AP",exact=True)).to_have_count(2)
            dialog.get_by_label("AP",exact=True).select_option("ap-2")
            dialog.get_by_role("button",name="검색",exact=True).click()
            expect(dialog.get_by_role("cell",name="ap-2",exact=True)).to_be_visible()
            expect(dialog.get_by_role("cell",name="ap-1",exact=True)).to_have_count(0)
            dialog.get_by_label("AP",exact=True).select_option("")
            dialog.get_by_label("조회 시간대").select_option("+00:00")
            dialog.get_by_label("시작 시각 (포함)").fill("2025-12-31T15:05")
            dialog.get_by_label("종료 시각 (제외)").fill("2025-12-31T16:05")
            dialog.get_by_role("button",name="검색",exact=True).click()
            expect(dialog.get_by_role("cell",name="ap-1",exact=True)).to_be_visible()
            expect(dialog.get_by_role("cell",name="ap-2",exact=True)).to_have_count(0)
            warnings=[]
            def confirm(modal):
                warnings.append(modal.message)
                modal.accept()
            page.on("dialog",confirm)
            with page.expect_download() as event:
                dialog.get_by_role("button",name="오프라인 HTML 저장").click()
            download=event.value
            html=download.path().read_text(encoding="utf-8")
            assert download.suggested_filename=="AWQM-offline-analysis.html"
            assert "2025-12-31T15:05+00:00" in html and "ap-1" in html and "ap-2" not in html
            with page.expect_download() as event:
                dialog.get_by_role("button",name="오프라인 XLSX 저장").click()
            with ZipFile(event.value.path()) as book:
                xml=book.read("xl/worksheets/sheet2.xml")
                assert b"ap-1" in xml and b"ap-2" not in xml and b"<f>" not in xml
            assert len(warnings)==2 and all("암호화가 적용되지 않습니다" in note for note in warnings)
            page.remove_listener("dialog",confirm)
            dialog.get_by_label("종료 시각 (제외)").fill("2025-12-31T14:00")
            dialog.get_by_role("button",name="검색",exact=True).click()
            expect(dialog.get_by_role("status")).to_contain_text("시작 시각보다 뒤")
            dialog.get_by_label("시작 시각 (포함)").fill("")
            dialog.get_by_label("종료 시각 (제외)").fill("")
            dialog.get_by_label("파일 항목").select_option("wlc")
            expect(dialog.get_by_role("cell",name="첫 번째")).to_be_visible()
            settings_blob=page.evaluate("""()=>AwqmPortableBackup.encodeBundle(
                {display:{settings:{display:{theme:"dark"}}}},{createdAt:1,appVersion:"1.0.45"})""").encode()
            requests=[]
            def collect(request):
                if "/api/desktop/offline-analysis/open" in request.url:
                    requests.append(request.url)
            page.on("request",collect)
            dialog.locator("input[type=file]").set_input_files({
                "name":"wrong-but-renamed.awqmdata","mimeType":"application/octet-stream","buffer":settings_blob})
            opener.click()
            expect(dialog.get_by_role("status")).to_contain_text("통합 설정 백업·복원")
            expect(dialog.get_by_role("cell",name="첫 번째")).to_be_visible()
            assert not requests
            page.remove_listener("request",collect)
            select(dialog,b"not a package")
            opener.click()
            expect(dialog.get_by_role("status")).to_contain_text("파일 형식과 크기")
            expect(dialog.get_by_role("cell",name="첫 번째")).to_be_visible()
            select(dialog,package("두 번째"))
            opener.click()
            expect(dialog.get_by_role("cell",name="두 번째")).to_be_visible()
            expect(dialog.get_by_role("cell",name="첫 번째")).to_have_count(0)
            page.keyboard.press("Escape")
            expect(dialog).not_to_be_visible()
            expect(initial).to_be_focused()

            settings=open_data_management(page)
            restore=page.locator("#operator-unified-settings-bundle")
            presets=page.locator("#settings-tabs")
            data_tab=presets.get_by_role("tab",name="데이터 및 백업")
            data_tab.focus()
            data_tab.press("Home")
            expect(presets.get_by_role("tab",name="장비 및 계정")).to_be_focused()
            expect(presets.get_by_role("tab",name="장비 및 계정")).to_have_attribute("aria-selected","true")
            page.keyboard.press("ArrowRight")
            expect(presets.get_by_role("tab",name="수집 주기")).to_be_focused()
            expect(presets.get_by_role("tab",name="수집 주기")).to_have_attribute("aria-selected","true")
            page.keyboard.press("End")
            expect(presets.get_by_role("tab",name="화면 표시")).to_be_focused()
            page.keyboard.press("ArrowLeft")
            expect(data_tab).to_be_focused()
            expect(data_tab).to_have_attribute("aria-selected","true")
            from tools.ui3_routes import expand_settings_backup
            expand_settings_backup(page)
            storage_before=page.evaluate("JSON.stringify({...localStorage,...sessionStorage})")
            restore.locator("input[type=file]").set_input_files({
                "name":"wrong-but-renamed.json","mimeType":"application/json","buffer":package("합성")})
            expect(restore.get_by_role("status")).to_contain_text("수집 데이터 불러오기")
            expect(restore.get_by_role("button",name="선택한 설정 미리보기")).to_be_disabled()
            expect(restore.get_by_role("button",name="미리 본 설정 복원")).to_be_disabled()
            assert page.evaluate("JSON.stringify({...localStorage,...sessionStorage})")==storage_before
            settings.click()
            expect(dialog).to_be_visible()
            expect(dialog.get_by_role("cell",name="두 번째")).to_have_count(0)
            dialog.get_by_role("button",name="분석 종료").click()
            expect(settings).to_be_focused()
            expect(page.locator('[data-settings-tab="data"]')).to_have_attribute("aria-selected","true")
            settings.click()
            start="2026-01-01T00:00:00+09:00"
            end="2026-01-01T03:00:00+09:00"
            manifest=dict(created_at=end,requested_start=start,requested_end=end,actual_start=start,
                          actual_end="2026-01-01T01:00:00+09:00",cutoff=end,app_version="1.0.45",
                          timezone="UTC",policy_source="unknown",group_source="unknown",
                          items={"radio":{"status":"partial_raw","unit":RAW_RADIO_UNIT}})
            point=dict(wlc_id="wlc-fixture",ap_id="ap-fixture",radio="radio-fixture",band="5GHz",channel=44)
            select(dialog,encode_package(manifest,{"radio":[dict(point,at=start,utilization=0),
                dict(point,at="2026-01-01T01:00:00+09:00",utilization=20)]},password="전후 시험"))
            dialog.get_by_label("파일 암호").fill("전후 시험")
            opener.click()
            dialog.get_by_text("Radio 사용률 전후 비교",exact=True).click()
            dialog.get_by_label("비교할 Radio·채널").select_option("0")
            for side,st,en in (("전","00:00","01:00"),("후","01:00","02:00")):
                dialog.get_by_label(side+" 기간 시작").fill("2026-01-01T"+st)
                dialog.get_by_label(side+" 기간 종료").fill("2026-01-01T"+en)
            compare=dialog.get_by_role("button",name="전후 비교",exact=True)
            compare.click()
            expect(dialog.get_by_text("평균 변화 (후−전): 20 %p")).to_be_visible()
            chart=dialog.get_by_role("img",name="파일 원시 사용률 평균 비교: 전 0%, 후 20%")
            expect(chart).to_be_visible()
            expect(chart.locator('[data-comparison-mark="전"]')).to_have_attribute("cy","145")
            expect(chart.locator('[data-comparison-mark="후"]')).to_have_attribute("cy","120")
            expect(dialog.get_by_text("실시간 값이나 장애 원인 판단이 아니며",exact=False)).to_be_visible()
            html_button=dialog.get_by_role("button",name="전후 비교 HTML 저장")
            xlsx_button=dialog.get_by_role("button",name="전후 비교 XLSX 저장")
            warnings.clear()
            page.on("dialog",confirm)
            with page.expect_download() as event:
                html_button.click()
            output=event.value
            assert output.suggested_filename=="AWQM-offline-comparison.html"
            html=output.path().read_text(encoding="utf-8")
            assert "2025-12-31T15:00:00+00:00" in html and "2025-12-31T17:00:00+00:00" in html
            assert "radio-fixture" in html and "전후 시험" not in html
            assert "<script" not in html and "후−전 평균 %p" in html
            with page.expect_download() as event:
                xlsx_button.click()
            output=event.value
            assert output.suggested_filename=="AWQM-offline-comparison.xlsx"
            with ZipFile(output.path()) as book:
                assert not any("externalLink" in name or "vbaProject" in name for name in book.namelist())
                rows=book.read("xl/worksheets/sheet2.xml")
                assert b"2025-12-31T15:00:00+00:00" in rows and b"<f>" not in rows
            assert len(warnings)==2 and all("암호화가 적용되지 않습니다" in warning for warning in warnings)
            page.evaluate("""() => {
              const fetchOriginal=window.fetch;
              window.fetch=(...args)=>fetchOriginal(...args).then(response=>{
                if(!String(args[0]).endsWith('/compare-export'))return response;
                return new Promise(resolve=>{window.releaseCompareExport=()=>resolve(response);});
              });
              window.restoreCompareFetch=()=>{window.fetch=fetchOriginal;};
            }""")
            late_downloads=[]
            def record_download(download):
                late_downloads.append(download)
            page.on("download",record_download)
            with page.expect_response(lambda r:r.url.endswith("/compare-export")):
                html_button.click()
            page.wait_for_function("typeof window.releaseCompareExport==='function'")
            dialog.get_by_label("후 기간 시작").fill("2026-01-01T02:00")
            expect(html_button).to_be_disabled()
            expect(chart).not_to_be_visible()
            page.evaluate("window.releaseCompareExport();window.restoreCompareFetch();")
            page.remove_listener("dialog",confirm)

            dialog.get_by_label("후 기간 시작").fill("2026-01-01T02:00")
            dialog.get_by_label("후 기간 종료").fill("2026-01-01T03:00")
            compare.click()
            expect(dialog.get_by_text("비교 불가 (유효값 없음)",exact=False)).to_be_visible()
            gap=dialog.get_by_role("img",name="파일 원시 사용률 평균 비교: 전 0%, 후 유효 기록 없음")
            expect(gap).to_be_visible()
            expect(gap.locator('[data-comparison-mark="후"]')).to_have_count(0)
            expect(gap.locator('[data-comparison-mark="전"]')).to_have_count(1)
            assert not late_downloads
            page.remove_listener("download",record_download)
            dialog.get_by_label("후 기간 시작").fill("2026-01-01T00:30")
            dialog.get_by_label("후 기간 종료").fill("2026-01-01T01:30")
            compare.click()
            expect(dialog.get_by_text("서로 겹치지 않는 같은 길이",exact=False)).to_be_visible()
            select(dialog,package("두 번째"))
            opener.click()
            expect(compare).not_to_be_visible()
            dialog.get_by_role("button",name="분석 종료").click()
            after = device_state(devices)
            assert after[0] == before[0], "I03 changed registered fixture profiles"
            assert after[1] == before[1], "I03 changed fixture collector requests"
            if after[2] != before[2]:
                # Known fixture basenames only; do not emit paths, hashes or data.
                expected_names = {"devices.sqlite3", "core.db"}
                changes = sorted((path.name if path.name in expected_names else path.suffix,
                                  "created" if path not in before[2] else
                                  "removed" if path not in after[2] else "modified")
                                 for path in before[2].keys() | after[2].keys()
                                 if before[2].get(path) != after[2].get(path))
                raise AssertionError(f"I03 changed fixture live database files: {changes}")
            assert not devices.monitor.requests
            assert page.evaluate("Object.values({ ...localStorage,...sessionStorage }).every(v=>!/(시험|두 번째)/.test(v))")
    print("Desktop offline: initial/settings entry, Korean encrypted open, missing vs measured zero, failed replacement, date/offset/duplicate-name ID filtering, XLSX/HTML downloads, equal-window raw comparison, wrong-file guidance/no writes, keyboard tabs, safe exit; zero monitor requests")


if __name__=="__main__":
    main()
