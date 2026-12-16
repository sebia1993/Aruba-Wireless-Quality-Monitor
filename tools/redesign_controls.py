"""T-01 / T-05. Exercise both Desktop entry points without a device connection."""
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect


def _scroll_check(page):
    overlaps = page.evaluate("""async () => {
        const root = document.fullscreenElement || document.scrollingElement;
        const heading = document.querySelector('.workspace-heading');
        const hits = [];
        for (const fraction of [0, .25, .5, .75, 1]) {
            root.scrollTop = (root.scrollHeight - root.clientHeight) * fraction;
            await new Promise(requestAnimationFrame);
            const box = heading.getBoundingClientRect();
            const targets = document.querySelectorAll(
                '#content .ui-kpi,#content .controller-card,#content .operator-noc-signal,#operator-collection-alert');
            for (const target of targets) {
                const r = target.getBoundingClientRect();
                if (r.height && r.bottom > 0 && r.top < innerHeight && box.bottom > r.top && box.top < r.bottom
                    && !heading.contains(target)) hits.push([fraction,target.className]);
            }
        }
        root.scrollTop = 0;
        return hits;
    }""")
    assert not overlaps, overlaps


def verify(browser, server):
    profile = dict(action="configure", username="fixture", password="fixture-only-password",
                   remember=False, hosts=[f"192.0.2.{n}" for n in range(1, 8)])
    with TemporaryDirectory() as tmp, server(Path(tmp)) as (base, token, devices):
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.set_default_timeout(6500)
            page.goto(base + "#settings=" + token)
            button = page.locator("#header-collection-action")
            expect(button).to_have_text("장비 등록")
            button.click()
            expect(page.locator("#settings")).to_be_visible()
            devices.dispatch(profile)
            page.reload()
            expect(button).to_contain_text("점검 시작")
            page.evaluate("awqmOperatorLocalCollection(null)")
            expect(button).to_be_disabled()
            expect(button).to_have_text("상태 확인 중")
            page.evaluate("awqmRefreshDevices()")
            button.evaluate("b=>{b.click();b.click();}")
            expect(button).to_contain_text("점검 중지")
            expect(page.locator("#test-results tr[data-test-status=success]")).to_have_count(6)
            assert devices.monitor.requests == [(f"WLC-{n}", False) for n in range(1, 8)]
            page.goto(base + "devices#settings=" + token)
            page.locator("#nav [data-view=overview]").click()
            expect(page.locator(".controller-card")).to_have_count(7)
            expect(page.locator("#cards")).to_be_empty()
            button.click()
            pop = page.locator("#header-stop-confirm-popover")
            expect(pop).to_be_visible()
            # Keyboard activation also has to remove an open popover in NOC.
            page.locator("#noc-mode").evaluate("b=>b.click()")
            expect(pop).to_have_count(0)
            expect(button).to_have_count(0)
            page.keyboard.press("Escape")
            expect(button).to_contain_text("점검 중지")
            button.click()
            pop.get_by_role("button", name="WLC-2 점검 중지", exact=True).click()
            expect(pop).to_have_count(0)
            assert not devices.monitor.state("WLC-2")["running"] and devices.monitor.state("WLC-1")["running"]
            button.click()
            page.locator("#header-stop-all-confirm").click()
            expect(button).to_contain_text("점검 시작")
            old_revision = devices.observation_scope_revision
            devices.dispatch(profile | {"hosts": [f"192.0.2.{n}" for n in range(10, 17)]})
            try:
                devices.dispatch({"action": "header_start", "header_revision": old_revision})
            except ValueError:
                pass
            else:
                raise AssertionError("old scope accepted after a same-size replacement")
            assert len(devices.monitor.requests) == 7
            assert not errors, errors
        finally:
            page.close()

        for width in (360, 768, 1280):
            for scale in (1, 1.5):
                page = browser.new_page(viewport={"width": width, "height": 580}, device_scale_factor=scale)
                try:
                    page.goto(base + "#settings=" + token)
                    expect(page.locator(".controller-card")).to_have_count(7)
                    _scroll_check(page)
                    page.locator("#noc-mode").click()
                    expect(page.locator(".operator-noc-signal")).to_be_visible()
                    _scroll_check(page)
                    page.locator("#noc-detail-mode").click()
                    expect(page.locator("#content .ui-kpi")).to_have_count(5)
                    _scroll_check(page)
                    page.locator("#noc-mode").click()
                    expect(page.locator("#header-collection-action")).to_be_visible()
                finally:
                    page.close()
        assert len(devices.monitor.requests) == 7
