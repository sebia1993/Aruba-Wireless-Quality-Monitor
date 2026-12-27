"""Exercise the dashboard on real browser engines with isolated display profiles."""
from tools.ui3_routes import expand_ap_secondary, open_ap_mode
from tools.ui3_routes import expand_advanced_settings, open_display_options, open_secondary, open_settings_category
import json
import math
from pathlib import Path

from playwright.sync_api import expect


# Physical viewport pixels and Windows-style device scale factors. The
# browser's native page zoom is applied separately in a disposable profile.
DISPLAYS = ((1280, 720, 1), (1280, 720, 2), (1920, 1080, 1.25),
            (2560, 1440, 1.5), (3840, 2160, 1.75), (3840, 2160, 1),
            (3840, 2160, 2))


def layout_issues(page):
    return page.evaluate("""() => {
      const root=document.documentElement, issues=[];
      if(root.scrollWidth>root.clientWidth+1) issues.push('document');
      for(const e of document.querySelectorAll('nav button, header button, #content button, #content input, #content select')){
        if(!e.getClientRects().length || e.closest('.table-wrap')) continue;
        const r=e.getBoundingClientRect();
        if(r.left < -1 || r.right > root.clientWidth+1 || e.scrollWidth>e.clientWidth+2 && e.tagName==='BUTTON')
          issues.push(e.id||e.textContent.trim().slice(0,30)||e.tagName);
        for(let n=e.parentElement;n&&n!==root;n=n.parentElement){
          if(!['hidden','clip'].includes(getComputedStyle(n).overflowX)) continue;
          const p=n.getBoundingClientRect();if(r.left<p.left-1||r.right>p.right+1) issues.push('clipped '+e.tagName);
        }
      }
      return [...new Set(issues)];
    }""")


def check_page(page, views, width, height, dpi, zoom, theme):
    page.emulate_media(color_scheme=theme)
    page.wait_for_function("theme => matchMedia('(prefers-color-scheme: '+theme+')').matches", arg=theme)
    dark_palette = page.evaluate("""() => {
      const style=getComputedStyle(document.body);
      const brightness=color=>color.match(/[0-9]+/g).slice(0,3).reduce((sum,c)=>sum+Number(c),0);
      return brightness(style.backgroundColor)<brightness(style.color);
    }""")
    if dark_palette != (theme == "dark"):
        raise AssertionError("Application palette does not follow the selected system theme")
    expected = (width / dpi / zoom, height / dpi / zoom, dpi * zoom, 1)
    # CDP device metrics and browser zoom can become visible on the next
    # render; wait for the exact expected geometry rather than sample stale
    # coordinates from the previous display profile.
    page.wait_for_function("""expected => {
      const actual = [innerWidth,innerHeight,devicePixelRatio,visualViewport.scale];
      return actual.every((value,i)=>Math.abs(value-expected[i])<=[1,1,.02,.02][i]);
    }""", arg=list(expected))
    observed = page.evaluate("([innerWidth,innerHeight,devicePixelRatio,visualViewport.scale])")
    if any(abs(a-b) > tolerance for a, b, tolerance in zip(observed, expected, (1, 1, .02, .02))):
        raise AssertionError(f"Wrong CSS viewport, page zoom or DPR: {observed} vs {expected}")
    for view, marker in views.items():
        parent = {"incidents":"observations", "diagnostics":"overview"}.get(view,view)
        menu = page.locator(f'#nav [data-view="{parent}"]')
        if view in ("incidents","diagnostics"):
            open_secondary(page,view)
        else:
            menu.click()
        expect(menu).to_have_attribute("aria-current", "page")
        if view == "settings":
            open_settings_category(page, "데이터 관리")
            expect(page.locator("[data-settings-tab=data]")).to_have_attribute("aria-selected", "true")
        if view == "observations":
            # The default review list may legitimately be empty when the seeded
            # AP has no current verified incident. Enter the explicit inventory
            # scope before asserting row geometry; keep the row assertion.
            review = page.locator('#obs-hub [data-ap-review-mode="review"]')
            expect(review).to_be_visible()
            all_ap = page.locator('#obs-hub [data-ap-review-mode="all"]')
            expect(all_ap).to_be_visible()
            all_ap.click()
            expect(all_ap).to_have_attribute("aria-pressed", "true")
        expect(page.locator(marker).first).to_be_visible()
        # Vertical scrolling and horizontal scrolling inside tables are expected.
        # Check individual controls too: a clipped button inside an overflow-
        # hidden panel would not increase the document's total scroll width.
        issues = layout_issues(page)
        if view == "settings":
            from tools.ui3_routes import expand_observation_backup
            expand_observation_backup(page)
            page.get_by_role("button", name="관리자 상태 화면 열기", exact=True).click()
            expect(page.get_by_role("button", name="관리자 상태 조회", exact=True)).to_be_visible()
            issues += ["admin: " + issue for issue in layout_issues(page)]
        if view == "observations":
            expand_ap_secondary(page)
            presets = page.locator("#obs-quick-presets")
            presets.locator("summary").click()
            field = presets.get_by_label("프리셋 이름")
            expect(field).to_be_visible()
            if not field.evaluate("""node => {
                const r = node.getBoundingClientRect(), p = node.closest("details").getBoundingClientRect();
                return r.width > 0 && r.left >= p.left - 1 && r.right <= p.right + 1
                       && r.right <= document.documentElement.clientWidth + 1;
            }"""):
                issues.append("open filter preset")
            presets.locator("summary").click()
        if issues:
            raise AssertionError(f"Layout {width}x{height}/{dpi}/{zoom}/{view}: {issues}")
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "ap")
    open_ap_mode(page, "radios")
    page.locator("#obs-hub-query").fill("DEMO-BROWSER-0001")
    page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
    target = page.locator("#obs-hub").get_by_role("button", name="DEMO-BROWSER-0001", exact=True)
    expect(target).to_be_visible()
    header_geometry = page.wait_for_function("""() => {
      const table=document.querySelector('#obs-hub table[data-column-schema="obs-radios"]');
      const headers=[...(table?.querySelectorAll('thead th:not([hidden])')||[])];
      const row=table?.querySelector('tbody tr');
      if (!headers.length || !row?.isConnected) return false;
      const position=el=>getComputedStyle(el).position;
      return {
        rowDisplay:getComputedStyle(row).display,
        labelCount:[...row.querySelectorAll('td:not([hidden]) .obs-card-label')]
          .filter(label=>getComputedStyle(label).display!=='none' && label.getBoundingClientRect().height>0).length,
        sort:headers.filter(th=>th.querySelector('.observation-header-sort')).map(position),
        noSort:headers.filter(th=>!th.querySelector('.observation-header-sort'))
          .map(th=>({position:position(th),width:th.getBoundingClientRect().width}))
      };
    }""").json_value()
    if observed[0] <= 820:
        # Responsive observations use the same rows as cards. Non-sortable
        # column headings remain accessible but are clipped out of the flow.
        if (header_geometry["rowDisplay"] != "grid" or header_geometry["labelCount"] < 1
                or not header_geometry["sort"] or any(mode != "relative" for mode in header_geometry["sort"])
                or not header_geometry["noSort"]
                or any(h["position"] != "absolute" or h["width"] > 2 for h in header_geometry["noSort"])):
            raise AssertionError(f"Radio card headers or labels at {observed[:2]}: {header_geometry}")
    else:
        expected_mode = "static" if observed[1] <= 420 else "sticky"
        modes = header_geometry["sort"] + [h["position"] for h in header_geometry["noSort"]]
        if (header_geometry["rowDisplay"] != "table-row" or header_geometry["labelCount"]
                or not modes or any(mode != expected_mode for mode in modes)):
            raise AssertionError(f"Radio table headers expected {expected_mode} at {observed[:2]}: {header_geometry}")
    try:
        target.click()
    except Exception as exc:
        geometry = target.evaluate("""button => {
          const row=button.getBoundingClientRect(), wrap=button.closest('.table-wrap'),
            header=wrap.querySelector('thead th');
          return {viewport:[innerWidth,innerHeight],button:row.toJSON(),
            header:header.getBoundingClientRect().toJSON(),scrollHeight:wrap.clientHeight,
            hit:document.elementFromPoint(row.x+row.width/2,row.y+row.height/2)?.tagName};
        }""")
        raise AssertionError(f"Radio detail click failed at {width}x{height}/{dpi}/{zoom}: {geometry}") from exc
    expect(page.locator("#detailBody")).to_contain_text("DEMO-BROWSER-0001")
    page.locator("#close").click()
    expect(page.locator("#detail")).to_be_hidden()
    page.locator("#obs-hub-query").fill("")
    page.locator('#obs-hub .obs-hub-filters button[type="submit"]').click()
    return {"physical_pixels":[width,height], "display_scale":dpi, "browser_zoom":zoom,
            "system_theme":theme, "css_viewport":observed[:2], "device_pixel_ratio":observed[2]}


