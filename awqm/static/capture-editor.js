"use strict";

// A private view uses only its pinned payload. No request or parsing of observation rows occurs here.
const captureEditor = (() => {
  const titles = {
    "show ap radio-summary": "aps radios information",
    "show ap active details": "active ap table",
    "show ap database long": "ap database",
    "show ap association": "association table",
    "show ap bss-table": "aruba ap bss table"
  };
  const preferences = {query: "", wrap: false};
  const tidy = value => value.trim().replace(/\s+/g, " ").toLowerCase();
  const aliases = {"ap name":"name", "phy cap":"phy_cap", "eirp/max eirp":"eirp/maxeirp"};

  function confirmedHeaders(lines, blocks, title) {
    const found = [];
    for (let rule = 1; rule < lines.length; rule++) {
      const ruler = lines[rule];
      if (!/^\s*-+(?:[ \t]+-+)+\s*$/.test(ruler)) continue;
      const starts = Array.from(ruler.matchAll(/-+/g), match => match.index);
      const columns = blocks[found.length]?.columns;
      if (!columns || starts.length !== columns.length) continue;
      for (const height of [1, 2]) {
        const start = rule - height;
        if (start < 0) break;
        const headers = lines.slice(start, rule);
        const names = starts.map((pos, col) => tidy(headers.map(line => line.slice(pos, starts[col+1]).trim()).join(" ")));
        if (!names.every((name, i) => name === columns[i].toLowerCase() || aliases[name] === columns[i].toLowerCase())) continue;
        if (start >= 2 && /^[-=]+$/.test(lines[start-1].trim()) && tidy(lines[start-2]) !== title) return [];
        found.push({start, end:rule, raw:lines.slice(start, rule+1).join("\n")});
        break;
      }
    }
    return found.length === blocks.length ? found : [];
  }

  // Recognize complete, command-specific notes. The original bytes, including
  // spacing and case, still have to match the earlier paragraph before folding.
  const channel = 'channel followed by "*" indicates channel selected due to unsupported configured channel';
  const spectrum = '"spectrum" followed by "^" indicates local spectrum override in effect';
  const activeNotes = new Set([channel, spectrum,
    "channel flags: +/- = 40 mhz, e = 80 mhz, s = 160 mhz, e+e = 80 + 80 mhz (i.e. 36e+149e)",
    "cluster role: u = uac, a = aac, su = standby uac , sa = standby aac"]);
  const bssNotes = new Set([channel, spectrum,
    "fm (forward mode): t-tunnel, s-split, d-decrypt tunnel, b-bridge (s-standard, p-persistent, b-backup, a-always), n-anyspot",
    "cluster (cluster role): u-uac, a-aac, su-standby uac, sa-standby aac"]);
  const equalFlag = /^[a-z0-9][+-]?\s*=\s*[a-z0-9][a-z0-9 ./()+,%_-]*$/;
  const colonFlag = /^[a-z0-9]\s*:\s*[a-z0-9][a-z0-9 ./()+%_-]*$/;
  const phyType = /^(ht\s*:\s*high throughput|vht\s*:\s*very high throughput|he\s*:\s*high efficiency|eht\s*:\s*extremely high throughput)$/;
  const phyOption = /^(\d+(?:p\d+)?\s*:\s*\d+\s*mhz(?:\s*\+\s*\d+\s*mhz)?|t\s*:\s*turbo-rates\s*\(256-qam\))$/;

  function legendEnd(command, lines, start) {
    let next = start, last = start-1;
    const line = () => (lines[next]?.length <= 4096 ? tidy(lines[next]).replace(/\\r$/, "") : "");
    const sentence = () => line().replace(/\.$/, "");
    function consume() {
      last = next++;
      while (next < lines.length && !lines[next].trim()) next++;
    }
    function readFlags(delimiter, pattern) {
      const flag = /^flags(?:\s*:\s*(.*))?$/.exec(line());
      if (!flag) return;
      const valid = s => (s.endsWith(delimiter) ? s.slice(0,-1) : s)
        .split(delimiter).every(part => pattern.test(part.trim()));
      if (flag[1] && !valid(flag[1])) return;
      const before = [next,last];
      consume();
      const definitionsStart = next;
      while (valid(line())) consume();
      if (!flag[1] && next === definitionsStart) [next,last] = before;
    }
    if (command === "show ap radio-summary") {
      if (!/^ap followed by "\^" indicates that spe?ctrum monitoring is enabled? on the radio in ap mode$/.test(sentence())) return -1;
      consume();
      if (!/^ap followed by "\?" indicates that spe?ctrum monitoring is enabled? on a radio that does not support it$/.test(sentence())) return -1;
      consume();
    } else if (command === "show ap association") {
      if (sentence() !== "the phy column shows client's operational capabilities for current association") return -1;
      consume();
      readFlags(",",colonFlag);
      const phyDef = value => {
        const [type,...options] = value.replace(/;$/, "").split(";").map(s => s.trim());
        return phyType.test(type) && options.every(s => phyOption.test(s));
      };
      const heading = /^phy details\s*:\s*(.*)$/.exec(line());
      if (heading && phyDef(heading[1])) {
        consume();
        while (phyDef(line())) consume();
        if (/^<n>ss\s*:\s*<n> spatial streams$/.test(line())) consume();
      }
    } else if (command === "show ap bss-table") {
      while (bssNotes.has(sentence())) consume();
      readFlags(";",equalFlag);
    } else if (command === "show ap active details" || command === "show ap database long") {
      readFlags(";",equalFlag);
      if (command === "show ap active details") while (activeNotes.has(sentence())) consume();
    }
    return last;
  }

  function buildNormalizedSegments(result) {
    const lines = result.normalized.split("\n");
    const blocks = result.table?.blocks || [];
    const folds = [];
    const title = titles[result.command];
    if (title && result.status === "parsed" && !result.incomplete && !result.truncated && !result.table?.truncated &&
        blocks[0]?.kind === "selected" && blocks.every((b,i) => !i || b.kind === "repeated") &&
        lines.some(line => tidy(line) === title)) {
      const headers = confirmedHeaders(lines, blocks, title);
      if (headers.length) {
        for (const header of headers.slice(1)) {
          if (header.raw === headers[0].raw) folds.push([header.start,header.end,"반복 머리글"]);
        }
        const known = new Set(), headerStarts = new Set(headers.map(h => h.start));
        const sameLayout=headers.every(h=>h.raw===headers[0].raw);
        for (let i=0; i<lines.length; i++) {
          const end = legendEnd(result.command, lines, i);
          if (end < i) continue;
          // Recognize complete notes only at a table boundary. Different layouts retain their evidence.
          let following=end+1;
          while (following<lines.length && !lines[following].trim()) following++;
          const boundary=lines[following] || "";
          if (!sameLayout ||
              !(headerStarts.has(following) || tidy(boundary)===title ||
                /^(?:Total Radios|Total APs|Num APs|Num Clients|Num Associations):\s*\d+\s*$/i.test(boundary.trim()))) continue;
          const key = lines.slice(i,end+1).join("\n");
          if (known.has(key)) folds.push([i,end,"반복 설명문"]);
          else known.add(key);
          i=end;
        }
      }
    }
    const segments = [];
    let next = 0;
    for (const [start,end,kind] of folds.sort((a,b) => a[0]-b[0])) {
      if (start < next) continue;
      if (start > next) segments.push({startLine:next+1,endLine:start,kind:"본문",foldable:false});
      segments.push({startLine:start+1,endLine:end+1,kind,foldable:true});
      next=end+1;
    }
    if (next < lines.length) segments.push({startLine:next+1,endLine:lines.length,kind:"본문",foldable:false});
    return segments;
  }

  function literalMatches(text, query) {
    if (!query) return [];
    // Keep the original UTF-16 offsets even for case mappings that expand, such as İ.
    const lower = text.toLowerCase(), needle = query.toLowerCase(), offsets = [];
    if (lower.length !== text.length) {
      let pos=0;
      for (const ch of text) {
        for (let i=0; i<ch.toLowerCase().length; i++) offsets.push(pos + Math.min(i, ch.length-1));
        pos += ch.length;
      }
      offsets.push(text.length);
    }
    const matches=[];
    for (let at=lower.indexOf(needle); at!==-1; at=lower.indexOf(needle,at+needle.length)) {
      const end=at+needle.length;
      matches.push([offsets.length ? offsets[at] : at, offsets.length ? offsets[end-1]+1 : end]);
    }
    return matches;
  }

  function clearHighlights() {
    CSS.highlights?.delete("normalized-matches");
    CSS.highlights?.delete("normalized-current");
    CSS.highlights?.delete("normalized-source-header");
    CSS.highlights?.delete("normalized-source-row");
  }
  function reset() {
    clearHighlights();
    preferences.query = "";
    preferences.wrap = false;
  }

  // Group short lines in the same text node. Budget wide/fallback glyphs generously
  // and expand tabs to the same 8-column stops as the editor. Longer lines wrap alone.
  function fitsShortRun(line) {
    if (line.length > 12) return false;
    let columns = 0;
    for (const ch of line) {
      if (ch === "\t") columns += 8 - columns % 8;
      else columns += ch.codePointAt(0) <= 127 ? 1 : 4;
      if (columns > 12) return false;
    }
    return true;
  }

  function renderNormalizedText(result, navigation) {
    const root=el("div"); root.className="capture-normalized";
    const toolbar=el("div"); toolbar.className="normalized-tools";
    const search=el("input"); search.type="search"; search.value=preferences.query;
    search.placeholder="대소문자 구분 없이 문자열 검색"; search.setAttribute("aria-label",search.placeholder);
    const count=el("output"); count.setAttribute("aria-live","polite");
    function button(label, click) {
      const node=el("button",label); node.type="button"; node.addEventListener("click",click); return node;
    }
    const prev=button("이전",()=>move(-1)), next=button("다음",()=>move(1));
    const wrap=button("줄바꿈",()=>{preferences.wrap=!preferences.wrap; paint();});
    const expand=button("모두 펼치기",()=>{folded.clear(); paint();});
    const collapse=button("확인된 반복 구간 접기",()=>{for(const s of segments) if(s.foldable) folded.add(s.startLine); paint();});
    toolbar.append(search,count,prev,next,wrap,expand,collapse);
    const viewport=el("div"); viewport.className="normalized-viewport"; viewport.tabIndex=0;
    viewport.setAttribute("aria-label","정규화 텍스트 본문");
    root.append(toolbar,viewport);
    const lines=result.normalized.split("\n"), segments=buildNormalizedSegments(result);
    const folded=new Set(segments.filter(s=>s.foldable).map(s=>s.startLine));
    const starts=[0];
    for(const line of lines) starts.push(starts.at(-1)+line.length+1);
    let matches=literalMatches(result.normalized,search.value), active=matches.length ? 0 : -1;
    let chunks=[], source=null;
    function rangeFor(chunk, from, to) {
      const range=new Range();
      range.setStart(chunk.node,from-chunk.offset);
      range.setEnd(chunk.node,to-chunk.offset);
      return range;
    }
    function highlight(scroll) {
      clearHighlights();
      paintSource(false);
      count.textContent=search.value ? (active+1)+" / "+matches.length : "검색어 없음";
      prev.disabled=next.disabled=!matches.length;
      if(!matches.length) return;
      const hits=new Highlight();
      let i=0, current;
      for(const chunk of chunks) {
        while (i<matches.length && matches[i][0]<chunk.offset) i++;
        while (i<matches.length && matches[i][1]<=chunk.end) {
          const begin=matches[i][0]; let end=matches[i][1];
          // Consecutive hits can share a paint range even when every character matches.
          do {
            if(i===active) current=rangeFor(chunk,matches[i][0],matches[i][1]);
            end=matches[i++][1];
          } while(i<matches.length && matches[i][0]===end && matches[i][1]<=chunk.end);
          hits.add(rangeFor(chunk,begin,end));
        }
      }
      CSS.highlights.set("normalized-matches",hits);
      if(current) {
        CSS.highlights.set("normalized-current",new Highlight(current));
        if(scroll) {
          const box=viewport.getBoundingClientRect(), hit=current.getBoundingClientRect();
          viewport.scrollTop+=hit.top-box.top-viewport.clientHeight/2;
          if(!preferences.wrap && (hit.left<box.left || hit.right>box.right)) viewport.scrollLeft+=hit.left-box.left-60;
        }
      }
    }
    function paintSource(scroll) {
      if (!source) return;
      let target;
      for (const [field, style] of [["header","normalized-source-header"],["line","normalized-source-row"]]) {
        const ranges=[];
        for (const n of source[field]) {
          const begin=starts[n-1], end=begin+lines[n-1].length;
          const chunk=chunks.find(c=>c.offset<=begin && c.end>=end);
          if (!chunk || end===begin) continue;
          const range=rangeFor(chunk,begin,end);
          ranges.push(range);
          if (field==="line" && !target) target=range;
        }
        if (ranges.length && CSS.highlights) CSS.highlights.set(style,new Highlight(...ranges));
      }
      if (scroll && target) {
        viewport.scrollTop+=target.getBoundingClientRect().top-viewport.getBoundingClientRect().top-viewport.clientHeight/3;
        viewport.scrollLeft=0;
      }
    }
    if (navigation) navigation.reveal=(span,scroll=true)=>{
      source=span;
      if (span) {
        for (const n of [...span.header,...span.line]) {
          const segment=segments.find(s=>s.startLine<=n && n<=s.endLine);
          if (segment) folded.delete(segment.startLine);
        }
      }
      paint();
      if (scroll) paintSource(true);
    };
    function paint() {
      viewport.classList.toggle("soft-wrap",preferences.wrap);
      wrap.setAttribute("aria-pressed",String(preferences.wrap));
      const frag=document.createDocumentFragment(); chunks=[];
      for(const s of segments) {
        if(s.foldable) {
          const hidden=folded.has(s.startLine), size=s.endLine-s.startLine+1;
          const toggle=button(s.kind+" · 정규화 원문 "+s.startLine+"–"+s.endLine+"줄 · "+size+"줄 "+(hidden?"접힘":"펼침"),()=>{
            if(folded.has(s.startLine)) folded.delete(s.startLine); else folded.add(s.startLine);
            paint(); viewport.querySelector('[data-start="'+s.startLine+'"]').focus({preventScroll:true});
          });
          toggle.dataset.start=String(s.startLine); toggle.setAttribute("aria-expanded",String(!hidden)); frag.append(toggle);
          if(hidden) continue;
        }
        for(let lo=s.startLine-1;lo<s.endLine;) {
          const limit=Math.min(lo+64,s.endLine);
          let hi=limit;
          if(preferences.wrap) {
            hi=lo+1;
            if(fitsShortRun(lines[lo])) while(hi<limit && fitsShortRun(lines[hi])) hi++;
          }
          const row=el("div"); row.className="normalized-lines";
          if(preferences.wrap && hi-lo>1) row.classList.add("normalized-short-run");
          const gutter=el("span",Array.from({length:hi-lo},(_,i)=>String(lo+i+1)).join("\n"));
          gutter.className="normalized-gutter"; gutter.setAttribute("aria-hidden","true");
          const body=el("span"); body.className="normalized-body";
          const offset=starts[lo], end=Math.min(starts[hi],result.normalized.length);
          const node=document.createTextNode(result.normalized.slice(offset,end));
          body.append(node); row.append(gutter,body); frag.append(row); chunks.push({offset,end,node});
          lo=hi;
        }
      }
      viewport.replaceChildren(frag);
      expand.disabled=collapse.disabled=!segments.some(s=>s.foldable);
      highlight(false);
    }
    function reveal(scroll) {
      if(active>=0) {
        const at=matches[active][0];
        const target=segments.find(s=>folded.has(s.startLine) && starts[s.startLine-1]<=at && at<starts[s.endLine]);
        if(target) {folded.delete(target.startLine); paint();}
      }
      highlight(scroll);
    }
    function move(by) {
      if(matches.length) {active=(active+by+matches.length)%matches.length; reveal(true);}
    }
    search.addEventListener("input",()=>{
      preferences.query=search.value;
      matches=literalMatches(result.normalized,search.value); active=matches.length ? 0 : -1; reveal(true);
    });
    search.addEventListener("keydown",e=>{
      if(e.key==="Enter" && !e.isComposing && e.keyCode!==229) {e.preventDefault(); move(e.shiftKey?-1:1);}
    });
    paint(); reveal(false);
    return root;
  }
  return {buildNormalizedSegments, renderNormalizedText, reset, clearHighlights};
})();

