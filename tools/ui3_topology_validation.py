"""Exercise the production WLC renderer with deterministic synthetic inventories."""
import argparse
import json
import re
import math
from itertools import combinations
from pathlib import Path
from time import time

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "awqm" / "static"


def fixture(sizes):
    rows, edges = [], []
    for i, n in enumerate(sizes):
        ids = [f"WLC-{len(rows) + j + 1:02d}" for j in range(n)]
        for j, cid in enumerate(ids):
            item = {"id": cid, "hostname": "Synthetic-" + cid, "hostname_status": "confirmed",
                    "status": "정상 관측", "matches_filter": bool(j), "cpu": j * 8,
                    "resource_collection": {"memory_status": "not_collected", "cpu_status": "observed"}}
            if n == 2:
                item["display_group"] = {"type": "ha", "id": str(i), "name": f"HA {i + 1}",
                                         "role": "Standby" if not j else "Active"}
            elif n > 2:
                item["membership"] = {"role": "leader" if j == n - 1 else "member", "state": "connected_observed"}
            rows.append(item)
        if n > 2:
            edges.extend({"from": a, "to": b, "state": "connected_observed", "observed_at": 1800000000}
                         for a, b in combinations(ids, 2))
    return {"available": True, "controllers": rows,
            "topology": {"links": edges, "filter_active": True,
                         "matching_controllers": [r["id"] for r in rows if r["matches_filter"]]}}


def validate(page, sizes):
    data = fixture(sizes)
    page.evaluate("""data => {
        window.snapshot = data;
        const ui = window.AwqmUnified;
        document.getElementById('content').replaceChildren(ui.controllers(data, (id, row) => {
            document.getElementById('evidence').replaceChildren(ui.controllerDetail(row,data));
        }));
    }""", data)
    cards = page.locator(".controller-card")
    expect(cards).to_have_count(sum(sizes))
    if not sizes:
        expect(page.locator("#content")).to_contain_text("장비 등록")
        return
    result = page.evaluate("""() => {
      const groups = [...document.querySelectorAll('.wlc-group')];
      const rects = groups.map(el => el.getBoundingClientRect());
      const items = [...document.querySelectorAll('.controller-card')];
      const overlap = (a,b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
      return {
        fits:document.documentElement.scrollWidth <= innerWidth + 1 &&
          items.every(el => [...el.children].every(line => line.scrollWidth <= line.clientWidth + 1 &&
            line.getBoundingClientRect().right <= el.getBoundingClientRect().right &&
            line.getBoundingClientRect().bottom <= el.getBoundingClientRect().bottom) &&
            el.querySelector('.wlc-host-line strong').clientWidth > 8 &&
            el.querySelectorAll(':scope > .cmd-status-bar[role=button]').length === 1 &&
            el.querySelector('.wlc-values').textContent.includes('MEM 미수집') &&
            el.querySelectorAll(':scope > .wlc-card-summary').length === 1),
        documentFits:document.documentElement.scrollWidth <= innerWidth+1,
        geometry:items.map(el=>({scope:el.dataset.controller, width:el.getBoundingClientRect().width,
            hostnameWidth:el.querySelector('.wlc-host-line strong').clientWidth,
            values:el.querySelector('.wlc-values').textContent,
            children:[...el.children].map(line=>({name:line.className,
                overflow:line.scrollWidth-line.clientWidth,
                right:line.getBoundingClientRect().right-el.getBoundingClientRect().right,
                bottom:line.getBoundingClientRect().bottom-el.getBoundingClientRect().bottom}))})),
        disjoint:rects.every((a,i) => rects.slice(i+1).every(b => !overlap(a,b))),
        layout:groups.map((el,i) => {
          const nodes=[...el.querySelectorAll('.controller-card')];
          return {type:el.dataset.type, size:nodes.length, height:rects[i].height, width:rects[i].width,
                  roles:nodes.map(n=>n.querySelector('.wlc-role').textContent),
                  columns:nodes.filter(n=>n.offsetTop===nodes[0].offsetTop).length};
        })
      };
    }""")
    assert result["fits"] and result["disjoint"], (result, page.viewport_size)
    standard = {g["height"] for g in result["layout"] if g["size"] <= 4}
    assert len(standard) <= 1, result
    for group in result["layout"]:
        if group["type"] == "cluster":
            assert group["roles"] == ["Member"]*(group["size"]-1) + ["Leader"] and group["columns"] == 2, result
        if group["type"] == "ha":
            assert group["roles"] == ["Standby", "Active"] and group["columns"] == 1, result
    if 4 in sizes and 2 in sizes:
        widths = {g["type"]: g["width"] for g in result["layout"]}
        assert abs(widths["cluster"] - 2 * widths["ha"] - 12) < 1, result
    cards.first.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#evidence")).to_contain_text("논리 멤버십")
    if sizes[0] == 4:
        expect(page.locator("#evidence tbody tr")).to_have_count(3)


