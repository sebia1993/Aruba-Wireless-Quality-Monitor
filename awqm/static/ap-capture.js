"use strict";

// Render only line identities that the local collector verified for this capture.
const apCapture = (() => {
  const unavailable = {
    identity_unconfirmed:"같은 수집에서 이 AP의 물리 식별 정보를 확인할 수 없습니다.",
    retention_limited:"보관 한도에 도달해 선택한 AP의 행을 확인할 수 없습니다.",
    source_unavailable:"보관된 수집에서 선택한 AP와 연결된 행을 확인할 수 없습니다."
  };
  function button(text, click) {
    const b=el("button",text); b.type="button"; b.addEventListener("click",click);
    return b;
  }
  function validSpan(span,size) {
    const valid=list=>Array.isArray(list) && list.every(n=>Number.isSafeInteger(n) && n>=1 && n<=size);
    return span && valid(span.line) && span.line.length && valid(span.header) ? span : null;
  }
  function sourceText(pre, lines, spans, current, excerpt) {
    const marks=new Map();
    for (const span of spans) {
      for (const n of span.header) marks.set(n,"header");
      for (const n of span.line) marks.set(n,"row");
    }
    for (const n of current?.line || []) marks.set(n,"current");
    const fragment=document.createDocumentFragment();
    let previous=0, hit;
    for (const n of [...marks.keys()].sort((a,b)=>a-b)) {
      if (excerpt) {
        if (previous) fragment.append(n===previous+1 ? "\n" : "\n…\n");
      } else {
        if (previous) fragment.append("\n");
        if (n>previous+1) fragment.append(lines.slice(previous,n-1).join("\n")+"\n");
      }
      const mark=el("mark",lines[n-1]);
      mark.className="capture-source-"+marks.get(n);
      mark.dataset.sourceLine=String(n);
      if (!hit && marks.get(n)==="current") hit=mark;
      fragment.append(mark); previous=n;
    }
    if (!excerpt && previous<lines.length) {
      if (previous) fragment.append("\n");
      fragment.append(lines.slice(previous).join("\n"));
    }
    pre.replaceChildren(fragment);
    return hit;
  }
  function render(panel,result,{section,renderRawConsole,fullParsed}) {
    const scope=result.ap_scope || {};
    const lines={raw:result.raw.split("\n"),normalized:result.normalized.split("\n")};
    const rows=(scope.status==="available" && Array.isArray(scope.rows) ? scope.rows : []).map(row=>({
      cells:row.cells, selected:row.selected===true, raw:validSpan(row.raw,lines.raw.length),
      normalized:validSpan(row.normalized,lines.normalized.length)
    }));
    const reason=unavailable[scope.status] || unavailable.source_unavailable;
    const locationMissing=result.truncated ? "보관 범위에서 해당 줄 위치를 확인할 수 없습니다." :
      "이 수집에서 해당 줄 위치를 확인할 수 없습니다.";
    const tools=el("div"), sections=el("div"), status=el("p"), position=el("output");
    tools.className="capture-scope-tools"; tools.setAttribute("role","group");
    tools.setAttribute("aria-label","원문 표시 범위"); position.setAttribute("aria-live","polite");
    let scoped=true, index=Math.max(0,rows.findIndex(row=>row.selected));
    let rawPre,normPre,normNav,rawPane,normPane,tablePane,rawMissing,normMissing;
    const linked=rows.map((row,i)=>row.raw || row.normalized ? i : -1).filter(i=>i>=0);
    function setScope(value) {
      scoped=value; paint();
    }
    const only=button("선택 AP만",()=>setScope(true));
    const all=button("보관된 전체 응답",()=>setScope(false));
    const next=button("다음 일치 행",()=>{
      index=linked[(linked.indexOf(index)+1)%linked.length];
      highlight(true);
    });
    next.disabled=linked.length<2;
    const toTable=button("③ 파싱된 표로 이동",()=>{
      tablePane.open=true;
      tablePane.querySelector("summary").focus();
      tablePane.scrollIntoView({block:"nearest"});
    });
    tools.append(only,all,next,position,toTable); panel.append(tools,status,sections);
    function jump(i,key) {
      index=i; scoped=false; paint();
      const pane=key==="raw" ? rawPane : normPane;
      pane.open=true;
      pane.scrollIntoView({block:"nearest"});
      const target=key==="raw" ? rawPre : pane.querySelector(".normalized-viewport");
      target.focus({preventScroll:true}); highlight(true);
    }
    function highlight(scroll=false) {
      const row=rows[index], raw=row?.raw, norm=row?.normalized;
      const ordinal=linked.indexOf(index);
      position.textContent=ordinal<0 ? "" : "일치 행 "+(ordinal+1)+" / "+linked.length;
      const rawSpans=scoped ? rows.map(r=>r.raw).filter(Boolean) : raw ? [raw] : [];
      const hit=sourceText(rawPre,lines.raw,rawSpans,raw,scoped);
      rawMissing.hidden=Boolean(raw);
      if (scoped) {
        const spans=rows.map(r=>r.normalized).filter(Boolean);
        const normHit=sourceText(normPre,lines.normalized,spans,norm,true);
        normMissing.hidden=Boolean(norm);
        if (scroll && normHit) normPre.scrollTop+=normHit.getBoundingClientRect().top-normPre.getBoundingClientRect().top-normPre.clientHeight/3;
      } else {
        normMissing.hidden=Boolean(norm);
        normNav.reveal(norm,scroll);
      }
      if (scroll && hit) rawPre.scrollTop+=hit.getBoundingClientRect().top-rawPre.getBoundingClientRect().top-rawPre.clientHeight/3;
    }
    function apTable() {
      const wrap=el("div"); wrap.className="capture-parsed";
      if (!rows.length) {wrap.append(el("p",reason)); return wrap;}
      const box=el("div"), table=el("table");
      box.className="parsed-scroll"; box.tabIndex=0;
      const caption=el("caption",(scope.ap_name || "선택 AP")+" · 확인된 "+rows.length+"행");
      table.append(caption); box.setAttribute("aria-label",caption.textContent);
      const head=table.createTHead().insertRow();
      for (const name of ["관측",...scope.columns,"원문 위치"]) {
        const th=el("th",name); th.scope="col"; head.append(th);
      }
      const body=table.createTBody();
      rows.forEach((row,i)=>{
        const tr=body.insertRow(); tr.classList.toggle("capture-selected-radio",row.selected);
        tr.insertCell().textContent=row.selected ? "선택 Radio" : "같은 AP";
        for (const cell of row.cells) tr.insertCell().textContent=cell;
        const controls=tr.insertCell();
        if (row.raw) controls.append(button("① 원문에서 이 행 보기",()=>jump(i,"raw")));
        if (row.normalized) controls.append(button("② 정규화에서 이 행 보기",()=>jump(i,"normalized")));
        if (!controls.childNodes.length) controls.textContent=locationMissing;
      });
      box.append(table); wrap.append(box); return wrap;
    }
    function paint() {
      captureEditor.clearHighlights();
      only.setAttribute("aria-pressed",String(scoped)); all.setAttribute("aria-pressed",String(!scoped));
      status.textContent="같은 수집 시점에 보관한 전체 명령 응답";
      if (scoped) {
        status.textContent=rows.length ? (scope.ap_name || "선택 AP")+" · 같은 수집에서 확인한 "+rows.length+"행" : reason;
        if (rows.length && scope.partial) status.append(rows.some(row=>row.selected) ?
          " · 일부 Radio 행은 보관 범위에서 확인할 수 없습니다." : " · 클릭한 Radio의 행은 보관 범위에서 확인할 수 없습니다.");
      }
      sections.replaceChildren();
      const raw=renderRawConsole({...result,raw:""}); rawPre=raw.querySelector("pre");
      rawPre.setAttribute("aria-label",scoped ? "선택 AP의 SSH 원문 발췌" : "SSH 수신 원문 출력");
      rawMissing=el("p",locationMissing); raw.append(rawMissing);
      rawPane=section(sections,scoped ? "① SSH 수신 원문 · 선택 AP 발췌" : "① SSH 수신 원문",raw);
      normMissing=el("p",locationMissing);
      let normalized;
      if (scoped) {
        normalized=el("div"); normPre=el("pre"); normPre.className="capture-normalized-excerpt";
        normPre.tabIndex=0; normPre.setAttribute("aria-label","선택 AP의 정규화 텍스트 발췌");
        normalized.append(normPre);
      } else {
        normNav={}; normalized=captureEditor.renderNormalizedText(result,normNav);
      }
      normalized.append(normMissing);
      normPane=section(sections,scoped ? "② 정규화 후 텍스트 · 선택 AP 발췌" : "② 정규화 후 텍스트",normalized);
      tablePane=section(sections,"③ 파싱된 표",scoped ? apTable() : fullParsed());
      highlight();
    }
    paint();
  }
  return {render};
})();
