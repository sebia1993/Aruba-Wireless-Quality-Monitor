"""Exercise the installed app as the disposable standard user, using only HTTP and a local fixture."""
import json
import os
from pathlib import Path
import hashlib
import secrets
import subprocess
import time
from urllib.request import Request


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
            devices({"action":"interval", "seconds":60})
            devices({"action":"configure_start", "username":"fixture-operator", "password":"fixture-only",
                     "remember":True, "hosts":["127.0.0.22"]})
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
        observed = analysis("/api/radio?id=" + radio["id"])
        assessment = observed["rf_assessment"]
        if restarted:
            if (assessment["mode"] != "withheld" or assessment["score"] is not None
                    or assessment["reason"] != "stale" or observed["quality_score"] is not None):
                raise RuntimeError("Stopped installation presented an old Radio score as current")
        elif (assessment["mode"] != "attested" or assessment["approval_status"] != "verified"
              or assessment["score"] is None or assessment["score"] != observed["quality_score"]
              or not assessment["risk_evidence"] or assessment["risk_evidence"]["state"] != observed["risk_status"]):
            raise RuntimeError("Installed Radio detail did not match the attested policy evidence")
        detail = analysis("/api/incident?id="+ident)
        if not detail["timeline"] or detail.get("service_impact") != "unverified":
            raise RuntimeError("Missing evidence timeline or service-impact safeguard")
        evidence = analysis(f"/api/incident/evidence?id={ident}&revision={detail['revision']}")
        radio_source = analysis(f"/api/radio/evidence?id={observed['id']}&at={observed['observed_at']}")
        if restarted:
            if radio_source["available"] or evidence["available"] or saved["incident"] != ident or detail["current_observation"]:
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
            if not radio_source["available"] or radio_source.get("selection") != {
                    "radio_id":observed["id"], "observed_at":observed["observed_at"]}:
                raise RuntimeError("Selected Radio has no observation-bound source")
            key = secrets.token_hex(32)
            target = {"id":radio_source["owner"], "snapshot_id":radio_source["snapshot_id"], "view":key}
            post("local-capture", dict(target, action="open"))
            try:
                selected = post("local-capture", dict(target, action="view", run_id=radio_source["run_id"],
                                command=radio_source["command"], selection=radio_source["selection"]))
                scope = selected["capture"]["ap_scope"]
                if (scope["status"] != "available" or scope["ap_name"] != observed["ap_name"] or len(scope["rows"]) != 2
                        or sum(row["selected"] is True for row in scope["rows"]) != 1):
                    raise RuntimeError("Installed AP detail did not isolate the two fixture Radios")
                for pane in ("raw", "normalized"):
                    lines = selected["capture"][pane].split("\n")
                    for row in scope["rows"]:
                        span = row[pane]
                        if not span or lines[span["line"][0]-1].split()[0] != observed["ap_name"]:
                            raise RuntimeError("Installed AP source does not point to its retained fixture line")
            finally:
                post("local-capture", {"action":"close", "view":key})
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
        expected_files = durable_files()
        if "core.db" not in expected_files or len(expected_files) < 2:
            raise RuntimeError("Rollback requires persisted core and partitioned history")
        def legacy(opener, origin, token, _):
            state = desktop_api(opener, origin, token)({"action":"read", "id":"WLC-1", "table":"AP", "page":0})
            if (state["collector_version"] != "1.0.18" or state["slots"][0]["profile"]["host"] != "127.0.0.22"
                    or state["slots"][0]["running"] or not state["account"]["has_password"]):
                raise RuntimeError("Prior release did not open the intact registered profile")
        # The approved installer protects against downgrade-in-place. Exercise the operator's uninstall/reinstall path.
        reopen_prior, candidate = rollback
        reopen_prior(legacy)
        if expected_files != durable_files():
            raise RuntimeError("Reopening the previous release changed the candidate's durable data")
        restore = lambda *args: inspect(*args, restarted=True)
        validate(candidate, app, installer=True, check_dashboard=restore, progress=progress)
    return {"standard_user_binary_rollback_and_reupgrade": bool(rollback), "service_missing":True,"actual_registered_controller":1,"observed_radios":2,
            "persisted_samples":len(saved["samples"]), "restart_unchanged":True,
            "incident_timeline":True,"exact_recent_capture":True,"restart_capture_unavailable":True,
            "history_and_incident_csv_html":True, "attested_rf_detail":True, "stopped_rf_score_withheld":True,
            "ap_scoped_capture":True,
            "policy":"synthetic loopback key only"}