def verify_refresh(page):
    """Keep focus and order, but update the action bound to the live status bar."""
    data = fixture((4, 2))
    source = {"label": "CPU", "command": "show cpuload", "status": "not_run",
              "display_state": "scheduled", "next_due_at": 1800000000}
    data["controllers"][4].update(sources=[source], command_summary={"active": 1, "ok": 0, "scheduled": 1})
    page.evaluate("""data => {
        const ui = window.AwqmUnified;
        document.getElementById("content").replaceChildren(ui.controllers(data, () => {}));
    }""", data)
    target = page.locator('[data-controller="WLC-05"] .cmd-status-bar')
    expect(target).to_have_attribute("data-tone", "idle")
    target.focus()
    data["controllers"][0]["membership"]["role"] = "leader"
    data["controllers"][3]["membership"]["role"] = "member"
    source.update(status="permission_denied", display_state="failed", attempted_in_run=True)
    data["controllers"][4]["command_summary"] = {"active": 2, "ok": 1, "failed": 1}
    page.evaluate("""data => {
        const draft = document.createElement("div");
        draft.append(window.AwqmUnified.controllers(data, () => {}));
        window.AwqmDiagnosticDom.patchChildren(document.getElementById("content"), draft);
    }""", data)
    expect(target).to_be_focused()
    expect(target).to_have_attribute("data-tone", "issue")
    fill = target.locator(".cmd-status-fill")
    assert fill.evaluate("el => el.style.width") == "50%", "Live WLC progress did not refresh under CSP"
    order = page.locator(".controller-card").evaluate_all("cards => cards.map(c => c.dataset.controller)")
    assert order == [item["id"] for item in data["controllers"]], order
    expect(page.locator('[data-controller="WLC-01"] .wlc-role')).to_have_text("Leader")
    page.keyboard.press("Enter")
    dialog = page.locator("#awqm-cmd-diag-modal")
    expect(dialog).to_contain_text("권한 부족")
    expect(dialog).to_contain_text("수집 실패")
    page.keyboard.press("Escape")
    expect(target).to_be_focused()


def verify_cluster_rename(page):
    data = fixture((3, 2))
    # A legacy HA group can own the generated cluster ID, even with different case.
    existing = {"id": "CL-WLC-01", "type": "ha", "name": "HA",
                "members": [{"controller": "WLC-04", "role": "Active"},
                            {"controller": "WLC-05", "role": "Standby"}]}
    request = page.evaluate("""async ([data, existing]) => {
        let write;
        window.awqmDeviceApi = async req => {
            if (req.action === "display_groups") return {groups:[existing],revision:"original"};
            write = req;
        };
        const prompt = window.prompt;
        try {
            window.prompt = () => "Renamed";
            const panel = AwqmUnified.controllers(data,()=>{});
            await panel.querySelector('.cluster-rename-btn').onclick();
            return write;
        } finally {
            window.prompt = prompt;
            delete window.awqmDeviceApi;
        }
    }""", [data, existing])
    assert request["action"] == "set_display_groups" and request["revision"] == "original"
    preserved, renamed = request["groups"]
    assert preserved == existing and renamed["id"].lower() != existing["id"].lower()
    assert renamed["name"] == "Renamed" and renamed["type"] == "cluster"
    assert sorted(m["controller"] for m in renamed["members"]) == ["WLC-01", "WLC-02", "WLC-03"]


