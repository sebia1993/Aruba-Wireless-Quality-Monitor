"""Verify old AP/WLC note files restore only in the current browser."""
import json
import os
import re
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.settings_bundle_service_browser import settings


def main():
    authorized = {"ap": ["a" * 32], "wlc": ["b" * 32]}
    ref_missing = "c" * 32
    with TemporaryDirectory() as path, server(path) as (url, token, devices), sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page = browser.new_page()
            bodies = []
            page.on("request", lambda r: bodies.append(r.post_data or ""))
            def proof(route):
                src = route.request.post_data_json.get("source", "")
                prefix = "/api/settings/note-identities?kind="
                kind = src.removeprefix(prefix)
                if src.startswith(prefix) and kind in authorized:
                    route.fulfill(json={"kind":kind,"refs":authorized[kind]})
                else:
                    route.continue_()
            page.route("**/api/desktop/analysis", proof)
            page.goto(url + "#settings=" + token)
            panel = settings(page)
            status = panel.get_by_role("status")
            picker = panel.get_by_label("통합 설정 파일")
            group = panel.get_by_role("checkbox", name=re.compile("장비 메모"))
            preview = panel.get_by_role("button", name="선택한 설정 미리보기")
            apply = panel.get_by_role("button", name="미리 본 설정 복원")

            def select(doc):
                picker.set_input_files({"name":"legacy-note.json","mimeType":"application/json",
                                        "buffer":json.dumps(doc,ensure_ascii=False).encode()})

            for kind in ("ap","wlc"):
                message = "합성 " + kind.upper() + " 메모"
                ref = authorized[kind][0]
                item = {"version":1,"kind":kind,"notes":{ref:message,ref_missing:"범위 밖 합성 메모"}}
                select(dict(item, secret="blocked"))
                expect(status).to_contain_text("지원되는 통합 설정 파일이 아닙니다")
                select(item)
                expect(status).to_contain_text("구버전 장비 메모")
                expect(group).not_to_be_checked()
                expect(apply).to_be_disabled()
                group.check()
                preview.click()
                expect(status).to_contain_text(kind.upper() + " 메모 1건 · 미확인 1건")
                get_note = '''([kind,ref])=>Object.entries(localStorage).filter(([k])=>k.startsWith("awqm_"+kind+"_notes_v1-")).some(([,v])=>Object.hasOwn(JSON.parse(v),ref))'''
                assert not page.evaluate(get_note,[kind,ref])
                authorized[kind].clear()
                apply.click()
                expect(status).to_contain_text("메모: 범위 변경으로 미적용")
                assert not page.evaluate(get_note,[kind,ref])
                authorized[kind].append(ref)
                preview.click()
                apply.click()
                expect(status).to_contain_text("이 브라우저에 메모 1개 저장")
                assert page.evaluate(get_note,[kind,ref])
                assert not page.evaluate(get_note,[kind,ref_missing])
                assert not any(message in b or ref in b or ref_missing in b for b in bodies)
            assert not devices.monitor.requests
    print("Legacy AP/WLC notes: no selection or writes by default, scope rechecked, local only")


if __name__ == "__main__":
    main()
