"""Verify old WLC pins remain nonpersistent and require fresh exact slot bindings."""
import json
import os
import re
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.settings_bundle_service_browser import settings


def main():
    first, second = "a" * 32, "b" * 32
    current = [{"slot": "WLC-1", "ref": first}, {"slot": "WLC-2", "ref": second}]
    with TemporaryDirectory() as path, server(path) as (url, token, devices), sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page = browser.new_page()
            writes = []
            page.on("request", lambda req: writes.append(req) if req.method == "POST" else None)
            def bindings(route):
                source = route.request.post_data_json.get("source", "")
                if source == "/api/settings/note-identities?kind=wlc-pins":
                    route.fulfill(json={"kind":"wlc-pins","bindings":current})
                else:
                    route.continue_()
            page.route("**/api/desktop/analysis", bindings)
            page.goto(url + "#settings=" + token)
            panel = settings(page)
            status = panel.get_by_role("status")
            choose = panel.get_by_label("통합 설정 파일")
            select = panel.get_by_role("checkbox", name=re.compile("WLC 핀"))
            preview = panel.get_by_role("button", name="선택한 설정 미리보기")
            apply = panel.get_by_role("button", name="미리 본 설정 복원")

            def load(raw):
                choose.set_input_files({"name":"legacy-wlc.json","mimeType":"application/json","buffer":raw})

            def file(ref):
                return json.dumps(dict(version=1, wlcPins=[ref])).encode()

            raw = file(first)
            load(raw + b" " * (4097 - len(raw)))
            expect(status).to_contain_text("지원되는 통합 설정 파일이 아닙니다")
            load(raw)
            expect(status).to_contain_text("구버전 WLC 핀")
            expect(select).not_to_be_checked()
            expect(apply).to_be_disabled()
            select.check()
            preview.click()
            expect(status).to_contain_text("현재 화면 WLC 핀 추가 1건")
            current[:] = [{"slot": "WLC-2", "ref": second}]
            apply.click()
            expect(status).to_contain_text("WLC 핀: 미적용")
            current.insert(0, {"slot": "WLC-1", "ref": first})
            preview.click()
            expect(status).to_contain_text("현재 화면 WLC 핀 추가 1건")
            apply.click()
            expect(status).to_contain_text("현재 화면에만 WLC 핀 1개 추가")
            load(file(second))
            expect(select).not_to_be_checked()
            select.check()
            preview.click()
            expect(status).to_contain_text("현재 화면 WLC 핀 추가 1건")
            apply.click()
            expect(status).to_contain_text("현재 화면에만 WLC 핀 1개 추가")
            load(raw)
            select.check()
            preview.click()
            expect(status).to_contain_text("현재 화면 WLC 핀 추가 0건")
            expect(apply).to_be_disabled()
            assert page.evaluate("refs=>!Object.values(localStorage).some(v=>refs.some(r=>v.includes(r)))",[first,second])
            assert not any(req.url.endswith("/api/desktop/analysis") and
                           req.post_data_json.get("source","").endswith("backup") for req in writes)
            assert not devices.monitor.requests
    print("Legacy WLC pins: explicit restore, binding stale guard, existing pin retained, no persisted/device writes")


if __name__ == "__main__":
    main()
