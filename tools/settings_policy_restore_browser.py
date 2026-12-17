"""Exercise the policy-restore panel and real local HTTP authorizers with synthetic data."""
import http.client
import json
import ssl
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import urlsplit
from threading import RLock
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.ap_area_store import APAreaStore
from awqm.policy_restore_transport import MAX_POLICY_FILE_BYTES
from awqm.diagnostic_view import DiagnosticView
from awqm.scheduler import Scheduler
from awqm.collection_policy import load_collection_policy
from awqm.portable_settings_backup import encode_device_policy_bundle
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


PATH = "/api/v15/backup/policy-"
AREA = {"physical_ap_id":"lab:001122334455","site":"시험","building":"본관",
        "floor":"3층","zone":"가","ap_name":"합성-01","source":"manual"}


def fixture():
    return encode_device_policy_bundle(areas=[AREA], exported_at=1700000000)


def mount(page):
    # Use the product panel with real wrappers and HTTP, isolated from unrelated tabs.
    page.evaluate("""() => {
      const panel=AwqmV15Panels.unifiedDataBackupPanel();
      document.body.prepend(panel);
    }""")
    return page.locator('[data-backup-category="device_policy"]').first


def apply(page, *, desktop=False):
    panel = mount(page)
    apply_button = panel.get_by_role("button", name="미리 본 내용 적용")
    with page.expect_response(lambda response: response.url.endswith(PATH+"preview") and response.request.method=="POST") as first:
        panel.locator("input[type=file]").set_input_files({"name":"synthetic.json","mimeType":"application/json","buffer":fixture()})
    assert first.value.status == 200, first.value.text()
    expect(apply_button).to_be_enabled()
    panel.get_by_role("combobox").select_option("replace")
    expect(apply_button).to_be_disabled()
    checkbox = panel.get_by_role("checkbox")
    checkbox.uncheck()
    panel.get_by_role("button", name="복원 내용 미리보기").click()
    expect(panel.get_by_role("status")).to_have_text("선택한 복원 가능 항목이 없습니다.")
    expect(apply_button).to_be_disabled()
    checkbox.check()
    panel.get_by_role("button", name="복원 내용 미리보기").click()
    expect(apply_button).to_be_enabled()
    with page.expect_response(lambda response: response.url.endswith(PATH+"apply") and response.request.method=="POST") as applied:
        apply_button.click()
    assert applied.value.status == 200, (applied.value.status, applied.value.text())
    payload = applied.value.request.header_value("x-awqm-restore") or ""
    assert "preview_token" in payload and "replace" in payload
    expect(panel.get_by_role("status")).to_have_text("복원 완료: AP 구역 배정")
    return applied.value


