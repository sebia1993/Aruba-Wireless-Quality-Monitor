"""Exercise the presentation of pinned synthetic captures in the actual local browser assets."""
from pathlib import Path

from playwright.sync_api import expect


def verify_normalized(browser, url):
    page = browser.new_page(viewport={"width":1280, "height":800})
    try:
        page.goto(url)
        page.wait_for_function("typeof captureEditor !== 'undefined'")
        page.evaluate("document.querySelector('#capture-view').showModal()")
        cols = ["name", "band", "mode"]
        heading, ruler = "Name    Band    Mode", "----    ----    ----"
        notes = ('AP followed by "^" indicates that spctrum monitoring is enable on the radio in AP mode',
                 'AP followed by "?" indicates that spctrum monitoring is enable on a radio that does not support it')
        data = "sample  5       AP"
        text = "\n".join(["APs Radios information", "----------------------", *notes, heading, ruler,
                          data, "", *notes, heading, ruler, data, "<img onerror=1>", "Total Radios:2", ""])
        result = {"normalized":text, "command":"show ap radio-summary", "status":"parsed",
                  "table":{"blocks":[{"kind":k, "columns":cols, "rows":[["sample","5","AP"]]}
                                     for k in ("selected","repeated")]}}
        def mount(payload):
            page.evaluate("""r => document.querySelector('#capture-data').replaceChildren(
                captureEditor.renderNormalizedText(r))""", payload)

        def body_text():
            return page.locator(".normalized-body").evaluate_all("nodes=>nodes.map(n=>n.textContent).join('')")

        mount(result)
        markers = page.locator(".normalized-viewport button")
        expect(markers).to_have_count(2)
        assert body_text().count(data) == 2 and "Total Radios:2" in body_text()
        page.get_by_role("button", name="모두 펼치기").click()
        assert body_text() == text
        assert not page.locator(".normalized-body img").count()
        page.get_by_role("button", name="확인된 반복 구간 접기").click()
        search = page.locator(".normalized-tools input")
        search.fill("spctrum")
        expect(page.locator(".normalized-tools output")).to_have_text("1 / 4")
        search.press("Enter")
        search.press("Enter")
        expect(page.locator(".normalized-tools output")).to_have_text("3 / 4")
        expect(markers.first).to_have_attribute("aria-expanded","true")
        expect(markers.last).to_have_attribute("aria-expanded","false")
        search.press("Shift+Enter")
        expect(page.locator(".normalized-tools output")).to_have_text("2 / 4")
        search.fill(".*?")
        expect(page.locator(".normalized-tools output")).to_have_text("0 / 0")
        search.fill("SAMPLE")
        page.get_by_role("button", name="줄바꿈").click()
        mount(dict(result, status="partial"))
        expect(search).to_have_value("SAMPLE")
        expect(page.get_by_role("button", name="줄바꿈")).to_have_attribute("aria-pressed","true")
        assert body_text() == text and markers.count() == 0
        for override in ({"table":dict(result["table"], truncated=True)}, {"incomplete":True},
                         {"normalized":text.replace(
                             heading+"\n"+ruler+"\n"+data+"\n<img", "Name     Band    Mode\n----     ----    ----\n"+data+"\n<img")}):
            mount(dict(result, **override))
            assert markers.count() == 0
        fixtures = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "aruba_cli"
        for command, file, title, prefix, footer in (
                ("show ap association", "assoc_normal_01", "Association Table", "The phy", "Association Table"),
                ("show ap active details", "active_empty_doc_01", "Active AP Table", "Flags:", "Num APs:"),
                ("show ap database long", "db_long_normal_01", "AP Database", "Flags:", "Total APs:"),
                ("show ap bss-table", "bss_89_810_01", "Aruba AP BSS Table", "Channel followed", "Num APs:")):
            source = (fixtures / (file + ".txt")).read_text(encoding="utf8").splitlines()
            start = next(i for i,line in enumerate(source) if line.startswith(prefix))
            stop = next(i for i,line in enumerate(source[start+1:],start+1) if line.startswith(footer))
            legend = source[start:stop]
            canonical = "\n".join([title, *legend, heading, ruler, data, *legend, heading, ruler, data])
            mount(dict(result, normalized=canonical, command=command))
            expect(markers).to_have_count(2)
            expect(markers.first).to_contain_text(f"{len(legend)}줄 접힘")
            page.get_by_role("button", name="모두 펼치기").click()
            assert body_text() == canonical

        huge = "x" * 130990 + " [끝]\n\n"
        page.evaluate("captureEditor.reset()")
        mount(dict(result, normalized=huge))
        expect(search).to_have_value("")
        expect(page.get_by_role("button", name="줄바꿈")).to_have_attribute("aria-pressed","false")
        search.fill("[끝]")
        expect(page.locator(".normalized-tools output")).to_have_text("1 / 1")
        assert body_text() == huge and page.locator(".normalized-viewport *").count() < 20
        assert page.evaluate("CSS.highlights.has('normalized-current')")
        page.evaluate("captureEditor.reset()")
        assert not page.evaluate("CSS.highlights.has('normalized-current')")

        # The text budget also permits tens of thousands of short logical lines.
        page.set_viewport_size({"width":360, "height":720})
        long_line = "소프트랩" * 100
        prefix = "a\n\n\t한\n" * 12000
        filled = prefix + long_line + "\n다음줄\n"
        remaining = 131072 - len(filled)
        mixed = filled + "x\n" * (remaining // 2) + "x" * (remaining % 2)
        assert len(mixed) == 131072
        mount(dict(result, normalized=mixed))
        page.get_by_role("button", name="줄바꿈").click()
        assert page.locator(".normalized-viewport *").count() < 5000
        assert body_text() == mixed
        geometry = page.locator(".normalized-viewport").evaluate("""view => {
          const rows=Array.from(view.querySelectorAll('.normalized-lines'));
          const step=parseFloat(getComputedStyle(view).lineHeight);
          let next=1;
          for(const row of rows) {
            const numbers=row.firstChild.textContent.split('\\n');
            if(numbers.some(n=>+n!==next++)) return {gutter:false};
            if(numbers.length>1 && Math.abs(row.offsetHeight-numbers.length*step)>2) return {gutter:false};
          }
          const long=rows.find(row=>row.lastChild.textContent.startsWith('소프트랩'));
          return {gutter:true, lines:next-1, wraps:long.offsetHeight>3*step,
            aligned:long.nextElementSibling.firstChild.getBoundingClientRect().top >= long.getBoundingClientRect().bottom-1};
        }""")
        assert geometry == dict(gutter=True, lines=len(mixed.split("\n")), wraps=True, aligned=True), geometry
        search.fill("다음줄")
        expect(page.locator(".normalized-tools output")).to_have_text("1 / 1")
        assert page.evaluate("CSS.highlights.has('normalized-current')")
        search.press("Escape")
        expect(page.locator("#capture-view")).not_to_be_visible()
    finally:
        page.close()

def verify_grids(browser, url):
    verify_capture_contrast(browser, url)
    fields = ["Name", "observed value"]
    samples = [["01", "  padded  "], ["-", ""], ["192.0.2.7", "dBm"], ["02:00:00:00:00:07"]]
    kinds = ("selected", "repeated", "separate", "rejected", "preview")
    blocks = [{"kind": kind, "columns": fields, "rows": samples} for kind in kinds]
    blocks.append({"kind": "selected", "columns": ["CPU (%)"], "rows": [["0"]]})
    blocks.append({"kind": "repeated", "columns": fields, "rows": []})
    labels = ["선택 표", "반복 머리글", "별개 표", "미선택 표", "진단용 미확정 표", "선택 표", "반복 머리글"]
    for scale in (1, 1.25, 1.5, 2):
        context = browser.new_context(device_scale_factor=scale)
        try:
            page = context.new_page()
            page.goto(url)
            page.wait_for_function("typeof renderParsedTables === 'function'")
            for width in (360, 768, 1280):
                page.set_viewport_size({"width":width, "height":800})
                page.evaluate("""blocks => {
                  const panel=document.querySelector('#capture-data'), dialog=document.querySelector('#capture-view');
                  if(!dialog.open) dialog.showModal();
                  panel.replaceChildren(renderParsedTables({table:{blocks,truncated:true}}));
                }""", blocks)
                tables = page.locator(".capture-parsed table")
                expect(tables).to_have_count(len(blocks))
                for i, block in enumerate(blocks):
                    table = tables.nth(i)
                    expect(table.locator("caption")).to_have_text(f"{labels[i]} · 표시 {len(block['rows'])}행")
                    assert table.locator('th[scope="col"]').all_text_contents() == block["columns"]
                    assert table.locator("tbody tr").evaluate_all(
                        "rows => rows.map(r=>Array.from(r.cells,c=>c.textContent))") == block["rows"]
                expect(page.locator(".capture-parsed")).to_contain_text("중간 행이나 셀이 생략될 수 있습니다.")
                expect(page.locator(".capture-parsed")).to_contain_text("관측값으로 저장하지 않습니다")
                assert page.locator(".capture-parsed th").first.evaluate("e=>getComputedStyle(e).position") == "sticky"
                page.evaluate("""() => document.querySelector('.capture-parsed td').textContent='L'.repeat(500)""")
                assert page.locator(".parsed-scroll").first.evaluate("e=>e.scrollWidth>e.clientWidth")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                assert page.locator(".capture-parsed input, .capture-parsed select, .capture-parsed button").count() == 0
            # Preserve physical block boundaries until the source parser confirms the join.
            for status, repeats, expected_rows in (
                    ("parsed", 2, [8, 4, 4, 4, 1, 0]), ("partial", 1, [4, 4, 4, 4, 4, 1, 0]),
                    ("parse_error", 1, [4, 4, 4, 4, 4, 1, 0]), ("parsed", 0, [4, 4, 4, 4, 4, 1, 0])):
                page.evaluate("""([blocks,status,repeats]) => {
                  const result={table:{blocks,truncated:true},status,transport:"capture_limit",prompt_seen:true,
                                diagnostics:{repeated_headers_accepted:repeats}};
                  document.querySelector("#capture-data").replaceChildren(renderParsedTables(result));
                }""", [blocks, status, repeats])
                grids = page.locator(".capture-parsed table")
                assert grids.evaluate_all("ts => ts.map(t => t.tBodies[0].rows.length)") == expected_rows
                expect(page.locator(".capture-parsed")).to_contain_text("중간 행이나 셀이 생략될 수 있습니다.")
            page.evaluate("""() => document.querySelector('#capture-data').replaceChildren(renderParsedTables({table:{blocks:[]}}))""")
            expect(page.locator(".capture-parsed")).to_have_text("확인된 표 블록 없음")
        finally:
            context.close()


def verify_capture_contrast(browser, url):
    """Use the real inherited foreground and nearest painted background on both desktop themes."""
    for theme in ("light", "dark"):
        context = browser.new_context(color_scheme=theme)
        try:
            page = context.new_page()
            page.goto(url)
            page.wait_for_function("typeof captureEditor !== 'undefined'")
            ratios = page.evaluate("""() => {
              const dialog=document.querySelector('#capture-view'), panel=document.querySelector('#capture-data');
              dialog.showModal();
              const result={normalized:"first\\nsecond",command:"show cpuload",status:"parsed",
                table:{blocks:[{kind:"preview",columns:["Column"],rows:[["odd"],["even"]]}]}};
              panel.replaceChildren(captureEditor.renderNormalizedText(result),renderParsedTables(result));
              const rgb = color => color.match(/[0-9.]+/g).slice(0,3).map(Number);
              const lum = color => {
                const [r,g,b]=rgb(color).map(c=>c/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
                return .2126*r+.7152*g+.0722*b;
              };
              function contrast(color, background) {
                const a=lum(color), b=lum(background);
                return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
              }
              function background(node) {
                while(node) {
                  const color=getComputedStyle(node).backgroundColor;
                  if(color!=="rgba(0, 0, 0, 0)" && color!=="transparent") return color;
                  node=node.parentElement;
                }
                throw Error("Missing painted background");
              }
              const ratios={};
              for(const selector of [".parsed-scroll tbody tr:nth-child(1) td",".parsed-scroll tbody tr:nth-child(2) td",
                   ".parsed-scroll th",".parsed-preview caption",".normalized-gutter",".normalized-body",
                   ".normalized-tools output",".normalized-tools input",".normalized-tools button[aria-pressed]"]) {
                const node=panel.querySelector(selector);
                ratios[selector]=contrast(getComputedStyle(node).color,background(node));
              }
              const wrap=panel.querySelector('.normalized-tools button[aria-pressed]');
              wrap.click();
              ratios.wrapOn=contrast(getComputedStyle(wrap).color,background(wrap));
              wrap.focus();
              ratios.focus=contrast(getComputedStyle(wrap).outlineColor,background(wrap.parentElement));
              return ratios;
            }""")
            for label, ratio in ratios.items():
                assert ratio >= (3.0 if label == "focus" else 4.5), (theme, label, ratio)
        finally:
            context.close()
