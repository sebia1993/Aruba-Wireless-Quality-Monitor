"""Read-only synthetic evidence that a confirmed display reset preserves operator data."""
import os
import json
from tools.ui3_routes import open_ap_mode, open_display_options, open_all_ap
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def exercise(page):
    page.set_default_timeout(6500)
    nav=page.locator("#nav")
    root=page.locator("html")
    nav.locator("[data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    query=page.locator("#obs-hub-query")
    query.fill("TEST-FIRST-AP")
    rows=page.locator('table[data-column-schema="obs-ap"] tbody tr')
    expect(rows).to_have_count(1)
    page.locator(".ap-metadata-filters > summary").press("Enter")
    columns=page.locator('.column-settings[data-schema="obs-ap"]')
    columns.click()
    picker=page.locator("dialog.column-editor")
    picker.get_by_role("checkbox",name="AP 연결 단말 수",exact=True).uncheck()
    picker.get_by_role("button",name="적용",exact=True).click()
    hidden=page.locator('table[data-column-schema="obs-ap"] th',has_text="AP 연결 단말 수")
    expect(hidden).to_be_hidden()
    nav.locator("[data-view=settings]").click()
    open_display_options(page)
    font=page.locator("#operator-font-scale")
    advanced=page.locator("#v15-display-font")
    expect(font.get_by_role("button")).to_have_count(3)
    expect(page.locator("#v15-display-theme [data-setting-value]")).to_have_count(3)
    theme=page.locator("#v15-display-theme")
    for selected in ("dark","light","system"):
        button=theme.locator(f'[data-setting-value="{selected}"]')
        button.click()
        expect(button).to_have_attribute("aria-pressed","true")
        if selected == "system":
            assert root.get_attribute("data-theme") is None
        else:
            expect(root).to_have_attribute("data-theme",selected)
    keys=page.locator("#v15-display-shortcuts")
    off=keys.locator('[data-setting-value="false"]')
    on=keys.locator('[data-setting-value="true"]')
    help_dialog=page.get_by_role("dialog",name="키보드 단축키")
    # Record only public control identifiers, never operator values or tokens.
    # A hosted Service run lost focus immediately after the shortcut modal.
    page.evaluate("""() => {
      const describe = n => n ? {tag:n.tagName,id:n.id || '',
        scale:n.getAttribute('data-scale') || '',
        setting:n.getAttribute('data-setting-value') || ''} : null;
      const trace = [];
      for (const event of ['focusin','focusout','keydown','keyup','close','cancel']) {
        document.addEventListener(event, e => {
          trace.push({event,at:performance.now(),target:describe(e.target),
            active:describe(document.activeElement),related:describe(e.relatedTarget),
            dialog:!!document.querySelector('dialog[open]')});
          if(trace.length>40) trace.shift();
        },true);
      }
      window.__displayResetFocusTrace=()=>({trace,active:describe(document.activeElement),
        hasFocus:document.hasFocus(),visibility:document.visibilityState});
    }""")
    off.click()
    page.keyboard.press("?")
    expect(help_dialog).to_have_count(0)
    on.click()
    page.keyboard.press("?")
    expect(help_dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(help_dialog).to_have_count(0)
    # Native close restores its opener synchronously; the asynchronous close
    # notification must not take focus back after the operator moves on.
    page.keyboard.press("?")
    expect(help_dialog).to_be_visible()
    page.evaluate("""() => {
      const dialog=document.querySelector('#operator-shortcut-help');
      dialog.close();
      document.querySelector('#operator-font-scale [data-scale="sm"]').focus();
    }""")
    expect(help_dialog).to_have_count(0)
    expect(font.locator('[data-scale="sm"]')).to_be_focused()
    # Native close events are queued. Reopen in the same JS turn before
    # delivery, reproducing a fast operator action without waiting for a race.
    page.keyboard.press("?")
    expect(help_dialog).to_be_visible()
    exact=page.evaluate("""() => {
      const first=document.querySelector('#operator-shortcut-help[open]');
      first.close();
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown',
        {key:'?',bubbles:true,cancelable:true}));
      const dialogs=[...document.querySelectorAll('#operator-shortcut-help')];
      return {count:dialogs.length,open:dialogs.filter(d=>d.open).length,
        selectedOpen:document.querySelector('#operator-shortcut-help')?.open===true};
    }""")
    assert exact=={"count":1,"open":1,"selectedOpen":True},exact
    page.keyboard.press("Escape")
    expect(help_dialog).to_have_count(0)
    for size in ("sm","lg","md","lg"):
        top=font.locator(f'[data-scale="{size}"]')
        top.focus()
        top.press("Enter")
        expect(root).to_have_attribute("data-font-scale",size)
        expect(top).to_have_attribute("aria-pressed","true")
        try:
            expect(top).to_be_focused()
        except AssertionError:
            print("Display font focus trace",json.dumps(page.evaluate(
                "() => window.__displayResetFocusTrace()"),ensure_ascii=True),flush=True)
            raise
        expect(advanced.locator(f'[data-setting-value="{size}"]')).to_have_attribute("aria-pressed","true")
    advanced.locator('[data-setting-value="sm"]').click()
    expect(font.locator('[data-scale="sm"]')).to_have_attribute("aria-pressed","true")
    page.locator('#v15-display-ap-size [data-setting-value="50"]').click()
    nav.locator("[data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    expect(page.locator("#obs-ap-page-size")).to_have_value("50")
    nav.locator("[data-view=settings]").click()
    open_display_options(page)
    page.locator("#v15-display-density").locator('[data-setting-value="roomy"]').click()
    page.locator('#v15-display-contrast [data-setting-value="true"]').click()
    state=page.evaluate("""() => {
      const pref=Object.keys(localStorage).find(k=>k.startsWith("awqm_ui_prefs_v1-"));
      const note=pref.replace("awqm_ui_prefs_v1-","awqm_ap_notes_v1-");
      const value=JSON.stringify({["f".repeat(32)]:"FIXTURE NOTE"});
      localStorage.setItem(note,value);
      return [pref,note,value];
    }""")
    page.locator(".v15-reset-details > summary").click()
    reset=page.get_by_role("button",name="전역 표시 초기화",exact=True)
    reset.click()
    modal=page.get_by_role("dialog",name="화면 표시 설정만 초기화")
    expect(modal).to_be_visible()
    modal.get_by_role("button",name="취소",exact=True).click()
    expect(modal).to_have_count(0)
    expect(reset).to_be_focused()
    expect(root).to_have_attribute("data-row-density","roomy")
    reset.click()
    modal.get_by_role("button",name="초기화",exact=True).click()
    expect(modal).to_have_count(0)
    expect(page.locator("#operator-display-settings > summary")).to_be_focused()
    expect(root).to_have_attribute("data-row-density","compact")
    expect(root).to_have_attribute("data-contrast","high")
    assert page.evaluate("([_,key,value])=>localStorage.getItem(key)===value",state)
    nav.locator("[data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    expect(query).to_have_value("")
    expect(rows).to_have_count(2)
    expect(hidden).to_be_visible()
    page.reload()
    nav.locator("[data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    expect(hidden).to_be_visible()
    expect(root).to_have_attribute("data-row-density","compact")
    expect(root).to_have_attribute("data-contrast","high")
    assert page.evaluate("([_,key,value])=>localStorage.getItem(key)===value",state)


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            initial=devices.profiles.list()
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":850})
                page.goto(url+"#settings="+token)
                exercise(page)
            assert initial==devices.profiles.list()
            assert not devices.monitor.requests
            print("Desktop display-only reset PASS",br.version,flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"), args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as br:
            page=br.new_page(viewport={"width":1200,"height":850})
            login(page,url,"operator")
            exercise(page)
            print("Authenticated Service display-only reset PASS",br.version,flush=True)


if __name__=="__main__":
    main()