def check_exported_file(page, url, store, *, desktop_token=None, cert=None):
    store.remove_assignment(AREA["physical_ap_id"])
    url = url.rstrip("/")
    for n in range(2000):
        store.set_assignment(
            physical_ap_id=f"fixture:{n:012x}", site="서울 연구 캠퍼스",
            building="합성 테스트 건물 동관", floor=f"{n % 15 + 1}층",
            zone=f"장비 위치 검증 구역 {n:04d}", ap_name=f"무선 테스트 장비 {n:04d}",
            wired_mac=f"{n:012x}", source="manual",
        )
    headers = {"Content-Type":"application/json","Origin":url}
    if desktop_token is not None:
        headers["X-AWQM-Settings"] = desktop_token
        exported = page.request.post(url+"/api/desktop/analysis", headers=headers,
                                     data={"source":PATH+"export"})
    else:
        service_http = page.context.request
        headers.update({
            "X-AWQM-View":page.locator("body").get_attribute("data-session-view"),
            "X-AWQM-Restore-CSRF":page.locator("input[name=csrf]").first.input_value(),
        })
        exported = service_http.get(url+PATH+"export")
    assert exported.status == 200, (exported.status,exported.text())
    raw = exported.body()
    backup = json.loads(raw)
    assert len(raw) > 129*1024 and len(backup["sections"]["areas"]) == 2000, (len(raw),len(backup["sections"]["areas"]))
    assert "브라우저전용메모" not in raw.decode()
    first = next(a for a in backup["sections"]["areas"] if a["physical_ap_id"] == "fixture:000000000001")
    store.set_assignment(**dict(first,zone="변경 후 복원 대상"))
    before = store.list_assignments()
    meta = {"mode":"replace","selected_sections":["areas"]}
    def post(action, payload, extra=None):
        return page.request.post(url+PATH+action, headers={**headers,
            "X-AWQM-Restore":json.dumps(meta if extra is None else {**meta, **extra})}, data=payload)
    preview = post("preview", raw)
    assert preview.status == 200, preview.text()
    assert store.list_assignments() == before
    token = preview.json()["preview_token"]
    address = urlsplit(url)
    for path, extra in (("preview",None),("apply",{"preview_token":token})):
        # The listener must reject from the declared size before waiting for (or allocating) the body.
        boundary_headers = {**headers, "Content-Length":str(MAX_POLICY_FILE_BYTES + 1),
                            "X-AWQM-Restore":json.dumps({**meta,**(extra or {})})}
        if desktop_token is None:
            boundary_headers["Cookie"] = "; ".join(
                f"{cookie['name']}={cookie['value']}" for cookie in page.context.cookies(url)
            )
            connection = http.client.HTTPSConnection(address.hostname, address.port,
                timeout=4, context=ssl.create_default_context(cafile=str(cert)))
        else:
            connection = http.client.HTTPConnection(address.hostname,address.port,timeout=4)
        try:
            connection.request("POST",PATH+path,headers=boundary_headers)
            rejected = connection.getresponse()
            assert rejected.status == 413 and json.loads(rejected.read())["error"] == "policy_file_too_large", rejected.status
        finally:
            connection.close()
        assert store.list_assignments() == before
    limit = post("preview", raw + b" " * (MAX_POLICY_FILE_BYTES - len(raw)))
    assert limit.status == 200, (limit.status, limit.text())
    result = post("apply", raw, {"preview_token":token})
    assert result.status == 200 and result.json()["applied"] == ["areas"], result.text()
    after = store.list_assignments()
    changed = [(b,a) for b,a in zip(sorted(before,key=lambda a:a["physical_ap_id"]),
                                   sorted(after,key=lambda a:a["physical_ap_id"])) if b!=a]
    assert len(changed) == 1 and changed[0][1]["zone"] == first["zone"], changed[:2]
    print(f"{'Desktop' if desktop_token else 'Service'} exported={len(raw)} bytes · Korean areas=2000 · "
          f"exact limit={MAX_POLICY_FILE_BYTES} · oversize preview/apply unchanged · single row restored",flush=True)


def collection_roundtrip(page, url, root, runtime, make_runtime_fail, *, desktop_token=None, profile_rows=None):
    stored = load_collection_policy(root)
    previous = runtime()
    initial_rows = profile_rows() if profile_rows else None
    source = encode_device_policy_bundle(collection_policy=dict(stored.to_dict(),business_interval=90),exported_at=123)
    meta = {"mode":"replace","selected_sections":["collection_policy"]}
    url = url.rstrip("/")
    headers={"Content-Type":"application/json","Origin":url}
    if desktop_token is not None:
        headers["X-AWQM-Settings"] = desktop_token
    else:
        headers["X-AWQM-View"] = page.locator("body").get_attribute("data-session-view")
        headers["X-AWQM-Restore-CSRF"] = page.locator("input[name=csrf]").first.input_value()
    def post(action, token=None):
        request = {**meta, **({"preview_token":token} if token else {})}
        response = page.request.post(url+PATH+action,headers={**headers,"X-AWQM-Restore":json.dumps(request)},data=source)
        assert response.status == 200, (response.status, response.text())
        return response.json()
    preview = post("preview")
    with make_runtime_fail():
        failure = post("apply",preview["preview_token"])
    assert failure["outcome"] == "rollback_verified", failure
    assert runtime()==previous and load_collection_policy(root)==stored
    if profile_rows:
        assert profile_rows()==initial_rows
    assert post("apply",preview["preview_token"]) == failure
    current = post("preview")
    success = post("apply",current["preview_token"])
    assert success["ok"] and success["sections"]["collection_policy"]["status"]=="applied", success
    readback = load_collection_policy(root)
    assert readback.business_interval == 90 and runtime()[0] == readback
    print(f"{'Desktop' if desktop_token else 'Service'} collection readback and runtime exact rollback: PASS",flush=True)


