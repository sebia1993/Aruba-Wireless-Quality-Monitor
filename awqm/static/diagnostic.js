"use strict";
const $=id=>document.getElementById(id);
const unified = window.AwqmUnified;
const desktopHost = unified?.desktop === true;
const sessionView = document.body.dataset.sessionView;
async function hostFetch(path, options = {}) {
  if (desktopHost) return unified.localResponse(path, options);
  if (expired) throw Error("expired");
  const headers = new Headers(options.headers);
  if (sessionView) headers.set("X-AWQM-View", sessionView);
  const response = await fetch(path, {...options, headers});
  if (response.status === 401) invalidate();
  else if (response.status === 403 && sessionView) await checkSession();
  if (expired) throw Error("expired");
  return response;
}
let checkNumber=0;
async function checkSession(conceal=false) {
  if (expired) return false;
  if (desktopHost || !sessionView) return true;
  const number=++checkNumber;
  if(conceal)document.body.dataset.sessionPending="true";
  let valid=false;
  try {
    const r = await fetch("/api/ui-session", {cache:"no-store", headers:{"X-AWQM-View":sessionView},
      signal:AbortSignal.timeout(5000)});
    if (r.status === 401 || r.status === 403) invalidate();
    valid=!expired && r.status === 204;
  } catch { /* Keep private content covered until a successful retry. */ }
  if(!expired && number===checkNumber){
    if(valid)delete document.body.dataset.sessionPending;
    else document.body.dataset.sessionPending="true";
  }
  return valid && !expired;
}
window.awqmCheckSession = checkSession;
const boardView = v => ["overview","noc"].includes(v);
const listView = v => v==="incidents";
let overviewData=null, trendHours=1, lastFocus=null;
let overviewSparklines=new Map();
let operatorTableScroller=null, operatorScrollFrame=0;
let operatorLocal=null, operatorAlertKey="", operatorRetry=null;
let displayFrozen=false, displayUpdatePending=false, displayEpoch=0;
let renderedEvidenceAt=null, renderedCadence=null, operatorPublicationRevision=null, operatorPublicationProbe=null;
let operatorMaintenance=new Map(), maintenanceLabels=new Map(), maintenanceTimer=null;
let boardOverviewRequest=null;
const viewContext = new Map();
const deviceSection = v => desktopHost && ["observations","settings","operations"].includes(v);
const dom = window.AwqmDiagnosticDom;
const {kst, scopeParams, el, table, metric, radioBoundaryLabel, portBoundaryLabel} = dom;
let boardFilters={}, overviewError="", refreshPaused=false, trendCache=null, boardTrendElement=null;
const expandedLoadGroups=new Set();
let boardRfBand="5GHz";
const names={noc:"NOC 상황판",incidents:"장애 관리",observations:"실시간 RF 관측",settings:"환경 설정",diagnostics:"수집 진단",operations:"환경 설정",overview:"종합 현황",admin:"환경 설정",results:"통합 검색 결과",interest:"관심 대상"};
let view="overview",page=1,snapshot=null,selected=null,busy=false,revision=0,expired=false,sessionGeneration=0;
let updateSocket=null,updateTimer=null,lastSignal=0,lastAutomatic=0,lastPublication=null;
let publicationTimer=null,publicationPending=false,clientRefreshTimer=null;
const desktopDetail = desktopHost ? new URLSearchParams(location.hash.slice(1)).get("detail") : null;
const rawDetailHash = desktopDetail || location.hash.slice(1);
const detailRoute=/^(radio|incident|client)\/([0-9a-f]{32})$/.exec(rawDetailHash)
  || /^(rf-radio)\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/([0-9a-f]{32})$/i.exec(rawDetailHash);
let nocRfGroupId="";
let nocDetailed=false,nocPaused=false,nocPage=0,nocClock=null,nocNext=0,nocScope=null;
function stopNocClock(){
  clearInterval(nocClock);nocClock=null;nocNext=0;
}
function resetNocDisplay(){
  stopNocClock();nocDetailed=nocPaused=false;nocPage=0;nocScope=null;boardTrendElement=null;
  delete document.body.dataset.nocDetail;
}
function syncNocClock(){
  if(view!=="noc"||expired||document.hidden||nocDetailed){stopNocClock();return;}
  if(nocClock===null){
    nocNext=performance.now()+10000;
    nocClock=setInterval(tickNoc,1000);
  }
}
function tickNoc(){
  if(view!=="noc"||expired||document.hidden||nocDetailed){stopNocClock();return;}
  const root=$("content").querySelector(".operator-noc");
  if(!root)return;
  const f=unified.operatorNocFrame(overviewData,Object.values(boardFilters).some(Boolean),nocPage);
  let next=f.page;
  const now=performance.now();
  if(now>=nocNext){
    nocNext=now+10000;
    if(!nocPaused&&f.pages>1)next=(f.page+1)%f.pages;
  }
  nocPage=next;
  if(next!==Number(root.dataset.page)||f.state!==root.dataset.frame||f.pages!==Number(root.dataset.pages)||
     (f.listed||0)!==Number(root.dataset.listed))updateBoard($("content"));
}
function toggleNocDetail(){
  if(view!=="noc"||expired)return;
  nocDetailed=!nocDetailed;
  document.body.dataset.nocDetail=String(nocDetailed);
  const btn=$("noc-detail-mode");
  btn.setAttribute("aria-pressed",String(nocDetailed));
  btn.textContent=nocDetailed?"간단 보기":"관제 상세";
  render();syncNocClock();
}
const rfViewState={groupId:"",band:"5GHz",preset:"24h",startInput:"",endInput:"",customStart:null,customEnd:null,top:10,order:"max",controller:"",channel:"",threshold:75,seq:0,groupsData:null,lastRanking:null,fetchedAt:0,lastPublishedAt:null,inFlightGroups:null};
function resetRfViewState(){
  nocRfGroupId="";
  Object.assign(rfViewState,{groupId:"",band:"5GHz",preset:"24h",startInput:"",endInput:"",customStart:null,customEnd:null,top:10,order:"max",controller:"",channel:"",threshold:75,seq:rfViewState.seq+1,groupsData:null,lastRanking:null,fetchedAt:0,lastPublishedAt:null,inFlightGroups:null});
}
function notice(s){$("notice").textContent=s;}
function invalidate(){
  if(expired)return;
  expired=true;
  closeOperatorTour(false);
  if($("operator-tour-open"))$("operator-tour-open").disabled=true;
  resetNocDisplay();
  clearOperatorApContext();
  if($("noc-detail-mode"))$("noc-detail-mode").hidden=true;
  if(!desktopHost){
    delete document.body.dataset.sessionPending;
    $("role").textContent="인증 만료";
    $("theme-toggle").disabled=$("menu-toggle").disabled=true;
    $("operator-font-scale").querySelectorAll("button").forEach(button=>{button.disabled=true;});
    document.body.removeAttribute("data-preference-scope");
    document.body.removeAttribute("data-session-view");
    document.querySelector(".service-signout")?.replaceChildren();
    document.querySelectorAll("#nav button").forEach(n=>n.disabled=true);
    $("current-location").textContent=$("heading").textContent="로그인 필요";
    document.body.classList.remove("compact-menu");
  }
  clearTimeout(clientRefreshTimer);clientRefreshTimer=null;
  setExpanded(false);
  analysisTarget=null;
  sessionGeneration++;interestSyncSeq++;revision++;incidentVersion++;incidentsHubState.serial++;
  resetIncidentRFReview();
  resetOperatorPins();
  resetOperatorMaintenance(false);
  resetOperatorNotifications(true);
  syncOperatorNotificationButton();
  clearObservationContext();resetRfViewState();expandedLoadGroups.clear();dom.clearColumnSession();closeUpdates();viewContext.clear();interestTargets.clear();
  knownServerUnloaded=0;boardFilters={};diagScope="";diagCache=null;diagStatusFilter="all";registeredWlcCatalog=[];deviceWlcCatalog=[];overviewWlcCatalog=[];
  resetOperatorDisplay();
  operatorPublicationRevision=null;
  overviewSparklines.clear();
  overviewData=null;operatorLocal=null;operatorRetry=null;trendCache=null;snapshot=null;selected=null;incidentPanel=null;lastFocus=null;
  submittedSearch="";submittedFilters={};refreshSearchClients=null;
  for(const id of ["search","global-query","inventory-ip","inventory-group","global-wlc","global-band","global-radio-freshness","global-radio-risk","global-incident-status"]){
    const field=$(id);if(field){field.value="";field.disabled=true;}
  }
  $("global-wlc").replaceChildren(new Option("전체 WLC",""));
  for(const id of ["scope-summary","scope-note","last-published","detailBody"])$(id).replaceChildren();
  for(const id of ["interest-open","advanced-diagnostics","refresh","noc-mode","restore-target"])$(id).disabled=true;
  for(const id of ["scope-bar","clear-global-wlc","settings-tabs","settings-advanced","quality-pages","detail"])$(id).hidden=true;
  $("global-search-advanced").open=false;
  document.body.classList.remove("detail-page");
  if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
  window.awqmDevicePanel?.("expired");
  $("desktop-storage")?.replaceChildren();
  $("storage-policy")?.replaceChildren();
  document.body.dataset.screen="expired";
  setWsStatus("세션 만료");
  $("content").replaceChildren(el("p","인증 만료. 새로고침 후 다시 로그인하세요."));
  showOperatorCollection();
  if(!desktopHost){
    const login=el("a","다시 로그인");login.href="/";$("content").append(login);
  }
  notice("인증 세션 만료");
}
const readJson = dom.createRequest(hostFetch, invalidate);
const request = path => unified.guardRead("diagnostic:" + path, signal => readJson(path, signal));
const hangPanel = window.AwqmHangPanel({el,button:unified.button,table,read:request,hostFetch,active:()=>!expired});
const parseReasons={
  RESPONSE_EMPTY:"장비 응답이 비어 있음",RESPONSE_INVALID:"응답 크기 또는 자료형 오류",
  CLI_ERROR_RESPONSE:"CLI 오류 응답",PAGING_INCOMPLETE:"페이지 표시 또는 제어문자가 남음",
  TABLE_TITLE_MISSING:"예상 표 제목 없음",TABLE_TITLE_AMBIGUOUS:"반복 표의 연속성 미확인",
  TABLE_HEADER_UNRECOGNIZED:"필수 열 누락 또는 표 머리글 줄바꿈",TABLE_HEADER_MISMATCH:"반복 머리글의 열 구조 불일치",
  TABLE_ROW_LAYOUT:"데이터 행 줄바꿈 또는 예상 밖의 구분선",TABLE_FOOTER_MISSING:"표 끝의 합계 없음",
  TABLE_FOOTER_AMBIGUOUS:"표 끝의 합계가 여러 번 나타남",TABLE_SHADOW_MISMATCH:"두 파서의 표 해석이 다름", TABLE_ROW_COUNT_MISMATCH:"합계와 수신한 행 수가 다름",
  MULTIPLE_TABLE_BLOCKS:"여러 표 구획 감지",UNEXPECTED_TRAILING_DATA:"알려진 범례·부가 통계 외의 데이터 감지",
  TABLE_LEGEND_UNSUPPORTED:"미지원 범례 구조 감지",CLI_RESPONSE_MIXED:"다른 명령 응답 혼입 감지",
  CLI_BOUNDARY_UNCONFIRMED:"명령 응답 경계 미확인",FIELD_INVALID:"필드 값 또는 단위를 해석할 수 없음",
  AMBIGUOUS_TABLE_BLOCKS:"표 블록 연결 근거 부족",AMBIGUOUS_COLUMN_BOUNDARY:"열 경계 불명확",CAPTURE_INCOMPLETE:"수집 완결성 미확인",
  PROMPT_TRUNCATION_SUSPECTED:"프롬프트 경계에서 응답이 끊긴 것으로 추정",SCHEMA_VALIDATION_FAILED:"유효한 레코드로 변환한 행 없음"
};
function collectionCodeLabel(code,fallback="미확인"){
  if(typeof code!=="string"||!code)return fallback;
  if(Object.hasOwn(parseReasons,code))return parseReasons[code];
  return unified?.radioReasonLabel?.(code)||fallback;
}
const warningLabels={BSS_SECONDARY_TOTAL_MISMATCH:"단말 수 일부 불일치"};
const {neighborPanel,jobsPanel,historyChart,operatorMiniTrend,physicalApPanel,drawTrend,manualAttempts,jobPost}=window.AwqmDiagnosticCharts.createCharts({
  el,table,kst,request,hostFetch,invalidate,
  isExpired:()=>expired,
  getSelected:()=>selected,
  getCandidateLabels:()=>candidateLabels,
  getOverviewData:()=>overviewData,
  getTrendCache:()=>trendCache,
  setTrendCache:value=>{trendCache=value;},
  detailRoute,unified,
  interestKey:(...args)=>interestKey(...args),
  interestButton:(...args)=>interestButton(...args),
  openRadio:(...args)=>openRadio(...args)
});
const {jobLabels,jobReasons}=window.AwqmDiagnosticCharts;
function bindTablistKeys(container){
  if(!container||container.dataset.tablistBound)return;
  container.dataset.tablistBound="true";
  container.addEventListener("keydown",event=>{
    const visible=Array.from(container.querySelectorAll('[role="tab"]')).filter(b=>!b.hidden&&!b.disabled);
    const idx=visible.indexOf(document.activeElement);
    if(idx<0||visible.length<2)return;
    const next={ArrowRight:(idx+1)%visible.length,ArrowLeft:(idx+visible.length-1)%visible.length,Home:0,End:visible.length-1};
    if(!Object.hasOwn(next,event.key))return;
    event.preventDefault();
    const target=visible[next[event.key]];
    target.click();
    target.focus({preventScroll:true});
  });
}
const {
  clusterPanel,associationPanel,cl02HistoryPanel,selectedHistoryPanel,
  operationsPanel,selectedHistoryCapacityPanel,maintenancePanel,
  rfClusterWorkspace,drawRfDualTrackChart
}=window.AwqmDiagnosticPanels.createPanels({
  el,table,kst,request,hostFetch,invalidate,
  isExpired:()=>expired,
  queueReportDownload:(...args)=>queueReportDownload(...args),
  radioBoundaryLabel,portBoundaryLabel,
  jobLabels:window.AwqmDiagnosticCharts.jobLabels,
  jobReasons:window.AwqmDiagnosticCharts.jobReasons,
  parseReasons,warningLabels
});
function detailLink(kind,id){
  const link=el("a",detailRoute?"목록으로 돌아가기":"전체 페이지에서 열기");
  if(detailRoute){
    // Explicit return remains the overview; a bare visit can restore preferences.
    const params=new URLSearchParams({view:"overview"});
    if(desktopHost)params.set("settings",new URLSearchParams(location.hash.slice(1)).get("settings")||"");
    link.href="/#"+params;
    link.dataset.detailReturn="true";
  }else link.href=desktopHost?unified.detailHref(kind,id):"/#"+kind+"/"+id;
  if(!detailRoute){link.target="_blank";link.rel="noopener";}
  return link;
}
async function openRadio(id, serviceController=""){
  const ticket={kind:"radio",id},out=$("detailBody");
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  out.replaceChildren(el("p","Radio 관측 조회 중"));
  try{
    const row=await request("/api/radio?"+new URLSearchParams({id}));
    if(!expired&&selected===ticket)openHistory(row,serviceController);
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","Radio 정보를 찾을 수 없습니다. 목록에서 다시 선택하세요."));
  }
}
async function openRfRadioDetail(groupId,radioToken,opts={}){
  const composite=groupId+"/"+radioToken;
  const ticket={kind:"rf-radio",id:composite,groupId,radioToken,opts},out=$("detailBody");
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  out.replaceChildren(el("p","클러스터 RF Radio 상세 분석 조회 중…"));
  const band=opts.band||rfViewState.band||"5GHz";
  const preset=opts.preset||rfViewState.preset||"24h";
  const threshold=opts.threshold??rfViewState.threshold??75;
  const q=new URLSearchParams({group:groupId,id:radioToken,band,preset,threshold:String(threshold)});
  if(preset==="custom"&&opts.start!=null&&opts.end!=null){
    q.set("start",String(opts.start));
    q.set("end",String(opts.end));
  }
  try{
    const d=await request("/api/rf/radio?"+q);
    if(expired||selected!==ticket)return;
    const fmtVal=(v,suffix="")=>typeof v==="number"&&Number.isFinite(v)?String(Math.round(v*100)/100)+suffix:"미측정";
    const u=d.summary?.utilization||{},c=d.summary?.clients||{};
    const uPk=u.peak,cPk=c.peak;
    const head=el("h3",(d.display_name||"Radio")+" · "+(d.label||"RF 그룹"));
    const sub=el("p",(d.start_kst||"미확인")+" ~ "+(d.end_kst||"미확인")+" KST (종료 미포함) · 혼잡 기준 "+d.threshold+"% · 현장 검증 전 · 실제 서비스 장애 확정 아님","rf-note");
    const grid=el("div",null,"rf-detail-grid");
    const card=(title,main,detailText)=>{
      const box=el("div",null,"rf-detail-card");
      box.append(el("small",title),el("strong",main),el("small",detailText));
      grid.append(box);
    };
    card(
      "채널 사용률 피크 (%)",
      fmtVal(u.max,"%")+" (평균 "+fmtVal(u.mean,"%")+" · P95 "+fmtVal(u.p95,"%")+")",
      uPk?(uPk.at_kst+" KST · Ch "+(uPk.channel??"미측정")+" · "+(uPk.controller||"미확인")+" · 당시 단말 "+(uPk.peer?fmtVal(uPk.peer.value,"대")+" ("+uPk.peer.at_kst+", "+(uPk.peer.source_label||"미확인")+")":"미측정")):"유효 사용률 표본 없음"
    );
    card(
      "동시 접속 단말 피크 (대)",
      fmtVal(c.max,"대")+" (평균 "+fmtVal(c.mean,"대")+" · P95 "+fmtVal(c.p95,"대")+")",
      cPk?(cPk.at_kst+" KST · Ch "+(cPk.channel??"미측정")+" · "+(cPk.controller||"미확인")+" · 당시 사용률 "+(cPk.peer?fmtVal(cPk.peer.value,"%")+" ("+cPk.peer.at_kst+", "+(cPk.peer.source_label||"미확인")+")":"미측정")):"유효 단말 표본 없음"
    );
    card(
      "혼잡 지속 / 관측 가능 시간",
      fmtVal(d.summary?.congested_seconds,"초")+" / "+fmtVal(d.summary?.observed_seconds,"초"),
      "표본 수: 사용률 "+fmtVal(u.count,"건")+" · 단말 "+fmtVal(c.count,"건")+" (결측 구간 미연결)"
    );
    card(
      "최근 관측 WLC / 전환·공백",
      d.last_controller||"미확인",
      "전환 "+(d.transitions?.length||0)+"건 · 수집 공백/결측 "+(d.gaps?.length||0)+"건"
    );
    const items=[head,sub,detailLink("rf-radio",composite),grid,drawRfDualTrackChart(d)];
    if(d.retired_notice){
      items.push(el("p","안내: 선택 구간에 7일 원본 만료 구간이 포함되어 있습니다 (5분/집계 기준 유지).","rf-note"));
    }
    if(d.transitions?.length){
      const kindLabels={controller:"소유 WLC 전환",channel:"채널 변경",epoch:"Epoch 변경"};
      items.push(
        el("h4","관측 중 WLC·채널·Epoch 전환 ("+d.transitions.length+"건)"),
        table(["전환 시각 (KST)","구분","이전","이후"],d.transitions.map(t=>[t.at_kst||kst(t.at),kindLabels[t.kind]||t.kind,t.from??"미측정",t.to??"미측정"]))
      );
    }
    if(d.gaps?.length){
      const gapReasons={collection_gap:"수집 공백 (2×예정 주기 초과)",invalid_or_missing_value:"결측 또는 무효 측정값"};
      items.push(
        el("h4","수집 공백 및 결측 구간 ("+d.gaps.length+"건 · 직선 연결 안 함)"),
        table(["시작 (KST)","종료 (KST)","공백(초)","사유"],d.gaps.map(g=>[g.start_kst||kst(g.start),g.end_kst||kst(g.end),g.duration,gapReasons[g.reason]||g.reason]))
      );
    }
    out.replaceChildren(...items);
  }catch(e){
    if(expired||selected!==ticket)return;
    out.replaceChildren(
      el("h3","클러스터 RF Radio 상세 조회 불가"),
      el("p",e?.status===404
        ?"선택한 클러스터 그룹에서 해당 Radio를 찾을 수 없습니다 (다른 그룹에 속하거나 보존 범위를 벗어났습니다)."
        :"Radio 상세 정보를 불러오지 못했습니다. 조회 기간과 그룹을 확인하세요.","notice")
    );
  }
}
function openInterestedAP(item){
  selected={kind:"ap",id:item.anchor};incidentPanel=null;$("detail").hidden=false;
  const panel=physicalApPanel({id:item.anchor,ap_name:item.label},item.id);
  const out=$("detailBody");
  out.replaceChildren(el("h3",item.label+" · 물리 AP 관심 대상"),
    ...(unified?[operatorPinButton(item.id,item.anchor)]:[]),panel);
  panel.querySelector("button").click();
}
function operatorClipboardButton(label,getText,{hint="",css="operator-share-copy",ack="복사됨 ✓",
                                                     delay=1500,ariaName=label,active=()=>true}={}){
  const control=el("button",label,css);
  control.type="button";
  control.title=hint;
  control.setAttribute("aria-label",ariaName);
  control.setAttribute("aria-live","polite");
  let pending=false, resetTimer;
  const usable=()=>!expired&&!document.body.dataset.sessionPending&&control.isConnected&&active();
  control.addEventListener("click",async()=>{
    if(pending||!usable())return;
    pending=true;
    clearTimeout(resetTimer);
    try{
      const text=getText();
      if(typeof text!=="string"||!text)return;
      try{
        if(!navigator.clipboard?.writeText)throw Error("clipboard unavailable");
        await navigator.clipboard.writeText(text);
      }catch{
        if(!usable())return;
        const input=el("textarea",null,"visually-hidden");
        input.value=text;input.readOnly=true;input.tabIndex=-1;
        control.after(input);
        try{
          input.select();
          if(!document.execCommand("copy"))throw Error("clipboard unavailable");
        }finally{
          input.remove();control.focus({preventScroll:true});
        }
      }
      if(!usable())return;
      control.textContent=ack;
      resetTimer=setTimeout(()=>{if(control.isConnected)control.textContent=label;},delay);
    }catch{
      if(usable())notice("클립보드에 복사하지 못했습니다. 이 브라우저의 클립보드 권한을 확인해 주세요.");
    }finally{pending=false;}
  });
  return control;
}
function operatorCopyButton(row,opts){
  return operatorClipboardButton("요약 복사",()=>unified.operatorShareText(row,opts),{
    hint:"AP 이름·주소·식별자 없이 관측 수치와 시각만 복사합니다.",
  });
}
function operatorCopyField(kind,value,active,visible=value){
  const copy=unified?.operatorFieldValue?.(kind,value);
  if(!copy)return visible;
  const label=kind==="ap"?"AP 이름":"BSSID";
  const field=el("span",visible,"operator-field-copy");
  const control=operatorClipboardButton("⎘",()=>copy,{
    hint:label+" 복사",css:"operator-field-copy-button",ack:"✓",delay:1200,ariaName:label+" 복사",active,
  });
  control.dataset.copyField=kind;
  field.append(control);
  return field;
}
function operatorScreenShareButton(target){
  if(!unified||desktopHost||detailRoute||location.protocol!=="https:")return null;
  return operatorClipboardButton("화면 링크 복사",()=>{
    const state=target==="observations"
      ?{view:target,tab:observationKey(),band:obsHubState.band,quick:obsHubState.quickRadio,
        area:obsHubState.areaGrouped===true,sort:obsHubState.radioSort}
      :{view:target,tab:incidentsHubState.tab==="current"?"current":"history",
        band:incidentsHubState.candidateBand,quick:incidentsHubState.candidateMode};
    const hash=unified.operatorShareFragment(state);
    return hash?location.origin+"/#"+hash:null;
  },{hint:"화면과 공통 필터만 담습니다. 검색어, 장비 선택, 접속 정보는 공유하지 않습니다.",
     ack:"링크 복사됨 ✓",active:()=>view===target});
}
function incidentStateWithDuration(row){
  const status=incidentLabels[row.display_state]||"현재 확인 불가";
  const duration=unified?.incidentObservationDuration(row);
  if(!duration)return status;
  const cell=el("span",status),badge=el("span",duration.text,"operator-duration");
  badge.title="최초부터 마지막으로 기록된 정책 관측까지의 시간입니다. 실제 장애 지속 시간은 아닙니다.";
  if(duration.emphasized)badge.dataset.emphasized="true";
  cell.append(badge);
  return cell;
}
function incidentShareRow(row){
  const evidence=row.evidence||row.timeline?.at(-1)?.evidence||{};
  return {band:row.band,channel:evidence.channel,observed_at:evidence.observed_at,
          utilization:evidence.utilization,interference:evidence.interference};
}
function openHistory(r,serviceController=""){
  incidentPanel=null;selected={id:r.id,name:r.ap_name,band:r.band};$("detail").hidden=false;
  const d=$("detailBody");d.replaceChildren(el("h3",r.ap_name+" · "+r.band),el("p","원본·집계 이력 · 실제 서비스 영향 및 원인 미확인"));
  if(unified){
    d.children[0].after(el("p",unified.operatorRadioBrief(r),"operator-rf-brief"));
    if(r.maintenance_id)d.children[0].after(operatorMaintenanceControl(r.maintenance_id,r.ap_name));
  }
  if(obsHubState.returnToAp && !detailRoute){
    const backToken=obsHubState.returnToAp;
    const backBtn=el("button","물리 AP 상세로 돌아가기");
    backBtn.id="obs-back-to-ap";
    backBtn.addEventListener("click",()=>openApDetail(backToken));
    d.append(backBtn);
  }
  if(unified){
    const wanted=selected;
    d.append(operatorMiniTrend(r,{controller:serviceController,valid:()=>selected===wanted}));
  }
  const measures=el("div",null,"kpis");
  measures.append(metric("채널",r.channel),metric("사용률 %",r.utilization),metric("간섭률 %",r.interference),metric("Noise Floor dBm",r.noise),
    metric("Radio 연결 단말",r.display_fresh===true?r.clients:null));
  const obsText=unified?.radioObservationText?unified.radioObservationText(r):(r.freshness==="observed"?"최근 관측":"오래됨 / 확인 불가");
  const attText=unified?.radioAttestationText?unified.radioAttestationText(r):(r.quality==="local_operator_attested"?"현장 검증 평가":"현장 미검증");
  d.append(el("p",(r.controller || "WLC 미확인")+" · "+kst(r.observed_at)+" KST · 관측: "+obsText+" · 검증: "+attText),measures);
  if(r.observation_attention){
    const oaText=unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status;
    d.append(el("p","관측 기반 기준선 참고: "+oaText+" · 기준선(사용률 50/75%, 간섭률 10/30%, NF >-90/>-80 dBm) · 현장 미검증 참고 (정책 평가·장애 이력과 별개)"));
  }
  const cs=r.controller_radio_status || (snapshot?.radio_observation?.controllers?.items || overviewData?.radio_observation?.controllers?.items || []).find(item=>item.controller===r.controller);
  if(cs){
    const reasonText=unified?.radioReasonLabel?unified.radioReasonLabel(cs.reason):(cs.reason||"미확인");
    d.append(el("p","WLC Radio 추적 · 상태: "+(unified?.radioObsLabels?.[cs.observation_status]||cs.observation_status||"미확인")+
      " ("+reasonText+") · 마지막 성공 "+kst(cs.last_radio_success_at)+" · DB 커밋 "+(cs.db_status==="commit_failed"?"저장 실패":kst(cs.last_db_commit_at))+
      " · 다음 예정 "+kst(cs.next_radio_due_at)+" (화면 표시·수집 오류는 실제 장비 장애 판정 아님)"));
  }
  const manualBtn=detailRoute?null:el("button","이 Radio 수동 조사");
  if(manualBtn)manualBtn.addEventListener("click",()=>openManualInvestigation({kind:"radio",id:r.id,label:r.ap_name+" · "+r.band}));
  d.append(detailLink("radio",r.id),...(unified?[operatorCopyButton(r,{includeClients:true})]:[]),
    ...(detailRoute?[]:[interestButton("radios",r),manualBtn]),el("p","AP 앵커 관측 (상세 화면을 연 시점의 자료, 현재 상태 보장 아님)"));
  if(r.ap_anchor?.observations?.length)d.append(table(["관측 WLC","자료 유형","보고 역할","관측 시각"],r.ap_anchor.observations.map(x=>[x.source,x.kind==="standby"?"Standby AP":"UAC AP DB",x.roles.join(", ")||"미확인",kst(x.observed_at)])));
  else d.append(el("p","현재 유효한 추가 앵커 관측 없음"));
  const end=el("input");end.type="datetime-local";end.setAttribute("aria-label","종료 시각 KST");
  end.value=new Date((Math.ceil(Date.now()/60000)*60+60+32400)*1000).toISOString().slice(0,16);
  const resolution=el("select"),hours=el("select"),button=el("button","이력 조회"),output=el("div");
  resolution.setAttribute("aria-label","관측 해상도");hours.setAttribute("aria-label","조회 기간");
  for(const [value,label] of [["raw","원본 관측 (최대 7일)"],["5m","5분 집계 (최대 30일)"],["1h","1시간 집계 (최대 365일)"]]){
    const o=el("option",label);o.value=value;resolution.append(o);
  }
  const periods={raw:[1,6,24,168],"5m":[24,168,720],"1h":[168,720,8760]};
  function resetPeriods(){
    hours.replaceChildren();for(const v of periods[resolution.value]){const o=el("option",v<24?"최근 "+v+"시간":"최근 "+(v/24)+"일");o.value=String(v);hours.append(o);}
    hours.value=resolution.value==="raw"?"24":resolution.value==="5m"?"720":"720";
  }
  resolution.addEventListener("change",resetPeriods);resetPeriods();
  button.addEventListener("click",async()=>{
    const wanted=selected;if(!wanted||expired)return;
    const e=Date.parse(end.value+":00+09:00")/1000,start=e-Number(hours.value)*3600;
    if(!Number.isFinite(e)||start<0){output.textContent="유효한 시간 범위를 입력하세요.";return;}
    const q=new URLSearchParams({id:wanted.id,start:String(start),end:String(e),resolution:resolution.value});
    if(serviceController)q.set("controller",serviceController);
    button.disabled=end.disabled=resolution.disabled=hours.disabled=true;
    try{
      const h=await request("/api/history?"+q);if(selected!==wanted||expired)return;
      const raw=h.resolution==="raw",coverage=h.coverage||{};
      output.replaceChildren(el("p",kst(h.start)+" ~ "+kst(h.end)+" · "+h.resolution+" · "+h.count+"행"+(h.truncated?" · 조회 상한 도달, 기간을 줄이세요":"")),
        el("p","저장 관측 "+(coverage.observed_samples??"미확인")+"개"+(raw?"":" · 유효 관측 "+(coverage.valid_samples??"미확인")+"개 · 완료된 과거 일자 집계만 조회")),
        el("p","자료 범위: "+kst(coverage.first_at)+" ~ "+kst(coverage.last_at)));
      if(!h.rows.length)output.append(el("p","저장 관측 없음. 미수집·미집계 또는 보존기간 만료일 수 있습니다."));
      else {
        output.append(historyChart(h));
        const show=h.rows.slice(-300);
        if(h.rows.length>show.length)output.append(el("p","표에는 반환된 "+h.rows.length+"행 중 최근 "+show.length+"행을 표시합니다. 다운로드에는 전체 반환 행을 포함합니다."));
        const fmt=x=>x==null?"미확인":Number.isFinite(x)?Math.round(x*10)/10:x;
        output.append(raw?table(["시각 KST","사용률 %","간섭률 %","NF dBm","채널"],show.map(x=>[kst(x.observed_at),fmt(x.utilization),fmt(x.interference),fmt(x.noise),x.channel])):
          table(["구간 시작 KST","평균 사용률 %","최소 / 최대 %","평균 간섭률 %","평균 NF dBm","관측 / 유효","위험 기준 관측","채널"],show.map(x=>[kst(x.bucket),fmt(x.utilization_avg),fmt(x.utilization_min)+" / "+fmt(x.utilization_max),fmt(x.interference_avg),fmt(x.noise_avg),x.observed+" / "+x.valid,x.risky,x.channel])));
        const links=el("div",null,"pager");
        for(const ext of ["csv","html"]){const a=el("a",ext.toUpperCase()+" 다운로드");a.href="/api/history."+ext+"?"+q;a.download="awqm-diagnostic-history."+ext;queueReportDownload(a);links.append(a);}
        output.append(links);
      }
    }catch(e){if(!expired&&selected===wanted)output.textContent="조회 불가 · 데이터 유지보수 중이거나 조회 조건을 확인하세요.";}
    finally{button.disabled=end.disabled=resolution.disabled=hours.disabled=false;}
  });
  if(r.incident_id){
    const inspect=el("button","연결된 장애 이력 열기");
    inspect.addEventListener("click",()=>{if(!detailRoute){incidentsHubState.tab="history";navigate("incidents");}openIncident(r.incident_id);});d.append(inspect);
  }else d.append(el("p","이 Radio 관측에 연결된 장애 이력이 없습니다."));
  const controls=el("details",null,"history-custom");
  controls.append(el("summary","직접 선택 · 상세 이력"),end,resolution,hours);
  // Keep the established manual action visible for legacy detail workflows.
  d.append(button,controls,output,physicalApPanel(r,null,boardFilters.controller),neighborPanel(r),jobsPanel(r));
}

const radioPolicyLabels={NORMAL:"정책 정상 범위",WATCH:"주의 관측",DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",RESOLVED:"RF 정책 정상화",UNKNOWN:"미확인"};
const incidentLabels={DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",RESOLVED:"RF 정책 정상화",TRANSIENT:"일시 위험",UNCONFIRMED:"현재 확인 불가",CONTEXT_LOST:"설정 변경됨 · 정상화 아님"};
const candidateLabels={RF01:"단말 과점유/고부하",RF02:"저속 단말 영향",RF03:"재시도·동시 저하 후보(과거 근거)",RF04:"무선 혼잡 (채널 사용률 높음)",RF05:"동일 채널 경합 후보",RF06:"중첩 채널 경합 후보",RF07:"외부 RF 간섭 의심",RF08:"관리 프레임 과다",AP01:"AP Radio 이상",AP02:"AP 업링크 이상",CL01:"컨트롤러 부하",CL02:"클러스터 전환 영향",UNKNOWN:"원인 미확인"};
const verdictLabels={supported:"근거 지지",not_supported:"근거 불충분/반대",inconclusive:"판단 보류"};
const reviewReasonLabels={insufficient_evidence:"자료 부족",radio_evidence:"Radio 관측 근거",other_evidence:"별도 운영자 확인",conflicting_evidence:"상충 자료"};
let incidentPage=1,incidentFilter="all",incidentVersion=0,incidentPanel=null;
let incidentCutoff=null;
const DEFAULT_OPERATIONS_HISTORY_DAYS=30;
const reviewAttempts=new Map();
function selectOptions(values,labels,initial){
  const s=el("select");for(const value of values){const o=el("option",labels[value]||value);o.value=value;s.append(o);}s.value=initial;return s;
}
async function loadIncidents(targetEl=null){
  const rev=++incidentVersion,out=targetEl||$("incidents-history-host")||(typeof incidentsHubState==="undefined"?$("content"):null);if(!out||!listView(view)||expired)return;
  const end=Math.floor(Date.now()/1000)+1,start=Math.max(0,end-DEFAULT_OPERATIONS_HISTORY_DAYS*86400);
  const filters=el("div",null,"pager"),status=selectOptions(["all","open","closed"],{all:"전체",open:"관측 진행/확인 불가",closed:"종료 이력(정상화 아님 포함)"},incidentFilter),reload=el("button","이력 갱신");
  status.addEventListener("change",()=>{incidentFilter=status.value;incidentPage=1;loadIncidents(out);});
  reload.addEventListener("click",()=>loadIncidents(out));
  const cutoffInput=el("input");cutoffInput.type="datetime-local";cutoffInput.step="1";
  cutoffInput.value=new Date(((incidentCutoff??(end-1))+32400)*1000).toISOString().slice(0,19);
  const cutoffLabel=el("label","조회 기준 시각 KST");cutoffLabel.append(cutoffInput);
  const past=el("button","과거 시점 조회"),current=el("button","현재 이력 조회");
  past.onclick=()=>{
    const at=Date.parse(cutoffInput.value+"+09:00")/1000,now=Math.floor(Date.now()/1000);
    if(!Number.isSafeInteger(at)||at<Math.max(0,now-365*86400)||at>now){notice("최근 365일 이내의 조회 기준 시각을 선택하세요.");return;}
    incidentCutoff=at;incidentPage=1;clearDetail();loadIncidents(out);
  };
  current.onclick=()=>{incidentCutoff=null;incidentPage=1;clearDetail();loadIncidents(out);};
  filters.append(status,reload,cutoffLabel,past);
  if(incidentCutoff!==null)filters.append(current);
  out.replaceChildren(el("p","Radio의 정책 이상 관측입니다. 실제 서비스 장애나 특정 단말 원인을 확정하지 않습니다."),filters,el("p","최근 "+DEFAULT_OPERATIONS_HISTORY_DAYS+"일 이력 조회 중"));
  try{
    const historical=incidentCutoff!==null;
    const q=new URLSearchParams({page:String(incidentPage),status:incidentFilter});
    if(boardFilters.controller)q.set("controller",boardFilters.controller);
    if(historical)q.set("at",String(incidentCutoff));
    else{
      q.set("start",String(start));q.set("end",String(end));
      for(const key of ["band","q"])if(boardFilters[key])q.set(key,boardFilters[key]);
    }
    const data=await request((historical?"/api/incidents/as-of?":"/api/incidents?")+q);
    if(rev!==incidentVersion||!listView(view)||expired)return;
    out.replaceChildren(el("p",historical?"기준 시각 "+kst(data.as_of)+"까지 기록된 장애 상태·근거·운영자 검토":"관측 이력 · 원인 후보 및 운영자 검증"),filters);
    if(data.scope==="ledger_unavailable"){out.append(el("p","장애 이력 저장소를 조회할 수 없습니다."));return;}
    if(!data.rows.length)out.append(el("p","저장된 정책 위험 이력 없음. 실제 무선 서비스가 정상이라는 뜻은 아닙니다."));
    if(historical){
      out.append(table(["AP","WLC","대역","최초 관측","근거 시각","기록 상태","근거 버전","사용률 %","간섭률 %","NF dBm","원인 후보","기준 시각까지의 검토"],
        data.rows.map(r=>{
          const evidence=r.evidence||{},review=r.review;
          const candidates=Array.isArray(evidence.candidates)?evidence.candidates.filter(c=>c&&typeof c==="object"):[];
          const reviewText=review?[kst(review.at),verdictLabels[review.verdict]||review.verdict,
            candidateLabels[review.candidate]||review.candidate,reviewReasonLabels[review.reason]||review.reason,
            "근거 #"+review.revision].join(" · "):"검토 기록 없음";
          // A current-detail link would show evidence newer than the as-of cutoff.
          return [r.ap_name,r.controller,r.band,kst(r.first_at),kst(evidence.observed_at),incidentLabels[r.state]||r.state,
            r.revision,evidence.utilization,evidence.interference,evidence.noise,
            candidates.map(c=>candidateLabels[c.code]||c.code).join(" / ")||"미확인",reviewText];
        })));
    }else out.append(table(["AP","WLC","대역","최초 관측","마지막 관측","관측 상태","후보","검증"],data.rows.map(r=>{
      const b=el("button",r.ap_name);b.addEventListener("click",()=>openIncident(r.incident_id));
      const controls=el("span",null,"obs-detail-actions");controls.append(b);
      if(unified)controls.append(operatorCopyButton(incidentShareRow(r),{recorded:true}));
      return [controls,r.controller,r.band,kst(r.first_at),kst(r.last_at),incidentStateWithDuration(r),
        r.evidence.candidates.map(x=>candidateLabels[x.code]||x.code).join(" / "),
        r.review?(verdictLabels[r.review.verdict]||r.review.verdict)+(r.review_current?"":" · 이전 근거"):"미검증"];
    })));
    const pager=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
    prev.disabled=incidentPage<=1;next.disabled=incidentPage*data.size>=data.total;
    prev.addEventListener("click",()=>{incidentPage--;loadIncidents(out);});next.addEventListener("click",()=>{incidentPage++;loadIncidents(out);});
    pager.append(prev,el("span",incidentPage+" / "+Math.max(1,Math.ceil(data.total/data.size))+" · "+data.total+"건"),next);out.append(pager);
  }catch(e){if(!expired&&rev===incidentVersion&&listView(view))out.append(el("p","이력을 불러오지 못했습니다."));}
}
function queueReportDownload(link){
  const generation=sessionGeneration;
  if(desktopHost && unified.reportLink(link,()=>!expired && generation===sessionGeneration,notice)) return;
  link.addEventListener("click",async event=>{
    if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
    event.preventDefault();
    if(expired||link.getAttribute("aria-disabled")==="true")return;
    const label=link.textContent,source=new URL(link.href),generation=sessionGeneration;
    link.setAttribute("aria-disabled","true");link.textContent="보고서 준비 중…";
    try{
      const response=await hostFetch("/api/report-jobs",{method:"POST",cache:"no-store",
        body:new URLSearchParams({csrf:document.querySelector("input[name=csrf]").value,source:source.pathname+source.search})});
      if(response.status===401){invalidate();return;}
      if(response.status===429){notice("준비 중인 보고서가 많습니다. 잠시 후 다시 시도하세요.");return;}
      if(response.status!==202)throw Error("unavailable");
      const job=await response.json(),query=new URLSearchParams({id:job.id});
      const deadline=Date.now()+120000;
      while(!expired&&generation===sessionGeneration&&Date.now()<deadline){
        const status=await request("/api/report-jobs/status?"+query);
        if(expired||generation!==sessionGeneration)return;
        if(status.state==="ready"){
          const file=el("a");file.href="/api/report-jobs/download?"+query;file.download=link.download;
          document.body.append(file);file.click();file.remove();return;
        }
        if(status.state!=="running"&&status.state!=="queued")break;
        await new Promise(resolve=>setTimeout(resolve,500));
      }
      if(!expired)throw Error("report unavailable");
    }catch(e){if(!expired)notice("보고서를 생성하지 못했습니다. 조회 범위를 확인한 뒤 다시 시도하세요.");}
    finally{link.removeAttribute("aria-disabled");link.textContent=label;}
  });
}
async function openIncident(id){
  const ticket={id};incidentPanel=ticket;selected=null;$("detail").hidden=false;
  const out=$("detailBody");out.replaceChildren(el("p","이력 조회 중"));
  try{
    const d=await request("/api/incident?"+new URLSearchParams({id}));
    if(incidentPanel!==ticket||expired)return;
    const evidenceSlot=el("div");
    const reload=el("button","상세 다시 조회");
    reload.addEventListener("click",()=>openIncident(id));
    const summaryRow=el("div",null,"kpis");
    summaryRow.append(
      metric("상태",incidentLabels[d.display_state]||"현재 확인 불가"),
      metric("최초 관측",kst(d.first_at)),
      metric("마지막 관측",kst(d.last_at)),
      metric("서비스 영향","미검증 (원인 미확정)")
    );
    out.replaceChildren(el("h3",d.ap_name+" · "+d.band+" · "+id.slice(0,12)),
      el("p","조회 기준 "+kst(Date.now()/1000)+" KST"),reload,summaryRow,
      table(["근거 기록 시각","Radio 관측 시각","상태","사용률","간섭률","NF","후보"],d.timeline.map(x=>[
        kst(x.at),kst(x.evidence.observed_at),incidentLabels[x.state]||x.state,x.evidence.utilization,
        x.evidence.interference,x.evidence.noise,(Array.isArray(x.evidence.candidates)?x.evidence.candidates:[]).filter(c=>c&&typeof c==="object").map(c=>candidateLabels[c.code]||c.code).join(" / ")]),
        d.timeline.length<=1?false:undefined));
    if(unified){
      const actions=el("div",null,"obs-detail-actions");
      actions.append(incidentStateWithDuration(d),operatorCopyButton(incidentShareRow(d),{recorded:true}));
      summaryRow.before(actions);
    }
    const prior=d.prior_resolved_observation;
    if(prior){
      const days=d.prior_observation_window_days;
      if(days!==30||prior.relation!=="same_observation_context"||prior.service_impact!=="unverified"||
          !/^[0-9a-f]{32}$/.test(prior.incident_id)||prior.incident_id===id||
          ![prior.first_at,prior.persistent_at,prior.ended_at,prior.gap_seconds,d.first_at].every(Number.isSafeInteger)||
          prior.first_at<0||prior.first_at>prior.persistent_at||prior.persistent_at>prior.ended_at||
          prior.gap_seconds<=0||prior.gap_seconds>days*86400||d.first_at-prior.ended_at!==prior.gap_seconds)
        throw new Error("invalid prior incident relation");
      const previous=el("button","이전 정상화 이력 상세");
      previous.addEventListener("click",()=>openIncident(prior.incident_id));
      out.append(el("h4","이전 동일 관측 문맥 정상화 이력"),
        el("p","이전 관측 "+kst(prior.first_at)+" · RF 정책 정상화 "+kst(prior.ended_at)+
          " · 이번 최초 관측까지 "+prior.gap_seconds+"초"),
        el("p","과거 관측의 연결 정보입니다. 동일 원인·서비스 장애·실제 정상화 여부는 미확인입니다."),previous);
    }else if(d.prior_observation_window_days===30&&prior===null){
      out.append(el("p","이전 30일 동일 관측 문맥의 정상화 이력 미확인 (최초 장애라는 의미 아님)"));
    }
    const repeat=d.repeat_observation;
    if(repeat){
      if(d.repeat_observation_assessed!==true||d.repeat_observation_window_seconds!==1800||
          repeat.relation!=="repeat_rf_observation"||repeat.service_impact!=="unverified"||
          typeof repeat.prior_incident_id!=="string"||!/^[0-9a-f]{32}$/.test(repeat.prior_incident_id)||
          repeat.prior_incident_id===id||
          ![repeat.prior_ended_at,repeat.gap_seconds,d.first_at].every(Number.isSafeInteger)||
          repeat.prior_ended_at<0||repeat.gap_seconds<=0||repeat.gap_seconds>1800||
          d.first_at-repeat.prior_ended_at!==repeat.gap_seconds)
        throw new Error("invalid repeat observation");
      const related=el("button","반복 관측의 이전 이력 상세");
      related.addEventListener("click",()=>openIncident(repeat.prior_incident_id));
      out.append(el("h4","30분 이내 반복 RF 위험 관측"),
        el("p","RF 정책 정상화 후 "+repeat.gap_seconds+"초 · 별도 위험 관측 사건"),
        el("p","최초 관측 시점에 기록된 관계입니다. 동일 원인 및 실제 서비스 장애는 미확인입니다."),related);
    }else if(d.repeat_observation_assessed===false){
      out.append(el("p","반복 RF 위험 관측 평가 기록 없음 (이전 버전 포함)"));
    }else if(d.repeat_observation_assessed===true&&repeat===null){
      out.append(el("p","30분 이내 반복 RF 위험 관측의 기록된 관계 없음 (장애 없음이라는 의미 아님)"));
    }
    const group=d.common_incident_lifecycle;
    if(group){
      out.append(el("h4","공통 Incident · 기록된 RF 정상화"));
      if(group.status==="unavailable"){
        out.append(el("p","상위·하위 증거 정합성 확인 불가"));
      }else if(group.service_impact==="unverified"&&group.verified===false&&
          /^[0-9a-f]{32}$/.test(group.parent_id)&&
          Number.isSafeInteger(group.child_count)&&group.child_count>=2&&group.child_count<=200&&
          Number.isSafeInteger(group.resolved_count)&&group.resolved_count>=0&&group.resolved_count<=group.child_count&&
          group.status===(group.resolved_count===group.child_count?"all_children_resolved_observed":"not_all_resolved_observed")){
        const findGroup=el("button","이 상위 Incident 검색");
        findGroup.onclick=()=>{
          if(expired)return;
          const query="parent:"+group.parent_id;
          $("global-query").value=query;
          $("global-wlc").value="";$("global-band").value="";
          $("global-radio-freshness").value="";$("global-radio-risk").value="";$("global-incident-status").value="";
          submittedFilters={controller:"",band:"",radioFreshness:"",radioRisk:"",incidentStatus:""};
          submittedSearch=query;
          if(view==="results"){clearDetail();render();}
          else navigate("results");
        };
        out.append(el("p","상위 ID: "+group.parent_id),findGroup,
          el("p","명시적 RF 정상화 기록: "+group.resolved_count+" / "+group.child_count));
        if(group.resolved_count>0&&Number.isSafeInteger(group.first_resolved_at)&&Number.isSafeInteger(group.last_resolved_at)&&
           group.first_resolved_at<=group.last_resolved_at){
          out.append(el("p","첫 정상화: "+kst(group.first_resolved_at)+" · 마지막 기록: "+kst(group.last_resolved_at)));
        }
        out.append(el("p",group.status==="all_children_resolved_observed"?"최초 집단 전체의 정상화 이력 확보":"전체 정상화 기록 미확보"));
        // Each link uses the existing authenticated detail route. Never
        // render a partial or inconsistent membership as the original group.
        const members=group.members;
        const membersValid=Array.isArray(members)&&members.length===group.child_count&&
          members.every(m=>m&&typeof m.incident_id==="string"&&/^[0-9a-f]{32}$/.test(m.incident_id)&&
            Number.isSafeInteger(m.initial_revision)&&m.initial_revision>=1&&
            (m.resolved_at===null||(Number.isSafeInteger(m.resolved_at)&&m.resolved_at>=0&&m.resolved_at<=8640000000000)))&&
          new Set(members.map(m=>m.incident_id)).size===members.length&&members.some(m=>m.incident_id===id);
        const recorded=membersValid?members.filter(m=>m.resolved_at!==null).map(m=>m.resolved_at):[];
        if(membersValid&&recorded.length===group.resolved_count&&
          (recorded.length?(Math.min(...recorded)===group.first_resolved_at&&Math.max(...recorded)===group.last_resolved_at):
            group.first_resolved_at===null&&group.last_resolved_at===null)){
          out.append(el("h4","최초 집단 하위 Incident"));
          const list=el("ul");
          for(const member of members){
            const row=el("li",member.incident_id+" · 최초 근거 #"+member.initial_revision+" · "+
              (member.resolved_at===null?"정상화 기록 미확보":"RF 정상화 기록 "+kst(member.resolved_at)));
            if(member.incident_id!==id){
              const link=el("button","하위 Incident 상세");
              link.addEventListener("click",()=>openIncident(member.incident_id));
              row.append(link);
            }else{row.append(el("span"," · 현재 조회"));}
            list.append(row);
          }
          out.append(list);
          const initial=group.initial_observation;
          const safeTime=t=>Number.isSafeInteger(t)&&t>=0&&t<=8640000000000;
          const percent=v=>typeof v==="number"&&Number.isFinite(v)&&v>=0&&v<=100;
          const ids=new Set(members.map(m=>m.incident_id));
          const pairs=initial?.pairs;
          if(initial?.code==="CL01"&&initial.confidence==="low"&&
              [initial.window_start,initial.window_end,initial.radio_at,initial.cpu_at,
                initial.datapath_at].every(safeTime)&&
              initial.window_end-initial.window_start<=30&&
              [initial.radio_at,initial.cpu_at,initial.datapath_at].every(t=>t>=initial.window_start&&t<=initial.window_end)&&
              [initial.cpu_percent,initial.datapath_max_1s_percent,initial.datapath_max_4s_percent].every(percent)&&
              initial.cpu_percent>=70&&Array.isArray(pairs)&&pairs.length<=100&&
              pairs.length===members.length*(members.length-1)/2&&
              pairs.every(p=>p&&Array.isArray(p.incident_ids)&&p.incident_ids.length===2&&
                p.incident_ids.every(i=>ids.has(i))&&p.incident_ids[0]<p.incident_ids[1]&&
                ["RF05","RF06"].includes(p.rf_candidate)&&Number.isSafeInteger(p.overlap_mhz)&&
                p.overlap_mhz>0&&p.overlap_mhz<=160&&safeTime(p.window_start)&&safeTime(p.window_end)&&
                p.window_start>=initial.window_start&&p.window_end<=initial.window_end&&
                [initial.radio_at,initial.cpu_at,initial.datapath_at].every(t=>t>=p.window_start&&t<=p.window_end))&&
              new Set(pairs.map(p=>p.incident_ids.join(":"))).size===pairs.length){
            out.append(el("h4","공통 Incident 최초 저장 근거"),
              el("p","CL01 · 낮은 신뢰도 · 과거 관측 (현재 WLC 부하·원인·서비스 영향 미확정)"),
              el("p",kst(initial.window_start)+" ~ "+kst(initial.window_end)+" · Radio "+kst(initial.radio_at)),
              el("p","CPU "+initial.cpu_percent+"% · "+kst(initial.cpu_at)+
                " / Datapath 1초·4초 최대 "+initial.datapath_max_1s_percent+"% / "+initial.datapath_max_4s_percent+
                "% · "+kst(initial.datapath_at)),
              table(["하위 Incident 쌍","RF 후보","중첩 MHz","관측 범위"],pairs.map(p=>[
                p.incident_ids.join(" / "),p.rf_candidate,p.overlap_mhz,kst(p.window_start)+" ~ "+kst(p.window_end)])));
            const prior=group.pre_risk_observation,r=prior?.resource,f=prior?.rf;
            const counts=[f?.radio_count,f?.prior_positive_risk_radio_count,
              f?.prior_policy_normal_radio_count,f?.current_positive_risk_radio_count];
            if(r&&f&&safeTime(r.risk_first_at)&&r.risk_first_at<=initial.radio_at&&
                [r.cpu_at,r.datapath_at,f.radio_at].every(t=>safeTime(t)&&
                  t>=r.risk_first_at-900&&t<=r.risk_first_at-300)&&
                Math.max(r.cpu_at,r.datapath_at,f.radio_at)-Math.min(r.cpu_at,r.datapath_at,f.radio_at)<=30&&
                [r.cpu_percent,r.datapath_max_1s_percent,r.datapath_max_4s_percent].every(percent)&&
                counts.every(n=>Number.isSafeInteger(n)&&n>=0&&n<=members.length)&&
                f.radio_count===members.length&&f.current_positive_risk_radio_count===members.length&&
                f.prior_positive_risk_radio_count+f.prior_policy_normal_radio_count<=members.length){
              out.append(el("h4","장애 전 5~15분 동일 Radio 집단 비교"),
                el("p","과거 저장 관측 · 낮은 신뢰도 · 원인 및 서비스 영향 미확정"),
                el("p","CPU "+r.cpu_percent+"% ("+kst(r.cpu_at)+") → "+initial.cpu_percent+"%"),
                el("p","Datapath 1초·4초 최대 "+r.datapath_max_1s_percent+"% / "+r.datapath_max_4s_percent+
                  "% ("+kst(r.datapath_at)+") → "+initial.datapath_max_1s_percent+"% / "+initial.datapath_max_4s_percent+"%"),
                el("p","동일 Radio "+f.radio_count+"개 · 이전 위험 관측 "+f.prior_positive_risk_radio_count+
                  "개 / 정책 정상 관측 "+f.prior_policy_normal_radio_count+"개 · "+kst(f.radio_at)));
            }else{out.append(el("p","장애 전 동일 Radio 집단 비교 근거 미확인"));}
            const post=group.post_recovery_observation;
            if(post&&post.status==="recovery_observation"&&post.code==="CL01"&&post.verified===false&&
                post.service_impact==="unverified"&&group.status==="all_children_resolved_observed"&&
                safeTime(post.resolved_at)&&post.resolved_at===group.last_resolved_at&&
                post.first_resolved_at===group.first_resolved_at&&
                post.radio_count===members.length&&post.ap_count===members.length&&
                [post.cpu_at,post.datapath_at,post.radio_at].every(t=>safeTime(t)&&
                    t>post.resolved_at&&t<=post.resolved_at+300)&&
                Math.max(post.cpu_at,post.datapath_at,post.radio_at)-Math.min(post.cpu_at,post.datapath_at,post.radio_at)<=30&&
                [post.cpu_percent,post.datapath_max_1s_percent,post.datapath_max_4s_percent].every(percent)){
              out.append(el("h4","마지막 RF 정상화 기록 후 5분 내 동일 집단 비교"),
                el("p","과거 저장 관측 · 연속 정상 또는 서비스 복구 확인 아님"),
                el("p","CPU "+initial.cpu_percent+"% → "+post.cpu_percent+"% ("+kst(post.cpu_at)+")"),
                el("p","Datapath 1초·4초 최대 "+initial.datapath_max_1s_percent+"% / "+
                  initial.datapath_max_4s_percent+"% → "+post.datapath_max_1s_percent+"% / "+
                  post.datapath_max_4s_percent+"% ("+kst(post.datapath_at)+")"),
                el("p","동일 Radio "+post.radio_count+"개 · "+kst(post.radio_at)));
            }else{out.append(el("p","정상화 이후 동일 집단 비교 근거 미확인"));}
          }else{out.append(el("p","공통 Incident 최초 자원·RF 쌍 근거 확인 불가"));}
        }else{out.append(el("p","최초 집단 구성 확인 불가"));}

        const terminal=group.terminal_observation;
        const terminalValid=membersValid&&terminal&&Number.isSafeInteger(terminal.closed_count)&&
          Number.isSafeInteger(terminal.context_lost_count)&&
          terminal.closed_count>=group.resolved_count&&terminal.closed_count<=group.child_count&&
          terminal.context_lost_count===terminal.closed_count-group.resolved_count&&
          (terminal.closed_count===0?terminal.last_closed_at===null:
            Number.isSafeInteger(terminal.last_closed_at)&&terminal.last_closed_at>=0&&
            terminal.last_closed_at<=8640000000000&&
            (group.last_resolved_at===null||terminal.last_closed_at>=group.last_resolved_at));
        if(terminalValid){
          out.append(el("p","하위 이력 종료 기록: "+terminal.closed_count+" / "+group.child_count+
            " · 관측 조건 변경 "+terminal.context_lost_count+"개 (정상화 아님)"));
          if(terminal.last_closed_at!==null)out.append(el("p","마지막 하위 종료: "+kst(terminal.last_closed_at)));
        }
        const retention=group.retention;
        if(retention&&retention.status==="held"){
          out.append(el("p","상위·하위 Incident 참조 보호 유지 (삭제 승인 아님)"));
          const at=retention.recheck_not_before;
          if(terminalValid&&terminal.closed_count===group.child_count&&Number.isSafeInteger(at)&&
              at>terminal.last_closed_at&&at<=8640000000000){
            out.append(el("p","365일 최소 보존기간 재검토 가능 시각: "+kst(at)));
          }else{
            out.append(el("p","최소 보존기간 재검토 시각: 미확인"));
          }
        }
      }else{out.append(el("p","정상화 기록 확인 불가"));}
      out.append(el("p","과거 하위 관측 기록의 집계입니다. 현재 정상, 서비스 복구, 원인 확정 또는 상위 Incident 종료를 뜻하지 않습니다."));
    }
    const exports=el("div",null,"pager"),copy=el("button","주간보고 요약 복사"),copyText=el("textarea");
    copyText.hidden=true;copyText.readOnly=true;copyText.rows=10;copyText.setAttribute("aria-label","주간보고 요약");
    copy.addEventListener("click",async()=>{
      try{
        const r=await request("/api/incident/summary?"+new URLSearchParams({id}));
        if(incidentPanel!==ticket||expired)return;
        copyText.value=r.text;copyText.hidden=false;
        try{await navigator.clipboard.writeText(r.text);copy.textContent="요약 복사 완료";}
        catch(e){copyText.select();copy.textContent="텍스트 선택 · 직접 복사";}
      }catch(e){if(!expired)copy.textContent="요약 조회 실패";}
    });
    exports.append(detailLink("incident",id),copy);
    for(const fmt of ["csv","html"]){
      const a=el("a",fmt.toUpperCase()+" 보고서");a.href="/api/incident/report."+fmt+"?"+new URLSearchParams({id});
      a.download="awqm-incident-report."+fmt;queueReportDownload(a);exports.append(a);
    }
    out.append(exports,copyText);
    if(d.timeline_truncated||d.reviews_truncated)out.append(el("p","최근 이력만 표시합니다. 일부 과거 근거/검증 이력은 조회 상한으로 생략됩니다.","warn"));
    const revision=selectOptions(d.timeline.map(x=>String(x.revision)),Object.fromEntries(d.timeline.map(x=>[String(x.revision),"근거 #"+x.revision+" · "+kst(x.at)+" · "+(incidentLabels[x.state]||x.state)])),String(d.revision));
    const candidate=el("select"),basis=el("p"),verdict=selectOptions(["inconclusive","supported","not_supported"],verdictLabels,"inconclusive"),reason=selectOptions(["insufficient_evidence","radio_evidence","other_evidence","conflicting_evidence"],{insufficient_evidence:"자료 부족",radio_evidence:"Radio 관측 근거",other_evidence:"별도 운영자 확인",conflicting_evidence:"상충 자료"},"insufficient_evidence");
    const withholdLabels={missing_input:"필수 입력 누락",radio_not_in_risk:"Radio 위험 상태 아님",radio_identity_mismatch:"대상 Radio 불일치",epoch_or_source_mismatch:"Epoch 또는 출처 불일치",epoch_or_source_unverified:"Counter Epoch 또는 출처 미검증",missing_time_or_window:"관측 시각 또는 구간 겹침 정보 누락",time_alignment_exceeded:"관측 시각 정렬 기준(30초) 초과",counter_overlap_below_80pct:"카운터 구간 겹침 80% 미만",inactive_or_contradictory_traffic:"활성 트래픽 미확인 또는 입력 모순",unvalidated_airtime_semantics:"Airtime 필드 의미 현장 미검증",missing_airtime_value:"Airtime 값 누락",insufficient_peer_impact:"동일 Radio 비교 단말 영향 기준 미달",below_occupancy_candidate_floor:"과점유 후보 기준 미달",unaligned_indirect_comparison_cohort:"간접 비교 구간·집단 불일치",insufficient_indirect_activity_evidence:"간접 활동·점유 정성 근거 부족",no_sustained_low_rate:"지속 저속 전송 미확인",idle_low_rate_client:"유휴 저속 단말(활성 트래픽 없음)",missing_occupancy_or_indirect_evidence:"점유 또는 간접 근거 부족",unverified_management_counter:"관리 프레임 카운터 미검증",invalid_observation_interval:"유효하지 않은 관측 구간",missing_management_counter:"관리 프레임 카운터 값 누락",counter_reset_or_decrease:"카운터 초기화 또는 감소 감지",no_excessive_management_frames:"과다 관리 프레임 기준 미달",unvalidated_radio_stats_semantics:"D03 Radio 통계 필드 의미 미검증",missing_radio_error_evidence:"AP Radio 오류 증가 근거 없음",unvalidated_rf_semantics:"RF 간섭 관측 필드 현장 미검증",no_interference_or_noise_anomaly:"RF 간섭/노이즈 이상 기준 미달",neighbor_evidence_unverified:"인접 Wi-Fi 관측 미확인",neighbor_context_mismatch:"인접 Wi-Fi 관측 문맥 불일치",neighbor_observation_expired:"인접 Wi-Fi 관측 만료 또는 지연",neighbor_evidence_incomplete:"인접 Wi-Fi 관측 상한 초과(일부 누락)",neighbor_explanation_unclear:"인접 Wi-Fi 설명 여부 불명확",explained_by_wifi_neighbors:"인접 Wi-Fi 경합으로 설명됨",approval_expired_or_revoked:"승인 만료 또는 철회",unvalidated_ap_port_semantics:"AP 포트 업링크 필드 현장 미검증",no_ap_port_anomaly_observed:"AP 포트 이상 미관측"};
    const basisLabels={airtime_indirect:"간접 정성 활동 근거(수치 Airtime 아님)",indirect_qualitative_activity:"간접 정성 활동 근거(수치 Airtime 아님)",aligned_cohort_dominant_tx_frames:"정렬 비교 집단 내 상위 송신 프레임 활동"};
    function formatBasisToken(tok){return basisLabels[tok]||tok;}
    function formatContraryToken(tok,w){const text=typeof tok==="string"?tok.trim():String(tok==null?"":tok).trim();if(text.toLowerCase().startsWith("airtime_percent=")){const m=w&&typeof w.method==="string"?w.method:"";if(m==="measured"||m==="estimated")return text;if(m==="indirect")return "레거시 간접 비교 비중(수치 Airtime 아님)";return "과거 기록 비중(측정 방식 미확인 · 수치 Airtime 미검증)";}return text;}
    function formatWithheld(w) {
      const code = w.evaluated_for || "미지정";
      const label = candidateLabels[code] || code;
      const evidence = Array.isArray(w.contrary_evidence) ? w.contrary_evidence.filter(t => t != null && String(t).trim() !== "") : [];
      const reset = code === "RF08" && w.withhold_reason === "counter_reset_or_decrease" && evidence.includes("reported_reset_increase");
      const reason = reset ? "Radio 리셋 관측으로 이 구간의 증가율 산출 보류" : (withholdLabels[w.withhold_reason] || w.withhold_reason || "미확인");
      const other = reset ? evidence.filter(t => t !== "reported_reset_increase") : evidence;
      const contrary = other.map(t => formatContraryToken(t,w)).join(", ");
      return `${code}(${label}) - ${reason}` + (contrary ? " (반대 근거: " + contrary + ")" : "");
    }
    function updateCandidates(){const ev=d.timeline.find(x=>String(x.revision)===revision.value);candidate.replaceChildren();const cands=Array.isArray(ev&&ev.evidence&&ev.evidence.candidates)?ev.evidence.candidates:[];for(const c of cands){if(!c||typeof c!=="object")continue;const o=el("option",candidateLabels[c.code]||c.code);o.value=c.code;candidate.append(o);}const wh=(ev&&ev.evidence&&ev.evidence.cause_evaluation&&Array.isArray(ev.evidence.cause_evaluation.withheld))?ev.evidence.cause_evaluation.withheld:[];const whText=wh.length?" · 보류 사유: "+wh.filter(w=>w&&typeof w==="object").map(formatWithheld).join("; "):"";basis.textContent=cands.filter(c=>c&&typeof c==="object").map(c=>{const qual=(c.method==="indirect"&&(c.code==="RF01"||c.code==="RF02"))?" [간접 정성 후보 · 수치 Airtime 아님]":"";const bList=Array.isArray(c.basis)?c.basis:[];return (candidateLabels[c.code]||c.code)+qual+" · "+bList.map(formatBasisToken).join(", ")+" · "+c.limit;}).join(" / ")+(ev.evidence.client_correlation?" · RF03 과거 집계 "+kst(ev.evidence.client_correlation.interval_end)+" / 후보 "+ev.evidence.client_correlation.candidate_count+"대 / 비교 최소 "+ev.evidence.client_correlation.min_comparable+"대, 저하 최소 "+ev.evidence.client_correlation.min_degraded+"대":"")+(ev.evidence.neighbor_evidence?" · 인접 후보 "+ev.evidence.neighbor_evidence.map(n=>(n.ap_name||"미확인")+" "+n.channel+"CH / "+n.overlap_mhz+"MHz").join(", "):"")+whText;}
    const peerLinks=el("div");
    function updatePeerLinks(){
      peerLinks.replaceChildren();
      const ev=d.timeline.find(x=>String(x.revision)===revision.value);
      const links=new Map();
      for(const n of ev.evidence.neighbor_evidence||[]){
        if(typeof n.peer_incident_id!=="string"||!/^[0-9a-f]{32}$/.test(n.peer_incident_id)||
            n.peer_incident_id===id||!Number.isSafeInteger(n.peer_incident_revision)||n.peer_incident_revision<1||
            !["RF05","RF06"].includes(n.candidate))continue;
        if(!links.has(n.peer_incident_id))links.set(n.peer_incident_id,n);
      }
      if(!links.size)return;
      peerLinks.append(el("h4","동시 RF 위험 관측 관계 후보"),
        el("p","과거 인접 Radio 근거의 연결입니다. 공통 원인·공통 인프라·서비스 장애 확정 또는 자동 그룹화가 아닙니다."));
      for(const [peer,n] of links){
        const button=el("button","관련 RF 관측 상세 · "+(n.ap_name||"미확인")+" · 근거 #"+n.peer_incident_revision);
        button.addEventListener("click",()=>openIncident(peer));
        peerLinks.append(button);
      }
    }
    function updateRevision(){
      updateCandidates();updatePeerLinks();
      if(!unified)return;
      const chosen=revision.value;
      evidenceSlot.replaceChildren(el("p","선택한 근거 시점의 원문 확인 중"));
      const current=()=>incidentPanel===ticket && !expired && revision.value===chosen;
      request("/api/incident/evidence?"+new URLSearchParams({id,revision:chosen})).then(info=>{
        if(!current())return;
        const row=d.timeline.find(entry=>String(entry.revision)===chosen);
        const matches=!info.available || (Number(chosen)===info.revision && row?.evidence?.observed_at===info.observed_at);
        unified.captureEvidence(matches?info:{available:false,reason:"identity_unconfirmed"},box=>evidenceSlot.replaceChildren(box));
      }).catch(()=>{if(current())evidenceSlot.textContent="이 근거 시점의 원문 상태를 확인할 수 없습니다.";});
    }
    revision.addEventListener("change",updateRevision);updateRevision();
    out.append(peerLinks);
    const save=el("button","운영자 검증 기록"),message=el("p");let attempt=null;
    save.addEventListener("click",async()=>{
      if(expired||incidentPanel!==ticket||save.disabled)return;
      const csrf=document.querySelector("input[name=csrf]").value;
      if(candidate.value==="UNKNOWN"&&verdict.value==="supported"){message.textContent="미확인 원인은 지지 확정할 수 없습니다.";return;}
      const data={id,revision:revision.value,csrf,verdict:verdict.value,reason:reason.value,candidate:candidate.value};
      const sig=JSON.stringify(data);if(!reviewAttempts.has(sig)){if(reviewAttempts.size>=100){message.textContent="미확인 요청이 너무 많습니다. 기존 검증 이력을 확인하세요.";return;}reviewAttempts.set(sig,"review-"+crypto.randomUUID());}attempt={sig,id:reviewAttempts.get(sig)};
      save.disabled=revision.disabled=candidate.disabled=verdict.disabled=reason.disabled=true;
      try{const r=await hostFetch("/api/incident/review",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body:new URLSearchParams({...data,request_id:attempt.id}),cache:"no-store"});
        if(r.status===401){invalidate();return;}if(!r.ok)throw Error("review failed");const result=await r.json();
        if(!result.recorded)throw Error("unconfirmed");if(incidentPanel!==ticket||expired)return;
        message.textContent="검증 이력 저장 완료";reviewAttempts.delete(sig);attempt=null;await openIncident(id);if(listView(view))loadIncidents();
      }catch(e){if(!expired&&incidentPanel===ticket)message.textContent="저장 여부 미확인 · 같은 선택으로 다시 시도하면 중복 저장을 방지합니다.";}
      finally{save.disabled=revision.disabled=candidate.disabled=verdict.disabled=reason.disabled=false;}
    });
    out.append(evidenceSlot);
    out.append(el("h3","운영자 검증"),el("p","원본 근거 버전과 검증 결과만 기록합니다. 원인 확정 또는 장비 조치를 실행하지 않습니다."),revision,candidate,basis,verdict,reason,save,message,
      el("h3","검증 이력"),table(["시각","근거 버전","후보","검증","사유"],d.reviews.map(r=>[kst(r.at),r.revision,candidateLabels[r.candidate]||r.candidate,verdictLabels[r.verdict]||r.verdict,r.reason])));
  }catch(e){if(!expired&&incidentPanel===ticket)out.replaceChildren(el("p","상세 이력을 조회하지 못했습니다."));}
}

function clientScore(row){
  const score=row.quality_score==null?"미확인":row.quality_score+" (부분)";
  return score+" · "+(unified?.clientQualityText?.(row)||"검증 상태 미확인");
}
function clientButton(row){
  const button=el("button",row.id.slice(0,16));
  button.addEventListener("click",()=>{openClient(row.id);$("detail").scrollIntoView({block:"start"});});
  return button;
}
async function openClient(id){
  clearTimeout(clientRefreshTimer);clientRefreshTimer=null;
  const ticket={kind:"client",id};
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  const out=$("detailBody");
  out.replaceChildren(el("p","단말 관측 조회 중"));
  const reload=el("button","상세 다시 조회");
  reload.addEventListener("click",()=>openClient(id));
  try{
    const row=await request("/api/client?"+new URLSearchParams({id}));
    if(expired||selected!==ticket)return;
    const withUnit=(value,unit)=>value==null?"미확인":value+unit;
    const activity={successful_tx_observed:"성공 프레임 증가 관측",no_successful_tx_increase:"성공 프레임 증가 없음"};
    const fields=[
      ["AP",row.ap_name],["WLC",row.controller],["대역",row.band],["관측 시각 KST",kst(row.observed_at)],
      ["Health",withUnit(row.health,"%")],["ACK SNR",withUnit(row.snr," dB")],
      ["최근 PHY 속도",withUnit(row.last_phy_rate," Mbps")],["부분 품질 점수",clientScore(row)],
      ["성공 프레임 재시도율",withUnit(row.station_retry,"%")],["성공 Tx 관측",activity[row.station_tx_activity]],
      ["Station Stats 구간 KST",row.station_start==null?"미확인":kst(row.station_start)+" ~ "+kst(row.station_end)],
      ["Airtime","미확인"],["원인 후보",candidateLabels[row.candidate]||"미확인"],
      ["비교 단말 중 저하",row.peer_comparable==null?"미확인":row.peer_degraded+" / "+row.peer_comparable]
    ];
    const manualBtn=detailRoute?null:el("button","이 단말 수동 조사");
    if(manualBtn)manualBtn.addEventListener("click",()=>openManualInvestigation({kind:"client",id,label:"임시 단말 "+id.slice(0,16)+" ("+row.ap_name+")"}));
    out.replaceChildren(el("h3","임시 단말 "+row.id),detailLink("client",id),reload,...(detailRoute?[]:[interestButton("clients",row),manualBtn]),
      el("p","Health와 ACK SNR로 계산한 부분 점수입니다. 성공 프레임 재시도율은 유효한 Station Stats 구간에서 계산합니다."),
      table(["항목","관측값"],fields));
    if(Number.isFinite(row.refresh_after)&&row.refresh_after>0){
      clientRefreshTimer=setTimeout(()=>{clientRefreshTimer=null;if(!expired&&!document.hidden&&selected===ticket)openClient(id);},row.refresh_after*1000);
    }
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","현재 단말 관측을 조회할 수 없습니다."),reload,detailLink("client",id));
  }
}

let submittedSearch="",submittedFilters={controller:"",band:"",radioFreshness:"",radioRisk:"",incidentStatus:""},refreshSearchClients=null;
// Tab-memory only: no localStorage, durable identity, or extra collection.
const interestTargets=new Map(),INTEREST_LIMIT=20;
let interestSyncSeq=0,knownServerUnloaded=0;
function interestKey(kind,id){
  if(!["radios","clients","aps"].includes(kind)||typeof id!=="string"||!/^[0-9a-f]{32}$/.test(id))return null;
  return kind+":"+id;
}
let operatorPinRows=null, operatorPinRead=null, operatorPinChecked=0, operatorPinMutating=false;
function resetOperatorPins(){
  operatorPinRows=null;operatorPinRead=null;operatorPinChecked=0;operatorPinMutating=false;
}
function updateOperatorPinControl(button){
  const saved=operatorPinRows?.some(row=>row.id===button.dataset.pinId)===true;
  const text=saved?"★":"☆";
  if(button.textContent!==text)button.textContent=text;
  button.setAttribute("aria-pressed",String(saved));
  button.setAttribute("aria-label",saved?"현황 고정 해제":"현황에 AP 고정");
  button.title=saved?"저장된 관심 AP에서 제외":"현재 계정 관심 AP로 저장 · 수집 설정은 바뀌지 않음";
  button.disabled=!button.dataset.pinId||(!saved&&!button.dataset.pinReady)||operatorPinMutating||operatorPinRows===null;
}
function syncOperatorPins(){
  for(const button of document.querySelectorAll(".operator-ap-pin"))updateOperatorPinControl(button);
  const marker=$("operator-ap-pins"), summary=$("content")?.querySelector(".operator-summary");
  if(expired||view!=="overview"||!summary||!operatorPinRows?.length){marker?.remove();return;}
  const rows=operatorPinRows;
  const key=JSON.stringify(rows.map(r=>[r.id,r.anchor,r.label,r.currently_published]));
  if(marker?.dataset.renderKey===key)return;
  const section=el("section",null,"operator-ap-pins");
  section.id="operator-ap-pins";section.dataset.renderKey=key;
  section.append(el("h3","★ 주요 관심 AP"));
  const list=el("ul");
  for(const item of rows.slice(0,8)){
    const li=el("li"),button=el("button",item.label);
    li.awqmRowKey=item.id;
    button.type="button";button.dataset.focusKey="operator-pin-open-"+item.id;
    button.disabled=!interestKey("radios",item.anchor);
    button.awqmRefreshAction=true;
    button.onclick=event=>{if(!expired&&event.currentTarget.isConnected)openInterestedAP(item);};
    const controls=el("span",null,"operator-ap-name");
    controls.append(operatorPinButton(item.id,item.anchor),button);
    li.append(controls,el("small",item.currently_published===true?"현재 관측 있음":"현재 관측 확인 불가 · 저장 자료"));
    list.append(li);
  }
  section.append(list);
  if(rows.length>8){
    const more=el("button","더보기 ("+rows.length+"대)");
    more.type="button";more.onclick=()=>navigate("interest");
    section.append(more);
  }
  if(marker){
    dom.patchChildren(marker,section);
    marker.dataset.renderKey=key;
  }else summary.after(section);
}
function loadOperatorPins(force=false){
  if(expired||(!force&&operatorPinRead))return operatorPinRead;
  if(!force&&Date.now()-operatorPinChecked<15000)return Promise.resolve(operatorPinRows!==null);
  const generation=sessionGeneration;
  operatorPinChecked=Date.now();
  const pending=(async()=>{
    try{
      const data=await request("/api/interests");
      if(expired||generation!==sessionGeneration||operatorPinRead!==pending)return false;
      if(!Array.isArray(data?.rows))return false;
      operatorPinRows=data.rows.filter(r=>r.kind==="aps"&&interestKey("aps",r.id)&&typeof r.label==="string").slice(0,INTEREST_LIMIT);
      syncOperatorPins();
      return true;
    }catch{return false;}
    finally{if(operatorPinRead===pending)operatorPinRead=null;}
  })();
  operatorPinRead=pending;
  return pending;
}
function operatorPinButton(id,anchor){
  const button=el("button","☆","operator-ap-pin");
  button.type="button";button.dataset.focusKey="operator-pin-"+id;
  if(interestKey("aps",id))button.dataset.pinId=id;
  button.setAttribute("aria-label","현황에 AP 고정");
  if(button.dataset.pinId&&interestKey("radios",anchor))button.dataset.pinReady="true";
  updateOperatorPinControl(button);
  if(!button.dataset.pinId)return button;
  if(!operatorPinRead&&Date.now()-operatorPinChecked>=15000)void loadOperatorPins();
  button.awqmRefreshAction=true;
  button.onclick=async event=>{
    const button=event.currentTarget;
    if(expired||operatorPinMutating||operatorPinRows===null||!button.isConnected||button.disabled)return;
    const generation=sessionGeneration, saved=operatorPinRows.some(r=>r.id===id);
    if(!saved&&!button.dataset.pinReady)return;
    operatorPinMutating=true;interestSyncSeq++;syncOperatorPins();
    try{
      const csrf=document.querySelector("input[name=csrf]").value;
      const response=await hostFetch(saved?"/api/interests/remove":"/api/interests/add-ap",{
        method:"POST",cache:"no-store",headers:{"Content-Type":"application/x-www-form-urlencoded"},
        body:new URLSearchParams(saved?{csrf,id}:{csrf,id,anchor}),
      });
      const data=await response.json();
      if(expired||generation!==sessionGeneration)return;
      if(!response.ok||(!saved&&data.saved!==true)){
        notice(interestErrorMessage(response.status,data,"관심 AP 저장을 확인하지 못했습니다."));return;
      }
      const read=await loadOperatorPins(true);
      if(!expired&&generation===sessionGeneration){
        const confirmed=read&&operatorPinRows.some(row=>row.id===id)!==saved;
        notice(confirmed?(saved?"계정에서 AP 고정을 해제했습니다.":"현황에 관심 AP를 고정했습니다."):
          "현재 계정 목록에서 변경 결과를 확인하지 못했습니다.");
      }
    }catch{if(!expired&&generation===sessionGeneration)notice("관심 AP 저장을 확인하지 못했습니다.");}
    finally{
      if(generation===sessionGeneration){operatorPinMutating=false;syncOperatorPins();}
    }
  };
  return button;
}
function interestErrorMessage(status,payload,fallback){
  const code=payload&&typeof payload.error==="string"?payload.error:"";
  if(code==="interest_limit_reached")return "계정당 최대 20건 한도를 초과하여 저장할 수 없습니다.";
  if(code==="interest_store_full")return "서버 관심 저장소 전체 용량 한도에 도달했습니다.";
  if(code==="target_not_found")return "현재 관측에서 대상과 연결된 Radio를 확인할 수 없습니다.";
  if(code==="interests_unavailable")return "계정 관심 저장소가 비활성화되어 있습니다.";
  if(code==="invalid_token")return "유효하지 않은 관심 대상 식별자입니다.";
  if(status===403)return "권한이 없어 계정 관심 목록을 변경할 수 없습니다.";
  return fallback;
}
function interestButton(kind,row){
  const key=interestKey(kind,row.id),prefix=kind==="aps"?"물리 AP ":"",b=el("button",prefix+"관심 추가");
  if(!key||(kind==="aps"&&!interestKey("radios",row.anchor))){b.disabled=true;return b;}
  function sync(){
    const added=interestTargets.has(key);
    b.textContent=prefix+(added?"관심 해제":"관심 추가");
    b.setAttribute("aria-pressed",String(added));
  }
  sync();
  b.onclick=()=>{
    if(expired||!b.isConnected)return;
    if(interestTargets.has(key)){
      const existing=interestTargets.get(key);
      interestTargets.delete(key);
      if(existing&&existing.saved)notice("현재 탭 목록에서만 제외했습니다. 계정 저장 삭제는 관심 대상 화면에서 실행하세요.");
    }else if(interestTargets.size>=INTEREST_LIMIT){notice("관심 대상은 탭당 최대 20건입니다.");return;}
    else interestTargets.set(key,{kind,id:row.id,label:kind==="radios"?row.ap_name+" · "+row.band:kind==="aps"?row.ap_name:row.id.slice(0,16),saved:false,currently_published:null,...(kind==="aps"?{anchor:row.anchor}:{})});
    sync();
  };
  return b;
}
function interestPanel(parent){
  const panel=el("section"),filters=el("div",null,"client-tabs"),body=el("div");
  let activeKind="all";
  panel.setAttribute("aria-label","관심 대상 목록");
  const filterKinds=[["all","전체"],["radios","Radio만"],["aps","물리 AP만"],["clients","단말만"]];
  const filterButtons=filterKinds.map(([k,label])=>{
    const b=el("button",label);b.type="button";
    b.onclick=()=>{if(!expired){activeKind=k;draw();}};
    filters.append(b);return [k,b];
  });
  const loadLabel=desktopHost?"이 PC의 저장 목록 불러오기":"서버 저장 목록 불러오기";
  panel.append(el("p","물리 AP와 Radio는 계정당 총 20건까지 저장할 수 있습니다. 단말 임시 ID는 현재 탭에서만 유지됩니다. 새로고침 후 ‘"+loadLabel+"’에서 다시 조회하세요."),filters,body);
  const controls=el("div",null,"pager");
  const loadSaved=el("button",loadLabel);
  const clear=el("button","관심 전체 해제");
  clear.title="현재 탭의 표시 목록만 비웁니다. 계정 저장 목록은 삭제하지 않습니다.";
  const clearSaved=el("button","계정 저장 전체 삭제");
  clearSaved.title="현재 탭에 불러오지 않은 항목을 포함하여 계정에 저장된 물리 AP와 Radio를 삭제합니다.";
  function savedKey(row){
    return ["aps","radios"].includes(row.kind??"radios")?interestKey(row.kind??"radios",row.id):null;
  }
  function syncClearSaved(){
    let savedCount=0;
    for(const item of interestTargets.values())if(item.saved)savedCount++;
    clearSaved.disabled=expired||(savedCount===0&&knownServerUnloaded===0);
  }
  function reconcileServerRows(rows){
    const serverKeys=new Set();
    for(const row of rows){
      const key=savedKey(row);
      if(key)serverKeys.add(key);
    }
    let cleared=0;
    for(const [key,item] of interestTargets.entries()){
      if(item.saved&&!serverKeys.has(key)){
        item.saved=false;
        item.currently_published=null;
        cleared++;
      }
    }
    return {serverKeys,cleared};
  }
  async function fetchServerRows(gen){
    const r=await hostFetch("/api/interests",{cache:"no-store"});
    if(expired||gen!==sessionGeneration)return null;
    if(r.status===401){invalidate();return null;}
    let d=null;try{d=await r.json();}catch(_){}
    if(expired||gen!==sessionGeneration)return null;
    if(!r.ok||!d)return {error:interestErrorMessage(r.status,d,"저장된 관심 목록 조회 실패")};
    return {rows:Array.isArray(d.rows)?d.rows:[]};
  }
  function draw(){
    if(expired||!panel.isConnected)return;
    for(const [k,b] of filterButtons)b.setAttribute("aria-pressed",String(k===activeKind));
    syncClearSaved();
    body.replaceChildren(el("p",interestTargets.size+" / "+INTEREST_LIMIT+"건"));
    if(!interestTargets.size){body.append(el("p","등록된 관심 대상 없음"));return;}
    const entries=[...interestTargets].filter(([,item])=>activeKind==="all"||item.kind===activeKind);
    if(!entries.length){body.append(el("p","선택한 구분의 관심 대상 없음"));return;}
    body.append(table(["구분","대상","저장 상태","동작"],entries.map(([key,item])=>{
      const actions=el("div"),open=el("button","현재 관측 조회");
      open.disabled=item.kind==="aps"&&!item.anchor;
      open.onclick=()=>{
        if(expired||!interestTargets.has(key))return;
        if(item.kind==="radios")openRadio(item.id);else if(item.kind==="aps")openInterestedAP(item);else openClient(item.id);
        $("detail").scrollIntoView({block:"start"});
      };
      actions.append(open);
      if(item.kind==="radios"){
        const reserveNav=el("button","정밀 분석 예약");
        reserveNav.onclick=async()=>{
          if(expired||!interestTargets.has(key))return;
          await openRadio(item.id);
          const box=$("detailBody").querySelector(".manual-jobs-panel");
          if(box)box.scrollIntoView({block:"start"});
        };
        actions.append(reserveNav);
      }
      if(item.kind==="radios"||item.kind==="aps"){
        if(!item.saved){
          const saveServer=el("button",desktopHost?"이 PC에 저장":"서버 저장");
          saveServer.onclick=async()=>{
            if(expired||!interestTargets.has(key))return;
            const gen=sessionGeneration;
            interestSyncSeq++;
            saveServer.disabled=true;
            try{
              const csrf=document.querySelector("input[name=csrf]").value;
              const ap=item.kind==="aps";
              const r=await hostFetch(ap?"/api/interests/add-ap":"/api/interests/add",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
                body:new URLSearchParams(ap?{csrf,id:item.id,anchor:item.anchor}:{csrf,id:item.id}),cache:"no-store"});
              if(expired||gen!==sessionGeneration)return;
              if(r.status===401){invalidate();return;}
              let payload=null;try{payload=await r.json();}catch(_){}
              if(expired||gen!==sessionGeneration)return;
              if(!r.ok||!payload||payload.saved!==true){
                notice(interestErrorMessage(r.status,payload,"관심 대상 저장 실패"));
                return;
              }
              interestSyncSeq++;
              operatorPinChecked=0;
              const cur=interestTargets.get(key);
              if(cur){cur.saved=true;cur.currently_published=payload.currently_published??true;}
              if(panel.isConnected)draw();
              notice(payload.duplicate?"이미 계정에 저장된 대상입니다.":"관심 대상을 사용자 계정에 저장했습니다.");
            }catch(e){if(!expired&&gen===sessionGeneration)notice("관심 대상 저장 실패");}
            finally{if(saveServer.isConnected)saveServer.disabled=false;}
          };
          actions.append(saveServer);
        }else{
          const removeSaved=el("button","계정 저장 삭제");
          removeSaved.onclick=async()=>{
            if(expired||!interestTargets.has(key))return;
            const gen=sessionGeneration;
            interestSyncSeq++;
            removeSaved.disabled=true;
            const reconcileAfterError=async(fallbackMsg)=>{
              try{
                const check=await fetchServerRows(gen);
                if(!check||check.error||expired||gen!==sessionGeneration){
                  if(!expired&&gen===sessionGeneration)notice(fallbackMsg);
                  return;
                }
                interestSyncSeq++;
                const {serverKeys}=reconcileServerRows(check.rows);
                if(!serverKeys.has(key)){
                  interestTargets.delete(key);
                  if(panel.isConnected){clearDetail();draw();}
                  notice("서버 상태 재확인 결과 해당 항목은 이미 삭제되어 목록을 동기화했습니다.");
                  return;
                }
                if(panel.isConnected)draw();
                notice(fallbackMsg);
              }catch(_){if(!expired&&gen===sessionGeneration)notice(fallbackMsg);}
            };
            try{
              const csrf=document.querySelector("input[name=csrf]").value;
              const r=await hostFetch("/api/interests/remove",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
                body:new URLSearchParams({csrf,id:item.id}),cache:"no-store"});
              if(expired||gen!==sessionGeneration)return;
              if(r.status===401){invalidate();return;}
              let payload=null;try{payload=await r.json();}catch(_){}
              if(expired||gen!==sessionGeneration)return;
              if(!r.ok||!payload){
                await reconcileAfterError(interestErrorMessage(r.status,payload,"계정 저장 삭제 실패"));
                return;
              }
              interestSyncSeq++;
              operatorPinChecked=0;
              if(payload.removed!==true){
                const cur=interestTargets.get(key);
                if(cur){cur.saved=false;cur.currently_published=null;}
                if(panel.isConnected)draw();
                notice("계정 저장 목록에 이미 없는 항목입니다. 목록을 동기화했습니다.");
                return;
              }
              interestTargets.delete(key);
              if(panel.isConnected){clearDetail();draw();}
              notice("계정 저장 목록에서 삭제했습니다.");
            }catch(e){
              if(!expired&&gen===sessionGeneration)await reconcileAfterError("계정 저장 삭제 실패");
            }
            finally{if(removeSaved.isConnected)removeSaved.disabled=false;}
          };
          const removeTab=el("button","탭에서 제외");
          removeTab.onclick=()=>{
            if(expired)return;
            interestTargets.delete(key);clearDetail();draw();
            notice("현재 탭 목록에서만 제외했습니다. 계정 저장 항목은 유지됩니다.");
          };
          actions.append(removeSaved,removeTab);
        }
      }
      if(!item.saved){
        const remove=el("button","관심 해제");
        remove.onclick=()=>{if(!expired){interestTargets.delete(key);clearDetail();draw();}};
        actions.append(remove);
      }
      const statusText=item.saved?(item.currently_published===false?"계정 저장 · 현재 관측 없음 (상태 미확정)":"계정 저장 · 관측 중"):"탭 임시 (미저장)";
      return [item.kind==="radios"?"AP / Radio":item.kind==="aps"?"물리 AP":"단말 (임시 ID)",item.label,statusText,actions];
    })));
  }
  loadSaved.onclick=async()=>{
    if(expired)return;
    const gen=sessionGeneration,seq=interestSyncSeq;
    loadSaved.disabled=true;
    try{
      const res=await fetchServerRows(gen);
      if(!res||expired||gen!==sessionGeneration||seq!==interestSyncSeq)return;
      if(res.error){notice(res.error);return;}
      const rows=res.rows;
      const {cleared}=reconcileServerRows(rows);
      if(!rows.length){
        knownServerUnloaded=0;
        if(panel.isConnected)draw();
        notice(cleared?"서버에서 삭제된 "+cleared+"건의 저장 상태를 해제했습니다. 계정에 저장된 관심 대상이 없습니다.":"계정에 저장된 관심 대상이 없습니다.");
        return;
      }
      let added=0,updated=0,skippedFull=0;
      for(const row of rows){
        const key=savedKey(row);
        if(!key)continue;
        if(interestTargets.has(key)){
          const existing=interestTargets.get(key);
          existing.saved=true;
          existing.currently_published=Boolean(row.currently_published);
          if(existing.kind==="aps"){existing.anchor=row.anchor;existing.label=row.label;}
          updated++;
          continue;
        }
        if(interestTargets.size>=INTEREST_LIMIT){skippedFull++;continue;}
        interestTargets.set(key,{kind:row.kind??"radios",id:row.id,label:row.label,anchor:row.anchor,saved:true,currently_published:Boolean(row.currently_published)});
        added++;
      }
      knownServerUnloaded=skippedFull;
      if(!panel.isConnected)return;
      draw();
      if(skippedFull>0)notice("현재 탭 목록(20건)이 가득 차 계정 저장 항목 "+skippedFull+"건을 불러오지 못했습니다. (추가 "+added+"건, 동기화 "+updated+"건)");
      else if(added>0)notice("계정 저장 관심 대상 "+added+"건을 불러왔습니다."+(cleared?" (서버 삭제 반영 "+cleared+"건)":""));
      else if(cleared>0)notice("서버 삭제 "+cleared+"건을 반영했습니다. 계정 저장 관심 대상 "+updated+"건이 동기화되어 있습니다.");
      else notice("계정 저장 관심 대상 "+updated+"건이 이미 현재 탭 목록에 표시되어 있습니다.");
    }catch(e){if(!expired&&gen===sessionGeneration&&seq===interestSyncSeq)notice("저장된 관심 목록 조회 실패");}
    finally{if(loadSaved.isConnected)loadSaved.disabled=false;}
  };
  clear.onclick=()=>{
    if(expired)return;
    interestTargets.clear();clearDetail();draw();
    notice("현재 탭의 임시 표시 목록만 비웠습니다. 계정 저장 목록은 유지됩니다.");
  };
  clearSaved.onclick=async()=>{
    if(expired)return;
    const gen=sessionGeneration,startSeq=++interestSyncSeq;
    clearSaved.disabled=true;
    let removed=0;
    try{
      let listRes=null;
      try{listRes=await fetchServerRows(gen);}catch(_){listRes={error:"네트워크 오류로 저장된 관심 목록을 조회하지 못했습니다."};}
      if(!listRes||expired||gen!==sessionGeneration)return;
      if(listRes.error){notice(listRes.error);return;}
      const serverRows=listRes.rows;
      if(!serverRows.length){
        if(startSeq===interestSyncSeq){
          reconcileServerRows([]);
          knownServerUnloaded=0;
        }
        if(panel.isConnected)draw();
        notice(startSeq===interestSyncSeq?"계정에 저장된 관심 대상이 없습니다.":"진행 중 새 변경이 반영되어 최신 상태를 유지합니다.");
        return;
      }
      const csrf=document.querySelector("input[name=csrf]").value;
      for(const row of serverRows){
        if(expired||gen!==sessionGeneration)return;
        const key=savedKey(row);
        try{
          const r=await hostFetch("/api/interests/remove",{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
            body:new URLSearchParams({csrf,id:row.id}),cache:"no-store"});
          if(expired||gen!==sessionGeneration)return;
          if(r.status===401){invalidate();return;}
          let payload=null;try{payload=await r.json();}catch(_){}
          if(expired||gen!==sessionGeneration)return;
          if(r.ok&&payload){
            if(payload.removed===true)removed++;
            if(key&&interestTargets.has(key)&&interestTargets.get(key).saved)interestTargets.delete(key);
          }
        }catch(_){}
      }
      // Advance sequence after mutations finish so any GET started during bulk delete is invalidated.
      const verifySeq=++interestSyncSeq;
      let after=null;
      try{after=await fetchServerRows(gen);}catch(_){after={error:"네트워크 오류로 최종 서버 상태를 확인하지 못했습니다."};}
      if(expired||gen!==sessionGeneration)return;
      if(verifySeq!==interestSyncSeq){
        if(panel.isConnected){clearDetail();draw();}
        notice("요청 시점의 계정 저장 "+removed+"건을 삭제했습니다. 진행 중 새 변경이 반영되어 최신 상태를 유지합니다.");
        return;
      }
      if(!after||after.error){
        if(panel.isConnected){clearDetail();draw();}
        notice("요청 시점의 계정 저장 "+removed+"건 삭제를 요청했으나 최종 서버 상태 재확인에 실패했습니다. 목록을 다시 불러와 확인하세요.");
        return;
      }
      reconcileServerRows(after.rows);
      for(const row of after.rows){
        const k=savedKey(row);
        if(k&&interestTargets.has(k)){
          const existing=interestTargets.get(k);
          existing.saved=true;
          existing.currently_published=Boolean(row.currently_published);
          if(existing.kind==="aps"){existing.anchor=row.anchor;existing.label=row.label;}
        }
      }
      knownServerUnloaded=after.rows.filter(r=>{const k=savedKey(r);return k&&!interestTargets.has(k);}).length;
      if(!panel.isConnected)return;
      clearDetail();draw();
      if(after.rows.length===0)notice("계정 저장 관심 대상 "+removed+"건을 모두 삭제했습니다.");
      else notice("요청 시점의 계정 저장 "+removed+"건을 삭제했습니다. 현재 서버에 "+after.rows.length+"건이 남아 있습니다.");
    }finally{if(clearSaved.isConnected)syncClearSaved();}
  };
  controls.append(loadSaved,clear,clearSaved);
  panel.append(controls);parent.append(panel);draw();
}
function markOperatorMatch(host,display,query,channel=false){
  if(!query||!unified)return display;
  const ranges=unified.operatorMarkRanges(display,query,channel);
  if(!ranges.length)return display;
  const output=host||el("span");
  let offset=0;output.replaceChildren();
  for(const [first,last] of ranges){
    if(first>offset)output.append(document.createTextNode(display.slice(offset,first)));
    output.append(el("mark",display.slice(first,last),"awqm-hl"));
    offset=last;
  }
  if(offset<display.length)output.append(document.createTextNode(display.slice(offset)));
  return output;
}
function operatorSkeleton(host,valid){
  let box=null;
  const timer=setTimeout(()=>{
    if(!host.isConnected||!valid()||document.hidden)return;
    box=el("div",null,"operator-skeleton");
    box.setAttribute("aria-hidden","true");
    const cards=el("div",null,"operator-skeleton-cards");
    for(let i=0;i<4;i++)cards.append(el("span"));
    box.append(cards);
    for(let i=0;i<6;i++)box.append(el("span",null,"operator-skeleton-row"));
    host.append(box);
  },150);
  return ()=>{clearTimeout(timer);box?.remove();};
}
function searchGroup(parent,kind,title,query,end,filters){
  const panel=el("section",null,"search-group"),body=el("div");
  panel.setAttribute("aria-label",title);
  panel.append(el("h3",title),body);parent.append(panel);
  let serial=0,currentPage=1;
  if(kind==="clients")refreshSearchClients=()=>{if(panel.isConnected)load(currentPage);};
  async function load(number){
    currentPage=number;
    const attempt=++serial,params=new URLSearchParams({q:query,page:String(number),size:"8"});
    if(filters.controller)params.set("controller",filters.controller);
    if(filters.band)params.set("band",filters.band);
    if(kind==="radios"&&filters.radioFreshness)params.set("freshness",filters.radioFreshness);
    if(kind==="radios"&&filters.radioRisk)params.set("risk_status",filters.radioRisk);
    if(kind==="incidents"){
      params.set("start",String(Math.max(0,end-DEFAULT_OPERATIONS_HISTORY_DAYS*86400)));params.set("end",String(end));params.set("status",filters.incidentStatus||"all");
    }
    body.replaceChildren(el("p","조회 중"));
    try{
      let result;
      if(kind==="radios"&&(filters.inventoryIp||filters.apGroup)){
        const csrf=document.querySelector("input[name=csrf]").value;
        const response=await hostFetch("/api/admin/radio-inventory/search",{method:"POST",cache:"no-store",
          headers:{"Content-Type":"application/x-www-form-urlencoded"},body:new URLSearchParams({csrf,
            q:query,page:String(number),size:"8",controller:filters.controller,band:filters.band,
            freshness:filters.radioFreshness,risk_status:filters.radioRisk,ip:filters.inventoryIp,group:filters.apGroup})});
        if(response.status===401){invalidate();return;}
        if(!response.ok)throw Error("inventory search unavailable");
        result=await response.json();
      }else result=await request("/api/"+kind+"?"+params);
      if(expired||!panel.isConnected||attempt!==serial)return;
      body.replaceChildren();
      if(!result.rows.length){
        const message=kind==="clients"&&!result.enabled?(desktopHost?"단말 품질 평가 비활성 · 별표로 지정한 AP는 집중 관측에서 확인하세요.":"단말 상세 수집 비활성"):
          kind==="clients"&&!result.available?"현재 단말 관측을 확인할 수 없습니다.":"검색 결과 없음";
        body.append(el("p",message));
      }else{
        body.append(table(["AP","WLC",kind==="radios"?"대역 / 채널":"대역",kind==="clients"?"임시 단말 ID":kind==="incidents"?"최근 관측 KST":"관측 시각 KST",...(kind==="clients"?[]:["관측 / 이력 상태"]),...(kind==="radios"?["Radio 정책 상태"]:[]),"상세"],
          result.rows.map(row=>{
            const open=el("button","상세 보기");
            const identifier=kind==="clients"?row.id.slice(0,16):kind==="incidents"?row.incident_id.slice(0,12):row.band;
            open.setAttribute("aria-label",row.ap_name+" "+identifier+" 상세 보기");
            open.addEventListener("click",()=>{
              if(kind==="clients")openClient(row.id);
              else if(kind==="incidents")openIncident(row.incident_id);
              else openRadio(row.id);
              $("detail").scrollIntoView({block:"start"});
            });
            const bandLabel=kind==="radios"&&Number.isInteger(row.channel) ?
              (row.band||"대역 미확인")+" / "+row.channel : row.band;
            return [markOperatorMatch(null,row.ap_name,query),row.controller,
              markOperatorMatch(null,bandLabel,query,kind==="radios"),kind==="clients"?row.id.slice(0,16):
              kst(kind==="incidents"?row.last_at:row.observed_at),
              ...(kind==="clients"?[]:[kind==="radios"?(unified?.radioObservationText?unified.radioObservationText(row):(row.freshness==="observed"?"최근 관측":"오래됨 / 확인 불가")):
                (row.ended_at==null?"미종료":"종료 기록")+" · "+(incidentLabels[row.display_state]||"현재 확인 불가")]),...(kind==="radios"?[radioPolicyLabels[row.risk_status]||"미확인"]:[]),(()=>{if(kind==="incidents")return open;const actions=el("div");actions.append(open,interestButton(kind,row));return actions;})()];
          })));
      }
      const pages=Math.max(1,Math.ceil(result.total/result.size));
      if(pages>1||number>1){
        const controls=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
        prev.disabled=number===1;next.disabled=number>=pages;
        prev.onclick=()=>load(number-1);next.onclick=()=>load(number+1);
        controls.append(prev,el("span",number+" / "+pages+" · "+result.total+"건"),next);body.append(controls);
      }
      if(kind==="clients"&&result.refresh_after>0)setTimeout(()=>{
        if(!expired&&!document.hidden&&panel.isConnected&&attempt===serial)load(number);
      },result.refresh_after*1000);
    }catch(e){
      if(expired||!panel.isConnected||attempt!==serial)return;
      const retry=el("button","다시 조회");retry.onclick=()=>load(number);
      body.replaceChildren(el("p","조회할 수 없습니다."),retry);
    }
  }
  load(1);
}
let registeredWlcCatalog=[], deviceWlcCatalog=[], overviewWlcCatalog=[];
function normalizeWlcEntries(entries){
  const seen=new Set(), list=[];
  for(const item of entries||[]){
    if(!item)continue;
    const id=typeof item==="string"?item:(item.id||item.controller||"");
    if(!id||seen.has(id))continue;
    seen.add(id);
    const hostname=typeof item==="object"&&item.hostname&&item.hostname_status!=="key_changed"?item.hostname:"";
    list.push({id,label:hostname&&hostname!==id?id+" ("+hostname+")":id});
  }
  return list;
}
function syncGlobalWlcOptions(entries,{source="overview"}={}){
  if(expired)return;
  const incoming=normalizeWlcEntries(entries);
  let removedSelected="";
  if(source==="devices"){
    const prevIds=new Set(deviceWlcCatalog.map(item=>item.id));
    const nextIds=new Set(incoming.map(item=>item.id));
    const cur=boardFilters.controller||$("global-wlc")?.value||"";
    if(cur&&prevIds.has(cur)&&!nextIds.has(cur))removedSelected=cur;
    deviceWlcCatalog=incoming;
  }else{
    overviewWlcCatalog=incoming;
  }
  const merged=new Map();
  for(const item of deviceWlcCatalog)merged.set(item.id,item);
  for(const item of overviewWlcCatalog)if(!merged.has(item.id))merged.set(item.id,item);
  const list=Array.from(merged.values());
  const sel=$("global-wlc");
  if(!sel||sel.tagName!=="SELECT")return;
  registeredWlcCatalog=list;
  const prevValue=removedSelected?"":(sel.value||boardFilters.controller||"");
  sel.replaceChildren(new Option("전체 WLC",""),...list.map(item=>new Option(item.label,item.id)));
  if(prevValue&&list.some(item=>item.id===prevValue)){
    sel.value=prevValue;
  }else if(prevValue){
    sel.append(new Option(prevValue,prevValue));
    sel.value=prevValue;
  }else{
    sel.value="";
  }
  if(removedSelected){
    syncControllerScope("");
    if($("scope-note"))$("scope-note").textContent="선택한 WLC("+removedSelected+")가 등록 범위에서 사라졌습니다. 전체 등록 WLC로 전환했습니다.";
    if(boardView(view)&&!busy)refresh(true);
    else if(view==="observations")renderObservationsHub($("content"));
  }
  updateScopeBar();
}
function updateScopeBar(){
  const bar=$("scope-bar"), summary=$("scope-summary"), clearBtn=$("clear-global-wlc"), note=$("scope-note");
  if(!bar||!summary)return;
  const showBar=Boolean(unified&&(boardView(view)||listView(view)));
  bar.hidden=!showBar;
  if(!showBar)return;
  const selectedWlc=boardFilters.controller||"";
  const totalCount=overviewData?.controller_count??registeredWlcCatalog.length;
  const totalText=totalCount?totalCount+"대":"등록 WLC";
  if(boardView(view)){
    const group=overviewData?.service_ap_monitoring?.cluster_groups?.find(x=>x.id===boardFilters.cluster_group);
    summary.textContent=group
      ? "적용 범위: 서비스 모니터링 그룹 "+group.name+" (등록 WLC 카드는 고정 표시)"
      : selectedWlc
        ? "적용 범위: 선택 WLC "+selectedWlc+" (전체 "+totalText+" 기준 선택값 · 등록 WLC 카드는 고정 표시)"
        : "적용 범위: 전체 등록 WLC ("+totalText+" 전체 집계)";
  }else{
    summary.textContent=selectedWlc
      ? "적용 범위: 선택 WLC "+selectedWlc+" (장애 관리 내부 필터와 함께 적용)"
      : "적용 범위: 전체 WLC (장애 관리 내부 필터와 함께 적용)";
  }
  if(clearBtn)clearBtn.hidden=!selectedWlc&&!(boardView(view)&&boardFilters.cluster_group);
  if(note&&!note.textContent&&listView(view)){
    note.textContent="현재 이상 관측·장애 이력은 WLC 선택 및 탭 내부 조건으로 조회합니다.";
  }
}
function syncControllerScope(controller, updateRecent=true) {
  if((boardFilters.controller||"")!==controller||boardFilters.cluster_group)resetApComparison();
  if((boardFilters.controller||"")!==controller){
    resetOperatorNotifications();
    overviewSparklines.clear();
    clearDetail();
    analysisTarget=null;
    incidentPage=1;
    incidentsHubState.formalPage=1;
    obsHubState.areaId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
    incidentsHubState.hourly=null;
    incidentsHubState.targetId="";
    incidentsHubState.targetLabel="";
    incidentsHubState.autoRun=false;
  }
  boardFilters=controller?{controller}:{};
  if(obsHubState.controller!==controller){
    obsHubState.controller=controller;
    obsHubState.page=1;
  }
  diagScope=controller;
  if($("global-wlc")&&$("global-wlc").value!==controller){
    if(controller&&!Array.from($("global-wlc").options||[]).some(o=>o.value===controller)){
      $("global-wlc").append(new Option(controller,controller));
    }
    $("global-wlc").value=controller;
  }
  if($("scope-note"))$("scope-note").textContent="";
  updateScopeBar();
  if(updateRecent)renderOperatorRecent();
}
function applyScope(fields) {
  const controller=fields?.controller||"";
  syncControllerScope(controller);
  overviewData=null;
  overviewError="";
  clearDetail();
  page=1;
  viewContext.clear();$("restore-target").hidden=true;
  if(isSettings(view))return;
  if(view==="diagnostics"){diagScope=controller;render();}
  else if(boardView(view)){render();refresh(true);}
  else if(listView(view)){
    incidentPage=1;incidentCutoff=null;incidentsHubState.candidatePage=1;incidentsHubState.formalPage=1;
    if(incidentsHubState.targetKind==="wlc"&&controller)incidentsHubState.targetId=controller;
    renderIncidentsHub($("content"));
  }
  else navigate("overview");
}
const obsHubState={tab:"ap",apSubView:"physical",page:1,q:"",tabQueries:{wlc:"",ap:"",client:""},controller:"",band:"",freshness:"",risk_status:"",ssidKind:"all",ssidValue:"",ssidOptions:[],wlcOptions:[],quickRadio:"",radioFilterDetails:false,radioBands:[],serial:0,debounceTimer:null,lastWlcRows:[],reload:null,returnToAp:null};

function wlcMemoryLabel(value, status, at) {
  const labels={disabled:"수집 OFF",permission_denied:"권한 부족",unsupported:"명령 미지원",
    parse_error:"형식 미지원",cpu_protection:"CPU 보호로 보류",budget_deferred:"시간 한도로 보류",
    transport_error:"CLI 통신 실패",stale:"오래됨",not_collected:"미수집",not_run:"미수집",
    unavailable:"미측정",observed:""};
  const meta=labels[status]??"미측정";
  if(!Number.isFinite(value))return meta||"미수집";
  return Math.round(value)+"%"+(meta?" · 이전 값 ("+meta+")":"")+
    (Number.isFinite(at)?" · 마지막 성공 "+kst(at):"");
}

function wlcMemoryPanel(id,stillCurrent){
  const box=el("section",null,"obs-detail-section");
  box.id="wlc-memory-detail";
  box.append(el("h4","WLC 메모리"));
  const body=el("div"),status=el("p","메모리 관측 정보 조회 중");
  let serial=0;
  status.setAttribute("aria-live","polite");
  box.append(status,body);
  async function read(){
    const update=++serial;
    try{
      const info=await request("/api/controller-memory?"+new URLSearchParams({id}));
      if(!box.isConnected||!stillCurrent()||serial!==update)return;
      const d=info.data;
      let state=info.status==="parsed"?"observed":info.status;
      if(state==="observed"&&Number.isFinite(info.observed_at)&&Date.now()/1000-info.observed_at>360)state="stale";
      status.textContent=wlcMemoryLabel(d?.percent,state,info.observed_at);
      const toggle=el("button",info.enabled?"메모리 수집 끄기":"메모리 수집 켜기");
      toggle.type="button";
      toggle.onclick=async()=>{
        toggle.disabled=true;
        try{
          const r=await hostFetch("/api/controller-memory/configure",{
            method:"POST",body:new URLSearchParams({id,enabled:info.enabled?"off":"on"})});
          if(!r.ok)throw Error("memory setting failed");
          if(box.isConnected&&stillCurrent()){await read();obsHubState.reload?.();}
        }catch{
          if(box.isConnected&&stillCurrent()){status.textContent="메모리 수집 설정을 바꾸지 못했습니다.";toggle.disabled=false;}
        }
      };
      body.replaceChildren();
      if(d){
        body.append(table(["항목","장비 보고값"],[
          ["전체",d.total+" "+d.unit],["사용",d.used+" "+d.unit],["여유",d.free+" "+d.unit]]));
      }
      body.append(toggle);
    }catch{
      if(box.isConnected&&stillCurrent()&&serial===update){
        body.replaceChildren();status.textContent="메모리 관측 정보를 확인할 수 없습니다.";
      }
    }
  }
  queueMicrotask(()=>{if(box.isConnected&&stillCurrent())read();});
  return box;
}

function openWlcDetail(row,data=overviewData){
  if(!row||expired)return;
  const detailTicket={kind:"wlc",id:row.id};
  selected=detailTicket;incidentPanel=null;$("detail").hidden=false;
  const out=$("detailBody");
  const crossLabels=unified?.crossCheckLabels||{confirmed:"상호 확인",peer_disagreement:"Peer 관측 상충",time_unaligned:"시각 불일치 (>30초)",self_only:"자체 관측만",peer_only:"Peer 관측만",issue_observed:"상태 이상 관측",not_observed:"미관측"};
  const fmtCount=v=>unified?.countOrUnknown?unified.countOrUnknown(v):(v==null?"미확인":String(v));
  const fmtPct=v=>unified?.pct?unified.pct(v):(v==null?"미확인":v+"%");
  const loadText=l=>{
    if(!l||l.data_source==="unavailable")return "미확인 ("+(unified?.radioReasonLabel?unified.radioReasonLabel(l?.reason):l?.reason||"미수집")+")";
    const tag=l.official?"공식":"보조 Active만";
    return "Active "+fmtCount(l.active)+" ("+fmtPct(l.active_share_percent)+") / Standby "+(l.standby==null?"미확인":fmtCount(l.standby)+" ("+fmtPct(l.standby_share_percent)+")")+" · "+tag;
  };
  const actions=el("div",null,"obs-detail-actions");
  const goAp=el("button","이 WLC의 AP 보기");
  goAp.addEventListener("click",()=>jumpObservation("ap",row.id));
  const goClient=el("button","이 WLC의 단말 보기");
  goClient.addEventListener("click",()=>jumpObservation("client",row.id));
  const goDiag=el("button","이 WLC 수집 진단 열기");
  goDiag.addEventListener("click",()=>openDiagnostics(row.id));
  const goManual=el("button","이 WLC 수동 조사");
  goManual.addEventListener("click",()=>openManualInvestigation({kind:"wlc",id:row.id,label:row.id}));
  const goRadio=el("button","이 WLC의 Radio 보기");
  goRadio.onclick=()=>jumpObservation("radios",row.id);
  actions.append(goAp,goRadio,goClient,goManual,goDiag);
  if(desktopHost){
    const latest=el("button","최근 CLI 원문 보기"),state=el("span");
    latest.id="wlc-latest-capture";latest.type="button";latest.dataset.owner=row.id;latest.disabled=true;
    state.id="wlc-capture-state";
    latest.setAttribute("aria-describedby",state.id);
    latest.onclick=()=>window.localCapture?.openLatestFor(row.id);
    actions.append(latest,state);
  }

  const basicSec=el("section",null,"obs-detail-section");
  basicSec.append(el("h4","등록 · 연결 · 자원"),table(["항목","관측값"],[
    ["WLC ID",row.id],
    ["호스트네임",row.hostname||"미확인"],
    ["관리 IP",row.management_ip||"권한 범위 외 / 미표시"],
    ["SSH 연결",row.ssh_connection?.label||"미확인"],
    ["CPU",row.cpu==null?"미측정":row.cpu+"%"+(row.resource_collection?.cpu_status==="stale"?" (오래됨)":"")],
    ["메모리",wlcMemoryLabel(row.memory,row.resource_collection?.memory_status,row.resource_collection?.memory_observed_at)],
    ["최근 수집 오류",collectionCodeLabel(row.recent_error,"보고 없음")],
    ["마지막 성공",kst(row.last_success_at)],
    ["다음 예정",kst(row.next_due_at)],
  ]));

  const clusterSec=el("section",null,"obs-detail-section");
  const m=row.membership||{};
  clusterSec.append(el("h4","클러스터 멤버십 · 부하"),table(["항목","관측값"],[
    ["멤버십 상태",(unified?.stateLabel?unified.stateLabel(m.state||"unknown"):m.state||"미확인")+(m.role?" ("+unified.observedRole(row)+")":"")],
    ["교차 확인",crossLabels[row.cross_check?.status]||"미관측"],
    ["동시 Peer / 전체",(m.aligned_peer_observations??"미확인")+" / "+(m.peer_observations??0)],
    ["멤버십 시각 KST",kst(m.observed_at)],
    ["AP 부하",loadText(row.ap_load)],
    ["단말 부하",loadText(row.client_load)],
  ]));

  clusterSec.append(unified.controllerDetail(row,data));
  const pipeSec=el("section",null,"obs-detail-section");
  const rc=row.radio_observation, cc=row.client_count;
  pipeSec.append(el("h4","Radio · 단말 수집 추적"),table(["항목","상태 / 관측값"],[
    ["Radio 관측 상태",rc?(unified?.radioObsLabels?.[rc.observation_status]||rc.observation_status)+" · "+(unified?.radioReasonLabel?unified.radioReasonLabel(rc.reason):rc.reason):"미확인"],
    ["Radio 식별 / 미식별",rc?(rc.identified_radios??0)+" / "+(rc.unidentified_radios??0):"미확인"],
    ["Radio DB 커밋",rc?(rc.db_status==="commit_failed"?"저장 실패":kst(rc.last_db_commit_at)):"미확인"],
    ["단말 Association 상태",cc?(unified?.radioObsLabels?.[cc.status]||cc.status)+" · "+(unified?.radioReasonLabel?unified.radioReasonLabel(cc.reason):cc.reason):"미확인"],
    ["단독 고유 활성 단말",cc?(cc.active_clients==null?"미측정":String(cc.active_clients)):"미측정"],
  ]));

  out.replaceChildren(
    el("h3",row.id+(row.hostname?" · "+row.hostname:"")+" · WLC 상세"),
    el("p","수집·관측 상태 정보입니다. 미확인·연결 끊김은 실제 WLC 장애 확정이 아닙니다."),
    actions, basicSec, clusterSec, pipeSec
  );
  if(desktopHost)basicSec.after(wlcMemoryPanel(row.id,()=>!expired&&selected===detailTicket));
  window.localCapture?.refreshShortcut();
}

function trafficMbps(value){
  if(!Number.isFinite(value))return "—";
  return value>0&&value<0.001?"<0.001 Mbps":value.toLocaleString("ko-KR",{maximumFractionDigits:3})+" Mbps";
}

function apTrafficEvidencePanel(detail,apToken,stillCurrent){
  const root=el("section",null,"obs-detail-section");
  root.id="ap-traffic-evidence";
  root.append(el("h4","단말별 트래픽 · 사용자 순위 · 외부 AP 후보"));
  const controls=el("div",null,"obs-detail-actions"), out=el("div");
  const state=el("p","상세 수집 상태 확인 중");
  state.setAttribute("aria-live","polite");
  const win=el("select"),radio=el("select");
  win.setAttribute("aria-label","측정 구간");
  radio.setAttribute("aria-label","상세 Radio");
  win.append(new Option("최근 1분","60"),new Option("최근 5분","300"));
  // Slow replies can make two comparable samples span more than a minute.
  win.value="300";
  radio.append(new Option("전체 Radio",""));
  for (const row of detail.radios||[]){
    radio.append(new Option(row.band+" · 채널 "+(row.channel??"미확인"),row.id));
  }
  if(detail.preferredBand){
    const first=(detail.radios||[]).find(r=>r.band===detail.preferredBand);
    if(first)radio.value=first.id;
  }
  const start=el("button","이 AP 상세 수집 지정"), stop=el("button","상세 수집 해제"),
        reload=el("button","측정값 새로 조회");
  for(const button of [start,stop,reload])button.type="button";
  controls.append(win,radio,start,stop,reload);
  controls.hidden=true;
  root.append(state,controls,out);

  const labels={before_detail:"상세 수집 전",waiting:"지정됨 · 수집 대기",first_sample:"측정 대기 · 첫 표본",
    measured:"상세 수집 중",partial:"상세 수집 중 · 자료 일부 누락",error:"수집 오류",stale:"마지막 표본이 오래됨",
    not_permitted:"상세 수집 중단 · WLC 연결과 AP 상태를 확인하세요.",
    detail_unavailable:"상세 수집 비활성 · 로컬 수집 상태와 설정을 확인하세요."};
  const activity={first:"측정 대기 · 첫 표본",zero:"구간 활동 미관측 (0 B)",traffic:"트래픽 관측",
    packet_activity:"패킷 활동 관측 · 바이트 미측정",unmeasured:"측정 불가"};
  const candidate={candidate:"중첩 후보",managed:"관리 BSSID",nonoverlap:"주파수 비중첩",
    stale:"탐지 시각 불일치/미확인",unknown_overlap:"채널 폭/중첩 미확인",
    ownership_unknown:"소속 미확인",insufficient:"판단 자료 부족",conflicting_duplicate:"서로 다른 중복 관측"};
  const bytes=n=>Number.isFinite(n)?(n===0?"0 B":n<1e6?(n/1e3).toLocaleString("ko-KR",{maximumFractionDigits:3})+" kB":
    (n/1e6).toLocaleString("ko-KR",{maximumFractionDigits:3})+" MB"):"미측정";
  const number=(n,suffix)=>Number.isFinite(n)?n.toLocaleString("ko-KR",{maximumFractionDigits:3})+suffix:"—";
  const alias=(label,key)=>label+" "+String(key).slice(0,12);
  const direction={aos8_ap:"AOS 8 기본 방향 · 현장 미검증",configured:"설정된 송수신 방향",mixed:"기본 방향과 설정된 방향 혼재 · 일부 현장 미검증"};
  const pages=new Map();
  function paged(key,rows,build){
    const size=100, box=el("div");
    function show(page){
      const start=(page-1)*size;
      pages.set(key,page);
      box.replaceChildren(build(rows.slice(start,start+size)));
      if(rows.length>size)box.append(renderObsPager(rows.length,page,size,show));
    }
    show(Math.min(pages.get(key)||1,Math.max(1,Math.ceil(rows.length/size))));
    return box;
  }
  let version=0,generation=null,enabled=false,doingAction=false,pollTimer=null,busyResponses=0;
  const retryDelays=[10000,20000,40000,80000,160000];
  function resetRetries(){
    busyResponses=0;
    reload.textContent="측정값 새로 조회";
  }
  const current=()=>root.isConnected&&stillCurrent();
  function render(data){
    enabled=data.enabled===true;
    generation=Number.isSafeInteger(data.generation)?data.generation:null;
    state.textContent=labels[data.phase]||"상세 수집 상태 미확인";
    controls.hidden=!enabled;
    if(detail.focusEpisode){start.hidden=true;stop.hidden=true;}
    start.disabled=generation!==null||doingAction;
    stop.disabled=generation===null||doingAction;
    const openKeys=new Set([...out.querySelectorAll("details[open]")].map(n=>n.dataset.apEvidenceKey));
    const t=data.traffic,r=data.rf;
    if(!t&&!r){out.replaceChildren();return;}
    const traffic=el("section"), rf=el("section");
    if(t){
      const interval=data.ap_total||t.simultaneous;
      const devices=new Map((t.devices||[]).map(d=>[d.device,d]));
      const deviceTable=rows=>table(["단말 가명","단말 송신","단말 수신","상태","유효 시간","송신량","수신량","PHY 링크 Tx / Rx","재시도","마지막 수신"],rows.map(d=>[
        alias("단말",d.device),trafficMbps(d.up_mbps),trafficMbps(d.down_mbps),
        d.state==="unmeasured"&&d.intervals?.length?"바이트 카운터 미확인":activity[d.state]||"미측정",
        d.seconds?number(d.seconds,"초"):"—",bytes(d.up),bytes(d.down),
        number(d.tx_phy_mbps,"")+" / "+number(d.rx_phy_mbps," Mbps"),
        number((d.intervals||[]).filter(v=>v.tx_retries!=null).length?
          d.intervals.reduce((n,v)=>n+(v.tx_retries||0),0):null,""),d.last_seen_at==null?"현재 목록 외":kst(d.last_seen_at)]));
      traffic.append(el("h5","단말별 평균 트래픽"),
        el("p",kst(t.start)+" ~ "+kst(t.end)+" · 유효 구간 평균"+(t.partial?" · 불완전 구간 포함":"")+
          " · 단말 송신 = AP 수신 · 단말 수신 = AP 송신"));
      if(direction[t.direction_basis])traffic.append(el("p",direction[t.direction_basis]));
      if(t.issues?.counter_reset)traffic.append(el("p","바이트 카운터가 감소해 해당 구간을 제외했습니다."));
      if(t.issues?.context_changed||t.issues?.gap)traffic.append(el("p","연결이 바뀌거나 표본이 누락된 구간은 제외했습니다."));
      if(t.issues?.bytes_unavailable)traffic.append(el("p","송수신 바이트 카운터가 모두 있어야 Mbps를 계산합니다. 패킷 수와 PHY 링크 속도는 사용하지 않습니다."));
      if(devices.size){
        const list=paged("clients",[...devices.values()],deviceTable);
        list.id="ap-client-rates";
        traffic.append(list);
      }else traffic.append(el("p","선택한 구간과 Radio에 단말 표본이 없습니다."));
      traffic.append(el("h5","동일 구간 AP 송·수신"));
      if(interval&&interval.direction_basis!==t.direction_basis&&direction[interval.direction_basis]){
        traffic.append(el("p",direction[interval.direction_basis]));
      }
      if(interval){
        traffic.append(el("p",kst(interval.start)+" ~ "+kst(interval.at)+" · AP 송신 "+trafficMbps(interval.down)+
          " · AP 수신 "+trafficMbps(interval.up)+" · 확인 "+interval.measured+"/"+interval.visible+"대"));
        const bandByRadio=new Map((detail.radios||[]).map(r=>[r.id,r.band]));
        const bands=new Map();
        for(const r of interval.ranks){
          const band=bandByRadio.get(r.radio)||"대역 미확인";
          const sum=bands.get(band)||{down:0,up:0,count:0};
          sum.down+=r.down;sum.up+=r.up;sum.count++;bands.set(band,sum);
        }
        if(bands.size)traffic.append(table(["대역 소계","AP 송신","AP 수신","단말"],
          [...bands].map(([name,r])=>[name,trafficMbps(r.down),trafficMbps(r.up),r.count])));
        const selectedRanks=radio.value?interval.ranks.filter(r=>r.radio===radio.value):interval.ranks;
        if(selectedRanks.length)traffic.append(paged("interval",selectedRanks,rows=>
          table(["동일 구간 단말","단말 송신","단말 수신","합계"],rows.map(d=>[
            alias("단말",d.device),trafficMbps(d.up),trafficMbps(d.down),trafficMbps(d.down+d.up)
          ]))));
        else traffic.append(el("p","선택한 Radio에는 이 구간의 유효 단말 측정값이 없습니다."));
      }else traffic.append(el("p","송수신량을 계산하려면 비교 가능한 두 표본이 필요합니다. 미측정은 —로 표시합니다."));
      traffic.append(el("h5","사용자 순위 · 연결 단말"),el("p","측정 구간 "+t.covered_seconds+"초 · 총 "+bytes(t.total_bytes)));
      for(const u of (t.ranked||[]).slice(0,50)){
        const item=el("details");
        item.dataset.apEvidenceKey=u.account;item.open=openKeys.has(u.account);
        item.append(el("summary",u.rank+"위 "+alias("사용자",u.account)+" · "+bytes(u.total_bytes)+" · "+
          number(u.share_pct,"%")+" · "+u.devices.length+"대"),
          paged("account-"+u.account,u.devices.map(key=>devices.get(key)).filter(Boolean),deviceTable));
        traffic.append(item);
      }
      if((t.ranked||[]).length>50)traffic.append(el("p","상위 50개 계정 표시 · 전체 비중은 측정 전체 기준"));
      if(t.other_bytes)traffic.append(el("p","개인 순위 외: 공용 "+bytes(t.other_bytes.shared)+
        " · 머신 "+bytes(t.other_bytes.machine)+" · 미확인 "+bytes(t.other_bytes.unknown)));
    }
    rf.append(el("h5","라디오별 외부 AP 후보"),
      el("p","주파수 중첩은 후보 근거입니다. 개별 BSSID의 점유율이나 장애 원인을 뜻하지 않습니다."));
    if(!r){
      rf.append(el("p","조회 대기 또는 판단 자료 부족"));
    }else{
      rf.append(el("p",r.status==="observed"?"해당 시점에 관측된 중첩 후보 "+r.candidate_count+"개":"판단 자료 부족"),
        el("p","RF 관측 "+kst(r.observed_at)+" · 스캔 "+kst(r.scan_at)+" · 채널 "+r.channel?.primary+
          " · 사용률 "+number(r.utilization,"%")+" · 간섭률 "+number(r.interference,"%")+
          " · 관리 WLC "+r.inventory_coverage.join("/")+"대 대조"));
      if(r.rows.length){
        const count=(d,k)=>r.regime_samples[k]?d.regime_detections[k]+"/"+r.regime_samples[k]:"—";
        const rows=[...r.rows].sort((a,b)=>Number(b.status==="candidate")-Number(a.status==="candidate") ||
          (b.detections||0)-(a.detections||0)||(b.snr_db??-999)-(a.snr_db??-999));
        rf.append(table(["관측 BSSID 가명","채널 / 폭","SNR","판정","관측 시각","혼잡 검출/표본","평시 검출/표본"],
          rows.slice(0,100).map(n=>[alias("후보",n.key),(n.channel??"—")+" / "+number(n.width," MHz"),
            number(n.snr_db," dB"),candidate[n.status]||"판단 자료 부족",kst(n.last_seen_at),count(n,"busy"),count(n,"normal")])));
        if(rows.length>100)rf.append(el("p","첫 100개 결과 표시"));
      }
    }
    out.replaceChildren(traffic,rf);
  }
  function schedule(){
    clearTimeout(pollTimer);
    if(current()&&!doingAction&&busyResponses<=retryDelays.length&&((enabled&&generation!==null)||busyResponses>0)){
      pollTimer=setTimeout(()=>{
        if(!current())return;
        if(document.hidden || out.contains(document.activeElement)){schedule();return;}
        read(true);
      },busyResponses?retryDelays[busyResponses-1]:10000);
    }
  }
  async function read(background=false){
    clearTimeout(pollTimer);
    const ticket=++version;
    if(!background){out.replaceChildren();state.textContent="상세 수집 상태 확인 중";}
    const q=new URLSearchParams({id:apToken,window:win.value});
    if(radio.value)q.set("radio",radio.value);
    try{
      const data=await request("/api/ap-detail-evidence?"+q);
      if(current()&&version===ticket){resetRetries();render(data);}
    }catch(error){
      if(current()&&version===ticket){
        if(error?.status===503){
          // A busy local server is not proof that the collection ended.
          // Visible results are previous data; retry only this read, never a device action.
          controls.hidden=false;
          start.disabled=stop.disabled=true;
          busyResponses++;
          const halted=busyResponses>retryDelays.length;
          if(halted)reload.textContent="다시 시도";
          state.textContent="상세 조회 일시 지연"+(out.hasChildNodes()?" · 이전 측정값 표시 중":"")+
            (halted?" · 자동 재시도 중지 (다시 시도 버튼)":" · 자동 재시도");
          return;
        }
        resetRetries();
        generation=null;
        controls.hidden=!enabled;
        out.replaceChildren();
        start.disabled=stop.disabled=true;
        state.textContent="상세 수집 상태를 확인할 수 없습니다. WLC 연결과 최근 AP 관측을 확인하세요.";
      }
    }finally{if(version===ticket)schedule();}
  }
  async function change(kind){
    if(!enabled||!current()||doingAction)return;
    clearTimeout(pollTimer);
    doingAction=true;
    version++;
    start.disabled=stop.disabled=true;
    const fields=new URLSearchParams({id:apToken});
    if(kind==="cancel")fields.set("generation",String(generation));
    try{
      const r=await hostFetch("/api/ap-detail-evidence/"+kind,{method:"POST",body:fields});
      if(!current())return;
      if(!r.ok)throw Error("action denied");
      doingAction=false;
      await read();
    }catch{
      if(current()){
        out.replaceChildren();
        state.textContent="요청을 완료하지 못했습니다. 상태를 다시 조회하세요.";
      }
    }finally{doingAction=false;}
  }
  start.addEventListener("click",()=>change("designate"));
  stop.addEventListener("click",()=>change("cancel"));
  for(const node of [win,radio])node.addEventListener("change",()=>{pages.clear();resetRetries();read();});
  reload.addEventListener("click",()=>{resetRetries();read(true);});
  // Opening this panel reads local state. Only a star or explicit designation schedules a device read.
  queueMicrotask(()=>{if(current())read();});
  return root;
}

function openOperatorCochannel(reference){
  if(expired||detailRoute||!reference?.area)return;
  syncControllerScope(reference.controller);
  Object.assign(obsHubState,{tab:"ap",apSubView:"physical",page:1,q:"",band:reference.band,
    freshness:"",risk_status:"",quickRadio:"",radioSort:"utilization",
    areaGrouped:true,areaId:reference.area,areaCollapsed:false,areaChannel:reference.channel,areaChannelAt:reference.observed_at});
  obsHubState.tabQueries.ap="";
  clearDetail();
  if(view==="observations")renderObservationsHub($("content"));else navigate("observations");
}
let apComparison=[],apComparisonCollapsed=false;
function resetApComparison(){
  apComparison=[];apComparisonCollapsed=false;
  $("operator-ap-comparison")?.remove();
}
const apCompareLevels={danger:"위험",watch:"주의",normal_reference:"기준 이내(참고)",incomplete:"일부 측정",unknown:"미확인"};
function operatorApCompareLevel(level){
  return Object.hasOwn(apCompareLevels,level)?apCompareLevels[level]:apCompareLevels.unknown;
}
function comparisonContext(){
  return operatorApContextUsable()&&recentApController()!==null&&
    ["overview","observations","incidents"].includes(view);
}
function renderApComparison(){
  $("operator-ap-comparison")?.remove();
  if(!apComparison.length||!comparisonContext())return;
  const panel=el("section",null,"operator-ap-comparison");
  panel.id="operator-ap-comparison";
  panel.setAttribute("aria-label","물리 AP 비교");
  const actions=el("div",null,"obs-detail-actions");
  const clear=el("button",apComparison.length===1?"취소":"초기화");
  clear.type="button";clear.addEventListener("click",resetApComparison);
  actions.append(clear);
  if(apComparison.length===1){
    panel.append(el("p","비교 대기: "+apComparison[0].name+" · 다른 AP를 1대 더 선택하세요"),actions);
  }else if(apComparisonCollapsed){
    const show=el("button","비교 펼치기");show.type="button";
    show.addEventListener("click",()=>{apComparisonCollapsed=false;renderApComparison();$("operator-ap-comparison")?.querySelector("button")?.focus();});
    panel.append(el("p","비교 대상 2대"),show,actions);
  }else{
    const [a,b]=apComparison;
    const close=el("button","비교 닫기");close.type="button";close.addEventListener("click",resetApComparison);
    const collapse=el("button","비교 접기");collapse.type="button";
    collapse.addEventListener("click",()=>{apComparisonCollapsed=true;renderApComparison();$("operator-ap-comparison")?.querySelector("button")?.focus();});
    actions.append(close,collapse);
    const worse=unified.operatorApComparisonWorse(a,b);
    const num=(value,unit)=>value==null?"미측정":value+unit;
    const rows=[
      ["대역 / 채널",r=>r.band&&r.channel?r.band+" / "+r.channel:"미확인"],
      ["채널 사용률",r=>num(r.utilization,"%"),"utilization"],["간섭률",r=>num(r.interference,"%"),"interference"],
      ["노이즈",r=>num(r.noise," dBm"),"noise"],["대표 Radio 연결 단말",r=>num(r.clients,"대")],
      ["관측 상태",r=>operatorApCompareLevel(r.status)],["관측 시각",r=>r.at?kst(r.at)+" KST":"미확인"],
    ];
    const comparison=el("table"), head=el("thead"), body=el("tbody"), headers=el("tr");
    for(const label of ["비교 항목",a.name,b.name]){
      const cell=el("th",label);cell.scope="col";headers.append(cell);
    }
    head.append(headers);
    for(const [label,display,key] of rows){
      const row=el("tr"), header=el("th",label);header.scope="row";row.append(header);
      [a,b].forEach((r,i)=>{
        const cell=el("td"), value=el("span",display(r),worse[key]===i?"operator-ap-compare-worse":"");
        if(worse[key]===i)value.setAttribute("aria-label",display(r)+" · 더 높은 값");
        cell.append(value);row.append(cell);
      });
      body.append(row);
    }
    comparison.append(head,body);
    panel.append(el("h3","물리 AP 비교 · 대표 Radio"),actions,comparison,
      el("small","담은 시점의 관측값입니다. 같은 WLC·대역·채널·수집 시각에서 확인한 값에만 차이를 강조합니다."));
  }
  document.body.append(panel);
}
function addApComparison(snapshot){
  if(!comparisonContext()||!snapshot)return;
  const existing=apComparison.findIndex(row=>row.id===snapshot.id);
  if(existing>=0)apComparison[existing]=snapshot;
  else apComparison=[...apComparison,snapshot].slice(-2);
  apComparisonCollapsed=false;renderApComparison();
}
function operatorAreaNeighbors(rows,isCurrent){
  if(!comparisonContext()||!Array.isArray(rows)||!rows.length)return null;
  const section=el("section",null,"obs-detail-section operator-area-neighbors");
  const chips=el("div",null,"obs-detail-actions");
  for(const peer of rows.slice(0,3)){
    if(!unified.operatorApToken(peer?.id)||!unified.operatorFieldValue("ap",peer.ap_name))continue;
    const button=el("button",peer.ap_name+" · "+operatorApCompareLevel(peer.level));
    button.type="button";
    button.addEventListener("click",()=>{if(comparisonContext()&&isCurrent())openApDetail(peer.id);});
    chips.append(button);
  }
  if(!chips.hasChildNodes())return null;
  section.append(el("h4","같은 구역 이웃 AP"),chips,
    el("small","같은 WLC의 AP 이름 접두어 기준입니다. 실제 설치 위치나 간섭 원인을 의미하지 않습니다."));
  return section;
}

const drawerInteractive="a,button,input,textarea,select,label,summary,[contenteditable],[role=button],[role=tab],[tabindex]";
let markedApButton=null;
function syncPhysicalApSelection(){
  if(markedApButton){
    markedApButton.setAttribute("aria-expanded","false");
    markedApButton.closest("tr")?.classList.remove("awqm-row-selected");
    markedApButton=null;
  }
  if(expired||!selected?.physical||$("detail").hidden||!unified?.operatorApToken(selected.id))return;
  const button=$("content").querySelector('[data-physical-ap="'+selected.id+'"]');
  if(!button)return;
  button.setAttribute("aria-expanded","true");
  button.closest("tr")?.classList.add("awqm-row-selected");
  markedApButton=button;
}
function activatePhysicalApRow(button){
  const id=button.dataset.physicalAp;
  if(!unified?.operatorApToken(id)||expired)return;
  lastFocus=button;
  if(!$("detail").hidden&&selected?.physical&&selected.id===id){
    if(!drawerPointerWasEditing&&!dismissExpanded(false))closeAndFocus();
  }else void openApDetail(id);
}
async function openApDetail(apToken,trendHours=0){
  if(!apToken||expired)return;
  obsHubState.returnToAp=null;
  const ticket={kind:"ap",id:apToken,physical:true};
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  syncPhysicalApSelection();
  const out=$("detailBody");
  out.replaceChildren(el("p","물리 AP 상세 조회 중"));
  try{
    const params=new URLSearchParams({id:apToken});
    if(!detailRoute&&!boardFilters.cluster_group){params.set("area_reference","1");applyMaintenanceScope(params);}
    if(boardFilters.controller)params.set("controller",boardFilters.controller);
    const d=await request("/api/observations/ap?"+params);
    if(expired||selected!==ticket)return;
    const observed=Array.isArray(d.radios)?d.radios:[];
    const priority={danger:0,watch:1,incomplete:2,normal_reference:3};
    const rank=radio=>Object.hasOwn(priority,radio.observation_attention?.status)?
      priority[radio.observation_attention.status]:4;
    const representative=observed.filter(r=>r.display_fresh===true).sort((a,b)=>rank(a)-rank(b))[0];
    const actions=el("div",null,"obs-detail-actions");
    const reload=el("button","상세 다시 조회");
    reload.addEventListener("click",()=>openApDetail(apToken,trendHours));
    const goDiag=el("button","소속 WLC 수집 진단");
    goDiag.addEventListener("click",()=>openDiagnostics(d.controller||""));
    const goHistory=el("button","대표 Radio 이력·추세 열기");
    goHistory.disabled=!d.anchor_radio_id;
    goHistory.addEventListener("click",()=>{if(d.anchor_radio_id){obsHubState.returnToAp=apToken;openRadio(d.anchor_radio_id);}});
    const goManual=el("button","이 물리 AP 수동 조사");
    goManual.addEventListener("click",()=>openManualInvestigation({kind:"ap",id:apToken,label:d.ap_name}));
    actions.append(reload,goHistory,goManual,goDiag);
    if(unified){
      const compare=unified.operatorApComparisonSnapshot(d,representative);
      if(compare&&comparisonContext()){
        const add=el("button","비교 담기");add.type="button";
        add.addEventListener("click",()=>{if(selected===ticket&&!maintenanceActive(d.maintenance_id))addApComparison(compare);});
        add.disabled=maintenanceActive(d.maintenance_id);actions.append(add);
      }
      actions.append(operatorCopyButton(representative||{}));
      if(d.maintenance_id)actions.append(operatorMaintenanceControl(d.maintenance_id,d.ap_name));
    }
    if(d.interest_group_id&&d.anchor_radio_id){
      actions.append(interestButton("aps",{id:d.interest_group_id,anchor:d.anchor_radio_id,ap_name:d.ap_name}));
      if(unified)actions.append(operatorPinButton(d.interest_group_id,d.anchor_radio_id));
    }

    const inv=d.inventory||{};
    const invSec=el("section",null,"obs-detail-section");
    invSec.append(el("h4","1. 인벤토리 및 물리 식별"),table(["항목","관측값"],[
      ["AP 이름",operatorCopyField("ap",d.ap_name,()=>selected===ticket,
        d.ap_name+(d.observed_names?.length>1?" (이명: "+d.observed_names.join(", ")+")":""))],
      ["소속 WLC",(d.controllers||[]).join(", ")||d.controller||"미확인"],
      ["물리 식별","Wired MAC·AAC 검증됨 (원시 MAC 비노출)"],
      ["모델",inv.model||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
      ["AP 그룹",inv.ap_group||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
      ["인벤토리 상태",inv.inventory_status||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
      ["활성 AP 목록",inv.active_listed||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
    ]));
    if(desktopHost&&d.anchor_radio_id){
      const form=el("form",null,"obs-hub-filters"), loc=el("input"), save=el("button","설치 위치 저장"), status=el("p");
      const label=el("label","설치 위치");label.append(loc);
      loc.maxLength=120;loc.disabled=true;save.type="submit";save.disabled=true;status.setAttribute("role","status");
      form.append(label,save,status);invSec.append(form);
      request("/api/ap-focus/location?anchor="+encodeURIComponent(d.anchor_radio_id)).then(value=>{
        if(selected!==ticket||expired)return;
        loc.value=value.location||"";loc.disabled=save.disabled=false;
      }).catch(()=>{if(selected===ticket)status.textContent="확인된 물리 AP의 설치 위치를 읽을 수 없습니다.";});
      form.onsubmit=async ev=>{
        ev.preventDefault();save.disabled=true;
        try{
          const data=await focusWrite("location",{anchor:d.anchor_radio_id,location:loc.value});
          if(selected===ticket){loc.value=data.location;status.textContent="설치 위치를 저장했습니다.";}
        }catch{if(selected===ticket)status.textContent="설치 위치를 저장하지 못했습니다.";}
        finally{save.disabled=false;}
      };
    }
    if(inv.anchors?.length){
      invSec.append(el("p","Standby / UAC 앵커 관측"),table(["관측 WLC","유형","역할","관측 시각 KST"],
        inv.anchors.map(a=>[a.source,a.kind==="standby"?"Standby AP":"UAC AP DB",(a.roles||[]).join(", ")||"미확인",kst(a.observed_at)])));
    }

    const radioSec=el("section",null,"obs-detail-section");
    radioSec.append(el("h4","2. Radio · RF 관측 ("+(d.radios?.length||0)+"개)"));
    if(d.radios?.length){
      const channelSummary=d.radios.map(r=>r.band+":"+(r.channel??"미측정")).join(", ");
      radioSec.append(el("p","대역 · 채널 분포: "+channelSummary));
      radioSec.append(table(["대역","채널","사용률 %","간섭률 %","NF dBm","관측 상태","기준선 참고","품질 검증 / 점수","관측 시각 KST","Radio 상세 · 이력"],
        d.radios.map(r=>{
          const cell=el("div",null,"obs-detail-actions");
          const btn=el("button","Radio 상세·이력");
          btn.addEventListener("click",()=>{obsHubState.returnToAp=apToken;openRadio(r.id);});
          cell.append(btn);
          if(r.incident_id){
            const incBtn=el("button","위험 이력");
            incBtn.addEventListener("click",()=>openIncident(r.incident_id));
            cell.append(incBtn);
          }
          const obsText=unified?.radioObservationText?unified.radioObservationText(r):(r.freshness==="observed"?"최근 관측":"오래됨");
          const attText=unified?.radioAttestationText?unified.radioAttestationText(r):"현장 미검증";
          const refText=r.observation_attention?(unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status):"미확인";
          return [r.band,r.channel??"미측정",r.utilization??"미측정",r.interference??"미측정",r.noise??"미측정",
            obsText,refText,attText+(r.quality_score!=null?" ("+r.quality_score+")":""),kst(r.observed_at),cell];
        })));
      const neighborHost=el("div");
      if(d.radios.length>1){
        const pickWrap=el("label","RF Neighbor 대상 Radio ");
        const pick=el("select");
        for(const r of d.radios){
          pick.append(new Option(r.band+" · 채널 "+(r.channel??"미측정")+" ("+r.controller+")",r.id));
        }
        const renderNeighbor=()=>{
          const chosen=d.radios.find(r=>r.id===pick.value)||d.radios[0];
          neighborHost.replaceChildren(neighborPanel(chosen));
        };
        pick.addEventListener("change",renderNeighbor);
        pickWrap.append(pick);
        radioSec.append(pickWrap,neighborHost);
        renderNeighbor();
      }else{
        neighborHost.append(neighborPanel(d.radios[0]));
        radioSec.append(neighborHost);
      }
    }else{
      radioSec.append(el("p","연결된 Radio 관측이 없습니다."));
    }

    const ssidSec=el("section",null,"obs-detail-section");
    ssidSec.append(el("h4","3. SSID / BSSID"));
    if(d.ssids?.available && d.ssids.rows?.length){
      ssidSec.append(table(["SSID","BSSID","대역","채널","BSS 연결 수","연관 단말","관측 시각"],
        d.ssids.rows.map(b=>[b.ssid===""?"(빈 SSID)":b.ssid,
          desktopHost&&d.source==="desktop"?operatorCopyField("bssid",b.bssid,()=>selected===ticket):b.bssid,
          b.band||"미확인",b.channel??"미확인",
          b.bss_clients==null?"미측정":String(b.bss_clients),b.assoc_clients==null?"미측정":String(b.assoc_clients),b.bss_at||"—"])));
    }else{
      ssidSec.append(el("p",unified?.radioReasonLabel?unified.radioReasonLabel(d.ssids?.reason):d.ssids?.reason||"표시할 SSID/BSSID 자료가 없습니다."));
    }

    const clSec=el("section",null,"obs-detail-section");
    clSec.append(el("h4","4. 연결 단말"));
    const genCl=d.clients?.general_association||{};
    clSec.append(el("p","일반 Association 집계: "+(genCl.assoc_clients_sum==null?"미측정":genCl.assoc_clients_sum+"건")+
      " · BSS 연결 수 합계: "+(genCl.bss_clients_sum==null?"미측정":genCl.bss_clients_sum+"건")+" ("+(genCl.note||"")+")"));
    const attCl=d.clients?.attested_detail||{};
    if(attCl.rows?.length){
      clSec.append(el("p","임시 단말 상세 ("+attCl.rows.length+"건 · Airtime 미수집 · DB 미저장)"),
        table(["임시 단말 ID","대역","Health %","ACK SNR dB","PHY Mbps","부분 점수","재시도 %","관측 시각 KST"],
          attCl.rows.map(c=>[clientButton(c),c.band,c.health??"미확인",c.snr??"미확인",c.last_phy_rate??"미확인",
            clientScore(c),c.station_retry==null?"미확인":c.station_retry.toFixed(1),kst(c.observed_at)])));
    }else{
      clSec.append(el("p",attCl.enabled?"이 AP에 해당하는 최근 단말 상세 관측이 없습니다. 수집 조건이 맞으면 자동으로 조회합니다.":
        "단말 상세 수집 비활성"));
    }

    const histSec=el("section",null,"obs-detail-section");
    histSec.append(el("h4","5. 이력 및 장애 연결"),
      el("p","위 Radio 표의 ‘Radio 상세·이력’에서 원본(7일)·5분(30일)·1시간(365일) 차트, CSV/HTML, RF Neighbor, 수동 정밀 예약을 바로 조회할 수 있습니다."));
    const incIds=d.history?.incident_ids||[];
    if(incIds.length){
      const incBar=el("div",null,"obs-detail-actions");
      for(const iid of incIds){
        const b=el("button","연결 장애 상세 · "+iid.slice(0,12));
        b.addEventListener("click",()=>openIncident(iid));
        incBar.append(b);
      }
      histSec.append(incBar);
    }else{
      histSec.append(el("p","현재 이 물리 AP에 연결된 장애 이력이 없습니다."));
    }

    out.replaceChildren(
      el("h3",d.ap_name+" · 물리 AP 상세"),
      el("p","이 화면을 열면 저장된 관측만 표시됩니다. AP의 실제 가동 상태와 서비스 장애 여부는 현장에서 확인하세요."),
      actions, invSec, radioSec, ssidSec, clSec, histSec
    );
    if(d.anchor_radio_id){
      const hang = el("details",null,"obs-detail-section");
      hang.append(el("summary","AP 행 근거와 현장 신고"));
      hang.addEventListener("toggle",()=>{
        if(hang.open && !hang.dataset.loaded && selected===ticket){
          hang.dataset.loaded="true";hangPanel.list(hang,{anchor:d.anchor_radio_id});
        }
      });
      out.append(hang);
    }
    if(unified){
      rememberOperatorAp(d);
      const areaNeighbors=operatorAreaNeighbors(d.area_neighbors,()=>selected===ticket);
      if(areaNeighbors)out.append(areaNeighbors);
      const scope=representative?("대표 Radio "+(representative.band||"대역 미확인")+" · "):"";
      const brief=el("p",scope+unified.operatorRadioBrief(representative),"operator-rf-brief");
      out.firstElementChild.after(brief);
      const ref=d.cochannel_reference;
      if(ref&&typeof ref.area==="string"&&ref.count>=2&&!maintenanceActive(d.maintenance_id)){
        const note=el("div",null,"operator-cochannel");
        const compare=el("button",ref.label+" 이름 기준 · "+ref.band+" ch"+ref.channel+" AP "+ref.count+"대 비교");
        compare.type="button";
        compare.addEventListener("click",()=>{if(selected===ticket)openOperatorCochannel(ref);});
        note.append(compare,el("small","해당 AP 포함 · 같은 WLC의 같은 수집 주기에서 확인한 채널입니다. 실제 위치·간섭 원인은 미확정입니다."));
        brief.after(note);
      }
      if(representative)(brief.nextSibling?.classList?.contains("operator-cochannel")?brief.nextSibling:brief)
        .after(operatorMiniTrend(representative,{valid:()=>selected===ticket,initialHours:trendHours}));
      if(d.identity_verified&&unified.operatorApToken(d.maintenance_id)){
        const editor=operatorApNoteEditor(d.maintenance_id,()=>selected===ticket);
        if(editor)out.firstElementChild.after(editor);
      }
    }
    if(desktopHost)histSec.before(apTrafficEvidencePanel(d,apToken,()=>!expired&&selected===ticket));
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","물리 AP 상세 정보를 찾을 수 없습니다. 목록에서 다시 선택하세요."));
  }
}

function openDiagnostics(controllerFilter=""){
  if(expired)return;
  diagStatusFilter="all";
  syncControllerScope(controllerFilter);
  if(view!=="diagnostics")navigate("diagnostics");else renderDiagnostics(diagScope,false);
}
let diagGroup="", diagRequestSeq=0, diagCache=null, diagStatusFilter="all";
function diagnosticStatus(row){
  const connection=row.ssh_connection||{}, radio=row.radio||{};
  if(connection.status==="auth_blocked")return {level:"check",text:connection.label||"인증 확인 필요"};
  if(["waiting","connecting","paused"].includes(connection.status))
    return {level:"waiting",text:connection.label||"수집 대기"};
  if(connection.status==="connected"&&radio.observation_status==="observed"&&
     !row.desktop_slot_state?.stale&&!row.recent_error)return {level:"ok",text:"예정 항목 수집·게시 확인"};
  return {level:"check",text:unified?.radioObsLabels?.[radio.observation_status]||
    connection.label||"최근 수집 상태 미확인"};
}
async function renderDiagnostics(controllerFilter="", useCache=false, background=false){
  if(expired)return;
  const reqSeq=++diagRequestSeq;
  const out=$("content");
  const failed=()=>{
    if(expired||reqSeq!==diagRequestSeq||view!=="diagnostics")return;
    const message="공통 수집 진단 정보를 조회할 수 없습니다.";
    if(background&&out.hasChildNodes())notice(message);
    else out.replaceChildren(el("p",message));
  };
  let d=null;
  if(useCache&&diagCache&&diagCache.controllerFilter===controllerFilter){
    d=diagCache.data;
  }else{
    if(!background||!out.hasChildNodes())out.replaceChildren(el("p","공통 수집 진단 조회 중"));
    try{
      const params=new URLSearchParams();
      if(controllerFilter)params.set("controller",controllerFilter);
      d=await request("/api/observations/diagnostics"+(params.toString()?"?"+params:""));
      if(expired||reqSeq!==diagRequestSeq||view!=="diagnostics")return;
      // A user may start interacting after the automatic request was sent.
      if(background&&diagnosticsInteracting(out))return;
      diagCache={controllerFilter,data:d};
    }catch(e){
      failed();
      return;
    }
  }
  try{
    const pub=d.publication||{};
    const headerNote="게시 상태: "+(pub.status==="ok"?"정상":(unified?.radioObsLabels?.[pub.status]||pub.status||"미확인"))+
      " · 마지막 게시 "+kst(d.published_at)+" · 추가 SSH 실행 없음";
    const original=d.controllers||[];
    const groups=new Map(original.filter(c=>c.display_cluster).map(c=>[c.display_cluster.id,c.display_cluster.name]));
    if(!controllerFilter && diagGroup && !groups.has(diagGroup))diagGroup="";
    const rows=(controllerFilter||!diagGroup)?original:original.filter(c=>c.display_cluster?.id===diagGroup);
    const stateRows=rows.map(c=>({c,...diagnosticStatus(c)}));
    stateRows.sort((a,b)=>({check:0,waiting:1,ok:2}[a.level]-{check:0,waiting:1,ok:2}[b.level])||
      a.c.controller.localeCompare(b.c.controller,"ko"));
    const controls=el("div",null,"diag-drawer-controls");
    if(!controllerFilter&&groups.size){
      const lbl=el("label","클러스터 ");
      const select=el("select");select.setAttribute("aria-label","수집 진단 클러스터");
      select.append(new Option("전체 등록 클러스터",""));
      for(const [id,name] of groups)select.append(new Option(name,id));
      select.value=diagGroup;select.onchange=()=>{diagGroup=select.value;renderDiagnostics("",true);};
      lbl.append(select);controls.append(lbl);
    }
    const wlcLabel=el("label","진단 대상 WLC ");
    const wlcPick=el("select");
    wlcPick.id="diag-wlc-filter";
    wlcPick.append(new Option("전체 등록 WLC",""));
    const wlcIds=Array.from(new Set([
      ...registeredWlcCatalog.map(item=>item.id),
      ...original.map(c=>c.controller),
      ...(controllerFilter?[controllerFilter]:[]),
    ].filter(Boolean)));
    for(const cid of wlcIds)wlcPick.append(new Option(cid,cid));
    wlcPick.value=controllerFilter||"";
    wlcPick.addEventListener("change",()=>openDiagnostics(wlcPick.value));
    wlcLabel.append(wlcPick);
    const refreshDiag=el("button","진단 새로 고침");
    refreshDiag.type="button";
    refreshDiag.addEventListener("click",()=>refresh(true));
    controls.append(wlcLabel,refreshDiag);

    const okCount=stateRows.filter(r=>r.level==="ok").length;
    const waiting=stateRows.filter(r=>r.level==="waiting").length;
    const check=stateRows.length-okCount-waiting;
    const counters=el("div",null,"panel-tools");
    counters.setAttribute("role","status");
    for(const [key,label] of [
      ["all","전체 "+stateRows.length+"대"],
      ["ok","정상 "+okCount+"대"],
      ["check","확인 필요 "+check+"대"],
      ["waiting","대기 "+waiting+"대"]
    ]){
      const chip=el("button",label);
      chip.type="button";
      chip.setAttribute("aria-pressed",String(diagStatusFilter===key));
      chip.onclick=()=>{diagStatusFilter=key;renderDiagnostics(controllerFilter,true);};
      counters.append(chip);
    }
    const visibleRows=diagStatusFilter==="all"?stateRows:stateRows.filter(r=>r.level===diagStatusFilter);
    const fmtReason=code=>unified?.radioReasonLabel?unified.radioReasonLabel(code):(code||"");
    const summaryTable=visibleRows.length?table(["장비명","수집 상태","SSH 연결","Radio / 단말 상태","마지막 성공","다음 예정"],[],false):el("p",stateRows.length?"선택한 상태에 해당하는 WLC가 없습니다.":"진단 대상 등록 WLC가 없습니다.");
    const body=summaryTable.querySelector?.("tbody");
    if(body)for(const {c,level,text} of visibleRows){
      const tr=el("tr"), name=el("td"), statusCell=el("td");
      const open=el("button",c.hostname?c.hostname+" ("+c.controller+")":c.controller);
      open.type="button";open.dataset.focusKey="diag-slot-"+c.controller;
      open.onclick=()=>openDiagnostics(c.controller);
      name.append(open);
      const levelLabel=level==="ok"?"정상":level==="waiting"?"수집 대기":"확인 필요";
      statusCell.append(el("strong",levelLabel));
      const radioReason=c.radio?.reason&&c.radio.reason!=="ok"?fmtReason(c.radio.reason):"";
      const errText=c.recent_error?collectionCodeLabel(c.recent_error):radioReason;
      if(level!=="ok"&&errText){
        statusCell.append(" · ",el("small",errText));
        statusCell.title=errText;
      }else if(text&&text!==levelLabel){
        statusCell.append(" · ",el("small",text));
      }
      const rStatus=unified?.radioObsLabels?.[c.radio?.observation_status]||c.radio?.observation_status||"미확인";
      const aStatus=unified?.radioObsLabels?.[c.association?.status]||c.association?.status||"미확인";
      tr.append(
        name,
        statusCell,
        el("td",c.ssh_connection?.label||"미확인"),
        el("td","Radio: "+rStatus+" / 단말: "+aStatus),
        el("td",kst(c.last_success_at)),
        el("td",kst(c.next_due_at))
      );
      body.append(tr);
    }
    const detailActions=[];
    if(controllerFilter&&rows.length){
      const c=rows[0], group=c.display_cluster?.name;
      detailActions.push(el("p",(group?group+" · ":"")+"마지막 확인된 수집 "+kst(c.last_success_at)+
        " · 연결 "+(c.ssh_connection?.label||"미확인")+" · 다음 예정 "+kst(c.next_due_at)));
      if(desktopHost&&window.awqmSelectWlcAccount){
        const account=el("button","장비 계정 설정");account.type="button";
        account.onclick=()=>{selectSettings("account");window.awqmSelectWlcAccount(c.controller);};
        detailActions.push(account);
      }
      if(desktopHost&&window.awqmDiagnosticsHelpers?.retryCollection){
        const retry=el("button","다시 수집"), status=el("p",null);
        status.setAttribute("role","status");
        retry.type="button";retry.onclick=async()=>{
          retry.disabled=true;
          try{
            const result=await window.awqmDiagnosticsHelpers.retryCollection(c.controller);
            if(expired||!status.isConnected)return;
            status.textContent=({
              requested:"이 WLC의 재수집을 요청했습니다. 수집 완료 뒤 새로 고침으로 결과를 확인하세요.",
              collecting:"이미 이 WLC를 수집 중입니다.",
              scheduled:"최근 재수집을 요청했습니다. 다음 정기 수집을 기다립니다.",
              existing_retry:"기존 연결·재접속이 진행 중입니다."
            })[result.status]||"재수집 요청을 확인했습니다.";
          }catch(e){if(!expired&&status.isConnected)status.textContent=e.message;}
          finally{retry.disabled=false;}
        };
        detailActions.push(retry,status);
      }
    }
    const children=[
      el("h3","공통 수집 진단"+(controllerFilter?" · "+controllerFilter:"")),
      el("p",headerNote),
      el("p","화면 표시·수집·파싱 지연은 실제 장비 또는 무선 장애 판정이 아닙니다."),
      controls, counters,
      summaryTable, ...detailActions,
    ];
    if(d.raw_capture_supported && desktopHost){
      const helpers=window.awqmDiagnosticsHelpers;
      const liveSlots=helpers?.getSnapshot?.()?.slots||[];
      const liveById=new Map(liveSlots.map(s=>[s.id,s]));
      const capSec=el("section",null,"obs-detail-section");
      capSec.id="diag-command-section";
      capSec.append(
        el("h4","명령별 수집 상세"),
        unified.operatorHelp("원문 열람 안내","‘수집 원문 보기’를 눌렀을 때만 권한을 확인합니다. 이미 받은 원문을 보여주며 장비 명령을 다시 실행하지 않습니다.")
      );
      const wrap=el("div",null,"table-wrap"), tbl=el("table"), thead=el("thead"), htr=el("tr");
      for(const title of ["WLC","항목 / 명령","상태 · 파싱 이유","마지막 시도","마지막 성공","최근 캡처","다음 예정","구조 진단 / 원문"])htr.append(el("th",title));
      thead.append(htr);tbl.append(thead);
      const tbody=el("tbody");
      tbody.id="diag-source-results";
      function otherCapture(src){
        const cap=src.capture;
        if(!cap?.snapshot_id||!cap.run_id||!Number.isSafeInteger(cap.captured_at))return null;
        if(cap.relation==="same_attempt"&&cap.run_id===(src.source_run_id||src.run_id))return null;
        // A capture can be published before the corresponding monitor frame. Order is unknown here.
        const prior=["cpu_protection","budget_deferred","not_run"].includes(src.status)||
          ["collecting","capacity_limited","unattributable"].includes(cap.availability);
        return {...cap,relation:prior?"previous_attempt":"different_attempt"};
      }
      function captureText(src){
        const other=otherCapture(src);
        if(other?.relation==="different_attempt")return kst(other.captured_at)+" · 다른 회차";
        return helpers?.captureSummaryText?helpers.captureSummaryText(src):(src.capture?.captured_at?kst(src.capture.captured_at):"—");
      }
      function rawAction(cell,owner,src){
        const cap=src.capture,other=otherCapture(src);
        const button=el("button","수집 원문 보기");
        button.type="button";button.className="raw-open diag-raw-open";
        button.disabled=Boolean(other)||!(cap?.snapshot_id&&cap.run_id&&Number.isSafeInteger(cap.captured_at));
        button.onclick=()=>{
          if(!window.localCapture?.openDiagnosticCapture(owner,src.command,src)){
            notice("장비 또는 계정 범위가 변경되었습니다. 수집 진단을 다시 조회하세요.");
          }
        };
        cell.append(button);
        if(other){
          const alternative=el("button",other.relation==="previous_attempt"?"이전 시도 원문 보기":"다른 회차 원문 보기");
          alternative.type="button";
          alternative.onclick=()=>{
            if(!window.localCapture?.openRecentCapture({...other,owner,command:src.command,label:src.label})){
              notice("장비 또는 계정 범위가 변경되었습니다. 수집 진단을 다시 조회하세요.");
            }
          };
          cell.append(el("span"," · 해당 시도 원문 없음 "),alternative);
        }else if(button.disabled){
          const reason={revoked:"폐기됨",evicted:"보관 한도",capacity_limited:"용량 한도",collecting:"수집 중",
            unattributable:"귀속 불명확"}[cap?.availability]||
            ({permission_denied:"조회 권한 부족",unsupported:"명령 미지원"}[src.status]||"미보관");
          cell.append(el("span"," · "+reason));
        }
      }
      let rowCount=0;
      for(const c of rows){
        const liveSlot=liveById.get(c.controller)||null;
        const slotCtx=liveSlot||{id:c.controller,running:Boolean(c.desktop_slot_state?.running),stale:Boolean(c.desktop_slot_state?.stale),current_command:c.desktop_slot_state?.current_command||null,retry_at:null};
        const sources=(liveSlot?.sources?.length?liveSlot.sources:c.desktop_sources)||[];
        for(const src of sources){
          rowCount++;
          const tr=el("tr");
          tr.dataset.slot=c.controller;
          tr.dataset.command=src.command||"";
          const stateText=helpers?.sourceStateText?helpers.sourceStateText(slotCtx,src):(src.status||"미확인");
          const capText=captureText(src);
          const nextDue=slotCtx.running&&!slotCtx.retry_at?src.next_due_at:null;
          tr.append(
            el("td",c.controller+(c.hostname?" ("+c.hostname+")":"")),
            el("td",(src.label||src.command)+(src.command?" · "+src.command:"")),
            el("td",stateText),
            el("td",kst(src.last_attempt_at)),
            el("td",kst(src.last_success_at)),
            el("td",capText),
            el("td",kst(nextDue)),
          );
          const diagCell=helpers?.diagnosticsCell?helpers.diagnosticsCell(c.controller,src):el("td","—");
          rawAction(diagCell,c.controller,src);
          tr.append(diagCell);
          tbody.append(tr);
        }
        const pair=c.cluster_load?.ap||c.cluster_load?.client;
        const clusterCaptures=new Map((c.cluster_sources||[]).map(src=>[src.command,src]));
        const membership={
          command:"show lc-cluster group-membership",status:pair?.membership_status,
          reason:pair?.membership_status==="success"?"ok":pair?.membership_status,
          attempt_at:pair?.membership_attempt_at??pair?.membership_observed_at,
          last_success_at:pair?.membership_last_success_at??pair?.membership_observed_at,
          next_due_at:pair?.membership_next_due_at,source_run_id:pair?.membership_run_id
        };
        for(const [lbl,command,published] of [
          ["클러스터 멤버십",membership.command,pair?membership:null],
          ["클러스터 AP 부하","show lc-cluster load distribution ap",c.cluster_load?.ap],
          ["클러스터 단말 부하","show lc-cluster load distribution client",c.cluster_load?.client]
        ]){
          const recent=clusterCaptures.get(command);
          if(!published&&!recent)continue;
          const entry=published||recent;
          rowCount++;
          const tr=el("tr");
          tr.dataset.slot=c.controller;
          tr.dataset.command=entry.command;
          const cap=entry.capture||recent?.capture;
          const bound={...entry,label:lbl,capture:cap};
          const fmtReason=code=>unified?.radioReasonLabel?unified.radioReasonLabel(code):(code||"—");
          tr.append(
            el("td",c.controller+(c.hostname?" ("+c.hostname+")":"")),
            el("td",lbl+" · "+entry.command),
            el("td",collectionCodeLabel(entry.status)+(entry.reason&&entry.reason!==entry.status?" · "+fmtReason(entry.reason):"")),
            el("td",kst(entry.attempt_at)),
            el("td",kst(entry.last_success_at)),
            el("td",captureText(bound)),
            el("td",kst(entry.next_due_at)),
          );
          const cell=el("td");
          rawAction(cell,c.controller,bound);
          tr.append(cell);
          tbody.append(tr);
        }
      }
      if(rowCount){
        tbl.append(tbody);wrap.append(tbl);capSec.append(wrap);dom.configureTable(tbl,"diagnostic-captures");
      }else{
        capSec.append(el("p","보관 중인 로컬 명령별 진단·캡처 원문이 아직 없습니다."));
      }
      if(controllerFilter)children.push(capSec);
      else{
        const advanced=el("details");
        advanced.id="diag-all-commands";
        advanced.append(el("summary","명령별 근거 전체 보기"),capSec);
        children.push(advanced);
      }
    }else{
      const helpText="서비스 화면은 수집 원문을 보관하거나 표시하지 않습니다. 저장된 진단 요약만 볼 수 있습니다.";
      children.push(unified?.operatorHelp?.("서비스 화면의 수집 원문 안내",helpText)||el("p",helpText));
    }
    out.replaceChildren(...children);
  }catch(e){
    failed();
  }
}

function renderObsPager(total,curPage,pageSize,onPage){
  const pages=Math.max(1,Math.ceil(total/pageSize));
  const bar=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
  prev.disabled=curPage<=1;next.disabled=curPage>=pages;
  prev.addEventListener("click",()=>onPage(curPage-1));
  next.addEventListener("click",()=>onPage(curPage+1));
  bar.append(prev,el("span",curPage+" / "+pages+" · "+total+"건"),next);
  return bar;
}

function observationKey(){
  if(obsHubState.tab==="rf-cluster")return "rf-cluster";
  return obsHubState.tab==="ap"&&obsHubState.apSubView!=="physical"?obsHubState.apSubView:obsHubState.tab;
}
function observationScope(){
  const s=obsHubState;
  return JSON.stringify([s.controller,s.band,s.freshness,s.risk_status,s.ssidKind,s.ssidValue,s.rfGroup,s.radioSort,s.quickRadio,
    s.areaGrouped,s.areaId,s.areaChannel]);
}
function clearObservationContext(){
  clearTimeout(obsHubState.debounceTimer);
  clearTimeout(obsHubState.clientTimer);
  obsHubState.serial++;
  Object.assign(obsHubState,{debounceTimer:null,clientTimer:null,lastWlcRows:[],returnToAp:null,
    q:"",tabQueries:{},pages:{},page:1,controller:"",band:"",freshness:"",risk_status:"",
    areaGrouped:false,areaId:"",areaCollapsed:false,areaChannel:null,
    ssidKind:"all",ssidValue:"",ssidOptions:[],wlcOptions:[],reload:null,rfGroup:"",rfGroupLabel:"",radioSort:"utilization",quickRadio:"",radioFilterDetails:false,radioBands:[]});
}

async function renderObservationsHub(parent){
  if(!operatorDisplaySupported())resetOperatorDisplay();
  else showOperatorDisplay();
  if(expired||!parent)return;
  clearTimeout(obsHubState.debounceTimer);
  obsHubState.debounceTimer=null;
  const hub=el("section",null,"obs-hub");
  hub.id="obs-hub";
  const top=el("div",null,"obs-hub-top");
  top.append(el("h3","실시간 RF 관측"));
  const topTools=el("div",null,"panel-tools");
  const reloadBtn=el("button","관측 갱신");
  reloadBtn.addEventListener("click",()=>loadObsTab());
  topTools.append(reloadBtn);
  const share=operatorScreenShareButton("observations");
  if(share)topTools.append(share);
  top.append(topTools);

  const statusLine=el("p","실시간 관측 자료를 불러오는 중…","obs-hub-status");
  statusLine.setAttribute("role","status");

  const tabBar=el("div",null,"obs-tabs");
  tabBar.setAttribute("role","tablist");
  tabBar.setAttribute("aria-label","실시간 관측 대상");
  const activeKey=observationKey();
  const tabs=[["wlc","WLC"],["ap","AP"],["radios","Radio"],["rf-cluster","RF 클러스터 분석"],["ssids","SSID·BSSID"],["client","단말"]];
  for(const [key,label] of tabs){
    const b=el("button",label);
    b.type="button";b.dataset.obsTab=key;b.setAttribute("role","tab");
    // Legacy AP subview entry points select these same first-level tabs.
    if(["ap","radios","ssids"].includes(key))b.dataset.apSubview=key==="ap"?"physical":key;
    b.id="obs-tab-"+key;
    b.setAttribute("aria-controls","obs-panel");
    b.setAttribute("aria-selected",String(activeKey===key));
    b.tabIndex=activeKey===key?0:-1;
    b.addEventListener("click",()=>{
      if(activeKey===key){b.focus();return;}
      clearTimeout(obsHubState.debounceTimer);
      obsHubState.debounceTimer=null;
      const q=qInput.value.trim();
      obsHubState.tabQueries[activeKey]=q;
      obsHubState.pages??={};
      obsHubState.pages[activeKey]={page:q===obsHubState.q?obsHubState.page:1,scope:observationScope()};
      obsHubState.tab=b.dataset.apSubview?"ap":key;
      if(b.dataset.apSubview)obsHubState.apSubView=b.dataset.apSubview;
      saveViewPreference({view:"observations",tab:key});
      obsHubState.q=obsHubState.tabQueries[key]||"";
      const prior=obsHubState.pages[key];
      obsHubState.page=prior?.scope===observationScope()?prior.page:1;
      clearDetail();
      renderObservationsHub(parent);
      $("obs-tab-"+key)?.focus({preventScroll:true});
    });
    tabBar.append(b);
  }
  bindTablistKeys(tabBar);

  const filterForm=el("form",null,"obs-hub-filters");
  filterForm.hidden=activeKey==="rf-cluster";
  const qWrap=el("label","검색");
  const qInput=el("input");
  qInput.id="obs-hub-query";qInput.type="search";qInput.maxLength=128;qInput.autocomplete="off";
  qInput.value=obsHubState.q;
  if(["ap","radios"].includes(activeKey)){
    qInput.maxLength=1280;
    qInput.addEventListener("paste",event=>{
      const text=event.clipboardData?.getData("text");
      if(!text||!/[\s,]/u.test(text.trim())||/^ch\s+\d+$/i.test(text.trim()))return;
      const terms=text.trim().split(/[\s,]+/u).filter(Boolean);
      event.preventDefault();
      if(terms.length>20||terms.some(term=>term.length>128)||terms.join(",").length>1280){
        statusLine.textContent="AP 이름·MAC은 한 번에 최대 20개까지 붙여넣을 수 있습니다.";
        return;
      }
      qInput.setRangeText(terms.join(","),qInput.selectionStart,qInput.selectionEnd,"end");
      qInput.dispatchEvent(new Event("input",{bubbles:true}));
    });
  }
  qInput.placeholder={
    wlc:"WLC ID · 호스트네임",ap:"AP 이름·MAC 여러 개 붙여넣기",
    radios:desktopHost?"AP명 · 설치 위치 · WLC · 대역":"AP명 · WLC · 대역 · 채널 · Radio ID",ssids:"SSID · BSSID · AP명 · WLC",
    client:"임시 ID · AP · WLC"
  }[activeKey];
  qWrap.append(qInput);
  const wlcWrap=el("label","WLC");
  const wlcSel=el("select");wlcSel.id="obs-hub-wlc";
  wlcSel.append(new Option("전체 WLC",""));
  for(const cid of obsHubState.wlcOptions)wlcSel.append(new Option(cid,cid));
  if(obsHubState.controller&&!obsHubState.wlcOptions.includes(obsHubState.controller))wlcSel.append(new Option(obsHubState.controller,obsHubState.controller));
  wlcSel.value=obsHubState.controller;
  wlcWrap.append(wlcSel);
  filterForm.append(qWrap,wlcWrap);
  const details = ["radios","ap"].includes(activeKey) ? el("details",null,"obs-radio-filter-details") : null;
  const detailedControls=details?el("div",null,"obs-radio-filter-fields"):filterForm;
  if(details){
    details.id="obs-radio-filter-details";
    details.open=obsHubState.radioFilterDetails;
    details.addEventListener("toggle",()=>{if(details.isConnected)obsHubState.radioFilterDetails=details.open;});
    details.append(el("summary","상세 필터"),detailedControls);
  }

  let bandSel=null,freshSel=null,riskSel=null,ssidSel=null,ssidStatus=null,groupSel=null,radioSort=null;
  if(obsHubState.tab!=="wlc"){
    const bandWrap=el("label","대역");
    bandSel=el("select");bandSel.id="obs-hub-band";
    for(const [val,lbl] of [["","전체"],["2.4GHz","2.4 GHz"],["5GHz","5 GHz"],["6GHz","6 GHz"],["unknown","미확인"]])bandSel.append(new Option(lbl,val));
    bandSel.value=obsHubState.band;
    bandWrap.append(bandSel);detailedControls.append(bandWrap);
  }
  if(details){
    const sortWrap=el("label","혼잡 현황 정렬");
    radioSort=el("select");radioSort.id="obs-hub-radio-sort";
    for(const [val,lbl] of [["utilization","사용률 높은 순"],["interference","간섭률 높은 순"],
      ["clients",activeKey==="ap"?"Radio 최대 단말 많은 순":"동시 단말 많은 순"],["name","AP 이름순"]]){
      radioSort.append(new Option(lbl,val));
    }
    radioSort.value=obsHubState.radioSort||"utilization";
    sortWrap.append(radioSort);detailedControls.append(sortWrap);
    if(activeKey==="radios"){
      const groupWrap=el("label","RF 클러스터");
      groupSel=el("select");groupSel.id="obs-hub-rf-group";
      groupSel.append(new Option("전체 클러스터",""));
      if(obsHubState.rfGroup)groupSel.append(new Option(obsHubState.rfGroupLabel||"선택 그룹",obsHubState.rfGroup));
      groupSel.value=obsHubState.rfGroup||"";
      groupWrap.append(groupSel);detailedControls.append(groupWrap);
    }
  }
  if(obsHubState.tab==="ap"&&obsHubState.apSubView!=="ssids"){
    const fWrap=el("label","관측 상태");
    freshSel=el("select");freshSel.id="obs-hub-freshness";
    for(const [val,lbl] of [["","전체"],["observed","최근 관측"],["stale_or_unconfirmed","오래됨 / 확인 불가"]])freshSel.append(new Option(lbl,val));
    freshSel.value=obsHubState.freshness;fWrap.append(freshSel);
    const rWrap=el("label","정책 상태");
    riskSel=el("select");riskSel.id="obs-hub-risk";
    for(const [val,lbl] of [["","전체"],["NORMAL","정책 정상 범위"],["WATCH","주의 관측"],["DETECTED","최초 위험"],["PERSISTENT","지속 위험"],["RECOVERING","회복 관측 중"],["RESOLVED","RF 정책 정상화"],["UNKNOWN","미확인"]])riskSel.append(new Option(lbl,val));
    riskSel.value=obsHubState.risk_status;rWrap.append(riskSel);
    detailedControls.append(fWrap,rWrap);
  }
  if(obsHubState.tab==="ap"&&obsHubState.apSubView==="ssids"){
    const sWrap=el("label","SSID");
    ssidSel=el("select");ssidSel.id="obs-hub-ssid";
    ssidSel.append(new Option("전체 SSID","all:"));
    ssidStatus=el("small","","obs-ssid-status");
    ssidStatus.id="obs-hub-ssid-status";
    ssidStatus.setAttribute("role","status");
    sWrap.append(ssidSel,ssidStatus);
    filterForm.append(sWrap);
  }
  let pageOrder="", orderSource="";
  const reorder=details?el("button","순서 다시 정렬"):null;
  if(reorder){
    reorder.type="button";
    reorder.id="obs-reorder";
    reorder.disabled=true;
    reorder.onclick=()=>{pageOrder="";loadObsTab();};
    topTools.append(reorder);
  }
  if(activeKey==="ap"){
    const sizeLabel=el("label","AP 표시 개수 ");
    const select=el("select");
    select.id="obs-ap-page-size";
    for(const size of [25,50,100,200])select.append(new Option(size+"개",String(size)));
    select.value=String(uiViewPrefs.apPageSize||25);
    select.onchange=async()=>{
      const apPageSize=Number(select.value);
      obsHubState.page=1;
      void loadObsTab();
      await saveDisplay("apPageSize",apPageSize);
    };
    sizeLabel.append(select);topTools.append(sizeLabel);
  }
  const applyBtn=el("button","조회");applyBtn.type="submit";
  const clearBtn=el("button","모든 필터 해제");clearBtn.type="button";clearBtn.id="obs-hub-reset";
  function readHubControls(){
    pageOrder="";  // A new operator query starts a new ranked page.
    obsHubState.q=qInput.value.trim();
    obsHubState.tabQueries[activeKey]=obsHubState.q;
    if(obsHubState.controller!==wlcSel.value || bandSel&&obsHubState.band!==bandSel.value){
      obsHubState.areaId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
    }
    if(obsHubState.controller!==wlcSel.value)syncControllerScope(wlcSel.value);
    if(bandSel)obsHubState.band=bandSel.value;
    if(radioSort)obsHubState.radioSort=radioSort.value;
    if(groupSel){obsHubState.rfGroup=groupSel.value;obsHubState.rfGroupLabel=groupSel.selectedOptions[0]?.textContent||"";}
    if(freshSel)obsHubState.freshness=freshSel.value;
    if(riskSel)obsHubState.risk_status=riskSel.value;
    if(ssidSel){
      if(ssidSel.value.startsWith("exact:")){
        obsHubState.ssidKind="exact";
        obsHubState.ssidValue=ssidSel.value.slice(6);
      }else{
        obsHubState.ssidKind="all";
        obsHubState.ssidValue="";
      }
    }
    obsHubState.page=1;
  }
  clearBtn.addEventListener("click",()=>{
    if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
    obsHubState.q="";obsHubState.tabQueries[activeKey]="";syncControllerScope("");
    if(bandSel)obsHubState.band="";
    if(radioSort)obsHubState.radioSort=uiViewPrefs.sort||"utilization";
    if(groupSel){obsHubState.rfGroup="";obsHubState.rfGroupLabel="";}
    if(freshSel)obsHubState.freshness="";
    if(riskSel)obsHubState.risk_status="";
    if(details)obsHubState.quickRadio="";
    obsHubState.areaId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
    if(ssidSel){obsHubState.ssidKind="all";obsHubState.ssidValue="";}
    obsHubState.page=1;
    renderObservationsHub(parent);
  });
  const quickBar=details?el("div",null,"obs-radio-quick"):null;
  const bandsBar=details?el("div",null,"obs-radio-bands"):null;
  const countBar=details?el("div",null,"obs-radio-count"):null;
  if(details){
    detailedControls.prepend(wlcWrap);
    detailedControls.append(clearBtn);
    filterForm.append(applyBtn,quickBar,bandsBar,details);
    for(const [mode,label] of [["","전체"],["attention","주의/위험만"],["high_utilization","사용률 75%↑"],["clients",activeKey==="ap"?"Radio 최대 단말 많은 순":"단말 많은 순"]]){
      const btn=el("button",label);
      btn.type="button";btn.dataset.radioQuick=mode;
      btn.onclick=()=>{
        if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
        if(mode==="clients")radioSort.value=radioSort.value==="clients"?"utilization":"clients";
        else{
          obsHubState.quickRadio=mode;
          if(!mode)radioSort.value="utilization";
        }
        readHubControls();loadObsTab();
      };
      quickBar.append(btn);
    }
  } else filterForm.append(applyBtn,clearBtn);
  function updateQuickControls(){
    if(!details)return;
    for(const b of quickBar.children){
      const key=b.dataset.radioQuick;
      b.setAttribute("aria-pressed",String(key==="clients"?radioSort.value==="clients":key===obsHubState.quickRadio));
    }
    const show6=obsHubState.band==="6GHz"||obsHubState.radioBands.includes("6GHz");
    const choices=[["","전체 대역"],["5GHz","5 GHz"],["2.4GHz","2.4 GHz"],...(show6?[["6GHz","6 GHz"]]:[])];
    const key=choices.map(([value])=>value).join(",");
    if(bandsBar.dataset.bandKeys!==key){
      bandsBar.dataset.bandKeys=key;
      bandsBar.replaceChildren(...choices.map(([value,label])=>{
        const btn=el("button",label);
        btn.type="button";btn.dataset.operatorBand=value;
        btn.onclick=()=>{bandSel.value=value;bandSel.dispatchEvent(new Event("change"));};
        return btn;
      }));
    }
    for(const b of bandsBar.children)b.setAttribute("aria-pressed",String(b.dataset.operatorBand===obsHubState.band));
  }
  function showRadioCount(data){
    const summary=data.operator_summary;
    if(!countBar||!summary)return;
    const labels=[obsHubState.q?"검색어 적용":"",obsHubState.controller?"WLC 선택":"",obsHubState.band,
      activeKey==="radios"&&obsHubState.rfGroup?"클러스터 선택":"",obsHubState.freshness?"관측 상태":"",obsHubState.risk_status?"정책 상태":"",
      ({attention:"주의/위험만",high_utilization:"사용률 75%↑"})[obsHubState.quickRadio],obsHubState.radioSort==="clients"?"단말 많은 순":""].filter(Boolean);
    const matched=data.areas?.matched_total??summary.matched, current=(data.rows||[]).length;
    delete countBar.dataset.updating;
    if(data.areas){
      countBar.replaceChildren(el("span","조건 일치 "+matched+"대 · 선택 구역 "+data.total+"대 · 이 페이지 "+current+"대"));
      if(labels.length)countBar.append(el("small",labels.join(" · ")));
      return;
    }
    const units=activeKey==="ap"?"대":"개", title=activeKey==="ap"?"현재 WLC 범위의 물리 AP":"저장된 Radio";
    countBar.replaceChildren(el("span",title+" "+unified.measure(summary.inventory,units)+" · 조건 일치 "+
      unified.measure(matched,units)+" · 이 페이지 "+unified.measure(current,units)+" · 위험 참고 "+
      unified.measure(summary.danger,"건")+" / 주의 참고 "+unified.measure(summary.watch,"건")));
    if(labels.length){
      const reset=el("button","모든 필터 해제");
      reset.type="button";reset.onclick=()=>clearBtn.click();
      countBar.append(el("small",labels.join(" · ")),reset);
    }
  }
  filterForm.addEventListener("submit",e=>{
    e.preventDefault();
    if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
    readHubControls();
    loadObsTab();
  });
  qInput.addEventListener("input",()=>{
    // Keep the draft before a header scope change can rebuild this form.
    // Only the request is debounced, and the previous reply is already stale.
    obsHubState.q=qInput.value.trim();
    obsHubState.tabQueries[activeKey]=obsHubState.q;
    obsHubState.page=1;
    obsHubState.serial++;
    if(obsHubState.debounceTimer)clearTimeout(obsHubState.debounceTimer);
    obsHubState.debounceTimer=setTimeout(()=>{
      obsHubState.debounceTimer=null;
      if(expired||!hub.isConnected)return;
      readHubControls();
      loadObsTab();
    },150);
  });
  for(const sel of [wlcSel,bandSel,groupSel,radioSort,freshSel,riskSel,ssidSel].filter(Boolean)){
    sel.addEventListener("change",()=>{
      if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
      readHubControls();
      if(sel===radioSort)saveViewPreference({sort:obsHubState.radioSort});
      loadObsTab();
    });
  }

  if(activeKey==="ap"){
    const areaTools=el("div",null,"operator-ap-area-tools");
    areaTools.setAttribute("role","group");
    areaTools.setAttribute("aria-label","물리 AP 표시 방식");
    for(const [grouped,label] of [[false,"목록 보기"],[true,"구역별 묶기"]]){
      const button=el("button",label);
      button.type="button";
      button.setAttribute("aria-pressed",String(Boolean(obsHubState.areaGrouped)===grouped));
      button.onclick=()=>{
        if(Boolean(obsHubState.areaGrouped)===grouped)return;
        readHubControls();
        obsHubState.areaGrouped=grouped;obsHubState.areaId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
        saveViewPreference({areaGrouped:grouped});
        for(const control of areaTools.children)control.setAttribute("aria-pressed",String(control===button));
        loadObsTab();
      };
      areaTools.append(button);
    }
    filterForm.append(areaTools);
  }

  const body=el("div",null,"obs-hub-body");
  body.append(el("p","관측 자료를 불러오는 중…","operator-initial-wait"));
  const panel=el("div");
  panel.id="obs-panel";
  panel.setAttribute("role","tabpanel");
  panel.setAttribute("aria-labelledby","obs-tab-"+activeKey);
  panel.append(filterForm);
  if(countBar)panel.append(countBar);
  panel.append(body);
  updateQuickControls();
  hub.append(top,statusLine,tabBar,panel);
  parent.replaceChildren(hub);

  function syncWlcOptions(ids){
    const clean=Array.from(new Set((ids||[]).filter(Boolean)));
    if(!clean.length)return;
    syncGlobalWlcOptions(clean);
    const prev=obsHubState.wlcOptions.join(",");
    obsHubState.wlcOptions=clean;
    if(obsHubState.wlcOptions.join(",")!==prev){
      const curVal=wlcSel.value;
      wlcSel.replaceChildren(new Option("전체 WLC",""),...obsHubState.wlcOptions.map(id=>new Option(id,id)));
      if(curVal&&!obsHubState.wlcOptions.includes(curVal))wlcSel.append(new Option(curVal,curVal));
      wlcSel.value=curVal;
    }
  }
  function formatExactSsid(value){
    return value===""?"(빈 SSID)":"“"+value+"”";
  }
  function syncSsidSelect(options,available){
    if(!ssidSel)return;
    const opts=Array.isArray(options)?options:[];
    obsHubState.ssidOptions=opts;
    ssidSel.replaceChildren(new Option("전체 SSID","all:"));
    for(const item of opts){
      ssidSel.append(new Option(formatExactSsid(item.value),"exact:"+item.value));
    }
    const wantVal=obsHubState.ssidKind==="exact"?"exact:"+obsHubState.ssidValue:"all:";
    const missing=obsHubState.ssidKind==="exact"&&!opts.some(item=>item.value===obsHubState.ssidValue);
    if(missing){
      ssidSel.append(new Option(formatExactSsid(obsHubState.ssidValue)+" (현재 범위 0건)",wantVal));
    }
    ssidSel.value=wantVal;
    ssidSel.disabled=!available&&!opts.length&&obsHubState.ssidKind!=="exact";
    if(ssidStatus)ssidStatus.textContent=missing?"현재 범위 0건":"";
  }

  // Keep row identities only for the lifetime of this hub. Never persist
  // selection, client tokens, SSIDs or BSSIDs with column preferences.
  const rowIds=new WeakMap();
  let previousRows=null, flashTimer=null;
  function showChangedObservationRows(data,endpoint,scope,background){
    const ap=endpoint==="/api/observations/aps";
    if(!ap&&endpoint!=="/api/radios")return;
    clearTimeout(flashTimer);
    const rows=data.available&&!data.paused&&Array.isArray(data.rows)?data.rows.slice(0,50):[];
    const current={scope,at:data.published_at,rows:rows.flatMap(r=>{
      if(!unified.operatorApToken(r.id)||maintenanceActive(r.maintenance_id))return [];
      const op=r.operator_reading;
      const live=ap?(op?.fresh_rows>0&&op.fresh_rows===op.scope_rows):r.display_fresh===true;
      return live?[{id:r.id,at:r.observed_at,level:ap?op.level:r.observation_attention?.status,
        usage:ap?op.utilization:r.utilization}]:[];
    })};
    const changed=background&&!displayFrozen&&!window.matchMedia("(prefers-reduced-motion: reduce)").matches?
      unified.operatorChangedRows(previousRows,current):[];
    previousRows=current;
    if(!changed.length)return;
    const wanted=new Set(changed);
    const highlighted=[...body.querySelectorAll("tbody tr")].filter(row=>wanted.has(rowIds.get(row)));
    for(const row of highlighted)row.classList.add("awqm-row-flash");
    flashTimer=setTimeout(()=>highlighted.forEach(row=>row.classList.remove("awqm-row-flash")),1000);
  }
  function observationTable(headers,rows,schema,keys,requiredIndices){
    const wrap=table(headers,rows,schema,requiredIndices);
    wrap.querySelectorAll("tbody tr").forEach((row,i)=>{
      rowIds.set(row,keys[i]);
      row.awqmRowKey=keys[i];
      if(schema==="obs-ap"){
        const button=row.querySelector("[data-physical-ap]");
        if(button)row.addEventListener("click",event=>{
          if(event.button===0&&!event.target.closest?.(drawerInteractive)&&!String(window.getSelection()||""))
            activatePhysicalApRow(row.querySelector("[data-physical-ap]"));
        });
      }
    });
    return wrap;
  }

  async function loadObsTab(recoverPage=true,background=false){
    if(expired||!hub.isConnected||obsHubState.debounceTimer)return;
    clearTimeout(obsHubState.clientTimer);
    obsHubState.clientTimer=null;
    const reqId=++obsHubState.serial;
    const requestedDisplayEpoch=displayEpoch;
    if(obsHubState.tab==="rf-cluster"){
      statusLine.textContent="RF 클러스터 분석 탭 · 그룹별 혼잡·단말 순위 및 채널 분포";
      const existingRf=body.querySelector("#rf-cluster-panel");
      if(existingRf){
        if(!existingRf.contains(document.activeElement))return existingRf.refreshData();
        return;
      }
      body.replaceChildren(rfClusterWorkspace(rfViewState,{
        openRfRadio:(gid,tok,opts)=>openRfRadioDetail(gid,tok,opts),
        onStateChange:()=>{}
      }));
      return;
    }
    const pageSize=activeKey==="ap"?Number(hub.querySelector("#obs-ap-page-size").value):50;
    const params=new URLSearchParams({page:String(obsHubState.page),size:String(pageSize)});
    if(obsHubState.q)params.set("q",obsHubState.q);
    if(obsHubState.controller)params.set("controller",obsHubState.controller);
    if(obsHubState.tab!=="wlc"&&obsHubState.band)params.set("band",obsHubState.band);
    if(obsHubState.tab==="ap"&&obsHubState.apSubView!=="ssids"){
      if(obsHubState.freshness)params.set("freshness",obsHubState.freshness);
      if(obsHubState.risk_status)params.set("risk_status",obsHubState.risk_status);
    }
    if(obsHubState.tab==="ap"&&obsHubState.apSubView==="ssids"&&obsHubState.ssidKind==="exact"){
      params.set("ssid_kind","exact");
      params.set("ssid",obsHubState.ssidValue);
    }

    let endpoint="/api/observations/wlcs";
    if(obsHubState.tab==="ap"){
      endpoint=obsHubState.apSubView==="radios"?"/api/radios":obsHubState.apSubView==="ssids"?"/api/observations/ssids":"/api/observations/aps";
      if(endpoint==="/api/radios"){
        if(!params.has("q"))params.set("q","");
        if(obsHubState.rfGroup)params.set("rf_group",obsHubState.rfGroup);
      }
      if(details){
        params.set("sort",obsHubState.radioSort||"utilization");
        if(obsHubState.quickRadio)params.set("quick",obsHubState.quickRadio);
        updateQuickControls();
        if(countBar && countBar.children.length) countBar.dataset.updating = "true";
      }
    }else if(obsHubState.tab==="client"){
      endpoint="/api/observations/clients";
    }
    if(endpoint==="/api/observations/aps"&&obsHubState.areaGrouped){
      params.set("areas","1");
      if(obsHubState.areaId)params.set("area",obsHubState.areaId);
      if(obsHubState.areaChannel!=null&&obsHubState.areaId&&obsHubState.controller&&obsHubState.band){
        params.set("channel",obsHubState.areaChannel);
        if(Number.isSafeInteger(obsHubState.areaChannelAt))params.set("channel_at",obsHubState.areaChannelAt);
      }
    }
    if(endpoint==="/api/radios"||endpoint==="/api/observations/aps")applyMaintenanceScope(params);
    const source=endpoint+"?"+params;
    if(details&&orderSource===source&&pageOrder)params.set("observed_order",pageOrder);
    const first=!!body.querySelector(".operator-initial-wait");
    const stopSkeleton=first?operatorSkeleton(body,()=>!expired&&reqId===obsHubState.serial&&hub.isConnected):()=>{};
    body.setAttribute("aria-busy","true");
    body.toggleAttribute("data-operator-refreshing",background&&!first);
    if(background&&!first)showOperatorCollection();
    try{
      const data=await request(endpoint+"?"+params);
      if(expired||!hub.isConnected||reqId!==obsHubState.serial||
         (requestedDisplayEpoch!==displayEpoch))return;
      const result=activeKey==="client"?data.attested_detail:data;
      const total=activeKey==="ssids"?data.bssid_total:result?.total;
      if(recoverPage&&Number.isInteger(total)&&total>=0&&result.size>0){
        const lastPage=Math.max(1,Math.ceil(total/result.size));
        if(obsHubState.page>lastPage){
          obsHubState.page=lastPage;
          return loadObsTab(false,background);
        }
      }
      if(details){
        orderSource=source;
        const ids=(data.rows||[]).map(row=>row.id);
        pageOrder=ids.length&&ids.every(id=>/^[a-f0-9]{32}$/.test(id))?
          btoa(ids.map(id=>String.fromCharCode(...id.match(/../g).map(pair=>parseInt(pair,16)))).join(""))
            .replaceAll("+","-").replaceAll("/","_").replace(/=+$/,""):"";
        reorder.disabled=!data.order_changed;
      }
      const nextBody=background&&!first?el("div"):body;
      const selections=new Set([...body.querySelectorAll("tr.row-selected")].map(row=>rowIds.get(row)).filter(Boolean));
      const focusKey=body.contains(document.activeElement)?document.activeElement.dataset.focusKey:null;
      const previousKey=body.contains(lastFocus)?lastFocus?.dataset.focusKey:null;
      const oldScroll=[...body.querySelectorAll(".table-wrap")].map(n=>[n.scrollLeft,n.scrollTop]);
      if(Array.isArray(data.registered_controllers))syncWlcOptions(data.registered_controllers);
      if(obsHubState.tab==="wlc"){
        if(!Array.isArray(data.registered_controllers))syncWlcOptions((data.topology?.nodes||data.rows||[]).map(n=>n.id||n.controller));
        obsHubState.lastWlcRows=data.rows||[];
        statusLine.textContent="WLC 탭 · 등록 "+data.registered_total+"대 · 조회 "+data.total+"건 · 게시 "+kst(data.published_at)+" (추가 SSH 없음)";
        renderObsWlcBody(nextBody,data);
      }else if(obsHubState.tab==="ap"){
        if(obsHubState.apSubView==="physical"){
          statusLine.textContent="AP 탭 (물리 AP) · "+(data.areas?"선택 구역 "+data.total+"대 / 전체 조건 "+data.areas.matched_total+"대":
            "확인 물리 AP "+data.total+"대")+" · 게시 "+kst(data.published_at)+" (미식별 출처 관측 별도 분리)";
          obsHubState.radioBands=data.operator_summary?.bands || [];
          if(data.areas?.selected && obsHubState.areaChannel==null){
            if(obsHubState.areaId!==data.areas.selected)obsHubState.areaCollapsed=false;
            obsHubState.areaId=data.areas.selected;
          }
          updateQuickControls();
          showRadioCount(data);
          renderObsApPhysicalBody(nextBody,data);
        }else if(obsHubState.apSubView==="radios"){
          statusLine.textContent="Radio 탭 · 총 "+data.total+"개 Radio · 게시 "+kst(data.published_at);
          if(groupSel){
            const wanted=obsHubState.rfGroup||"";
            groupSel.replaceChildren(new Option("전체 클러스터",""),
              ...(data.rf_groups||[]).map(g=>new Option(g.label,g.id)));
            if(wanted&&!Array.from(groupSel.options).some(o=>o.value===wanted)){
              groupSel.append(new Option((obsHubState.rfGroupLabel||"선택 그룹")+" · 확인 불가",wanted));
            }
            groupSel.value=wanted;
          }
          obsHubState.radioBands=data.operator_summary?.bands || [];
          updateQuickControls();
          showRadioCount(data);
          renderObsApRadiosBody(nextBody,data);
        }else{
          statusLine.textContent="SSID·BSSID 탭 · SSID "+data.ssid_total+"개 · BSSID "+data.bssid_total+"건";
          renderObsApSsidsBody(nextBody,data);
        }
      }else{
        const attTotal=data.attested_detail?.total??0;
        statusLine.textContent="단말 탭 · 단말 상세 "+attTotal+"건 · 게시 "+kst(data.published_at)+" (일반 Association·단말 상세 분리)";
        renderObsClientsBody(nextBody,data);
        const refreshAfter=data.attested_detail?.refresh_after;
        if(refreshAfter>0)obsHubState.clientTimer=setTimeout(()=>{
          if(!expired&&!document.hidden&&hub.isConnected&&reqId===obsHubState.serial&&obsHubState.tab==="client")loadObsTab();
        },refreshAfter*1000);
      }
      if(nextBody!==body)dom.patchChildren(body,nextBody);
      if(data.available===false&&!data.published_at)statusLine.textContent+=" · 관측 미게시";
      noteRenderedEvidence(data);
      showChangedObservationRows(data,endpoint,source,background);
      syncPhysicalApSelection();
      body.querySelectorAll(".table-wrap").forEach((n,i)=>{
        if(oldScroll[i]){n.scrollLeft=oldScroll[i][0];n.scrollTop=oldScroll[i][1];}
      });
      if(selections.size)for(const row of body.querySelectorAll("tbody tr")){
        if(selections.has(rowIds.get(row)))row.classList.add("row-selected");
      }
      if(focusKey||previousKey){
        for(const control of body.querySelectorAll("[data-focus-key]")){
          if(control.dataset.focusKey===previousKey)lastFocus=control;
          if(control.dataset.focusKey===focusKey)control.focus({preventScroll:true});
        }
      }
    }catch(e){
      if(expired||!hub.isConnected||reqId!==obsHubState.serial||
         (requestedDisplayEpoch!==displayEpoch))return;
      previousRows=null;
      statusLine.textContent=e.status===403?"조회 권한이 없습니다. 현재 계정의 관측 범위를 확인하세요.":"관측 자료를 불러오지 못했습니다. 관측 갱신으로 다시 확인하세요.";
      countBar?.replaceChildren();
      body.replaceChildren(el("p","현재 관측 조회 실패"));
    }finally{
      stopSkeleton();
      if(reqId===obsHubState.serial){
        body.setAttribute("aria-busy","false");
        body.removeAttribute("data-operator-refreshing");
        showOperatorCollection();
        if(publicationPending&&hub.isConnected&&view==="observations")schedulePublicationRefresh();
      }
    }
  }
  obsHubState.reload=loadObsTab;

  function renderObsWlcBody(target,data){
    const out=[];
    out.push(el("p","등록 WLC 고정 목록입니다. 연결 끊김·미확인은 실제 장비 장애 판정이 아닙니다.","obs-legacy-note"));
    const rows=data.rows||[];
    if(!rows.length){
      out.push(el("p","조건에 일치하는 등록 WLC가 없습니다."));
    }else{
      const fmtC=v=>unified?.countOrUnknown?unified.countOrUnknown(v):(v==null?"미확인":String(v));
      const cross=unified?.crossCheckLabels||{};
      out.push(observationTable(
        ["WLC","호스트네임 / IP","관측 역할","SSH 연결","CPU / 메모리","멤버십 / 교차 확인","AP 부하 (Active/Standby)","단말 부하 (Active/Standby)","Radio 상태","마지막 성공 / 다음 예정"],
        rows.map(r=>{
          const b=el("button",r.id);
          b.dataset.focusKey="obs-wlc-"+r.id;
          b.onclick=()=>openWlcDetail(r,data);
          b.awqmRefreshAction=true;
          const idLine=[r.hostname||"이름 미확인",r.management_ip||null].filter(Boolean).join(" · ");
          const mState=(unified?.stateLabel?unified.stateLabel(r.membership?.state||"unknown"):r.membership?.state||"미확인")+
            " · "+(cross[r.cross_check?.status]||"미관측");
          const apL=r.ap_load?.data_source==="unavailable"?"미확인":(fmtC(r.ap_load?.active)+" / "+(r.ap_load?.standby==null?"미확인":fmtC(r.ap_load?.standby))+(r.ap_load?.official?"":" (보조)"));
          const clL=r.client_load?.data_source==="unavailable"?"미확인":(fmtC(r.client_load?.active)+" / "+fmtC(r.client_load?.standby));
          const rObs=r.radio_observation?(unified?.radioObsLabels?.[r.radio_observation.observation_status]||r.radio_observation.observation_status):"미확인";
          const cpu=(r.cpu==null?"미측정":r.cpu+"%")+(r.resource_collection?.cpu_status==="stale"?" (오래됨)":"");
          const memory=wlcMemoryLabel(r.memory,r.resource_collection?.memory_status,r.resource_collection?.memory_observed_at);
          return [b,idLine,unified.observedRole(r),r.ssh_connection?.label||"미확인",cpu+" / "+memory,mState,apL,clL,rObs,kst(r.last_success_at)+" / "+kst(r.next_due_at)];
        }), "obs-wlc", rows.map(r=>r.id)
      ));
      out.push(renderObsPager(data.total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    }
    if(unified?.loads&&data.load){
      const details=el("details");
      details.append(el("summary","클러스터 부하 분포 및 진단 요약 펼치기"),unified.loads({load:data.load}));
      out.push(details);
    }
    target.replaceChildren(...out);
  }

  function decorateRadioDelta(value,delta,suffix){
    if(!Number.isFinite(delta)||Math.abs(delta)<10)return value;
    const cell=value instanceof HTMLElement ? value : el("span",value);
    const signed=(delta>0?"+":"−")+unified.measure(Math.abs(delta),suffix);
    const change=el("small",(delta>0?"▲ ":"▼ ")+signed,"operator-rf-delta");
    change.dataset.direction=delta>0?"up":"down";
    change.title="직전 수집 주기 대비 "+signed;
    change.setAttribute("aria-label",change.title);
    cell.append(change);
    return cell;
  }

  function renderObsApPhysicalBody(target,data){
    const out=[];
    out.push(el("p","Wired MAC·AAC 기반으로 물리 식별이 확인된 AP 목록입니다. 이름·IP만으로 임의 병합하지 않습니다.","obs-legacy-note"));
    const rows=data.rows||[];
    const areaData=data.areas;
    const list=[];
    if(!rows.length){
      list.push(el("p","조건에 일치하는 확인된 물리 AP가 없습니다. 물리 식별 전 출처별 관측은 아래 별도 구획을 확인하세요."));
    }else{
      list.push(observationTable(
        ["AP명","WLC","대역 / 채널","채널 사용률 최대 (%)","간섭률 최대 (%)","Radio 최대 단말 수","관측 상태",
         "Radio","최대 사용률 / 간섭률 / NF","기준선 참고 / 품질 검증","모델 / 그룹","관측 시각 KST"],
        rows.map(ap=>{
          const b=el("button",ap.ap_name);
          b.dataset.focusKey="obs-ap-"+ap.id;
          markOperatorMatch(b,ap.ap_name,obsHubState.q);
          b.dataset.physicalAp=ap.id;
          b.setAttribute("aria-expanded","false");b.setAttribute("aria-controls","detail");
          b.addEventListener("click",()=>activatePhysicalApRow(b));
          const metrics=(ap.max_utilization==null?"미측정":ap.max_utilization+"%")+" / "+
            (ap.max_interference==null?"미측정":ap.max_interference+"%")+" / "+
            (ap.worst_noise==null?"미측정":ap.worst_noise+" dBm");
          const obsLbl=unified?.radioObsLabels?.[ap.observation_status]||ap.observation_status||"미확인";
          const attLbl=(ap.attention_count>0?"참고 후보 "+ap.attention_count+"건":"참고 기준선 이내/미측정")+" · "+
            (unified?.radioAttestationText?.(ap)||"현장 미검증") +
            (ap.risk_status&&ap.risk_status!=="UNKNOWN"?" ("+(radioPolicyLabels[ap.risk_status]||ap.risk_status)+")":"");
          const metaTxt=(ap.model||"—")+" / "+(ap.ap_group||"—");
          const op=ap.operator_reading||{}, partial=op.fresh_rows>0 && op.fresh_rows!==op.scope_rows;
          const state=el("div",partial?"부분 관측":op.fresh_rows>0?obsLbl:"최근 관측 미확인");
          const maintained=maintenanceActive(ap.maintenance_id), delta=maintained?null:op.delta;
          if(maintained){
            state.replaceChildren(operatorMaintenanceBadge(ap.maintenance_id,ap.ap_name));
          }else if(op.level)state.append(unified.radioReferenceBadge(op.level,
            {danger:"위험 참고",watch:"주의 참고",normal_reference:"기준선 이내(참고)"}[op.level]));
          const name=el("span",null,"operator-ap-name");name.append(b);
          hangPanel.rowStatus(state,ap.hang_status);
          const memo=operatorApNoteBadge(ap.maintenance_id);
          if(memo)name.append(memo);
          if(ap.interest_group_id&&ap.anchor_radio_id)name.prepend(operatorPinButton(ap.interest_group_id,ap.anchor_radio_id));
          return [name,(ap.controllers||[]).join(", ")||ap.controller,
            markOperatorMatch(null,(op.band_channels||[]).join(", ")||"미확인",obsHubState.q,true),
            decorateRadioDelta(unified.radioMetric(op.utilization,"utilization",!maintained),delta?.utilization,"%p"),
            unified.radioMetric(op.interference,"interference",!maintained),
            decorateRadioDelta(unified.measure(op.concurrent_clients,"대"),delta?.clients,"대"),state,ap.fresh_radio_count+" / "+ap.radio_count,
            metrics,attLbl,metaTxt,kst(ap.observed_at)];
        }), "obs-ap", rows.map(r=>r.id)
      ));
      list.push(renderObsPager(data.total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    }
    if(areaData){
      const region=el("div",null,"operator-ap-areas");
      const title=areaData.channel==null?"AP 이름의 구역 접두어 기준 · 실제 층·구역 확정이 아닙니다.":
        "동일 채널 비교: "+obsHubState.band+" ch"+areaData.channel+
        (areaData.channel_at==null?"":" · "+kst(areaData.channel_at))+" · 간섭 원인 미확정";
      region.setAttribute("aria-label","AP 이름 기준 구역 묶음");region.setAttribute("role","region");
      region.append(el("p",title,"obs-note"));
      if(areaData.channel!=null){
        const reset=el("button","동일 채널 조건 해제");reset.type="button";
        reset.onclick=()=>{obsHubState.areaChannel=null;obsHubState.page=1;loadObsTab();};
        region.append(reset);
      }
      if(areaData.scope_groups>areaData.groups.length)
        region.append(el("p","상위 구역만 표시됩니다. 검색이나 WLC 선택으로 범위를 좁혀주세요.","obs-note"));
      if(!areaData.groups.length){
        if(areaData.channel!=null)region.append(el("p","해당 시점의 최신 비교 자료가 없습니다. AP 상세에서 다시 조회하거나 조건을 해제하세요."));
        else region.append(...list);
      }
      for(const group of areaData.groups){
        const box=el("details",null,"operator-area-group");
        const active=areaData.selected===group.id;
        const head=el("summary",[group.label,group.controller,"전체 "+group.total+"대",
          group.attention==null?"주의·위험 미확인":"주의·위험 "+group.attention+"대"].filter(Boolean).join(" · "));
        head.dataset.focusKey="operator-area-"+group.id;
        if(group.attention>0)head.dataset.attention="true";
        box.open=active&&!obsHubState.areaCollapsed;
        head.onclick=ev=>{
          if(active){obsHubState.areaCollapsed=box.open;return;}
          ev.preventDefault();
          obsHubState.areaId=group.id;obsHubState.areaCollapsed=false;obsHubState.page=1;
          loadObsTab();
        };
        box.append(head);
        if(active)box.append(...list);
        region.append(box);
      }
      out.push(region);
    }else out.push(...list);

    const unid=data.unidentified||{};
    const rawRef=unid.raw_radio_reference||{count:0,rows:[]};
    const storedUnid=unid.stored_without_physical_id||{count:0,rows:[]};
    const deskUnid=unid.desktop_source_aps||{count:0,rows:[]};
    // Unidentified sources are not part of the filtered physical-AP count.
    if(areaData?.channel==null&&!obsHubState.quickRadio&&(rawRef.count>0||storedUnid.count>0||deskUnid.count>0)){
      const box=el("section",null,"obs-unidentified-box");
      box.append(
        el("h4","물리 식별 미확정 · 출처별 원본 관측 (물리 AP 목록과 분리)"),
        el("p",unid.note||"물리 AP 식별이 불명확한 관측은 별도 표시합니다.")
      );
      // Preserve legacy schema keys, but always require both source and AP name.
      const sourceTable=(headers,records,cells,key)=>observationTable(
        headers,records.map(cells),undefined,records.map(key),[0,1]);
      if(rawRef.count>0){
        box.append(el("p","원본 Radio 미식별 참고 ("+rawRef.count+"건)"),
          sourceTable(["출처 WLC","보고 AP명","대역","채널","사용률 %","간섭률 %","NF dBm","관측 시각 KST","사유"],
            rawRef.rows||[],r=>[r.controller,r.ap_name,r.band,r.channel??"미측정",r.utilization??"미측정",r.interference??"미측정",r.noise??"미측정",kst(r.observed_at),unified?.radioReasonLabel?unified.radioReasonLabel(r.identification_reason):r.identification_reason],
            r=>JSON.stringify(["raw",r.controller,r.ap_name,r.band,r.channel])));
      }
      if(storedUnid.count>0){
        box.append(el("p","물리 AP ID 미보유 저장 Radio ("+storedUnid.count+"건 · 이력 조회만 가능, 물리 AP 미병합)"),
          sourceTable(["출처 WLC","보고 AP명","대역","채널","사용률 %","관측 시각 KST","Radio 상세"],
            storedUnid.rows||[],r=>{
              const b=el("button","Radio 상세");b.addEventListener("click",()=>openRadio(r.id));
              return [r.controller,r.ap_name,r.band,r.channel??"미측정",r.utilization??"미측정",kst(r.observed_at),b];
            },r=>"stored-"+r.id));
      }
      if(deskUnid.count>0){
        box.append(el("p","로컬 캐시 출처별 AP 관측 ("+deskUnid.count+"건 · 물리 AP 매핑 미확정)"),
          sourceTable(["출처 WLC","보고 AP명","그룹","모델","상태","활성 목록"],
            deskUnid.rows||[],r=>[r.controller,r.ap_name,r.ap_group||"미확인",r.model||"미확인",r.status||"미확인",r.active_listed||"미확인"],
            r=>JSON.stringify(["cached",r.controller,r.ap_name])));
      }
      out.push(box);
    }
    target.replaceChildren(...out);
  }

  function renderObsApRadiosBody(target,data){
    const out=[];
    out.push(el("p",(desktopHost?"설치 위치는 물리 AP 상세에서 등록합니다. ":"")+"전체 Radio 비교입니다. 각 Radio를 선택하면 시계열 이력(원본·5분·1시간·CSV/HTML)·동일 물리 AP·RF Neighbor·수동 정밀 예약으로 이동합니다.","obs-legacy-note"));
    const goCluster=el("button","RF 클러스터 분석 탭 열기");
    goCluster.type="button";
    goCluster.onclick=()=>$("obs-tab-rf-cluster")?.click();
    out[0].append(" ",goCluster);
    if(desktopHost){
      const searchSsids=el("button","SSID·BSSID 탭에서 검색");
      searchSsids.type="button";
      searchSsids.onclick=()=>$("obs-tab-ssids").click();
      out[0].append(" ",searchSsids);
    }
    const rows=data.rows||[];
    if(!rows.length){
      out.push(el("p","조건에 일치하는 Radio 관측이 없습니다."));
    }else{
      out.push(observationTable(
        ["AP명","WLC","대역 / 채널","채널","채널 사용률 (%)","간섭률 (%)","NF dBm","연결 단말 수","관측 상태","기준선 참고","품질 검증 / 점수","위험 관측","관측 시각 KST","설치 위치"],
        rows.map(r=>{
          const b=el("button",r.ap_name);
          b.dataset.focusKey="radio-"+r.id;
          markOperatorMatch(b,r.ap_name,obsHubState.q);
          b.addEventListener("click",()=>openRadio(r.id));
          const cell=el("div");cell.append(b);
          if(desktopHost && r.ap_token && ["5GHz","2.4GHz"].includes(r.band)){
            const starred=Boolean(r.focus_id), star=el("button",starred?"★":"☆");
            star.type="button";star.dataset.focusKey="focus-"+r.id;
            star.setAttribute("aria-label",r.ap_name+(starred?" 집중 관측 해제":" 집중 관측 지정"));
            star.setAttribute("aria-pressed",String(starred));
            star.disabled=!starred&&!r.display_fresh;
            star.addEventListener("click",async()=>{
              star.disabled=true;
              try{
                const response=await focusWrite(starred?"end":"start",starred?{id:r.focus_id}:{anchor:r.id});
                if(!starred)notice(response.measurement==="local_provider"?
                  "집중 관측 지정됨 · 첫 표본 대기":"집중 관측 기록만 저장됨 · WLC 연결과 최근 AP 관측을 확인하세요.");
                else notice("집중 관측을 종료 이력에 남겼습니다.");
                loadObsTab();
              }catch{notice("집중 관측을 변경할 수 없습니다. 최근 관측과 연결 범위를 확인하세요.");}
              finally{if(star.isConnected)star.disabled=false;}
            });
            cell.append(" ",star);
          }
          if(r.incident_id){
            const incBtn=el("button","위험 이력");
            incBtn.addEventListener("click",()=>openIncident(r.incident_id));
            cell.append(incBtn);
          }
          const obsText=unified?.radioObservationText?unified.radioObservationText(r):(r.freshness==="observed"?"최근 관측":"오래됨");
          const attText=unified?.radioAttestationText?unified.radioAttestationText(r):"현장 미검증";
          const refText=r.observation_attention?(unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status):"미확인";
          const riskText=r.risk_status==="UNKNOWN"?"미확인":(radioPolicyLabels[r.risk_status]||r.risk_status);
          const ref = r.observation_attention;
          const current = r.display_fresh === true && ref?.status !== "unavailable";
          const badge=unified.radioReferenceBadge(current ? ref?.status : null,
            ({danger:"위험 참고",watch:"주의 참고",normal_reference:"기준선 이내(참고)"})[ref?.status]||"기준선 미확인");
          const hidden=maintenanceActive(r.maintenance_id);
          const status=el("div",obsText,"radio-default-status");
          if(hidden)status.replaceChildren(operatorMaintenanceBadge(r.maintenance_id,r.ap_name));
          else status.append(badge);
          hangPanel.rowStatus(status,r.hang_status);
          const channel=r.channel == null ? (r.band || "미확인") : (r.band || "대역 미확인")+" / "+r.channel;
          const delta=current&&!hidden?r.operator_delta:null;
          return [cell,r.controller,markOperatorMatch(null,channel,obsHubState.q,true),r.channel??"미측정",
            decorateRadioDelta(unified.radioMetric(r.utilization,"utilization",current&&!hidden),delta?.utilization,"%p"),
            unified.radioMetric(r.interference,"interference",current&&!hidden),r.noise??"미측정",
            decorateRadioDelta(unified.measure(r.clients,"대"),delta?.clients,"대"),
            status,refText,attText+(r.quality_score!=null?" ("+r.quality_score+")":""),riskText,kst(r.observed_at),r.location||"미등록"];
        }), "obs-radios", rows.map(r=>r.id)
      ));
      out.push(renderObsPager(data.total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    }
    target.replaceChildren(...out);
  }

  function renderObsApSsidsBody(target,data){
    const out=[];
    syncSsidSelect(data.ssid_options,data.available);
    if(!data.available && !desktopHost){
      out.push(el("p",data.note||(unified?.radioReasonLabel?unified.radioReasonLabel(data.reason):"SSID/BSSID 자료가 없습니다.")));
      target.replaceChildren(...out);
      return;
    }
    out.push(el("p",data.note||"","obs-legacy-note"));
    if(desktopHost)for(const warning of data.bss_warnings||[]){
      const box=el("div",null,"bss-mismatch warn");
      const cap=warning.capture;
      box.append(el("strong",warning.controller+" · 단말 수 일부 불일치"),
        unified.operatorHelp("단말 수 차이 안내","SSID/BSSID 조회는 성공했습니다. 장비가 보고한 전체 연결 수와 행 합계가 달라요. 현재 페이지의 행이나 중복을 뺀 단말 수와는 다른 값입니다."));
      const open=el("button","수집 원문 보기 · 행 합계 / 장비 보고 합계 / 차이");
      open.type="button";
      open.disabled=!cap||!window.localCapture?.openRecentCapture;
      const reason=el("span",open.disabled?" 같은 회차의 원문을 확인할 수 없습니다.":" "+kst(cap.captured_at));
      open.onclick=()=>{
        if(!window.localCapture.openRecentCapture({...cap,owner:warning.controller,
            command:"show ap bss-table",label:"SSID·BSSID"})){
          reason.textContent=" 이 수집 회차의 원문을 열 수 없습니다. 관측을 갱신하세요.";
        }
      };
      box.append(open,reason);
      out.push(box);
    }
    if(obsHubState.ssidKind==="exact"){
      const clearSsid=el("button","선택 SSID 해제 ("+formatExactSsid(obsHubState.ssidValue)+")");
      clearSsid.type="button";
      clearSsid.addEventListener("click",()=>{obsHubState.ssidKind="all";obsHubState.ssidValue="";obsHubState.page=1;loadObsTab();});
      out.push(clearSsid);
    }
    if(data.ssids?.length){
      const limited=data.ssid_total>data.ssids.length;
      out.push(el("h4",limited?"SSID 집계 (전체 "+data.ssid_total+"개 중 BSSID 수 상위 "+data.ssids.length+
        "개) · 나머지는 위 SSID 목록에서 정확히 선택하세요.":"SSID 전체 집계 ("+data.ssid_total+"개)"),
        observationTable(["SSID","BSSID 수","AP 수","WLC","대역","BSS 연결 수 합계","연관 단말 집계 합계"],
          data.ssids.map(s=>{
            const label=s.is_empty?"(빈 SSID)":s.ssid;
            const b=el("button",label);
            b.type="button";
            b.addEventListener("click",()=>{obsHubState.ssidKind="exact";obsHubState.ssidValue=s.ssid;obsHubState.page=1;loadObsTab();});
            return [b,s.bssid_count,s.ap_count,(s.wlcs||[]).join(", "),(s.bands||[]).join(", "),
              s.bss_clients_sum==null?"미측정":String(s.bss_clients_sum),s.assoc_clients_sum==null?"미측정":String(s.assoc_clients_sum)];
          }),undefined,data.ssids.map(s=>JSON.stringify(["ssid",s.ssid]))));
    }
    out.push(el("h4","BSSID 목록 ("+data.bssid_total+"건)"));
    if(data.bssids?.length){
      out.push(observationTable(["SSID","BSSID","AP","WLC","대역","채널","BSS 연결 수","연관 단말","관측 시각"],
        data.bssids.map(b=>[b.ssid===""?"(빈 SSID)":b.ssid,b.bssid,b.ap_name,b.controller,b.band||"미확인",b.channel??"미확인",
          b.bss_clients==null?"미측정":String(b.bss_clients),b.assoc_clients==null?"미측정":String(b.assoc_clients),b.bss_at||"—"]), "obs-ssids",
        data.bssids.map(b=>JSON.stringify(["bssid",b.controller,b.ap_name,b.ssid,b.bssid]))));
      out.push(renderObsPager(data.bssid_total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    }else{
      out.push(el("p","조건에 일치하는 BSSID가 없습니다."));
    }
    target.replaceChildren(...out);
  }

  function renderObsClientsBody(target,data){
    const out=[];
    const cap=data.capability_disclosure||{};
    const capCard=el("section",null,"obs-capability-card");
    capCard.append(el("h4","단말 관측 권한 및 보유 범위 안내"));
    const grid=el("div",null,"obs-capability-grid");
    const addCap=(title,text,supported=true)=>{
      const box=el("div",null,"obs-cap-item");
      box.dataset.supported=String(supported);
      box.append(el("strong",title),el("span",text));
      grid.append(box);
    };
    addCap("일반 연결 / Association",cap.general_association?.scope||"고유 활성 단말 집계 (원시 MAC 비노출)",true);
    addCap("Health / SNR / PHY",(cap.attested_health_snr?.enabled?"활성 · ":"비활성 · ")+(cap.attested_health_snr?.scope||"AP 정밀 조회"),Boolean(cap.attested_health_snr?.enabled));
    const station=cap.station_retry_stats;
    addCap("Station Stats 재시도율",(station?.enabled==null?"수집 상태 미확인 · ":station.enabled?"활성 · ":"비활성 · ")+(station?.scope||"유효한 통계 구간 필요"),station?.enabled===true);
    addCap("단말별 Airtime","미지원 · 미수집 · "+(cap.client_airtime?.note||"단말별 Airtime은 제공·추정하지 않습니다."),false);
    addCap("보호된 단말 접속 이력 (30일)",cap.association_history?.note||"서비스 관리자 전용",Boolean(cap.association_history?.permitted&&cap.association_history?.enabled));
    capCard.append(grid);
    if(cap.association_history?.permitted&&!desktopHost){
      const adminBtn=el("button","운영 관리에서 단말 MAC 로밍 이력 조회");
      adminBtn.addEventListener("click",()=>navigate("admin"));
      capCard.append(adminBtn);
    }
    out.push(capCard);

    if(unified?.clientCountPanel&&data.general_association?.client_count){
      const ccBox=unified.clientCountPanel(data.general_association.client_count);
      if(ccBox)out.push(ccBox);
    }
    if(data.general_association?.desktop_ap_summary?.length){
      const apAssoc=el("details");
      apAssoc.append(el("summary","AP별 캐시 단말 집계 요약 ("+data.general_association.desktop_ap_summary_total+"개 AP · 원시 단말 MAC 비노출)"),
        table(["WLC","AP","SSID","BSSID 수","연관 단말 집계","BSS 연결 수 합계"],
          data.general_association.desktop_ap_summary.map(x=>[x.controller,x.ap_name,(x.ssids||[]).map(s=>s===""?"(빈 SSID)":s).join(", ")||"—",
            x.bssid_count,x.assoc_clients_sum==null?"미측정":String(x.assoc_clients_sum),x.bss_clients_sum==null?"미측정":String(x.bss_clients_sum)])));
      out.push(apAssoc);
    }

    const att=data.attested_detail||{rows:[],total:0,page:1,size:50};
    out.push(
      el("h4","단말 상세 관측 ("+(att.enabled?"활성":"비활성")+" · "+att.total+"건)"),
      el("p",att.enabled?"AP 정밀 조회의 임시 단말 관측입니다. 자동 관측값은 현장 미검증 상태입니다. MAC·SSID 원문 미표시, DB 미저장. 품질은 Health·ACK SNR 기반 부분 점수이며 Station Stats는 유효한 통계 구간에서 성공 프레임 중 재시도 비율만 표시합니다. Airtime은 미확인이며 RF03은 동시간대 재시도·비교 단말 저하 후보로 원인 확정이 아닙니다.":
        "단말 상세 수집 비활성","obs-legacy-note")
    );
    if(!att.rows?.length){
      out.push(el("p",att.enabled?"현재 조건에 일치하는 단말 상세 관측이 없습니다. 수집 조건 충족 시 자동 조회하며 미관측을 정상으로 판단하지 않습니다.":"현재 단말 상세를 수집하지 않습니다."));
    }else{
      const txActivity={successful_tx_observed:"증가 관측",no_successful_tx_increase:"성공 Tx 증가 없음"};
      out.push(observationTable(
        ["임시 단말 ID","AP","WLC","대역","Health %","ACK SNR dB","최근 PHY Mbps","부분 품질 점수","성공 Tx 관측","성공 프레임 재시도 %","통계 구간","Airtime","간접 후보","비교 단말 저하","관측 시각 KST"],
        att.rows.map(r=>{
          const b=clientButton(r);
          b.dataset.focusKey="obs-client-"+r.id;
          return [b,r.ap_name,r.controller,r.band,r.health??"미확인",r.snr??"미확인",r.last_phy_rate??"미확인",
          clientScore(r),txActivity[r.station_tx_activity]||"미확인",
          r.station_retry==null?"미확인":r.station_retry.toFixed(1),
          r.station_start==null?"미확인":kst(r.station_start)+" ~ "+kst(r.station_end),
          "미확인 (미수집)",r.candidate==="RF03"?"RF03 · 낮은 신뢰도":"미확인",
          r.peer_comparable==null?"미확인":r.peer_degraded+" / "+r.peer_comparable,kst(r.observed_at)];
        }), "obs-client", att.rows.map(r=>r.id)
      ));
      out.push(renderObsPager(att.total,att.page,att.size,p=>{obsHubState.page=p;loadObsTab();}));
    }
    target.replaceChildren(...out);
  }

  return loadObsTab();
}

const incidentsHubState={tab:desktopHost?"focus":"current",candidatePage:1,formalPage:1,candidateQuery:"",candidateBand:"",candidateMode:"all",targetKind:"wlc",targetId:"",targetLabel:"",resolution:"raw",hours:"24",endValue:"",autoRun:false,serial:0,reload:null};
function resetIncidentRFReview(){
  Object.assign(incidentsHubState,{candidatePage:1,candidateQuery:"",candidateBand:"",candidateMode:"all"});
}
const manualFindingLabels={danger:"기준선 위험 참고",watch:"기준선 주의 참고",incomplete:"일부 지표 누락 (정상 아님)",normal_reference:"기준선 이내 (참고)",unmeasured:"저장 표본 없음"};

function openManualInvestigation(spec={}){
  if(expired)return;
  if(spec.kind==="wlc"&&spec.id)syncControllerScope(spec.id);
  incidentsHubState.tab="manual";
  if(spec.kind)incidentsHubState.targetKind=spec.kind;
  if(spec.id!=null)incidentsHubState.targetId=spec.id;
  incidentsHubState.targetLabel=spec.label||"";
  incidentsHubState.autoRun=Boolean(spec.id);
  clearDetail();
  if(view!=="incidents")navigate("incidents");
  else renderIncidentsHub($("content"));
}

async function reserveManualRadioJob(radioId,statusNode,jobsNode){
  if(!radioId||expired)return;
  statusNode.textContent="정밀 조회 정책 및 대기열 확인 중…";
  try{
    const state=await request("/api/manual-jobs");
    if(expired)return;
    if(!state.enabled||!state.epoch){
      statusNode.textContent=jobReasons.manual_detail_disabled;
      return;
    }
    let attempt=manualAttempts.get(radioId);
    if(attempt&&attempt.epoch!==state.epoch){
      statusNode.textContent="서비스가 재시작되었습니다. 이전 예약은 재실행하지 않습니다. 새로고침 후 다시 시도하세요.";
      return;
    }
    if(!attempt){
      if(manualAttempts.size>=100){statusNode.textContent="미확인 요청 상한 · 예약 현황 확인 필요";return;}
      attempt={epoch:state.epoch,request_id:crypto.randomUUID()};
      manualAttempts.set(radioId,attempt);
    }
    const d=await jobPost("reserve",{...attempt,id:radioId});
    if(expired)return;
    if(d.rejected){
      statusNode.textContent=jobReasons[d.error]||d.error;
      if(d.error!=="service_instance_changed")manualAttempts.delete(radioId);
    }else{
      statusNode.textContent=(jobLabels[d.status]||d.status)+(d.joined?" · 기존 작업 연결":"")+" · 접수 ID "+d.receipt_id;
      manualAttempts.delete(radioId);
    }
    if(jobsNode?._reload)await jobsNode._reload();
  }catch(e){
    if(!expired)statusNode.textContent="접수 여부 미확인 · 같은 버튼 재시도는 동일 요청 ID를 사용합니다. 아래 예약 현황을 확인하세요.";
  }
}

async function focusWrite(action,fields){
  const form=new URLSearchParams();
  for(const [key,value] of Object.entries(fields))if(value!=null)form.set(key,String(value));
  const response=await hostFetch("/api/ap-focus/"+action,{method:"POST",body:form});
  if(!response.ok)throw Error("focus action rejected");
  return response.json();
}

const focusImpactLabels={unknown:"서비스 영향 미확인",affected:"영향 확인",resolved:"증상 해소 확인"};
const focusPaneState={page:1,query:"",impact:"",episode:null,revision:0};
async function renderFocusHub(body,ended){
  const filters=el("form",null,"obs-hub-filters"), status=el("p"), tableHost=el("div"), detailHost=el("div");
  status.setAttribute("role","status");
  const q=el("input");q.type="search";q.maxLength=128;q.value=ended?focusPaneState.query:"";
  const impact=el("select");impact.append(new Option("모든 영향 상태",""),
    ...Object.entries(focusImpactLabels).map(([value,label])=>new Option(label,value)));
  impact.value=ended?focusPaneState.impact:"";
  const searchLabel=el("label","AP명 · 설치 위치 · 메모");searchLabel.append(q);
  const impactLabel=el("label","서비스 영향");impactLabel.append(impact);
  const search=el("button","검색");search.type="submit";
  const resetBtn=el("button","초기화");resetBtn.type="button";
  resetBtn.onclick=()=>{
    q.value="";impact.value="";
    focusPaneState.query="";focusPaneState.impact="";focusPaneState.page=1;
    focusPaneState.revision++;detailHost.replaceChildren();load();
  };
  impact.addEventListener("change",()=>{
    focusPaneState.query=q.value.trim();focusPaneState.impact=impact.value;
    focusPaneState.page=1;focusPaneState.revision++;detailHost.replaceChildren();load();
  });
  filters.append(searchLabel,impactLabel,search,resetBtn);
  filters.hidden=!ended;
  body.append(el("p",ended?"종료한 집중 관측과 증상·조치 기록입니다.":
    "실시간 RF 관측의 Radio 탭에서 ☆를 누르면 선택한 AP의 상세 수집을 예약합니다. 연결이나 최근 관측을 확인할 수 없으면 기록만 남습니다.","obs-legacy-note"),
    filters,status,tableHost,detailHost);

  async function openEpisode(id, keep=false){
    if(expired||!body.isConnected)return;
    const rev=++focusPaneState.revision;
    focusPaneState.episode=id;
    if(!keep)detailHost.replaceChildren(el("p","집중 관측 기록을 불러오는 중…"));
    try{
      const d=await request("/api/ap-focus/detail?id="+encodeURIComponent(id));
      if(expired||!body.isConnected||rev!==focusPaneState.revision)return;
      const card=el("section",null,"inc-section");
      card.append(el("h4",d.label+" · "+(ended?"종료 이력":"집중 관측")),
        el("p","지정 "+kst(d.started)+(ended?" · 종료 "+kst(d.ended):"")+" · "+(focusImpactLabels[d.impact]||"미확인")));
      if(d.final_at!=null){
        card.append(el("p","마지막 유효 구간 "+kst(d.final_at)+" · AP 송신 "+trafficMbps(d.final_down)+" (단말 수신) · AP 수신 "+trafficMbps(d.final_up)+" (단말 송신) · 이력에는 방향 검증 여부가 저장되지 않습니다."));
      }else if(ended)card.append(el("p","종료 시 확보된 상세 트래픽 측정값 없음"));
      const evidence=el("div");
      if(!ended && d.ap_token){
        evidence.append(el("p","상세 수집 상태 확인 중…"));
        request("/api/observations/ap?id="+encodeURIComponent(d.ap_token)).then(a=>{
          if(!expired&&body.isConnected&&evidence.isConnected&&rev===focusPaneState.revision){
            evidence.replaceChildren(apTrafficEvidencePanel({...a,preferredBand:d.band,focusEpisode:true},d.ap_token,()=>evidence.isConnected));
          }
        }).catch(()=>{if(evidence.isConnected)evidence.replaceChildren(el("p","상세 자료를 열 수 없습니다. WLC 연결과 최근 AP 관측을 확인하세요."));});
      }else if(!ended)evidence.append(el("p","상세 수집이 시작되지 않았거나 중단되었습니다. 수집 상태를 확인한 뒤 별표를 해제하고 다시 지정하세요."));
      card.append(evidence);
      const editor=el("form",null,"obs-hub-filters"), textBox=el("textarea"), impactSel=el("select");
      textBox.rows=3;textBox.maxLength=2000;textBox.required=true;
      const noteLabel=el("label","증상·조치 메모");noteLabel.append(textBox);
      const stateLabel=el("label","서비스 영향 (선택하지 않으면 이전 상태 유지)");
      impactSel.append(new Option("이전 상태 유지",""),...Object.entries(focusImpactLabels).map(([v,l])=>new Option(l,v)));
      stateLabel.append(impactSel);
      const save=el("button","메모 추가");save.type="submit";
      const clear=el("button","수정 취소");clear.type="button";clear.hidden=true;
      editor.append(noteLabel,stateLabel,save,clear);
      let noteId=null;
      clear.onclick=()=>{noteId=null;textBox.value="";impactSel.value="";save.textContent="메모 추가";clear.hidden=true;};
      const notes=el("ul");
      for(const n of d.notes||[]){
        const li=el("li"), edit=el("button","수정");edit.type="button";
        li.append(el("p",n.text),el("small",kst(n.created)+(n.edited?" · 수정 "+kst(n.edited):"")+" · "+focusImpactLabels[n.impact]),edit);
        edit.onclick=()=>{noteId=n.id;textBox.value=n.text;impactSel.value=n.impact||"";save.textContent="수정 저장";clear.hidden=false;textBox.focus();};
        notes.append(li);
      }
      editor.onsubmit=async ev=>{
        ev.preventDefault();save.disabled=true;
        try{
          await focusWrite("note",{id,text:textBox.value,impact:impactSel.value||null,note:noteId});
          await openEpisode(id,true);
        }catch{status.textContent="메모를 저장하지 못했습니다. 작성 내용은 유지했습니다.";}
        finally{save.disabled=false;}
      };
      card.append(el("h5","신고·조치 메모"),notes,editor);
      if(!ended){
        const close=el("button","별표 해제하고 종료");close.type="button";
        close.onclick=async()=>{
          if(textBox.value.trim() && !confirm("작성 중인 메모를 저장하지 않고 종료할까요?"))return;
          close.disabled=true;
          try{
            await focusWrite("end",{id});
            focusPaneState.episode=null;
            detailHost.replaceChildren();
            await load();
            status.textContent="종료 이력에 남겼습니다.";
          }catch{close.disabled=false;status.textContent="종료 여부를 확인할 수 없습니다.";}
        };
        card.append(close);
      }
      detailHost.replaceChildren(card);
    }catch{if(!expired&&rev===focusPaneState.revision)status.textContent="선택한 기록을 열 수 없습니다.";}
  }

  let serial=0;
  async function load(){
    if(expired||!body.isConnected)return;
    const ticket=++serial;
    const params=scopeParams({state:ended?"ended":"active",page:ended?focusPaneState.page:1,
      q:ended?focusPaneState.query:"",impact:ended?focusPaneState.impact:"",
      controller:boardFilters.controller||""});
    try{
      const result=await request("/api/ap-focus?"+params);
      if(expired||!body.isConnected||ticket!==serial)return;
      const rows=result.rows||[];
      const content=rows.length?table(["AP","WLC","설치 위치","대역","지정 시각 KST",ended?"종료 시각 KST":"서비스 영향","상세"],
        rows.map(e=>{
          const b=el("button","상세 열기");b.type="button";b.onclick=()=>openEpisode(e.id);
          return [e.label,e.controller||"미기록 (이전 이력)",e.location||"미등록",e.band,kst(e.started),
            ended?kst(e.ended):focusImpactLabels[e.impact],b];
        })):el("p",ended?"조건에 맞는 종료 이력이 없습니다.":"집중 관측 중인 AP가 없습니다.");
      const nav=el("div",null,"panel-tools");
      if(ended&&(result.page>1||result.has_next)){
        const back=el("button","이전 페이지"), next=el("button","다음 페이지");
        back.type=next.type="button";back.disabled=result.page<=1;next.disabled=!result.has_next;
        back.onclick=()=>{focusPaneState.page=result.page-1;load();};
        next.onclick=()=>{focusPaneState.page=result.page+1;load();};
        nav.append(back,el("span",result.page+"페이지"),next);
      }
      tableHost.replaceChildren(content,nav);
      status.textContent=boardFilters.controller?"선택 WLC("+boardFilters.controller+") 기준으로 필터링 중입니다. WLC가 기록되지 않은 이전 이력은 전체 WLC 선택 시 확인할 수 있습니다.":"";
    }catch{if(!expired&&ticket===serial)status.textContent="집중 관측 기록 조회 실패";}
  }
  filters.onsubmit=ev=>{
    ev.preventDefault();focusPaneState.query=q.value.trim();focusPaneState.impact=impact.value;
    focusPaneState.page=1;focusPaneState.revision++;detailHost.replaceChildren();load();
  };
  incidentsHubState.reload=load; // updating rows does not replace a note draft or observation band.
  return load();
}

let operatorHourlyRequest=null, operatorHourlyManual=false;
function operatorHourlyParams(){
  const params=new URLSearchParams();
  for(const key of ["controller","cluster_group","band"]){
    if(boardFilters[key])params.set(key,boardFilters[key]);
  }
  applyMaintenanceScope(params);
  return params;
}
function openOperatorHour(start,params,label){
  if(expired||!Number.isSafeInteger(start)||view!=="overview")return;
  incidentsHubState.hourly={start,params,label,generation:sessionGeneration,page:1};
  incidentsHubState.tab="hourly";
  navigate("incidents");
}
function operatorHourlyPanel(){
  const params=operatorHourlyParams(), query=params.toString(), generation=sessionGeneration;
  const group=overviewData?.service_ap_monitoring?.cluster_groups?.find(g=>g.id===params.get("cluster_group"));
  const scope=[params.get("controller")||group?.name||"전체 등록 WLC",params.get("band")||"전체 대역"].join(" · ");
  if(boardFilters.q||boardFilters.freshness||boardFilters.risk_status||params.get("band")==="unknown"){
    const host=el("div");
    host.append(unified.operatorHourlyStrip({message:"시간대별 이력은 WLC·그룹·대역 기준입니다. 현재 관측 전용 필터를 해제하면 볼 수 있습니다."},()=>{}));
    return host;
  }
  const now=Date.now(), epoch=displayEpoch, manual=operatorHourlyManual;
  operatorHourlyManual=false;
  const key=JSON.stringify([generation,query,Math.floor((now/1000+32400)/3600)]);
  let entry=operatorHourlyRequest;
  if(entry?.key===key&&(!entry.at&&entry.epoch===epoch ||
      entry.at&&(displayFrozen&&!manual||now-entry.at<30000&&!manual)))return entry.element;
  const host=entry?.key===key?entry.element:el("div");
  host.awqmRowKey="hourly-"+key;
  host.awqmLiveHost=true;
  const render=data=>{
    const draft=el("div"), strip=unified.operatorHourlyStrip(data,start=>openOperatorHour(start,query,scope));
    strip.insertBefore(el("p",scope,"obs-note"),strip.children[1]||null);
    draft.append(strip);
    dom.patchChildren(host,draft);
  };
  render(entry?.key===key?entry.data:null);
  if(document.hidden||(displayFrozen&&!manual))return host;
  entry={key,epoch,at:0,data:null,element:host};
  operatorHourlyRequest=entry;
  request("/api/rf/hourly"+(query?"?"+query:"")).then(result=>{
    if(operatorHourlyRequest!==entry||generation!==sessionGeneration||view!=="overview"||expired||
        epoch!==displayEpoch||operatorHourlyParams().toString()!==query)return;
    entry.at=Date.now();entry.data=result;render(result);
  }).catch(()=>{
    if(operatorHourlyRequest!==entry||epoch!==displayEpoch)return;
    entry.at=Date.now();
    entry.data={message:"시간대별 RF 관측을 가져오지 못했습니다."};
    if(generation===sessionGeneration&&view==="overview"&&!expired)render(entry.data);
  }).finally(()=>{
    if(operatorHourlyRequest===entry&&!entry.at)operatorHourlyRequest=null;
  });
  return host;
}
async function renderOperatorHourlyHistory(body, selection){
  const serial=++incidentsHubState.serial;
  const title=kst(selection.start)+"부터 1시간 (종료시각 제외)";
  const leave=el("button","시간대 필터 해제");leave.type="button";
  leave.onclick=()=>{
    incidentsHubState.hourly=null;incidentsHubState.tab="history";
    renderIncidentsHub($("content"));
  };
  const heading=el("h4",title), status=el("p","선택한 시간대의 RF 참고 관측 조회 중");
  status.setAttribute("role","status");
  body.replaceChildren(heading,el("p",selection.label,"obs-note"),leave,status);
  incidentsHubState.reload=()=>renderOperatorHourlyHistory(body,selection);
  const q=new URLSearchParams(selection.params);
  q.delete("maintenance");applyMaintenanceScope(q);
  q.set("start",selection.start);q.set("page",selection.page);
  try{
    const data=await request("/api/rf/hourly?"+q);
    if(expired||!listView(view)||serial!==incidentsHubState.serial||!body.isConnected||
      selection.generation!==sessionGeneration||data.start!==selection.start||data.end!==selection.start+3600)return;
    status.textContent=data.state==="capacity"?"관측 한도 초과로 이 시간은 확인할 수 없습니다.":
      data.state!=="observed"?"이 시간에 확인된 측정이 없습니다. 정상이라는 뜻은 아닙니다.":
      "측정 AP "+data.measured+"대 기준 · 위험 참고 "+data.danger+"대 · 주의 참고 "+data.watch+"대 (실제 장애와 별도)";
    if(!data.rows.length)return;
    const rows=table(["AP","WLC","대역","참고 수준","관측 시각 KST"],data.rows.map(row=>
      [row.ap_name,row.controller,row.band,row.level==="danger"?"위험 참고":"주의 참고",kst(row.at)]));
    const pager=renderObsPager(data.total,data.page,data.size,p=>{selection.page=p;renderOperatorHourlyHistory(body,selection);});
    body.append(rows,pager);
  }catch{
    if(serial===incidentsHubState.serial&&body.isConnected&&!expired)
      status.textContent="시간대별 관측을 조회하지 못했습니다. 날짜가 바뀌었다면 현황에서 다시 선택하세요.";
  }
}

async function renderIncidentsHub(parent){
  if(expired||!parent)return;
  const hub=el("section",null,"inc-hub");
  hub.id="incidents-hub";
  const top=el("div",null,"obs-hub-top");
  top.append(el("h3","장애 관리"));
  const topTools=el("div",null,"panel-tools");
  const reloadBtn=el("button","갱신");
  reloadBtn.type="button";
  reloadBtn.addEventListener("click",()=>incidentsHubState.reload?.());
  topTools.append(reloadBtn);
  const share=operatorScreenShareButton("incidents");
  if(share)topTools.append(share);
  top.append(topTools);

  const tabBar=el("div",null,"obs-tabs inc-tabs");
  tabBar.setAttribute("role","tablist");
  tabBar.setAttribute("aria-label","장애 관리 분류");
  if(incidentsHubState.hourly?.generation!==sessionGeneration)incidentsHubState.hourly=null;
  if(incidentsHubState.tab==="hourly"&&!incidentsHubState.hourly)incidentsHubState.tab="history";
  const incidentTabs=[...(incidentsHubState.hourly?[["hourly","시간대 RF 이력"]]:[]),...(desktopHost?[["focus","집중 관측"]]:[]),["current","RF 확인 후보 전체"],
    ...(desktopHost?[["ended","종료 이력"]]:[]),["history","정식 장애 이력"],["hang","AP 행 사건"],["manual","수동 조사"]];
  for(const [key,label] of incidentTabs){
    const b=el("button",label);
    b.type="button";b.dataset.incTab=key;b.setAttribute("role","tab");
    b.setAttribute("aria-selected",String(incidentsHubState.tab===key));
    b.tabIndex=incidentsHubState.tab===key?0:-1;
    b.addEventListener("click",()=>{
      if(incidentsHubState.tab===key)return;
      incidentsHubState.hangGroup=null;
      incidentsHubState.tab=key;
      incidentsHubState.autoRun=false;
      clearDetail();
      renderIncidentsHub(parent);
      hub.querySelector('[data-inc-tab="'+key+'"]')?.focus({preventScroll:true});
    });
    tabBar.append(b);
  }
  bindTablistKeys(tabBar);

  const body=el("div",null,"obs-hub-body");
  hub.append(top,tabBar,body);
  parent.replaceChildren(hub);

  if(incidentsHubState.tab==="hang"){
    incidentsHubState.reload=hangPanel.list(body,{group:incidentsHubState.hangGroup});
    return;
  }
  if(incidentsHubState.tab==="hourly"){
    return renderOperatorHourlyHistory(body,incidentsHubState.hourly);
  }
  if(["focus","ended"].includes(incidentsHubState.tab)){
    return renderFocusHub(body,incidentsHubState.tab==="ended");
  }
  if(incidentsHubState.tab==="history"){
    const host=el("div");host.id="incidents-history-host";
    body.replaceChildren(host);
    incidentsHubState.reload=()=>loadIncidents(host);
    return loadIncidents(host);
  }

  if(incidentsHubState.tab==="current"){
    const state=incidentsHubState;
    const filters=el("form",null,"obs-radio-filter-fields");
    filters.id="incident-rf-filters";
    const query=el("input"), queryLabel=el("label","현재 RF 검색");
    query.type="search";query.maxLength=128;query.placeholder="AP명, WLC, 채널 검색…";
    query.value=state.candidateQuery;queryLabel.append(query);
    const quick=el("div",null,"obs-radio-quick");
    quick.setAttribute("role","group");quick.setAttribute("aria-label","현재 RF 빠른 필터");
    const details=el("details");
    const bandLabel=el("label","대역"), band=selectOptions(
      ["","5GHz","2.4GHz"],{"":"전체 대역","5GHz":"5 GHz","2.4GHz":"2.4 GHz"},state.candidateBand);
    const reset=el("button","이 검색 초기화");reset.type="button";
    bandLabel.append(band);details.append(el("summary","상세 필터"),bandLabel,reset);
    for(const [mode,label] of [["all","전체"],["attention","주의/위험만"],
                              ["high_utilization","사용률 75%↑"],["clients","단말 많은 순"]]){
      const button=el("button",label);
      button.type="button";button.dataset.rfMode=mode;
      button.addEventListener("click",()=>apply(mode));
      quick.append(button);
    }
    let timer;
    const results=el("div");
    filters.append(queryLabel,quick,details);
    body.append(filters,results);
    query.addEventListener("input",()=>{
      clearTimeout(timer);
      timer=setTimeout(()=>apply(),150);
    });
    filters.onsubmit=event=>{event.preventDefault();apply();};
    band.addEventListener("change",()=>apply());
    reset.onclick=()=>{query.value="";band.value="";apply("all");query.focus();};
    function apply(mode=state.candidateMode){
      clearTimeout(timer);
      if(expired||!hub.isConnected)return;
      state.candidateQuery=query.value.trim();
      state.candidateBand=band.value;
      state.candidateMode=mode;
      state.candidatePage=1;
      loadCurrent();
    }
    async function loadCurrent(){
      if(expired||!hub.isConnected)return;
      const reqId=++incidentsHubState.serial;
      for(const button of quick.children)
        button.setAttribute("aria-pressed",String(button.dataset.rfMode===state.candidateMode));
      results.setAttribute("aria-busy","true");
      results.replaceChildren(el("p","현재 이상 관측과 미종료 정식 위험 이력을 불러오는 중…"));
      try{
        const end=Math.floor(Date.now()/1000)+1,start=Math.max(0,end-365*86400);
        const ovParams=scopeParams({controller:boardFilters.controller,cluster_group:boardFilters.cluster_group});
        ovParams.set("candidate_page",String(state.candidatePage));
        ovParams.set("candidate_mode",state.candidateMode);
        applyMaintenanceScope(ovParams);
        if(state.candidateQuery)ovParams.set("q",state.candidateQuery);
        if(state.candidateBand)ovParams.set("band",state.candidateBand);
        const incParams=new URLSearchParams({page:String(incidentsHubState.formalPage||1),size:"50",status:"open",start:String(start),end:String(end)});
        if(boardFilters.controller)incParams.set("controller",boardFilters.controller);
        const [ov,inc]=await Promise.all([
          request("/api/operations/overview"+(ovParams.toString()?"?"+ovParams:"")),
          request("/api/incidents?"+incParams),
        ]);
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        syncGlobalWlcOptions(ov.controllers||[]);
        if($("last-published"))$("last-published").textContent="마지막 게시 "+kst(ov.published_at)+" KST";

        const out=[];
        out.push(el("p","관측 기반 확인 후보(현장 미검증 기준선 참고)와 정책 위험 이력을 분리 표시합니다. 실제 서비스 영향 및 원인은 미확인입니다.","obs-legacy-note"));

        const att=ov.rf_candidates||{};
        const candSec=el("section",null,"inc-section");
        candSec.id="inc-current-candidates";
        candSec.append(
          el("h4","1. 현재 Radio 확인 (현장 미검증 기준선 참고)"),
          el("p","기준선(사용률 50/75% · 간섭률 10/30% · NF >-90/>-80 dBm) 초과 관측 참고입니다. 이 기준선만으로 장애(Incident)를 생성하지 않습니다.","obs-legacy-note")
        );
        const obsReady=Boolean(ov.available && att.status && att.status!=="unavailable");
        const summaryParts=[];
        if(obsReady){
          summaryParts.push("위험 참고 "+(att.danger_count??0)+"건");
          summaryParts.push("주의 참고 "+(att.watch_count??0)+"건");
          summaryParts.push("평가 "+(att.evaluated_rows??0)+" / "+(att.scope_rows??0)+" Radio");
          summaryParts.push("미측정 "+(att.unmeasured_rows??0)+"건");
          summaryParts.push("후보 "+(att.candidate_total??"미측정")+"건");
        }else{
          summaryParts.push("현재 관측 확인 불가 (실제 정상 상태 확정 아님)");
        }
        if(att.review_matches!=null)summaryParts.push("조건 일치 "+att.review_matches+"건");
        if(att.maintenance_excluded>0)summaryParts.push("점검 중 "+att.maintenance_excluded+"대 제외");
        candSec.append(el("p",summaryParts.join(" · "),"attention-summary"));
        const cands=Array.isArray(att.items)?att.items:[];
        if(cands.length){
          candSec.append(table(
            ["AP","WLC","대역","채널","수준","사용률 %","간섭률 %","NF dBm","Radio 단말 수","기준 초과 사유","관측 시각 KST","조회"],
            cands.map(item=>{
              const labels={danger:"위험 참고",watch:"주의 참고",incomplete:"일부 지표 없음",normal_reference:"기준 이내"};
              const badge=el("span",labels[item.status]||"미확인","attention-badge");
              if(["danger","watch"].includes(item.status))badge.dataset.level=item.status;
              const act=el("div",null,"obs-detail-actions");
              const bRadio=el("button","Radio 상세");
              bRadio.type="button";
              bRadio.addEventListener("click",()=>openRadio(item.id));
              const bManual=el("button","수동 조사");
              bManual.type="button";
              bManual.addEventListener("click",()=>openManualInvestigation({kind:"radio",id:item.id,label:item.ap_name+" · "+item.band}));
              act.append(bRadio,bManual);
              if(unified)act.append(operatorCopyButton({...item,display_fresh:true,observation_attention:{status:item.status}},
                                                       {includeClients:true}));
              const reasons=(item.triggers||[]).map(r=>r.summary||r.metric).join(" · ")||"—";
              return [item.ap_name,item.controller,item.band,item.channel??"미측정",badge,
                item.utilization??"미측정",item.interference??"미측정",item.noise??"미측정",
                item.clients??"미측정",reasons,kst(item.observed_at),act];
            })
          ));
        }else{
          candSec.append(el("p",att.review_matches===0?"조건에 맞는 현재 관측이 없습니다. 실제 서비스가 정상이라는 뜻은 아닙니다.":"최근 게시 관측이 유효하지 않아 결과를 표시할 수 없습니다."));
        }
        if(att.page>1||att.has_next){
          const pages=el("nav",null,"panel-tools");pages.setAttribute("aria-label","RF 확인 후보 페이지");
          const prev=el("button","이전 페이지"), next=el("button","다음 페이지");
          for(const b of [prev,next])b.type="button";
          prev.disabled=att.page<=1;next.disabled=!att.has_next;
          prev.addEventListener("click",()=>{incidentsHubState.candidatePage=att.page-1;loadCurrent();});
          next.addEventListener("click",()=>{incidentsHubState.candidatePage=att.page+1;loadCurrent();});
          pages.append(prev,el("span",att.page+"페이지"),next);candSec.append(pages);
        }
        out.push(candSec);

        const openSec=el("section",null,"inc-section");
        openSec.id="inc-current-formal";
        openSec.append(
          el("h4","2. 정책 위험 관측 (미종료 · 확인 불가)"),
          el("p","Radio의 정책 위험 이력입니다. 관측 기반 확인 후보와 별개이며 실제 서비스 장애를 확정하지 않습니다.","obs-legacy-note")
        );
        if(inc.scope==="ledger_unavailable"){
          openSec.append(el("p","장애 이력 저장소를 조회할 수 없습니다."));
        }else if(inc.rows?.length){
          openSec.append(el("p","현재 미종료 / 확인 불가 정식 위험 이력 "+inc.total+"건","attention-summary"),
            table(["AP","WLC","대역","최초 관측","마지막 관측","관측 상태","후보","검증","동작"],
              inc.rows.map(r=>{
                const b=el("button",r.ap_name);b.type="button";
                b.addEventListener("click",()=>openIncident(r.incident_id));
                const act=el("div",null,"obs-detail-actions");
                const goHist=el("button","상세");goHist.type="button";
                goHist.addEventListener("click",()=>openIncident(r.incident_id));
                act.append(goHist);
                if(unified)act.append(operatorCopyButton(incidentShareRow(r),{recorded:true}));
                return [b,r.controller,r.band,kst(r.first_at),kst(r.last_at),
                  incidentStateWithDuration(r),
                  (r.evidence?.candidates||[]).map(x=>candidateLabels[x.code]||x.code).join(" / ")||"원인 미확인",
                  r.review?(verdictLabels[r.review.verdict]||r.review.verdict)+(r.review_current?"":" · 이전 근거"):"미검증",act];
              })));
          if(inc.total>inc.size||(incidentsHubState.formalPage||1)>1){
            openSec.append(renderObsPager(inc.total,inc.page,inc.size,p=>{incidentsHubState.formalPage=p;loadCurrent();}));
          }
        }else{
          const goManual=el("button","수동 조사 탭에서 보유 이력 분석");
          goManual.type="button";
          goManual.addEventListener("click",()=>{incidentsHubState.tab="manual";renderIncidentsHub(parent);});
          openSec.append(el("p","현재 미종료 정식 위험 이력이 없습니다. 자동 감지 기록이 없어도 수동 조사 탭에서 보유 저장 이력으로 VOC를 분석할 수 있습니다."),goManual);
        }
        out.push(openSec);
        results.replaceChildren(...out);
      }catch(e){
        if(!expired&&hub.isConnected&&reqId===incidentsHubState.serial){
          results.replaceChildren(el("p","현재 이상 관측 정보를 불러오지 못했습니다. 새로 고침으로 다시 시도하세요."));
        }
      }finally{
        if(reqId===incidentsHubState.serial)results.setAttribute("aria-busy","false");
      }
    }
    incidentsHubState.reload=loadCurrent;
    return loadCurrent();
  }

  // Tab 3: 수동 조사 (Manual Investigation over retained history + existing precision queue)
  const intro=el("p","보유 저장 이력 기반 VOC 수동 참고 분석입니다. 자동 장애 이력이 없어도 시작할 수 있으며 이력 분석에는 추가 SSH를 실행하지 않습니다. 분석 결과는 정식 장애(Incident)로 자동 등록되지 않으며 실제 서비스 영향·근본 원인을 확정하지 않습니다. 과거 단말 시계열과 단말별 Airtime은 저장·복원하지 않습니다.","obs-legacy-note");
  const form=el("form",null,"manual-inv-form");
  form.id="manual-inv-form";

  const kindWrap=el("label","조사 대상 유형");
  const kindSel=el("select");kindSel.id="manual-target-kind";
  for(const [val,lbl] of [["wlc","WLC"],["ap","물리 AP"],["radio","Radio"],["client","현재 임시 단말"]]){
    kindSel.append(new Option(lbl,val));
  }
  kindSel.value=incidentsHubState.targetKind||"wlc";
  kindWrap.append(kindSel);

  const targetWrap=el("label","대상 선택");
  const targetSel=el("select");targetSel.id="manual-target-select";
  targetSel.append(new Option("대상 목록 조회 중…",""));
  targetWrap.append(targetSel);

  const directWrap=el("label","직접 대상 ID (선택 · 만료 단말/토큰)");
  const directInput=el("input");directInput.id="manual-target-direct";directInput.type="text";
  directInput.maxLength=64;directInput.autocomplete="off";directInput.placeholder="비우면 왼쪽 선택 사용";
  directWrap.append(directInput);

  const resWrap=el("label","저장 해상도");
  const resSel=el("select");resSel.id="manual-resolution";
  for(const [val,lbl] of [["raw","원본 관측 (최대 7일)"],["5m","5분 집계 (최대 30일)"],["1h","1시간 집계 (최대 365일)"]]){
    resSel.append(new Option(lbl,val));
  }
  resSel.value=incidentsHubState.resolution||"raw";
  resWrap.append(resSel);

  const hoursWrap=el("label","조회 기간");
  const hoursSel=el("select");hoursSel.id="manual-hours";
  const periodMap={raw:[1,6,24,168],"5m":[24,168,720],"1h":[168,720,2160,8760]};
  function syncManualPeriods(){
    const list=periodMap[resSel.value]||[24];
    hoursSel.replaceChildren();
    for(const h of list){
      hoursSel.append(new Option(h<24?"최근 "+h+"시간":"최근 "+(h/24)+"일",String(h)));
    }
    const desired=incidentsHubState.hours;
    hoursSel.value=list.map(String).includes(desired)?desired:(resSel.value==="raw"?"24":"720");
    incidentsHubState.hours=hoursSel.value;
  }
  syncManualPeriods();
  hoursWrap.append(hoursSel);

  const endWrap=el("label","종료 시각 KST");
  const endInput=el("input");endInput.id="manual-end";endInput.type="datetime-local";
  endInput.value=incidentsHubState.endValue||new Date((Math.ceil(Date.now()/60000)*60+60+32400)*1000).toISOString().slice(0,16);
  endWrap.append(endInput);

  const runBtn=el("button","보유 이력 분석 실행 (SSH 0회)");
  runBtn.type="submit";runBtn.id="manual-run-btn";
  form.append(kindWrap,targetWrap,directWrap,resWrap,hoursWrap,endWrap,runBtn);

  const resultBox=el("div");resultBox.id="manual-inv-result";
  resultBox.append(el("p","대상과 기간을 선택한 뒤 ‘보유 이력 분석 실행’을 누르세요. 자동 장애 기록 없이도 저장된 이력 범위 내에서 참고 분석을 수행합니다."));
  const jobsNode=jobsPanel();

  body.replaceChildren(intro,form,resultBox,jobsNode);

  let analysisSequence=0;
  const scope=boardFilters.controller||"";
  const scopeQuery=scope?"&"+new URLSearchParams({controller:scope}):"";
  function resetAnalysis(){
    analysisSequence++;
    runBtn.disabled=false;
    resultBox.replaceChildren(el("p","선택한 대상으로 보유 이력 분석을 실행하세요."));
  }
  async function populateTargets(){
    if(expired||!hub.isConnected)return;
    const kind=kindSel.value;
    resetAnalysis();
    const reqId=++incidentsHubState.serial;
    targetSel.disabled=true;
    targetSel.replaceChildren(new Option("목록 불러오는 중…",""));
    try{
      const opts=[];
      if(kind==="wlc"){
        const d=await request("/api/observations/wlcs?page=1&size=50"+scopeQuery);
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.rows||[]){
          opts.push([r.id,r.id+(r.hostname?" ("+r.hostname+")":"")]);
        }
      }else if(kind==="ap"){
        const d=await request("/api/observations/aps?page=1&size=50"+scopeQuery);
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.rows||[]){
          opts.push([r.id,r.ap_name+" · "+(scope||r.controller||"WLC 미확인")]);
        }
      }else if(kind==="radio"){
        const d=await request("/api/radios?page=1&size=50&q="+scopeQuery);
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.rows||[]){
          opts.push([r.id,r.ap_name+" · "+r.band+" ("+r.controller+")"]);
        }
      }else{
        const d=await request("/api/observations/clients?page=1&size=50"+scopeQuery);
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.attested_detail?.rows||[]){
          opts.push([r.id,"임시 단말 "+r.id.slice(0,16)+" · "+r.ap_name+" ("+r.controller+")"]);
        }
      }
      targetSel.replaceChildren();
      if(incidentsHubState.targetKind===kind&&incidentsHubState.targetId&&(!scope||incidentsHubState.autoRun)&&!opts.some(([id])=>id===incidentsHubState.targetId)){
        opts.unshift([incidentsHubState.targetId,(incidentsHubState.targetLabel||incidentsHubState.targetId)+" (선택 대상)"]);
      }
      if(!opts.length){
        targetSel.append(new Option(kind==="client"?"현재 임시 단말 없음 (직접 ID 입력 가능)":"선택 가능한 대상 없음",""));
      }else{
        for(const [val,lbl] of opts)targetSel.append(new Option(lbl,val));
        const wanted=(incidentsHubState.targetKind===kind&&incidentsHubState.targetId)
          ||(kind==="wlc"&&boardFilters.controller?boardFilters.controller:"")
          ||opts[0][0];
        if(opts.some(([id])=>id===wanted))targetSel.value=wanted;
        else targetSel.value=opts[0][0];
      }
      targetSel.disabled=false;
      if(incidentsHubState.autoRun&&incidentsHubState.targetKind===kind&&(targetSel.value||directInput.value.trim())){
        incidentsHubState.autoRun=false;
        runAnalysis();
      }
    }catch(e){
      if(!expired&&hub.isConnected&&reqId===incidentsHubState.serial){
        targetSel.replaceChildren(new Option("대상 목록 조회 실패",""));
        targetSel.disabled=false;
      }
    }
  }

  async function runAnalysis(){
    if(expired||!hub.isConnected||runBtn.disabled)return;
    const kind=kindSel.value;
    const targetId=(directInput.value.trim()||targetSel.value||"").trim();
    if(!targetId){
      resultBox.replaceChildren(el("p","조사 대상을 선택하거나 유효한 대상 ID를 입력하세요."));
      return;
    }
    const endSec=Math.floor(Date.parse(endInput.value+":00+09:00")/1000);
    const startSec=endSec-Number(hoursSel.value)*3600;
    if(!Number.isFinite(endSec)||startSec<0||startSec>=endSec){
      resultBox.replaceChildren(el("p","유효한 조회 시간 범위를 선택하세요."));
      return;
    }
    incidentsHubState.targetKind=kind;
    incidentsHubState.targetId=targetId;
    incidentsHubState.resolution=resSel.value;
    incidentsHubState.hours=hoursSel.value;
    incidentsHubState.endValue=endInput.value;

    const reqId=++analysisSequence;
    runBtn.disabled=true;
    resultBox.replaceChildren(el("p","저장된 과거 이력과 기존 장애 연결을 분석 중… (추가 SSH 0회)"));
    const q=new URLSearchParams({
      target_kind:kind,target_id:targetId,...(scope?{controller:scope}:{}),
      start:String(startSec),end:String(endSec),resolution:resSel.value,
    });
    try{
      const report=await request("/api/incidents/manual-investigation?"+q);
      if(expired||!hub.isConnected||reqId!==analysisSequence)return;
      renderManualReport(report,q);
    }catch(e){
      if(!expired&&hub.isConnected&&reqId===analysisSequence){
        const msg=e.status===400?"선택 WLC 범위·대상 ID 형식 또는 보존 기간(원본 7일·5분 30일·1시간 365일)을 확인하세요."
          :e.status===403?"수동 조사 열람 권한이 부족합니다."
          :"수동 조사 분석을 수행하지 못했습니다. 저장소 상태를 확인하고 다시 시도하세요.";
        resultBox.replaceChildren(el("p",msg));
      }
    }finally{
      if(reqId===analysisSequence)runBtn.disabled=false;
    }
  }

  function renderManualReport(report,queryParams){
    const out=[];
    const t=report.target||{},win=report.window||{},cov=report.coverage||{};
    const kpis=el("div",null,"kpis");
    kpis.append(
      metric("대상",t.label||t.id),
      metric("분석 Radio",(cov.radios_analyzed??0)+" / "+(cov.radios_in_scope??0)),
      metric("저장 표본",cov.total_samples??0),
      metric("기존 연결 장애",(report.related_incidents||[]).length),
      metric("현장 품질 검증",report.validation_state?.field_quality==="attested_present"?"현장 검증 포함":report.validation_state?.field_quality==="aos8_observed"?"자동 평가 · 현장 미검증":"평가 근거 없음"),
      metric("추가 SSH","0회")
    );
    out.push(kpis);
    out.push(el("p",
      "조회 기간(KST): "+(win.start_kst||kst(win.start))+" ~ "+(win.end_kst||kst(win.end))+
      " · 해상도 "+win.resolution+" (최대 보존 "+win.max_retention_days+"일)"+
      " · 보유 자료 범위: "+(cov.first_at_kst||"미확인")+" ~ "+(cov.last_at_kst||"미확인")+
      " · 출처: "+((cov.sources||[]).join(", ")||"미확인")+
      " · 정식 Incident 자동 등록: 안 함 · 과거 단말 시계열: 미저장"
    ));

    const exportsBar=el("div",null,"manual-inv-actions");
    for(const [ext,label] of [["csv","CSV 수동 조사 보고서"],["html","HTML 수동 조사 보고서"]]){
      const a=el("a",label);
      a.href="/api/incidents/manual-investigation."+ext+"?"+queryParams;
      a.download="awqm-manual-investigation."+ext;
      a.dataset.manualExport=ext;
      queueReportDownload(a);
      exportsBar.append(a);
    }
    out.push(exportsBar);

    if(Array.isArray(report.missing_and_limits)&&report.missing_and_limits.length){
      const limBox=el("section",null,"manual-inv-limits");
      limBox.id="manual-inv-limits";
      limBox.append(el("h4","부족 정보 · 보유 범위 및 미확인 한계"));
      const ul=el("ul");
      for(const item of report.missing_and_limits)ul.append(el("li",item));
      limBox.append(ul);
      out.push(limBox);
    }

    const findSec=el("section",null,"inc-section");
    findSec.id="manual-inv-findings";
    const reserveStatus=el("p","","obs-legacy-note");
    reserveStatus.setAttribute("role","status");
    findSec.append(
      el("h4","1. 저장 이력 기반 Radio 참고 분석 및 정밀 조회 연결 ("+(report.findings?.length||0)+"개)"),
      el("p","임계치(사용률 50/75%, 간섭률 10/30%, NF >-90/>-80 dBm) 및 관측 참고 후보는 원인 확정이 아닙니다. 누락 표본은 정상으로 간주하지 않습니다.","obs-legacy-note"),
      reserveStatus
    );
    if(report.findings?.length){
      findSec.append(table(
        ["AP","WLC","대역","채널","참고 상태","표본 (위험/주의/누락)","최대 사용률 %","최대 간섭률 %","최대 NF dBm","피크 시각 KST","관측 기반 참고 후보","상세 / Client Table 정밀 조회"],
        report.findings.map(item=>{
          const cands=(item.candidates||[]).map(c=>c.code+"("+c.label+"): "+c.basis).join(" / ")||"참고 후보 없음";
          const ctrlCell=el("div");
          const bRadio=el("button","Radio 상세·이력");
          bRadio.type="button";
          bRadio.addEventListener("click",()=>openRadio(item.radio_id));
          ctrlCell.append(bRadio);
          const prec=item.precision||{eligible:false,reason_label:"정밀 조회 불가"};
          const bPrec=el("button",prec.eligible?"Client Table 정밀 조회 예약":"정밀 조회 불가");
          bPrec.type="button";
          bPrec.disabled=!prec.eligible;
          if(prec.eligible){
            bPrec.addEventListener("click",()=>reserveManualRadioJob(item.radio_id,reserveStatus,jobsNode));
          }
          ctrlCell.append(" ",bPrec);
          const reasonNote=el("small",prec.reason_label||"","manual-precision-reason");
          ctrlCell.append(reasonNote);
          return [
            item.ap_name,item.controller,item.band,item.channel??"미측정",
            manualFindingLabels[item.status]||item.status,
            item.samples+" ("+item.danger_samples+"/"+item.watch_samples+"/"+item.incomplete_samples+")",
            item.max_utilization==null?"미측정":item.max_utilization,
            item.max_interference==null?"미측정":item.max_interference,
            item.worst_noise==null?"미측정":item.worst_noise,
            kst(item.peak_at),cands,ctrlCell,
          ];
        })
      ));
    }else{
      findSec.append(el("p","선택한 대상에 해당하는 저장 Radio가 없습니다."));
    }
    out.push(findSec);

    const incSec=el("section",null,"inc-section");
    incSec.id="manual-inv-incidents";
    incSec.append(el("h4","2. 동일 기간 기존 정식 장애 이력 (참고 연계)"));
    if(report.related_incidents?.length){
      incSec.append(table(
        ["이력 ID","AP","WLC","대역","최초 관측","마지막 관측","상태","후보"],
        report.related_incidents.map(inc=>{
          const b=el("button",inc.incident_id.slice(0,12));b.type="button";
          b.addEventListener("click",()=>openIncident(inc.incident_id));
          return [b,inc.ap_name,inc.controller,inc.band,kst(inc.first_at),kst(inc.last_at),
            incidentLabels[inc.display_state]||inc.display_state,
            (inc.candidates||[]).map(c=>candidateLabels[c]||c).join(" / ")||"원인 미확인"];
        })
      ));
    }else{
      incSec.append(el("p","지정 기간에 자동 기록된 정식 장애 이력이 없습니다. (자동 장애 기록 없이도 위 보유 이력 참고 분석이 수행되었습니다.)"));
    }
    out.push(incSec);

    const clRows=report.current_clients||report.current_attested_clients||[];
    if(t.kind==="client"||clRows.length){
      const clSec=el("section",null,"inc-section");
      clSec.id="manual-inv-clients";
      clSec.append(el("h4","3. 현재 임시 단말 관측 (과거 시계열 미저장)"));
      if(clRows.length){
        clSec.append(
          el("p","현재 메모리 내 임시 단말 관측만 참고 표시합니다. 과거 단말 시계열·Airtime은 DB에 저장하거나 복원하지 않습니다.","obs-legacy-note"),
          table(["임시 단말 ID","AP","WLC","대역","Health %","ACK SNR dB","부분 점수","관측 시각 KST"],
            clRows.map(c=>[clientButton(c),c.ap_name,c.controller,c.band,c.health??"미확인",c.snr??"미확인",clientScore(c),kst(c.observed_at)]))
        );
      }else{
        clSec.append(el("p","선택한 임시 단말이 만료되었거나 현재 관측 목록에 없습니다. 미저장 과거 단말 데이터는 복원할 수 없습니다."));
      }
      out.push(clSec);
    }

    resultBox.replaceChildren(...out);
  }

  for(const field of [targetSel,directInput,resSel,hoursSel,endInput]){
    field.addEventListener("input",resetAnalysis);
  }
  kindSel.addEventListener("change",()=>{
    incidentsHubState.targetKind=kindSel.value;
    incidentsHubState.targetId="";
    incidentsHubState.targetLabel="";
    incidentsHubState.autoRun=false;
    directInput.value="";
    populateTargets();
  });
  resSel.addEventListener("change",()=>{
    incidentsHubState.resolution=resSel.value;
    syncManualPeriods();
  });
  hoursSel.addEventListener("change",()=>{incidentsHubState.hours=hoursSel.value;});
  form.addEventListener("submit",e=>{e.preventDefault();runAnalysis();});
  incidentsHubState.reload=()=>populateTargets();
  return populateTargets();
}

const settingsControls = () => document.querySelectorAll("#settings-tabs [data-settings-tab],#settings-advanced [data-settings-tab]");
const settingsKeys = Array.from(settingsControls(), b=>b.dataset.settingsTab);
let settingsTab="devices", diagScope="", restoring=false;
const isSettings=v=>["settings","admin","operations"].includes(v);
function syncSettingsTabs(){
  const bar=$("settings-tabs");
  if(!bar)return;
  const admin=$("role")?.textContent.trim()==="권한: admin";
  if(!desktopHost){
    if(settingsTab==="groups"||settingsTab==="account")settingsTab="devices";
    if(settingsTab==="advanced"&&!admin)settingsTab="devices";
  }
  const serviceLabels={devices:"장비·그룹",collection:"수집·예약",data:"데이터·백업",display:"화면 설정",advanced:"고급 관리"};
  for(const b of settingsControls()){
    const key=b.dataset.settingsTab;
    if(!desktopHost){
      b.hidden=key==="groups"||key==="account"||(key==="advanced"&&!admin);
      if(serviceLabels[key])b.textContent=serviceLabels[key];
    }else{
      b.hidden=false;
    }
    const active=key===settingsTab;
    if(b.getAttribute("role")==="tab"){
      b.setAttribute("aria-selected",String(active));
      b.tabIndex=active||!bar.querySelector('[data-settings-tab="'+settingsTab+'"]')&&key==="devices"?0:-1;
    }
    b.setAttribute("aria-pressed",String(active));
  }
}
function selectSettings(tab, push=true){
  if(expired||!settingsKeys.includes(tab))return;
  const admin=$("role")?.textContent.trim()==="권한: admin";
  if(!desktopHost&&(tab==="groups"||tab==="account"||(tab==="advanced"&&!admin)))tab="devices";
  if(desktopHost&&isSettings(view)&&tab!==settingsTab&&window.awqmConfirmDiscardDeviceEdits&&!window.awqmConfirmDiscardDeviceEdits())return;
  const dest=desktopHost?"settings":tab==="advanced"?"admin":tab==="collection"?"operations":"settings";
  const changed=tab!==settingsTab;
  settingsTab=tab;
  if(view!==dest){navigate(dest,push,true);return;}
  if(changed&&push)rememberRoute();
  clearDetail();setLocation(view);render();
}
function serviceCommandPeriods(){
  const panel=el("details",null,"panel");
  const output=el("div");
  panel.append(el("summary","명령어별 수집 주기 보기"),output);
  let pending=false;
  const states={disabled:"미수집",paused:"일시 정지",waiting:"수집 대기",
    cpu_protection:"CPU 보호로 보류",budget_deferred:"시간 예산으로 보류",scheduled:"예정"};
  panel.addEventListener("toggle",async()=>{
    if(!panel.open||pending)return;
    pending=true;
    output.textContent="서비스 수집 정책을 불러오는 중…";
    try{
      const d=await request("/api/operations/command-periods");
      if(expired||!panel.isConnected)return;
      output.replaceChildren(el("p","서비스 호스트의 읽기 전용 정책입니다. 표시 간격은 실행 시각을 보장하지 않습니다."));
      for(const item of d.controllers||[]){
        const plan=item.schedule;
        output.append(el("h4",item.id));
        if(!plan){output.append(el("p","현재 주기 미확인"));continue;}
        output.append(el("p",plan.mode==="safe"?"안전 수집 모드":"표준 수집 모드"));
        output.append(table(["CLI 명령","목표 간격","유효 간격","상태","대상"],
          plan.commands.map(row=>[row.command,row.target_seconds+"초",row.effective_seconds+"초",
            states[row.status]||"현황 미확인",row.representative?"대표 WLC":"해당 WLC"])));
      }
      if(!d.controllers?.length)output.append(el("p","활성 서비스 수집 계획을 확인할 수 없습니다."));
    }catch{if(panel.isConnected)output.textContent="서비스 수집 주기를 조회할 수 없습니다.";}
    finally{pending=false;}
  });
  return panel;
}
function showSettings(c){
  if(settingsTab==="hang"){
    hangPanel.settings(c,desktopHost||$("role").textContent.trim()==="권한: admin");
    return;
  }
  if(settingsTab==="display"){
    const panel=el("section",null,"panel display-options");
    const choice=el("select");
    choice.setAttribute("aria-label","화면 테마");
    choice.id="display-theme";
    for(const mode of themeOrder)choice.append(new Option(themeLabels[mode],mode));
    choice.value=themeMode;
    choice.addEventListener("change",()=>chooseTheme(choice.value));
    const reset=el("button","모든 표의 기본 열 복원");
    reset.onclick=async()=>{
      try{await dom.resetColumns();if(!expired)notice("기본 열 순서를 복원했습니다.");}
      catch{if(!expired)notice("열 설정을 저장할 수 없습니다.");}
    };
    const collapse=el("button","메뉴 접기 / 펼치기");
    collapse.onclick=()=>$("menu-toggle").click();
    panel.append(el("h3","화면 설정"),choice,collapse,reset,el("p","표의 열 설정에서 표시할 열과 순서를 선택합니다. 내보내기에는 원래 열 구성을 사용합니다."));
    c.append(panel);return;
  }
  if(desktopHost){
    if(settingsTab==="data"){
      const generation=sessionGeneration;
      const showStorage=info=>{
        if(view!=="settings"||settingsTab!=="data"||expired||generation!==sessionGeneration)return;
        unified.storage(info);
        $("storage-policy").replaceChildren(maintenancePanel(info,true));
      };
      showStorage(null);
      request("/api/operations/overview").then(d=>showStorage(d.storage)).catch(()=>showStorage(null));
    }
    return;
  }
  if(settingsTab==="groups"||settingsTab==="devices"){
    c.append(el("p","서비스 호스트의 승인된 구성입니다. 장비와 그룹은 서비스 관리자가 호스트에서 변경합니다."));
    const box=el("div","등록 장비 조회 중");c.append(box);
    request("/api/operations/overview").then(d=>{
      if(expired||!box.isConnected)return;
      const rows=(d.controllers||[]).map(r=>[r.id,r.hostname||"미확인",r.display_group_error?"설정 검토 필요":r.display_group?.name||"미지정",r.display_group?.role||"—",unified.observedRole(r,"미확인")]);
      box.replaceChildren(rows.length?table(["장비","이름","설정 그룹","설정 역할","관측 역할"],rows):el("p","등록된 장비가 없습니다."));
      if(d.controllers_truncated)box.append(el("p","조회 상한에 도달했습니다."));
    }).catch(()=>{if(box.isConnected)box.textContent="서비스 등록 정보를 조회할 수 없습니다.";});
  }else if(settingsTab==="account")c.append(el("p","서비스 개인 계정으로 로그인했습니다. 장비 인증 정보는 승인된 서비스 호스트에서 관리합니다."));
  else if(settingsTab==="data"){
    c.append(el("p","서비스 저장 경로는 호스트에서 보호합니다. 복구는 관리자가 수집을 중지하고 검증한 백업을 새 위치에 복원한 뒤 확인합니다."));
    if($("role").textContent.trim()==="권한: admin"){
      const box=el("div");
      const storage=el("dl",null,"storage-values");storage.id="service-storage";
      c.append(storage);
      request("/api/operations/overview").then(d=>{
        if(!expired&&storage.isConnected)unified.storage(d.storage,storage);
      }).catch(()=>{if(!expired&&storage.isConnected)unified.storage(null,storage);});
      const read=unified.button("백업 상태 및 보존 정책 조회",async()=>{
        read.disabled=true;
        try{
          const d=await request("/api/admin/status");
          if(!expired&&box.isConnected)box.replaceChildren(maintenancePanel(d.maintenance),selectedHistoryCapacityPanel(d.selected_history_capacity));
        }catch{if(!expired)box.textContent="관리자 상태 조회 불가";}
        finally{read.disabled=false;}
      });
      c.append(read,box,unified.button("고급 관리 열기",()=>selectSettings("advanced")));
    }else c.append(el("p","백업 상태와 보존 정책은 관리자만 조회할 수 있습니다."));
  }
}
function rememberRoute(replace=false){
  if(!unified||detailRoute||restoring||expired)return;
  // Only allowlisted view names go into history. Keep the host's credential fragment untouched.
  const state={awqm:view,tab:isSettings(view)?settingsTab:null};
  if(!replace)saveViewPreference({view:isSettings(view)?"settings":view});
  history[replace?"replaceState":"pushState"](state,"");
}
function openBoardKpi(kind){
  if(kind==="incidents"){
    incidentsHubState.tab="current";
    incidentsHubState.candidatePage=1;
    incidentsHubState.formalPage=1;
    incidentsHubState.autoRun=false;
    navigate("incidents");
    return;
  }
  const groupId=boardFilters.cluster_group||"";
  if(groupId){
    const group=overviewData?.service_ap_monitoring?.cluster_groups?.find(x=>x.id===groupId);
    if(kind==="radios"){
      Object.assign(obsHubState,{band:"",freshness:"",risk_status:"",quickRadio:"",rfGroup:groupId,rfGroupLabel:group?.name||""});
      jumpObservation("radios","");
      return;
    }
    Object.assign(obsHubState,{band:"",freshness:"",risk_status:"",rfGroup:"",rfGroupLabel:""});
    jumpObservation(kind,"");
    notice("선택한 WLC 그룹 필터는 Radio 탭에서 지원됩니다. 전체 WLC 기준으로 이동했습니다.");
    return;
  }
  Object.assign(obsHubState,{band:"",freshness:"",risk_status:"",quickRadio:""});
  jumpObservation(kind);
}
function jumpObservation(kind,controller=boardFilters.controller||""){
  obsHubState.tabQueries[observationKey()]=obsHubState.q;
  obsHubState.tab=["radios","ssids"].includes(kind)?"ap":kind;
  obsHubState.apSubView=["radios","ssids"].includes(kind)?kind:"physical";
  obsHubState.q="";obsHubState.tabQueries[kind]="";obsHubState.controller=controller;obsHubState.page=1;
  syncControllerScope(controller);
  clearDetail();
  if(view==="observations")renderObservationsHub($("content"));else navigate("observations");
}
function leaveNoc(){
  if(view!=="noc")return;
  navigate("overview");
  $("noc-mode").focus({preventScroll:true});
}
// Keep IDs and data in this document only. History records just the modal state.
let analysisReturn=null,analysisTarget=null;
const blockedBackground=new Set();
function setExpanded(expand){
  const detail=$("detail");
  if(detail.classList.contains("expanded")===expand)return;
  detail.classList.toggle("expanded",expand);
  if(expand)cancelDrawerResize();
  $("expand-detail").textContent=expand?"상세로 돌아가기":"전체 분석 열기";
  if(expand){
    if(!restoring){
      analysisTarget={kind:incidentPanel?"incident":selected?.kind||"radio",id:incidentPanel?.id||selected?.id,
        view,scope:boardFilters.controller||"",generation:sessionGeneration};
      history.pushState({...history.state,analysis:true},"");
    }
    detail.setAttribute("role","dialog");
    detail.setAttribute("aria-modal","true");
    for(let node=detail;node!==document.body;node=node.parentElement){
      for(const sibling of node.parentElement.children){
        if(sibling===node||sibling.inert||sibling.matches("dialog,script"))continue;
        sibling.inert=true;
        blockedBackground.add(sibling);
      }
    }
    if(!detail.contains(document.activeElement))$("close").focus({preventScroll:true});
  }else{
    detail.removeAttribute("role");
    detail.removeAttribute("aria-modal");
    for(const node of blockedBackground)node.inert=false;
    blockedBackground.clear();
    if(!restoring&&history.state?.analysis){
      // Programmatic navigation out of the panel must not leave a stale modal entry.
      rememberRoute(true);
    }
  }
}
function dismissExpanded(toDrawer){
  if(!$("detail").classList.contains("expanded")||!history.state?.analysis)return false;
  if(!analysisReturn){
    analysisReturn={toDrawer,view};
    history.back();
  }
  return true;
}

function renderServiceApMonitoring(c, data) {
  if(!data)return;
  const box=el("section");
  const controls=el("div",null,"panel-tools"), label=el("label","서비스 모니터링 WLC 그룹 ");
  box.append(controls);
  const select=el("select");
  select.dataset.focusKey="service-ap-group";
  select.append(new Option("전체 그룹", ""));
  for(const group of data.cluster_groups || [])select.append(new Option(group.name+" ("+group.controllers.length+"대)",group.id));
  select.value=data.selected_group || "";
  select.disabled=select.options.length<2;
  select.addEventListener("change",()=>{
    const group=select.value;
    resetApComparison();
    syncControllerScope("",false);
    if(group)boardFilters.cluster_group=group;
    renderOperatorRecent();
    trendCache=null;
    refresh(true);
  });
  label.append(select);controls.append(label);
  if(data.group_expected_wlcs!=null){
    controls.append(el("span","그룹 관측 WLC "+data.group_observed_wlcs+" / "+data.group_expected_wlcs));
  }
  c.prepend(box);
}
function updateBoard(content) {
  const active=document.activeElement, focusKey=active?.dataset.focusKey;
  const x=window.scrollX, y=window.scrollY;
  const scrollers=[...content.querySelectorAll(".table-wrap")];
  if(document.fullscreenElement)scrollers.push(document.fullscreenElement);
  const scrolls=scrollers.map(node=>[node,node.scrollLeft,node.scrollTop]);
  const next=el("div");
  renderBoard(next,true);
  const pins=content.querySelector("#operator-ap-pins");
  if(pins)next.querySelector(".operator-summary")?.after(dom.retainedSlot(pins));
  dom.patchChildren(content,next);
  if(view==="overview"){syncOperatorPins();void loadOperatorPins();}
  if(focusKey&&!active.isConnected&&document.activeElement===document.body){
    Array.from(content.querySelectorAll("[data-focus-key]")).find(b=>b.dataset.focusKey===focusKey)?.focus({preventScroll:true});
  }
  for(const [node,left,top] of scrolls)if(node.isConnected&&(node.scrollLeft!==left||node.scrollTop!==top))node.scrollTo(left,top);
  if(window.scrollX!==x||window.scrollY!==y)window.scrollTo(x,y);
}

function renderBoard(c,patching=false) {
  if(!overviewData && (view!=="noc"||nocDetailed)){
    c.append(el("p",overviewError || "저장된 관측 조회 중",overviewError?"":"operator-initial-wait"));return;
  }
  if(view==="noc"&&!nocDetailed){
    const scope=JSON.stringify([sessionGeneration,boardFilters]);
    if(nocScope!==scope){nocPage=0;nocScope=scope;nocNext=performance.now()+10000;}
    nocPage=unified.operatorNocFrame(overviewData,Object.values(boardFilters).some(Boolean),nocPage).page;
    unified.renderView(c,view,overviewData,{
      limited:Object.values(boardFilters).some(Boolean),nocDetailed:()=>false,
      nocPage:()=>nocPage,nocPaused:()=>nocPaused,
      toggleNocPause:()=>{nocPaused=!nocPaused;nocNext=performance.now()+10000;render();}
    });
    syncNocClock();
    return;
  }
  const previousSparklines=overviewSparklines;
  overviewSparklines=new Map();
  const sparkScope=JSON.stringify([view,sessionGeneration,boardFilters]);
  unified.renderView(c,view,overviewData,{
    suspended:displayFrozen,
    navigate,radio:(id,controller)=>openRadio(id,boardFilters.cluster_group?controller||(overviewData.attention||[]).find(row=>row.id===id)?.controller||"":""),
    incident:openIncident,diagnostics:()=>openDiagnostics($("global-wlc").value||boardFilters.controller||""),diagnosticsFor:openDiagnostics,
    notify:notice,limited:Object.values(boardFilters).some(Boolean),
    hours:()=>trendHours,setHours:value=>{trendHours=value;saveViewPreference({hours:value});render();},
    trend:(target,hours,draft)=>{
      const key=JSON.stringify([sessionGeneration,target.id,target.controller,hours,boardFilters]);
      const host=patching&&boardTrendElement?.awqmRowKey===key?boardTrendElement:draft;
      host.awqmRowKey=key;host.awqmLiveHost=true;
      if(host!==draft)draft.replaceWith(dom.retainedSlot(host));
      boardTrendElement=host;
      void drawTrend(target,hours,host);
    },
    hourly:()=>{const host=operatorHourlyPanel();return patching?dom.retainedSlot(host):host;},
    apNote:radioId=>operatorApNoteBadge(overviewData?.operator_ap_note_ids?.[radioId]),
    rfEpisode:id=>openApDetail(id,24),
    miniTrend:row=>{
      const key=JSON.stringify([sparkScope,row.controller,row.id]);
      const currentStatus=overviewData.radio_observation?.controllers?.items?.find(item=>item.controller===row.controller);
      const observed={...row,controller_radio_status:currentStatus};
      const pane=previousSparklines.get(key)||operatorMiniTrend(observed,{row:true,
        valid:()=>overviewSparklines.has(key)});
      pane.awqmRowKey=key;pane.awqmLiveHost=true;
      pane._updateTarget(observed);
      overviewSparklines.set(key,pane);
      return patching?dom.retainedSlot(pane):pane;
    },
    expandedLoad:expandedLoadGroups,paused:()=>refreshPaused,togglePause:()=>{refreshPaused=!refreshPaused;render();if(!refreshPaused)refresh(true);},
    controller:(id,row,data)=>openWlcDetail(row,data),
    kpi:openBoardKpi,
    nocDetailed:()=>true,
    nocRfGroup:()=>nocRfGroupId,
    setNocRfGroup:gid=>{nocRfGroupId=gid||"";render();},
    overviewBand:boardRfBand,
    setOverviewBand:band=>{
      if(!["5GHz","2.4GHz"].includes(band)||boardRfBand===band)return;
      boardRfBand=band;refresh(true);
    },
    openRfRadio:(gid,token,band)=>openRfRadioDetail(gid,token,{band,preset:"24h"}),
    openRfGroup:(gid,preset="24h",band=boardRfBand)=>{
      rfViewState.groupId=gid||"";
      rfViewState.band=band;
      rfViewState.preset=preset||"24h";
      rfViewState.controller="";
      rfViewState.channel="";
      obsHubState.rfGroup=gid||"";obsHubState.rfGroupLabel="";
      jumpObservation("rf-cluster","");
    }
  });
  renderServiceApMonitoring(c, overviewData.service_ap_monitoring);
  if(overviewData.hang_summary_unavailable || overviewData.hang_write_unavailable){
    const section=el("section",null,"panel");
    section.append(el("h3","AP 행 의심·지속"),el("p",overviewData.hang_write_unavailable
      ?"새 AP 행 근거를 평가하거나 저장할 수 없습니다. 기존 이력과 저장 공간을 확인하세요."
      :"AP 행 집계를 읽을 수 없습니다. 관측 상태는 미확인입니다."));
    c.append(section);
  }else if(Array.isArray(overviewData.hang_groups)){
    const section=el("section",null,"panel");
    section.append(el("h3","AP 행 의심·지속"));
    const groups=overviewData.hang_groups;
    section.append(groups.length?table(["클러스터","의심·지속 AP","관측 AP","마지막 유효 관측 (KST)","사건"],groups.map(g=>[
      g.cluster_group||"그룹 미확인",g.suspected,g.observed,hangPanel.time(g.last_valid_utc),
      unified.button("사건 보기",()=>{incidentsHubState.tab="hang";incidentsHubState.hangGroup=g.cluster_group;navigate("incidents");})
    ])):el("p","확인된 MD에서 유효한 AP 관측을 기다립니다."));
    c.append(section);
  }
  if(!patching&&view==="overview"){syncOperatorPins();void loadOperatorPins();}
}
function render(){
  const focusKey=document.activeElement?.dataset.focusKey;
  const priorKey=lastFocus?.dataset?.focusKey;
  const action=renderContent();
  renderOperatorRecent();
  showOperatorCollection();
  syncOperatorScrollTop();
  if(priorKey&&!lastFocus.isConnected){
    lastFocus=Array.from($("content").querySelectorAll("[data-focus-key]")).find(b=>b.dataset.focusKey===priorKey)||null;
  }
  if(focusKey && document.activeElement===document.body){
    const target=Array.from($("content").querySelectorAll("[data-focus-key]")).find(control=>control.dataset.focusKey===focusKey);
    target?.focus({preventScroll:true});
  }
  return action;
}
function renderContent(){
  if(expired)return;
  const c=$("content");
  c.removeAttribute("data-operator-refreshing");c.replaceChildren();$("heading").textContent=names[view];
  if(unified && boardView(view)){renderBoard(c);return;}
  if(view==="observations"){return renderObservationsHub(c);}
  if(view==="diagnostics")return renderDiagnostics(diagScope);
  if(view==="settings")return showSettings(c);
  if(deviceSection(view))return;
  if(view==="operations"){
    const admin=$("role").textContent.trim()==="권한: admin";
    c.append(el("p","서비스가 관리하는 진단 이력과 보존 정책을 사용합니다."));
    c.append(serviceCommandPeriods());
    if(admin)c.append(operationsPanel());else c.append(el("p","서비스 수집 제어에는 관리자 권한이 필요합니다."));
    c.append(jobsPanel());
    return;
  }
  if(view==="results"){
    c.append(el("p","검색어 “"+(submittedSearch||"전체")+"” · WLC "+(submittedFilters.controller||"전체")+" · 대역 "+(submittedFilters.band==="unknown"?"미확인":(submittedFilters.band||"전체"))+" · 장애 이력은 최근 "+DEFAULT_OPERATIONS_HISTORY_DAYS+"일 기준"));
    const radioStatus={observed:"최근 관측",stale_or_unconfirmed:"오래됨 / 확인 불가"};
    const historyStatus={open:"미종료",closed:"종료 기록"};
    c.append(el("p","Radio 관측 상태: "+(radioStatus[submittedFilters.radioFreshness]||"전체")+
      " · Radio 정책 상태: "+(radioPolicyLabels[submittedFilters.radioRisk]||"전체")+
      " · 위험 이력 상태: "+(historyStatus[submittedFilters.incidentStatus]||"전체")+
      " · 각 상태 필터는 해당 결과 그룹에만 적용됩니다. 관측 및 이력 상태는 실제 서비스 정상/장애 판정이 아닙니다."));
    const end=Math.floor(Date.now()/1000)+1;
    if(submittedFilters.inventoryIp||submittedFilters.apGroup){
      c.append(el("p","입력한 AP 관리 IP·그룹과 정확히 일치하는 현재 관측된 Radio만 표시합니다."));
      searchGroup(c,"radios","AP / Radio",submittedSearch,end,submittedFilters);
    }else if(/^parent:/i.test(submittedSearch)){
      c.append(el("p","상위 Incident ID 정확히 일치하는 최초 하위 구성원만 검색합니다. 정상화·서비스 영향 판정은 별도입니다."));
      searchGroup(c,"incidents","공통 Incident 하위 장애 이력",submittedSearch,end,submittedFilters);
    }else{
      for(const [kind,title] of [["radios","AP / Radio"],["clients","사용자 단말"],["incidents","장애 이력"]]){
        searchGroup(c,kind,title,submittedSearch,end,submittedFilters);
      }
      if($("role").textContent.trim()==="권한: admin")c.append(associationPanel(submittedSearch,submittedFilters));
    }
    return;
  }
  if(view==="interest"){interestPanel(c);return;}
  if(listView(view))return renderIncidentsHub(c);
  if(view==="admin"){
    if($("role").textContent.trim()!=="권한: admin"){
      c.append(el("p","운영자는 내 예약 이력을 조회할 수 있습니다. 수집 제어와 정책 조회에는 관리자 계정이 필요합니다."),jobsPanel());return;
    }
    const b=el("button","관리자 상태 조회"),out=el("div");
    b.addEventListener("click",async()=>{
      try{
        const a=await request("/api/admin/status");
        if(expired||!out.isConnected)return;
        const certAlert={normal:"",warning:" · 30일 갱신 안내",urgent:" · 7일 이내 만료 임박",expired:" · 유효기간 만료"};
        out.replaceChildren(el("p","인증서 잔여 "+a.certificate_days+"일"+(certAlert[a.certificate_warning_level]??(a.certificate_warning?" · 갱신 확인 필요":""))),
          el("p","감사 기록 "+a.audit.events+"건 · 최근 "+kst(a.audit.last_event_at)),
          el("p","등록 계정 · 관리자 "+(a.configured_role_counts?.admin??"미확인")+"명 · 운영자 "+(a.configured_role_counts?.operator??"미확인")+"명"),
          el("p","단말 접속 이력 구성 "+(a.pseudonymous_association_history?"사용":"미구성")+" · 조회 시점에 WLC별 유효 범위를 확인합니다."),
          el("p","서비스 관리자가 계정별 역할을 관리합니다. 분석은 현재 수집한 자료를 기준으로 합니다."),
          maintenancePanel(a.maintenance),selectedHistoryCapacityPanel(a.selected_history_capacity));
      }catch(e){if(!expired)out.textContent="관리자 상태 조회 불가";}
    });
    c.append(b,out,associationPanel(),selectedHistoryPanel(),cl02HistoryPanel());return;
  }
  if(!snapshot){c.append(el("p","자료 확인 중"));return;}
  if(view==="overview"){const k=el("div",null,"kpis");k.append(metric("관측 WLC",snapshot.coherent_controllers==null?null:snapshot.coherent_controllers+" / "+snapshot.expected_controllers),metric("저장된 Radio",snapshot.inventory_radios),metric("현재 매핑 Radio",snapshot.mapped_radios),metric("활성 단말 관측",snapshot.active_clients));c.append(k,el("p","최근 게시: "+kst(snapshot.published_at)+" · "+(snapshot.available?"관측 자료 제공":"현재 관측 확인 불가")),clusterPanel(snapshot.cluster));}
}
async function refresh(force=false){
  if(expired||busy&&!force)return;
  if(view==="observations"){
    if(desktopHost && force)window.awqmRefreshDevices?.();
    if($("obs-hub")?.isConnected && obsHubState.reload)return obsHubState.reload(true,!force);
    return renderObservationsHub($("content"));
  }
  if(view==="diagnostics"){
    if(desktopHost && force)await window.awqmRefreshDevices?.();
    return renderDiagnostics(diagScope,false,!force);
  }
  if(listView(view)){
    if($("incidents-hub")?.isConnected && incidentsHubState.reload)return incidentsHubState.reload();
    return renderIncidentsHub($("content"));
  }
  if(deviceSection(view)){
    if(force){
      window.awqmRefreshDevices?.();
      if(view==="settings"&&settingsTab==="data")showSettings($("content"));
    }
    return;
  }
  const board=Boolean(unified && boardView(view));
  if(!board && view!=="overview"){if(force)render();return;}
  const params=scopeParams(boardFilters);
  if(board)applyMaintenanceScope(params);
  if(board&&operatorNotificationsReady())params.set("operator_notify","1");
  if(board&&boardRfBand!=="5GHz")params.set("rf_band",boardRfBand);
  if(!board){params.set("page",String(page));params.set("q",$("search").value || boardFilters.q || "");}
  const source=(board?"/api/operations/overview?":"/api/radios?")+params;
  // Keep one same-scope overview request in flight. One trailing manual
  // refresh preserves the user's click without competing with an auto-refresh.
  if(board && boardOverviewRequest?.serial===revision && boardOverviewRequest.source===source){
    if(force)boardOverviewRequest.manualPending=true;
    return;
  }
  const requestedDisplayEpoch=displayEpoch, noticeEpoch=operatorNotificationEpoch;
  const serial=++revision;
  const boardRequest=board?{source,serial,manualPending:false}:null;
  if(boardRequest)boardOverviewRequest=boardRequest;
  busy=true;
  const c=$("content");
  c.setAttribute("aria-busy","true");
  const first=board&&!overviewData&&!overviewError&&c.querySelector(".operator-initial-wait");
  const stopSkeleton=first?operatorSkeleton(c,()=>!expired&&serial===revision&&!overviewData):()=>{};
  c.toggleAttribute("data-operator-refreshing",Boolean(board&&overviewData&&!force));
  if(board&&overviewData&&!force)showOperatorCollection();
  try {
    const data=await request(source);
    if(serial!==revision||expired||(!force&&requestedDisplayEpoch!==displayEpoch))return;
    if(board){overviewData=data;overviewError="";syncGlobalWlcOptions(data.controllers||[]);updateScopeBar();}else snapshot=data;
    if($("last-published"))$("last-published").textContent="마지막 게시 "+kst(data.published_at)+" KST";
    const pubState=data.radio_observation?.publication;
    const unavailableDetail=pubState?.status==="storage_failed"?"저장 실패":"게시 지연";
    const unavailableReason=pubState?.reason && unified?.radioReasonLabel ? " ("+unified.radioReasonLabel(pubState.reason)+")" : "";
    notice(data.available?(data.paused?"수집 일시 중지 · 마지막 저장 관측":"저장된 관측 · 자동 평가와 현장 검증 상태를 구분해 표시합니다."):"최근 관측 확인 불가 · "+unavailableDetail+unavailableReason+" · 마지막 관측 시각을 확인하세요 (실제 장비 장애 판정 아님).");
    if(force&&view==="overview")operatorHourlyManual=true;
    if(board&&!force&&c.querySelector(".operator-summary,.operator-noc,.panel-heading"))updateBoard(c);
    else render();
    if(board){
      noteRenderedEvidence(data);
      if(noticeEpoch===operatorNotificationEpoch)checkOperatorNotifications(data,source);
    }
  }catch(error){
    if(serial!==revision||expired||(!force&&requestedDisplayEpoch!==displayEpoch))return;
    overviewError=error.status===403?"권한 부족 · 장비 설정을 연 Windows 계정이나 서비스 로그인 권한을 확인하세요.":"관측 조회 실패 · 연결을 확인하고 새로 고치세요.";
    notice(overviewError);
    overviewData=null;snapshot=null;
    if(board)resetOperatorNotifications();
    if($("last-published"))$("last-published").textContent="마지막 게시 미확인";
    if(board)render();else c.replaceChildren(el("p",overviewError));
  }finally{
    stopSkeleton();
    if(boardRequest && boardOverviewRequest===boardRequest)boardOverviewRequest=null;
    if(serial===revision){
      busy=false;
      c.setAttribute("aria-busy","false");
      c.removeAttribute("data-operator-refreshing");
      showOperatorCollection();
      if(boardRequest?.manualPending&&!expired)void refresh(true);
      else if(publicationPending)schedulePublicationRefresh();
    }
  }
}
function clearDetail(){
  clearTimeout(clientRefreshTimer);clientRefreshTimer=null;
  setExpanded(false);
  selected=null;incidentPanel=null;obsHubState.returnToAp=null;$("detail").hidden=true;$("detailBody").replaceChildren();
  syncPhysicalApSelection();
  cancelDrawerResize();
  if(apComparison.length===2&&!apComparisonCollapsed){apComparisonCollapsed=true;renderApComparison();}
}
function setLocation(v){
  if(unified){document.body.dataset.screen=v;$("current-location").textContent=names[v];}
  for(const b of $("nav").querySelectorAll("button")){
    if(b.dataset.view===(isSettings(v)||v==="diagnostics"?"settings":v==="noc"?"overview":v==="incidents"?"observations":v))b.setAttribute("aria-current","page");
    else b.removeAttribute("aria-current");
  }
  $("search").disabled=unified || v!=="overview";
  $("list-filter").hidden=$("search").disabled;
  if(unified){
    if($("global-search"))$("global-search").hidden=isSettings(v);
    if($("scope-note"))$("scope-note").textContent="";
    updateScopeBar();
    $("restore-target").hidden=!viewContext.get(v)?.target;
    $("settings-tabs").hidden=!isSettings(v);
    $("settings-advanced").hidden=!isSettings(v);
    if(!isSettings(v))$("settings-advanced").open=false;
    $("quality-pages").hidden=!["observations","incidents"].includes(v);
    for(const [key,target] of [["quality-observations","observations"],["quality-incidents","incidents"]]){
      if(v===target)$(key).setAttribute("aria-current","page");
      else $(key).removeAttribute("aria-current");
    }
    syncSettingsTabs();
    $("noc-mode").hidden=!boardView(v);
    $("noc-mode").textContent=v==="noc"?"나가기":"NOC 전체화면";
    const nocDetails=$("noc-detail-mode");
    nocDetails.hidden=v!=="noc";
    nocDetails.setAttribute("aria-pressed",String(v==="noc"&&nocDetailed));
    nocDetails.textContent=nocDetailed?"간단 보기":"관제 상세";
    window.awqmDevicePanel?.(v,settingsTab);
    showOperatorDisplay();
    renderOperatorMaintenance();
  }
}
function navigate(v,push=true,internal=false){
  if(expired||!Object.hasOwn(names,v))return;
  if(!internal&&isSettings(v))return selectSettings(({settings:"devices",operations:"collection",admin:"advanced"})[v],push);
  if(view===v)return;
  if(desktopHost&&isSettings(view)&&!isSettings(v)&&window.awqmConfirmDiscardDeviceEdits&&!window.awqmConfirmDiscardDeviceEdits())return;
  const sameBoard=boardView(v)&&boardView(view)&&overviewData;
  if(boardView(v)!==boardView(view)){resetOperatorNotifications();overviewSparklines.clear();}
  const afterExit=view==="noc"&&document.fullscreenElement
    ? document.exitFullscreen().catch(()=>{}) : null;
  const c=$("content");
  viewContext.set(view,{page,incidentPage,query:$("search").value,
    scroll:window.scrollY,tableScroll:Array.from(c.querySelectorAll(".table-wrap"),n=>[n.scrollLeft,n.scrollTop]),
    target:incidentPanel?{kind:"incident",id:incidentPanel.id}:selected?.id&&["radio","rf-radio","client","ap","diagnostics"].includes(selected.kind)?{kind:selected.kind,id:selected.id}:selected?.id&&!selected.kind?{kind:"radio",id:selected.id}:null});
  revision++;incidentVersion++;obsHubState.serial++;incidentsHubState.serial++;busy=false;clearDetail();resetApComparison();
  resetOperatorDisplay();
  if(view==="noc"||v==="noc")resetNocDisplay();
  refreshSearchClients=null;view=v;
  if(push)rememberRoute();
  const previous=viewContext.get(v);
  page=previous?.page||1;incidentPage=previous?.incidentPage||1;
  $("search").value=previous?.query||"";
  if(!deviceSection(v)&&!sameBoard)notice("");
  if(!sameBoard&&$("last-published"))$("last-published").textContent="";
  setLocation(v);
  snapshot=null;if(!sameBoard)overviewData=null;overviewError="";
  let action=render();
  if(boardView(v)&&!sameBoard){
    action=refresh(true);

  }
  if(unified){
    window.scrollTo(0,0);
    const visit=revision;
    if(previous)Promise.all([action,afterExit]).then(()=>{
      if(revision!==visit||view!==v)return;
      c.querySelectorAll(".table-wrap").forEach((n,i)=>{
        const offset=previous.tableScroll[i];
        if(offset){n.scrollLeft=offset[0];n.scrollTop=offset[1];}
      });
      window.scrollTo(0,previous.scroll);
      if(afterExit)requestAnimationFrame(()=>{
        if(revision===visit&&view===v)window.scrollTo(0,previous.scroll);
      });
    });
  }
}
if(unified)window.awqmNavigate=navigate;
if(desktopHost)window.awqmOpenWlcDiagnostics=openDiagnostics;
if(unified)window.awqmSyncRegisteredWlcs=slots=>syncGlobalWlcOptions(slots,{source:"devices"});
if(desktopHost)window.awqmDeviceScopeChanged=closed=>{
  if(expired)return;
  if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
  revision++;incidentVersion++;busy=false;
  resetOperatorDisplay();
  resetOperatorPins();
  resetOperatorMaintenance(true);
  resetOperatorNotifications(true);
  operatorPublicationRevision=null;
  overviewSparklines.clear();
  overviewData=null;operatorLocal=null;operatorRetry=null;trendCache=null;boardTrendElement=null;overviewError="";snapshot=null;
  showOperatorCollection();
  viewContext.clear();clearDetail();$("restore-target").hidden=true;
  if(closed){invalidate();return;}
  overviewWlcCatalog=[];deviceWlcCatalog=[];registeredWlcCatalog=[];
  $("global-wlc").replaceChildren(new Option("전체 WLC",""));
  clearObservationContext();resetRfViewState();diagScope="";diagCache=null;diagStatusFilter="all";analysisTarget=null;sessionGeneration++;interestSyncSeq++;interestTargets.clear();knownServerUnloaded=0;
  resetApComparison();boardFilters={};page=incidentPage=1;
  resetIncidentRFReview();
  submittedSearch="";submittedFilters={};refreshSearchClients=null;incidentCutoff=null;
  for(const key of ["search","global-query","global-wlc","global-band","global-radio-risk","global-radio-freshness","global-incident-status"])$(key).value="";
  if($("global-search-advanced"))$("global-search-advanced").open=false;
  updateScopeBar();
  if(detailRoute){notice("장비·계정 범위가 변경되었습니다. 목록에서 다시 조회하세요.");return;}
  if(view==="results"||view==="interest"){navigate("overview");return;}
  if(view==="observations"){obsHubState.page=1;obsHubState.controller="";obsHubState.ssidKind="all";obsHubState.ssidValue="";obsHubState.wlcOptions=[];renderObservationsHub($("content"));return;}
  if(listView(view)){incidentsHubState.serial++;incidentsHubState.targetId="";incidentsHubState.autoRun=false;renderIncidentsHub($("content"));return;}
  if(!deviceSection(view)){render();if(boardView(view))refresh(true);}
};
$("nav").addEventListener("click",e=>{const v=e.target.closest?.("button[data-view]")?.dataset.view || e.target.dataset.view;if(v==="diagnostics")openDiagnostics($("global-wlc").value);else if(v)navigate(v);});
$("interest-open").addEventListener("click",()=>navigate("interest"));
window.addEventListener("pagehide",()=>{interestTargets.clear();});
window.addEventListener("pageshow",event=>{if(event.persisted)location.reload();});
if($("role").textContent.trim()==="권한: admin"){
  for(const [id,title,limit] of [["inventory-ip","AP 관리 IP (정확히)",45],["inventory-group","AP 그룹 (정확히)",128]]){
    const label=el("label",title),input=el("input");input.id=id;input.maxLength=limit;input.autocomplete="off";
    label.append(input);$("global-search").querySelector(".global-filters").append(label);
  }
}
$("global-search").addEventListener("submit",event=>{
  event.preventDefault();
  const query=$("global-query").value.trim();
  const filters={controller:$("global-wlc").value.trim(),band:$("global-band").value,
    inventoryIp:$("inventory-ip")?.value.trim()||"",apGroup:$("inventory-group")?.value.trim()||"",
    radioFreshness:$("global-radio-freshness").value,radioRisk:$("global-radio-risk").value,incidentStatus:$("global-incident-status").value};
  if(expired||(!query&&!Object.values(filters).some(Boolean)))return;
  if(filters.controller&&!/^[A-Za-z0-9_.-]{1,64}$/.test(filters.controller)){
    notice("WLC ID 형식 확인 · 영문, 숫자, 점, 밑줄, 하이픈만 허용");return;
  }
  submittedFilters=filters;
  submittedSearch=query;
  if(view==="results"){clearDetail();render();}
  else navigate("results");
});
$("search").addEventListener("input",()=>{
  if(expired||$("search").disabled)return;
  clearDetail();page=1;
  if(view==="overview"){snapshot=null;render();refresh(true);}
});
function closeAndFocus(){
  clearDetail();
  if(lastFocus?.isConnected)lastFocus.focus({preventScroll:true});
  else $("nav").querySelector('[aria-current="page"]')?.focus();
}
$("close").addEventListener("click",()=>{if(!dismissExpanded(false))closeAndFocus();});
const operatorTourSteps=[
  ["전체 신호등","현황에서 관측된 WLC와 주의·위험 참고 대수를 확인하세요.",
    ".operator-summary-signals",'#nav [data-view="overview"]'],
  ["이상 AP 확인","후보 AP를 열면 상세 근거와 추세를 볼 수 있어요. 관측값은 실제 장애 판정과 다릅니다.",
    ".operator-summary-candidates button, #content [data-physical-ap]",'#nav [data-view="observations"]'],
  ["3줄 요약 복사","상세 화면의 ‘요약 복사’로 관측 요약만 공유할 수 있어요. 원문은 포함되지 않아요.",
    "#detailBody .operator-share-copy",'#nav [data-view="observations"]'],
  ["설정과 고급 진단","장비 등록과 화면 설정은 설정 메뉴에 있고, 상세 진단은 고급 영역에서 열 수 있어요.",
    '#nav [data-view="settings"]',"#operator-tour-open"],
];
let operatorTour=null,operatorTourFrame=0;
function positionOperatorTour(){
  const tour=operatorTour;
  if(!tour)return;
  const [title,body,preferred,fallback]=operatorTourSteps[tour.index];
  const shown=selector=>[...document.querySelectorAll(selector)].find(item=>{
    const r=item.getBoundingClientRect();
    return !!(r.width&&r.height&&r.bottom>0&&r.top<innerHeight&&r.right>0&&r.left<innerWidth);
  });
  const target=shown(preferred)||shown(fallback)||$("operator-tour-open");
  if(tour.target!==target){
    tour.target?.classList.remove("operator-tour-target");
    target?.classList.add("operator-tour-target");
    tour.target=target;
  }
  tour.title.textContent=(tour.index+1)+"/4 · "+title;
  tour.body.textContent=body;
  tour.back.disabled=tour.index===0;
  tour.next.textContent=tour.index===3?"완료":"다음";
  const r=target.getBoundingClientRect(), d=tour.dialog.getBoundingClientRect();
  let top=r.bottom+12;
  if(top+d.height>innerHeight-12)top=r.top-d.height-12;
  tour.dialog.style.left=Math.max(12,Math.min(r.left,innerWidth-d.width-12))+"px";
  tour.dialog.style.top=Math.max(12,Math.min(top,innerHeight-d.height-12))+"px";
}
function scheduleOperatorTour(){
  if(!operatorTour||operatorTourFrame)return;
  operatorTourFrame=requestAnimationFrame(()=>{operatorTourFrame=0;positionOperatorTour();});
}
function closeOperatorTour(restore=true){
  const tour=operatorTour;
  if(!tour)return;
  operatorTour=null;
  if(operatorTourFrame)cancelAnimationFrame(operatorTourFrame);
  operatorTourFrame=0;
  tour.observer.disconnect();
  tour.target?.classList.remove("operator-tour-target");
  tour.dialog.remove();
  window.removeEventListener("resize",scheduleOperatorTour);
  window.removeEventListener("scroll",scheduleOperatorTour,true);
  if(restore&&!expired)$("operator-tour-open").focus({preventScroll:true});
}
function startOperatorTour(){
  if(expired||detailRoute||operatorTour||document.querySelector("dialog[open]"))return;
  const dialog=el("dialog",null,"operator-tour"), title=el("h2"), body=el("p"), actions=el("div",null,"obs-detail-actions");
  dialog.id="operator-tour";title.id="operator-tour-step";
  dialog.setAttribute("aria-labelledby",title.id);
  title.setAttribute("aria-live","polite");
  const back=el("button","이전"), next=el("button","다음"), skip=el("button","건너뛰기");
  for(const control of [back,next,skip])control.type="button";
  back.onclick=()=>{if(operatorTour?.index>0){operatorTour.index--;positionOperatorTour();}};
  next.onclick=()=>{if(!operatorTour)return;if(operatorTour.index===3)closeOperatorTour();else{operatorTour.index++;positionOperatorTour();}};
  skip.onclick=()=>closeOperatorTour();
  const observer=new MutationObserver(scheduleOperatorTour);
  observer.observe($("content"),{childList:true,subtree:true});
  observer.observe($("detailBody"),{childList:true,subtree:true});
  operatorTour={index:0,dialog,title,body,back,next,observer,target:null};
  actions.append(back,next,skip);dialog.append(title,body,actions);
  document.body.append(dialog);
  dialog.show();
  positionOperatorTour();
  next.focus({preventScroll:true});
  window.addEventListener("resize",scheduleOperatorTour);
  window.addEventListener("scroll",scheduleOperatorTour,true);
}
$("operator-tour-open").onclick=startOperatorTour;
document.addEventListener("keydown",event=>{
  if(event.key==="Escape"&&operatorTour&&(!document.querySelector("dialog[open]:not(#operator-tour)")||
    operatorTour.dialog.contains(event.target))){
    event.preventDefault();closeOperatorTour();
  }
},true);
window.addEventListener("beforeprint",()=>{
  $("operator-print-title").textContent=expired?"AWQM · 로그인 필요":("AWQM · "+$("heading").textContent);
  $("operator-print-time").textContent="출력 시각 "+kst(Date.now()/1000)+" KST";
});
const drawerEdit="input,textarea,select,[contenteditable=true]";
let drawerPointerWasEditing=false;
document.addEventListener("pointerdown",event=>{
  drawerPointerWasEditing=$("detail").contains(document.activeElement)&&document.activeElement.matches(drawerEdit);
},true);
document.addEventListener("click",event=>{
  const edited=drawerPointerWasEditing;drawerPointerWasEditing=false;
  const detail=$("detail"), target=event.target;
  if(!unified||expired||detailRoute||detail.hidden||detail.classList.contains("expanded")||
     document.querySelector("dialog[open]")||edited||!event.detail||event.defaultPrevented||
     !target?.matches?.("#workspace,.workspace-body,.workspace-heading,#content,.obs-hub,.obs-hub-body")||
     String(window.getSelection()||""))return;
  closeAndFocus();
});
new MutationObserver(()=>{
  if(markedApButton && (!$("detail").hidden&&selected?.physical&&
     markedApButton.dataset.physicalAp===selected.id))return;
  syncPhysicalApSelection();
}).observe($("detailBody"),{childList:true});

if(unified){
  $("refresh").addEventListener("click",()=>refresh(true));
  $("advanced-diagnostics").addEventListener("click",()=>openDiagnostics(boardFilters.controller||""));
  $("quality-observations").addEventListener("click",()=>navigate("observations"));
  $("quality-incidents").addEventListener("click",()=>navigate("incidents"));
  $("settings-advanced").addEventListener("click",e=>{
    const tab=e.target.closest?.("[data-settings-tab]")?.dataset.settingsTab;
    if(tab)selectSettings(tab);
  });
  $("global-wlc").addEventListener("change",()=>{
    if(expired)return;
    const controller=$("global-wlc").value;
    if(view==="observations"){
      syncControllerScope(controller);
      if(observationKey()==="rf-cluster"){
        rfViewState.controller=controller;
        if(controller){
          const match=(rfViewState.groupsData?.groups||[]).find(g=>(g.member_slots||[]).includes(controller));
          if(match&&rfViewState.groupId!==match.group){
            rfViewState.groupId=match.group;
            rfViewState.channel="";
          }
        }
        rfViewState.lastRanking=null;
        rfViewState.fetchedAt=0;
      }
      renderObservationsHub($("content"));
      return;
    }
    applyScope({controller});
  });
  if($("clear-global-wlc"))$("clear-global-wlc").addEventListener("click",()=>{
    if(expired)return;
    applyScope({controller:""});
  });
  $("restore-target").addEventListener("click",()=>{
    const previous=viewContext.get(view)?.target;
    if(previous)({radio:openRadio,"rf-radio":id=>{const [g,t]=id.split("/");if(g&&t)openRfRadioDetail(g,t);},client:openClient,incident:openIncident,ap:openApDetail,diagnostics:id=>openDiagnostics(id==="all"?"":id)})[previous.kind]?.(previous.id);
  });
  document.querySelector(".skip-link").addEventListener("click",e=>{e.preventDefault();$("workspace").focus();});
  document.addEventListener("focusin",e=>{if($("detail").hidden)lastFocus=e.target;});
  $("settings-tabs").addEventListener("click",e=>selectSettings(e.target.dataset.settingsTab));
  bindTablistKeys($("settings-tabs"));
  $("expand-detail").onclick=()=>{
    if(!dismissExpanded(true))setExpanded(true);
  };
  $("noc-detail-mode").onclick=toggleNocDetail;
  $("noc-mode").onclick=()=>{
    if(view==="noc")return leaveNoc();
    navigate("noc");
    const target=document.querySelector(".workspace-body");
    target.requestFullscreen?.().catch(()=>{if(view==="noc")notice("전체 화면 권한이 없어 창 안에서 NOC 모드를 사용합니다.");});
  };
  document.addEventListener("keydown",e=>{
    if(e.defaultPrevented||document.querySelector("dialog[open]")||detailRoute)return;
    if(e.key==="Tab"&&$("detail").classList.contains("expanded")){
      const controls=Array.from($("detail").querySelectorAll("a[href],button,input,select,textarea,summary,[tabindex]"))
        .filter(n=>n.tabIndex>=0&&!n.matches(":disabled")&&n.getClientRects().length);
      const edge=e.shiftKey?controls[0]:controls.at(-1);
      if(document.activeElement===edge){
        e.preventDefault();
        (e.shiftKey?controls.at(-1):controls[0])?.focus();
      }
      return;
    }
    if(e.key!=="Escape")return;
    if(!$("detail").hidden){e.preventDefault();if(!dismissExpanded(false))closeAndFocus();}
    else if(view==="noc")leaveNoc();
  });
  window.addEventListener("popstate",e=>{
    if(expired||detailRoute||!Object.hasOwn(names,e.state?.awqm))return;
    restoring=true;
    try{
      const pending=analysisReturn;
      analysisReturn=null;
      if($("detail").classList.contains("expanded")&&!e.state.analysis){
        setExpanded(false);
        if(pending?.toDrawer&&pending.view===view)$("expand-detail").focus({preventScroll:true});
        else closeAndFocus();
        if(view===e.state.awqm)return;
      }
      if(e.state.analysis&&view===e.state.awqm){
        const target=analysisTarget;
        if(target?.id&&target.view===view&&target.generation===sessionGeneration&&target.scope===(boardFilters.controller||"")){
          const reopen={incident:openIncident,radio:openRadio,"rf-radio":id=>{const [g,t]=id.split("/");if(g&&t)openRfRadioDetail(g,t);},ap:openApDetail,client:openClient}[target.kind];
          if(reopen)reopen(target.id);
          if(!$("detail").hidden)setExpanded(true);
          return;
        }
      }
      if(isSettings(e.state.awqm))selectSettings(e.state.tab,false);
      else navigate(e.state.awqm,false);
    }finally{restoring=false;}
  });
  new MutationObserver(()=>{
    $("expand-detail").hidden=Boolean(detailRoute)||selected?.kind==="wlc";
    if(!$("detail").hidden&&!detailRoute)$("close").focus({preventScroll:true});
  })
    .observe($("detail"),{attributes:true,attributeFilter:["hidden"]});
  document.addEventListener("fullscreenchange",()=>{if(view==="noc"&&!expired){if(!document.fullscreenElement)leaveNoc();else render();}});
}
async function showDetailPage(kind,id,extra){
  view="detail";
  document.body.classList.add("detail-page");
  const title={radio:"Radio 관측 상세","rf-radio":"클러스터 RF Radio 상세",client:"단말 관측 상세",incident:"위험 이력 상세"}[kind];
  $("heading").textContent=title;
  document.title=title+" · AWQM";
  $("detail").hidden=false;
  const out=$("detailBody");
  out.replaceChildren(el("p","상세 정보 조회 중"));
  if(kind==="incident"){
    await openIncident(id);
  }else if(kind==="client"){
    await openClient(id);
  }else if(kind==="rf-radio"){
    await openRfRadioDetail(id,extra);
  }else{
    await openRadio(id);
  }
  if(!expired&&!out.querySelector("a[data-detail-return]"))out.append(detailLink(kind,kind==="rf-radio"?id+"/"+extra:id));
}
window.addEventListener("hashchange",()=>location.reload());
function closeUpdates(){
  if(publicationTimer!==null){clearTimeout(publicationTimer);publicationTimer=null;}
  publicationPending=false;
  if(updateTimer!==null){clearTimeout(updateTimer);updateTimer=null;}
  if(updateSocket){const s=updateSocket;updateSocket=null;try{s.close();}catch(e){}}
}
function schedulePublicationRefresh(){
  publicationPending=true;
  if(expired||document.hidden||busy||publicationTimer!==null)return;
  publicationTimer=setTimeout(()=>{
    publicationTimer=null;
    if(busy)return;
    publicationPending=false;
    automaticRefresh(true);
  },120);
}
function operatorDisplaySupported(){
  return Boolean(unified&&!expired&&!detailRoute&&(boardView(view)||
    (view==="observations"&&["ap","wlc"].includes(obsHubState.tab))));
}
function showOperatorDisplay(){
  const control=$("operator-display-freeze"),pending=$("operator-apply-update"),warning=$("operator-display-stale");
  if(!control||!pending||!warning)return;
  const supported=operatorDisplaySupported();
  control.hidden=!supported;
  control.setAttribute("aria-pressed",String(supported&&displayFrozen));
  if(displayFrozen)$("content").querySelectorAll(".awqm-row-flash").forEach(row=>row.classList.remove("awqm-row-flash"));
  const label=displayFrozen?"화면 고정 해제":"화면 고정";
  if(control.textContent!==label)control.textContent=label;
  pending.hidden=!(supported&&displayFrozen&&displayUpdatePending);
  const age=supported?unified.operatorDisplayFreshness(renderedEvidenceAt,renderedCadence):{stale:false};
  warning.hidden=!age.stale;
  const text=age.stale?age.minutes+"분 전 화면 데이터입니다 ("+(displayFrozen?"화면 고정 중":"자동 갱신 지연 중")+")":"";
  if($("operator-display-age").textContent!==text)$("operator-display-age").textContent=text;
  if(view==="overview"&&overviewData?.operator_quiet){
    const quiet=$("content").querySelector(".operator-quiet-summary");
    if(quiet)quiet.hidden=age.stale||!unified.operatorQuietSummary(overviewData,Object.values(boardFilters).some(Boolean),displayFrozen);
  }
}
function resetOperatorDisplay(){
  displayEpoch++;
  displayFrozen=displayUpdatePending=false;
  renderedEvidenceAt=renderedCadence=null;
  showOperatorDisplay();
}
function noteRenderedEvidence(data){
  if(!operatorDisplaySupported()||data?.available===false||!Number.isFinite(data?.published_at))return;
  const now=Date.now()/1000;
  const sane=at=>Number.isFinite(at)&&at>0&&at<=now;
  if(!sane(data.published_at))return;
  const controllers=data.radio_observation?.controllers?.items||[];
  const epochs=controllers.map(row=>row.last_radio_success_at).filter(sane);
  if(!epochs.length)for(const row of data.rows||[]){
    const at=row.observed_at;
    if((row.display_fresh===true||row.observation_status==="observed"||row.freshness==="observed")&&sane(at))
      epochs.push(at);
  }
  // A newly published envelope without a measurement isn't fresh evidence.
  if(!epochs.length)return;
  renderedEvidenceAt=Math.min(data.published_at,Math.max(...epochs));
  const periods=controllers.map(row=>row.scheduled_radio_interval).filter(i=>Number.isFinite(i)&&i>0&&i<=3600);
  renderedCadence=desktopHost&&Number.isFinite(operatorLocal?.interval)?operatorLocal.interval:
    periods.length?Math.max(...periods):null;
  showOperatorDisplay();
}
function noteOperatorPublication(frame, streamRestart=false){
  if(frame?.type!=="publication"||!Number.isSafeInteger(frame.revision)||frame.revision<0||
     typeof frame.available!=="boolean")return;
  if(!streamRestart&&operatorPublicationRevision!==null&&frame.revision<operatorPublicationRevision)return;
  if(displayFrozen&&frame.available&&operatorPublicationRevision!==null&&frame.revision>operatorPublicationRevision){
    displayUpdatePending=true;
    showOperatorDisplay();
  }
  operatorPublicationRevision=frame.revision;
}
function noteOperatorLocalSnapshot(value){
  const controller=boardFilters.controller || (view==="observations"?obsHubState.controller:"");
  const stamp=local=>Math.max(0,...(local?.slots||[]).filter(s=>s.running&&!s.stale&&
    (!controller||s.id===controller)&&Number.isFinite(s.observed_at)&&s.observed_at<=Date.now()/1000
  ).map(s=>s.observed_at));
  if(displayFrozen&&stamp(value)>stamp(operatorLocal)){
    displayUpdatePending=true;
    showOperatorDisplay();
  }
}
function refreshOperatorDisplay(){
  if(!operatorDisplaySupported())return;
  displayUpdatePending=false;
  showOperatorDisplay();
  void refresh(true);
}
$("operator-display-freeze")?.addEventListener("click",()=>{
  if(!operatorDisplaySupported())return;
  displayFrozen=!displayFrozen;
  displayEpoch++;
  if(displayFrozen)showOperatorDisplay();
  else refreshOperatorDisplay();
});
$("operator-apply-update")?.addEventListener("click",refreshOperatorDisplay);
$("operator-stale-refresh")?.addEventListener("click",refreshOperatorDisplay);
function diagnosticsInteracting(out){
  const active=document.activeElement;
  return Boolean(out&&(out.querySelector("details[open]")||
    (out.contains(active)&&["INPUT","TEXTAREA","SELECT"].includes(active?.tagName))));
}
function automaticRefresh(committedPublication=false){
  if(expired||document.hidden||(!committedPublication&&Date.now()-lastAutomatic<4000))return;
  if(unified&&displayFrozen){
    // A display preference must not hold transient single-client detail past its grant.
    if(selected?.kind==="client")openClient(selected.id);
    return;
  }
  lastAutomatic=Date.now();
  if(selected?.kind==="client")openClient(selected.id);
  if(detailRoute){
    if(detailRoute[1]==="client")return;
    request("/api/publication").then(state=>{
      if(!expired)notice(state.available?"저장된 상세 정보 · 조회 시점 기준":"현재 수집 상태 확인 불가 · 저장된 상세 정보");
    }).catch(()=>{if(!expired)notice("현재 수집 상태 확인 불가");});
  }else if(view==="results"){if(refreshSearchClients)refreshSearchClients();}
  else if(view==="observations"){
    if($("obs-hub")?.querySelector('.obs-hub-body[aria-busy="true"]')){
      // The in-flight response can predate this publication. Its finally drains the flag.
      if(committedPublication)publicationPending=true;
      return;
    }
    refresh();
  }else if(view==="diagnostics"){
    if($("detail").hidden&&!diagnosticsInteracting($("content")))refresh();
  }else if(listView(view)){
    const editing=$("incidents-hub")?.contains(document.activeElement)&&["INPUT","TEXTAREA","SELECT"].includes(document.activeElement?.tagName);
    if($("detail").hidden&&incidentsHubState.tab!=="manual"&&!editing)refresh();
  }else if(!deviceSection(view)&&(!unified||boardView(view)&&(!refreshPaused||view!=="noc")))refresh();
}
function setWsStatus(text){const n=$("ws-status");if(n)n.textContent="실시간 갱신: "+text;}
function syncOperatorScrollTop(){
  const button=$("operator-scroll-top");
  if(!button)return;
  if(!operatorTableScroller?.isConnected)operatorTableScroller=null;
  const root=document.scrollingElement;
  const list=view==="observations"||view==="incidents";
  button.hidden=expired||!list||((operatorTableScroller?.scrollTop||0)<400&&(root?.scrollTop||0)<400);
}
document.addEventListener("scroll",event=>{
  if(event.target instanceof HTMLElement && event.target.matches("#content .table-wrap"))operatorTableScroller=event.target;
  if(operatorScrollFrame)return;
  operatorScrollFrame=requestAnimationFrame(()=>{operatorScrollFrame=0;syncOperatorScrollTop();});
},{capture:true,passive:true});
$("operator-scroll-top")?.addEventListener("click",()=>{
  const wrap=operatorTableScroller?.isConnected&&operatorTableScroller.scrollTop>=400?operatorTableScroller:null;
  const focus=wrap?.querySelector("thead th:not([hidden])")||$("heading");
  if(focus){focus.tabIndex=-1;focus.focus({preventScroll:true});}
  (wrap||document.scrollingElement)?.scrollTo({
    top:0,behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"instant":"smooth",
  });
});
function showOperatorTab(collection){
  const icon=$("operator-browser-icon");
  if(!icon||detailRoute||!unified)return;
  const data = expired ? null : overviewData;
  const state=expired?{title:"로그인 필요 · AWQM",tone:"unknown"}:unified.operatorTabState(data,collection);
  if(document.title!==state.title)document.title=state.title;
  const path={good:"/tab-good.svg",warn:"/tab-warn.svg",bad:"/tab-bad.svg"}[state.tone]||"/app.ico";
  if(icon.getAttribute("href")!==path)icon.setAttribute("href",path);
}
function showOperatorCollection(){
  const badge=$("operator-collection-status"), banner=$("operator-collection-alert");
  if(!badge||!banner||!unified)return;
  const status=expired?{caption:"수집 상태 미확인",tone:"",issues:[]}
    : unified.operatorCollectionStatus(overviewData,operatorLocal,desktopHost);
  showOperatorTab(status);
  const content=$("content");
  const refreshing=!expired&&!displayFrozen&&(
    view==="observations"&&!!content?.querySelector("[data-operator-refreshing]")||
    boardView(view)&&content?.hasAttribute("data-operator-refreshing"));
  const caption=refreshing&&!["warn","bad"].includes(status.tone)?status.caption+" · 화면 갱신 중…":status.caption;
  if(badge.textContent!==caption)badge.textContent=caption;
  if(badge.dataset.tone!==status.tone)badge.dataset.tone=status.tone;
  const key=JSON.stringify([status.issues,operatorRetry?.id||""]);
  if(key===operatorAlertKey)return;
  operatorAlertKey=key;
  banner.hidden=!status.issues.length;
  banner.replaceChildren();
  if(banner.hidden)return;
  const summary=el("strong","수집 연결 확인 필요 · 실제 WLC 장애 판정 아님");
  banner.append(summary);
  const list=el("ul");
  for(const issue of status.issues.slice(0,4)){
    const li=el("li",issue.id+" · "+(issue.reconnecting?"기존 재연결 진행 중":"수집 연결 끊김")+
      " · 마지막 성공 "+unified.time(issue.last));
    if(issue.canRetry && window.awqmDiagnosticsHelpers?.retryCollection){
      const b=el("button",operatorRetry?.id===issue.id?"재연결 요청 중":"지금 다시 연결");
      b.type="button";b.disabled=Boolean(operatorRetry);
      b.setAttribute("aria-label","지금 다시 연결: "+issue.id);
      b.onclick=async()=>{
        const generation=sessionGeneration;
        if(expired||operatorRetry||!unified.operatorCollectionStatus(overviewData,operatorLocal,true)
          .issues.some(entry=>entry.id===issue.id&&entry.canRetry))return;
        const retry={id:issue.id};operatorRetry=retry;
        showOperatorCollection();
        try{
          const result=await window.awqmDiagnosticsHelpers.retryCollection(issue.id);
          if(!expired&&generation===sessionGeneration){
            const messages={requested:"재수집을 요청했습니다. 성공은 새 수집 결과로 확인합니다.",
              collecting:"이미 이 WLC를 수집 중입니다.",scheduled:"다음 정기 수집을 기다립니다.",
              existing_retry:"기존 재연결이 진행 중입니다."};
            notice(messages[result.status]||"수집 상태를 다시 확인합니다.");
            await window.awqmRefreshDevices?.();
          }
        }catch{
          if(!expired&&generation===sessionGeneration)notice("재연결을 요청하지 못했습니다. 수집 진단에서 상태를 확인하세요.");
        }finally{
          if(operatorRetry===retry)operatorRetry=null;
          showOperatorCollection();
        }
      };
      li.append(" ",b);
    }
    list.append(li);
  }
  banner.append(list);
  if(status.issues.length>4)banner.append(el("p","이외 "+(status.issues.length-4)+"대 · 수집 진단에서 전체 확인"));
  if(!desktopHost){
    const refreshButton=el("button","수집 상태 새로 고침");
    refreshButton.type="button";
    refreshButton.onclick=()=>{if(boardView(view))void refresh(true);else navigate("overview");};
    banner.append(refreshButton);
  }
}
if(desktopHost)window.awqmOperatorLocalCollection=value=>{
  noteOperatorLocalSnapshot(value);operatorLocal=value;showOperatorCollection();
};
setInterval(()=>{
  if(!document.hidden)showOperatorCollection();
  else showOperatorTab(null); // expire a stale display without keeping a hidden session active
},1000);
const themeOrder=["system","dark","light"],themeLabels={system:"시스템",dark:"다크",light:"라이트"};
let themeMode="dark";
const displayChanges=new Map();
const prefScope=desktopHost?"desktop":document.body.dataset.preferenceScope;
const themeKey="awqm-theme-v3-"+prefScope, menuKey="awqm-menu-v3-"+prefScope;
function readLocal(key){try{return localStorage.getItem(key);}catch{return null;}}
const viewPrefsKey=unified?.operatorViewPrefsKey(prefScope,desktopHost?"desktop":
  $("role")?.textContent.trim().split(" ").at(-1));
function readViewPreferences(){
  if(!viewPrefsKey)return {};
  try{
    const serialized=readLocal(viewPrefsKey);
    if(serialized&&serialized.length<=512)return unified.operatorViewPrefs(JSON.parse(serialized));
  }catch{}
  return {};
}
const apNoteKey=viewPrefsKey?.replace("awqm_ui_prefs_v1-","awqm_ap_notes_v1-");
const recentApKey=viewPrefsKey?.replace("awqm_ui_prefs_v1-","awqm_recent_aps_v1-");
let apNotes=readOperatorApNotes();
let recentApIds=readOperatorRecent(),recentApLabels=new Map(),recentApScope=null,recentApLookup=null;
let recentApChecked=null,recentApEpoch=0;
function readOperatorApNotes(){
  if(!apNoteKey)return {};
  try{
    const value=readLocal(apNoteKey);
    if(value&&value.length<=12000)return unified.operatorApNotes(JSON.parse(value));
  }catch{}
  return {};
}
function readOperatorRecent(){
  if(!recentApKey)return [];
  try{
    const value=sessionStorage.getItem(recentApKey);
    if(value&&value.length<=256)return unified.operatorRecentAps(JSON.parse(value));
  }catch{}
  return [];
}
function saveOperatorRecent(){
  if(!recentApKey)return;
  try{
    if(recentApIds.length)sessionStorage.setItem(recentApKey,JSON.stringify(recentApIds));
    else sessionStorage.removeItem(recentApKey);
  }catch{} // In-memory chips still work when the browser blocks session storage.
}
function clearOperatorApContext(){
  resetApComparison();
  recentApEpoch++;recentApLookup=recentApChecked=recentApScope=null;
  recentApIds=[];recentApLabels.clear();saveOperatorRecent();
  const host=$("operator-recent-aps");
  if(host){host.replaceChildren();host.hidden=true;}
  if(expired)apNotes={};
}
function operatorApContextUsable(){
  return Boolean(viewPrefsKey&&!expired&&!detailRoute&&!document.body.dataset.sessionPending);
}
function operatorApNoteBadge(id){
  if(!operatorApContextUsable()||!unified.operatorApToken(id))return null;
  const icon=el("span","📝","operator-ap-note-icon");
  icon.dataset.operatorApNote=id;
  applyOperatorApNoteBadge(icon);
  return icon;
}
function applyOperatorApNoteBadge(icon){
  const note=apNotes[icon.dataset.operatorApNote];
  icon.hidden=!note;
  icon.title=note||"";
  if(note){icon.setAttribute("aria-label","현장 메모: "+note);icon.setAttribute("role","img");}
  else{icon.removeAttribute("aria-label");icon.removeAttribute("role");}
}
function operatorApNoteEditor(id,isCurrent){
  if(!operatorApContextUsable())return null;
  const form=el("form",null,"operator-ap-note-editor"), label=el("label","현장 메모 "),
    input=el("input"), clear=el("button","메모 지우기"), status=el("small","이 브라우저에만 저장됩니다. 비밀번호나 개인정보는 적지 마세요.");
  clear.type="button";input.type="text";input.maxLength=120;input.autocomplete="off";
  input.value=apNotes[id]||"";
  status.setAttribute("role","status");
  label.append(input);form.append(label,clear,status);
  let editVersion=0;
  input.addEventListener("input",()=>editVersion++);
  const commit=async value=>{
    if(!operatorApContextUsable()||!isCurrent()||!form.isConnected)return;
    const note=unified.operatorApNote(value);
    const initial=readOperatorApNotes()[id]||"";
    if(note===initial)return;
    const version=++editVersion;
    if(!await checkSession())return;
    if(!operatorApContextUsable()||!isCurrent()||!form.isConnected||version!==editVersion||
       unified.operatorApNote(input.value)!==note)return;
    const all=readOperatorApNotes();
    delete all[id];
    // Keep most recently saved entries, not arbitrary APs with a shared name.
    const next=unified.operatorApNotes(note?{[id]:note,...all}:all);
    try{localStorage.setItem(apNoteKey,JSON.stringify(next));}
    catch{status.textContent="이 브라우저에 메모를 저장하지 못했습니다.";return;}
    apNotes=next;input.value=note;
    status.textContent=note?"이 브라우저에 저장했어요.":"메모를 지웠어요.";
    document.querySelectorAll("[data-operator-ap-note]").forEach(applyOperatorApNoteBadge);
  };
  form.onsubmit=event=>{event.preventDefault();void commit(input.value);};
  input.onblur=event=>{if(event.relatedTarget!==clear)void commit(input.value);};
  clear.onclick=()=>{input.value="";void commit("");};
  return form;
}
function recentApController(){
  return boardFilters.cluster_group?null:(boardFilters.controller||"");
}
function rememberOperatorAp(detail){
  if(!operatorApContextUsable()||recentApController()===null||!detail.identity_verified||
     !unified.operatorApToken(detail.id)||typeof detail.ap_name!=="string")return;
  const scope=recentApController();
  if(recentApScope!==scope){recentApScope=scope;recentApLabels.clear();}
  recentApEpoch++;recentApLookup=null;recentApChecked=null;
  recentApIds=unified.operatorRecentAps([detail.id,...recentApIds]);
  recentApLabels.set(detail.id,detail.ap_name.slice(0,128));
  for(const id of recentApLabels.keys())if(!recentApIds.includes(id))recentApLabels.delete(id);
  saveOperatorRecent();renderOperatorRecent();
}
function renderOperatorRecent(){
  const host=$("operator-recent-aps");
  if(!host)return;
  const scope=recentApController();
  const active=operatorApContextUsable()&&scope!==null&&view!=="noc"&&!isSettings(view)&&view!=="diagnostics";
  if(scope!==recentApScope){
    recentApScope=scope;recentApLabels.clear();recentApEpoch++;recentApLookup=recentApChecked=null;
  }
  const visible=active?recentApIds.filter(id=>recentApLabels.has(id)):[];
  const key=JSON.stringify(visible.map(id=>[id,recentApLabels.get(id)]));
  if(host._recentKey!==key){
    host._recentKey=key;host.replaceChildren();
    if(visible.length){
      host.append(el("strong","최근 확인:"));
      for(const id of visible){
        const b=el("button",recentApLabels.get(id));
        b.type="button";
        b.onclick=()=>{if(operatorApContextUsable()&&recentApController()===scope)openApDetail(id);};
        host.append(b);
      }
      const clear=el("button","최근 확인 지우기");clear.type="button";
      clear.onclick=()=>{clearOperatorApContext();host._recentKey=null;};
      host.append(clear);
    }
  }
  host.hidden=!visible.length;
  if(!active||document.hidden||!recentApIds.length)return;
  const wanted=recentApIds.filter(id=>!recentApLabels.has(id));
  if(!wanted.length)return;
  const stamp=JSON.stringify([scope,wanted]);
  if(recentApLookup||recentApChecked===stamp)return;
  const epoch=recentApEpoch;
  const q=new URLSearchParams({recent:wanted.join(",")});
  if(scope)q.set("controller",scope);
  const pending=request("/api/observations/aps?"+q);recentApLookup=pending;
  pending.then(result=>{
    if(!operatorApContextUsable()||recentApController()!==scope||recentApEpoch!==epoch)return;
    recentApChecked=stamp;
    for(const row of (Array.isArray(result.rows)?result.rows:[])){
      if(wanted.includes(row?.id)&&typeof row.ap_name==="string"&&row.ap_name)
        recentApLabels.set(row.id,row.ap_name.slice(0,128));
    }
  }).catch(()=>{if(recentApEpoch===epoch)recentApChecked=stamp;}).finally(()=>{
    if(recentApLookup!==pending)return;
    recentApLookup=null;
    if(recentApEpoch===epoch&&recentApController()===scope&&operatorApContextUsable()&&!recentApIds.some(id=>
        !recentApLabels.has(id)&&!wanted.includes(id))){
      // Do not retry an unconfirmed/missing AP on every render or on tab focus.
      recentApChecked=JSON.stringify([scope,recentApIds.filter(id=>!recentApLabels.has(id))]);
      renderOperatorRecent();
    }
  });
}
window.addEventListener("storage",event=>{
  if(!operatorApContextUsable()||event.key!==apNoteKey)return;
  apNotes=readOperatorApNotes();
  document.querySelectorAll("[data-operator-ap-note]").forEach(applyOperatorApNoteBadge);
});

let uiViewPrefs=readViewPreferences();
const drawerResize=$("operator-drawer-resize");
const drawerWide=window.matchMedia("(min-width: 821px)");
let drawerWidth=420,drawerDrag=null,drawerAdjustEpoch=0;
function resizeDrawer(value){
  drawerWidth=Math.max(340,Math.min(680,Math.round(value)));
  document.documentElement.style.setProperty("--operator-drawer-width",drawerWidth+"px");
  drawerResize.setAttribute("aria-valuenow",String(drawerWidth));
}
function canResizeDrawer(){
  return !!(unified&&!expired&&!detailRoute&&drawerWide.matches&&!$("detail").hidden&&
    !$("detail").classList.contains("expanded"));
}
function finishDrawerResize(){
  const pointer=drawerDrag?.pointer;
  drawerDrag=null;
  document.body.classList.remove("operator-drawer-resizing");
  if(pointer!=null&&drawerResize.hasPointerCapture(pointer))drawerResize.releasePointerCapture(pointer);
}
function cancelDrawerResize(){
  if(!drawerDrag)return;
  resizeDrawer(drawerDrag.width);finishDrawerResize();
}
async function storeDrawerWidth(){
  const value=drawerWidth, ticket=++drawerAdjustEpoch;
  if(!desktopHost&&!await checkSession())return;
  if(expired||drawerAdjustEpoch!==ticket||drawerWidth!==value)return;
  saveViewPreference({drawerWidth:value});
}
drawerResize.addEventListener("pointerdown",event=>{
  if(event.button!==0||!event.isPrimary||!canResizeDrawer())return;
  event.preventDefault();
  drawerAdjustEpoch++;
  drawerDrag={pointer:event.pointerId,x:event.clientX,width:drawerWidth};
  drawerResize.setPointerCapture(event.pointerId);
  document.body.classList.add("operator-drawer-resizing");
});
drawerResize.addEventListener("pointermove",event=>{
  if(drawerDrag?.pointer===event.pointerId)
    resizeDrawer(drawerDrag.width+drawerDrag.x-event.clientX);
});
drawerResize.addEventListener("pointerup",event=>{
  if(drawerDrag?.pointer!==event.pointerId)return;
  finishDrawerResize();void storeDrawerWidth();
});
drawerResize.addEventListener("pointercancel",cancelDrawerResize);
drawerResize.addEventListener("lostpointercapture",cancelDrawerResize);
drawerWide.addEventListener("change",cancelDrawerResize);
drawerResize.addEventListener("dblclick",event=>{
  if(!canResizeDrawer())return;
  event.preventDefault();resizeDrawer(420);void storeDrawerWidth();
});
drawerResize.addEventListener("keydown",event=>{
  if(!canResizeDrawer()||!["ArrowLeft","ArrowRight","Home","End"].includes(event.key))return;
  event.preventDefault();
  resizeDrawer(event.key==="Home"?340:event.key==="End"?680:drawerWidth+(event.key==="ArrowLeft"?20:-20));
  void storeDrawerWidth();
});
resizeDrawer(uiViewPrefs.drawerWidth??420);
function saveViewPreference(changes){
  if(expired||!viewPrefsKey||document.body.dataset.sessionPending)return;
  const patch=unified.operatorViewPrefs(changes);
  // Detail pages can change appearance, but never replace the last main view.
  if(detailRoute)for(const key of Object.keys(patch))if(key!=="theme"&&key!=="font")delete patch[key];
  if(!Object.keys(patch).length)return;
  const latest=readViewPreferences();
  uiViewPrefs={...latest,...patch};
  if(Object.entries(patch).every(([key,value])=>latest[key]===value))return;
  try{localStorage.setItem(viewPrefsKey,JSON.stringify(uiViewPrefs));}
  catch{notice("이 브라우저에서는 화면 설정을 저장할 수 없습니다.");}
}
function applyFontScale(size){
  const scale=["sm","md","lg"].includes(size)?size:"md";
  document.documentElement.dataset.fontScale=scale;
  $("operator-font-scale").querySelectorAll("button").forEach(button=>{
    button.setAttribute("aria-pressed",String(button.dataset.scale===scale));
  });
}
for(const button of $("operator-font-scale").querySelectorAll("button")){
  button.onclick=()=>{if(!expired){applyFontScale(button.dataset.scale);saveViewPreference({font:button.dataset.scale});}};
}
function maintenanceStoreKey(){
  if(desktopHost)return "awqm-display-maintenance-v1-desktop";
  const role=$("role")?.textContent.trim();
  if(!/^[a-f0-9]{64}$/.test(prefScope||"")||!["권한: operator","권한: admin"].includes(role))return null;
  return "awqm-display-maintenance-v1-"+prefScope+"-"+role.split(" ").at(-1);
}
const operatorNoticeTracker=unified?.operatorNotificationTracker();
let operatorNotificationEpoch=0, activeOperatorNotice=null, requestingNoticePermission=false, mutedNoticeKey=null;
function operatorNoticeKey(){
  return maintenanceStoreKey()?.replace("awqm-display-maintenance-v1-","awqm-rf-notice-v1-");
}
function operatorNotificationsReady(){
  const key=operatorNoticeKey();
  return Boolean(key&&key!==mutedNoticeKey&&!expired&&!detailRoute&&!document.hidden&&!document.body.dataset.sessionPending&&
    typeof window.Notification==="function"&&window.Notification.permission==="granted"&&readLocal(key)==="true");
}
function resetOperatorNotifications(dropCooldown=false){
  operatorNotificationEpoch++;
  operatorNoticeTracker?.reset(dropCooldown);
  if(activeOperatorNotice){
    try{activeOperatorNotice.close();}catch{}
    activeOperatorNotice=null;
  }
}
function syncOperatorNotificationButton(){
  const button=$("operator-notification-toggle");
  if(!button)return;
  const supported=Boolean(unified&&!expired&&!detailRoute&&operatorNoticeKey()&&
    typeof window.Notification==="function"&&window.isSecureContext);
  const active=supported&&operatorNotificationsReady();
  button.hidden=!supported;
  button.setAttribute("aria-pressed",String(active));
  button.textContent=active?"🔔":"🔕";
  button.title=active?"RF 위험 알림 음소거":"RF 위험 알림 켜기 · 현황 화면";
}
function checkOperatorNotifications(data,scope){
  if(!operatorNoticeTracker||!operatorNotificationsReady())return;
  const added=operatorNoticeTracker.read(data?.operator_notification,scope);
  if(!added.length)return;
  try{
    activeOperatorNotice?.close();
    const notification=new window.Notification("[AWQM] 새 RF 위험 참고 관측",{
      body:"새 위험 참고 기준에 도달한 AP "+added.length+"대 · 상세 확인",
      tag:"awqm-rf-reference",
    });
    activeOperatorNotice=notification;
    const generation=sessionGeneration, epoch=operatorNotificationEpoch;
    notification.onclose=()=>{if(activeOperatorNotice===notification)activeOperatorNotice=null;};
    notification.onclick=async()=>{
      notification.close();
      window.focus();
      const valid=()=>!expired&&generation===sessionGeneration&&epoch===operatorNotificationEpoch;
      if(!valid()||!await checkSession(true)||!valid())return;
      // Re-open only through the existing authorized detail route; the OS
      // payload contains no AP identifiers, credentials, or measurements.
      if(overviewData?.operator_notification?.danger?.includes(added[0]))await openApDetail(added[0]);
    };
  }catch{/* Some native containers forbid OS notifications despite browser permission. */}
}
$("operator-notification-toggle")?.addEventListener("click",async()=>{
  const key=operatorNoticeKey();
  if(expired||!key||typeof window.Notification!=="function"||requestingNoticePermission)return;
  const generation=sessionGeneration;
  if(operatorNotificationsReady()){
    mutedNoticeKey=key;
    try{localStorage.removeItem(key);}catch{}
    resetOperatorNotifications(true);
  }else{
    requestingNoticePermission=true;
    try{
      const permission=window.Notification.permission==="default"?
        await window.Notification.requestPermission():window.Notification.permission;
      if(expired||generation!==sessionGeneration||key!==operatorNoticeKey())return;
      if(permission!=="granted"){notice("브라우저에서 알림을 허용하지 않았습니다.");return;}
      localStorage.setItem(key,"true");
      mutedNoticeKey=null;
      resetOperatorNotifications(true);
      if(boardView(view))void refresh(true); // seed only, never replay existing risks
    }catch{
      if(!expired)notice("이 브라우저에서 RF 위험 알림을 켤 수 없습니다.");
    }finally{requestingNoticePermission=false;}
  }
  syncOperatorNotificationButton();
});
window.addEventListener("storage",event=>{
  if(event.key&&event.key===operatorNoticeKey()){
    resetOperatorNotifications(true);
    syncOperatorNotificationButton();
  }
});
function resetOperatorMaintenance(removeSaved){
  clearTimeout(maintenanceTimer);maintenanceTimer=null;
  operatorMaintenance.clear();maintenanceLabels.clear();
  if(removeSaved){
    const key=maintenanceStoreKey();
    try{if(key)localStorage.removeItem(key);}catch{}
  }
  const panel=$("operator-maintenance");
  if(panel){panel.hidden=true;panel.open=false;delete panel.dataset.renderKey;$("operator-maintenance-list").replaceChildren();}
}
function maintenanceActive(id){return (operatorMaintenance.get(id)||0)>Date.now();}
function applyMaintenanceScope(params){
  const ids=[...operatorMaintenance.keys()].filter(maintenanceActive);
  if(ids.length)params.set("maintenance",ids.join(","));
}
function renderOperatorMaintenance(){
  const panel=$("operator-maintenance");
  if(!panel)return;
  const rows=[...operatorMaintenance].filter(([id])=>maintenanceActive(id));
  panel.hidden=expired||!rows.length||!["overview","observations","incidents"].includes(view);
  const key=JSON.stringify(rows.map(([id,at])=>[id,at,maintenanceLabels.get(id)]));
  if(panel.hidden||panel.dataset.renderKey===key)return;
  panel.dataset.renderKey=key;
  $("operator-maintenance-count").textContent="점검 중 "+rows.length+"대";
  $("operator-maintenance-list").replaceChildren(...rows.map(([id,at],i)=>{
    const item=el("li"),button=el("button","해제");
    button.type="button";
    button.onclick=()=>{if(!expired&&button.isConnected)setOperatorMaintenance(id,"off");};
    item.append(el("span",(maintenanceLabels.get(id)||"저장 AP "+(i+1))+" · "+maintenanceTime(at)+"까지"),button);
    return item;
  }));
}
function maintenanceTime(at){
  return new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",hour:"2-digit",minute:"2-digit",hourCycle:"h23"})
    .format(new Date(at));
}
function refreshMaintenanceViews(){
  if(!expired&&(boardView(view)||view==="observations"||view==="incidents"&&incidentsHubState.tab==="current"))
    void refresh(true);
}
function persistOperatorMaintenance(){
  const key=maintenanceStoreKey();
  try{if(key)localStorage.setItem(key,JSON.stringify([...operatorMaintenance]));}
  catch{if(!expired)notice("이 브라우저에서는 점검 표시를 다음 방문까지 저장할 수 없습니다.");}
}
function scheduleMaintenanceExpiry(){
  clearTimeout(maintenanceTimer);maintenanceTimer=null;
  if(expired||!operatorMaintenance.size)return;
  const wait=Math.max(0,Math.min(...operatorMaintenance.values())-Date.now());
  maintenanceTimer=setTimeout(()=>{
    if(expired)return;
    const updated=unified.activeMaintenance([...operatorMaintenance]);
    if(updated.size!==operatorMaintenance.size){
      operatorMaintenance=updated;
      resetOperatorNotifications();
      for(const id of maintenanceLabels.keys())if(!updated.has(id))maintenanceLabels.delete(id);
      persistOperatorMaintenance();
      renderOperatorMaintenance();
      if(!displayFrozen)refreshMaintenanceViews();
    }
    scheduleMaintenanceExpiry();
  },wait+20);
}
function setOperatorMaintenance(id,choice,label){
  if(expired||document.body.dataset.sessionPending||typeof id!=="string"||!/^[a-f0-9]{32}$/.test(id))return;
  operatorMaintenance=unified.activeMaintenance([...operatorMaintenance]);
  if(choice==="off"){operatorMaintenance.delete(id);maintenanceLabels.delete(id);}
  else{
    const until=unified.maintenanceDeadline(choice);
    if(!until)return;
    if(!operatorMaintenance.has(id)&&operatorMaintenance.size>=20){
      notice("점검 표시는 최대 20대까지입니다. 기존 표시를 먼저 해제하세요.");return;
    }
    operatorMaintenance.set(id,until);
    if(typeof label==="string")maintenanceLabels.set(id,label);
  }
  resetOperatorNotifications();
  persistOperatorMaintenance();
  renderOperatorMaintenance();
  scheduleMaintenanceExpiry();
  for(const field of document.querySelectorAll(".operator-maintenance-select")){
    if(field.dataset.maintenanceId===id)field.value="";
  }
  notice(choice==="off"?"이 AP의 화면 점검 표시를 해제했습니다.":"이 AP를 점검 중으로 표시합니다. 실제 수집과 정식 이력은 유지됩니다.");
  refreshMaintenanceViews();
}
function operatorMaintenanceControl(id,label){
  const wrap=el("label","점검 표시 "),select=selectOptions(
    ["","hour","today","off"],{"":maintenanceActive(id)?"점검 중 · 변경":"점검 중 숨김",hour:"1시간",today:"오늘 하루",off:"해제"},"");
  select.className="operator-maintenance-select";select.dataset.maintenanceId=id;
  select.setAttribute("aria-label","점검 중 숨김");
  select.onchange=()=>{
    if(select.value&&select.isConnected)setOperatorMaintenance(id,select.value,label);
    select.options[0].textContent=maintenanceActive(id)?"점검 중 · 변경":"점검 중 숨김";
  };
  wrap.append(select);
  return wrap;
}
function operatorMaintenanceBadge(id,label){
  if(typeof label==="string")maintenanceLabels.set(id,label);
  return el("span","점검 중 ("+maintenanceTime(operatorMaintenance.get(id))+"까지)","operator-maintenance-badge");
}
function loadOperatorMaintenance(){
  const key=maintenanceStoreKey();
  if(!key||!unified)return;
  try{operatorMaintenance=unified.activeMaintenance(JSON.parse(readLocal(key)||"[]"));}
  catch{operatorMaintenance=new Map();}
  scheduleMaintenanceExpiry();renderOperatorMaintenance();
}
function applyTheme(mode){
  themeMode=themeOrder.includes(mode)?mode:"dark";
  if(themeMode==="system")delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme=themeMode;
  $("theme-toggle").textContent="테마: "+themeLabels[themeMode];
  if($("display-theme"))$("display-theme").value=themeMode;
}
function applyCollapse(value){
  document.body.classList.toggle("compact-menu",value);
  $("menu-toggle").setAttribute("aria-expanded",String(!value));
  $("menu-toggle").setAttribute("aria-label",value?"메뉴 펼치기":"메뉴 접기");
}
async function saveDisplay(key,value){
  if(expired)return;
  const change=(displayChanges.get(key)||0)+1;
  displayChanges.set(key,change);
  if(!desktopHost && !await checkSession()){
    if(!expired)notice("세션을 확인할 수 없어 화면 설정을 저장하지 않았습니다.");
    return;
  }
  if(expired||displayChanges.get(key)!==change)return;
  if(key==="theme"||key==="apPageSize")saveViewPreference({[key]:value});
  else try{localStorage.setItem(menuKey,String(value));}catch{
    if(!desktopHost)notice("이 브라우저에서는 화면 설정을 저장할 수 없습니다.");
  }
  if(desktopHost)window.awqmDisplayPreferences.save({[key]:value}).catch(()=>{if(!expired)notice("사용자 프로필에 화면 설정을 저장하지 못했습니다.");});
}
function chooseTheme(mode){applyTheme(mode);saveDisplay("theme",themeMode);}
$("theme-toggle").onclick=()=>chooseTheme(themeOrder[(themeOrder.indexOf(themeMode)+1)%themeOrder.length]);
$("menu-toggle").onclick=()=>{
  const collapsed=!document.body.classList.contains("compact-menu");
  applyCollapse(collapsed);saveDisplay("collapsed",collapsed);
};
loadOperatorMaintenance();
syncOperatorNotificationButton();
applyTheme(uiViewPrefs.theme??readLocal(themeKey)??(desktopHost?readLocal("awqm-display-theme"):null));
applyFontScale(uiViewPrefs.font);
trendHours=uiViewPrefs.hours??1;
obsHubState.radioSort=uiViewPrefs.sort??"utilization";
obsHubState.areaGrouped=uiViewPrefs.areaGrouped===true;
applyCollapse(readLocal(menuKey)==="true");
if(desktopHost&&window.awqmDisplayPreferences){
  window.awqmDisplayPreferences.read().then(prefs=>{
    if(expired)return;
    if(!displayChanges.has("theme")&&!uiViewPrefs.theme&&prefs.theme)applyTheme(prefs.theme);
    if(!displayChanges.has("collapsed")&&typeof prefs.collapsed==="boolean")applyCollapse(prefs.collapsed);
    dom.setColumnStore(prefs.columns||{},columns=>window.awqmDisplayPreferences.save({columns}));
    if(!displayChanges.has("apPageSize")&&[25,50,100,200].includes(prefs.apPageSize)){
      uiViewPrefs.apPageSize=prefs.apPageSize;
      const select=$("obs-ap-page-size");
      if(select&&Number(select.value)!==prefs.apPageSize){
        select.value=String(prefs.apPageSize);obsHubState.page=1;void obsHubState.reload?.();
      }
    }
  }).catch(error=>{if(!expired&&!error.sessionClosed)notice("기존 화면 설정을 읽을 수 없습니다. 기본 표시를 사용합니다.");});
}
if(detailRoute)showDetailPage(detailRoute[1],detailRoute[2],detailRoute[3]);
else{
  const hash=location.hash.slice(1), sharedURL=new URLSearchParams(hash).has("share");
  const shared=sharedURL&&!desktopHost&&location.protocol==="https:"?unified.operatorReadShare(hash):null;
  const {view:initial,tab:oldTab}=shared||unified.operatorViewStart(
    sharedURL?"":hash,uiViewPrefs,desktopHost&&location.pathname==="/devices");
  if(shared?.view==="observations"){
    Object.assign(obsHubState,{band:shared.band||"",quickRadio:shared.quick||"",radioSort:shared.sort||"utilization",
      areaGrouped:shared.area===true,q:"",controller:"",areaId:"",areaChannel:null,rfGroup:"",ssidKind:"all"});
  }else if(shared?.view==="incidents"){
    Object.assign(incidentsHubState,{tab:shared.tab,candidateBand:shared.band||"",
      candidateMode:shared.quick||"all",candidateQuery:"",autoRun:false});
  }
  if(initial==="observations"&&["ap","wlc","client","physical","radios","ssids","rf-cluster"].includes(oldTab)){
    obsHubState.tab=["wlc","client","rf-cluster"].includes(oldTab)?oldTab:"ap";
    obsHubState.apSubView=["radios","ssids"].includes(oldTab)?oldTab:"physical";
  }
  const first=initial;
  if(first!=="overview")navigate(first,false);
  else{if(unified)setLocation(view);render();refresh();}
  rememberRoute(true);
}

function connectUpdates(){
  // A session has one event slot. Detail tabs retain the HTTPS fallback.
  if(desktopHost||detailRoute||expired||document.hidden||updateSocket||location.protocol!=="https:"||!("EventSource" in window))return;
  let s;
  try{s=new EventSource("/api/events/updates");}catch(e){setWsStatus("연결 불가");return;}
  updateSocket=s;lastPublication=null;setWsStatus("연결 중");
  s.addEventListener("open",()=>{if(updateSocket===s&&!expired)setWsStatus("연결됨");});
  s.addEventListener("message",e=>{
    if(updateSocket!==s||expired||typeof e.data!=="string"||e.data.length>256)return;
    try{
      const d=JSON.parse(e.data);
      if(d.type!=="publication"||!Number.isSafeInteger(d.revision)||d.revision<0||typeof d.available!=="boolean")return;
      lastSignal=Date.now();
      noteOperatorPublication(d,lastPublication===null);
      const key=d.revision+":"+d.available;
      if(key!==lastPublication){
        lastPublication=key;
        if(boardView(view)||view==="observations")schedulePublicationRefresh();
        else automaticRefresh();
      }
    }catch(e){}
  });
  s.addEventListener("error",()=>{
    if(updateSocket!==s)return;
    lastSignal=0;
    setWsStatus(expired?"세션 만료":document.hidden?"일시 중지":"재연결 대기");
    if(s.readyState===EventSource.CLOSED){
      updateSocket=null;
      if(!expired&&!document.hidden)updateTimer=setTimeout(()=>{updateTimer=null;connectUpdates();},3000);
    }
  });
}
if(!desktopHost && sessionView){
  // Notify only that credentials may have changed. No session material
  // or account identifiers are sent to other tabs or persisted here.
  const key="awqm-session-event";
  let channel;
  const receive=kind=>{if(kind==="logout")invalidate();else checkSession(true);};
  try{
    channel=new BroadcastChannel(key);
    channel.onmessage=event=>receive(event.data);
  }catch{}
  window.addEventListener("storage",e=>{
    if(e.key===key&&e.newValue)receive(e.newValue.split("/")[0]);
  });
  function announce(kind){
    if(channel)channel.postMessage(kind);
    else try{localStorage.setItem(key,kind+"/"+Date.now());}catch{}
  }
  document.querySelector(".service-signout")?.addEventListener("submit",()=>{
    clearOperatorApContext();
    announce("logout");
  });
  window.addEventListener("focus",()=>checkSession(true));
  announce("check");
}
document.addEventListener("visibilitychange",async()=>{
  if(expired)return;
  if(document.hidden){stopNocClock();resetOperatorNotifications();closeUpdates();setWsStatus("일시 중지");}
  else if(await checkSession(true)){
    syncNocClock();
    syncOperatorNotificationButton();
    lastSignal=0;lastAutomatic=0;
    showOperatorDisplay();
    const stale=operatorDisplaySupported()&&unified.operatorDisplayFreshness(renderedEvidenceAt,renderedCadence).stale;
    automaticRefresh(stale);
    connectUpdates();
  }
});
window.addEventListener("pagehide",()=>{stopNocClock();closeUpdates();});
window.addEventListener("pageshow",()=>syncNocClock());
if(desktopHost)setWsStatus("저장 관측 주기 조회");
async function showReleaseNotice(){
  try {
    let data;
    if(desktopHost){
      data=await window.awqmDisplayPreferences.releaseNotice();
    }else{
      const response=await hostFetch("/api/dashboard-release-notice",{
        method:"POST",cache:"no-store",
        body:new URLSearchParams({csrf:document.querySelector("input[name=csrf]").value})
      });
      if(!response.ok)return;
      data=await response.json();
    }
    if(expired||!Array.isArray(data.changes)||data.changes.length!==3)return;
    const card=el("section",null,"ui-panel"), list=el("ul"), dismiss=el("button","확인");
    card.setAttribute("aria-label","업데이트 변경사항");
    for(const change of data.changes)list.append(el("li",change));
    dismiss.type="button";
    dismiss.onclick=()=>card.remove();
    card.append(el("h3","AWQM "+data.version+"에서 바뀐 점"),list,dismiss);
    $("notice").before(card);
  } catch { /* The dashboard remains usable when its preference store is unavailable. */ }
}
showReleaseNotice();
connectUpdates();
// Independent fallback also enforces expiry/staleness during a stalled event stream.
setInterval(async()=>{
  if(expired||document.hidden)return;
  if(!desktopHost && sessionView && !await checkSession())return;
  showOperatorDisplay();
  if(Date.now()-lastSignal>12000){
    if(displayFrozen&&!desktopHost){
      if(!operatorPublicationProbe){
        const epoch=displayEpoch,generation=sessionGeneration;
        const pending=request("/api/publication");
        operatorPublicationProbe=pending;
        pending.then(frame=>{
          if(!expired&&displayEpoch===epoch&&sessionGeneration===generation)noteOperatorPublication(frame);
        }).catch(()=>{}).finally(()=>{if(operatorPublicationProbe===pending)operatorPublicationProbe=null;});
      }
    }else automaticRefresh();
  }
  if(!updateSocket&&updateTimer===null)connectUpdates();
},10000);

