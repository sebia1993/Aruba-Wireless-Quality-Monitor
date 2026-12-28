"""Synthetic browser regression for per-Radio row alignment."""
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BROWSER = os.environ.get("AWQM_TEST_CHROMIUM")


@unittest.skipUnless(BROWSER and Path(BROWSER).is_file(), "explicit test Chromium required")
class ApRadioLineGeometryTests(unittest.TestCase):
    def test_wrapped_line_keeps_three_columns_aligned_and_hidden_column_can_return(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=BROWSER, args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.set_content('''<table data-column-schema="obs-ap"><tbody><tr>
                  <td style="width:100px"><div class="ap-radio-stack" id="band"></div></td>
                  <td><div class="ap-radio-stack" id="usage"></div></td>
                  <td><div class="ap-radio-stack" id="interference"></div></td>
                </tr></tbody></table>''')
                page.add_script_tag(path=str(ROOT / "awqm/static/diagnostic-dom.js"))
                page.add_style_tag(path=str(ROOT / "awqm/static/unified.css"))
                page.evaluate('''() => {
                  const rs = [
                    {id:"a", label:"2.4GHz · ch6 · 갱신 지연 · 긴 상태 이름으로 여러 줄을 확인", status:"delayed",
                     utilization:70, utilization_status:"delayed", interference:null, interference_status:"unmeasured"},
                    {id:"b", label:"5GHz · ch36", status:"observed",
                     utilization:0, utilization_status:"observed", interference:3, interference_status:"observed"},
                  ];
                  const api = AwqmDiagnosticDom;
                  for(const [op,opts,want] of [
                    [{total_clients:0,client_total:{state:"confirmed"}},{current:true},"0대"],
                    [{total_clients:17,client_total:{state:"radio_sum"}},{current:true},"17대"],
                    [{total_clients:null,partial_clients:5,client_total:{state:"partial",valid_radios:1,expected_radios:3}},{current:true},"부분 관측 1/3 · 확인분 5대"],
                    [{partial_clients:5,client_total:{state:"partial",valid_radios:1}},{current:true},"부분 관측 · 확인분 5대"],
                    [{concurrent_clients:37},{current:true},"이전 응답 · Radio 최대 37대"],
                    [{total_clients:17,client_total:{state:"radio_sum"}},{current:false},"현재 미확인"],
                    [{total_clients:17,client_total:{state:"confirmed"}},{current:true,maintained:true},"17대"],
                    [{total_clients:null,concurrent_clients:40,client_total:{state:"withheld"}},{current:true},"합계 보류"],
                    [{client_total:{state:"withheld",reason:"association_conflict"}},{current:true},"합계 보류 · 단말 소속 충돌"],
                    [{client_total:{state:"withheld",reason:"association_mismatch"}},{current:true},"합계 보류 · Radio와 단말 목록 수 불일치"],
                    [{client_total:{state:"withheld",reason:"different_rounds"}},{current:true},"합계 보류 · 수집 시점 불일치"],
                    [{client_total:{state:"withheld",reason:"toString"}},{current:true},"합계 보류"],
                  ]) {
                    if(api.apClientTotal(op,opts).textContent!==want)throw Error("wrong client total: "+want);
                  }
                  for(const state of ["confirmed","radio_sum"]){
                    const op={total_clients:17,clients_by_band:{"2.4GHz":4,"5GHz":13},client_total:{state}};
                    if(api.apClientTotal(op,{current:true}).textContent!=="17대")throw Error("list shows extra text");
                    const desc=api.apClientTotal(op,{current:true,explain:true}).querySelector("small").textContent;
                    if(!desc.includes("2.4 GHz 4대 · 5 GHz 13대")||
                      !desc.includes(state==="confirmed"?"대수가 일치":"대조는 미확인"))throw Error("missing aggregation basis");
                  }
                  const cells = api.apRadioColumns(rs, {labelNode:x=>x, metricNode:x=>x+"%"});
                  for(const [i,col] of [...document.querySelectorAll(".ap-radio-stack")].entries())
                    col.replaceWith(Object.assign(cells[i],{id:col.id}));
                  if (!document.querySelector("#usage [data-ap-radio-line=a]").textContent.includes("갱신 지연")) throw Error("stale label missing");
                  if (document.querySelector("#usage [data-ap-radio-line=a]").textContent.includes("70%")) throw Error("stale metric leaked");
                  if (document.querySelector("#usage [data-ap-radio-line=b]").textContent !== "0%") throw Error("measured zero lost");
                  if (api.apRadioColumns(null) !== null) throw Error("legacy fallback lost");
                  window.stopLayout = AwqmDiagnosticDom.alignApRadioRows(document.querySelector("table"));
                }''')
                second = '[data-ap-radio-line="b"]'
                page.wait_for_function('''sel => {
                    const nodes = [...document.querySelectorAll(sel)];
                    return nodes.length === 3 && new Set(nodes.map(n=>n.getBoundingClientRect().y)).size === 1;
                }''', arg=second)
                page.locator("#band").evaluate('e => e.parentElement.hidden=true')
                page.locator("#band").evaluate('e => e.parentElement.hidden=false')
                page.locator("#band [data-ap-radio-line=a] .ap-radio-line-content").evaluate(
                    """el => {el.style.fontSize='28px'; el.textContent+=' · 더 긴 상태를 추가합니다';}"""
                )
                page.wait_for_function('''sel => {
                    const nodes = [...document.querySelectorAll(sel)];
                    const first = document.querySelector("#band [data-ap-radio-line=a] .ap-radio-line-content");
                    return first.getBoundingClientRect().height > 40 &&
                           new Set(nodes.map(n=>n.getBoundingClientRect().y)).size === 1;
                }''', arg=second)
                page.evaluate("window.stopLayout()")
            finally:
                browser.close()
