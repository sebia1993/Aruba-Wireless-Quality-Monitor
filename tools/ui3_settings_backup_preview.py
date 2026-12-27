"""Synthetic browser coverage for the read-only settings backup preview."""
import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view
from tools.ui3_routes import open_settings_category


def check(page):
    from tools.ui3_routes import open_settings_backup
    open_settings_backup(page)
    panel = page.locator("#operator-backup-preview")
    expect(panel).to_be_visible(timeout=5000)
    requests = []
    page.on("request", lambda req: requests.append(req) if req.method != "GET" else None)
    page.evaluate("""() => {
        const body=document.body.dataset;
        const role=document.getElementById("role").dataset.role;
        const desktop=window.AwqmUnified.desktop;
        const key=window.AwqmUnified.operatorViewPrefsKey(desktop?"desktop":body.preferenceScope,desktop?"desktop":role);
        if (!key) throw new Error("Missing display preferences for active role");
        localStorage.setItem(key,JSON.stringify({theme:"light",drawerWidth:420,view:"observations",sort:"name",
          controller:"NO-ECHO-WLC",password:"NO-ECHO-SECRET",thresholdAudit:[{event:"saved",at:1}]}));
    }""")
    baseline = page.evaluate("JSON.stringify({...localStorage})")
    export_button = panel.get_by_role("button", name="화면 설정 백업 다운로드")
    expect(export_button).to_be_visible(timeout=5000)
    with page.expect_download() as result:
        export_button.click()
    download = result.value
    assert download.suggested_filename == "AWQM-display-settings.json"
    exported = download.path().read_bytes()
    assert json.loads(exported) == {"version": 1, "settings": {"display": {"theme": "light", "drawerWidth": 420}}}
    assert b"NO-ECHO" not in exported and b"thresholdAudit" not in exported
    assert page.evaluate("JSON.stringify({...localStorage})") == baseline
    file_input = panel.get_by_label("설정 백업 JSON 파일")
    file_input.set_input_files({"name": download.suggested_filename, "mimeType": "application/json", "buffer": exported})
    expect(panel).to_contain_text("변경할 설정이 없습니다.")
    file_input = panel.get_by_label("설정 백업 JSON 파일")
    picker = panel.get_by_label("미리보기 방식")
    expect(page.locator("html")).to_have_attribute("data-row-density", "compact")
    restore_display = b'{"version":1,"settings":{"display":{"density":"roomy","font":"lg"}}}'
    file_input.set_input_files({"name": "DO-NOT-ECHO.json", "mimeType": "application/json",
                               "buffer": restore_display})
    expect(panel).to_contain_text("표 행 간격")
    expect(panel).to_contain_text("글꼴 크기")
    expect(panel).to_contain_text("저장되지")
    picker.select_option("replace")
    expect(panel).to_contain_text("글꼴 크기")
    assert page.evaluate("JSON.stringify({...localStorage})") == baseline
    apply = panel.get_by_role("button", name="이 브라우저에 적용")
    expect(apply).to_be_enabled(timeout=5000)
    apply.click()
    dialog = page.get_by_role("dialog", name="화면 설정 복원 확인")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="취소").click()
    assert page.evaluate("JSON.stringify({...localStorage})") == baseline
    picker.select_option("merge")
    apply.click()
    page.evaluate("""() => {
        const key=Object.keys(localStorage).find(k=>k.startsWith("awqm_ui_prefs_v1-"));
        const value=JSON.parse(localStorage.getItem(key));value.drawerWidth=500;
        localStorage.setItem(key,JSON.stringify(value));
    }""")
    dialog.get_by_role("button", name="적용", exact=True).click()
    expect(panel).to_contain_text("설정이 바뀌었습니다")
    expect(page.locator("html")).to_have_attribute("data-row-density", "compact")
    file_input.set_input_files({"name": "restore.json", "mimeType": "application/json",
                               "buffer": restore_display})
    expect(apply).to_be_enabled()
    apply.click()
    dialog.get_by_role("button", name="적용", exact=True).click()
    expect(page.locator("#notice")).to_contain_text("이 브라우저의 화면 설정을 복원했습니다.")
    expect(page.locator("html")).to_have_attribute("data-row-density", "roomy")
    after = page.evaluate("""() => JSON.parse(localStorage.getItem(Object.keys(localStorage).find(k=>k.startsWith("awqm_ui_prefs_v1-"))))""")
    assert after["theme"] == "light" and after["drawerWidth"] == 500 and after["sort"] == "name"
    assert after["font"] == "lg" and after["density"] == "roomy" and after["thresholdAudit"] == [{"event":"saved","at":1}]
    file_input.set_input_files({"name": "invalid.json", "mimeType": "application/json",
                               "buffer": b'{"version":1,"settings":{"display":{"password":"NO-ECHO-MARKER"}}}'})
    expect(panel).to_contain_text("지원되는 설정 백업 파일이 아닙니다.")
    expect(panel).not_to_contain_text("NO-ECHO-MARKER")
    expect(panel.locator("table")).to_have_count(0)
    base_filter = "share=1&view=observations&tab=ap&band="
    old_presets = [{"name": "업무 시간", "filter": base_filter+"5GHz"}]
    page.evaluate("""old => {
        const key=Object.keys(localStorage).find(k=>k.startsWith("awqm_ui_prefs_v1-"));
        localStorage.setItem(key.replace("awqm_ui_prefs_v1-","awqm_filter_presets_v1-"),JSON.stringify(old));
        localStorage.setItem("awqm_filter_presets_v1-other-role",JSON.stringify([{name:"PRIVATE-OTHER"}]));
    }""", old_presets)
    with page.expect_download(timeout=5000) as result:
        panel.get_by_role("button", name="필터 프리셋만 백업 다운로드").click(timeout=5000)
    download = result.value
    assert download.suggested_filename == "AWQM-filter-presets.json"
    assert json.loads(download.path().read_bytes()) == {"version": 1, "settings": {"presets": old_presets}}
    changed = [{"name": "업무 시간", "filter": base_filter+"2.4GHz"},
               {"name": "추가 보기", "filter": base_filter+"6GHz"}]
    file_input.set_input_files({"name": download.suggested_filename, "mimeType": "application/json",
                               "buffer": json.dumps({"version":1,"settings":{"presets":changed}}).encode()})
    expect(panel.locator("table")).to_contain_text("필터 프리셋")
    before_url=page.url
    apply.click()
    dialog.get_by_role("button", name="적용", exact=True).click()
    expect(page.locator("#notice")).to_contain_text("이 브라우저의 필터 프리셋을 복원했습니다.")
    actual = page.evaluate("""() => {
        const viewKey=Object.keys(localStorage).find(k=>k.startsWith("awqm_ui_prefs_v1-"));
        return {current:JSON.parse(localStorage.getItem(viewKey.replace("awqm_ui_prefs_v1-","awqm_filter_presets_v1-"))),
          other:JSON.parse(localStorage.getItem("awqm_filter_presets_v1-other-role")),
          view:JSON.parse(localStorage.getItem(viewKey))};
    }""")
    assert actual["current"] == old_presets + changed[1:]
    assert actual["other"] == [{"name":"PRIVATE-OTHER"}] and actual["view"] == after
    assert page.url == before_url
    assert not [r for r in requests if "NO-ECHO-MARKER" in (r.post_data or "")
                or urlsplit(r.url).path.endswith("/settings-backup")]


