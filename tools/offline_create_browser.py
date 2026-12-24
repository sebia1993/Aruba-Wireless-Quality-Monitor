"""Run a synthetic Desktop Radio → encrypted file → offline read Chromium roundtrip."""
from dataclasses import replace
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.offline_analysis_package import decode_package
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.ui3_routes import open_data_management


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, server(Path(tmp)/"desktop") as (url, key, devices):
        devices.profiles.configure_shared("fixture","fixture-login-not-used",False,["192.0.2.1"])
        stamp=int(time.time())-10
        physical="fixture:02:00:00:00:00:29"
        point=Radio(physical+":0",physical,"synthetic AP","WLC-1","5GHz",44,
                    stamp,20,2,-90,0,source="aos8-cli-unvalidated",epoch="fixture")
        with Store(Path(tmp)/"data",mode="diagnostic") as store:
            others=[
                replace(point,radio_id=f"fixture:02:00:00:00:00:{n}:0",
                        ap_id=f"fixture:02:00:00:00:00:{n}",ap_name=f"synthetic AP {n}",
                        utilization=n,clients=None if n==30 else 9)
                for n in (30,31)
            ]
            store.save_batch([point,*others])
            view=DiagnosticView(store,time.time)
            view.publish({},current=[(p.radio_id,stamp) for p in [point,*others]])
            devices.operations.diagnostics._view=view
            token=view.token(point.radio_id)
            with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
                page=browser.new_page(timezone_id="America/Los_Angeles")
                page.set_default_timeout(7000)
                page.goto(url+"#settings="+key+"&detail=radio%2F"+token)
                page.get_by_role("button",name="이 Radio 분석 파일 만들기").click()
                dialog=page.get_by_role("dialog",name="수집 데이터 내보내기")
                expect(dialog).to_be_visible()
                save=dialog.get_by_role("button",name="암호화 파일 저장")
                preview=dialog.get_by_role("button",name="자료 범위 미리보기")
                expect(save).not_to_be_enabled()
                presets=dialog.get_by_label("내보내기 기간 선택")
                begin=dialog.get_by_label("내보내기 시작 시각")
                until=dialog.get_by_label("내보내기 종료 시각")
                expect(presets).to_have_value("recent24h")
                expect(presets.locator('option[value="recent30d"]')).to_be_disabled()
                expect(presets.locator('option[value="all"]')).to_be_disabled()
                def as_epoch(wall):
                    return int(datetime.fromisoformat(wall+"+09:00").timestamp())
                assert as_epoch(until.input_value())-as_epoch(begin.input_value())==86400
                assert abs(as_epoch(until.input_value())-time.time())<15
                original=begin.input_value()
                begin.fill("2026-01-01T00:00")
                preview.click()
                expect(dialog.get_by_role("status")).to_contain_text("7일 이내")
                expect(presets).to_have_value("custom")
                begin.fill(original)
                with page.expect_response(lambda r:r.url.endswith("/offline-observations/preview")) as custom:
                    preview.click()
                assert custom.value.status==200
                assert json.loads(custom.value.request.post_data)["start"]==as_epoch(original)
                expect(save).to_be_enabled()
                presets.select_option("recent7d")
                expect(save).not_to_be_enabled()
                start,end=map(as_epoch,(begin.input_value(),until.input_value()))
                assert end-start==7*86400
                with page.expect_response(lambda r:r.url.endswith("/offline-observations/preview")) as issued:
                    preview.click()
                assert issued.value.status==200
                assert "password" not in issued.value.request.post_data
                seconds=json.loads(issued.value.request.post_data)
                assert (seconds["start"],seconds["end"])==(start,end)
                expected_bytes=issued.value.json()["package_bytes"]
                expect(dialog.get_by_role("status")).to_contain_text("미리보기 완료")
                scope=dialog.get_by_role("region",name="확인된 자료 범위")
                expect(scope).to_contain_text("Radio: 1건")
                expect(scope).to_contain_text("포함 WLC 1대 · 고유 AP 1대")
                expect(scope).to_contain_text("요청 기간 (KST)")
                expect(scope).to_contain_text("고정된 UTC 요청 기간:")
                page.clock.set_fixed_time(datetime.now(timezone.utc)+timedelta(seconds=2))
                assert as_epoch(until.input_value())==end
                expect(scope).to_contain_text("저장 기록만으로는 미수집·미측정·보관 만료를 구분할 수 없습니다.")
                expect(scope).to_contain_text(f"예상 파일 크기: {expected_bytes:,} 바이트")
                save.click()
                expect(dialog.get_by_role("status")).to_contain_text("암호를 입력")
                password=dialog.get_by_label("새 분석 파일 암호")
                password.fill("합성 분석 암호")
                with page.expect_download() as event:
                    save.click()
                downloaded=event.value
                expect(password).to_have_value("")
                assert downloaded.suggested_filename=="AWQM-observations.awqmdata"
                file=downloaded.path()
                assert file.stat().st_size==expected_bytes
                parsed=decode_package(file.read_bytes(),password="합성 분석 암호")
                assert parsed["manifest"]["masked"]
                assert int(datetime.fromisoformat(parsed["manifest"]["requested_start"]).timestamp())==start
                assert int(datetime.fromisoformat(parsed["manifest"]["requested_end"]).timestamp())==end
                assert [row["utilization"] for row in parsed["sections"]["radio"]]==[20]
                assert parsed["sections"]["client_totals"][0]["count"]==0
                assert physical not in str(parsed)
                page.clock.set_fixed_time(datetime.now(timezone.utc))
                presets.select_option("dates")
                date_start=dialog.get_by_label("내보내기 시작 날짜")
                date_end=dialog.get_by_label("내보내기 종료 날짜")
                korea=timezone(timedelta(hours=9))
                today=datetime.now(korea).date()
                first=today-timedelta(days=1)
                date_start.fill(first.isoformat())
                date_end.fill(today.isoformat())
                with page.expect_response(lambda r:r.url.endswith("/offline-observations/preview")) as date_response:
                    preview.click()
                assert date_response.value.status==200
                date_body=date_response.value.json()
                posted=json.loads(date_response.value.request.post_data)
                def midnight(date):
                    return int(datetime.fromisoformat(date.isoformat()+"T00:00:00+09:00").timestamp())
                assert (posted["start"],posted["end"])==(midnight(first),midnight(today+timedelta(days=1)))
                assert date_body["requested_end"]>date_body["cutoff"]
                expect(scope).to_contain_text("요청 종료가 미래이므로")
                expect(scope).to_contain_text("실제 자료 시각")
                password.fill("날짜 합성 암호")
                with page.expect_download() as clamped_download:
                    save.click()
                clamped=decode_package(clamped_download.value.path().read_bytes(),password="날짜 합성 암호")
                for field in ("requested_start","requested_end","cutoff","actual_start","actual_end"):
                    assert clamped["manifest"][field]==date_body[field]
                assert clamped["manifest"]["actual_end"]<clamped["manifest"]["cutoff"]
                assert clamped["sections"]["client_totals"][0]["count"]==0
                date_start.fill((today+timedelta(days=1)).isoformat())
                date_end.fill((today+timedelta(days=1)).isoformat())
                with page.expect_response(lambda r:r.url.endswith("/offline-observations/preview")) as rejected_future:
                    preview.click()
                assert rejected_future.value.status==400
                expect(save).not_to_be_enabled()
                presets.select_option("recent7d")
                begin=dialog.get_by_label("내보내기 시작 시각")
                preview.click()
                expect(save).to_be_enabled()
                password.fill("합성 분석 암호")
                attempted_downloads=[]
                def remember_download(download):
                    attempted_downloads.append(download)
                page.on("download",remember_download)
                route_pattern="**/api/desktop/offline-observations"
                def wrong_size(route):
                    route.fulfill(status=200,content_type="application/octet-stream",body=b"truncated")
                page.route(route_pattern,wrong_size)
                save.click()
                expect(dialog.get_by_role("status")).to_contain_text("파일 크기와 달라 다운로드를 중단")
                assert not attempted_downloads
                expect(password).to_have_value("")
                page.unroute(route_pattern,wrong_size)
                page.remove_listener("download",remember_download)
                # Hold delivery of a real successful save at the browser boundary.
                # Closing the dialog must abort before publishing it as a download.
                original_bytes=file.read_bytes()
                preview.click()
                expect(save).to_be_enabled()
                password.fill("취소할 합성 암호")
                cancelled_downloads=[]
                def track_cancelled_download(download):
                    cancelled_downloads.append(download)
                page.on("download",track_cancelled_download)
                page.evaluate("""() => {
                    const original=window.fetch.bind(window);
                    window.__offlineCancelObserved=false;
                    window.fetch=(resource, options) => {
                        if(String(resource).endsWith("/api/desktop/offline-observations"))
                            options.signal.addEventListener("abort",()=>window.__offlineCancelObserved=true,
                                {once:true});
                        return original(resource,options);
                    };
                }""")
                held=[]
                def cancel_before_delivery(route):
                    result=route.fetch()
                    held.append((result.status,result.body()))
                    dialog.get_by_role("button",name="닫기").click()
                    # Chromium has already aborted the fetch. Do not deliver bytes
                    # into the canceled request; they came from the real server.
                    route.abort()
                page.route(route_pattern,cancel_before_delivery,times=1)
                save.click()
                expect(dialog).to_have_count(0)
                assert page.evaluate("window.__offlineCancelObserved")
                assert len(held)==1 and held[0][0]==200
                assert decode_package(held[0][1],password="취소할 합성 암호")["sections"]["radio"]
                assert not cancelled_downloads and file.read_bytes()==original_bytes
                page.remove_listener("download",track_cancelled_download)

                page.get_by_role("button",name="이 Radio 분석 파일 만들기").click()
                expect(password).to_have_value("")
                expect(save).not_to_be_enabled()
                preview.click()
                expect(save).to_be_enabled()
                password.fill("재시도 합성 암호")
                with page.expect_download() as retried:
                    save.click()
                assert decode_package(retried.value.path().read_bytes(),password="재시도 합성 암호")["sections"]["radio"]
                assert file.read_bytes()==original_bytes
                dialog.get_by_role("button",name="닫기").click()
                pending_script=[]
                page.route("**/diagnostic.js",lambda route:pending_script.append(route),times=1)
                with page.expect_request("**/diagnostic.js"):
                    page.goto(url+"#settings="+key+"&view=overview",wait_until="commit")
                page.wait_for_function("""()=>!document.body.classList.contains('detail-page') &&
                    !document.body.dataset.screen && !!document.querySelector('#nav [data-view=settings]')""")
                assert len(pending_script)==1
                # A fragment-only goto can complete before the detail-return
                # reload has executed its deferred application script. The
                # new document must not advertise an actionable bare nav.
                try:
                    expect(page.locator('#nav [data-view=settings]')).to_be_disabled(timeout=1000)
                    expect(page.locator('#nav')).to_have_attribute("aria-busy","true",timeout=1000)
                finally:
                    pending_script.pop().continue_()
                open_data_management(page).click()
                expect(page.locator('#nav')).not_to_have_attribute("aria-busy","true")
                opened=page.get_by_role("dialog",name="오프라인 분석 모드")
                opened.locator("input[type=file]").set_input_files(file)
                opened.get_by_label("파일 암호").fill("합성 분석 암호")
                opened.get_by_role("button",name="선택한 파일 열기").click()
                opened.get_by_label("파일 항목").select_option("radio")
                expect(opened.get_by_role("cell",name="20",exact=True)).to_be_visible()
                opened.get_by_role("button",name="분석 종료").click()
                page.locator('#nav [data-view="overview"]').click()
                search=page.locator("#global-query")
                search.fill("synthetic")
                search.press("Enter")
                for ap in ("synthetic AP","synthetic AP 30","synthetic AP 31"):
                    page.get_by_role("button",name=ap+" 5GHz 상세 보기",exact=True).click()
                    add=page.locator("#detailBody").get_by_role("button",name="내보내기 대상에 추가")
                    add.click()
                    expect(page.locator("#detailBody").get_by_role("button",name="내보내기 선택에서 빼기")).to_be_visible()
                    page.locator("#detail #close").click()
                open_data_management(page)
                page.get_by_role("button",name="수집 데이터 내보내기").click()
                expect(dialog.get_by_text("3개 선택",exact=False)).to_be_visible()
                dialog.get_by_role("button",name="synthetic AP 31",exact=False).click()
                expect(dialog.get_by_text("2개 선택",exact=False)).to_be_visible()
                preview.click()
                expect(save).to_be_enabled()
                expect(scope).to_contain_text("포함 WLC 1대 · 고유 AP 2대")
                slot=devices.profiles.list()[0]
                devices.profiles.set_device_role(slot,"mm")
                password.fill("합성 분석 암호")
                with page.expect_response(lambda r:r.url.endswith("/api/desktop/offline-observations")) as rejected:
                    save.click()
                assert rejected.value.status==403
                expect(password).to_have_value("")
                expect(dialog.get_by_role("status")).to_contain_text("다시 확인할 수 없는")
                devices.profiles.set_device_role(slot,"wlc")
                expect(save).not_to_be_enabled()
                preview.click()
                expect(save).to_be_enabled()
                password.fill("합성 분석 암호")
                with page.expect_download() as event:
                    save.click()
                multi=event.value.path()
                parsed=decode_package(multi.read_bytes(),password="합성 분석 암호")
                assert sorted(row["utilization"] for row in parsed["sections"]["radio"])==[20,30]
                dialog.get_by_role("button",name="닫기").click()
                page.locator("#content [data-open-offline-analysis]").click()
                opened.locator("input[type=file]").set_input_files(multi)
                opened.get_by_label("파일 암호").fill("합성 분석 암호")
                opened.get_by_role("button",name="선택한 파일 열기").click()
                opened.get_by_label("파일 항목").select_option("radio")
                expect(opened.get_by_role("cell",name="30",exact=True)).to_be_visible()
                expect(opened.get_by_role("cell",name="31",exact=True)).to_have_count(0)
                opened.get_by_label("파일 항목").select_option("hourly_quality")
                expect(opened.get_by_text("추가 관측 건수가 아니며",exact=False)).to_be_visible()
                expect(opened.get_by_role("cell",name="30",exact=True)).not_to_have_count(0)
                opened.get_by_label("파일 항목").select_option("hourly_client_peaks")
                expect(opened.get_by_text("장비나 시간 사이의 합계가 아닙니다.",exact=False)).to_be_visible()
                expect(opened.get_by_text("0은 실제 관측값이고, —는 저장된 유효값이 없다는 뜻입니다.",exact=False)).to_be_visible()
                expect(opened.get_by_text("저장 기록만으로는 미수집·미측정·보관 만료를 구분할 수 없습니다.",exact=False)).to_be_visible()
                peaks=parsed["sections"]["hourly_client_peaks"]
                assert sorted((r["observed"],r["valid"],r["peak"] is None) for r in peaks)==[(1,0,True),(1,1,False)]
                for peak in peaks:
                    row=opened.get_by_role("row").filter(has=page.get_by_role("cell",name=peak["radio"],exact=True))
                    expect(row.get_by_role("cell").last).to_have_text("—" if peak["peak"] is None else "0")
                # A narrowed sub-window must not inherit a peak that might have
                # occurred after its upper boundary.
                opened.get_by_label("조회 시간대").select_option("+00:00")
                window_mid=datetime.fromisoformat(peaks[0]["window_end"])-timedelta(seconds=1)
                opened.get_by_label("종료 시각 (제외)").fill(window_mid.strftime("%Y-%m-%dT%H:%M"))
                opened.get_by_role("button",name="검색",exact=True).click()
                expect(opened.get_by_text("조회 기간에 완전히 포함된 피크 기록이 없습니다.")).to_be_visible()

                assert page.evaluate(
                    "secrets=>secrets.every(secret=>!JSON.stringify({...localStorage,...sessionStorage}).includes(secret))",
                    ["합성 분석 암호",token],
                )
                opened.get_by_role("button",name="분석 종료").click()
                page.get_by_role("button",name="수집 데이터 내보내기").click()
                expect(dialog.get_by_text("2개 선택",exact=False)).to_be_visible()
                for ap in ("synthetic AP ·","synthetic AP 30"):
                    dialog.get_by_role("button",name=ap,exact=False).click()
                expect(dialog.get_by_text("0개 선택",exact=False)).to_be_visible()
                preview.click()
                expect(dialog.get_by_role("status")).to_contain_text("대상을 추가")
                dialog.get_by_role("button",name="닫기").click()
                assert not devices.monitor.requests
    print("Desktop Chromium offline creation roundtrip passed")


if __name__=="__main__":
    main()
