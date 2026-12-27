"""Two independent Radio clocks on the Desktop and HTTPS operator boards."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store

AT = int(datetime(2026, 12, 17, 14, 5, tzinfo=timezone(timedelta(hours=9))).timestamp())


class ChannelFixture:
    def __init__(self, store):
        self.now = AT
        self.view = DiagnosticView(store, lambda: self.now)
        self.store = store
        self.first = None
        self.first_worker = "synthetic-1"
        self.first_channel = 44

    def publish(self, age, *, value="same", second=91, command="success"):
        self.now = AT + age
        if value != "same":
            self.first = (self.now, value)
        rows, current, controllers = [], [], {}
        for index, sample in enumerate([self.first, (self.now, second)], 1):
            slot = f"WLC-{index}"
            status = command if index == 1 else "success"
            at = sample[0] if sample else None
            fresh = sample is not None and at == self.now and status == "success"
            if sample and at == self.now:
                ap = f"test:02:00:00:00:00:{index:02d}"
                channel = self.first_channel if index == 1 else 44
                row = Radio(f"{ap}:0", ap, f"FIXTURE-AP-{index}", slot, "5GHz", channel, at, sample[1],
                            2, -96, index, source="aos8-cli-unvalidated")
                rows.append(row)
                if fresh:
                    current.append((row.radio_id, at))
            radio = {"status": status if sample else "not_run", "last_success_at": at,
                     "attempt_at": self.now if status != "success" else at, "last_success_generation": 1,
                     "sample_interval": 60, "scheduled_interval": 60}
            pipeline = {"mode": "standard", "generation": 1, "connected": True,
                        "radio_worker_instance": self.first_worker if index == 1 else "synthetic-2",
                        "commands": {"show ap radio-summary": radio}}
            controllers[slot] = {"pipeline": pipeline, "strict_fresh": fresh, "identified_count": int(fresh),
                                 "raw_service_count": int(fresh), "last_db_commit_at": at, "db_status": "committed"}
        self.store.save_batch(rows)
        self.view.publish({"coherent_controllers": len(current), "expected_controllers": 2,
                           "mapped_radios": len(current), "radio_observation": {"controllers": controllers}}, current)


def journey(page, fixture, url, key=None):
    from playwright.sync_api import expect
    from tools.browser_validation import login

    fixture.publish(-1)
    page.clock.set_fixed_time(datetime.fromtimestamp(AT))
    if key:
        page.goto(url+"#settings="+key)
    else:
        login(page, url, "operator")
    first = page.locator('[data-usage-wlc="WLC-1"]')
    second = page.locator('[data-usage-wlc="WLC-2"]')

    def refresh(age, **kwargs):
        fixture.publish(age, **kwargs)
        page.clock.set_fixed_time(datetime.fromtimestamp(fixture.now))
        if key:
            page.evaluate("() => window.awqmRefreshOverview()")
        else:
            page.reload()

    expect(first).to_contain_text("미측정")
    refresh(0, value=82)
    expect(first).to_contain_text("82%")
    expect(first).not_to_contain_text("지연")
    refresh(105, second=93)
    expect(first).to_contain_text("이전")
    expect(first).to_contain_text("82%")
    expect(first).to_contain_text("14:05:00 KST")
    expect(second).to_contain_text("93%")
    scope = page.locator("#global-wlc")
    scope.select_option("WLC-2", timeout=5000)
    expect(first).to_have_count(0)
    expect(second).to_contain_text("93%")
    scope.select_option("", timeout=5000)
    expect(first).to_contain_text("82%")
    page.locator("#noc-mode").click()
    noc = page.locator(".operator-noc")
    expect(noc).to_be_visible()
    expect(first).to_contain_text("갱신 지연")
    expect(first).to_contain_text("14:05:00 KST")
    expect(noc).not_to_contain_text("82%")
    expect(second).to_contain_text("93%")
    evidence = noc.locator('[data-focus-key="noc-evidence-mode"]')
    expect(evidence).to_be_visible(timeout=12000)
    evidence.click()
    expect(noc.locator(".operator-noc-card").filter(has_text="FIXTURE-AP-2")).to_contain_text("93%")
    expect(noc).not_to_contain_text("82%")
    fixture.publish(111, second=92)
    page.clock.set_fixed_time(datetime.fromtimestamp(fixture.now))
    page.locator("#noc-detail-mode").click()
    expect(page.locator(".radio-attention-panel")).to_be_visible()
    expect(first).to_contain_text("갱신 지연")
    expect(page.locator("#content")).not_to_contain_text("82%")
    expect(second).to_contain_text("92%")
    page.locator("#noc-mode").click()
    expect(page.locator("body")).to_have_attribute("data-screen", "overview")
    refresh(125, value=None, second=94)
    expect(second).to_contain_text("94%")
    expect(first).to_contain_text("이전")
    expect(first).to_contain_text("14:05:00 KST")
    refresh(179, second=95)
    expect(second).to_contain_text("95%")
    expect(first).to_contain_text("82%")
    refresh(180, second=96)
    expect(second).to_contain_text("96%")
    expect(first).to_contain_text("만료")
    expect(first).not_to_contain_text("82%")
    refresh(181, value=0)
    expect(first).to_contain_text("0%")
    expect(first).not_to_contain_text("지연")
    refresh(185, command="transport_error")
    expect(first).to_contain_text("이전")
    expect(first).to_contain_text("0%")
    refresh(190, value=25)
    expect(first).to_contain_text("25%")
    expect(first).not_to_contain_text("지연")
    if key:
        fault = "disconnected"

        def intercept(route):
            source = route.request.post_data_json.get("source", "")
            if not source.startswith("/api/operations/overview?"):
                route.continue_()
            elif fault == "disconnected":
                route.abort("failed")
            else:
                route.fulfill(status=403, content_type="application/json", body='{"error":"denied"}')

        page.route("**/api/desktop/analysis", intercept)
        page.evaluate("window.awqmRefreshOverview()")
        expect(page.locator("#notice")).to_contain_text("직전 정상 데이터 유지 중")
        expect(first).not_to_contain_text("지연")
        expect(first).to_contain_text("25%")
        fault = "denied"
        page.evaluate("window.awqmRefreshOverview()")
        expect(page.locator("#notice")).to_contain_text("권한 부족")
        expect(first).to_have_count(0)
        expect(second).to_have_count(0)
        page.unroute("**/api/desktop/analysis", intercept)
    refresh(191, command="permission_denied")
    expect(second).to_contain_text("91%")
    expect(first).to_have_count(0)


def main():
    from playwright.sync_api import sync_playwright
    from tools.desktop_http_fixture import server
    from tools.ui3_hang_validation import service_server

    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        for local in (True, False):
            data = root / ("local" if local else "remote")
            data.mkdir()
            with Store(data/"data", mode="diagnostic") as store:
                fixture = ChannelFixture(store)
                executable = os.environ.get("AWQM_TEST_CHROMIUM")
                if local:
                    with server(data/"desktop") as (url, key, devices), \
                            patch.object(devices.operations.diagnostics, "view", return_value=fixture.view), \
                            pw.chromium.launch(executable_path=executable) as browser:
                        journey(browser.new_page(), fixture, url, key)
                        assert devices.monitor.requests == []
                else:
                    targets = tuple(SimpleNamespace(id=f"WLC-{i}", ip=f"192.0.2.{i}") for i in (1, 2))
                    with service_server(data, fixture.view, service_targets=targets) as (url, pin), \
                            pw.chromium.launch(executable_path=executable,
                                               args=["--ignore-certificate-errors-spki-list="+pin]) as browser:
                        journey(browser.new_page(), fixture, url)
                print(("Desktop" if local else "Service") + " per-WLC Radio delay and recovery PASS")


if __name__ == "__main__":
    main()
