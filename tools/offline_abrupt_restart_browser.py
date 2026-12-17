"""Cloud Linux process-loss proof for the volatile offline workspace, not a Windows claim."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from tools.browser_device_validation import Monitor
from tools.offline_analysis_browser import package


def child(root, ready, port):
    profiles = Profiles(root/"state")
    assert not profiles.list(),"crash fixture must have no registered devices"
    if not (profiles.root/"devices.sqlite3").exists():
        profiles.set_poll_interval(120)  # Synthetic saved setting; still no WLCs or credentials.
    monitor = Monitor(profiles)

    class MonitorRequests(list):
        def append(self, value):
            (root/"unexpected-monitor-request").touch()
            super().append(value)

    monitor.requests = MonitorRequests()
    devices = DeviceWeb(profiles, monitor, core_only=True)
    token = secrets.token_hex(24)
    try:
        with desktop_server(port,settings_token=token,devices=devices,fixed=True) as http:
            scratch=ready.with_suffix(".part")
            scratch.write_text(json.dumps({"port":http.server_port,"token":token}),encoding="utf-8")
            scratch.replace(ready)
            http.serve_forever()
    finally:
        devices.close()


def start(root, label, port=0):
    ready=root/f"{label}.ready"
    log=root/f"{label}.log"
    with log.open("wb") as output:
        process=subprocess.Popen([sys.executable,"-m","tools.offline_abrupt_restart_browser","--child",
                                  str(root),str(ready),str(port)],
                                 stdin=subprocess.DEVNULL,stdout=output,stderr=output,
                                 env={**os.environ,"TMPDIR":str(root/"tmp")})
    deadline=monotonic()+10
    try:
        while monotonic()<deadline and not ready.exists():
            assert process.poll() is None,"fixture desktop did not start"
            sleep(.025)
        assert ready.exists(),"fixture desktop startup timed out"
        return process,json.loads(ready.read_text(encoding="utf-8"))
    except BaseException:
        process.kill()
        process.wait(timeout=5)
        raise


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def open_package(page, source, password):
    page.locator(".workspace-heading [data-open-offline-analysis]").click()
    box=page.get_by_role("dialog",name="오프라인 분석 모드")
    box.locator("input[type=file]").set_input_files(str(source))
    opener=box.get_by_role("button",name="선택한 파일 열기")
    with page.expect_response(lambda response:response.url.endswith("/offline-analysis/new")) as opened:
        opener.click()
    token=opened.value.json()["view"]
    expect(box.get_by_role("status")).to_contain_text("파일 암호")
    box.get_by_label("파일 암호").fill(password)
    opener.click()
    expect(box.get_by_role("cell",name="AWQM-CRASH-PLAINTEXT-UNIQUE")).to_be_visible()
    expect(box.get_by_label("파일 암호")).to_have_value("")
    return box,token


def main():
    if sys.platform != "linux":
        raise RuntimeError("This acceptance scenario verifies a Linux SIGKILL, not Windows")
    password="AWQM-CRASH-PASS-UNIQUE"
    plaintext="AWQM-CRASH-PLAINTEXT-UNIQUE"
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        root=Path(folder)
        app=root/"app"
        outputs=root/"user-files"
        (app/"tmp").mkdir(parents=True)
        outputs.mkdir()
        source=outputs/"original.awqmdata"
        source.write_bytes(package(plaintext,password))
        work,first=start(app,"first")
        restart=None
        try:
            with pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
                context=browser.new_context(accept_downloads=True)
                origin=f"http://127.0.0.1:{first['port']}/"
                external=[]
                def local_only(route):
                    if route.request.url.startswith(origin):
                        route.continue_()
                    else:
                        external.append(route.request.url)
                        route.abort()
                context.route("http*://**",local_only)
                page=context.new_page()
                # The first shell boot asynchronously records the current release version.
                # Take the no-write baseline only after that unrelated startup write commits.
                with page.expect_response(lambda response:
                        response.url == origin+"api/desktop/devices"
                        and response.request.method == "POST"
                        and response.request.post_data_json.get("action") == "dashboard_release_notice") as release:
                    page.goto(origin+"#settings="+first["token"])
                assert release.value.status == 200
                def profile_snapshot():
                    profile=app/"state"/"devices.sqlite3"
                    with closing(sqlite3.connect(profile.as_uri()+"?mode=ro",uri=True)) as db:
                        return tuple(db.iterdump())
                before=profile_snapshot()
                dialog,old_view=open_package(page,source,password)
                page.on("dialog",lambda modal:modal.accept())
                separate=outputs/"report.html"
                with page.expect_download() as download:
                    dialog.get_by_role("button",name="오프라인 HTML 저장").click()
                download.value.save_as(str(separate))
                assert plaintext in separate.read_text(encoding="utf-8")
                workbook=outputs/"report.xlsx"
                with page.expect_download() as download:
                    dialog.get_by_role("button",name="오프라인 XLSX 저장").click()
                download.value.save_as(str(workbook))
                with ZipFile(workbook) as book:
                    assert plaintext.encode() in book.read("xl/worksheets/sheet2.xml")
                artifacts={p.name:file_hash(p) for p in (source,separate,workbook)}
                page.evaluate("window.__oldAbruptProofDocument = true")
                # No close button, pagehide handler, context cleanup, or Python finally before SIGKILL.
                work.kill()
                assert work.wait(timeout=5)==-signal.SIGKILL
                # Force a new document but keep the exact same browser tab/origin storage.
                # The old process is already gone before pagehide can attempt any cleanup.
                page.goto("about:blank",wait_until="domcontentloaded")
                restart,second=start(app,"second",first["port"])
                assert first["token"]!=second["token"] and first["port"]==second["port"]
                page.goto(origin+"#settings="+second["token"],wait_until="domcontentloaded")
                assert page.evaluate("typeof window.__oldAbruptProofDocument === 'undefined'")
                expect(page.locator(".workspace-heading [data-open-offline-analysis]")).to_be_visible()
                expect(page.get_by_role("dialog",name="오프라인 분석 모드")).not_to_be_visible()
                persisted=page.evaluate("Object.values({...localStorage,...sessionStorage}).join('\\n')")
                assert password not in persisted and plaintext not in persisted and old_view not in persisted
                stale=page.evaluate("""async ({view,settings}) => {
                    const response=await fetch("/api/desktop/offline-analysis/section",{
                        method:"POST",headers:{"Content-Type":"application/json","X-AWQM-Settings":settings,
                        "X-AWQM-Offline-View":view},body:JSON.stringify({generation:1,selection:{section:"wlc"}})
                    });
                    return [response.status,await response.json()];
                }""",{"view":old_view,"settings":second["token"]})
                assert stale==[409,{"error":"offline_view_changed"}],stale
                dialog,_=open_package(page,source,password)
                dialog.get_by_role("button",name="분석 종료").click()
                assert {p.name:file_hash(p) for p in (source,separate,workbook)}==artifacts
                after=profile_snapshot()
                assert after==before,"synthetic profile schema or rows changed"
                assert not (app/"unexpected-monitor-request").exists()
                assert not external,"offline Browser attempted non-loopback traffic"
                for path in app.rglob("*"):
                    if path.is_file():
                        contents=path.read_bytes()
                        assert password.encode() not in contents,path.relative_to(app)
                        assert plaintext.encode() not in contents,path.relative_to(app)
                assert not list((app/"tmp").iterdir())
        finally:
            for process in (restart,work):
                if process is not None and process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
    print("Linux SIGKILL/relaunch on same origin: old view refused, no auto-reopen, no app plaintext/password/temp, existing artifacts and logical profile DB state preserved, zero monitor requests")


if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--child":
        child(Path(sys.argv[2]),Path(sys.argv[3]),int(sys.argv[4]))
    else:
        main()