def main():
    executable = os.environ.get("AWQM_TEST_CHROMIUM")
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
        root = Path(tmp)
        with server(root/"desktop") as (url, token, devices), playwright.chromium.launch(executable_path=executable) as browser:
            page = browser.new_page()
            page.goto(url+"#settings="+token)
            response = apply(page, desktop=True)
            headers = {"Content-Type":"application/json", "Origin":url.rstrip("/"), "X-AWQM-Settings":token,
                       "X-AWQM-Restore":response.request.header_value("x-awqm-restore")}
            replay = page.request.post(url.rstrip("/")+PATH+"apply", headers=headers,
                                       data=response.request.post_data_buffer)
            assert replay.status == 200, replay.text()
            assert devices.operations.v15.area_store.list_assignments()[0]["zone"] == "가"
            assert not devices.monitor.requests
            print("desktop panel, mode/selection invalidation, authenticated replay: PASS",flush=True)
            check_exported_file(page,url,devices.operations.v15.area_store,desktop_token=token)
            monitor = devices.monitor
            state = [(devices.collection_policy, devices.interval, False)]
            monitor.collection_runtime_snapshot = lambda:state[0]
            monitor.restore_collection_runtime = lambda old:state.__setitem__(0,old)
            def configure(policy):
                state[0] = (policy,policy.business_interval,policy.differentiated)
            monitor.configure_collection_policy = configure
            def fail_monitor(policy):
                configure(policy)
                raise OSError("synthetic monitor failed after change")
            collection_roundtrip(page,url,devices.profiles.root,monitor.collection_runtime_snapshot,
                lambda:patch.object(monitor,"configure_collection_policy",side_effect=fail_monitor),
                desktop_token=token,profile_rows=devices.profiles.collection_preference_rows)
        store = Store(root/"data",mode="diagnostic")
        view = DiagnosticView(store, time.time)
        schedule = Scheduler(start=100,policy=load_collection_policy(root))
        worker = SimpleNamespace(lock=RLock(),schedule=schedule,clock=lambda:115)
        with service_fixture(root/"web",view,workers={"test":worker}) as (url,cert), playwright.chromium.launch(
            executable_path=executable,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            # This fixture uses an ephemeral self-signed localhost certificate.
            # The browser is pinned above; the Node API-request helper needs its own fixture setting.
            page = browser.new_page(ignore_https_errors=True)
            login(page,url,"admin")
            response = apply(page)
            second = browser.new_page()
            login(second,url,"admin")
            result = second.evaluate("""async ({path,body,meta}) => {
              const csrf=document.querySelector('input[name=csrf]').value;
              const res=await fetch(path,{method:"POST",headers:{
                "Content-Type":"application/json","X-AWQM-View":document.body.dataset.sessionView,
                "X-AWQM-Restore-CSRF":csrf,"X-AWQM-Restore":meta
              },body});
              return {status:res.status,reply:await res.json()};
            }""", {"path":PATH+"apply","body":response.request.post_data,
                    "meta":response.request.header_value("x-awqm-restore")})
            assert result == {"status":409,"reply":{"error":"restore_preview_mismatch"}}, result
            print("authenticated service panel and cross-session denial: PASS",flush=True)
            check_exported_file(page,url,APAreaStore(root),cert=cert)
            change = schedule.update_policy
            def fail_scheduler(policy, now):
                change(policy,now)
                raise OSError("synthetic scheduler failed after change")
            collection_roundtrip(page,url,root,lambda:(schedule.policy,schedule.mode,dict(schedule.due)),
                lambda:patch.object(schedule,"update_policy",side_effect=fail_scheduler))
        store.close()


if __name__ == "__main__":
    main()