def display_matrix(playwright, channels, root, url, spki, cookies):
    views = {"overview":"#content .kpis", "observations":"#obs-hub .obs-hub-body .table-wrap tbody tr",
             "incidents":"#incidents-hub .inc-tabs", "diagnostics":"#diag-wlc-filter",
             "settings":"#settings-menu"}
    results = {}
    for channel in channels:
        results[channel] = {"cases":[]}
        for zoom in (1, 2):
            profile = Path(root) / f"display-{channel}-{zoom}"
            default = profile / "Default"
            default.mkdir(parents=True)
            # The default storage partition has key "x" in Chromium's zoom prefs.
            prefs = {"partition":{"default_zoom_level":{"x":math.log(zoom,1.2)}}}
            (default/"Preferences").write_text(json.dumps(prefs), encoding="utf-8")
            with playwright.chromium.launch_persistent_context(
                    profile, channel=channel, headless=True,
                    args=["--ignore-certificate-errors-spki-list="+spki]) as context:
                context.add_cookies(cookies)
                page = context.pages[0]
                page.goto(url)
                expect(page.locator("#role")).to_have_text("권한: admin")
                toggle = page.locator("#theme-toggle")
                expect(toggle).to_have_text("테마: 다크")
                toggle.click()
                expect(toggle).to_have_text("테마: 라이트")
                open_display_options(page).locator("#v15-display-theme").locator('[data-setting-value="system"]').click()
                expect(toggle).to_have_text("테마: 시스템")
                session = context.new_cdp_session(page)
                results[channel]["browser_version"] = session.send("Browser.getVersion")["product"]
                for index,(width,height,dpi) in enumerate(DISPLAYS):
                    viewport = {"width":round(width/dpi),"height":round(height/dpi)}
                    session.send("Emulation.setDeviceMetricsOverride", {
                        **viewport, "screenWidth":viewport["width"], "screenHeight":viewport["height"],
                        "deviceScaleFactor":dpi, "mobile":False})
                    theme = "dark" if (index+zoom)%2 else "light"
                    results[channel]["cases"].append(check_page(page,views,width,height,dpi,zoom,theme))
    return results
