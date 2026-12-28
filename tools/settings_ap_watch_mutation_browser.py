"""Existing AP settings survive, but neither a saved opt-in nor a stale client can restart a second collector."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.ui3_routes import open_settings_category, SETTINGS_LABELS


def main():
    now = 1797472800
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        with Store(root/"deskstore") as store, server(root/"settings") as (url,key,devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,[f"192.0.2.{i}" for i in range(1,7)])
            profiles = devices.profiles.list()
            diag = devices.operations.diagnostics
            view = DiagnosticView(store,lambda:now)
            runtime = SimpleNamespace(engine=SimpleNamespace(store=store,workers={}),
                                       maintenance=SimpleNamespace(maintenance=SimpleNamespace(hold_reason=None)))
            original_status = diag.status()
            scope = {"site":"synthetic","scope":"approved","controllers":[p.id for p in profiles[:4]],
                     "skew":30,"uptime_verified":True}
            prior = store.stability.configure({"enabled":True,"tray":True,"shadow":False,"scopes":[scope]},
                version=0,now=now,actor="fixture",reason="existing consent")
            with patch.object(diag,"view",return_value=view), patch.object(diag,"_runtime",runtime), patch.object(
                    diag,"check_ready",return_value=None), patch.object(
                    diag,"status",return_value={**original_status,"writer_active":True}):
                base=url.rstrip("/")
                page=browser.new_page(viewport={"width":1366,"height":768})
                errors, retired = [], []
                page.on("pageerror",lambda e: errors.append(str(e)))
                page.on("request",lambda r: retired.append(r.url) if any(
                    word in (r.post_data or "") for word in ("popup_readiness","watch_readiness","quick_settings")) else None)
                page.goto(url+"#settings="+key)
                page.set_default_timeout(5000)
                open_settings_category(page, SETTINGS_LABELS[0])
                for width in (1366, 911, 390):
                    page.set_viewport_size({"width":width,"height":800})
                    for tab,label in zip(("devices","collection","quality","data","display"),SETTINGS_LABELS):
                        open_settings_category(page,label)
                        expect(page.locator("#ap-connection-controls,#availability-settings,#ap-watch-conditions,"
                                            "#ap-popup-readiness,#settings-watch-link")).to_have_count(0)
                        if tab=="quality":
                            expect(page.locator("#alerts-enabled")).to_be_visible()
                            expect(page.locator("#settings-collection-quality")).to_have_js_property("open",False)
                        if tab=="data":
                            expect(page.locator("#settings-backup-primary")).to_be_visible()
                            expect(page.locator("#settings-observation-backup")).to_be_visible()
                            panel=page.locator("#settings-retention-reference")
                            if not panel.evaluate("el=>el.open"):
                                panel.locator(":scope > summary").click()
                            expect(panel.get_by_label("장애 이력 보존일")).to_have_value("90")
                            expect(panel.get_by_label("장애 이력 보존일")).to_be_disabled()
                        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1"),(width,tab)
                assert not errors and not retired, (errors,retired)

                def send(payload, credential=key):
                    return page.request.post(base+"/api/desktop/analysis",
                        data=json.dumps({"source":"/api/ap-availability","fields":{"payload":json.dumps(payload)}}),
                        headers={"Origin":base,"X-AWQM-Settings":credential,"Content-Type":"application/json"})

                payload=dict(action="settings",version=prior["version"],request_id=uuid4().hex,
                             reason="synthetic",changes={"enabled":True})
                for mutation in (payload,payload,dict(payload,version=0),dict(payload,action="preview"),
                                 dict(payload,action="snooze"),dict(payload,action="diagnose"),
                                 dict(payload,changes={"history_days":100}),
                                 dict(payload,changes={"scopes":[dict(scope,controllers=["unregistered"])]}),
                                 dict(payload,action="quick_settings",changes={"tray":True})):
                    response=send(mutation)
                    assert response.status==403 and response.json()["error"]=="regular_collection_only",response.status
                assert send(payload,credential="invalid").status in (401,403)
                with store.stability.read() as tx:
                    assert tx.settings()==prior and not tx.rows("jobs") and not tx.rows("notifications")
                assert not devices.monitor.requests and not devices.poll_alerts()
    print("Five settings categories, archived consent, stale-client rejection, no standalone polling or alerts")


if __name__=="__main__":
    main()
