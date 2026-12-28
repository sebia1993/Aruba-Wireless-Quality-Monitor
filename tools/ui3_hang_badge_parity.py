"""Read-only Desktop and authenticated HTTPS comparison on isolated Hang fixtures."""
from contextlib import ExitStack
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture, login
from tools.ui3_hang_validation import service_server
from awqm.service_config import set_hang_pilot


def seed(root):
    root.mkdir()
    view=fixture(root)
    set_hang_pilot(root, True)
    ap="fixture:02:00:00:00:00:01"
    now=int(time.time())-10
    def event(name, stage, reason, *, quality="OBSERVED", close=None):
        view.store.hang.record_observation(dict(
            ap_key=ap, owner_wlc_ip="192.0.2.2", observation_quality=quality,
            entry_reason=reason, stage=stage, source_cmd="synthetic",
            run_id=name, observed_utc=now+len(name)-(3600 if name.startswith("old") else 0), close_reason=close,
        ))
    return view, event


def page_json(page, path, desktop):
    value=page.evaluate("""async ([path,desktop])=>{
        const reply=desktop ? await AwqmUnified.localResponse(path) :
          await fetch(path,{headers:{"X-AWQM-View":document.body.dataset.sessionView}});
        return [reply.status,await reply.json()];
    }""",[path,desktop])
    assert value[0]==200, (path,value)
    return value[1]


def verify(page, desktop, write_fixture):
    # A decline in client count alone is not sufficient for a sustained badge.
    same_rows = {}
    for scenario,stage,reason,quality,close,expected in (
        ("old","SUSTAINED","H04_RADIO_ERROR","OBSERVED",None,None),
        ("a","SUSTAINED","H03_CLIENT_ANOMALY","OBSERVED",None,None),
        ("aa","SUSTAINED","H04_RADIO_ERROR","OBSERVED",None,"SUSTAINED"),
        ("aaa","SUSTAINED",None,"UNKNOWN",None,None),
        ("aaaa","RECOVERED",None,"OBSERVED","RECOVERED_OBSERVED",None),
    ):
        if scenario=="a":
            write_fixture("oldclose","RECOVERED",None,close="RECOVERED_OBSERVED")
        write_fixture(scenario,stage,reason,quality=quality,close=close)
        pts=page_json(page,"/api/observations/aps?page=1&size=200",desktop)
        rad=page_json(page,"/api/radios?page=1&size=100&q=",desktop)
        noc=page_json(page,"/api/operations/overview",desktop)
        assert pts.get("hang_observation") and rad.get("hang_observation"), (pts.keys(),rad.keys())
        for label,table in (("physical",pts),("radio",rad)):
            if label not in same_rows:
                same_rows[label]={row["id"] for row in table["rows"]
                                  if row.get("hang_status",{}).get("last_valid_utc") is not None}
            found=[row["hang_status"] for row in table["rows"] if row["id"] in same_rows[label]]
            assert len(found)==(1 if label=="physical" else 2),(label,scenario,found)
            if scenario=="aaa":
                assert all(s["quality"]=="UNKNOWN" for s in found),found
            assert all(s["badge"]==expected for s in found),(label,scenario,found)
        if scenario=="aa":
            marker=next(r["maintenance_id"] for r in pts["rows"] if r["id"] in same_rows["physical"])
            for path in ("/api/observations/aps?page=1&size=200", "/api/radios?page=1&size=100&q="):
                marked=page_json(page,path+"&maintenance="+marker,desktop)
                original=rad if "/radios" in path else pts
                assert [r["id"] for r in marked["rows"]]==[r["id"] for r in original["rows"]]
                affected=[r for r in marked["rows"] if r["id"] in same_rows["radio" if "/radios" in path else "physical"]]
                assert len(affected)==(2 if "/radios" in path else 1), (path,affected)
                assert all(not r.get("maintenance_active") and r["hang_status"]["badge"]==expected
                           for r in affected), (path,affected)
            elsewhere=page_json(page,"/api/observations/aps?page=1&size=200&controller=WLC-2",desktop)
            assert not any(r.get("hang_status",{}).get("badge") for r in elsewhere["rows"]),elsewhere
        assert sum(group["suspected"] for group in noc["hang_groups"])==int(bool(expected)),(scenario,noc["hang_groups"])


def main():
    with ExitStack() as stack:
        root=Path(stack.enter_context(TemporaryDirectory()))
        local=root/"desktop"
        view, advance=seed(local)
        stack.callback(view.store.close)
        url,token,devices=stack.enter_context(server(local))
        devices.operations.diagnostics._view=view
        pw=stack.enter_context(sync_playwright())
        exe=os.environ.get("AWQM_TEST_CHROMIUM")
        browser=stack.enter_context(pw.chromium.launch(executable_path=exe))
        page=browser.new_page()
        page.goto(url+"#settings="+token)
        verify(page,True,advance)
        assert not devices.monitor.requests
        hosted, advance=seed(root/"service")
        stack.callback(hosted.store.close)
        url,key=stack.enter_context(service_server(root/"service",hosted))
        browser=stack.enter_context(pw.chromium.launch(executable_path=exe,args=["--ignore-certificate-errors-spki-list="+key]))
        page=browser.new_page()
        login(page,url,"operator")
        verify(page,False,advance)
    print("Desktop and authenticated HTTPS: same-scope AP/Radio/NOC parity; stale evidence, maintenance, disjoint controller, departure, unknown and recovery; zero device calls")


if __name__=="__main__":
    main()
