"""Real navigation and stale saved revision for the ephemeral cadence draft."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.collection_policy import CollectionPolicy, read_saved_collection_policy, save_collection_policy
from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login, submit_form
from tools.settings_policy_readback_browser import panel
from tools.ui3_incident_rf_filters import service_fixture


def leave(page):
    # Leave the collection panel through a visible tab in each host.
    name = "품질 판단 설정" if urlsplit(page.url).scheme == "https" else "장비 및 계정"
    page.get_by_role("tablist", name="환경 설정 분류").get_by_role(
        "tab", name=name, exact=True).click()


def run(page, root, update):
    section=panel(page)
    note=section.locator("[data-cadence-draft]")
    expect(section.get_by_role("status")).to_contain_text("저장된 수집 정책")
    initial=read_saved_collection_policy(root)
    assert initial.business_interval==60
    section.get_by_label("업무 주기",exact=True).select_option("120")
    section.get_by_label("비업무 주기",exact=True).select_option("180")
    section.get_by_label("휴무일",exact=True).fill("2026-12-25")
    expect(note).to_contain_text("저장하지 않은 입력")
    assert page.evaluate("""() => ![localStorage,sessionStorage].some(area =>
        Object.keys(area).some(key => area.getItem(key)?.includes("2026-12-25")))""")
    leave(page)
    section=panel(page)
    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("120")
    expect(section.get_by_label("휴무일",exact=True)).to_have_value("2026-12-25")
    assert read_saved_collection_policy(root)==initial
    section.get_by_role("button",name="수집 정책 입력 버리기").click()
    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("60")
    expect(section.get_by_label("휴무일",exact=True)).to_have_value("")
    expect(note).to_contain_text("입력을 버렸습니다")
    section.get_by_label("업무 주기",exact=True).select_option("120")
    leave(page)
    # A newer saved file can contain the same effective interval values.
    stamped=save_collection_policy(root,initial,now=initial.updated_at+10)
    assert stamped.policy_version==initial.policy_version and stamped.updated_at!=initial.updated_at
    section=panel(page)
    expect(note).to_contain_text("다른 화면에서 저장한 정책이 바뀌어")
    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("60")
    section.get_by_role("button",name="수집 정책 입력 버리기").click()
    section.get_by_label("업무 주기",exact=True).select_option("120")
    leave(page)
    update()
    section=panel(page)
    expect(note).to_contain_text("다른 화면에서 저장한 정책이 바뀌어")
    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("180")
    expect(section.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
    section.get_by_role("button",name="수집 정책 입력 버리기").click()
    expect(section.get_by_role("button",name="수집 정책 저장")).to_be_enabled()
    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("180")
    section.get_by_label("업무 주기",exact=True).select_option("300")
    section.get_by_label("휴무일",exact=True).fill("2026-12-29")
    page.reload()
    section=panel(page)
    expect(section.get_by_label("업무 주기",exact=True)).to_have_value("180")
    expect(section.get_by_label("휴무일",exact=True)).to_have_value("")
    assert read_saved_collection_policy(root).business_interval==180
    section.get_by_label("휴무일",exact=True).fill("2026-12-31")
    leave(page)
    section=panel(page)
    expect(section.get_by_label("휴무일",exact=True)).to_have_value("2026-12-31")
    section.get_by_role("button",name="수집 정책 저장").click()
    expect(section.get_by_role("status")).to_contain_text("수집 정책 저장 확인")
    leave(page)
    section=panel(page)
    expect(section.get_by_label("휴무일",exact=True)).to_have_value("2026-12-31")
    expect(section.get_by_role("button",name="수집 정책 입력 버리기")).to_be_hidden()


def main():
    exe=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=exe) as browser:
            devices.dispatch({"action":"collection_policy","policy":CollectionPolicy().to_dict()})
            page=browser.new_page()
            page.goto(url+"#settings="+key)
            def changed():
                devices.dispatch({"action":"collection_policy",
                                  "policy":CollectionPolicy(business_interval=180,offhours_interval=300).to_dict()})
            run(page,devices.profiles.root,changed)
            assert not devices.monitor.requests
        service=root/"svcstate"
        save_collection_policy(service,CollectionPolicy())
        with Store(service/"data",mode="diagnostic") as store:
            with service_fixture(root/"https",DiagnosticView(store,lambda:1797422400)) as (url,cert), pw.chromium.launch(
                    executable_path=exe,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"admin")
                def changed():
                    peer=browser.new_page()
                    login(peer,url,"admin")
                    section=panel(peer)
                    section.get_by_label("업무 주기",exact=True).select_option("180")
                    section.get_by_label("비업무 주기",exact=True).select_option("300")
                    section.get_by_role("button",name="수집 정책 저장").click()
                    expect(section.get_by_role("status")).to_contain_text("수집 정책 저장 확인")
                    peer.close()
                run(page,service,changed)
                section=panel(page)
                section.get_by_label("휴무일",exact=True).fill("2026-12-30")
                submit_form(page,url,"/auth/logout",page.get_by_role("button",name="로그아웃",exact=True))
                login(page,url,"operator")
                section=panel(page)
                expect(section.get_by_label("휴무일",exact=True)).to_have_value("2026-12-31")
                expect(section.get_by_role("button",name="수집 정책 저장")).to_be_disabled()
    print("Same-tab cadence draft navigation, explicit discard, stale revision, reload and HTTPS account isolation verified")


if __name__=="__main__":
    main()
