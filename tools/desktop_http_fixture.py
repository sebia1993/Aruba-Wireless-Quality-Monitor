"""Synthetic Desktop loopback HTTP fixture without browser dependencies."""
from concurrent.futures import Future
from contextlib import contextmanager
import threading

from awqm.desktop_web import desktop_server
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from awqm.local_capture import CaptureStore


class Monitor:
    def __init__(self, profiles):
        self.profiles = profiles
        self.captures = CaptureStore()
        self.states = {}
        self.requests = []
        self.names = {}
        self.interval = 60
        self.incomplete_radio = False

    def configure_interval(self, seconds):
        self.interval = seconds

    def storage_resume_status(self):
        # No actual owner/writer or recoverable worker cohort in this HTTP fixture.
        return {"requested":False,"held":0,"currently_eligible":0,"rejoin_available":False}

    def reset_login_block(self):
        pass

    def state(self, id):
        return self.states.get(id, {})

    def tray_metadata(self, ids, *, blocking=True):
        return tuple({"id": dev_id, **{k: self.state(dev_id).get(k) for k in (
            "memory", "hostname", "hostname_status", "running", "status", "connection", "observed_at")},
            "sources": self.state(dev_id).get("sources", ())} for dev_id in ids)

    def publish_recent(self, owner, command, *, marker, status="parsed", transport="complete",
                       mode="routine", diagnostics=None, blocks=None, truncated=False):
        epoch = self.captures.identity_epoch(owner)
        run = self.captures.begin_recent(owner, epoch, f"tok-{owner}", mode=mode)
        raw_bytes = (marker + "\x1b[2C<script>fixture()</script>\r\n").encode()
        run.receive(command, raw=raw_bytes, normalized=marker, status=transport,
                    page_transitions=0, prompt_seen=transport in ("complete", "capture_limit"), truncated=truncated)
        diag = {"command_key": command, "structure": {"trace": {
            "run_id": run.run_id, "storage_kind": "memory", "stored_rows": 2, "projected_rows": 2,
            "separated_rows": 2, "converted_rows": 2, "expected_rows": 2,
        }}}
        if diagnostics:
            diag.update(diagnostics)
        table_blocks = blocks if blocks is not None else [{"kind": "selected", "columns": ["Name"], "rows": [[marker]]}]
        run.finish(command, marker, {"blocks": table_blocks}, diag, status=status)
        meta = self.captures.publish_recent(run)[command]
        return run.run_id, meta, diag

    def provision_existing_trust(self, hosts):
        """Model an existing verified fixture trust inventory before a timed UI journey."""
        with self.profiles._database() as db:
            db.executemany("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           [(host, "SHA256:" + "A" * 43) for host in hosts])

    def start(self, profile, password, *, probe=False, preflight=False, startup=None):
        self.requests.append((profile.id, probe))
        authenticated = profile.username == "fixture" and password == "fixture-only-password"
        fingerprint = "SHA256:" + "A" * 43
        if authenticated:
            # Model the host-key pin written by the SSH transport to this temporary profile store.
            with self.profiles._database() as db:
                db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           (profile.host, fingerprint))
        success = authenticated and profile.id != "WLC-7"
        has_name = success and profile.id != "WLC-6"
        collecting = success and not probe
        lookup = "confirmed" if has_name else "permission_denied" if success else "unknown"
        routine_sources = []
        if collecting:
            radio_run, _, radio_diag = self.publish_recent(
                profile.id, "show ap radio-summary", marker=f"ROUTINE-{profile.id}-RADIO-V1",
                status="partial" if self.incomplete_radio else "parsed",
                transport="pager_incomplete" if self.incomplete_radio else "complete",
            )
            cpu_run, _, cpu_diag = self.publish_recent(
                profile.id, "show cpuload", marker=f"ROUTINE-{profile.id}-CPU-V1", mode="routine",
            )
            routine_sources = [
                dict(command="show ap radio-summary", label="Radio",
                     status="partial" if self.incomplete_radio else "parsed", rows=2,
                     run_id=radio_run, diagnostics=radio_diag, last_success_at=1700000000, next_due_at=1700000060),
                dict(command="show cpuload", label="CPU", status="parsed", rows=None,
                     run_id=cpu_run, diagnostics=cpu_diag, last_success_at=1700000000, next_due_at=1700000060),
            ]
        self.states[profile.id] = dict(profile=profile, running=collecting,
            status=("조회 완료" if collecting else "연결 성공") if success else
                   ("CLI 열기 실패" if authenticated else "인증 실패"),
            hostname=self.names.get(profile.id, "fixture-" + profile.id) if has_name else None,
            hostname_checked_at=1700000000 if has_name else None, hostname_status=lookup,
            host_key_fingerprint=fingerprint if authenticated else None,
            connection="SSH 인증 성공" if authenticated else "SSH 인증 실패", cli="조회 완료" if collecting else "미실행",
            observed_at=1700000000 if collecting else None,
            observation="정상 관측" if collecting else "미측정",
            sources=routine_sources,
            row_filter_keys={"Radio": ({"band": "5GHz", "ssid": None}, {"band": "2.4GHz", "ssid": None})} if collecting else {},
            tables={"Radio": (("AP 이름", "대역", "채널", "모드", "이용률(%)", "간섭(%)", "노이즈(dBm)", "연결 수", "Radio ID", "Radio 시각", "연결 수 시각"),
                              [(f"AP-{profile.id}-1", "5GHz", "36", "AP", "10", "1", "-94", "1", "r1", "2026-12-03 00:00:00", "2026-12-03 00:00:00"),
                               (f"AP-{profile.id}-2", "2.4GHz", "6", "AP", "12", "2", "-95", "2", "r2", "2026-12-03 00:00:00", "2026-12-03 00:00:00")])} if collecting else {})
        if preflight and probe and success:
            self.states[profile.id]["preflight"]=dict(paging="denied",cpu="parsed",radio="parsed",
                                                       active="permission_denied")
        if startup is not None:
            self.states[profile.id].update(_startup_id=startup.id,_startup_authenticated=authenticated,
                _startup_first_at=1700000000 if collecting else None)
        future = Future()
        future.set_result("success" if success else "failed" if authenticated else "auth_failed")
        return future

    def startup_state(self,id):
        row=self.state(id)
        return {k:row.get(k) for k in ("_startup_id","_startup_authenticated","_startup_first_at","running","retry_at","current_command")}

    def stop(self, id):
        if id in self.states:
            self.states[id].update(running=False, status="중지됨")

    def stop_all(self):
        for id in self.states:
            self.stop(id)

    def ownership_state(self):
        return "active" if any(s["running"] for s in self.states.values()) else "idle"

    def forget(self, id):
        self.states.pop(id, None)

    def close(self):
        self.captures.close()


@contextmanager
def server(root, *, core_only=True, monitor_factory=Monitor, lifecycle=lambda: "running"):
    profiles = Profiles(root)
    devices = DeviceWeb(profiles, monitor_factory(profiles), core_only=core_only)
    token = "browser-test-" + "a" * 40
    with desktop_server(0, settings_token=token, devices=devices, lifecycle=lifecycle) as http:
        # A closed browser can leave the last audit read in flight. Have the
        # fixture server join handlers before Windows removes the profile.
        http.daemon_threads = False
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}/", token, devices
        finally:
            http.shutdown()
            worker.join()
            http.server_close()
            devices.close()
