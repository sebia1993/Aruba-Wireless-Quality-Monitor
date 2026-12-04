"use strict";

// This workspace reads published observations. Only the desktop adapter can open
// the separately authorized, short-lived CLI captures from a WLC collection.
window.AwqmObservation = (() => {
  const desktop = document.body.dataset.host === "desktop";
  const labels = {radio:"Radio 관측", ap:"AP 인벤토리", commands:"명령 결과", ssid:"SSID / BSSID"};
  const fields = ["q","controller","band","freshness","risk_status","channel"];
  const states = {NORMAL:"정책 정상", WATCH:"주의", DETECTED:"최초 위험", PERSISTENT:"지속 위험",
    RECOVERING:"회복 관측 중", RESOLVED:"RF 정책 정상화", UNKNOWN:"판정 보류", attention:"Radio 확인 대상"};
  const commandStates = {success:"수집 성공",partial:"부분 수집",permission_denied:"권한 부족",
    unsupported:"명령 미지원",parse_error:"응답 해석 실패",transport_error:"통신 오류"};
  let tab="radio", scope={}, page=1, sort="risk", serial=0, container, surface, result, actions, drawer;
  let explicitEntry=false, lastBoardScope=null, scheduled;
  const node=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n;};
  function button(label, run) {const n=node("button",label);n.type="button";n.onclick=run;return n;}
  const time=n=>Number.isFinite(n)?new Date(n*1000).toLocaleString("ko-KR",{timeZone:"Asia/Seoul",hour12:false})+" KST":"미관측";
  const value=n=>n??"미측정";
  const fresh=r=>r.freshness==="observed"?"최근 관측":"오래됨 / 미확인";
  function statusBadge(r) {
    const label=r.risk_status==="DETECTED" && r.rf_assessment?.risk_evidence?.consecutive_bad!==1?
      "위험 감지":states[r.risk_status]||states.UNKNOWN;
    const badge=node("span",label,"observation-badge");
    badge.dataset.state=r.risk_status||"UNKNOWN";
    return badge;
  }
  function percentage(raw, stale, utilization) {
    const cell=node("span",null,"observation-percent");
    if(!Number.isFinite(raw)||raw<0||raw>100){cell.textContent="미측정";cell.dataset.tone="unknown";return cell;}
    cell.dataset.tone=stale?"old":raw>=(utilization?75:30)?"high":"normal";
    cell.append(node(utilization?"strong":"span",(stale?"이전 ":"")+raw+"%"));
    if(utilization){
      const meter=node("meter");meter.min=0;meter.max=100;meter.value=raw;
      meter.setAttribute("aria-hidden","true");cell.append(meter);
    }
    return cell;
  }
  function radioLink(r) {
    const name=button(r.ap_name||"이름 미확인",()=>showRadio(r));
    name.className="observation-link";name.dataset.observationId=r.id;return name;
  }
  function radioCells(r) {
    const name=node("div",null,"observation-identity");name.append(radioLink(r));
    if(r.radio_slot!=null)name.append(node("small","Radio "+r.radio_slot,"observation-meta"));
    const stale=r.freshness!=="observed", status=node("div",null,"observation-row-state");
    status.append(statusBadge(r),node("small",fresh(r),"observation-meta"));
    const source=button("원문",()=>showRadio(r,"cli"));source.className="observation-source";source.dataset.observationId="cli-"+r.id;
    const clients=r.clients==null?"미측정":(stale?"이전 ":"")+r.clients;
    return [name,r.controller,r.band,r.channel,percentage(r.utilization,stale,true),
      percentage(r.interference,stale,false),r.noise,clients,status,time(r.observed_at),source];
  }
  function apCells(r) {
    const group=r.ap_summary, radios=node("div",null,"observation-identity");
    radios.append(node("strong",group.radio_count+"개"),node("small",group.bands.join(" · "),"observation-meta"));
    const state=node("div",null,"observation-row-state");
    state.append(statusBadge(group),node("small","최근 관측 "+group.observed_radio_count+" / "+group.radio_count,"observation-meta"));
    const details=button("Radio 상세",()=>showRadio(r));details.dataset.observationId="ap-"+r.id;
    return [radioLink(r),group.controllers.join(" · "),radios,value(group.client_sum),state,details];
  }
  function table(headers, rows) {
    const wrap=node("div",null,"table-wrap"), t=node("table"), head=t.createTHead().insertRow(), body=t.createTBody();
    for(const h of headers){const th=node("th",h);th.scope="col";head.append(th);}
    for(const row of rows){const tr=body.insertRow();for(const v of row){
      const td=tr.insertCell();if(v instanceof Node)td.append(v);else td.textContent=value(v);
    }}
    wrap.append(t);return wrap;
  }
  function params() {
    const query=new URLSearchParams({q:scope.q||"",sort});
    for(const k of fields)if(scope[k])query.set(k,scope[k]);
    return query;
  }
  function closeDrawer(){if(drawer?.open)drawer.close();drawer?.remove();drawer=null;}
  function dialog(title, subtitle) {
    const source=document.activeElement?.dataset.observationId || drawer?.dataset.observationOrigin;
    closeDrawer();
    const d=node("dialog",null,"observation-drawer"), h=node("header"), name=node("h3",title);
    name.id="observation-drawer-title";d.setAttribute("aria-labelledby",name.id);
    h.append(name,button("닫기",()=>d.close()));d.append(h,node("p",subtitle,"observation-meta"));
    if(source)d.dataset.observationOrigin=source;
    document.body.append(d);drawer=d;
    d.addEventListener("close",()=>{
      if(drawer===d)drawer=null;
      d.remove();
      if(source && document.activeElement===document.body)
        surface?.querySelector('[data-observation-id="'+CSS.escape(source)+'"]')?.focus({preventScroll:true});
    },{once:true});
    d.addEventListener("click",event=>{if(event.target!==d)return;const r=d.getBoundingClientRect();
      if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)d.close();
    });
    d.showModal();return d;
  }
  function detailTabs(parent, show, initial="metrics") {
    const bar=node("div",null,"observation-tabs"), body=node("div",null,"observation-drawer-body");
    let generation=0;
    function select(key) {
      const current=++generation;
      for(const b of bar.children)b.setAttribute("aria-pressed",String(b.dataset.section===key));
      body.replaceChildren();
      show(key,body,()=>parent.open&&generation===current);
    }
    for(const [key,label] of [["metrics","관측 상세"],["trend","품질 추세"],["cli","CLI 원문"]]){
      const b=button(label,()=>select(key));b.dataset.section=key;bar.append(b);
    }
    parent.append(bar,body);select(initial);
  }
  function localRow(headers,row,name,controller) {
    const ap=row[headers.indexOf("AP 이름")], d=dialog(ap||name,[controller,name,"수집 표"].filter(Boolean).join(" · "));
    detailTabs(d,(key,body)=>{
      if(key==="metrics"){
        const box=assessmentRegion(body);
        renderAssessment(box,{controller},"수집 표의 행만으로는 물리 Radio를 식별할 수 없습니다.");
        if(ap)box.append(button("관련 Radio 검색",()=>{d.close();open("radio",{q:ap,controller});}));
        const dl=node("dl",null,"observation-values");
        headers.forEach((h,i)=>dl.append(node("dt",h),node("dd",value(row[i]))));body.append(dl);
      }else if(key==="trend"){
        body.append(node("p","이 수집 표에는 저장된 Radio 이력 식별자가 없습니다. AP 이름으로 관측 후보를 찾고 WLC와 대역을 대조하세요."));
        if(ap)body.append(button("관련 Radio 검색",()=>{d.close();open("radio",{q:ap,controller});}));
      }else{
        if(ap && controller){
          body.append(node("p","이 수집 표에는 물리 Radio 식별자가 없습니다. 같은 WLC의 관측 목록에서 AP 이름과 대역을 확인한 뒤 원문을 여세요."),
            button("관련 Radio 선택",()=>{d.close();open("radio",{q:ap,controller});}));
        }
        if(controller)body.append(button("이 WLC의 명령 결과 열기",()=>{d.close();open("commands",{controller});}));
        else body.append(node("p","이 행의 WLC를 단일 등록 장비로 확인할 수 없습니다."));
      }
    });
  }
  const metricLabels={utilization:"채널 사용률",interference:"간섭률",noise:"Noise Floor"};
  function scoreText(row) {
    const a=row.rf_assessment;
    if(!Number.isFinite(a?.score)||!["attested","reference"].includes(a.mode))return "산정 보류";
    return (a.mode==="attested"?"승인 ":"참고 ")+a.score+"/100";
  }
  function assessmentRegion(parent) {
    const box=node("section",null,"rf-assessment");
    box.setAttribute("aria-label","RF 품질과 위험 상태");parent.append(box);return box;
  }
  function measureReason(row) {
    const a=row.rf_assessment;
    if(!a)return "이 관측의 RF 평가 정보를 확인할 수 없습니다.";
    const fields=(a.fields||[]).map(key=>metricLabels[key]).filter(Boolean).join(" · ");
    if(a.reason==="metrics_missing")return (fields||"필수 RF 지표")+" 누락";
    if(a.reason==="metrics_invalid")return (fields||"필수 RF 지표")+" 값 범위 오류";
    if(a.reason==="stale")return "이전 관측 · 새 수집 결과를 기다리는 중";
    if(a.reason==="identity_unconfirmed")return "저장된 물리 Radio 식별 정보 부족";
    if(a.reason==="incomplete")return "완전한 Radio 관측을 확인할 수 없습니다.";
    const d=a.dominant;
    if(!d || !metricLabels[d.metric] || !Number.isFinite(row[d.metric]))return "수집된 RF 지표가 감점 기준 이내입니다.";
    const unit=d.metric==="noise"?" dBm":"%";
    return metricLabels[d.metric]+" "+row[d.metric]+unit+" · "+(d.level==="danger"?"위험":"주의")+
      " 기준 "+d.threshold+unit+(d.inclusive?" 이상":" 초과")+" · "+d.points+"점 감점";
  }
  function riskReason(e) {
    if(e.state==="PERSISTENT")return e.consecutive_bad>=3?"연속 "+e.consecutive_bad+"회 위험 기준 충족":"기존 지속 위험 유지";
    if(e.state==="DETECTED" && e.consecutive_bad>0)return "연속 "+e.consecutive_bad+"회 위험 기준 충족 · 3회부터 지속 위험";
    if(["RECOVERING","RESOLVED"].includes(e.state) && e.consecutive_good>0)return "연속 "+e.consecutive_good+"회 회복 기준 충족 · 3회부터 정상화";
    return "현장 승인 지표와 저장된 위험 판정 이력 기준";
  }
  function renderAssessment(box,row,message) {
    const a=row.rf_assessment, scored=!message && scoreText(row)!=="산정 보류";
    const e=scored && a.mode==="attested"?a.risk_evidence:null;
    const known=e && e.state===row.risk_status && e.state!=="UNKNOWN" && Object.hasOwn(states,e.state);
    const quality=node("div"),risk=node("div");
    quality.append(node("h4","RF 품질 점수"),node("strong",scored?scoreText(row):"산정 보류"),
      node("p",message||measureReason(row)));
    const approval=window.AwqmUnified?.approvalLabel?.(a?.approval_status)||"승인 상태 미확인";
    let policyReason=message?"유효한 평가 근거 대기":approval;
    if(!message && a?.approval_status==="verified" && !known)policyReason=scored?"승인 후 위험 판정 이력 대기":measureReason(row);
    risk.append(node("h4","RF 위험 상태"),known?statusBadge(row):node("strong",states.UNKNOWN),
      node("p",known?riskReason(e):policyReason));
    box.replaceChildren(quality,risk);
    if(!known && window.awqmCanOpenApproval?.(row.controller)){
      box.append(button("이 WLC의 품질 승인 설정",()=>window.awqmOpenApproval?.(row.controller)));
    }
  }
  function showAssessment(parent,selection,request,initialRead=null) {
    const box=assessmentRegion(parent);
    let timer, deadline;
    const active=()=>box.isConnected && (parent.tagName!=="DIALOG"||parent.open);
    function expire() {
      if(!active())return;
      renderAssessment(box,selection,"조회 유효시간 경과 · 같은 관측의 최신 판정을 확인하세요.");
      box.append(button("판정 다시 확인",()=>load()));
    }
    async function load(fetched=null,started=performance.now()){
      clearTimeout(timer);deadline=null;
      box.replaceChildren(node("p","선택한 Radio의 RF 평가 조회 중"));
      try{
        const row=fetched||await request("/api/radio?"+new URLSearchParams({id:selection.id}));
        if(!active())return;
        if(row.id!==selection.id || row.observed_at!==selection.observed_at || row.controller!==selection.controller){
          renderAssessment(box,selection,"관측이 변경되었습니다. 목록에서 최신 Radio를 선택하세요.");return;
        }
        const a=row.rf_assessment;
        if(a && ["reference","attested"].includes(a.mode)){
          const validMs=(a.valid_until-a.checked_at)*1000;
          if(!Number.isFinite(a.valid_until)||!Number.isFinite(a.checked_at)||validMs<=performance.now()-started){expire();return;}
          deadline=started+validMs;
          timer=setTimeout(expire,Math.max(0,deadline-performance.now()));
        }
        renderAssessment(box,row);
      }catch{
        if(active())renderAssessment(box,selection,"선택한 Radio의 최신 평가를 조회할 수 없습니다.");
      }
    }
    // A suspended tab can resume after its observation or approval has expired.
    function checkDeadline(){if(deadline!=null && performance.now()>=deadline)expire();}
    document.addEventListener("visibilitychange",checkDeadline);
    const observer=new MutationObserver(()=>{
      if(box.isConnected)return;
      clearTimeout(timer);observer.disconnect();document.removeEventListener("visibilitychange",checkDeadline);
    });
    for(let ancestor=parent;ancestor;ancestor=ancestor.parentElement)observer.observe(ancestor,{childList:true});
    if(initialRead===null)load();
    else load(selection,initialRead);
  }
  function compareRadios(parent, r, isCurrent) {
    const region=node("section",null,"observation-peers"), rows=node("div");
    region.setAttribute("aria-label","동일 AP Radio 비교");
    region.append(node("h4","동일 AP Radio 비교"),rows);
    parent.append(region);
    async function load(index) {
      rows.replaceChildren(node("p","같은 물리 AP의 Radio 조회 중"));
      try {
        const data=await actions.request("/api/ap-radios?"+new URLSearchParams({id:r.id,page:index}));
        if(!isCurrent())return;
        rows.replaceChildren();
        if(!data.identity_available || !data.rows.length){
          rows.append(node("p","저장된 물리 AP 식별 관계를 확인할 수 없습니다."));return;
        }
        rows.append(table(["관측 AP 이름","대역","채널","사용률 %","간섭률 %","관측 시각"],data.rows.map(peer=>{
          const target=peer.id===r.id?node("strong",peer.ap_name):button(peer.ap_name,()=>showRadio(peer));
          return [target,peer.band,peer.channel,peer.utilization,peer.interference,time(peer.observed_at)];
        })));
        const pages=Math.ceil(data.total/data.size);
        if(pages>1){
          const prev=button("이전",()=>load(index-1)), next=button("다음",()=>load(index+1));
          prev.disabled=index<=1;next.disabled=index>=pages;
          rows.append(prev,node("span",index+" / "+pages),next);
        }
      }catch{
        if(isCurrent())rows.replaceChildren(node("p","같은 AP의 Radio를 조회할 수 없습니다."));
      }
    }
    load(1);
  }
  function radioTrend(r,body,isCurrent) {
    if(!Number.isSafeInteger(r.observed_at)||r.observed_at<0){
      body.append(node("p","선택한 Radio의 관측 시각을 확인할 수 없습니다."));return;
    }
    const end=r.observed_at+1, adapter=actions;
    async function read(seconds) {
      const start=Math.max(0,end-seconds);
      const params=new URLSearchParams({id:r.id,start,end,resolution:"raw"});
      const report=await adapter.request("/api/history?"+params);
      if(report.radio_id!==r.id||report.start!==start||report.end!==end||report.resolution!=="raw")throw Error("history selection changed");
      return report;
    }
    const enlarge=button("크게 보기",expanded), preview=node("div");
    const tools=node("div",null,"trend-actions");
    tools.append(enlarge,adapter.historyLink("radio",r.id,{end,seconds:3600}));
    body.append(tools,preview);
    let initial=null;
    function content(report,chartOptions) {
      return report.rows.length?adapter.chart(report,chartOptions):node("p","이 구간에 저장된 Radio 이력이 없습니다.");
    }
    preview.textContent="1시간의 저장 이력 조회 중";
    read(3600).then(report=>{
      if(!isCurrent())return;
      initial=report;
      const chart=content(report), svg=chart.querySelector("svg");
      if(svg){
        const openPlot=button("",expanded);
        openPlot.className="trend-preview-chart";
        openPlot.setAttribute("aria-label","채널 사용률·간섭률 그래프 크게 보기");
        svg.replaceWith(openPlot);openPlot.append(svg);
      }
      preview.replaceChildren(chart);
    }).catch(()=>{if(isCurrent())preview.textContent="이력 조회에 실패했습니다.";});

    function expanded(event){
      if(!isCurrent())return;
      const trigger=event.currentTarget;
      const dialog=node("dialog",null,"ap-trend-dialog");
      dialog.setAttribute("aria-label","품질 추세 크게 보기");
      const heading=node("header"), close=button("미리보기로 돌아가기",()=>dialog.close());
      heading.append(node("h3",r.ap_name+" · 품질 추세"),close);
      const meta=node("p",[r.controller,r.band,r.radio_slot==null?null:"Radio "+r.radio_slot,time(r.observed_at)].filter(Boolean).join(" · "),"observation-meta");
      const toolbar=node("div",null,"trend-actions"), controls=node("div",null,"trend-periods"), link=node("span");
      controls.setAttribute("role","group");controls.setAttribute("aria-label","추세 조회 기간");
      const plot=node("div",null,"trend-plot");
      toolbar.append(controls,link);dialog.append(heading,meta,toolbar,plot);
      body.append(dialog);dialog.showModal();close.focus({preventScroll:true});
      let current=0,report=null,selectedIndex=null,lastWidth=0,lastHeight=0;
      function render() {
        if(!dialog.open || !report)return;
        const width=Math.max(1,plot.clientWidth), height=Math.max(195,Math.min(400,Math.round(window.innerHeight*.46)));
        if(width===lastWidth && height===lastHeight)return;
        lastWidth=width;lastHeight=height;
        const refocus=plot.contains(document.activeElement);
        plot.replaceChildren(content(report,{width,height,inspect:true,initialIndex:selectedIndex,onSelect:index=>{selectedIndex=index;}}));
        if(report.truncated)plot.append(node("p","조회 상한에 도달했습니다. 더 짧은 기간을 선택하세요."));
        if(refocus)plot.querySelector("input")?.focus({preventScroll:true});
      }
      const observer=new ResizeObserver(()=>{
        if(!dialog.isConnected){observer.disconnect();return;}
        render();
      });
      observer.observe(plot);
      dialog.addEventListener("close",()=>{
        observer.disconnect();dialog.remove();if(isCurrent())trigger.focus({preventScroll:true});
      },{once:true});
      dialog.addEventListener("click",event=>{
        if(event.target!==dialog)return;
        const b=dialog.getBoundingClientRect();
        if(event.clientX<b.left||event.clientX>b.right||event.clientY<b.top||event.clientY>b.bottom)dialog.close();
      });
      async function select(seconds){
        const ticket=++current;
        for(const b of controls.children)b.setAttribute("aria-pressed",String(Number(b.value)===seconds));
        link.replaceChildren(adapter.historyLink("radio",r.id,{end,seconds}));
        selectedIndex=null;lastWidth=0;lastHeight=0;report=null;
        plot.replaceChildren(node("p","저장 이력 조회 중"));
        try{
          const result=seconds===3600 && initial?initial:await read(seconds);
          if(!isCurrent()||!dialog.open||ticket!==current)return;
          report=result;render();
        }catch{if(isCurrent()&&dialog.open&&ticket===current)plot.textContent="이력 조회에 실패했습니다.";}
      }
      for(const [seconds,label] of [[900,"15분"],[3600,"1시간"],[21600,"6시간"]]){
        const b=button(label,()=>select(seconds));b.value=String(seconds);controls.append(b);
      }
      select(3600);
    }
  }
  function showRadio(r, initial="metrics") {
    const d=dialog(r.ap_name||"AP / Radio", [r.controller,r.band,time(r.observed_at)].join(" · "));
    const metrics=node("div",null,"observation-metrics");
    for(const [label,v,unit] of [["사용률 (%)",r.utilization,"%"],["간섭률 (%)",r.interference,"%"],
      ["Noise Floor",r.noise," dBm"]]){
      const cell=node("div");cell.append(node("small",label),node("strong",Number.isFinite(v)?v+unit:"미측정"));metrics.append(cell);
    }
    d.append(metrics);
    showAssessment(d,r,actions.request);
    detailTabs(d,(key,body,isCurrent)=>{
      if(key==="metrics"){
        body.append(node("p",r.band+" · 채널 "+value(r.channel),"observation-meta"));
        compareRadios(body,r,isCurrent);
        body.append(button("Radio 이력 및 관련 AP",()=>{d.close();actions.openRadio(r.id);}));
        if(r.incident_id)body.append(button("장애 분석 워크벤치 열기",()=>{
          const {navigate,openIncident}=actions;
          d.close();navigate("workbench");openIncident(r.incident_id);
        }));
      }else if(key==="trend"){
        radioTrend(r,body,isCurrent);
      }else{
        if(!desktop){body.append(node("p","서비스는 이 Radio의 CLI 원문을 보관하지 않습니다."));return;}
        const source=node("section","같은 수집의 보관 원문 확인 중");
        body.append(source,button("이 WLC의 명령 결과 열기",()=>{d.close();open("commands",{controller:r.controller});}));
        const query=new URLSearchParams({id:r.id,at:r.observed_at});
        actions.request("/api/radio/evidence?"+query).then(info=>{
          if(isCurrent())window.AwqmUnified.captureEvidence({...info,radioSource:true},box=>source.replaceChildren(box));
        }).catch(()=>{if(isCurrent())source.replaceChildren(node("p","같은 수집의 원문 보관 상태를 조회할 수 없습니다."));});
      }
    },initial);
  }
  function localActive() {
    return desktop && (tab==="commands"||tab==="ssid"||(tab==="ap"&&
      !["band","freshness","risk_status","channel","q"].some(k=>scope[k])));
  }
  function selectLocal() {
    const pane=document.getElementById("local-observation-pane");
    if(!pane)return;
    pane.open=localActive();
    pane.hidden=desktop && tab==="ap"&&!localActive();
    if(!localActive())return;
    const error=window.awqmSelectObservedTable?.({table:({ap:"AP",commands:"명령 결과",ssid:"SSID / BSSID"})[tab],...scope});
    if(error){pane.open=false;pane.hidden=true;result.textContent=error;}
  }
  function cleanScope(filters) {
    return Object.fromEntries(fields.filter(k=>filters[k]!=null&&filters[k]!=="").map(k=>[k,String(filters[k])]));
  }
  function seed(filters={}) {
    const next=cleanScope(filters), signature=JSON.stringify(next);
    if(!explicitEntry && signature!==lastBoardScope){scope=next;page=1;}
    explicitEntry=false;lastBoardScope=signature;
  }
  function open(next, filters={}){
    const previousTab=tab;
    if(next!==null)tab=Object.hasOwn(labels,next)?next:"radio";
    scope=cleanScope(filters);
    page=1;
    if(previousTab!==tab)sort="risk";
    closeDrawer();
    if(!container?.isConnected||document.body.dataset.screen!=="observations"){
      explicitEntry=true;window.awqmNavigate?.("observations");return;
    }
    layout();selectLocal();refresh();
  }
  function layout(){
    surface.replaceChildren();
    const nav=node("div",null,"observation-tabs");nav.setAttribute("role","group");nav.setAttribute("aria-label","실시간 관측 보기");
    for(const k of ["radio","ap","commands"]){
      const b=button(labels[k],()=>open(k,scope));b.dataset.observationTab=k;b.setAttribute("aria-pressed",String(tab===k));nav.append(b);
    }
    if(desktop){const b=button(labels.ssid,()=>open("ssid",scope));b.dataset.observationTab="ssid";b.setAttribute("aria-pressed",String(tab==="ssid"));nav.append(b);}
    const top=node("div",null,"observation-actions");top.append(nav);
    if(tab==="radio"){
      const link=node("a","Radio CSV","observation-export");link.href="/api/observed-radios.csv?"+params();
      link.download="awqm-observed-radios.csv";link.title="현재 범위의 Radio를 최대 5,000행 내보내기";actions.download(link);top.append(link);
    }
    surface.append(top);
    const filters=Object.entries(scope).filter(([,v])=>v).map(([key,v])=>({
      controller:"WLC "+v,band:v,channel:"채널 "+v,q:"검색 "+v,
      freshness:v==="observed"?"최근 관측":"오래됨 / 미확인",risk_status:states[v]||v
    })[key]);
    if(filters.length){const summary=node("div",null,"observation-context");summary.append(node("span",filters.join(" · ")),button("범위 해제",()=>open(tab,{})));surface.append(summary);}
    if(tab==="commands" && fields.some(k=>k!=="controller"&&scope[k]))surface.append(node("p","명령 결과에는 WLC 범위만 적용됩니다."));
    if(tab==="radio"||tab==="ap"){
      const form=node("form",null,"observation-search"), input=node("input");input.type="search";input.value=scope.q||"";
      input.setAttribute("aria-label","관측 AP 또는 WLC 검색");input.placeholder="AP 또는 WLC 검색";input.maxLength=128;
      form.onsubmit=e=>{e.preventDefault();open(tab,{...scope,q:input.value.trim()});};
      const submit=node("button","검색 적용");submit.type="submit";form.append(input,submit);
      const order=node("select");order.setAttribute("aria-label","관측 정렬");
      for(const [v,l] of [["risk","위험 우선"],["name","AP 이름순"],["utilization","사용률 높은 순"],["interference","간섭률 높은 순"],["recent","최근 관측순"]])order.add(new Option(l,v));
      order.value=sort;order.onchange=()=>{sort=order.value;page=1;layout();refresh();surface.querySelector('[aria-label="관측 정렬"]').focus();};form.append(order);surface.append(form);
    }
    result=node("section",null,"observation-results");result.setAttribute("aria-live","polite");surface.append(result);
  }
  async function refresh(){
    const ticket=++serial;
    if(!surface?.isConnected||(localActive()&&tab!=="ap"))return;
    const current=()=>ticket===serial&&surface?.isConnected;
    result.setAttribute("aria-busy","true");
    const query=params();query.set("page",String(page));query.set("size","50");
    if(tab==="ap")query.set("grain","ap");
    if(tab==="commands"){query.delete("q");query.set("q","");query.set("page","1");query.set("size","1");}
    try {
      const data=await actions.request("/api/radios?"+query);
      if(!current())return;
      result.replaceChildren();
      if(tab==="commands"){
        const rows=[];
        for(const wlc of data.cluster?.nodes||[]){
          if(scope.controller&&scope.controller!==wlc.controller)continue;
          for(const x of wlc.collection_timing?.command_results||[])rows.push([wlc.controller,x.command,commandStates[x.status]||x.status,time(x.attempted_at)]);
        }
        result.append(node("h3","명령별 수집 상태"));
        result.append(rows.length?table(["WLC","명령","수집 결과","마지막 시도"],rows):node("p","현재 WLC 범위에 게시된 명령별 수집 결과가 없습니다."));
        result.append(node("p","서비스에서 수집 원문은 보관하지 않습니다."));return;
      }
      if(!data.rows.length&&page>1){page=Math.max(1,Math.ceil(data.total/data.size));return refresh();}
      result.append(node("h3",tab==="ap"?"관측된 물리 AP":"Radio 품질 관측"));
      if(!data.rows.length){result.append(node("p","이 범위에 저장된 "+(tab==="ap"?"물리 AP":"Radio")+" 관측이 없습니다."));return;}
      if(tab==="ap"){
        result.append(table(["AP 이름","출처 WLC","Radio (선택 범위)","최근 관측 연결 수 합계","관측 상태","상세"],data.rows.map(apCells)));
      }else{
        result.append(table(["AP 이름 / Radio","출처 WLC","대역","채널","사용률","간섭률","NF dBm","관측 연결 수","상태","관측 시각","근거"],data.rows.map(radioCells)));
      }
      const pages=Math.max(1,Math.ceil(data.total/data.size)), foot=node("div",null,"observation-pager");
      const prev=button("이전 페이지",()=>{page--;refresh();}), next=button("다음 페이지",()=>{page++;refresh();});
      prev.disabled=page===1;next.disabled=page>=pages;
      foot.append(node("span",data.total+"건 · "+page+" / "+pages),prev,next);result.append(foot);
    }catch(e){if(current())result.replaceChildren(node("p",e.status===403?"관측 조회 권한이 없습니다.":"저장된 관측을 불러오지 못했습니다."));}
    finally{if(current())result.setAttribute("aria-busy","false");}
  }
  function render(parent, adapters) {
    container=parent;actions=adapters;
    if(!surface){surface=node("section",null,"observation-console");layout();parent.append(surface);selectLocal();}
    else if(surface.parentNode!==parent)parent.append(surface);
    if(!scheduled)scheduled=Promise.resolve().then(()=>{scheduled=null;return refresh();});
    return scheduled;
  }
  function leave(){++serial;closeDrawer();surface=null;container=null;actions=null;}
  function reset(){leave();tab="radio";scope={};page=1;sort="risk";explicitEntry=false;lastBoardScope=null;}
  return {open,seed,render,refresh,leave,reset,localRow,showAssessment,scoreText};
})();