def verify_mm_scope(page):
    # A stale edge can still point to a device recently reclassified as MM.
    data = fixture((3,))
    data["controllers"][0]["device_role"] = "mm"
    page.evaluate("""data => document.getElementById('content').replaceChildren(
        AwqmUnified.controllers(data,()=>{}))""", data)
    expect(page.locator('.wlc-group[data-type=mm] .controller-card')).to_have_count(1)
    expect(page.locator('.wlc-group[data-type=cluster] .controller-card')).to_have_count(2)
    expect(page.locator('.wlc-group[data-type=cluster] .wlc-summary')).to_contain_text("피어 확인 1/1")
    for row in data["controllers"]:
        row["device_role"] = "mm"
    page.evaluate("""data => document.getElementById('content').replaceChildren(
        AwqmUnified.controllers(data,()=>{}))""", data)
    expect(page.locator('.wlc-group[data-type=mm] .controller-card')).to_have_count(3)
    expect(page.locator('.wlc-group[data-type=cluster]')).to_have_count(0)
    observed = 1800000000
    mm = data["controllers"][0]
    mm.update(collection_role="mm", command_summary={"active": 4, "ok": 3, "failed": 1},
              sources=[{"command": name, "status": "parsed", "display_state": "ok",
                        "last_success_at": observed, "success_in_run": True}
                       for name in ("show cpuload", "show memory", "show vrrp")] +
                      [{"command":"show switches", "status":"partial", "display_state":"failed",
                        "omitted_rows":1}],
              mm_details={"show vrrp": {"observed_at": observed,
                                        "rows":[{"member":1, "state":"MASTER", "admin":"ENABLED"},
                                                {"member":2, "state":"BACKUP", "admin":"ENABLED"}]},
                          "show switches": {"observed_at": observed,
                                            "rows":[{"member":"192.0.2.2", "state":"UP"},
                                                    {"member":"192.0.2.3", "state":"UNKNOWN"}]}})
    page.evaluate("""data => document.getElementById('content').replaceChildren(
        AwqmUnified.controllers(data,()=>{}))""", data)
    page.locator('.is-mm-card .cmd-status-bar').first.click()
    dialog = page.locator("#awqm-cmd-diag-modal")
    expect(dialog.locator("tbody tr")).to_have_count(4)
    expect(dialog.locator('tr[data-command="show vrrp"]')).to_contain_text("정상")
    expect(dialog).to_contain_text("VRID 2 · BACKUP")
    expect(dialog).to_contain_text("192.0.2.3 · 미확인")
    expect(dialog).not_to_contain_text("DOWN")
    dialog.get_by_role("button", name="닫기").click()


def verify_mm_role_badge(page):
    data = fixture((1,))
    row = data["controllers"][0]
    row.update(device_role="mm", running=True, group_name="테스트 지점",
               display_group={"type":"ha", "id":"mm", "name":"관리 구성", "role":"Standby"})
    now = time()
    for role, valid_until, stopped, stale, expected in (
            ("conductor", now + 120, False, False, "Conductor"),
            ("standby", now + 120, False, False, "Standby"),
            ("standby", now - 120, False, False, "MM"),
            ("standby", now + 120, True, False, "MM"),
            ("standby", now + 120, False, True, "MM"),
            (None, now + 120, False, False, "MM")):
        row.update(running=not stopped, stale=stale,
                   mm_details={"show switches":{"self_status":{"role":role, "valid_until":valid_until}}})
        page.evaluate("""data => document.getElementById('content').replaceChildren(
            AwqmUnified.controllers(data,()=>{}))""", data)
        card = page.locator(".is-mm-card")
        expect(card.locator(".wlc-role")).to_have_text(expected)
        expect(card.locator(".mm-group-badge")).to_have_text("구성 그룹: 관리 구성")
        expect(card.locator(".mm-site-badge")).to_have_text("지점·건물: 테스트 지점")


def verify_mm_cpu(page):
    data = fixture((1,))
    mm = data["controllers"][0]
    mm.update(device_role="mm", collection_role="mm", command_summary={"active": 1, "ok": 1, "disabled": 1},
              resource_collection={"memory_status": "disabled", "cpu_status": "observed"})
    card = page.locator(".is-mm-card")
    for cpu in (69, 70, 80, 10):
        protected = cpu >= 70
        mm.update(cpu=cpu, status="CPU 보호 · 이용률 70% 이상" if protected else "조회 완료")
        page.evaluate("""data => document.getElementById('content').replaceChildren(
            AwqmUnified.controllers(data,()=>{}))""", data)
        expect(card.locator(".observation-state")).to_have_text("CPU 보호" if protected else "정상 관측")
        expect(card.locator(".observation-state")).to_have_attribute("data-tone", "warn" if protected else "good")
        expect(card.locator(".cmd-status-bar")).to_have_attribute("data-tone", "warn" if protected else "ok")
        expect(card.locator(".wlc-values")).to_contain_text("MEM OFF")


