"""Synthetic Desktop layout backed by real approved show-switches parsing."""
import argparse
from itertools import permutations
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from awqm.cli_response import CliReply, ReceiveEvidence
from awqm.mm_collection import Grant, SWITCHES, parse_status
from tools.desktop_http_fixture import server
from tools.ui3_incident_rf_filters import sample_view


def roster(mm, peer, expected, included, *, standby):
    addresses=tuple(w.host for w in expected)
    lines=[(mm.host,"standby" if standby else "conductor"),(peer.host,"conductor" if standby else "standby")]
    lines.extend((w.host,"MD") for w in included)
    body="\n".join(["All Switches","------------","IP Address          Type          Status",
        "----------          ----          ------"]+[f"{ip:20}{role:14}up" for ip,role in lines]+
        [f"Total Switches: {len(lines)}"])
    receipt=ReceiveEvidence(SWITCHES,source="ssh",sequence=1,received_bytes=len(body),
                            prompt_status="matched",echo_status="matched")
    membership={}
    _,rows=parse_status(Grant(SWITCHES,180,addresses,3600,mm.host),CliReply(body,receipt),membership=membership)
    assert set(membership["members"])=={w.host for w in included}
    at=time()
    return dict(membership,approved=addresses,observed_at=at,valid_until=at+180,
                states={r["member"]:r["state"] for r in rows if r["member"] in membership["members"]})


def publish_clusters(view, groups):
    at=int(view.clock())
    view.publish({"cluster":{
        "nodes":[{"controller":d.id,"state":"connected_observed","role":"leader" if i==0 else "member",
                  "observed_at":at} for rows in groups for i,d in enumerate(rows)],
        "links":[{"from":a.id,"to":b.id,"state":"CONNECTED","observed_at":at}
                 for rows in groups for a,b in permutations(rows,2)],
    }},current=[])


def run(output):
    with TemporaryDirectory() as home, sync_playwright() as pw:
        root=Path(home)
        with server(root/"desktop") as (url,token,devices):
            p=devices.profiles
            p.configure_shared("fixture","fixture-only",False,[f"192.0.2.{n}" for n in range(1,11)])
            a,b,*w=p.list()
            for mm in (a,b):p.set_device_role(mm,"mm")
            view=sample_view(root/"samples")
            publish_clusters(view,[w[:4],w[4:]])
            launch={"executable_path":item} if (item:=os.environ.get("AWQM_TEST_CHROMIUM_PATH")) else {}
            with patch.object(devices.operations.diagnostics,"view",return_value=view), pw.chromium.launch(**launch) as browser:
                page=browser.new_page(viewport={"width":1366,"height":768})
                errors=[]
                page.on("pageerror",lambda error:errors.append(str(error)))
                page.goto(url+"#settings="+token)
                area=page.locator(".wlc-management-area")
                expect(area).to_have_count(0)
                expect(page.locator(".mm-section")).to_contain_text("관리 영역 확인 대기")
                for mm,peer in ((a,b),(b,a)):
                    assert p.record_management_roster(mm,roster(mm,peer,w,w,standby=mm is b),Event())
                page.reload()
                expect(area).to_have_count(1)
                expect(area.locator(".controller-card")).to_have_count(10)
                lc=area.locator('[data-type="cluster"]')
                expect(lc).to_have_count(2)
                for i, expected in enumerate((w[:4],w[4:])):
                    expect(lc.nth(i).locator(".wlc-summary")).to_contain_text("피어 확인 6/6")
                    ids=lc.nth(i).locator(".controller-card").evaluate_all("items=>items.map(c=>c.dataset.controller)")
                    assert set(ids)=={row.id for row in expected}
                toggle=area.locator(".wlc-management-toggle")
                unfold=lc.first.locator(".wlc-group-toggle")
                unfold.click()
                expect(area.locator(".controller-card:visible")).to_have_count(6)
                toggle.focus()
                toggle.press("Enter")
                expect(area.locator(".controller-card:visible")).to_have_count(0)
                toggle.press("Space")
                expect(area.locator(".controller-card:visible")).to_have_count(6)
                unfold.click()
                expect(area.locator(".controller-card:visible")).to_have_count(10)
                for width,height in ((1366,768),(1920,1080),(800,1280),(390,844)):
                    page.set_viewport_size({"width":width,"height":height})
                    expect(area).to_be_visible()
                    fits=lc.evaluate_all("""nodes=>{
                        const [a,b]=nodes.map(n=>n.getBoundingClientRect());
                        return [document.documentElement.scrollWidth<=innerWidth+1,a.right<=b.left,a.bottom<=b.top];
                    }""")
                    assert fits[0] and fits[1 if width>900 else 2], (width,fits)
                    if output:page.screenshot(path=str(output/f"desktop-{width}.png"))
                assert p.record_management_roster(b,roster(b,a,w,w[:-1],standby=True),Event())
                page.reload()
                expect(area.locator(".wlc-management-state")).to_contain_text("목록 충돌")
                details=area.locator(".wlc-management-evidence")
                details.locator("summary").click()
                expect(details.locator("tbody tr")).to_have_count(8)
                row=details.locator("tbody tr").filter(has=page.get_by_role("rowheader",name=w[-1].id,exact=True))
                expect(row.get_by_role("cell").nth(0)).not_to_have_text("미확인")
                col=details.get_by_role("columnheader",name=b.id,exact=True).evaluate("n=>n.cellIndex")
                expect(row.get_by_role("cell").nth(col-1)).to_contain_text("승인 범위의 완전한 목록에 없음")
                expect(details.get_by_text("승인 범위의 완전한 목록에 없음",exact=False)).to_have_count(1)
                assert not devices.monitor.requests and not errors, errors
                page.close()
    print("Desktop verified: pending, approved 2+8 with independent LC 4+4, folds, widths, and exact conflict row.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.output:args.output.mkdir(parents=True,exist_ok=True)
    run(args.output)
