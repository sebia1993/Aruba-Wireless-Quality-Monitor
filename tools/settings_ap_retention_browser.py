"""Verify that prior retention policy is preserved as reference without automatic cleanup."""
import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect,sync_playwright
from awqm.ap_stability_store import POLICY,encode
from awqm.diagnostic_view import DiagnosticView
from awqm.retention import RawHistoryChoice
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.browser_validation import fixture_spki,login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_settings_category

NOW=1800000000
DAY=86400

def seed_legacy(store):
    """Write a disposable previous-release policy, not a current user request."""
    with store.stability.write() as tx:
        tx.add("events","fixture-candidate",{"at":NOW-75*DAY,"kind":"synthetic"})
        tx.add("events","fixture-held",{"at":NOW-75*DAY,"kind":"synthetic","hold":True})
        old=dict(tx.settings(),history_days=60,evidence_days=14,retention=True)
        tx.db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)",(POLICY,encode(old)))
    return old

def exercise(page,store,old,desktop=False):
    writes=[]
    def observe(req):
        if req.method!="POST" or not req.post_data:return
        try: data=json.loads(req.post_data)
        except ValueError:return
        if data.get("action")=="raw_history_days":writes.append("radio")
        if data.get("source")=="/api/ap-availability" and data.get("fields",{}).get("payload"):
            payload=json.loads(data["fields"]["payload"])
            if payload.get("action") in ("settings","preview"):writes.append("ap")
    page.on("request",observe)
    for repeat in range(2):
        open_settings_category(page,"데이터 및 백업")
        ref=page.locator("#settings-retention-reference")
        expect(ref).to_have_js_property("open",False)
        expect(ref.locator(":scope > summary")).to_contain_text("참고용")
        ref.locator(":scope > summary").press("Enter")
        panel=page.locator("#availability-retention");expect(panel).to_be_visible()
        expect(panel.get_by_label("장애 이력 보존일")).to_have_value("60")
        expect(panel.get_by_label("상세 진단 보존일")).to_have_value("14")
        expect(panel.get_by_label("장애 이력 보존일")).to_be_disabled()
        expect(panel.get_by_label("상세 진단 보존일")).to_be_disabled()
        expect(panel).to_contain_text("자동 정리하지 않습니다")
        expect(panel.get_by_label("장애 데이터 자동 정리")).to_have_count(0)
        expect(panel.get_by_role("button",name="AP 보관 정책 저장")).to_have_count(0)
        expect(panel.get_by_role("button",name="정리 미리보기")).to_have_count(0)
        if desktop:
            primary=page.locator("#settings-storage-details")
            if primary.is_visible() and not primary.evaluate("node=>node.open"):
                primary.locator(":scope > summary").click()
            expect(page.locator("#raw-history-policy-reference")).to_contain_text("14일")
            expect(page.locator("#raw-history-options, #save-raw-history-days")).to_have_count(0)
            expect(page.locator("#local-manual-history")).to_be_visible()
        page.reload()
    page.remove_listener("request",observe)
    assert writes==[],writes
    with store.stability.read() as tx:
        assert tx.settings()==old
        assert tx.get("events","fixture-candidate") and tx.get("events","fixture-held")


def main():
    exe=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        desktop_state=root/"desktop"
        RawHistoryChoice(desktop_state).set(14)
        with Store(root/"deskstore") as store,server(desktop_state) as (url,key,devices),pw.chromium.launch(executable_path=exe) as browser:
            old=seed_legacy(store)
            diag=devices.operations.diagnostics
            view=DiagnosticView(store,lambda:NOW)
            fixture=SimpleNamespace(engine=SimpleNamespace(store=store,workers={}),
                                    maintenance=SimpleNamespace(maintenance=SimpleNamespace(hold_reason=None)))
            with patch.object(diag,"view",return_value=view),patch.object(diag,"_runtime",fixture),patch.object(diag,"check_ready",return_value=None):
                page=browser.new_page();page.goto(url+"#settings="+key)
                exercise(page,store,old,True)
                assert devices.raw_history_choice.get()==14 and not devices.monitor.requests
        with Store(root/"svcstate"/"data") as store:
            old=seed_legacy(store)
            with service_fixture(root/"https",DiagnosticView(store,lambda:NOW)) as (url,cert),pw.chromium.launch(
                    executable_path=exe,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                for role in ("admin","operator"):
                    page=browser.new_page();login(page,url,role)
                    exercise(page,store,old)
    print("Retained historical policy read-only across Desktop/HTTPS admin/operator; no legacy automatic cleanup requests or deleted rows")

if __name__=="__main__":main()