def check_desktop_tables(page, devices):
    profile=devices.profiles
    unaffected={"version":1,"order":["id","model"],"hidden":["model"]}
    legacy_ap={"version":1,"order":["clients","ap"],"hidden":[]}
    profile.set_display_preferences({"columns":{"diagnostic-captures":unaffected,"obs-ap":legacy_ap}})
    panel=page.locator("#operator-backup-preview")
    button=panel.get_by_role("button",name="관측 표만 백업 다운로드")
    expect(button).to_be_visible(timeout=5000)
    with page.expect_download(timeout=5000) as pending:
        button.click()
    download=pending.value
    assert download.suggested_filename=="AWQM-observation-columns.json"
    value=json.loads(download.path().read_bytes())
    assert set(value["settings"]["columns"])=={"obs-ap"}
    ap=value["settings"]["columns"]["obs-ap"]
    assert ap["order"][:2]==["clients","ap"]
    ap["hidden"]=[key for key in ap["hidden"] if key!="model"]
    data={"name":download.suggested_filename,"mimeType":"application/json","buffer":json.dumps(value).encode()}
    picker=panel.get_by_label("설정 백업 JSON 파일")
    mode=panel.get_by_label("미리보기 방식")
    mode.select_option("replace")
    picker.set_input_files(data)
    expect(panel.locator("table")).to_contain_text("관측 표")
    apply=panel.get_by_role("button",name="이 데스크톱에 적용")
    apply.click()
    dialog=page.get_by_role("dialog",name="관측 표 복원 확인")
    profile.set_display_preferences({"collapsed":True})
    dialog.get_by_role("button",name="적용",exact=True).click()
    expect(panel).to_contain_text("다른 창에서")
    assert profile.display_preferences()["columns"]["obs-ap"]==legacy_ap
    picker.set_input_files(data)
    expect(apply).to_be_enabled()
    apply.click()
    dialog.get_by_role("button",name="적용",exact=True).click()
    expect(page.locator("#notice")).to_contain_text("관측 표 설정을 복원했습니다.")
    actual=profile.display_preferences()
    assert actual["columns"]["obs-ap"]==ap
    assert actual["columns"]["diagnostic-captures"]==unaffected and actual["collapsed"] is True