// The captured blocks keep the original rulers for the normalized-text viewer.
// Group only rows that the parser accepted in this same completed response.
function parsedDisplayBlocks(result) {
  const blocks=result.table.blocks;
  const repeated=blocks.filter(block => block.kind==="repeated").length;
  const accepted=result.diagnostics?.repeated_headers_accepted;
  if (!repeated || result.status!=="parsed" || !result.prompt_seen ||
      !["complete","capture_limit"].includes(result.transport) ||
      !Number.isInteger(accepted) || accepted < repeated) return blocks;

  const groups=[];
  for (const block of blocks) {
    const last=groups.at(-1);
    if (block.kind==="repeated" && last?.kind==="selected" && last.columns.length &&
        last.columns.length===block.columns.length &&
        last.columns.every((column, index) => column===block.columns[index])) {
      last.rows.push(...block.rows);
      last.joined=true;
    } else {
      groups.push({...block, rows:block.rows.slice()});
    }
  }
  return groups;
}

function renderParsedTables(result) {
  const names={selected:"선택 표", repeated:"반복 머리글", separate:"별개 표", rejected:"미선택 표", preview:"진단용 미확정 표"};
  const wrap=el("div"); wrap.className="capture-parsed";
  for (const block of parsedDisplayBlocks(result)) {
    const scroller=el("div");
    scroller.className="parsed-scroll"; scroller.tabIndex=0;
    const label=block.joined ? "연결된 표" : (names[block.kind] || "표");
    const table=el("table"), caption=el("caption",label+" · 표시 "+block.rows.length+"행");
    table.append(caption);
    const header=table.createTHead().insertRow();
    for(const name of block.columns) {
      const column=el("th",name); column.scope="col"; header.append(column);
    }
    const body=table.createTBody();
    for(const values of block.rows) {
      const row=body.insertRow();
      for(const value of values) row.append(el("td",value));
    }
    if(block.kind==="preview") {
      scroller.classList.add("parsed-preview");
      wrap.append(el("p","열을 구분할 수 있는 행을 표시합니다. 이 미리보기는 관측값으로 저장하지 않습니다."));
    }
    scroller.setAttribute("aria-label",caption.textContent); scroller.append(table); wrap.append(scroller);
  }
  if(!result.table.blocks.length) wrap.append(el("p","확인된 표 블록 없음"));
  if(result.table.truncated) wrap.append(el("p","표 보관 한도로 중간 행이나 셀이 생략될 수 있습니다."));
  return wrap;
}
