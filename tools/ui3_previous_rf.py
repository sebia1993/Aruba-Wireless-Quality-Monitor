"""Verify the bounded historical comparison through loopback Desktop and HTTPS."""
from tools.ui3_routes import open_ap_mode
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.storage import Store, day_start
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture

ROUTE = "/api/rf/previous-comparison"


def history_fixture(store):
    now = day_start("20261214")+10*3600  # Monday, 10:00 KST.
    samples, controllers, tokens = [], {}, []
    for i in (1, 2):
        slot = f"WLC-{i}"
        ap = f"fixture:02:00:00:00:00:{i:02x}"
        rid = ap+":0"
        for back, util in ((3*86400, 30), (86400, 19), (0, 0)):
            samples.append(Radio(rid, ap, f"Fixture AP {i}", slot, "5GHz", 44, now-back,
                                 util, 2, -94, 0, source="aos8-cli-unvalidated"))
        controllers[slot] = {"strict_fresh":True, "identified_count":1, "unidentified_count":0,
                             "raw_service_count":1, "db_status":"committed", "last_db_commit_at":now,
                             "pipeline":{"connected":True,"generation":1,"radio_worker_instance":f"fixture-{i}",
                                "commands":{RADIO_COMMAND:{"status":"success", "last_success_at":now,
                                           "last_success_generation":1, "sample_interval":60, "scheduled_interval":60}}}}
        tokens.append(rid)
    store.save_batch(samples)
    view = DiagnosticView(store, lambda: now, selected_controllers=tuple(controllers))
    view.publish({"radio_observation":{"controllers":controllers}}, [(rid,now) for rid in tokens])
    return view, [view.token(rid) for rid in tokens]


def validate(page, desktop, tokens):
    checks = page.evaluate("""async ({route, desktop, tokens}) => {
      const h={"X-AWQM-View":document.body.dataset.sessionView};
      async function call(query, headers=h) {
        const path=route+query;
        const r=desktop?await AwqmUnified.localResponse(path):await fetch(path,{headers});
        return {code:r.status, cache:r.headers.get("cache-control"), value:await r.json()};
      }
      const one="?id="+tokens[0]+"&policy=yesterday";
      const other="?id="+tokens[1]+"&policy=yesterday";
      return [await call(one),await call(other),await call(one+"&id="+tokens[1]),
              await call(one+"&controller=WLC-2"),await call(one.replace("yesterday","invalid")),
              desktop?null:await call(one,{})];
    }""",{"route":ROUTE,"desktop":desktop,"tokens":tokens})
    first, second, *invalid = checks
    assert first["code"] == 200 and first["cache"] == "no-store", first
    assert first["value"]["metrics"]["utilization"]["delta"] == -19, first
    assert second["code"] == 200 and second["value"] == {"status":"current_unavailable"}, second
    assert [i["code"] for i in invalid[:3]] == [400,400,400], invalid
    if not desktop:
        assert invalid[3]["code"] == 403, invalid


def validate_drawer(page, view, tokens):
    page.set_default_timeout(7000)
    with patch.object(view, "previous_rf", wraps=view.previous_rf) as observed:
        page.locator('#nav [data-view="observations"]').click()
        open_ap_mode(page, "radios")
        page.locator('table[data-column-schema="obs-radios"]').get_by_role("button", name="Fixture AP 1", exact=True).click()
        panel = page.locator("#radio-previous-rf")
        y = panel.get_by_role("button", name="어제 동시간대", exact=True)
        weekday = panel.get_by_role("button", name="직전 평일 동시간대", exact=True)
        expect(y).to_be_visible()
        observed.assert_not_called()
        y.click()
        expect(panel).to_contain_text("-19 %p")
        expect(panel).to_contain_text("KST")
        expect(panel).to_contain_text("0 %")
        expect(panel).to_contain_text("0 대")
        assert observed.call_count == 1
        weekday.click()
        expect(panel).to_contain_text("-30 %p")
        assert observed.call_count == 2
        assert observed.call_args.kwargs["previous_weekday"] is True
        assert observed.call_args.args == (tokens[0],)
        with patch.object(view, "previous_rf", return_value={
            "status":"observed", "current_at":1, "target_at":1, "baseline_at":1,
            "metrics":{"utilization":{"previous":99,"current":100,"delta":1}},
        }):
            y.click()
            expect(panel).to_contain_text("다시 열어")
            expect(panel.locator("table")).to_have_count(0)
        page.keyboard.press("Escape")
        expect(panel).to_have_count(0)


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        with Store(root/"records") as store:
            view, tokens = history_fixture(store)
            with server(root/"desktop") as (base, token, devices), pw.chromium.launch() as browser:
                devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
                with patch.object(devices.operations.diagnostics,"view",return_value=view):
                    page = browser.new_page()
                    page.goto(base+"#settings="+token)
                    page.wait_for_function("typeof AwqmUnified?.localResponse === 'function'")
                    validate(page,True,tokens)
                    validate_drawer(page,view,tokens)
                assert not devices.monitor.requests
            targets = [SimpleNamespace(id="WLC-1",ip="192.0.2.1")]
            with service_fixture(root/"service",view,service_targets=targets) as (url,cert), pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)],
            ) as browser:
                page = browser.new_page()
                assert page.goto(url+ROUTE+"?id="+tokens[0]+"&policy=yesterday").status == 401
                login(page,url,"operator")
                validate(page,False,tokens)
                validate_drawer(page,view,tokens)
    print("Previous RF PASS: Desktop/HTTPS no-store; registered scope and explicit strict request")


if __name__=="__main__":
    main()