def check_service_column_store(page):
    result = page.evaluate("""async () => {
      const store=window.AwqmDiagnosticDom.serviceColumnBackup;
      const key="awqm-columns-v1-"+document.body.dataset.preferenceScope;
      const generic={version:1,order:["label","status"],hidden:["status"]};
      const legacy={version:1,order:["clients","ap"],hidden:[]};
      localStorage.setItem(key,JSON.stringify({"diagnostic-captures":generic,"obs-ap":legacy}));
      localStorage.setItem(key+":diagnostic-captures",JSON.stringify(generic));
      localStorage.setItem("awqm-columns-v1-other:obs-ap",JSON.stringify(legacy));
      const before=await store.backupColumns();
      const next=structuredClone(before.columns["obs-ap"]);
      next.order.reverse();
      const wlc={version:1,order:["wlc","name","role","ssh","resources","membership","apload","clients","radio","schedule"],hidden:["schedule"]};
      let multi=false, stale=false, invalid=false;
      try { await store.restoreColumns({...before.columns,"obs-ap":next,"obs-wlc":wlc},before.revision); }
      catch { multi=true; }
      localStorage.setItem(key+":obs-ap",JSON.stringify(legacy));
      try { await store.restoreColumns({"obs-ap":next},before.revision); } catch { stale=true; }
      const fresh=await store.backupColumns();
      const malformed=structuredClone(next);malformed.hidden.push("ap");
      try { await store.restoreColumns({"obs-ap":malformed},fresh.revision); } catch { invalid=true; }
      const restored=await store.restoreColumns({"obs-ap":next},fresh.revision);
      let unauthorized=false;
      const realCheck=window.awqmCheckSession;
      window.awqmCheckSession=async()=>false;
      try { await store.backupColumns(); } catch { unauthorized=true; }
      finally{window.awqmCheckSession=realCheck;}
      const after=await store.backupColumns();
      return {multi,stale,invalid,unauthorized,restored,result:after.columns["obs-ap"],next,
        legacy:JSON.parse(localStorage.getItem(key))["obs-ap"],
        unrelated:JSON.parse(localStorage.getItem(key+":diagnostic-captures")),
        other:JSON.parse(localStorage.getItem("awqm-columns-v1-other:obs-ap"))};
    }""")
    assert all(result[key] for key in ("multi", "stale", "invalid", "unauthorized"))
    assert result["restored"] == {"ok": True, "changed": True}
    assert result["result"] == result["next"]
    assert result["legacy"] == result["other"] == {"version":1,"order":["clients","ap"],"hidden":[]}
    assert result["unrelated"] == {"version":1,"order":["label","status"],"hidden":["status"]}


