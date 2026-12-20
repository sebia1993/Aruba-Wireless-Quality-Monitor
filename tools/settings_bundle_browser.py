"""Test browser-only notes and stale theme protection on the real AWQM settings view."""
import json
import os
import re
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


NOTE = "합성 전송 금지 메모 길동"
REF = "a" * 32
WLC_REF = "b" * 32
PIN_REF = "c" * 64
PIN_PROOF = "d" * 64
ALIAS_PROOF = "e" * 64
ALIASES = {f"{n:064x}":f"시험 별칭 {n:02d}" for n in range(11)}


def main():
    with TemporaryDirectory() as path, server(path) as (url, token, devices), sync_playwright() as playwright:
        with playwright.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page = browser.new_page(color_scheme="dark")
            writes=[]
            held=[]
            proof=[]
            pin_posts=[]
            alias_posts=[]
            observed_wlcs=[{"slot":"WLC-1","ref":WLC_REF}]
            page.on("request",lambda req:writes.append((req.url,req.post_data or "")))
            def intercept_proof(route):
                value=route.request.post_data_json
                source=value.get("source","")
                if source=="/api/settings/ap-pin-backup":
                    intercept_pins(route,value.get("fields"))
                elif source=="/api/settings/ap-alias-backup":
                    intercept_aliases(route,value.get("fields"))
                elif source.startswith("/api/settings/note-identities?kind="):
                    proof.append(value)
                    kind=source.rsplit("=",1)[1]
                    if kind=="wlc-pins":
                        route.fulfill(json={"kind":kind,"bindings":observed_wlcs})
                    else:
                        route.fulfill(json={"kind":kind,"refs":[REF] if kind=="ap" else []})
                else:
                    route.continue_()
            page.route("**/api/desktop/analysis",intercept_proof)
            def intercept_pins(route,values):
                if values is None:
                    route.fulfill(json={"version":1,"apPins":[PIN_REF]})
                    return
                assert json.loads(values["selection"])=={"version":1,"apPins":[PIN_REF]}
                pin_posts.append(values)
                if "revision" in values:
                    assert values["revision"]==PIN_PROOF
                    route.fulfill(json={"changed":1,"unavailable":0})
                else:
                    route.fulfill(json={"additions":1,"unavailable":0,"revision":PIN_PROOF})
            def intercept_aliases(route,values):
                if values is None:
                    route.fulfill(json={"version":1,"aliases":ALIASES})
                    return
                before=json.loads(values["selection"])
                assert before=={"version":1,"aliases":dict(list(ALIASES.items())[:10])}
                alias_posts.append(values)
                if "revision" in values:
                    assert values["revision"]==ALIAS_PROOF and values["mode"]=="merge"
                    route.fulfill(json={"changed":9,"unavailable":1})
                else:
                    route.fulfill(json={"changes":9,"unavailable":1,"revision":ALIAS_PROOF})
            page.goto(url+"#settings="+token)
            page.locator('#nav [data-view="settings"]').click()
            page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
            page.locator('[data-settings-tab="data"]').click()
            panel=page.locator("#operator-unified-settings-bundle")
            expect(panel).to_be_visible()
            mode=panel.get_by_label("복원 방식 ")
            mode.select_option("replace")
            toggle=page.locator("#theme-toggle")
            for _ in range(3):
                if "시스템" in toggle.inner_text():
                    break
                toggle.click()
            expect(toggle).to_contain_text("시스템")
            raw=page.evaluate('''({ref,note}) => AwqmPortableBackup.encodeBundle({
              display:{settings:{display:{theme:"dark"}}},
              notes:{ap:{version:1,kind:"ap",notes:{[ref]:note}}},
              policy:{sections:{rf_policy:{version:1,util_watch:55}}}
            },{createdAt:1700000000,appVersion:"1.0.44"})''',{"ref":REF,"note":NOTE})
            panel.locator('input[type=file]').set_input_files({"name":"synthetic-settings.json","mimeType":"application/json","buffer":raw.encode()})
            preview=panel.get_by_role("button",name="선택한 설정 미리보기")
            apply=panel.get_by_role("button",name="미리 본 설정 복원")
            expect(panel.get_by_role("checkbox",name=re.compile("장비 메모"))).not_to_be_checked()
            panel.get_by_role("checkbox",name=re.compile("장비 메모")).check()
            preview.click()
            expect(apply).to_be_enabled()
            def hold_policy(route):held.append(route)
            page.route("**/api/v15/backup/policy-apply",hold_policy)
            with page.expect_request("**/api/v15/backup/policy-apply"):
                apply.click()
            page.locator("#theme-toggle").click()
            page.locator("#theme-toggle").click()
            expect(page.locator("html")).to_have_attribute("data-theme","light")
            assert len(held)==1
            payload=json.loads(held[0].request.post_data)
            assert set(payload["sections"])=={"rf_policy"}, payload
            held[0].fulfill(response=held[0].fetch())
            expect(panel.get_by_role("status")).to_contain_text("화면 설정: 최신 선택 유지")
            expect(panel.get_by_role("status")).to_contain_text("이 브라우저에 메모 1개 저장")
            assert page.evaluate('([k,v]) => Object.keys(localStorage).filter(key=>key.startsWith("awqm_ap_notes_v1-")).some(key=>JSON.parse(localStorage.getItem(key))[k]===v)',[REF,NOTE])
            assert proof and not any(NOTE in (uri+body) or REF in body for uri,body in writes)
            page.unroute("**/api/v15/backup/policy-apply",hold_policy)
            page.reload()
            expect(page.locator("html")).to_have_attribute("data-theme","light")
            assert page.evaluate('([k,v]) => Object.keys(localStorage).filter(key=>key.startsWith("awqm_ap_notes_v1-")).some(key=>JSON.parse(localStorage.getItem(key))[k]===v)',[REF,NOTE])
            # An unselected display or note must remain unchanged on a new import.
            if not panel.is_visible():
                page.locator('#nav [data-view="settings"]').click()
                page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
                page.locator('[data-settings-tab="data"]').click()
            panel.locator('input[type=file]').set_input_files({"name":"second.json","mimeType":"application/json",
                "buffer":raw.replace(NOTE,"선택하지 않은 새 메모").encode()})
            panel.get_by_role("checkbox",name=re.compile("화면 설정")).uncheck()
            expect(panel.get_by_role("checkbox",name=re.compile("장비 메모"))).not_to_be_checked()
            preview.click()
            expect(apply).to_be_enabled()
            apply.click()
            expect(panel.get_by_role("status")).to_contain_text("운영 정책 확인 완료")
            expect(page.locator("html")).to_have_attribute("data-theme","light")
            assert page.evaluate('([k,v]) => Object.keys(localStorage).filter(key=>key.startsWith("awqm_ap_notes_v1-")).some(key=>JSON.parse(localStorage.getItem(key))[k]===v)',[REF,NOTE])
            assert not any(NOTE in (uri+body) or REF in body for uri,body in writes)
            # The product's emitted bundle includes local notes only when explicitly selected.
            download=panel.get_by_role("button",name="통합 백업 다운로드")
            with page.expect_download() as generated:
                download.click()
            assert generated.value.suggested_filename=="AWQM-settings-bundle.json"
            first_export=json.loads(generated.value.path().read_bytes())
            assert "notes" not in first_export["sections"] and first_export["excluded"]["notes"]=="excluded"
            panel.get_by_role("checkbox",name=re.compile("브라우저 메모도 포함")).check()
            with page.expect_download() as generated:
                download.click()
            second_export=json.loads(generated.value.path().read_bytes())
            assert second_export["sections"]["notes"]["payload"]["ap"]["notes"][REF]==NOTE
            assert not any(NOTE in uri+body or REF in body for uri,body in writes)
            assert first_export["sections"]["apPins"]["payload"]["apPins"]==[PIN_REF]
            pins=page.evaluate("""([ref,wlc])=>AwqmPortableBackup.encodeBundle({
                 apPins:{version:1,apPins:[ref]},wlcPins:{version:1,wlcPins:[wlc]}
            },{createdAt:1700000000,appVersion:"1.0.44"})""",[PIN_REF,WLC_REF])
            panel.locator("input[type=file]").set_input_files({"name":"pins.json","mimeType":"application/json","buffer":pins.encode()})
            for name in ("AP 핀","WLC 핀"):
                option=panel.get_by_role("checkbox",name=re.compile(name))
                expect(option).not_to_be_checked()
                option.check()
            preview.click()
            expect(panel.get_by_role("status")).to_contain_text("현재 화면 WLC 핀 추가 1건")
            observed_wlcs[:]=[]
            apply.click()
            expect(panel.get_by_role("status")).to_contain_text("AP 핀 1개 추가")
            expect(panel.get_by_role("status")).to_contain_text("WLC 핀: 미적용")
            observed_wlcs[:]=[{"slot":"WLC-1","ref":WLC_REF}]
            panel.get_by_role("checkbox",name=re.compile("AP 핀")).uncheck()
            preview.click()
            apply.click()
            expect(panel.get_by_role("status")).to_contain_text("현재 화면에만 WLC 핀 1개 추가")
            assert len(pin_posts)==2
            assert page.evaluate("ref=>!Object.values(localStorage).some(v=>v.includes(ref))",WLC_REF)
            assert not any(NOTE in uri+body or REF in body for uri,body in writes)
            assert first_export["sections"]["aliases"]["payload"]["aliases"]==ALIASES
            alias_json=page.evaluate("""aliases=>AwqmPortableBackup.encodeBundle({
                aliases:{version:1,aliases}
            },{createdAt:1700000000,appVersion:"1.0.44"})""",ALIASES)
            panel.locator("input[type=file]").set_input_files({"name":"aliases.json","mimeType":"application/json","buffer":alias_json.encode()})
            panel.get_by_role("checkbox",name=re.compile("AP 위치 별칭")).check()
            for name in ALIASES.values():
                panel.get_by_role("checkbox",name=name,exact=True).check()
            preview.click()
            expect(panel.get_by_role("status")).to_contain_text("최대 10개까지")
            expect(apply).not_to_be_enabled()
            assert not alias_posts
            panel.get_by_role("checkbox",name="시험 별칭 10",exact=True).uncheck()
            preview.click()
            expect(panel.get_by_role("status")).to_contain_text("AP 별칭 변경 9건 · 미확인 1건")
            panel.get_by_label("복원 방식 ").select_option("merge")
            expect(apply).not_to_be_enabled()
            preview.click()
            expect(apply).to_be_enabled()
            apply.click()
            expect(panel.get_by_role("status")).to_contain_text("AP 별칭 9개 적용")
            assert len(alias_posts)==3
            assert not devices.monitor.requests
            print("Unified settings: exact policy projection; checkbox isolation; latest theme wins; selected notes persist locally; no device calls")


if __name__=="__main__":
    main()
