"""Exercise the Desktop AP grid through the real localhost API and Chromium."""
from contextlib import ExitStack
from datetime import datetime
import os
import secrets
import sys
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from awqm.desktop_web import desktop_server
sys.path.append(str(Path(__file__).resolve().parents[1]/"tests"))
from test_desktop_ap_focus import DesktopFixture
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode


def main():
    with sync_playwright() as pw, ExitStack() as stack:
        lab = DesktopFixture()
        lab.configure(stack, approvals=False)
        lab.start()
        read = lab.api.desktop_observation_cache
        live = True
        old_office_row = False
        recheck_state = "queued"
        packet_comparison = False
        from awqm.hang_packets import PacketSample,PacketStalls
        from awqm.hang_impact_matrix import packet_impact_projection
        tracker=PacketStalls()
        bindings=(("r24","2.4GHz","DEMO-OFFICE","b1",6),("r5","5GHz","DEMO-OFFICE","b2",44),
                  ("r5","5GHz","DEMO-GUEST","b3",44),("r24","2.4GHz","DEMO-GUEST","b4",6))
        for i in range(5):
            for j,(radio,band,ssid,bss,ch) in enumerate(bindings):
                count=100+10*(min(i,1) if band=="5GHz" else i)
                tracker.observe(PacketSample("fixture","session","ap",radio,bss,"epoch",str(i),
                    int(lab.now)-240+i*60,i*60,{(f"opaque-{j}-{k}","attach"):(count,count) for k in range(4)},True,True),
                    2,independent_radio_error=True)
        comparison=packet_impact_projection(tracker,tuple(row[:4] for row in bindings),
            owner="fixture",ap="ap",session="session",run="4",at=int(lab.now),now=int(lab.now),minimum=2)
        assert comparison["impact"]["affected_clients"]==8
        axes={(row[0],row[1]):row[4] for row in bindings}
        comparison={"impact":comparison["impact"],"cells":[dict(band=row["band"],
            channel=axes[row["radio"],row["band"]],ssid=row["ssid"],state=row["state"])
            for row in comparison["cells"]],"at":int(lab.now)}

        def snapshot(**kwargs):
            state = read(**kwargs)
            state["slots"][lab.profile.id].update(running=True, stale=False, sources=[{
                "command": "show ap bss-table", "status": "parsed",
                "last_success_at": lab.now if live else lab.now - 301,
            }])
            state["bss_rows"] = [
                dict(ap_name=lab.shell.ap, controller=lab.profile.id, ssid=ssid,
                     band=band, channel=channel, bssid=f"02:00:00:00:01:0{index}",
                     bss_clients=count, assoc_clients=None,
                     bss_at=datetime.fromtimestamp(lab.now-int(old_office_row and index==2))
                         .strftime("%Y-%m-%d %H:%M:%S"), assoc_at=None)
                for index, (ssid, band, channel, count) in enumerate((
                    ("DEMO-OFFICE", "2.4GHz", "6", 2), ("DEMO-OFFICE", "5GHz", "44", 0),
                    ("DEMO-GUEST", "5GHz", "44", 4),
                ), 1)
            ]
            if packet_comparison:
                state["bss_rows"].append(dict(state["bss_rows"][0],ssid="DEMO-GUEST",
                    bssid="02:00:00:00:01:04",bss_clients=4))
                state["hang_packet_impact"]=lambda slot,physical: comparison if slot==lab.profile.id else None
            state["desktop_inventory_status"] = lambda slot, now: (
                {"state":recheck_state, "reason":"active_gap" if recheck_state == "queued" else "protected",
                 "scheduled_at":now+600} if slot == lab.profile.id else None)
            return state

        lab.api.desktop_observation_cache = snapshot
        before = tuple(lab.shell.calls)
        token = secrets.token_hex(32)
        srv = stack.enter_context(desktop_server(0, settings_token=token, devices=lab.web))
        worker = Thread(target=srv.serve_forever, daemon=True)
        worker.start()
        stack.callback(worker.join)
        stack.callback(srv.shutdown)
        browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
        stack.callback(browser.close)
        for width in (1366, 390):
            page = browser.new_page(viewport={"width": width, "height": 768})
            page.set_default_timeout(8000)
            errors = []
            page.on("pageerror", lambda error: errors.append(type(error).__name__))
            page.goto(f"http://127.0.0.1:{srv.server_port}/#settings={token}")
            page.locator("#nav [data-view=observations]").click()
            open_ap_mode(page, "ap")
            open_all_ap(page)
            entry = page.locator(f'[data-focus-key="obs-ap-{lab.token}"]')
            entry.click()
            expect(page.get_by_text("같은 WLC의 인벤토리", exact=False)).to_contain_text(
                "활성 목록 누락으로 우선 확인 대기")
            expect(page.get_by_text("같은 WLC의 인벤토리", exact=False)).to_contain_text("정기 예정")
            expect(page.locator(".ap-detail-heading h3")).to_contain_text("AP 요약")
            expect(page.get_by_role("tab", name="단말·SSID")).to_have_count(0)
            summary = page.get_by_text("SSID별 Radio 관측", exact=True)
            outer = page.locator(".ap-ssid-details")
            expect(summary).to_be_hidden()
            outer.locator(":scope > summary").press("Enter")
            panel = outer.locator("details").filter(has=summary)
            expect(summary).to_be_visible()
            expect(panel.locator("table")).not_to_be_visible()
            summary.focus()
            page.keyboard.press("Enter")
            expect(summary).to_be_focused()
            expect(panel.get_by_role("columnheader")).to_have_text(["SSID", "5GHz · 채널 44", "2.4GHz · 채널 6"])
            office = panel.get_by_role("row").filter(has_text="DEMO-OFFICE")
            expect(office.get_by_role("cell")).to_have_text(["DEMO-OFFICE", "BSS 관측 · 연결 0건", "BSS 관측 · 연결 2건"])
            guest = panel.get_by_role("row").filter(has_text="DEMO-GUEST")
            expect(guest.get_by_role("cell")).to_have_text(["DEMO-GUEST", "BSS 관측 · 연결 4건", "미측정"])
            expect(panel).to_contain_text("장애 판정이 아닙니다.")
            expect(panel.get_by_role("note", name="부분 장애 판정 근거")).to_contain_text(
                "부분 장애 미확인 · 영향 단말 미확인 · 정상 대조군 미확인")
            expect(panel.get_by_role("note", name="부분 장애 판정 근거")).to_contain_text("관측 3칸 · 미측정 1칸")
            expect(panel).not_to_contain_text("02:00:")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            page.keyboard.press("Space")
            expect(panel.locator("table")).not_to_be_visible()
            packet_comparison=True
            page.get_by_role("button", name="상세 다시 조회", exact=True).click()
            outer.locator(":scope > summary").click()
            summary.click()
            expect(panel.get_by_role("note",name="부분 장애 판정 근거")).to_contain_text("한 Radio의 여러 SSID 정체 의심")
            expect(panel.get_by_role("note",name="부분 장애 판정 근거")).to_contain_text("영향 의심 단말 8대")
            expect(panel.get_by_role("note",name="부분 장애 판정 근거")).to_contain_text("양방향 증가 대조군 2칸")
            expect(office).to_contain_text("송수신 정체 의심")
            expect(guest).to_contain_text("양방향 증가 대조군")
            packet_comparison=False
            old_office_row = True
            page.get_by_role("button", name="상세 다시 조회", exact=True).click()
            outer.locator(":scope > summary").click()
            summary.click()
            expect(office.get_by_role("cell")).to_have_text(["DEMO-OFFICE", "미측정", "BSS 관측 · 연결 2건"])
            expect(guest.get_by_role("cell")).to_have_text(["DEMO-GUEST", "BSS 관측 · 연결 4건", "미측정"])
            old_office_row = False
            live = False
            recheck_state = "held"
            page.get_by_role("button", name="상세 다시 조회", exact=True).click()
            expect(page.get_by_text("같은 WLC의 인벤토리", exact=False)).to_contain_text("우선 확인 보류: 장비 보호 중")
            expect(page.get_by_text("같은 WLC의 인벤토리", exact=False)).to_contain_text("AP 끊김 확정 아님")
            expect(summary).to_have_count(0)
            live = True
            recheck_state = "queued"
            assert not errors
            page.close()
        assert tuple(lab.shell.calls) == before, "grid caused an extra device command"
    print("Desktop SSID/Radio grid: 1366/390 px, keyboard, real synthetic packet comparison 8 affected / 2 controls, zero/unknown, stale row and receipt, WLC recheck reason and due, no extra commands")


if __name__ == "__main__":
    main()