def check_service_table_ui(page):
    panel=page.locator("#operator-backup-preview")
    button=panel.get_by_role("button", name="관측 표만 백업 다운로드")
    with page.expect_download(timeout=5000) as result:
        button.click(timeout=5000)
    download=result.value
    assert download.suggested_filename=="AWQM-observation-columns.json"
    data=json.loads(download.path().read_bytes())
    assert set(data["settings"]["columns"]) == {"obs-ap"}
    columns=data["settings"]["columns"]
    columns["obs-ap"]["order"].reverse()
    columns["obs-wlc"]={"version":1,"order":["wlc","name","role","ssh","resources","membership","apload","clients","radio","schedule"],"hidden":["schedule"]}
    file_input=panel.get_by_label("설정 백업 JSON 파일")
    file_input.set_input_files({"name":"tables.json","mimeType":"application/json","buffer":json.dumps(data).encode()})
    panel.get_by_label("미리보기 방식").select_option("replace")
    selector=panel.get_by_label("복원할 관측 표")
    expect(selector).to_be_visible()
    apply=panel.get_by_role("button",name="이 브라우저에 관측 표 적용")
    expect(apply).to_be_disabled()
    selector.select_option("obs-ap")
    expect(apply).to_be_enabled()
    apply.click()
    dialog=page.get_by_role("dialog",name="관측 표 복원 확인")
    expect(dialog).to_contain_text("AP")
    page.evaluate("""() => {
      const key="awqm-columns-v1-"+document.body.dataset.preferenceScope+":obs-ap";
      const value=JSON.parse(localStorage.getItem(key));
      value.hidden=value.hidden.includes("model")?value.hidden.filter(x=>x!=="model"):[...value.hidden,"model"];
      localStorage.setItem(key,JSON.stringify(value));
    }""")
    dialog.get_by_role("button",name="적용",exact=True).click()
    expect(panel).to_contain_text("다른 창에서 표 또는 화면 설정이 바뀌었습니다.")
    expect(apply).to_be_disabled()
    file_input.set_input_files({"name":"tables.json","mimeType":"application/json","buffer":json.dumps(data).encode()})
    selector.select_option("obs-ap")
    apply.click()
    dialog.get_by_role("button",name="적용",exact=True).click()
    expect(page.locator("#notice")).to_contain_text("관측 표 설정을 복원했습니다.")
    actual=page.evaluate("""() => {
      const key="awqm-columns-v1-"+document.body.dataset.preferenceScope;
      return {ap:JSON.parse(localStorage.getItem(key+":obs-ap")),wlc:localStorage.getItem(key+":obs-wlc"),
        generic:JSON.parse(localStorage.getItem(key+":diagnostic-captures"))};
    }""")
    assert actual["ap"]==columns["obs-ap"] and actual["wlc"] is None
    assert actual["generic"]=={"version":1,"order":["label","status"],"hidden":["status"]}


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        with server(root/"desktop") as (base, token, devices), pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page = browser.new_page(viewport={"width": 390, "height": 840})
            page.goto(base+"#settings="+token)
            check(page)
            check_desktop_tables(page,devices)
        with service_fixture(root/"service", synthetic_view(root/"records")) as (base, cert), pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"), args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as browser:
            for role in ("admin", "operator"):
                page = browser.new_page()
                login(page, base, role)
                check(page)
                check_service_column_store(page)
                check_service_table_ui(page)
    print("Desktop and HTTPS admin/operator settings backup preview PASS")


if __name__ == "__main__":
    main()
