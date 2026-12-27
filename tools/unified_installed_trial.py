"""Exercise the installed app as the disposable standard user, using only HTTP and a local fixture."""
import json
import os
from pathlib import Path
import hashlib
import secrets
import shutil
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request


# Fixed categories from the installed Desktop HTTP boundary. Never retain
# its free-form error text, URL, request body, credentials or local paths.
_REGISTRATION_REASONS = frozenset({
    "desktop_shutdown", "session_closed", "observation_integrity_failed",
    "disk_protection", "dpapi_unavailable", "profile_db_unavailable",
    "desktop_operation_unavailable", "storage_open_failed", "storage_io_error",
    "storage_cluster_aliases_invalid", "storage_check_timeout",
    "storage_recovery_conflict", "storage_locked", "storage_permission_denied",
    "storage_sqlite_error", "storage_path_rejected", "storage_config_invalid",
    "database_integrity_failed", "future_database_schema", "service_owner_required",
    "settings_restore_control_busy", "access_denied", "invalid_lifecycle_request",
})
_REGISTRATION_ACTIONS = ("interval", "quiet_collection", "read", "configure", "start_all")


def registration_step(devices, data, profile):
    """Preserve the exact single request and fail immediately with safe evidence."""
    action = data["action"]
    if action not in _REGISTRATION_ACTIONS:
        raise ValueError("Unexpected synthetic registration action")
    try:
        return devices(data)
    except HTTPError as error:
        reasons = {}
        # The body is not written to logs, even if arbitrary strings are sent
        # by the application or a proxy. Bound reading to 4 KiB.
        try:
            with error:
                raw = error.read(4097)
            payload = json.loads(raw) if len(raw) <= 4096 else None
            if isinstance(payload, dict):
                for key in ("reason", "error"):
                    value = payload.get(key)
                    if isinstance(value, str) and value in _REGISTRATION_REASONS:
                        reasons[key] = value
        except (OSError, ValueError, TypeError, RecursionError):
            pass
        disk = None
        try:
            usage = shutil.disk_usage(profile)
            # Bounded MiB counts, no mount names or identifiers.
            disk = {"free_mib": min(max(usage.free // 1048576, 0), 2**40),
                    "total_mib": min(max(usage.total // 1048576, 0), 2**40)}
        except (OSError, ValueError):
            pass
        detail = {"action": action, "status": error.code, "categories": reasons,
                  "disk": disk}
        raise RuntimeError("Synthetic registration HTTP failure: " +
                           json.dumps(detail, sort_keys=True)) from None


def verify(app, validate, desktop_api, wait_for, manifest, progress, *, rollback=None):
    """Called only from the fresh Windows-hosted standard-user upgrade trial."""
    if os.name != "nt" or not manifest.is_file():
        raise RuntimeError("Missing isolated Windows fixture")
    service = subprocess.run(["sc.exe", "query", "AWQM"], capture_output=True)
    if service.returncode != 1060:
        raise RuntimeError("Expected an unregistered AWQM service")
    profile = Path(os.environ["LOCALAPPDATA"]) / "AWQM" / "desktop"
    diagnostic_db = profile / "data" / "core.db"
    if diagnostic_db.exists():
        raise RuntimeError("Expected a fresh local diagnostic history")
    policy = profile / "config" / "radio-validation.json"
    policy.parent.mkdir(parents=True, exist_ok=True)
    if policy.exists():
        raise RuntimeError("Unexpected preexisting validation policy")
    # This fixture is valid only for the generated loopback host key, model and time.
    policy.write_bytes(manifest.read_bytes())
    saved = {}

    groups = [{"id": "round-trip", "type": "ha", "name": "Rollback HA",
               "members": [{"controller": "WLC-1", "role": "Active"},
                           {"controller": "WLC-2", "role": "Standby"}]}]

    def inspect(opener, origin, token, _, *, restarted=False):
        devices = desktop_api(opener, origin, token)

        def post(endpoint, payload):
            req = Request(origin + "/api/desktop/" + endpoint, method="POST", data=json.dumps(payload).encode(),
                          headers={"Origin":origin, "X-AWQM-Settings":token, "Content-Type":"application/json"})
            with opener.open(req, timeout=10) as response:
                if response.headers.get_content_type() == "application/json":
                    return json.load(response)
                if response.headers.get_content_disposition() != "attachment":
                    raise RuntimeError("Expected a report attachment")
                return response.read()

        def analysis(path):
            return post("analysis", {"source":path})

        if not restarted:
            progress("registering synthetic controller in installed candidate")
            registration_step(devices, {"action":"interval", "seconds":60}, profile)
            # The attested Radio sample must follow the fixture's version observation.
            # Keep the installed trial on its requested cadence even after 17:00 KST.
            registration_step(devices, {"action":"quiet_collection", "enabled":False}, profile)
            state = registration_step(devices, {"action":"read", "id":None, "table":"Radio", "page":0}, profile)
            if state["quiet_collection"]["effective_seconds"] != 60:
                raise RuntimeError("Expected a 60-second synthetic collection interval")
            registration_step(devices, {"action":"configure", "username":"fixture-operator", "password":"fixture-only",
                     "remember":True, "hosts":["127.0.0.22"]}, profile)
            registration_step(devices, {"action":"start_all"}, profile)
        else:
            state = devices({"action":"read", "id":"WLC-1", "table":"Radio", "page":0})
            if len(state["slots"]) != 1 or state["slots"][0]["running"] or state["local_ownership"] != "idle":
                raise RuntimeError("Restart did not preserve a stopped registered device")
        overview = lambda: analysis("/api/operations/overview")
        if not restarted:
            wait_for("No observed Radios on unified dashboard", lambda: overview()["kpis"]["radios"] == 2, timeout=120)
        page = analysis("/api/radios?q=&page=1")
        radios = [r for r in page["rows"] if r["band"]=="5GHz"]
        if len(radios)!=1 or radios[0]["ap_name"] != "DEMO-AP-001":
            raise RuntimeError("Unified query failed to recover the unique synthetic Radio identity")
        radio = radios[0]
        if restarted and (page["available"] or radio["freshness"] != "stale_or_unconfirmed"):
            raise RuntimeError("Historical observation incorrectly marked current")
        if not restarted:
            progress("waiting for approved synthetic observation and incident")
        def list_incidents():
            at = int(time.time())
            return analysis(f"/api/incidents?page=1&status=all&start={at-3600}&end={at}")["rows"]
        incidents = wait_for("No incident for the synthetic attested high-utilization Radio", list_incidents, timeout=240)
        ident = incidents[0]["incident_id"]
        detail = analysis("/api/incident?id="+ident)
        if not detail["timeline"] or detail.get("service_impact") != "unverified":
            raise RuntimeError("Missing evidence timeline or service-impact safeguard")
        evidence = analysis(f"/api/incident/evidence?id={ident}&revision={detail['revision']}")
        if restarted:
            if evidence["available"] or saved["incident"] != ident or detail["current_observation"]:
                raise RuntimeError("An expired raw capture or current status was reused after restart")
        else:
            if not evidence.get("available"):
                raise RuntimeError("No exact recent CLI capture for the current incident revision")
            viewkey = secrets.token_hex(32)
            target = {"id":evidence["owner"], "snapshot_id":evidence["snapshot_id"], "view":viewkey}
            grant = post("local-capture", dict(target, action="open"))
            if grant["run_id"] != evidence["run_id"]:
                raise RuntimeError("CLI run identity changed between validation and open")
            raw = post("local-capture", dict(target, action="view", run_id=grant["run_id"], command=evidence["command"]))
            if not raw["capture"] or "DEMO-AP-001" not in json.dumps(raw["capture"]):
                raise RuntimeError("No matching captured Radio table")
            post("local-capture", {"action":"close", "view":viewkey})
        at = int(time.time())
        qs = f"?id={radio['id']}&start={at-3600}&end={at+1}"
        history = analysis("/api/history"+qs)
        if history["count"]<1 or history["mode"] != "diagnostic":
            raise RuntimeError("Expected persistent diagnostic sample")
        samples = [(r["observed_at"],r["channel"],r["utilization"]) for r in history["rows"]]
        for fmt in ("html","csv"):
            for report in ("/api/history."+fmt+qs, "/api/incident/report."+fmt+"?id="+ident):
                payload = analysis(report)
                if not payload or b"DEMO-AP-001" not in payload or b"fixture-only" in payload:
                    raise RuntimeError("Masked report did not contain the selected evidence")
        if not restarted:
            saved.update(incident=ident, samples=samples)
            devices({"action":"stop", "id":"WLC-1"})
            wait_for("Local writer did not drain", lambda: devices({"action":"read", "id":"WLC-1",
                     "table":"Radio", "page":0})["local_ownership"] == "idle")
        elif saved["samples"] != samples:
            raise RuntimeError("Historical samples changed across stopped process restart")

    validate(app, app, check_dashboard=inspect, progress=progress)
    if not diagnostic_db.is_file():
        raise RuntimeError("No diagnostic database in this standard user's LocalAppData")
    progress("relaunching the installed app without starting collection")
    validate(app, app, check_dashboard=lambda *args: inspect(*args, restarted=True), progress=progress)
    if rollback:
        def durable_files():
            return {p.name:hashlib.sha256(p.read_bytes()).digest() for p in diagnostic_db.parent.glob("*.db")
                    if p.name == "core.db" or p.name.startswith("radio_")}
        def seed_group(opener, origin, token, _):
            api = desktop_api(opener, origin, token)
            api({"action": "configure", "username": "fixture-operator", "password": "", "remember": True,
                 "hosts": ["127.0.0.22", "127.0.0.23"]})
            api({"action": "set_display_groups", "revision": api({"action": "display_groups"})["revision"],
                 "groups": groups})
            api({"action": "set_display_preferences", "preferences": {"theme": "light"}})
        validate(app, app, check_dashboard=seed_group, progress=progress)
        expected_files = durable_files()
        if "core.db" not in expected_files or len(expected_files) < 2:
            raise RuntimeError("Rollback requires persisted core and partitioned history")
        def legacy(opener, origin, token, _):
            api = desktop_api(opener, origin, token)
            state = api({"action":"read", "id":"WLC-1", "table":"AP", "page":0})
            if (state["collector_version"] != "1.0.18"
                    or [s["profile"]["host"] for s in state["slots"]] != ["127.0.0.22", "127.0.0.23"]
                    or any(s["running"] for s in state["slots"]) or not state["account"]["has_password"]):
                raise RuntimeError("Prior release did not open the intact registered profile")
            api({"action": "interval", "seconds": 173})
        # The approved installer protects against downgrade-in-place. Exercise the operator's uninstall/reinstall path.
        reopen_prior, candidate = rollback
        reopen_prior(legacy)
        if expected_files != durable_files():
            raise RuntimeError("Reopening the previous release changed the candidate's durable data")
        def restore(opener, origin, token, expected):
            api = desktop_api(opener, origin, token)
            state = api({"action": "read", "id": "WLC-1", "table": "AP", "page": 0})
            if (state["interval"] != 173 or not state["account"]["has_password"]
                    or api({"action": "display_groups"})["groups"] != groups
                    or api({"action": "display_preferences"}).get("theme") != "light"):
                raise RuntimeError("Group, appearance, credentials or previous-version edit lost on re-upgrade")
            api({"action": "remove", "id": "WLC-2"})
            if api({"action": "display_groups"})["groups"]:
                raise RuntimeError("Group survived removal of its second controller")
            inspect(opener, origin, token, expected, restarted=True)
        validate(candidate, app, installer=True, check_dashboard=restore, progress=progress)
    return {"ui3_group_round_trip": bool(rollback), "standard_user_binary_rollback_and_reupgrade": bool(rollback), "service_missing":True,"actual_registered_controller":1,"observed_radios":2,
            "persisted_samples":len(saved["samples"]), "restart_unchanged":True,
            "incident_timeline":True,"exact_recent_capture":True,"restart_capture_unavailable":True,
            "history_and_incident_csv_html":True,"policy":"synthetic loopback key only"}