def verify_peer_evidence(page):
    data = fixture((3,))
    member = data["controllers"][0]
    member["membership"].update(observed_at=1800000000, role_conflicts=[
        {"observer": "WLC-03", "role": "leader", "observed_at": 1799999990}
    ])
    page.evaluate("""data => {
        const ui = window.AwqmUnified;
        document.getElementById('content').replaceChildren(ui.controllers(data, (id, row) => {
            document.getElementById('evidence').replaceChildren(ui.controllerDetail(row,data));
        }));
    }""", data)
    expect(page.locator(".wlc-summary")).to_contain_text("피어 확인 3/3")
    expect(page.locator(".wlc-summary")).to_contain_text("역할 상충")
    target = page.locator('[data-controller="WLC-01"]')
    expect(target.locator(".wlc-role")).to_have_text("역할 상충")
    expect(page.locator('[data-controller="WLC-03"] .wlc-role')).to_have_text("Leader")
    target.click()
    expect(page.locator("#evidence")).to_contain_text("자체 보고 Member")
    expect(page.locator("#evidence")).to_contain_text("WLC-03 보고 Leader")
    expect(page.locator("#evidence")).to_contain_text("상호 확인")


def verify(output):
    output.mkdir(parents=True, exist_ok=True)
    errors, requests, runs = [], [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in [(1366, 768), (1920, 1080)]:
            for scale in (1, 1.25, 1.5):
                for theme in ("dark", "light"):
                    page = browser.new_page(viewport={"width": math.ceil(width/scale), "height": math.ceil(height/scale)},
                                            device_scale_factor=scale, color_scheme=theme)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("request", lambda req: requests.append(req.url))
                    page.set_content('<aside class="sidebar">AWQM · 합성 시험</aside><main id="workspace">'
                                     '<div class="workspace-body"><div id="content"></div><div id="evidence"></div></div></main>')
                    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                    for name in ("diagnostic.css", "unified.css"):
                        page.add_style_tag(path=str(STATIC / name))
                    page.add_script_tag(path=str(STATIC / "diagnostic-dom.js"))
                    page.add_script_tag(path=str(STATIC / "unified.js"))
                    for sizes in [(), (1,), (3,), (5,), (4, 4), (4, 2), (2, 2, 2), (4, 4, 2)]:
                        validate(page, sizes)
                    runs.append([width, height, scale, theme])
                    page.screenshot(path=output / f"mixed-{width}-{height}-{scale}-{theme}.png")
                    page.evaluate("""() => {
                      const data=window.snapshot, row=data.controllers[0];
                      row.hostname='<img src=x onerror=alert(1)>';
                      row.resource_collection.cpu_status='stale';
                      data.controllers_truncated = true;
                      data.controller_count=101;
                      document.getElementById('content').replaceChildren(AwqmUnified.controllers(data,()=>{}));
                    }""")
                    expect(page.locator("#content")).to_contain_text("조회 상한")
                    expect(page.locator("#content img")).to_have_count(0)
                    target = page.locator('[data-controller="WLC-01"]')
                    expect(target).to_have_attribute("data-filter-match", "false")
                    expect(target).to_contain_text("자원 지연")
                    expect(target).to_contain_text(re.compile(r"CPU [0-9.,]+% \(갱신 지연\)"))
                    expect(target).to_contain_text("<img src=x")
                    # Enforce the production style policy after loading the offline fixture's stylesheets.
                    page.on("console", lambda msg: errors.append("CSP violation") if
                            msg.type == "error" and "Content Security Policy" in msg.text else None)
                    page.evaluate("""() => {
                        const policy = document.createElement("meta");
                        policy.httpEquiv = "Content-Security-Policy";
                        policy.content = "style-src 'self'";
                        document.head.append(policy);
                    }""")
                    verify_refresh(page)
                    verify_peer_evidence(page)
                    verify_mm_scope(page)
                    verify_mm_role_badge(page)
                    verify_mm_cpu(page)
                    verify_cluster_rename(page)
                    page.close()
        browser.close()
    assert not errors and not requests, (errors, requests)
    return {"synthetic": True, "browser": "Chromium", "matrix": runs, "layouts": len(runs)*8,
            "page_errors": errors, "requests": requests, "windows_dpi_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.output)))
