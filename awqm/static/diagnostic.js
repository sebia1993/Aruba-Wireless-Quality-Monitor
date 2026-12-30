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
  const number=++checkNumber, linkNumber=++browserLinkSequence;
  if(conceal)document.body.dataset.sessionPending="true";
  let valid=false;
  try {
    const r = await fetch("/api/ui-session", {cache:"no-store", headers:{"X-AWQM-View":sessionView},
      signal:AbortSignal.timeout(5000)});
    if (r.status === 401 || r.status === 403) invalidate();
    valid=!expired && r.status === 204;
  } catch (error) {
    // Keep private content covered until a successful retry.
    if(!expired&&number===checkNumber&&browserTransportError(error)){
      browserLink.observe(linkNumber,"transport");showBrowserLink();
    }
  }
  if(!expired && number===checkNumber){
    if(valid)delete document.body.dataset.sessionPending;
    else document.body.dataset.sessionPending="true";
  }
  return valid && !expired;
}
window.awqmCheckSession = checkSession;
const boardView = v => ["overview","noc"].includes(v);
const listView = v => v==="observations" && Boolean($("incidents-hub"));
let overviewData=null, trendHours=1, lastFocus=null;
let overviewSparklines=new Map(), recentRecoveryScope=null, overviewHistoryEpoch=0;
let operatorTableScroller=null, operatorScrollFrame=0;
let operatorLocal=null, operatorAlertKey="", operatorRetry=null;
let displayEpoch=0;
let renderedEvidenceAt=null, renderedCadence=null, renderedRfGroup="";
let operatorActionUndo=null;
let boardOverviewRequest=null;
const viewContext = new Map();
const deviceSection = v => desktopHost && ["observations","settings","operations"].includes(v);
const dom = window.AwqmDiagnosticDom;
const {kst, scopeParams, el, table, metric, radioBoundaryLabel, portBoundaryLabel} = dom;
let boardFilters={}, overviewError="", overviewSource=null, refreshPaused=false, trendCache=null, boardTrendElement=null;
const expandedLoadGroups=new Set();
const collapsedWlcGroups=new Set();
const mmRoleHistory=new Map();
let boardRfBand="5GHz", overviewRfDetail=null;
const names={noc:"NOC 상황판",incidents:"AP 상태",observations:"AP 상태",settings:"환경 설정",diagnostics:"수집 진단",operations:"서비스 수집 및 작업 내역",overview:"현황",admin:"환경 설정",results:"통합 검색 결과",interest:"관심 대상",pinned:"내 관심 장비"};
let view="overview",page=1,snapshot=null,selected=null,busy=false,revision=0,expired=false,sessionGeneration=0;
const apDetailDrafts=new Map();
let updateSocket=null,updateTimer=null,lastSignal=0,lastAutomatic=0,lastPublication=null;
let publicationTimer=null,publicationPending=false,clientRefreshTimer=null;
const desktopDetail = desktopHost ? new URLSearchParams(location.hash.slice(1)).get("detail") : null;
const rawDetailHash = desktopDetail || location.hash.slice(1);
const detailRoute=/^(radio|incident|client)\/([0-9a-f]{32})$/.exec(rawDetailHash)
  || /^(rf-radio)\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/([0-9a-f]{32})$/i.exec(rawDetailHash);
let nocRfGroupId="", pendingOpenOverviewHistory=false;
let nocEvidenceMode=false,nocDetailed=false,nocPaused=false,nocAutoTurn=false,nocAutoIntervalMs=15000,nocPage=0,nocClock=null,nocNext=0,nocScope=null,kioskActive=false;
const kioskSlides=["risk","wlc","rf"], kioskSlideLabels=["현재 RF 확인 후보","WLC 수집 현황","클러스터 RF 요약"];
let kioskSlide=0;
function nocLiveClockText(){
  try{
    return new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",hour12:false,hour:"2-digit",minute:"2-digit",second:"2-digit"}).format(new Date());
  }catch{
    const d=new Date(), pad=n=>String(n).padStart(2,"0");
    return pad(d.getHours())+":"+pad(d.getMinutes())+":"+pad(d.getSeconds());
  }
}
function syncKioskRotation(){
  const controls=$("kiosk-rotation-controls");
  if(!controls)return;
  controls.hidden=expired||view!=="noc"||!kioskActive;
  const label=kioskSlideLabels[kioskSlide]+" ("+(kioskSlide+1)+"/"+kioskSlides.length+")";
  if($("kiosk-slide-status").textContent!==label)$("kiosk-slide-status").textContent=label;
}
function stepKioskSlide(){
  kioskSlide=(kioskSlide+1)%kioskSlides.length;
  syncKioskRotation();render();
}

function stopNocClock(){
  clearInterval(nocClock);nocClock=null;nocNext=0;
}
let nocFullscreen=false;
function resetNocDisplay(){
  nocFullscreen=false;
  stopNocClock();nocEvidenceMode=nocDetailed=nocPaused=nocAutoTurn=false;nocPage=0;nocScope=null;
  kioskSlide=0;syncKioskRotation();
  boardTrendElement=null;
  delete document.body.dataset.nocDetail;
}
function syncNocClock(){
  if(view!=="noc"||expired||document.hidden||nocDetailed){stopNocClock();return;}
  if(nocClock===null){
    nocNext=performance.now()+nocAutoIntervalMs;
    nocClock=setInterval(tickNoc,1000);
  }
}
function stepNocPage(delta){
  if(view!=="noc"||expired||nocDetailed||(kioskActive&&kioskSlide!==0))return false;
  const f=unified.operatorNocFrame(overviewData,Object.values(boardFilters).some(Boolean),nocPage,Date.now()/1000,nocEvidenceMode&&!kioskActive);
  if(f.pages<=1)return false;
  const next=Math.min(Math.max(f.page+delta,0),f.pages-1);
  if(next===f.page&&!nocAutoTurn)return false;
  nocPage=next;
  nocAutoTurn=false;
  nocNext=performance.now()+nocAutoIntervalMs;
  render();
  return true;
}
function tickNoc(){
  if(view!=="noc"||expired||document.hidden||nocDetailed){stopNocClock();return;}
  const now=performance.now();
  const clockText=nocLiveClockText();
  for(const node of document.querySelectorAll('[data-noc-live-clock="1"]')){
    if(node.textContent!==clockText)node.textContent=clockText;
  }
  if(kioskActive&&kioskSlide!==0)return;
  const root=$("content").querySelector(".operator-noc");
  if(!root)return;
  const f=unified.operatorNocFrame(overviewData,Object.values(boardFilters).some(Boolean),nocPage,Date.now()/1000,nocEvidenceMode&&!kioskActive);
  let next=f.page;
  if(nocAutoTurn&&!nocPaused&&!root.querySelector("details[open]")&&f.pages>1&&now>=nocNext){
    nocNext=now+nocAutoIntervalMs;
    next=(f.page+1)%f.pages;
  }
  nocPage=next;
  if(next!==Number(root.dataset.page)||f.state!==root.dataset.frame||f.pages!==Number(root.dataset.pages)||
     (f.listed||0)!==Number(root.dataset.listed))updateBoard($("content"));
}
document.addEventListener("keydown",ev=>{
  if(view!=="noc"||expired||nocDetailed)return;
  if(ev.metaKey||ev.ctrlKey||ev.altKey)return;
  const tag=ev.target?.tagName;
  if(tag==="INPUT"||tag==="SELECT"||tag==="TEXTAREA"||ev.target?.isContentEditable)return;
  if(document.querySelector("dialog[open]")||!$("detail")?.hidden)return;
  if(ev.key==="ArrowLeft"&&stepNocPage(-1))ev.preventDefault();
  else if(ev.key==="ArrowRight"&&stepNocPage(1))ev.preventDefault();
});
function toggleNocDetail(){
  if(view!=="noc"||expired)return;
  nocDetailed=!nocDetailed;
  document.body.dataset.nocDetail=String(nocDetailed);
  const btn=$("noc-detail-mode");
  btn.setAttribute("aria-pressed",String(nocDetailed));
  btn.textContent=nocDetailed?"간단 보기":"관제 상세";
  render();syncNocClock();
  // Simple NOC omits RF summaries. Load the detailed scope immediately.
  if(boardOverviewRequest){revision++;busy=false;}
  // Detailed -> compact also needs the current incident projection; the
  // detailed overview intentionally omits that separately scoped evidence.
  void refresh();
}
const rfViewState={groupId:"",band:"5GHz",preset:"24h",startInput:"",endInput:"",customStart:null,customEnd:null,top:10,order:"max",controller:"",channel:"",threshold:75,seq:0,groupsData:null,lastRanking:null,fetchedAt:0,lastPublishedAt:null,inFlightGroups:null};
function resetRfViewState(){
  nocRfGroupId="";
  Object.assign(rfViewState,{groupId:"",band:"5GHz",preset:"24h",startInput:"",endInput:"",customStart:null,customEnd:null,top:10,order:"max",controller:"",channel:"",threshold:75,seq:rfViewState.seq+1,groupsData:null,lastRanking:null,fetchedAt:0,lastPublishedAt:null,inFlightGroups:null,expandedRankingMetrics:undefined});
}
function noteIsOpen(root,key){
  return Boolean(root?.querySelector('[data-diagnostic-note="'+key+'"] > details[open]'));
}
function diagnosticNote(key,badge,summary,description,open=false){
  const note=el("div",null,"diagnostic-note");
  note.dataset.diagnosticNote=key;
  const details=el("details");
  details.open=open;
  details.append(el("summary",summary),el("p",description,"obs-legacy-note"));
  note.append(el("span",badge,"attention-badge"),details);
  return note;
}
function notice(s){
  if($("desktop-shutdown-status"))return;
  const banner=$("notice");
  if(banner.textContent===s)return;
  // The desktop status and the board refresh independently. When an
  // off-screen notice changes height, keep the open history at the same
  // viewport position before updateBoard snapshots the absolute scroll.
  const board=view==="overview"&&window.scrollY>0?$("content"):null;
  const before=board?.getBoundingClientRect().top;
  banner.textContent=s;
  if(board&&before<=0){
    const shift=board.getBoundingClientRect().top-before;
    if(Math.abs(shift)>1)window.scrollBy({top:shift,behavior:"instant"});
  }
}
function invalidate(){
  window.awqmCloseIncidentApSummary?.();
  clearPrivateClients();
  if(expired)return;
  expired=true;
  window.AwqmResetOfflineCreate?.();
  window.AwqmV15Panels?.clearCollectionDraft?.();
  resetOperatorReturnScope();
  closeOperatorTour(false);
  $("operator-shortcut-help")?.close();
  $("operator-daily-report")?.close();
  $("obs-down-dialog")?.close();
  $("operator-display-settings").hidden=true;
  $("display-options").replaceChildren();
  $("operator-display-reset-confirm")?.close();
  if($("operator-tour-open"))$("operator-tour-open").disabled=true;
  resetNocDisplay();kioskActive=false;delete document.body.dataset.kiosk;
  clearOperatorApContext();
  if($("noc-detail-mode"))$("noc-detail-mode").hidden=true;
  if(!desktopHost){
    delete document.body.dataset.sessionPending;
    delete $("role").dataset.role;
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
  sessionGeneration++;apDetailDrafts.clear();interestSyncSeq++;revision++;incidentVersion++;incidentsHubState.serial++;
  resetIncidentRFReview();
  resetOperatorPins();
  clearOperatorActionUndo("wlc-maintenance");
  resetOperatorNotifications(true);
  syncOperatorNotificationButton();
  clearObservationContext();resetRfViewState();expandedLoadGroups.clear();collapsedWlcGroups.clear();mmRoleHistory.clear();dom.clearColumnSession();closeUpdates();viewContext.clear();interestTargets.clear();
  clusterScopeCatalog=null;clusterScopeCatalogAt=0;clusterScopeCatalogRequest=null;
  knownServerUnloaded=0;boardFilters={};diagScope="";diagCache=null;diagStatusFilter="all";registeredWlcCatalog=[];deviceWlcCatalog=[];overviewWlcCatalog=[];
  resetOperatorDisplay();
  overviewSparklines.clear();
  overviewData=null;overviewRfDetail=null;operatorLocal=null;operatorRetry=null;trendCache=null;snapshot=null;selected=null;incidentPanel=null;lastFocus=null;
  submittedSearch="";submittedFilters={};refreshSearchClients=null;
  for(const id of ["search","global-query","inventory-ip","inventory-group","global-wlc","global-band","global-radio-freshness","global-radio-risk","global-incident-status"]){
    const field=$(id);if(field){field.value="";field.disabled=true;}
  }
  $("global-wlc").replaceChildren(new Option("전체 WLC",""));
  if($("awqm-settings-version"))$("awqm-settings-version").hidden=true;
  for(const id of ["scope-summary","scope-note","last-published","detailBody"])$(id).replaceChildren();
  overviewReview=null;
  for(const id of ["noc-mode","restore-target"]){
    const btn=$(id);if(btn)btn.disabled=true;
  }
  for(const id of ["scope-bar","clear-global-wlc","settings-tabs","settings-menu","detail"]){
    const node=$(id);if(node)node.hidden=true;
  }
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
const browserLink=unified.operatorBrowserLink();
let browserLinkSequence=0;
function browserReadRelated(path) {
  const endpoint=path.split("?",1)[0];
  return endpoint==="/api/operations/overview"||endpoint==="/api/publication"||
    endpoint==="/api/radios"||["wlcs","aps","ssids","clients"].some(key=>endpoint==="/api/observations/"+key);
}
function browserTransportError(error){
  return error?.status==null && ["TypeError","TimeoutError","AbortError"].includes(error?.name);
}
function showBrowserLink() {
  const banner=$("operator-browser-link-status");
  if(!banner)return;
  const state=expired?"unknown":browserLink.status();
  const text={
    checking:"브라우저와 수집기 연결을 확인하고 있습니다. 마지막 관측은 현재 상태가 아닙니다.",
    disconnected:"브라우저와 수집기 연결이 끊겼습니다. 자동으로 다시 확인합니다. 장비 장애 판정이 아닙니다.",
    recovered:"수집기 연결을 다시 확인했습니다.",
  }[state]||"";
  if(banner.textContent!==text)banner.textContent=text;
  banner.hidden=!text;
}
function primaryScopeSelected(){
  return Boolean(boardFilters.cluster_group||boardFilters.rf_group||boardFilters.management_area||boardFilters.service_scope);
}
function applyObservationScope(params){
  params.set("service_scope",boardFilters.service_scope||"all");
  if(boardFilters.rf_group)params.set("rf_group",boardFilters.rf_group);
  if(boardFilters.cluster_group)params.set("cluster_group",boardFilters.cluster_group);
  if(boardFilters.management_area)params.set("management_area",boardFilters.management_area);
  const controller=boardFilters.controller||obsHubState.controller;
  if(controller&&!params.has("controller"))params.set("controller",controller);
  return params;
}
const observationReads=new Set([
  "/api/observations/wlcs","/api/observations/aps","/api/observations/ap","/api/observations/ssids","/api/observations/clients",
  "/api/radios","/api/radio","/api/ap-radios","/api/neighbors","/api/client","/api/clients"
]);
const linkedReads=new Set([
  "/api/operations/overview","/api/observations/diagnostics","/api/history","/api/incidents","/api/incidents/as-of",
  "/api/incidents/targets","/api/incidents/cases",
  "/api/incidents/manual-investigation","/api/incident","/api/incident/summary","/api/incident/evidence",
  "/api/incident/report","/api/rf/groups","/api/rf/rankings","/api/rf/radio","/api/rf/hourly","/api/rf/export"
]);
function scopeRequestPath(path){
  const [route,query]=path.split("?",2), base=route.replace(/\.(csv|html|xlsx)$/,"");
  const current=observationReads.has(base);
  if(["/api/hang/incidents","/api/hang/detail","/api/hang/export"].includes(base)&&
     (primaryScopeSelected()||boardFilters.controller)){
    const params=new URLSearchParams(query);
    params.set("scope_service",boardFilters.service_scope||"all");
    if(boardFilters.management_area)params.set("scope_management_area",boardFilters.management_area);
    if(boardFilters.rf_group)params.set("scope_rf_group",boardFilters.rf_group);
    if(boardFilters.cluster_group)params.set("scope_display_group",boardFilters.cluster_group);
    if(boardFilters.controller)params.set("scope_controller",boardFilters.controller);
    return route+"?"+params;
  }
  if((primaryScopeSelected()||boardFilters.controller)&&
      (listView(view)&&["/api/ap-focus","/api/ap-focus/detail","/api/ap-availability"].includes(base)||
       (view==="overview"||view==="noc")&&base==="/api/ap-availability")){
    const params=new URLSearchParams(query);
    if(!params.get("controller"))params.delete("controller");
    return route+"?"+applyObservationScope(params);
  }
  const interestView=view==="interest"||view==="pinned";
  if(!(current&&(view==="observations"||interestView&&boardFilters.controller))&&
     !(primaryScopeSelected()&&(current||linkedReads.has(base))))return path;
  const params=applyObservationScope(new URLSearchParams(query));
  if(["/api/radio","/api/neighbors","/api/ap-radios"].includes(base)&&
     view==="observations"&&observationKey()==="radios"&&obsHubState.rfGroup&&!boardFilters.rf_group)params.set("rf_group",obsHubState.rfGroup);
  return route+"?"+params;
}
const request = path => readScoped(scopeRequestPath(path));
const readScoped = path => unified.guardRead("diagnostic:" + path, async signal=>{
  if(!browserReadRelated(path))return readJson(path,signal);
  const number=++browserLinkSequence,generation=sessionGeneration;
  try{
    const value=await readJson(path,signal);
    if(!expired&&generation===sessionGeneration){browserLink.observe(number,"success");showBrowserLink();}
    return value;
  }catch(error){
    if(!expired&&generation===sessionGeneration){
      browserLink.observe(number,browserTransportError(error)?"transport":
        (error?.status===401||error?.status===403?"denied":"server"));
      showBrowserLink();
    }
    throw error;
  }
});
const hangPanel = window.AwqmHangPanel({el,button:unified.button,table,read:request,hostFetch,active:()=>!expired});
let trayHangTarget=null;
const retentionReceipts={};
const retentionReceiptLabels={
  pending:"저장 확인 중",saved:"저장 확인 · 다시 저장할 필요 없음",
  retry:"기존 값 유지 확인 · 이 항목만 다시 시도",recheck:"저장 미확인 · 새로고침 후 이 항목만 다시 확인",
};
function renderRetentionReceipts(){
  const receipt=$("retention-save-receipt");
  if(!receipt)return;
  for(const [part,label] of [["radio","Radio 원시 이력"],["ap","AP 장애 데이터"]]){
    receipt.querySelector("[data-retention-part="+part+"]").textContent=label+" — "+
      (retentionReceiptLabels[retentionReceipts[part]?.state]||"이 화면에서 저장하지 않음");
  }
}
if(desktopHost)window.awqmRetentionReceipt=(part,state)=>{
  const generation=sessionGeneration, marker={state};retentionReceipts[part]=marker;renderRetentionReceipts();
  return next=>{
    if(expired||generation!==sessionGeneration||retentionReceipts[part]!==marker)return;
    marker.state=next;renderRetentionReceipts();
  };
};
const availability = window.AwqmAvailability?.({
  el, table, kst, read:request, hostFetch, button:unified.button,
  active:()=>!expired, openAp:openApDetail,
  retentionReceipt:desktopHost?window.awqmRetentionReceipt:null,
  show:()=>{
    incidentsHubState.tab="availability";
    Object.assign(incidentIndexState.current,{kind:"availability",page:1,notes:false,focus:false,q:"",workflow:"all",nocCohort:null});
    clearDetail();
    navigate("incidents");
  }
});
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
const warningLabels={BSS_SECONDARY_TOTAL_MISMATCH:"단말 수 일부 불일치", CLI_DELAY_EARLY_WARNING:"응답 지연 2회 연속", PARSER_AFTER_FIRMWARE_CHANGE:"최근 ArubaOS 버전 변경 후 응답 해석 실패"};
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
    if(container.getAttribute("aria-orientation")==="vertical"){
      next.ArrowDown=next.ArrowRight;next.ArrowUp=next.ArrowLeft;
    }
    if(!Object.hasOwn(next,event.key))return;
    event.preventDefault();
    const target=visible[next[event.key]];
    target.click();
    if(container.id==="settings-tabs"&&target.getAttribute("aria-selected")!=="true")return;
    if(target.getClientRects().length)target.focus({preventScroll:true});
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
  copyTextButton:(...args)=>operatorClipboardButton(...args),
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
      const gapReasons={
        collection_gap:"수집 공백 (2×예정 주기 초과)",
        invalid_or_missing_value:"결측 또는 무효 측정값",
        user_intervention_stopped:"사용자 개입으로 수집 중단"
      };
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
function openInterestedAP(item,controller=""){
  selected={kind:"ap",id:item.anchor};incidentPanel=null;$("detail").hidden=false;
  const panel=physicalApPanel({id:item.anchor,ap_name:item.label},item.id,controller);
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
function operatorIncidentLineButton(kind,row,active){
  return operatorClipboardButton("장애 한 줄 복사",()=>unified.operatorIncidentLine(kind,row),{
    hint:"장비 이름·주소 없이 관측 상태와 한국 시각을 한 줄로 복사합니다.",
    css:"operator-incident-line-copy",active,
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
function operatorScreenShareState(){
  if(view==="overview")return {view};
  if(listView(view))return {view:"incidents",tab:incidentsHubState.tab,
    band:incidentsHubState.candidateBand,quick:incidentsHubState.candidateMode};
  if(view==="observations")return {view,tab:observationKey(),band:obsHubState.band,quick:obsHubState.quickRadio,
    area:obsHubState.areaGrouped===true,sort:obsHubState.radioSort,review:obsHubState.reviewMode};
  return null;
}
function syncOperatorPageLink(){
  if(!unified||desktopHost||detailRoute||location.protocol!=="https:")return;
  let control=$("operator-current-page-link");
  const eligible=()=>!expired&&Boolean(unified.operatorShareFragment(operatorScreenShareState()));
  if(!control){
    control=operatorClipboardButton("현재 화면 링크 복사",()=>{
      const hash=unified.operatorShareFragment(operatorScreenShareState());
      return hash?location.origin+"/#"+hash:null;
    },{hint:"화면과 공통 필터만 담습니다. 검색어, 장비 선택, 접속 정보는 공유하지 않습니다.",
       css:"operator-screen-share",ack:"링크 복사됨 ✓",active:eligible});
    control.id="operator-current-page-link";
    $("operator-tour-open")?.before(control);
  }
  control.hidden=!eligible();
}
function incidentStateWithDuration(row){
  if(row.history_unavailable)return "과거 근거 복원 불가";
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
function previousRfPanel(row, wanted){
  const panel=el("section",null,"obs-detail-section");
  panel.id="radio-previous-rf";
  const controls=el("div",null,"pager"),output=el("div");
  const status=el("p","버튼을 눌러 저장된 같은 Radio의 동시간대 관측값을 비교합니다 (±15분).","obs-note");
  status.setAttribute("role","status");
  const policies=[["yesterday","어제 동시간대"],["previous_weekday","직전 평일 동시간대"]];
  const buttons=policies.map(([,label])=>{
    const button=el("button",label);button.type="button";return button;
  });
  const fields=[["utilization","채널 사용률","%","%p"],["interference","간섭률","%","%p"],
    ["noise","노이즈 플로어","dBm","dB"],["clients","Radio 연결 단말","대","대"]];
  const errorMessages={
    current_unavailable:"지금 비교할 수 있는 최신 Radio 관측이 없습니다.",
    no_comparable_observation:"동시간대에 비교할 수 있는 관측값이 없습니다.",
    bounded:"조회 범위에 표본이 너무 많아 비교하지 않았습니다.",
    inconsistent:"동시간대 관측값이 서로 달라 비교하지 않았습니다.",
    storage_busy:"이력 저장 중이거나 조회 중입니다. 잠시 뒤 다시 눌러 주세요.",
    history_unavailable:"이력의 형식을 확인할 수 없어 비교하지 않았습니다."
  };
  const active=()=>!expired&&selected===wanted&&panel.isConnected&&!$("detail").hidden;
  const show=(value,unit,signed=false)=>(signed&&value>0?"+":"")+String(value)+" "+unit;
  policies.forEach(([policy,label],index)=>{
    buttons[index].onclick=async()=>{
      if(!active()||buttons[index].disabled)return;
      const params=new URLSearchParams({id:row.id,policy});
      buttons.forEach(button=>{button.disabled=true;});
      output.replaceChildren();status.textContent=label+" 관측을 조회 중입니다.";
      try{
        const data=await request("/api/rf/previous-comparison?"+params);
        if(!active())return;
        if(data?.status!=="observed"){
          const note=Object.hasOwn(errorMessages,data?.status)?errorMessages[data.status]:"비교 결과를 확인할 수 없습니다.";
          status.textContent=label+" · "+note;
          return;
        }
        if(data.current_at!==row.observed_at){
          status.textContent="관측 시점이 바뀌었습니다. Radio 상세를 다시 열어 비교하세요.";return;
        }
        const {current_at:current,baseline_at:baseline,target_at:target}=data;
        if(![current,baseline,target].every(Number.isSafeInteger)||
           baseline>=current||Math.abs(baseline-target)>900){
          status.textContent="비교 시각을 확인할 수 없습니다.";return;
        }
        const rows=fields.map(([key,metricLabel,unit,deltaUnit])=>{
          const sample=data.metrics?.[key];
          if(![sample?.previous,sample?.current,sample?.delta].every(Number.isFinite))
            return [metricLabel,"미확인","미확인","비교 불가"];
          return [metricLabel,show(sample.previous,unit),show(sample.current,unit),show(sample.delta,deltaUnit,true)];
        });
        status.textContent=label+" · 이전 "+kst(baseline)+" KST → 현재 "+kst(current)+" KST";
        output.append(table(["지표","이전 관측","현재 관측","변화량"],rows,false),
          el("p","같은 Radio·대역·채널의 저장 관측 비교입니다. 실제 장애나 원인 판정은 아닙니다.","obs-note"));
      }catch{
        if(active())status.textContent="비교 정보를 조회하지 못했습니다.";
      }finally{
        if(active())buttons.forEach(button=>{button.disabled=false;});
      }
    };
  });
  controls.append(...buttons);
  panel.append(el("h4","동시간대 RF 비교"),controls,status,output);
  return panel;
}

function focusedRadioHistoryPanel(radio,stillCurrent){
  const box=el("section",null,"radio-history-focus");
  box.hidden=true;
  let generation=0;
  box.clear=()=>{generation++;box.hidden=true;box.replaceChildren();};
  box.show=async(at,anchorLabel,heading="이벤트 전후 30분")=>{
    if(!stillCurrent()||!box.isConnected||!Number.isSafeInteger(at)||at<1800||at>253402266599||
       typeof radio?.id!=="string"||!/^[a-f0-9]{32}$/.test(radio.id)||
       typeof radio.controller!=="string"||!/^[A-Za-z0-9_.-]{1,64}$/.test(radio.controller))return;
    const ticket=++generation,start=at-1800,end=at+1800;
    const current=()=>stillCurrent()&&box.isConnected&&generation===ticket;
    const status=el("p","선택 시각 전후의 저장 관측을 읽고 있습니다.","obs-note");
    status.setAttribute("role","status");
    box.hidden=false;
    box.replaceChildren(el("h4",heading),el("p",kst(at)+" KST · "+anchorLabel),
      el("p",kst(start)+" ~ "+kst(end)+" KST (종료 미포함) · 같은 Radio·WLC의 저장 관측만 표시합니다.","obs-note"),status);
    const q=new URLSearchParams({id:radio.id,start:String(start),end:String(end),resolution:"raw",controller:radio.controller});
    try{
      const windowReport=await request("/api/history?"+q);
      if(!current())return;
      if(windowReport?.radio_id!==radio.id||windowReport.start!==start||windowReport.end!==end||
         windowReport.resolution!=="raw"||!Array.isArray(windowReport.rows)||
         windowReport.rows.some(r=>r?.controller!==radio.controller||!Number.isSafeInteger(r.observed_at)||
           r.observed_at<start||r.observed_at>=end))throw Error("focused range mismatch");
      if(!windowReport.rows.length){
        status.textContent="이 구간의 저장 관측이 없습니다. 서비스가 정상이었다는 뜻은 아닙니다.";
        return;
      }
      status.textContent="저장 관측 "+windowReport.rows.length+"개"+(windowReport.truncated?" · 일부만 표시":"");
      box.append(historyChart(windowReport,{radio,active:current}));
    }catch{
      if(current())status.textContent="선택한 구간을 조회할 수 없습니다. 현재 Radio와 저장 범위를 확인해 주세요.";
    }
  };
  return box;
}

function historyEventControls(chart,report,radio,stillCurrent){
  const controls=el("div",null,"history-event-controls");
  const button=el("button","이벤트 점 표시"),status=el("p",null,"obs-note");
  button.type="button";status.setAttribute("role","status");
  controls.append(button,status);
  const kinds=new Map([
    ["ap_flap","AP 상태 반복 전환"],["ap_down_observed","AP 연결 끊김 관측"],
    ["ap_owner_change","AP 소속 WLC 변경"],["rf_congestion","Radio 혼잡 관측"],
    ["command_delay","WLC 참고: 명령 응답 지연"],
  ]);
  const slot=id=>typeof id==="string"&&/^[A-Za-z0-9_.-]{1,64}$/.test(id);
  const active=()=>stillCurrent()&&chart.isConnected;
  const focus=focusedRadioHistoryPanel(radio,active);
  button.onclick=async()=>{
    if(button.disabled||!active())return;
    button.disabled=true;
    status.textContent="대상과 일치하는 최근 이벤트를 읽고 있습니다.";
    chart.setEventMarkers([]);
    focus.clear();
    try{
      const data=await request("/api/observations/event-timeline?"+new URLSearchParams({radio:radio.id}));
      if(!active())return;
      if(data?.tz!=="KST"||!Number.isSafeInteger(data.start)||!Number.isSafeInteger(data.end)||
         data.end-data.start!==86400||!Array.isArray(data.events)||data.events.length>200||
         !Array.isArray(data.chart_context)||data.chart_context.length>65)throw Error("invalid history markers");
      const inRange=at=>Number.isSafeInteger(at)&&at>=report.start&&at<report.end&&at>=data.start&&at<=data.end;
      const marks=[];
      for(const r of data.events){
        if(!r||r.target_kind!=="ap"||!slot(r.controller)||!inRange(r.at)||
           !["ap_flap","ap_down_observed","ap_owner_change"].includes(r.kind))continue;
        const scope=r.kind==="ap_owner_change"&&slot(r.from_controller)?
          r.from_controller+" → "+r.controller:r.controller;
        marks.push({at:r.at,label:kinds.get(r.kind)+" · "+scope});
      }
      for(const r of data.chart_context){
        if(!r||r.controller!==radio.controller||!slot(r.controller)||!inRange(r.at))continue;
        if(r.scope==="radio"&&r.kind==="rf_congestion"){
          marks.push({at:r.at,label:kinds.get(r.kind)+" · "+r.controller});
        }else if(r.scope==="wlc"&&r.kind==="command_delay"&&typeof r.command==="string"&&/^show [a-z -]{1,55}$/.test(r.command)){
          marks.push({at:r.at,label:kinds.get(r.kind)+" · "+r.controller+" · "+r.command});
        }
      }
      marks.sort((a,b)=>b.at-a.at||a.label.localeCompare(b.label));
      const visible=marks.slice(0,32);
      chart.setEventMarkers(visible,(at,label)=>{void focus.show(at,label);});
      status.textContent=visible.length?"관측 이벤트 "+visible.length+"건"+(marks.length>32?" (최근 32건 표시)":"")+
        " · 최근 24시간 내 확인된 기록만 표시합니다. 점은 RF 측정값이 아닙니다.":
        "이 조회 범위에서 확인된 최근 이벤트가 없습니다. 수집되지 않은 구간의 정상 여부는 알 수 없습니다.";
    }catch{
      if(active())status.textContent="이벤트를 조회할 수 없습니다. 현재 관측 대상을 확인해 주세요.";
    }finally{
      if(active())button.disabled=false;
    }
  };
  chart.after(focus);
  return controls;
}

function openHistory(r,serviceController=""){
  incidentPanel=null;selected={id:r.id,name:r.ap_name,band:r.band};$("detail").hidden=false;
  const d=$("detailBody");d.replaceChildren(el("h3",r.ap_name+" · "+r.band),el("p","원본·집계 이력 · 실제 서비스 영향 및 원인 미확인"));
  if(unified){
    d.children[0].after(el("p",unified.operatorRadioBrief(r),"operator-rf-brief"));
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
  if(desktopHost&&r.freshness==="observed"&&window.AwqmOfflineCreateEntry){
    const entry=window.AwqmOfflineCreateEntry(r);if(entry)d.append(entry);
  }
  if(r.observation_attention){
    const oaText=unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status;
    d.append(diagnosticNote("radio-detail",oaText+" · 현장 미검증 · 장애 판정 아님",
      "기준선과 해석 범위","관측 기반 기준선(사용률 50/75%, 간섭률 10/30%, NF >-90/>-80 dBm) 참고입니다. 정책 평가·장애 이력과는 별개입니다."));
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
  resolution.setAttribute("aria-label","자료 집계 간격");hours.setAttribute("aria-label","조회 기간");
  for(const [value,label] of [["raw","원본 관측 (최대 7일)"],["5m","5분 집계 (최대 30일)"],["1h","1시간 집계 (최대 365일)"]]){
    const o=el("option",label);o.value=value;resolution.append(o);
  }
  const periods={raw:[1,6,24,168],"5m":[24,168,720],"1h":[168,720,8760]};
  function resetPeriods(){
    hours.replaceChildren();for(const v of periods[resolution.value]){const o=el("option",v<24?"최근 "+v+"시간":"최근 "+(v/24)+"일");o.value=String(v);hours.append(o);}
    hours.value=resolution.value==="raw"?"24":resolution.value==="5m"?"720":"720";
  }
  resolution.addEventListener("change",resetPeriods);resetPeriods();
  let historyRevision=0;
  button.addEventListener("click",async()=>{
    const wanted=selected;if(!wanted||expired)return;
    const revision=++historyRevision;
    const e=Date.parse(end.value+":00+09:00")/1000,start=e-Number(hours.value)*3600;
    if(!Number.isFinite(e)||start<0){output.textContent="유효한 시간 범위를 입력하세요.";return;}
    const q=new URLSearchParams({id:wanted.id,start:String(start),end:String(e),resolution:resolution.value});
    if(serviceController)q.set("controller",serviceController);
    button.disabled=end.disabled=resolution.disabled=hours.disabled=true;
    try{
      const h=await request("/api/history?"+q);if(selected!==wanted||expired)return;
      if(h.observation_scope?.problem||h.history_basis==="membership_unconfirmed"){
        output.textContent="당시 WLC 소속 미확인 · 소속을 확인할 수 있는 원본 관측만 조회합니다.";
        return;
      }
      const raw=h.resolution==="raw",coverage=h.coverage||{};
      output.replaceChildren(el("p",kst(h.start)+" ~ "+kst(h.end)+" · "+h.resolution+" · "+h.count+"행"+(h.truncated?" · 조회 상한 도달, 기간을 줄이세요":"")),
        el("p","저장 관측 "+(coverage.observed_samples??"미확인")+"개"+(raw?"":" · 유효 관측 "+(coverage.valid_samples??"미확인")+"개 · 완료된 과거 일자 집계만 조회")),
        el("p","자료 범위: "+kst(coverage.first_at)+" ~ "+kst(coverage.last_at)));
      if(!h.rows.length)output.append(el("p","저장 관측 없음. 미수집·미집계 또는 보존기간 만료일 수 있습니다."));
      else {
        const chart=historyChart(h,h.radio_id===r.id&&h.start===start&&h.end===e&&h.resolution===q.get("resolution")?
          {radio:r,active:()=>!expired&&selected===wanted&&historyRevision===revision}:null);
        output.append(chart);
        if(h.radio_id===r.id&&h.start===start&&h.end===e&&h.resolution===q.get("resolution")&&
           typeof r.id==="string"&&/^[a-f0-9]{32}$/.test(r.id)){
          chart.before(historyEventControls(chart,h,r,()=>!expired&&selected===wanted&&historyRevision===revision));
        }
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
  if(unified)d.append(previousRfPanel(r,selected));
  d.append(button,controls,output,physicalApPanel(r,null,boardFilters.controller),neighborPanel(r),jobsPanel(r));
}

const radioPolicyLabels={NORMAL:"정책 정상 범위",WATCH:"주의 관측",DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",RESOLVED:"RF 정책 정상화",UNKNOWN:"미확인"};
const incidentLabels={DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",RESOLVED:"RF 정책 정상화",TRANSIENT:"일시 위험",UNCONFIRMED:"현재 확인 불가",CONTEXT_LOST:"설정 변경됨 · 정상화 아님"};
const candidateLabels={RF01:"단말 과점유/고부하",RF02:"저속 단말 영향",RF03:"재시도·동시 저하 후보(과거 근거)",RF04:"무선 혼잡 (채널 사용률 높음)",RF05:"동일 채널 경합 후보",RF06:"중첩 채널 경합 후보",RF07:"외부 RF 간섭 의심",RF08:"관리 프레임 과다",AP01:"AP Radio 이상",AP02:"AP 업링크 이상",CL01:"컨트롤러 부하",CL02:"클러스터 전환 영향",UNKNOWN:"원인 미확인"};
const verdictLabels={supported:"근거 지지",not_supported:"근거 불충분/반대",inconclusive:"판단 보류"};
function incidentVerdict(row){
  const review=row.review;
  if(!review)return "미검증";
  return (verdictLabels[review.verdict]||review.verdict)+(row.review_current?"":" · 이전 근거");
}
const reviewReasonLabels={insufficient_evidence:"자료 부족",radio_evidence:"Radio 관측 근거",other_evidence:"별도 운영자 확인",conflicting_evidence:"상충 자료"};
let incidentPage=1,incidentFilter="all",incidentVersion=0,incidentPanel=null;
let incidentCutoff=null;
let incidentReturnWindow=null;
const DEFAULT_OPERATIONS_HISTORY_DAYS=30;
const reviewAttempts=new Map();
function selectOptions(values,labels,initial){
  const s=el("select");for(const value of values){const o=el("option",labels[value]||value);o.value=value;s.append(o);}s.value=initial;return s;
}
async function loadIncidents(targetEl=null){
  const rev=++incidentVersion,out=targetEl||$("incidents-history-host")||(typeof incidentsHubState==="undefined"?$("content"):null);if(!out||!listView(view)||expired)return;
  const returned=incidentReturnWindow;
  const windowRange=returned||incidentDateRange("history");
  const {start,end}=windowRange;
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
    incidentReturnWindow=null;incidentCutoff=at;incidentPage=1;clearDetail();incidentsHubState.caseReload?.();loadIncidents(out);
  };
  current.onclick=()=>{incidentCutoff=null;incidentPage=1;clearDetail();incidentsHubState.caseReload?.();loadIncidents(out);};
  filters.append(status,reload,cutoffLabel,past);
  if(incidentCutoff!==null)filters.append(current);
  const returnHeading=returned?el("p","복귀 구간 · "+kst(start)+" 이상, "+kst(end)+" 미만 (KST)"):null;
  if(returned){
    const clear=el("button","복귀 구간 해제");clear.type="button";
    clear.onclick=()=>{incidentReturnWindow=null;incidentPage=1;loadIncidents(out);};
    filters.append(clear);
  }
  out.replaceChildren(el("p","Radio의 정책 이상 관측입니다. 실제 서비스 장애나 특정 단말 원인을 확정하지 않습니다."),filters,el("p","최근 "+DEFAULT_OPERATIONS_HISTORY_DAYS+"일 이력 조회 중"));
  try{
    const historical=incidentCutoff!==null;
    const q=new URLSearchParams({page:String(incidentPage),status:incidentFilter});
    if(boardFilters.controller)q.set("controller",boardFilters.controller);
    if(historical)q.set("at",String(incidentCutoff));
    else{
      q.set("start",String(start));q.set("end",String(end));
      if(returned)q.set("new_only","1");
      else {
        for(const key of ["band","q"])if(boardFilters[key])q.set(key,boardFilters[key]);
        if(incidentIndexState.history.q)q.set("q",incidentIndexState.history.q);
      }
    }
    const data=await request((historical?"/api/incidents/as-of?":"/api/incidents?")+q);
    if(rev!==incidentVersion||!listView(view)||expired)return;
    out.replaceChildren(el("p",historical?"기준 시각 "+kst(data.as_of)+"까지 기록된 장애 상태·근거·운영자 검토":"관측 이력 · 원인 후보 및 운영자 검증"),filters);
    if(returnHeading)out.append(returnHeading);
    if(data.observation_scope?.problem||data.observation_scope?.history_basis==="membership_unconfirmed"){
      out.append(el("p","당시 WLC 소속 미확인 · 선택한 범위의 장애 이력을 확인할 수 없습니다."));return;
    }
    if(data.scope==="ledger_unavailable"){out.append(el("p","장애 이력 저장소를 조회할 수 없습니다."));return;}
    if(!data.rows.length)out.append(el("p","저장된 정책 위험 이력 없음. 실제 무선 서비스가 정상이라는 뜻은 아닙니다."));
    if(historical){
      out.append(table(["AP","WLC","대역","최초 관측","근거 시각","기록 상태","근거 버전","사용률 %","간섭률 %","NF dBm","원인 후보","기준 시각까지의 검토"],
        data.rows.map(r=>{
          const evidence=r.evidence||{},review=r.review;
          const candidates=Array.isArray(evidence.candidates)?evidence.candidates.filter(c=>c&&typeof c==="object"):[];
          const reviewText=review?[kst(review.at),verdictLabels[review.verdict]||review.verdict,
            candidateLabels[review.candidate]||review.candidate,reviewReasonLabels[review.reason]||review.reason,
            "근거 #"+review.revision+(r.review_current?"":" · 이전 근거")].join(" · "):"검토 기록 없음";
          // A current-detail link would show evidence newer than the as-of cutoff.
          return [r.ap_name,r.controller,r.band,kst(r.first_at),kst(evidence.observed_at),incidentLabels[r.state]||r.state,
            r.revision,evidence.utilization,evidence.interference,evidence.noise,
            candidates.map(c=>candidateLabels[c.code]||c.code).join(" / ")||"미확인",reviewText];
        })));
    }else out.append(table(["AP","WLC","대역","최초 관측","마지막 관측","관측 상태","후보","검증"],data.rows.map(r=>{
      const b=el("button",r.ap_name+(returned||incidentIndexState.history.end?" · 현재 원본 열기":""));
      b.addEventListener("click",()=>openIncidentApSummary(r.incident_id,b));
      const controls=el("span",null,"obs-detail-actions");controls.append(b);
      if(unified)controls.append(operatorCopyButton(incidentShareRow(r),{recorded:true}));
      return [controls,r.controller,r.band,kst(r.first_at),kst(r.last_at),incidentStateWithDuration(r),
        (r.evidence?.candidates||[]).map(x=>candidateLabels[x.code]||x.code).join(" / "),
        incidentVerdict(r)];
    })));
    const pager=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
    prev.disabled=incidentPage<=1;next.disabled=incidentPage*data.size>=data.total;
    prev.addEventListener("click",()=>{incidentPage--;loadIncidents(out);});next.addEventListener("click",()=>{incidentPage++;loadIncidents(out);});
    pager.append(prev,el("span",incidentPage+" / "+Math.max(1,Math.ceil(data.total/data.size))+" · "+data.total+"건"),next);out.append(pager);
  }catch(e){if(!expired&&rev===incidentVersion&&listView(view))out.append(el("p","이력을 불러오지 못했습니다."));}
}
function queueReportDownload(link){
  const report=new URL(link.href);
  link.href=scopeRequestPath(report.pathname+report.search);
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
let v15ReturnStack=[];
function saveV15ReturnState(extra={}){
  v15ReturnStack.push({
    view, recordPanel:$("incidents-hub"),
    obsTab:obsHubState.tab,
    apSubView:obsHubState.apSubView,
    reviewMode:obsHubState.reviewMode,
    q:obsHubState.q,
    controller:obsHubState.controller,
    band:obsHubState.band,
    page:obsHubState.page,
    scrollY:window.scrollY,
    selected:selected?{...selected}:null,
    incidentId:incidentPanel?.id||null,
    ...extra,
  });
  if(v15ReturnStack.length>12)v15ReturnStack.shift();
}
function restoreV15ReturnState(){
  const prev=v15ReturnStack.pop();
  if(!prev){clearDetail();return;}
  if(prev.view!==view)navigate(prev.view);
  if(prev.view==="observations"&&!prev.recordPanel?.isConnected){
    obsHubState.tab=prev.obsTab;
    obsHubState.apSubView=prev.apSubView||"physical";
    obsHubState.reviewMode=["all","confirmed","normal","unknown"].includes(prev.reviewMode)?prev.reviewMode:"review";
    obsHubState.q=prev.q||"";
    obsHubState.controller=prev.controller||"";
    obsHubState.band=prev.band||"";
    obsHubState.page=prev.page||1;
    renderObservationsHub($("content"));
  }
  clearDetail();
  if(prev.incidentId)void openIncident(prev.incidentId);
  else if(prev.selected?.kind==="ap")void openApDetail(prev.selected.id,0,prev.controller||"");
  else if(prev.selected?.kind==="client")void openClient(prev.selected.id);
  requestAnimationFrame(()=>window.scrollTo(0,prev.scrollY||0));
}
function openV15Comparison(opts={}){
  if(expired||!window.AwqmV15Panels?.comparisonPanel)return;
  saveV15ReturnState();
  const ticket={kind:"comparison",id:opts.physical_ap_id||opts.area_id||"comparison"};
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  const out=$("detailBody");
  out.replaceChildren(window.AwqmV15Panels.comparisonPanel({
    ...opts,
    controller:boardFilters.controller||opts.controller||"",
    observationScope:primaryScopeSelected()?{
      service_scope:boardFilters.service_scope,cluster_group:boardFilters.cluster_group,rf_group:boardFilters.rf_group,management_area:boardFilters.management_area
    }:null,
    onBack:()=>restoreV15ReturnState(),
  }));
}
let incidentApSummary=null;
function closeIncidentApSummary({restoreFocus=false}={}){
  const session=incidentApSummary;
  if(!session)return;
  incidentApSummary=null;
  session.cancelled=true;
  clearTimeout(session.poll);
  session.read?.abort();
  if(session.view)void incidentUsageRequest(session,"discard").catch(()=>{});
  if(restoreFocus&&session.origin?.isConnected)session.origin.focus({preventScroll:true});
}
async function incidentUsageRequest(session,action=""){
  const fields=new URLSearchParams({id:session.ap,view:session.view});
  if(action){
    fields.set("csrf",document.querySelector("input[name=csrf]")?.value||"");
  }
  const query=new URLSearchParams(session.usageScope);
  if(!action)for(const [key,value] of fields)query.set(key,value);
  const response=await hostFetch("/api/ap-client-usage"+(action?"/"+action:"")+
    (query.size?"?"+query:""),{method:action?"POST":"GET",cache:"no-store",keepalive:action==="discard",
      ...(action?{headers:{"Content-Type":"application/x-www-form-urlencoded"},body:fields}:{})});
  if(!response.ok){
    const error=new Error("ap usage unavailable");
    error.status=response.status;
    error.code=(await response.json().catch(()=>({}))).error;
    throw error;
  }
  return response.json();
}
function formatIncidentUsageBytes(value){
  if(typeof value!=="string"||!/^\d{1,28}$/.test(value))return "미측정";
  if(value==="0")return "0 B";
  const milli=BigInt(value)/1000n;
  return String(milli/1000n)+"."+String(milli%1000n).padStart(3,"0")+" MB";
}
function incidentUsagePanel(session,parent){
  const launch=el("button","단말별 사용량 보기");
  launch.type="button";parent.append(launch);
  launch.onclick=()=>{
    if(session.cancelled)return;
    launch.hidden=true;
    const back=el("button","AP 요약으로 돌아가기"),start=el("button","5분 관측 시작"),
      stop=el("button","관측 중지"),body=el("div"),usage=el("section");
    back.type=start.type=stop.type="button";
    body.setAttribute("aria-live","polite");
    stop.hidden=true;
    usage.append(el("h4","단말별 사용량"),el("p","이 화면에서는 연결한 단말을 익명으로 표시합니다. 최근 표본 간 Tx+Rx 합계이며, 사용자나 서비스별 사용량은 아닙니다."),back,start,stop,body);
    parent.append(usage);start.focus();
    const viewId=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
    session.view=viewId;
    const valid=()=>incidentApSummary===session&&!session.cancelled&&!expired&&usage.isConnected&&session.view===viewId;
    let serial=0,ssidFilter=null;
    start.hidden=true;
    function show(data){
      if(data.status==="idle"){
        start.disabled=false;
        start.hidden=false;
        body.replaceChildren(el("p","재사용할 수 있는 관측 결과가 없습니다."));
        return;
      }
      start.hidden=true;
      const status={waiting:"첫 표본 대기",first_sample:"측정 준비 중 · 다음 표본 대기",
        measured:"측정 결과",unavailable:"측정 불가",error:"수집 오류"};
      body.replaceChildren(el("p",(data.ended?"종료 · ":"")+(status[data.status]||"미측정")),
        el("p","관측 구간 "+(data.first_at&&data.last_at?kst(data.first_at)+" ~ "+kst(data.last_at)+" KST":"미확정")+
          " · "+data.visible+"대 중 "+data.measured+"대 측정"+
          (data.ended?"":" · 약 "+data.remaining_seconds+"초 남음")));
      const choices=[...new Set(data.rows.map(r=>r.ssid).filter(v=>typeof v==="string"))];
      if(choices.length){
        const pick=el("select");
        pick.setAttribute("aria-label","단말 SSID 선택");
        for(const [key,title] of [[null,"전체"],...choices.map(v=>[v,v===""?"숨김 SSID":v])]){
          const opt=el("option",title);opt.value=JSON.stringify(key);pick.append(opt);
        }
        pick.value=JSON.stringify(choices.includes(ssidFilter)?ssidFilter:null);
        pick.onchange=()=>{ssidFilter=JSON.parse(pick.value);show(data);};
        body.append(pick);
      }
      const rows=data.rows.filter(row=>ssidFilter===null||!choices.includes(ssidFilter)||row.ssid===ssidFilter);
      if(rows.length)body.append(table(["단말","사용량","평균 속도","측정 시간"],rows.map(row=>[
        row.label,formatIncidentUsageBytes(row.bytes),row.average_mbps==null?"미측정":row.average_mbps.toFixed(3)+" Mbps",
        row.seconds==null?"미측정":row.seconds+"초"])));
      stop.hidden=Boolean(data.ended)||data.owned!==true;
      if(!data.ended)session.poll=setTimeout(()=>refresh(""),5000);
    }
    async function refresh(action){
      const attempt=++serial;
      clearTimeout(session.poll);
      try{
        const data=await incidentUsageRequest(session,action);
        if(valid()&&attempt===serial)show(data);
      }catch(e){
        if(valid()&&attempt===serial){
          const labels={
            ap_detail_capacity_reached:"현재 관측 한도에 도달했습니다.",
            ap_detail_scope_unavailable:"이 AP의 담당 장비나 현재 연결을 확인할 수 없습니다.",
            ap_detail_scope_changed:"관측 대상이나 수집 연결이 변경되었습니다.",
            ap_detail_not_approved:"현재 수집 연결은 단말별 사용량 관측을 지원하지 않거나 허용하지 않습니다.",
          };
          if(e.status===503){
            const warning=el("p","조회가 지연되고 있습니다. 새 장비 조회 없이 화면만 다시 읽습니다.","notice");
            body.querySelector("[data-usage-delay]")?.remove();warning.dataset.usageDelay="true";body.prepend(warning);
            session.poll=setTimeout(()=>refresh(""),5000);
            return;
          }
          body.replaceChildren(el("p",labels[e.code]||"현재 범위의 사용량 관측을 확인할 수 없습니다."));
          stop.hidden=true;
          if(action==="start"&&e.status===409){start.hidden=false;start.disabled=false;}
        }
      }
    }
    start.onclick=()=>{
      if(!valid()||start.disabled)return;
      start.disabled=true;session.started=true;
      void refresh("start");
    };
    stop.onclick=()=>{if(valid())void refresh("stop");};
    back.onclick=()=>{
      if(!valid())return;
      clearTimeout(session.poll);
      if(session.view)void incidentUsageRequest(session,"discard").catch(()=>{});
      session.started=false;session.view=null;usage.remove();launch.hidden=false;launch.focus();
    };
    void refresh("");
  };
}
async function openIncidentApSummary(id,origin){
  closeIncidentApSummary();
  const usageScope=(primaryScopeSelected()||boardFilters.controller)
    ? applyObservationScope(new URLSearchParams()).toString():"";
  const session={origin,usageScope};incidentApSummary=session;lastFocus=origin;
  incidentPanel=null;selected=null;$("detail").hidden=false;
  const out=$("detailBody"),back=el("button","목록으로 돌아가기"),history=el("button","장애 이력 상세");
  session.scroll=window.scrollY;
  back.type=history.type="button";
  back.onclick=()=>{closeIncidentApSummary({restoreFocus:true});clearDetail();window.scrollTo(0,session.scroll);};
  history.onclick=()=>{closeIncidentApSummary();void openIncident(id);};
  const panel=el("section");panel.append(back,history,el("p","현재 AP 요약 조회 중"));
  out.replaceChildren(panel);back.focus();
  const valid=()=>incidentApSummary===session&&!session.cancelled&&!expired&&panel.isConnected;
  try{
    const incident=await request("/api/incident?"+new URLSearchParams({id}));
    if(!valid())return;
    const ap=incident.comparison_ap;
    if(typeof ap!=="string"||!/^[a-f0-9]{32}$/.test(ap))throw Error("AP unavailable");
    const q=new URLSearchParams({id:ap,summary:"1"});
    if(incident.controller)q.set("controller",incident.controller);
    const summary=await request("/api/observations/ap?"+q);
    if(!valid())return;
    if(summary.summary!==true||summary.identity_verified!==true||summary.id!==ap||
       (incident.controller&&summary.controller!==incident.controller))throw Error("AP scope changed");
    session.ap=ap;
    panel.replaceChildren(back,history,el("h3",summary.ap_name+" · 현재 AP 요약"),
      el("p","장애 발생 시점이 아닌 현재 수집 결과입니다. "+(summary.published_at?kst(summary.published_at)+" KST":"시각 미확인")));
    if(summary.operator_reading){
      const total=el("div");
      total.append(el("strong","AP 연결 단말 수"),dom.apClientTotal(summary.operator_reading,
        {current:summary.status==="current",explain:true}));
      panel.append(apReviewOverview(summary,{total}));
    }
    panel.append(el("h4","SSID 상태 및 고유 단말 수"));
    panel.append(summary.ssids.length?table(["SSID","관측 상태","고유 단말 수"],summary.ssids.map(row=>[
      row.kind==="hidden"?"숨김 SSID":row.name,row.status==="observed"?"AP에서 확인":row.status==="partial"?"일부 확인":"미확인",
      (row.clients==null?"미측정":row.clients+"대")+(row.uncertain?" · 확인 필요 "+row.uncertain+"대":"")])):
      el("p","현재 확인 가능한 SSID 정보가 없습니다."));
    panel.append(el("h4","Radio"),summary.radios.length?
      table(["대역","채널","사용률 %","간섭률 %","관측 KST"],summary.radios.map(row=>[
        row.band,row.channel,row.utilization??"미측정",row.interference??"미측정",row.observed_at?kst(row.observed_at):"미확인"])):
      el("p","현재 확인 가능한 Radio 정보가 없습니다."));
    if(desktopHost&&summary.status==="current")incidentUsagePanel(session,panel);
  }catch(e){
    if(valid())panel.replaceChildren(back,history,el("p","현재 범위의 물리 AP를 확인할 수 없습니다."));
  }
}
window.awqmCloseIncidentApSummary=closeIncidentApSummary;
async function openIncident(id){
  window.awqmCloseIncidentApSummary?.();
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
      const cmpBtn=el("button","전후 비교");
      cmpBtn.type="button";
      cmpBtn.addEventListener("click",()=>openV15Comparison({
        scope:"ap",
        physical_ap_id:d.comparison_ap||d.ap_id||"",
        controller:d.controller||"",
        band:["2.4GHz","5GHz","6GHz"].includes(d.band)?d.band:"5GHz",
        first_valid_anomaly_at:d.first_at,
        target_label:d.ap_name||id,
      }));
      actions.append(incidentStateWithDuration(d),cmpBtn,operatorCopyButton(incidentShareRow(d),{recorded:true}),
        operatorIncidentLineButton("incident",d,()=>incidentPanel===ticket));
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
function hasStationInterval(row){
  const {station_start:start,station_end:end}=row;
  return Number.isFinite(start)&&Number.isFinite(end)&&end-start>=30&&end-start<=180;
}
function stationInterval(row){
  return hasStationInterval(row)?kst(row.station_start)+" ~ "+kst(row.station_end):"미확인";
}
function stationRatio(row,unit=""){
  const ratio=row.station_retry;
  if(!Number.isFinite(ratio)||ratio<0||ratio>100||!hasStationInterval(row))return "산출 불가";
  if(ratio>0&&ratio<0.1)return "0.1"+unit+" 미만";
  return ratio.toFixed(1)+unit;
}
function clientButton(row){
  const button=el("button",row.id.slice(0,16));
  button.addEventListener("click",()=>{openClient(row.id);$("detail").scrollIntoView({block:"start"});});
  return button;
}
async function openClient(id){
  clearTimeout(clientRefreshTimer);clientRefreshTimer=null;
  const noteOpen=selected?.kind==="client"&&selected.id===id&&noteIsOpen($("detailBody"),"client-detail");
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
      ["성공 프레임 재시도율",stationRatio(row,"%")],["성공 Tx 관측",activity[row.station_tx_activity]],
      ["Station Stats 구간 KST",stationInterval(row)],
      ["Airtime","미확인"],["원인 후보",candidateLabels[row.candidate]||"미확인"],
      ["비교 단말 중 저하",row.peer_comparable==null?"미확인":row.peer_degraded+" / "+row.peer_comparable]
    ];
    const manualBtn=detailRoute?null:el("button","이 단말 수동 조사");
    if(manualBtn)manualBtn.addEventListener("click",()=>openManualInvestigation({kind:"client",id,label:"임시 단말 "+id.slice(0,16)+" ("+row.ap_name+")"}));
    const jumpApBtn=(!detailRoute&&(row.ap_token||row.ap_name))?el("button","연결 AP 장애 분석 보기"):null;
    if(jumpApBtn){
      jumpApBtn.type="button";
      jumpApBtn.addEventListener("click",()=>{
        saveV15ReturnState();
        if(row.ap_token){
          void openApDetail(row.ap_token,0,row.controller||"");
        }else{
          obsHubState.tab="ap";obsHubState.apSubView="physical";
          obsHubState.q=row.ap_name||"";obsHubState.controller=row.controller||"";obsHubState.page=1;
          clearDetail();
          if(view==="observations")renderObservationsHub($("content"));else navigate("observations");
        }
      });
    }
    const backBtn=(!detailRoute&&v15ReturnStack.length)?el("button","이전 화면으로"):null;
    if(backBtn){backBtn.type="button";backBtn.addEventListener("click",()=>restoreV15ReturnState());}
    out.replaceChildren(el("h3","임시 단말 "+row.id),detailLink("client",id),reload,...(backBtn?[backBtn]:[]),...(jumpApBtn?[jumpApBtn]:[]),...(detailRoute?[]:[interestButton("clients",row),manualBtn]),
      diagnosticNote("client-detail","부분 품질 점수 · 원인 판정 아님","점수와 재시도율 계산 기준",
        "Health와 ACK SNR로 계산한 부분 점수입니다. 성공 프레임 재시도율은 유효한 Station Stats 구간에서 계산합니다.",noteOpen),
      table(["항목","관측값"],fields));
    if(Number.isFinite(row.refresh_after)&&row.refresh_after>0){
      clientRefreshTimer=setTimeout(()=>{
        clientRefreshTimer=null;
        if(expired||selected!==ticket)return;
        if(document.hidden)out.replaceChildren(el("p","관측 만료 · 구간 재시도율 산출 불가"),reload);
        else openClient(id);
      },row.refresh_after*1000);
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
let operatorPinPath="", operatorPinControllers=null, scopedSavedKeys=null;
function interestPath(){
  const rf=observationKey()==="radios"&&obsHubState.rfGroup;
  if(!primaryScopeSelected()&&!boardFilters.controller&&!rf)return "/api/interests";
  const params=applyObservationScope(new URLSearchParams());
  if(rf)params.set("rf_group",rf);
  return "/api/interests?"+params;
}
function syncPinScope(){
  const path=interestPath();
  if(operatorPinPath!==path){
    if(operatorPinPath)clearOperatorActionUndo("ap-pin");
    operatorPinPath=path;
    operatorPinRead=null;operatorPinRows=null;operatorPinChecked=0;operatorPinControllers=null;scopedSavedKeys=null;
    $("operator-ap-pins")?.remove();
  }
  return path;
}
const wlcListPins=new Set(), wlcListPinRefs=new Map();
let wlcExceptionsOnly=false;
const wlcAttentionLabels={auth_blocked:"SSH 인증 확인",disconnected:"SSH 끊김",reconnecting:"재연결 중",
  failed:"Radio 수집 실패",permission_denied:"Radio 권한 제한",storage_failed:"저장 실패",
  publication_delayed:"게시 지연",cpu_protection:"CPU 70% 보호선 이상"};
function resetOperatorPins(){
  clearOperatorActionUndo("ap-pin");
  operatorPinRows=null;operatorPinRead=null;operatorPinChecked=0;operatorPinMutating=false;
  operatorPinPath="";operatorPinControllers=null;scopedSavedKeys=null;
  wlcListPins.clear();wlcListPinRefs.clear();wlcExceptionsOnly=false;
}
function updateOperatorPinControl(button){
  const saved=operatorPinRows?.some(row=>row.id===button.dataset.pinId)===true;
  const text=saved?"★":"☆";
  if(button.textContent!==text)button.textContent=text;
  button.setAttribute("aria-pressed",String(saved));
  button.setAttribute("aria-label",saved?"관심 AP 고정 해제":"관심 AP 고정");
  button.title=saved?"저장된 관심 AP에서 제외":"현재 계정 관심 AP로 저장 · 수집 설정은 바뀌지 않음";
  button.disabled=!button.dataset.pinId||(!saved&&!button.dataset.pinReady)||operatorPinMutating||operatorPinRows===null;
}
function syncOperatorPins(){
  if(!expired)syncPinScope();
  for(const button of document.querySelectorAll(".operator-ap-pin"))updateOperatorPinControl(button);
  const marker=$("operator-ap-pins"), summary=$("ap-interest-actions");
  if(expired||view!=="observations"||!summary||!operatorPinRows?.length){marker?.remove();return;}
  const rows=operatorPinRows;
  const key=JSON.stringify(rows.map(r=>[r.id,r.anchor,r.label,r.currently_published]));
  if(marker?.dataset.renderKey===key)return;
  const section=el("section",null,"operator-ap-pins");
  section.id="operator-ap-pins";section.dataset.renderKey=key;section.dataset.expanded=marker?.dataset.expanded||"false";
  section.append(el("h3","★ 주요 관심 AP"));
  const list=el("ul");
  const expand=marker?.dataset.expanded==="true";
  for(const item of rows.slice(0,expand?INTEREST_LIMIT:8)){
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
    const more=el("button",expand?"접기":"더보기 ("+rows.length+"대)");
    more.type="button";more.setAttribute("aria-expanded",String(expand));
    more.dataset.focusKey="ap-pin-expand";more.awqmRefreshAction=true;
    more.onclick=()=>{
      const current=$("operator-ap-pins");
      if(expired||!current)return;
      current.dataset.expanded=String(!expand);
      delete current.dataset.renderKey;
      syncOperatorPins();
      $("operator-ap-pins")?.querySelector('[data-focus-key="ap-pin-expand"]')?.focus({preventScroll:true});
    };
    section.append(more);
  }
  if(marker){
    dom.patchChildren(marker,section);
    marker.dataset.renderKey=key;marker.dataset.expanded=section.dataset.expanded;
  }else summary.after(section);
}
function loadOperatorPins(force=false){
  if(expired)return null;
  const path=syncPinScope();
  if(!force&&operatorPinRead)return operatorPinRead;
  if(!force&&Date.now()-operatorPinChecked<15000)return Promise.resolve(operatorPinRows!==null);
  const generation=sessionGeneration;
  operatorPinChecked=Date.now();
  const pending=(async()=>{
    try{
      const data=await request(path);
      if(expired||generation!==sessionGeneration||operatorPinRead!==pending||path!==interestPath())return false;
      if(!Array.isArray(data?.rows))return false;
      operatorPinControllers=path==="/api/interests"?null:new Set(data.observation_scope?.controllers||[]);
      scopedSavedKeys=operatorPinControllers?new Set(data.rows.map(row=>interestKey(row.kind,row.id))):null;
      const previousIds=operatorPinRows?.map(row=>row.id).join(",")||"";
      operatorPinRows=data.rows.filter(r=>r.kind==="aps"&&interestKey("aps",r.id)&&typeof r.label==="string"&&
        (!operatorPinControllers||operatorPinControllers.has(r.controller))).slice(0,INTEREST_LIMIT);
      syncOperatorPins();
      if(view==="observations"&&obsHubState.tab==="ap"&&obsHubState.apSubView==="physical"&&
         obsHubState.quickRadio!=="long_down"&&previousIds!==operatorPinRows.map(row=>row.id).join(",")){
        obsHubState.page=1;
        void obsHubState.reload?.();
      }
      return true;
    }catch{return false;}
    finally{if(operatorPinRead===pending)operatorPinRead=null;}
  })();
  operatorPinRead=pending;
  return pending;
}
function offerRemovedApPinUndo(row,generation,epoch){
  if(!row||!interestKey("aps",row.id)||!interestKey("radios",row.anchor))return;
  const {id,anchor}=row;
  offerOperatorActionUndo("ap-pin","계정에서 AP 고정을 해제했습니다.","AP 고정 해제 실행 취소",async current=>{
    if(expired||generation!==sessionGeneration||epoch!==interestSyncSeq||operatorPinMutating){
      if(current())notice("관심 목록이 바뀌어 고정을 되돌리지 않았습니다.");return;
    }
    operatorPinMutating=true;syncOperatorPins();
    try{
      const read=await loadOperatorPins(true);
      if(!current()||epoch!==interestSyncSeq)return;
      if(!read){notice("관심 목록을 확인하지 못해 고정을 되돌리지 않았습니다.");return;}
      if(operatorPinRows.some(item=>item.id===id)){notice("이미 이 AP가 고정되어 있습니다.");return;}
      const csrf=document.querySelector("input[name=csrf]").value;
      // Use the original exact AP/Radio binding. The existing endpoint rejects
      // a missing or changed identity and enforces the same account/capacity.
      const response=await hostFetch("/api/interests/add-ap",{
        method:"POST",cache:"no-store",headers:{"Content-Type":"application/x-www-form-urlencoded"},
        body:new URLSearchParams({csrf,id,anchor}),
      });
      const data=await response.json();
      if(expired||generation!==sessionGeneration)return;
      if(!response.ok||data.saved!==true){
        notice(interestErrorMessage(response.status,data,"AP 고정을 되돌리지 못했습니다."));return;
      }
      interestSyncSeq++;
      const updated=await loadOperatorPins(true);
      if(!expired&&generation===sessionGeneration)notice(updated&&operatorPinRows.some(item=>item.id===id)?
        "AP 고정을 되돌렸습니다.":"현재 계정 목록에서 고정 복원을 확인하지 못했습니다.");
    }catch{if(!expired&&generation===sessionGeneration)notice("AP 고정을 되돌리지 못했습니다.");}
    finally{if(generation===sessionGeneration){operatorPinMutating=false;syncOperatorPins();}}
  });
}
function operatorPinButton(id,anchor){
  const button=el("button","☆","operator-ap-pin");
  button.type="button";button.dataset.focusKey="operator-pin-"+id;
  if(interestKey("aps",id))button.dataset.pinId=id;
  button.setAttribute("aria-label","관심 AP 고정");
  if(button.dataset.pinId&&interestKey("radios",anchor))button.dataset.pinReady="true";
  updateOperatorPinControl(button);
  if(!button.dataset.pinId)return button;
  if(!operatorPinRead&&Date.now()-operatorPinChecked>=15000)void loadOperatorPins();
  button.awqmRefreshAction=true;
  button.onclick=async event=>{
    const button=event.currentTarget;
    if(expired||operatorPinMutating||operatorPinRows===null||!button.isConnected||button.disabled)return;
    if(operatorPinPath!==interestPath())return;
    const generation=sessionGeneration, original=operatorPinRows.find(r=>r.id===id), saved=Boolean(original);
    if(!saved&&!button.dataset.pinReady)return;
    clearOperatorActionUndo("ap-pin");
    operatorPinMutating=true;const epoch=++interestSyncSeq;syncOperatorPins();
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
        notice(confirmed?(saved?"계정에서 AP 고정을 해제했습니다.":"관심 AP를 고정했습니다."):
          "현재 계정 목록에서 변경 결과를 확인하지 못했습니다.");
        if(confirmed&&saved&&data.removed===true&&epoch===interestSyncSeq)offerRemovedApPinUndo(original,generation,epoch);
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
    else interestTargets.set(key,{kind,id:row.id,controller:row.controller,label:kind==="radios"?row.ap_name+" · "+row.band:kind==="aps"?row.ap_name:row.id.slice(0,16),saved:false,currently_published:null,...(kind==="aps"?{anchor:row.anchor}:{})});
    sync();
  };
  return b;
}
function pinnedDevicesPanel(parent){
  const panel=el("section",null,"panel pinned-devices-panel"), content=el("div");
  panel.setAttribute("aria-label","내 관심 장비");
  const explain=el("p","직접 고정한 장비만 표시합니다. AP는 계정에 저장하고, WLC 고정은 현재 탭에서만 유지합니다.");
  const refreshButton=el("button","고정 장비 다시 조회");refreshButton.type="button";
  const generation=sessionGeneration, controller=boardFilters.controller||"", path=interestPath();
  const current=()=>!expired&&view==="pinned"&&panel.isConnected&&generation===sessionGeneration&&path===interestPath();
  panel.append(explain,refreshButton,content);parent.append(panel);
  if(path!=="/api/interests")explain.append(" 선택한 범위에 소속이 확인된 장비만 표시합니다.");
  function list(title,rows,label,empty){
    const box=el("div"), targets=el("ul");box.append(el("h3",title));
    if(rows.length){
      for(const row of rows){
        const li=el("li");li.append(...label(row));targets.append(li);
      }
      box.append(targets);
    }else box.append(el("p",empty));
    return box;
  }
  async function load(){
    if(!current())return;
    refreshButton.disabled=true;
    content.replaceChildren(el("p","고정 장비 조회 중"));
    const ok=await loadOperatorPins(true);
    if(!current())return;
    refreshButton.disabled=false;
    if(!ok){content.replaceChildren(el("p","고정 장비의 조회 범위를 확인하지 못했습니다."));return;}
    const wlcs=registeredWlcCatalog.filter(row=>wlcListPins.has(row.id)&&(!controller||row.id===controller)&&
      (!operatorPinControllers||operatorPinControllers.has(row.id)));
    content.replaceChildren(list("고정 WLC",wlcs,row=>{
      const b=el("button",row.label);b.type="button";
      b.onclick=()=>{if(current()&&wlcListPins.has(row.id)&&registeredWlcCatalog.some(x=>x.id===row.id))
        jumpObservation("wlc",row.id);};
      return [b];
    },"등록한 WLC가 없습니다."));
    const aps=(operatorPinRows||[]).filter(row=>!controller||row.controller===controller);
    content.append(list("고정 물리 AP",aps,row=>{
      const b=el("button",row.label);b.type="button";
      const confirmed=typeof row.controller==="string"&&row.controller&&row.currently_published===true;
      b.disabled=!interestKey("radios",row.anchor)||!confirmed;
      b.onclick=()=>{if(current()&&confirmed&&operatorPinRows?.includes(row))openInterestedAP(row,row.controller);};
      const status=el("small",confirmed?" · "+row.controller+" · 현재 관측 있음":" · 현재 소속 미확인");
      return [b,status];
    },controller?"선택 WLC에서 확인된 고정 AP가 없습니다.":"등록한 AP가 없습니다."));
  }
  refreshButton.onclick=load;
  void load();
}

function interestPanel(parent){
  const panel=el("section"),filters=el("div",null,"client-tabs"),body=el("div");
  let activeKind="all";
  const path=syncPinScope(), restricted=path!=="/api/interests";
  let slots=restricted?new Set():null;
  const visible=item=>!slots||slots.has(item.controller);
  const inScope=([key,item])=>visible(item)&&(!restricted||!item.saved||scopedSavedKeys?.has(key));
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
      if(visible(item)&&item.saved&&!serverKeys.has(key)){
        item.saved=false;
        item.currently_published=null;
        cleared++;
      }
    }
    return {serverKeys,cleared};
  }
  async function fetchServerRows(gen){
    const r=await hostFetch(path,{cache:"no-store"});
    if(expired||gen!==sessionGeneration)return null;
    if(r.status===401){invalidate();return null;}
    let d=null;try{d=await r.json();}catch(_){}
    if(expired||gen!==sessionGeneration)return null;
    if(!r.ok||!d)return {error:interestErrorMessage(r.status,d,"저장된 관심 목록 조회 실패")};
    if(restricted){
      if(!panel.isConnected||path!==interestPath())return null;
      slots=new Set(d.observation_scope?.controllers||[]);
      scopedSavedKeys=new Set((d.rows||[]).map(savedKey));
    }
    return {rows:Array.isArray(d.rows)?d.rows.filter(visible):[]};
  }
  function draw(){
    if(expired||!panel.isConnected)return;
    for(const [k,b] of filterButtons)b.setAttribute("aria-pressed",String(k===activeKind));
    syncClearSaved();
    const shown=[...interestTargets].filter(inScope);
    body.replaceChildren(el("p",shown.length+" / "+INTEREST_LIMIT+"건"));
    if(!shown.length){body.append(el("p",restricted?"선택 범위에서 확인된 관심 대상 없음":"등록된 관심 대상 없음"));return;}
    const entries=shown.filter(([,item])=>activeKind==="all"||item.kind===activeKind);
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
              if(cur){
                cur.saved=true;cur.currently_published=payload.currently_published??true;
                if(restricted&&path===interestPath())scopedSavedKeys?.add(key);
              }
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
          existing.controller=row.controller;
          existing.currently_published=Boolean(row.currently_published);
          if(existing.kind==="aps"){existing.anchor=row.anchor;existing.label=row.label;}
          updated++;
          continue;
        }
        if(interestTargets.size>=INTEREST_LIMIT){skippedFull++;continue;}
        interestTargets.set(key,{kind:row.kind??"radios",id:row.id,controller:row.controller,label:row.label,anchor:row.anchor,saved:true,currently_published:Boolean(row.currently_published)});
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
    for(const [key,item] of interestTargets)if(inScope([key,item]))interestTargets.delete(key);
    clearDetail();draw();
    notice("현재 탭의 임시 표시 목록만 비웠습니다. 계정 저장 목록은 유지됩니다.");
  };
  clearSaved.onclick=async()=>{
    if(expired||restricted)return;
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
          existing.controller=row.controller;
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
  if(restricted){
    clearSaved.hidden=true;
    clear.textContent="선택 범위의 탭 목록 비우기";
    panel.append(el("p","선택 범위에 소속이 확인된 대상만 표시합니다. 미관측 대상과 계정 전체 삭제는 전체 범위에서 관리할 수 있습니다."));
  }
  panel.append(controls);parent.append(panel);draw();
  if(restricted)void loadOperatorPins(true).then(ok=>{
    if(!panel.isConnected||path!==interestPath()||expired)return;
    slots=ok?operatorPinControllers||new Set():new Set();draw();
  });
}
function markOperatorMatch(host,display,query,channel=false,apName=false){
  if(!query||!unified)return display;
  const ranges=apName?unified.operatorApMarkRanges(display,query):unified.operatorMarkRanges(display,query,channel);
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
            return [markOperatorMatch(null,row.ap_name,query,false,kind!=="incidents"),row.controller,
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
  if(removedSelected&&(primaryScopeSelected()||view==="observations")){
    if($("scope-note"))$("scope-note").textContent="선택한 WLC의 등록을 확인할 수 없습니다. 범위를 다시 선택하세요.";
    removedSelected="";
  }
  delete sel.dataset.members;
  scopedControllerOptions();
  if(removedSelected){
    syncControllerScope("");
    if($("scope-note"))$("scope-note").textContent="선택한 WLC("+removedSelected+")가 등록 범위에서 사라졌습니다. 전체 등록 WLC로 전환했습니다.";
    if(boardView(view)&&!busy)refresh(true);
    else if(view==="observations")renderObservationsHub($("content"));
  }
  updateScopeBar();
}
function controllerGroups(scope){
  return [...observedClusterChoices(scope),
    ...(scope?.groups||[]).map(g=>({...g,id:"group:"+g.id})),
    ...(scope?.management_areas||[]).map(g=>({...g,id:"management:"+g.id})),
    {id:"standalone",controllers:scope?.standalone_controllers},
    {id:"unconfirmed",controllers:scope?.unconfirmed_controllers}];
}
// The device roster is global. Bind actions to the same group that the
// operator sees, and never expand an unresolved selection to every device.
function collectionScope(){
  // null means the operator chose the whole roster. An unresolved bookmark
  // must never grant that scope, including while its first read is pending.
  if(pendingPrivateBookmark||bookmarkFailure)
    return {primary:"unresolved",controller:"",members:[]};
  const primary=primaryBookmarkId()||"all",controller=boardFilters.controller||"";
  if(primary==="all")return controller?{primary,controller,members:[controller]}:null;
  const scope=clusterScopeCatalog;
  const choices=controllerGroups(scope);
  const held=scope?.retained_groups?.some(g=>"rf:"+g.id===primary);
  const members=held?[]:choices.find(g=>g.id===primary)?.controllers||[];
  return {primary,controller,members};
}
if(desktopHost)window.awqmCollectionScope=collectionScope;
// Show only devices in the chosen group. Keep a stale deep link visible
// as unavailable instead of silently substituting the entire group.
function scopedControllerOptions(){
  const id=primaryBookmarkId(), select=$("global-wlc"), scope=clusterScopeCatalog;
  if(!select||expired)return;
  const selected=boardFilters.controller||"";
  const choices=controllerGroups(scope);
  const scoped=Boolean(id&&id!=="all");
  const members=scoped?choices.find(g=>g.id===id)?.controllers:null;
  const allowed=scoped?new Set(members||[]):null;
  const roster=registeredWlcCatalog.filter(row=>!allowed||allowed.has(row.id));
  // A bookmark may open directly in a group before the overview roster
  // arrives. Only offer IDs from that group's verified membership.
  const visible=new Set(roster.map(x=>x.id));
  for(const member of allowed||[]){
    if(typeof member==="string"&&member&&!visible.has(member))roster.push({id:member,label:member});
  }
  const options=[["",scoped?"그룹 전체":"전체 WLC"],...roster.map(x=>[x.id,x.label])];
  if(selected&&!roster.some(x=>x.id===selected))options.push([selected,selected+" · 소속 확인 필요"]);
  const signature=JSON.stringify(options);
  if(select.dataset.members!==signature||select.options.length!==options.length){
    select.replaceChildren(...options.map(([value,label])=>new Option(label,value)));
    select.dataset.members=signature;
  }
  select.value=selected;
}
let clusterScopeCatalog=null;
let clusterScopeCatalogAt=0;
let clusterScopeCatalogRequest=null;
function paintGlobalClusterScope(){
  const select=$("global-cluster-scope");
  if(!select)return;
  const current=primaryBookmarkId()||"all", scope=clusterScopeCatalog;
  const blocked=desktopHost&&(pendingPrivateBookmark||bookmarkFailure);
  const observed=observedClusterChoices(scope);
  const monitoring=view==="overview"||view==="observations";
  // A confirmed cluster is the shared scope. Never leave an invisible
  // controller restriction on restored links or diagnostic drill-downs.
  const clusterView=monitoring&&(current.startsWith("rf:")||current==="all"&&observed.length>0);
  $("global-wlc").closest("label").hidden=Boolean(blocked)||clusterView||!scope;
  $("scope-label").textContent=clusterView?"클러스터":"조회 범위";
  const choices=[["all",clusterView?(view==="overview"?"전체 요약":"전체 클러스터 및 기타 장비"):"전체 장비"],
    ...observed.map(g=>[g.id,g.name+" ("+g.controllers.length+"대)"]),
    ...(scope?.groups||[]).map(g=>["group:"+g.id,"수동 그룹 · "+g.name+" "+g.controllers.length+"대"]),
    ...(scope?.management_areas||[]).map(a=>["management:"+a.id,"MM 관리 영역 "+a.id+" ("+a.controllers.length+"대)"]),
    ["standalone","단독 WLC"],["unconfirmed","미확인 WLC"]];
  if(!choices.some(([id])=>id===current))choices.push([current,"현재 선택 범위 확인 대기"]);
  // A placeholder keeps “전체 요약” available as an explicit choice.
  if(blocked)choices.unshift(["",bookmarkFailure?"범위를 다시 선택하세요":"저장된 범위 확인 중"]);
  const signature=JSON.stringify(choices);
  if(select.dataset.catalog!==signature){
    select.replaceChildren(...choices.map(([id,label])=>new Option(label,id)));
    if(blocked)select.options[0].disabled=true;
    select.dataset.catalog=signature;
  }
  select.value=blocked?"":current;
  scopedControllerOptions();
  return clusterView;
}
function loadGlobalClusterScope(){
  if(expired||clusterScopeCatalogRequest||Date.now()-clusterScopeCatalogAt<10000)return;
  const generation=sessionGeneration;
  const pending=readScoped("/api/interests?service_scope=all&scope_only=1");
  clusterScopeCatalogRequest=pending;
  void pending.then(data=>{
    if(expired||sessionGeneration!==generation||!data?.observation_scope)return;
    clusterScopeCatalog=data.observation_scope;
    clusterScopeCatalogAt=Date.now();
    updateScopeBar();
  }).catch(()=>{}).finally(()=>{
    if(clusterScopeCatalogRequest===pending)clusterScopeCatalogRequest=null;
  });
}
function updateScopeBar(){
  const bar=$("scope-bar"), summary=$("scope-summary"), clearBtn=$("clear-global-wlc"), note=$("scope-note");
  if(!bar||!summary)return;
  const showBar=Boolean(unified&&!expired&&(boardView(view)||listView(view)||["observations","diagnostics","results","interest","pinned"].includes(view)));
  bar.hidden=!showBar;

  if(!showBar)return;
  const clusterView=paintGlobalClusterScope();
  window.awqmSyncCollectionScope?.();
  loadGlobalClusterScope();
  const selectedWlc=boardFilters.controller||"";
  const group=overviewData?.service_ap_monitoring;
  const n=(desktopHost?overviewData?.registered_wlc_count:null)??overviewData?.controller_count??registeredWlcCatalog.length;
  const total=n?n+"대":"등록 WLC";
  const selectedName=$("global-cluster-scope").selectedOptions[0]?.textContent;
  const detail=boardFilters.cluster_group&&boardFilters.cluster_group===group?.selected_group&&group.group_expected_wlcs!=null?
    " · 그룹 관측 "+group.group_observed_wlcs+" / "+group.group_expected_wlcs+"대":"";
  if(primaryScopeSelected()||view==="observations"){
    summary.textContent=primaryScopeSelected()?(selectedName||"선택 범위")+(selectedWlc?" · WLC 한정 "+selectedWlc:"")+detail:
      selectedWlc?"WLC 한정 "+selectedWlc:"";
  }else{
    summary.textContent=selectedWlc?"선택 WLC "+selectedWlc:
      boardView(view)?"적용 범위: 전체 등록 WLC ("+total+" 전체 집계)":"";
  }
  // The picker is also hidden while its catalog loads. Only suppress the
  // WLC total when a confirmed cluster selection actually replaces it.
  if(clusterView&&!selectedWlc)summary.textContent=detail;
  if(clearBtn){
    clearBtn.hidden=!selectedWlc&&!primaryScopeSelected();
    clearBtn.textContent=selectedWlc?"WLC 한정 해제":view==="overview"?"전체 요약 보기":"전체 범위 보기";
  }
  if(note&&!note.textContent&&listView(view)){
    note.textContent="선택한 범위와 조회 조건을 적용합니다.";
  }
}
function syncControllerScope(controller, updateRecent=true, keepPrimary=true) {
  if(!pendingPrivateBookmark)bookmarkFailure="";
  if((boardFilters.controller||"")!==controller||!keepPrimary){
    // Primary changes and private bookmark restores replace the entire scope.
    // Invalidate outstanding reads before accepting an older WLC's first frame.
    overviewReview=null;
    resetOperatorDisplay();
    resetApComparison();
    resetOperatorReturnScope();
    resetOperatorNotifications();
    overviewSparklines.clear();
    clearDetail();
    analysisTarget=null;
    incidentPage=1;
    incidentsHubState.formalPage=1;
    obsHubState.areaId="";obsHubState.areaPicked=false;obsHubState.areaChipId="";obsHubState.apModelId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
    incidentsHubState.hourly=null;
    incidentsHubState.targetId="";
    incidentsHubState.targetLabel="";
    incidentsHubState.autoRun=false;
    incidentIndexState.current.nocCohort=null;
  }
  const filters=controller?{controller}:{};
  if(keepPrimary&&boardFilters.cluster_group)filters.cluster_group=boardFilters.cluster_group;
  if(keepPrimary&&boardFilters.management_area)filters.management_area=boardFilters.management_area;
  if(keepPrimary&&boardFilters.rf_group)filters.rf_group=boardFilters.rf_group;
  if(keepPrimary&&boardFilters.service_scope)filters.service_scope=boardFilters.service_scope;
  boardFilters=filters;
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
  else if(view==="pinned"){render();}
  else if(boardView(view)){render();refresh(true);}
  else if(view==="observations"){
    const keepRecords=listView(view);
    incidentPage=1;incidentCutoff=null;incidentsHubState.candidatePage=1;incidentsHubState.formalPage=1;
    if(incidentsHubState.targetKind==="wlc"&&controller)incidentsHubState.targetId=controller;
    renderObservationsHub($("content"));
    if(keepRecords)renderApRecords();
  }
  else navigate("overview");
}
const obsHubState={reviewMode:"review",pinsOnly:false,tab:"ap",apSubView:"physical",page:1,q:"",tabQueries:{wlc:"",ap:"",client:""},controller:"",band:"",freshness:"",risk_status:"",ssidKind:"all",ssidValue:"",ssidOptions:[],wlcOptions:[],quickRadio:"",radioFilterDetails:false,radioBands:[],serial:0,debounceTimer:null,lastWlcRows:[],reload:null,returnToAp:null};

function collectionFailureSummary(value){
  const labels={timeout:"응답 시간 초과",parse:"출력 해석 실패·부분 수집",transport:"통신 오류",permission:"권한 부족",unsupported:"지원하지 않음"};
  if(value?.window_seconds!==86400||!Number.isInteger(value.observed_since_seconds)||
     value.observed_since_seconds<0||value.observed_since_seconds>86400||
     !Number.isInteger(value.total)||value.total<0||!Array.isArray(value.top))return "집계 자료 없음";
  const scope=value.observed_since_seconds<86400
    ?"이 실행에서 처음 시도한 지 "+Math.floor(value.observed_since_seconds/60)+"분"
    :"이 실행의 최근 24시간";
  if(value.total===0)return "기록된 실패 0건 · "+scope;
  const categories=value.top.slice(0,3).filter(item=>item&&Object.hasOwn(labels,item.category)&&
    Number.isInteger(item.count)&&item.count>0&&item.count<=value.total);
  if(!categories.length)return "집계 자료 없음";
  return categories.map(item=>labels[item.category]+" "+item.count+"건").join(" / ")+" · 전체 "+value.total+"건 · "+scope;
}

function apInventoryDeltaLabel(delta){
  if(!delta||![delta.added,delta.removed].every(n=>Number.isInteger(n)&&n>=0))return "";
  return "이전 AP 목록 대비 +"+delta.added+" / -"+delta.removed+" (장애 판정 아님)";
}

function wlcResourceCell(value,status,at) {
  const [label,hint]=unified.wlcResourceAvailability(value,status);
  const cell=el("span",label+(Number.isFinite(value)&&Number.isFinite(at)?" · 마지막 성공 "+kst(at):""));
  if(hint)cell.title=hint;
  return cell;
}
function wlcCPUHeadroom(daily){
  if(!Number.isFinite(daily?.headroom_pp))return "현재 CPU 미측정";
  const delta=daily.headroom_pp;
  return delta===0?"70% 보호선 도달":delta<0?"70% 보호선 "+Math.abs(delta)+"%p 초과":"70% 보호선까지 "+delta+"%p";
}
function wlcResourcePair(row) {
  const resource=row.resource_collection||{};
  const cell=el("span");
  cell.append(wlcResourceCell(row.cpu,resource.cpu_status)," / ",wlcResourceCell(row.memory,resource.memory_status,resource.memory_observed_at));
  const daily=resource.daily_cpu;
  if(Number.isFinite(daily?.peak_percent)){
    const summary=el("div","오늘 최고 "+daily.peak_percent+"% · "+wlcCPUHeadroom(daily),"obs-note");
    summary.title="최고 관측 "+kst(daily.peak_at)+" KST";
    cell.append(summary);
  }
  return cell;
}

function operatorWarningFrequency(data){
  if(!data||!["partial","observed","unavailable","withheld"].includes(data.state))return null;
  const panel=el("section",null,"operator-warning-rank");
  panel.append(el("h5","시간대별 경고 순위"));
  if(data.state==="withheld"){
    panel.append(el("p","기록 한도를 넘겨 시간대 순위를 표시하지 않습니다.","obs-note"));
    return panel;
  }
  if(data.state==="unavailable"){
    panel.append(el("p","집계할 수 있는 경고 기록이 없습니다. 미수집 시간은 정상으로 보지 않습니다.","obs-note"));
    return panel;
  }
  if(!Number.isSafeInteger(data.observed_count)||data.observed_count<0||data.observed_count>2048||
     !Array.isArray(data.rank)||data.rank.length>24)return null;
  const seen=new Set();
  let count=0,prior=null;
  for(const r of data.rank){
    if(!Number.isInteger(r?.hour)||r.hour<0||r.hour>23||seen.has(r.hour)||
       !Number.isInteger(r.count)||r.count<1||r.count>data.observed_count||
       (prior&&(r.count>prior.count||(r.count===prior.count&&r.hour<=prior.hour))))return null;
    seen.add(r.hour);count+=r.count;prior=r;
  }
  if(count!==data.observed_count)return null;
  const note=(data.state==="partial"?"일부 수집 기록 기준 · ":"")+"관측 경고 "+count+
    "건 · 실제 장애 건수는 아닙니다.";
  panel.append(el("p",note+" 기록이 없는 시간대는 순위에서 제외합니다.","obs-note"));
  if(!count)return panel;
  const hours=el("ol");
  hours.setAttribute("aria-label","KST 시간대별 관측 경고 횟수");
  for(const r of data.rank){
    const hour=String(r.hour).padStart(2,"0");
    const bar=el("meter");
    bar.max=data.rank[0].count;bar.value=r.count;
    bar.setAttribute("aria-hidden","true");
    const row=el("li");
    row.append(el("span",hour+":00~"+hour+":59"),bar,el("span",r.count+"건"));
    hours.append(row);
  }
  panel.append(hours);
  return panel;
}

function operatorEventTimelinePanel(scope,stillCurrent){
  const box=el("section",null,"obs-detail-section operator-event-timeline");
  box.id="operator-event-timeline";
  const trigger=el("button","최근 24시간 타임라인 보기");
  trigger.type="button";
  const status=el("p","버튼을 누르면 수집기가 이미 확인한 기록만 읽습니다.","obs-note");
  const content=el("div");
  status.setAttribute("role","status");
  box.append(el("h4","최근 24시간 이벤트"),trigger,status,content);
  const kinds=new Map([
    ["ap_flap","상태 반복 전환"],["ap_down_observed","AP 연결 끊김 관측"],["ap_recovered","AP 복구 관측"],
    ["ap_owner_change","소속 WLC 변경"],["command_isolation","명령 수집 격리"],
    ["command_delay","명령 응답 지연"],["firmware_change","펌웨어 변경"],
    ["rf_congestion","RF 혼잡 관측"],["rf_recovered","RF 혼잡 해소 관측"],
  ]);
  const validTime=at=>Number.isSafeInteger(at)&&at>=0&&at<253402268400;
  const slot=id=>typeof id==="string"&&/^[A-Za-z0-9_.-]{1,64}$/.test(id);
  const label=name=>typeof name==="string"&&/^[\p{L}\p{N} ._-]{1,128}$/u.test(name);
  const active=()=>stillCurrent()&&box.isConnected;
  trigger.onclick=async()=>{
    if(!active()||trigger.disabled)return;
    trigger.disabled=true;
    status.textContent="이벤트 기록을 읽는 중입니다.";
    content.replaceChildren();
    try{
      const data=await request("/api/observations/event-timeline?"+new URLSearchParams(scope));
      if(!active())return;
      if(data?.tz!=="KST"||!validTime(data.start)||!validTime(data.end)||data.end-data.start!==86400||
         !Array.isArray(data.events)||data.events.length>200||
         !["unavailable","limited_observation","observed_sources"].includes(data.status))throw Error("invalid event data");
      const frequency=operatorWarningFrequency(data.warning_frequency);
      if(data.status==="unavailable"){
        status.textContent="이 대상에서 읽을 수 있는 이벤트 기록이 없습니다. 정상 여부는 알 수 없습니다.";
        if(frequency)content.append(frequency);
        return;
      }
      const rows=data.events.filter(r=>kinds.has(r?.kind)&&validTime(r.at)&&r.at>=data.start&&r.at<=data.end&&
        slot(r.controller)&&label(r.target)&&(!r.from_controller||slot(r.from_controller)));
      if(rows.length!==data.events.length)throw Error("invalid event rows");
      const coverage=data.status==="limited_observation"?"기록 일부만 표시합니다. ":"";
      status.textContent=coverage+(rows.length?"이벤트 "+rows.length+"건"+(data.truncated===true?" (표시 한도에 도달)":"") :
        "확인된 이벤트가 없습니다. 미수집 또는 정상 여부는 별도 확인이 필요합니다.");
      content.append(el("p","조회 범위: "+kst(data.start)+" ~ "+kst(data.end)+
        " KST · 수집 기록은 실제 서비스 장애·원인을 확정하지 않습니다.","obs-note"));
      if(frequency)content.append(frequency);
      if(!rows.length)return;
      const grouped=new Map();
      const groupable=new Set(["ap_flap","ap_down_observed","rf_congestion"]);
      if(Array.isArray(data.warning_groups)&&data.warning_groups.length<=rows.length/2){
        let next=0;
        for(const span of data.warning_groups){
          const i=span?.first,n=span?.count;
          if(!Number.isSafeInteger(i)||!Number.isSafeInteger(n)||i<next||n<2||i+n>rows.length){
            grouped.clear();break;
          }
          const first=rows[i], cluster=rows.slice(i,i+n);
          if(!groupable.has(first.kind)||cluster.some((r,j)=>r.target_kind!=="ap"||r.kind!==first.kind||
            r.controller!==first.controller||r.source!==first.source||r.target!==first.target||
            r.from_controller||r.command||first.at-r.at>1800||(j>0&&cluster[j-1].at<=r.at))){
            grouped.clear();break;
          }
          grouped.set(i,cluster);
          next=i+n;
        }
      }
      if(grouped.size)content.append(el("p",
        "30분 안에 이어진 같은 AP의 같은 경고를 한 줄로 묶었습니다. 장애가 계속됐다는 뜻은 아닙니다.","obs-note"));
      const display=[];
      for(let i=0;i<rows.length;){
        const r=rows[i],cluster=grouped.get(i);
        let timeCell=kst(r.at);
        if(cluster){
          const details=el("details",null,"operator-event-group"),times=el("ul");
          details.append(el("summary","같은 AP 경고 "+cluster.length+"건 · 시각 펼치기"),times);
          for(const observed of cluster)times.append(el("li",kst(observed.at)+" KST"));
          timeCell=details;
        }
        display.push([timeCell,kinds.get(r.kind),r.target,
          (r.from_controller?r.from_controller+" → ":"")+r.controller+
          (typeof r.command==="string"&&/^show [a-z -]{1,55}$/.test(r.command)?" · "+r.command:"")]);
        i+=cluster?.length||1;
      }
      const wrap=table(["관측 시각 (KST)","이벤트","대상","WLC / 명령"],display,false);
      wrap.tabIndex=0;
      wrap.setAttribute("role","region");
      wrap.setAttribute("aria-label","운영 이벤트 기록");
      content.append(wrap);
    }catch{
      if(active())status.textContent="이벤트 기록을 조회할 수 없습니다. 대상을 다시 확인해 주세요.";
    }finally{
      if(active())trigger.disabled=false;
    }
  };
  return box;
}

function wlcDailyCollectionPanel(id,stillCurrent){
  const box=el("section",null,"obs-detail-section");
  box.id="wlc-daily-collection";
  const trigger=el("button","오늘 수집 집계 보기");
  trigger.type="button";
  const content=el("div"),status=el("p","요청할 때만 이 WLC의 오늘 수집 기록을 읽습니다.","obs-note");
  status.setAttribute("role","status");
  box.append(el("h4","오늘 명령별 수집 · 응답 시간"),trigger,status,content);
  const qty=n=>Number.isSafeInteger(n)&&n>=0;
  const times=n=>unified.measure(n)+"회";
  const duration=n=>Number.isFinite(n)&&n>=0&&n<=600000;
  const responseTime=n=>duration(n)?unified.measure(n)+" ms":"미측정";
  trigger.onclick=async()=>{
    if(trigger.disabled||!stillCurrent()||!box.isConnected)return;
    trigger.disabled=true;
    status.textContent="수집 집계를 읽는 중입니다.";
    content.replaceChildren();
    try{
      const {collection:d}=await request("/api/observations/wlc-daily-collection?"+new URLSearchParams({id}));
      if(!stillCurrent()||!box.isConnected)return;
      if(!qty(d?.attempts)||!d.attempts||!qty(d.timed)||d.timed>d.attempts||
         !qty(d.first_at)||!qty(d.last_at)||d.first_at>d.last_at||!Array.isArray(d.commands)||d.commands.length>64){
        status.textContent="오늘 수집 집계 자료 없음";
        return;
      }
      status.textContent="오늘 완료한 수집 시도 "+times(d.attempts)+" · 평균 응답 "+responseTime(d.timed?d.average_ms:null)+
        " (시간 확인 "+times(d.timed)+")";
      const rows=d.commands.filter(r=>typeof r?.command==="string"&&r.command.length<=96&&
        qty(r.attempts)&&r.attempts>0&&qty(r.timed)&&r.timed<=r.attempts);
      const ceiling=Math.max(1,...rows.filter(r=>r.timed&&duration(r.average_ms)).map(r=>r.average_ms));
      content.append(el("p","관측 기간: "+kst(d.first_at)+" ~ "+kst(d.last_at)+
        " KST · 현재 수집기가 관측한 건만 집계합니다. 평균은 시간이 확인된 성공 응답 기준입니다.","obs-note"));
      if(!rows.length)return;
      const summaryRows=rows.map(r=>{
        const bar=el("div",r.timed&&duration(r.average_ms)?responseTime(r.average_ms):"미측정");
        if(r.timed&&duration(r.average_ms)){
          const meter=el("meter",null,"wlc-command-response-bar");
          meter.max=ceiling;meter.value=r.average_ms;
          meter.setAttribute("aria-hidden","true");
          bar.append(meter);
        }
        return [r.command,times(r.attempts),times(r.timed),bar];
      });
      const wrap=table(["명령","수집 시도","시간 확인","평균 응답"],summaryRows,false);
      wrap.classList.add("wlc-command-response");
      wrap.tabIndex=0;
      wrap.setAttribute("role","region");
      wrap.setAttribute("aria-label","명령별 응답 시간");
      content.append(wrap);
    }catch{
      if(stillCurrent()&&box.isConnected)status.textContent="수집 집계를 조회하지 못했습니다.";
    }finally{
      if(stillCurrent()&&box.isConnected)trigger.disabled=false;
    }
  };
  const trendTrigger=el("button","최근 7일 수집 추이 보기"),trendResult=el("div");
  const trendStatus=el("p","요청할 때만 최근 7일 관측을 표시합니다.","obs-note");
  trendTrigger.type="button";trendStatus.setAttribute("role","status");
  box.append(trendTrigger,trendStatus,trendResult);
  trendTrigger.onclick=async()=>{
    const active=()=>!expired&&stillCurrent()&&box.isConnected&&!document.body.dataset.sessionPending;
    if(!active()||trendTrigger.disabled)return;
    trendTrigger.disabled=true;trendResult.replaceChildren();trendStatus.textContent="7일 수집 추이를 읽는 중입니다.";
    try{
      const {collection:d}=await request("/api/observations/wlc-daily-collection?"+new URLSearchParams({id,days:"7"}));
      if(!active())return;
      if(d==null){trendStatus.textContent="이 WLC의 수집 추이 미측정";return;}
      if(d.tz!=="KST"||d.basis!=="current_collection_runtime"||!qty(d.day_start_at)||
         (d.day_start_at+32400)%86400!==0||!Array.isArray(d.days)||d.days.length!==7||
         !d.days.every((r,i)=>r?.day_start_at===d.day_start_at-(6-i)*86400&&(
          r.attempts===null&&r.success===null&&r.timed===null&&r.average_ms===null&&r.success_percent===null||
          qty(r.attempts)&&r.attempts>0&&qty(r.success)&&r.success<=r.attempts&&qty(r.timed)&&r.timed<=r.success&&
          Number.isFinite(r.success_percent)&&r.success_percent>=0&&r.success_percent<=100&&
          (r.timed?duration(r.average_ms):r.average_ms===null)&&
          qty(r.first_at)&&qty(r.last_at)&&r.first_at>=r.day_start_at&&r.first_at<=r.last_at&&r.last_at<r.day_start_at+86400
         )))throw Error("invalid collection trend");
      const speedMax=Math.max(1,...d.days.map(r=>r.average_ms??0));
      const graph=(text,value,max)=>{
        const cell=el("div",text);
        if(value!==null){
          const meter=el("meter",null,"wlc-command-response-bar");
          meter.min=0;meter.max=max;meter.value=value;meter.setAttribute("aria-hidden","true");cell.append(meter);
        }
        return cell;
      };
      const rows=d.days.map(r=>{
        const date=unified.operatorAbsoluteKst(r.day_start_at)?.slice(0,10)||"미확인";
        if(r.attempts===null)return [date,"미측정","미측정","미측정"];
        return [date+(r.day_start_at===d.day_start_at?" (오늘)":""),
          times(r.success)+"/"+times(r.attempts),
          graph(unified.measure(r.success_percent)+"%",r.success_percent,100),
          graph(responseTime(r.average_ms),r.average_ms,speedMax)];
      });
      const plot=table(["날짜 (KST)","성공 / 시도","수집 성공률","평균 응답"],rows,false);
      plot.setAttribute("role","region");plot.setAttribute("aria-label","최근 7일 수집 성공률과 평균 응답");plot.tabIndex=0;
      trendResult.append(plot);
      trendStatus.textContent="현재 수집기가 실제 완료한 시도만 집계합니다. 재시작·미수집 구간은 미측정이며, 응답 평균에는 시간이 확인된 성공만 포함합니다.";
    }catch{if(active())trendStatus.textContent="수집 추이를 조회하지 못했습니다.";}
    finally{if(active())trendTrigger.disabled=false;}
  };
  return box;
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
      status.replaceChildren(wlcResourceCell(d?.percent,state,info.observed_at));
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

function wlcSlowLinkPanel(id,stillCurrent){
  const box=el("section",null,"obs-detail-section");
  box.id="wlc-link-settings";
  const state=el("p","저속망 설정 조회 중");
  const toggle=el("button","저속망 설정 확인 중");
  toggle.type="button";toggle.hidden=true;
  state.setAttribute("aria-live","polite");
  box.append(el("h4","원거리·VPN 저속망"),state,toggle);
  const current=()=>box.isConnected&&stillCurrent();
  async function read(){
    try{
      const info=await request("/api/controller-link?"+new URLSearchParams({id}));
      if(!current())return;
      if(typeof info?.wan_slow_link!=="boolean")throw Error("invalid link preference");
      const enabled=info.wan_slow_link;
      state.textContent=enabled?"저속망 켜짐 · 명령 응답 대기 1.5배 (회차 한도 90초)":"저속망 꺼짐 · 기본 응답 대기 적용";
      toggle.hidden=false;toggle.disabled=false;
      toggle.textContent=enabled?"저속망 끄기":"저속망 켜기";
      toggle.onclick=async()=>{
        toggle.disabled=true;
        try{
          const r=await hostFetch("/api/controller-link/configure",{
            method:"POST",body:new URLSearchParams({id,enabled:enabled?"off":"on"})});
          if(!r.ok)throw Error("link setting failed");
          if(current())await read();
        }catch{
          if(current()){state.textContent="저속망 설정을 바꾸지 못했습니다.";toggle.disabled=false;}
        }
      };
    }catch{
      if(current()){state.textContent="저속망 설정을 확인할 수 없습니다.";toggle.hidden=true;}
    }
  }
  queueMicrotask(()=>{if(current())read();});
  return box;
}

function validPlannedWlcSeconds(value){
  return Number.isSafeInteger(value)&&value>=0&&value<=14400;
}
function updatePlannedWlcLabel(label, value){
  if(validPlannedWlcSeconds(value))label.dataset.plannedWlcUntil=String(performance.now()+value*1000);
  const remainingMs=Math.max(0,Number(label.dataset.plannedWlcUntil)-performance.now());
  const active=remainingMs>0;
  let wording="";
  if(active&&remainingMs<60000){
    wording="1분 미만";
  }else if(active){
    const minutes=Math.ceil(remainingMs/60000), hours=Math.floor(minutes/60), rest=minutes%60;
    wording=hours?(hours+"시간"+(rest?" "+rest+"분":"")):(rest+"분");
  }
  const next=active?"점검 모드 적용 중 · "+wording+" 남음":"점검 모드 꺼짐";
  if(label.textContent!==next)label.textContent=next;
  label.hidden=!active&&label.dataset.badge==="true";
  const off=label.parentElement?.querySelector("[data-plan-mode=off]");
  if(off&&off.parentElement?.dataset.saving!=="true")off.disabled=!active;
}
function wlcPlannedMaintenancePanel(row, stillCurrent){
  const box=el("section",null,"obs-detail-section");
  box.id="wlc-planned-maintenance";
  const label=el("p"), controls=el("div",null,"obs-detail-actions"), noticeLine=el("p");
  label.setAttribute("role","status");
  noticeLine.setAttribute("aria-live","polite");
  box.append(el("h4","계획 점검 설정"),label,
    el("p","수집과 결과 기록은 계속돼요. 이 WLC의 알림만 잠시 끄고, 점검 중 시작한 시도는 성공률 계산에서 제외해요."),
    controls,noticeLine);
  const admin=$("role")?.dataset.role==="admin";
  const buttons=[];
  if(desktopHost||admin){
    for(const [mode,title] of [["1h","1시간"],["4h","4시간"],["off","점검 해제"]]){
      const button=el("button",title);
      button.type="button";button.dataset.planMode=mode;
      button.onclick=async()=>{
        if(!stillCurrent()||controls.dataset.saving==="true")return;
        const fields=new URLSearchParams({id:row.id,mode,offer_undo:"1"});
        clearOperatorActionUndo("wlc-maintenance");
        if(!desktopHost){
          const csrf=document.querySelector("input[name=csrf]")?.value;
          if(!csrf)return;
          fields.set("csrf",csrf);
        }
        controls.dataset.saving="true";
        noticeLine.textContent="";
        for(const b of buttons)b.disabled=true;
        const generation=sessionGeneration;
        const current=()=>stillCurrent()&&box.isConnected&&generation===sessionGeneration;
        try{
          const path=desktopHost?"/api/controller-planned-maintenance":"/api/admin/controller-planned-maintenance";
          const response=await hostFetch(path,{method:"POST",body:fields,cache:"no-store"});
          if(!response.ok)throw Error("WLC maintenance rejected");
          const data=await response.json();
          if(!validPlannedWlcSeconds(data?.remaining_seconds))throw Error("invalid WLC maintenance result");
          if(!expired&&generation===sessionGeneration){
            resetOperatorNotifications();
            if(boardView(view))void refresh(true);
            else if(view==="observations")void obsHubState.reload?.();
          }
          if(current())updatePlannedWlcLabel(label,data.remaining_seconds);
          if(!expired&&generation===sessionGeneration&&/^[a-f0-9]{32}$/.test(data.undo_receipt||"")){
            offerOperatorActionUndo("wlc-maintenance","WLC 계획 점검 표시를 변경했습니다.",
              "WLC 계획 점검 실행 취소",async undoCurrent=>{
                if(!undoCurrent())return;
                const retry=new URLSearchParams({id:row.id,undo:data.undo_receipt});
                if(!desktopHost){
                  const csrf=document.querySelector("input[name=csrf]")?.value;
                  if(!csrf)return;
                  retry.set("csrf",csrf);
                }
                const reply=await hostFetch(path,{method:"POST",body:retry,cache:"no-store"});
                if(expired||generation!==sessionGeneration)return;
                if(reply.status===409){notice("점검 시간이 지났거나 설정이 바뀌어 되돌리지 않았습니다.");return;}
                if(!reply.ok){notice("WLC 계획 점검을 되돌리지 못했습니다.");return;}
                const restored=await reply.json();
                if(expired||generation!==sessionGeneration||!validPlannedWlcSeconds(restored?.remaining_seconds))return;
                resetOperatorNotifications();
                if(current())updatePlannedWlcLabel(label,restored.remaining_seconds);
                if(boardView(view))void refresh(true);
                else if(view==="observations")void obsHubState.reload?.();
                notice("WLC 계획 점검을 이전 상태로 되돌렸습니다.");
              });
          }
        }catch{
          if(current())noticeLine.textContent="점검 모드를 변경하지 못했어요.";
        }finally{
          if(current()){
            delete controls.dataset.saving;
            for(const b of buttons)b.disabled=false;
            updatePlannedWlcLabel(label);
          }
        }
      };
      buttons.push(button);controls.append(button);
    }
  }else controls.hidden=true;
  updatePlannedWlcLabel(label,row.planned_maintenance_seconds);
  return box;
}

function operatorApCapacityPanel(slot,stillCurrent){
  const pane=el("section",null,"obs-detail-section"), out=el("div"), status=el("p","","obs-note");
  const controls=el("div",null,"obs-detail-actions"), label=el("label","AP 전체 단말 참고선 (대) ");
  const input=el("input"), trigger=el("button","교체·증설 검토 후보 보기");
  input.type="number";input.min="1";input.max="1000";input.step="1";input.value="60";
  trigger.type="button";pane.id="operator-ap-capacity";status.setAttribute("role","status");
  label.append(input);controls.append(label,trigger);
  pane.append(el("h4","AP 교체·증설 검토"),controls,
    el("p","같은 AP의 최근 완료된 KST 7일 중 3일 이상 관측되고, 서로 다른 2일 이상 단말 참고선에 도달한 경우입니다. 장비 교체 필요를 확정하지 않습니다.","obs-note"),
    status,out);
  input.addEventListener("input",()=>{
    out.replaceChildren();status.textContent="참고선이 바뀌었습니다. 후보를 다시 조회하세요.";
  });
  trigger.onclick=async()=>{
    const generation=sessionGeneration;
    const active=()=>!expired&&stillCurrent()&&pane.isConnected&&generation===sessionGeneration&&
      !document.body.dataset.sessionPending;
    if(trigger.disabled||!active())return;
    const threshold=Number(input.value);
    const integer=(value,lo,hi)=>Number.isSafeInteger(value)&&value>=lo&&value<=hi;
    if(!integer(threshold,1,1000)){
      status.textContent="참고선에 1~1,000 사이의 정수를 입력하세요.";return;
    }
    const q=new URLSearchParams({wlc:slot,threshold:String(threshold)});
    const matches=()=>{
      const now=new URLSearchParams({wlc:slot,threshold:String(Number(input.value))});
      return active()&&q.toString()===now.toString();
    };
    trigger.disabled=true;status.textContent="반복 관측한 단말 기록을 확인 중입니다.";out.replaceChildren();
    try{
      const payload=await request("/api/observations/ap-capacity-candidates?"+q);
      if(!matches())return;
      if(payload?.wlc!==slot)throw Error("capacity scope changed");
      const d=payload.capacity;
      if(d===null){
        status.textContent="현재 WLC에서 검증된 AP 단말 기록을 확인할 수 없습니다.";return;
      }
      if(d?.tz!=="KST"||d.basis!=="runtime_ap_total_peak"||d.threshold!==threshold||
         !integer(d.start,1,253402268400)||!integer(d.end,d.start,253402268400)||
         d.end-d.start!==7*86400||(d.end+32400)%86400!==0||
         !integer(d.considered,0,4096)||!integer(d.covered,0,d.considered)||
         !integer(d.candidate_count,0,d.covered)||!Array.isArray(d.rows)||
         d.rows.length!==Math.min(20,d.candidate_count)||!d.rows.every(r=>
           typeof r?.name==="string"&&r.name.length<=63&&/^AP-[0-9]{3,4}[A-Z]?$/.test(r.model)&&
           integer(r.measured_days,3,7)&&integer(r.high_days,2,r.measured_days)&&integer(r.peak,threshold,50000)))
        throw Error("invalid capacity candidate");
      status.textContent="KST · 3일 이상 관측한 AP "+d.covered+"/"+d.considered+"대 · 참고선 "+threshold+
        "대 · 후보 "+d.candidate_count+"대"+(d.candidate_count>20?" 중 상위 20대":"");
      if(d.rows.length)out.append(table(["AP","모델","참고선 도달","관측일","최고 단말"],
        d.rows.map(r=>[r.name,r.model,r.high_days+"일",r.measured_days+"/7일",r.peak+"대"]),false));
      else out.append(el("p",d.covered?"관측 범위에 반복 도달한 AP가 없습니다.":"비교할 AP 관측일이 부족합니다."));
      out.append(el("p",unified.operatorAbsoluteKst(d.start)+" ~ "+unified.operatorAbsoluteKst(d.end)+
        " (종료 제외) · 현재 실행에서 확인된 고유 단말 수입니다. 모델 정격이나 미측정일을 추정하지 않습니다.","obs-note"));
    }catch{if(matches())status.textContent="검토 후보를 조회할 수 없습니다.";}
    finally{if(active())trigger.disabled=false;}
  };
  return pane;
}

function operatorApStabilityPanel(slot,stillCurrent){
  const pane=el("section",null,"obs-detail-section"),out=el("div"),status=el("p","","obs-note");
  const trigger=el("button","주간 안정성 점수 보기");
  trigger.type="button";pane.id="operator-ap-weekly-stability";status.setAttribute("role","status");
  pane.append(el("h4","AP 주간 안정성 · 취약 AP 상위 10대"),trigger,
    el("p","최근 완료된 KST 7일 중 Down·반복 전환·단말 과밀·RF 혼잡을 모두 확인할 수 있었던 관측일만 비교합니다. 미측정은 정상으로 계산하지 않습니다.","obs-note"),
    status,out);
  trigger.onclick=async()=>{
    const generation=sessionGeneration;
    const active=()=>!expired&&stillCurrent()&&pane.isConnected&&generation===sessionGeneration&&
      !document.body.dataset.sessionPending;
    if(trigger.disabled||!active())return;
    const q=new URLSearchParams({wlc:slot});
    const matches=()=>{
      const current=new URLSearchParams({wlc:slot});
      return active()&&current.toString()===q.toString();
    };
    trigger.disabled=true;status.textContent="같은 AP의 주간 관측을 확인 중입니다.";out.replaceChildren();
    try{
      const payload=await request("/api/observations/ap-weekly-stability?"+q);
      if(!matches())return;
      if(payload?.wlc!==slot)throw Error("stability scope changed");
      const d=payload.stability;
      if(d===null){
        status.textContent="현재 WLC의 검증된 AP 관측을 확인할 수 없습니다.";return;
      }
      const integer=(v,lo,hi)=>Number.isSafeInteger(v)&&v>=lo&&v<=hi;
      const reasons=["down_days","flap_days","crowded_days","congested_days"];
      if(d?.tz!=="KST"||d.basis!=="sampled_ap_stability"||
         !integer(d.start,1,253402268400)||!integer(d.end,d.start,253402268400)||
         d.end-d.start!==7*86400||(d.end+32400)%86400!==0||
         !integer(d.client_threshold,1,1000)||!integer(d.rf_threshold,1,100)||
         !integer(d.considered,0,4096)||!integer(d.scored,0,d.considered)||
         !Array.isArray(d.rows)||d.rows.length!==Math.min(10,d.scored)||!d.rows.every(r=>
           typeof r.name==="string"&&r.name.length<=63&&integer(r.score,0,100)&&integer(r.observed_days,3,7)&&
           reasons.every(k=>integer(r[k],0,r.observed_days))))throw Error("invalid AP stability");
      status.textContent="점수를 낸 AP "+d.scored+"/"+d.considered+"대 · 낮은 점수부터 표시";
      if(!d.scored){
        out.append(el("p","네 항목이 모두 확인된 날짜가 3일 이상인 AP가 아직 없습니다."));
        return;
      }
      out.append(table(["AP","안정성","공동 관측","Down","반복 전환","단말 과밀","RF 혼잡"],
        d.rows.map(r=>[r.name,r.score+"점",r.observed_days+"/7일",...reasons.map(k=>r[k]+"일")]),false));
      out.append(el("p",unified.operatorAbsoluteKst(d.start)+" ~ "+unified.operatorAbsoluteKst(d.end)+
        " (종료 제외) · 100점에서 항목별 감점은 최대 25점입니다. AP 합산 단말 "+d.client_threshold+
        "대·채널 사용률 "+d.rf_threshold+"% 참고선, 현재 실행의 관측만 사용하며 가동률이나 장애 판정이 아닙니다.","obs-note"));
    }catch{if(matches())status.textContent="AP 주간 안정성 점수를 확인할 수 없습니다.";}
    finally{if(active())trigger.disabled=false;}
  };
  return pane;
}

function wlcPinControl(id,proof,current,onChange){
  if(typeof id!=="string"||!/^[A-Za-z0-9_.-]{1,64}$/.test(id))return null;
  const pin=el("button",null,"operator-wlc-pin");
  pin.type="button";pin.dataset.focusKey="obs-wlc-pin-"+id;
  pin.title="현재 탭에서만 고정 · 수집 순서와 WLC 카드 위치는 바뀌지 않습니다.";
  function sync(){
    const pinned=wlcListPins.has(id);
    pin.textContent=pinned?"★ 관심 고정 해제":"☆ 관심 고정";
    pin.setAttribute("aria-pressed",String(pinned));
    pin.setAttribute("aria-label",id+(pinned?" 관심 고정 해제":" 관심 고정"));
  }
  pin.onclick=()=>{
    if(!pin.isConnected||expired||document.body.dataset.sessionPending||!current())return;
    if(wlcListPins.has(id)){wlcListPins.delete(id);wlcListPinRefs.delete(id);}
    else if(wlcListPins.size<INTEREST_LIMIT){
      wlcListPins.add(id);
      if(unified.operatorApToken(proof))wlcListPinRefs.set(id,proof);
    }else{notice("WLC는 최대 "+INTEREST_LIMIT+"대까지 고정할 수 있습니다.");return;}
    sync();onChange?.();
  };
  sync();
  return pin;
}

async function mountWlcInterests(host,row,current){
  // Overview cards do not carry a per-user note identity. Only a confirmed
  // binding may open a memo or be included in a portable pin backup.
  let proof=row.operator_note_id;
  if(!unified.operatorApToken(proof)&&operatorApContextUsable()){
    try{
      const choices=await privateBookmarkWlcChoices();
      proof=choices.find(item=>item.id===row.id)?.proof;
    }catch{} // Session-only pins remain available without a trusted identity.
  }
  if(!current()||!host.isConnected||document.body.dataset.sessionPending)return;
  const pin=wlcPinControl(row.id,proof,current);
  if(pin)host.append(pin,el("small","현재 탭에서만 유지 · AP 상태 → 관심 대상 관리 → 내 관심 장비"));
  const memo=operatorWlcNoteEditor(proof,current);
  if(memo){
    const wrap=el("details",null,"obs-detail-section"),summary=el("summary","WLC 메모");
    const icon=operatorNoteBadge(proof,"wlc");
    if(icon)summary.append(icon);
    wrap.append(summary,memo);host.after(wrap);
  }
}

function openControllerOverview(id){
  navigate("overview");
  if(view!=="overview"||expired)return;
  clearDetail();
  if(desktopHost){window.awqmOpenDeviceControl?.(id);return;}
  applyScope({controller:id});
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
  // UI-016: Exact 4 shortcuts (AP 보기, 단말 보기, 수집 진단, CLI 원문 보기).
  const actions=el("div",null,"obs-detail-actions v15-wlc-shortcuts");
  const goAp=el("button","AP 보기");
  goAp.type="button";goAp.dataset.wlcShortcut="ap";
  goAp.addEventListener("click",()=>jumpObservation("ap",row.id));
  const goClient=el("button","단말 보기");
  goClient.type="button";goClient.dataset.wlcShortcut="client";
  goClient.addEventListener("click",()=>jumpObservation("client",row.id));
  const goDiag=el("button","수집 진단");
  goDiag.type="button";goDiag.dataset.wlcShortcut="diagnostics";
  goDiag.addEventListener("click",()=>openDiagnostics(row.id));
  const latest=el("button","CLI 원문 보기"), capState=el("span");
  latest.type="button";latest.id="wlc-latest-capture";latest.dataset.wlcShortcut="cli";
  latest.dataset.owner=row.id;capState.id="wlc-capture-state";
  latest.setAttribute("aria-describedby",capState.id);
  if(desktopHost){
    latest.disabled=true;
    latest.onclick=()=>window.localCapture?.openLatestFor(row.id);
  }else{
    latest.disabled=true;
    latest.title="로컬 Desktop 진단 전용";
    capState.textContent="로컬 Desktop 진단 전용";
    capState.className="obs-note";
  }
  actions.append(goAp,goClient,goDiag,latest,capState);

  const m=row.membership||{};
  const maintBadge=window.AwqmV15Panels?.maintenanceStatusBadge
    ? window.AwqmV15Panels.maintenanceStatusBadge(row.maintenance_status, row)
    : el("span", validPlannedWlcSeconds(row.planned_maintenance_seconds) ? "계획 점검 중" : "정상 운영");
  const basicSec=el("section",null,"obs-detail-section");
  const ageText=Number.isFinite(row.last_success_at)
    ? kst(row.last_success_at)+" KST ("+Math.max(0,Math.floor(Date.now()/1000-row.last_success_at))+"초 전)"
    : "미확인";
  const summaryRows=[
    ["WLC ID / 호스트네임",row.id+(row.hostname?" · "+row.hostname:"")],
    ["관리 IP",row.management_ip||"권한 범위 외 / 미표시"],
    ...(row.model?[["모델",row.model]]:[]),
    ["연결 · 신선도",row.ssh_connection?.label||"미확인"],
    ["계획 점검 상태",maintBadge],
    ["클러스터 · 역할",(unified?.stateLabel?unified.stateLabel(m.state||"unknown"):m.state||"미확인")+(m.role?" ("+unified.observedRole(row)+")":"")+" · "+(crossLabels[row.cross_check?.status]||"미관측")],
    ["CPU / 메모리",wlcResourceCell(row.cpu,row.resource_collection?.cpu_status,row.resource_collection?.cpu_observed_at)+" / "+wlcResourceCell(row.memory,row.resource_collection?.memory_status,row.resource_collection?.memory_observed_at)],
    ["AP 부하",loadText(row.ap_load)],
    ["단말 부하",loadText(row.client_load)],
    ["마지막 정상 관측",ageText],
    ["다음 예정",kst(row.next_due_at)],
  ];
  basicSec.append(el("h4","WLC 요약"),table(["항목","관측값"],summaryRows));
  const detailProof=unified.controllerDetail(row,data);
  if(detailProof)basicSec.append(detailProof);

  const current=()=>!expired&&selected===detailTicket;
  const interests=el("div",null,"panel-tools");
  interests.append(operatorIncidentLineButton("wlc",{
    available:data?.available,paused:data?.paused,published_at:data?.published_at,ssh_connection:row.ssh_connection
  },current));
  out.replaceChildren(
    el("h3",(row.hostname||row.id)+" · WLC 요약"),
    el("p","등록·수집·부하 핵심 요약입니다. 현황 → WLC 수집 상태에서 수집 내역을, AP 상태에서 시간대별 조회와 AP 안정성을 확인하세요.","obs-note"),
    actions,
    ...(desktopHost?[unified.button("이 장비 수집 관리",()=>openControllerOverview(row.id))]:[]),
    interests, basicSec
  );
  void mountWlcInterests(interests,row,current);
  if(desktopHost)window.localCapture?.refreshShortcut();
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
    const linked=detail.radios?.find(row=>row.focus_id&&row.focus_generation);
    if(linked&&stillCurrent()){
      const label=linked.focus_generation!==generation?"기록만 저장됨":
        ["waiting","first_sample"].includes(data.phase)?"첫 표본 대기":
        ["measured","partial"].includes(data.phase)?"측정 중":state.textContent;
      for(const note of $("detailBody").querySelectorAll("[data-focus-measurement]")){
        if(note.dataset.focusMeasurement===String(linked.focus_id))note.textContent="집중 관측 · "+label;
      }
    }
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
  // Opening a panel only reads local state. Scheduling requires an explicit operator action.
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
const apSelection=new Set();
let apSelectionScope=null;
function operatorRepresentativeRadio(detail){
  const priority={danger:0,watch:1,incomplete:2,normal_reference:3};
  const rank=radio=>Object.hasOwn(priority,radio.observation_attention?.status)?
    priority[radio.observation_attention.status]:4;
  const rows=Array.isArray(detail?.radios)?detail.radios:[];
  return rows.filter(r=>r?.display_fresh===true).sort((a,b)=>rank(a)-rank(b))[0];
}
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
// Recent AP shortcuts have no cluster key. The physical list has its own
// server-resolved scope, independent of those account-wide shortcuts.
function apSelectionContext(){
  return operatorApContextUsable()&&view==="observations"&&observationKey()==="ap";
}
function renderApComparison(){
  $("operator-ap-comparison")?.remove();
  if(!apComparison.length||!(comparisonContext()||apSelectionContext()))return;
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
let markedApButton=null, apLastViewed=null, markedRecentApButton=null;
function apListReadingScope(){
  return view==="observations"&&observationKey()==="ap"?
    JSON.stringify([sessionGeneration,obsHubState.q,obsHubState.reviewMode,observationScope()]):null;
}
// When the selected AP leaves a filtered page the old row is not proof of
// its new state. Ask for the verified physical ID under the same scope. A
// name search or falling back to all WLCs could show the wrong equipment.
function apAccessMessage(error){
  if(error?.status===403)return "현재 계정에 이 AP를 조회할 권한이 없습니다.";
  if([400,404,409].includes(error?.status))return "선택한 범위에서 이 AP의 소속을 확인할 수 없습니다.";
  return "이 AP의 상태를 불러오지 못했습니다. 다시 조회하세요.";
}
let apReturnNotice=null;
function clearApReturnNotice(){
  if(!apReturnNotice)return;
  apReturnNotice.read.abort();
  apReturnNotice.node.remove();
  apReturnNotice=null;
}
function showApReturnNotice(origin){
  const panel=$("obs-panel"), body=panel?.querySelector(".obs-hub-body");
  if(!body||expired||!origin?.scope||origin.scope!==apListReadingScope()||
     !unified?.operatorApToken(origin.id)||document.body.dataset.sessionPending)return;
  clearApReturnNotice();
  const node=el("div",null,"ap-return-notice");
  const summary=el("div"),message=el("span","목록이 바뀌어 현재 상태를 확인하고 있습니다.");
  node.id="ap-return-notice";
  message.setAttribute("role","status");
  summary.append(el("strong","방금 본 "+origin.name),message);
  const reopen=el("button","다시 보기");
  reopen.type="button";reopen.setAttribute("aria-controls","detail");
  reopen.setAttribute("aria-label",origin.name+" 다시 보기");
  node.append(summary,reopen);
  const read=new AbortController(),entry={node,read,reopen,scope:origin.scope};
  apReturnNotice=entry;
  panel.insertBefore(node,$("obs-empty-result")||body);
  const current=()=>entry===apReturnNotice&&node.isConnected&&!expired&&
    !document.body.dataset.sessionPending&&origin.scope===apListReadingScope()&&$("detail").hidden;
  reopen.onclick=()=>{
    if(!current())return;
    void openApDetail(origin.id,0,boardFilters.controller||"",null,null,origin);
    $("close").focus({preventScroll:true});
  };
  const params=new URLSearchParams({id:origin.id});
  readJson(scopeRequestPath("/api/observations/ap?"+params),read.signal).then(detail=>{
    if(!current())return;
    if(detail?.id!==origin.id||detail.identity_verified!==true||
       boardFilters.controller&&detail.controller!==boardFilters.controller&&!detail.controllers?.includes(boardFilters.controller))
      throw Object.assign(Error("unverified AP"),{status:409});
    const review=detail.review,status=review?.status;
    const label=({normal:"현재 정상",review:"확인 필요",unknown:"판단 불가"})[status]||"현재 상태 미확인";
    const ownerChanged=origin.owner&&detail.controller&&origin.owner!==detail.controller;
    const reason=({paused:"수집 일시정지",awaiting:"새 측정값 대기",unavailable:"수집 자료 미확인"})[review?.collection_state];
    const measurement=apMeasurementText(review?.last_measurement);
    const observation=measurement?(status==="unknown"?"마지막 측정 · ":"")+measurement:"";
    message.textContent=[label,ownerChanged?origin.owner+" → "+detail.controller:"",reason,
      observation||(!reason&&status==="unknown"?"최신 자료 부족":"")].filter(Boolean).join(" · ");
    if(status==="normal"||status==="unknown"||status==="review")message.dataset.status=status;
  }).catch(error=>{
    if(current())message.textContent=apAccessMessage(error);
  });
  reopen.focus();
}
function syncLastViewedAp(){
  const scope=apListReadingScope(), showing=$("detail").hidden;
  if(expired||!scope||apLastViewed?.scope!==scope)apLastViewed=null;
  const marker=apLastViewed&&showing&&unified?.operatorApToken(apLastViewed.id)?
    $("content").querySelector('[data-physical-ap="'+apLastViewed.id+'"]'):null;
  if(apReturnNotice&&(!showing||!apLastViewed||marker||scope!==apReturnNotice.scope||
     !apReturnNotice.node.isConnected)){
    const returnFocus=apReturnNotice.node.contains(document.activeElement);
    clearApReturnNotice();
    if(returnFocus&&showing)(marker||$("obs-hub-query"))?.focus({preventScroll:true});
  }
  // A keyed table patch can keep the button but replace its presentation.
  if(marker===markedRecentApButton&&(!marker||
     (marker.closest("tr")?.classList.contains("awqm-row-last-viewed")&&
      marker.parentElement?.querySelector(".operator-ap-last-viewed"))))return;
  if(markedRecentApButton){
    markedRecentApButton.closest("tr")?.classList.remove("awqm-row-last-viewed");
    markedRecentApButton.parentElement?.querySelector(".operator-ap-last-viewed")?.remove();
  }
  markedRecentApButton=marker;
  if(marker){
    marker.closest("tr")?.classList.add("awqm-row-last-viewed");
    marker.parentElement?.append(el("small","방금 본 AP","operator-ap-last-viewed"));
  }
}
function syncPhysicalApSelection(){
  syncLastViewedAp();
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
  }else void openApDetail(id,0,boardFilters.controller||"",null,null,
    {id,scope:apListReadingScope(),name:button.textContent});
}
function apClientSurgeBadge(ref){
  if(!ref?.reference_only||![ref.previous,ref.current,ref.previous_at,ref.observed_at].every(Number.isFinite))return null;
  const b=el("span","단말 급증(참고)","status-badge");
  b.dataset.apClientSurge="reference";
  b.title=ref.previous+"대 → "+ref.current+"대 · "+kst(ref.previous_at)+" ~ "+kst(ref.observed_at)+" KST";
  b.setAttribute("aria-label","단말 급증 참고: "+b.title);
  return b;
}

const apLossCaveat="실제 영향 단말 수 아님";
function apLossCountBadge(ref){
  if(ref?.reference_only!==true||!Number.isInteger(ref.measured_aps)||
     !Number.isInteger(ref.affected_aps)||ref.affected_aps<1||ref.measured_aps<0||
     ref.measured_aps>ref.affected_aps||!Number.isFinite(ref.observed_at))return null;
  const known=Number.isInteger(ref.clients)&&ref.clients>=0&&ref.measured_aps===ref.affected_aps;
  const value=known?ref.clients+"대":"미측정 · AP "+ref.measured_aps+"/"+ref.affected_aps+"대 확인";
  const text="이탈 직전 연결 단말 수(참고): "+value;
  const badge=el("span",text,"status-badge");
  badge.dataset.apLossCount="reference";
  badge.title=kst(ref.observed_at)+" KST · "+apLossCaveat;
  badge.setAttribute("aria-label",text+" · "+apLossCaveat);
  return badge;
}

function apIntermittentBadge(ref){
  const count=Number.isSafeInteger(ref?.transitions)?ref.transitions:ref?.minimum_transitions;
  if(ref?.reference_only!==true||!Number.isSafeInteger(count)||count<2||ref.window_hours!==24||
     !Number.isFinite(ref.observed_at))return null;
  const badge=el("span","24시간 연결·끊김 전환 "+count+"회","status-badge");
  badge.dataset.apIntermittent="reference";
  badge.title="최근 24시간 내 Up/Down 상태 전환 "+count+"회 · 마지막 전환 "+kst(ref.observed_at)+" KST";
  return badge;
}

function apWlcMoveBadge(ref){
  if(!ref || ref.reference_only!==true || typeof ref.from!=="string" ||
     typeof ref.to!=="string" || !Number.isFinite(ref.observed_at))return null;
  const badge=el("span","WLC 이동(참고)","status-badge");
  badge.dataset.apWlcMove="reference";
  badge.title=ref.from+" → "+ref.to+" · "+kst(ref.observed_at)+" · 서비스 장애 여부·원인 미확정";
  badge.setAttribute("aria-label","WLC 이동(참고): "+badge.title);
  return badge;
}

function operatorApAsOfPanel(apToken,controller,stillCurrent){
  const section=el("details",null,"obs-detail-section");
  section.id="operator-ap-asof";
  const form=el("form",null,"obs-hub-filters"),label=el("label","과거 기준 시각 (KST) "),
    date=el("input"),submit=el("button","이 시각 저장 관측 조회"),result=el("div"),
    status=el("p","최근 7일 중 입력한 시각과 그 직전 15분의 저장 RF 관측만 봅니다.","obs-note");
  date.type="datetime-local";date.step="1";date.required=true;date.setAttribute("aria-label","과거 AP 기준 시각 KST");
  label.append(date);submit.type="submit";status.setAttribute("role","status");
  form.append(label,submit);section.append(el("summary","과거 AP 상태 보기"),form,status,result);
  form.onsubmit=async event=>{
    event.preventDefault();
    const active=()=>!expired&&section.isConnected&&section.open&&stillCurrent()&&!document.body.dataset.sessionPending;
    if(!active()||submit.disabled)return;
    const at=Date.parse(date.value+"+09:00")/1000;
    result.replaceChildren();
    if(!Number.isSafeInteger(at)||at<1){status.textContent="날짜와 시각을 입력해 주세요.";return;}
    date.disabled=submit.disabled=true;status.textContent="선택 시각의 저장 관측을 읽고 있습니다.";
    const q=new URLSearchParams({id:apToken,at:String(at)});if(controller)q.set("controller",controller);
    try{
      const d=await request("/api/observations/ap-as-of?"+q);
      if(!active())return;
      if(d?.id!==apToken||d.at!==at||d.basis!=="stored_radio_observation"||d.ap_operational_state!==null||
         d.window_seconds!==900||!Number.isSafeInteger(d.expected_radios)||d.expected_radios<0||
         !Array.isArray(d.rows)||d.rows.length>8||d.rows.length>d.expected_radios||!d.rows.every(r=>
           typeof r?.controller==="string"&&/^[A-Za-z0-9_.-]{1,64}$/.test(r.controller)&&
           ["2.4GHz","5GHz","6GHz"].includes(r.band)&&Number.isSafeInteger(r.observed_at)&&
           r.observed_at>=at-900&&r.observed_at<=at&&r.age_seconds===at-r.observed_at))throw Error("invalid AP snapshot");
      if(!d.rows.length){
        status.textContent=({outside_retention:"최근 7일 원문 조회 범위 밖입니다.",
          withheld:"현재 범위에서 저장 관측을 검증할 수 없습니다."}[d.status]||
          "이 시각과 직전 15분에 저장 관측이 없습니다.")+" 현재 값으로 대체하지 않습니다.";
        return;
      }
      status.textContent="기준: "+unified.operatorAbsoluteKst(at)+" · 관측 "+d.rows.length+"/"+d.expected_radios+
        " Radio · 실제 AP Up/Down 미확인"+(d.spread_seconds>45?" · Radio마다 관측 시각이 달라 동시 관측이 아닙니다.":"");
      const unit=(v,suffix)=>Number.isFinite(v)?unified.measure(v)+suffix:"미측정";
      result.append(table(["저장 시각 (KST)","WLC","대역","채널","사용률","간섭률","Noise Floor"],
        d.rows.map(r=>[unified.operatorAbsoluteKst(r.observed_at),r.controller,r.band,r.channel??"미측정",
          unit(r.utilization,"%"),unit(r.interference,"%"),unit(r.noise," dBm")]),false));
    }catch{if(active())status.textContent="선택한 시각을 조회하지 못했습니다. 미래 시각 또는 현재 AP 범위를 확인해 주세요.";}
    finally{date.disabled=submit.disabled=false;}
  };
  return section;
}

function operatorApWeekdaysPanel(apToken,controller,stillCurrent){
  const section=el("section",null,"obs-detail-section");
  section.id="operator-ap-weekdays";
  const trigger=el("button","요일별 평균 단말 보기"),result=el("div");
  const status=el("p","요청할 때만 확인된 같은 AP의 요일별 평균을 표시합니다.","obs-note");
  trigger.type="button";status.setAttribute("role","status");
  section.append(el("h4","요일별 평균 연결 단말"),trigger,status,result);
  trigger.onclick=async()=>{
    const active=()=>!expired&&stillCurrent()&&section.isConnected&&!document.body.dataset.sessionPending;
    if(trigger.disabled||!active())return;
    trigger.disabled=true;result.replaceChildren();status.textContent="요일별 관측을 읽는 중입니다.";
    const q=new URLSearchParams({id:apToken});if(controller)q.set("controller",controller);
    const query=q.toString();
    const matches=()=>{const next=new URLSearchParams({id:apToken});if(controller)next.set("controller",controller);
      return active()&&next.toString()===query;};
    try{
      const payload=await request("/api/observations/ap-client-weekdays?"+q);
      if(!matches())return;
      const d=payload?.pattern;
      if(payload?.id!==apToken)throw Error("AP weekday owner mismatch");
      if(d===null){status.textContent="현재 소속을 확인할 수 없거나 요일별 단말 관측이 없습니다.";return;}
      if(d?.tz!=="KST"||d.basis!=="same_owner_completed_days"||!Number.isSafeInteger(d.start)||
         !Number.isSafeInteger(d.end)||d.end-d.start!==7*86400||(d.start+32400)%86400!==0||
         !Array.isArray(d.days)||d.days.length!==7||!d.days.every((row,i)=>row?.weekday===i&&
          Number.isSafeInteger(row.samples)&&row.samples>=0&&(!row.samples?row.average===null:
          Number.isFinite(row.average)&&row.average>=0&&row.average<=50_000)))throw Error("invalid AP weekday pattern");
      const lo=unified.operatorAbsoluteKst(d.start),hi=unified.operatorAbsoluteKst(d.end);
      if(!lo||!hi)throw Error("invalid AP weekday bounds");
      const weekdays=["월","화","수","목","금","토","일"];
      const rows=el("ul",null,"ui-bars");
      rows.setAttribute("aria-label","요일별 평균 단말 7칸");
      const maximum=Math.max(1,...d.days.map(row=>row.average??0));
      for(const row of d.days){
        const li=el("li"),day=weekdays[row.weekday],value=row.samples?unified.measure(row.average)+"대":"미측정";
        li.append(el("span",day+"요일"));
        if(row.samples){
          const bar=el("meter");bar.min=0;bar.max=maximum;bar.value=row.average;bar.setAttribute("aria-hidden","true");
          li.append(bar);
        }else li.append(el("span",""));
        li.append(el("strong",value+(row.samples?" · "+row.samples+"개 관측":"")));rows.append(li);
      }
      status.textContent=lo+" ~ "+hi+" (종료 제외) · 현재 실행에서 같은 소속으로 확인된 표본만 사용합니다. 미수집은 0대가 아닙니다.";
      result.append(rows);
    }catch{if(matches())status.textContent="요일별 추이를 조회할 수 없습니다.";}
    finally{if(active())trigger.disabled=false;}
  };
  return section;
}

function renderOperatorFloorWeek(d,pane,status){
  if(d===null||d?.state==="withheld"){
    status.textContent="같은 WLC의 구역과 AP 구성을 모두 확인할 수 없습니다.";return;
  }
  const int=(v,lo,hi)=>Number.isSafeInteger(v)&&v>=lo&&v<=hi;
  if(d?.tz!=="KST"||!int(d.week_start,86400*8,253402268400)||
     (d.week_start+32400)%(7*86400)!==4*86400||
     !int(d.completed_hours,0,167)||!int(d.matched_hours,0,d.completed_hours)||
     !int(d.area_count,1,120)||!int(d.unchanged,0,d.area_count)||
     !["observed","insufficient"].includes(d.state)||
     !Array.isArray(d.increases)||!Array.isArray(d.decreases)||
     d.increases.length+d.decreases.length>d.area_count||
     (d.state==="observed")!==(d.matched_hours>=3))
    throw Error("invalid area week");
  const current=unified.operatorAbsoluteKst(d.week_start), prior=unified.operatorAbsoluteKst(d.week_start-7*86400);
  status.textContent="공통 관측 "+d.matched_hours+"/"+d.completed_hours+"시간 · "+d.area_count+
    "개 구역 · "+current+" 시작 주간과 "+prior+" 시작 주간을 비교합니다.";
  if(d.state==="insufficient"){
    pane.append(el("p","완료된 같은 시간대가 3개 이상 관측되면 순위를 표시합니다. 미측정은 0대가 아닙니다.","obs-note"));
    return;
  }
  const all=new Set();
  function validate(rows,sign){
    return rows.every(r=>{
      if(typeof r?.label!=="string"||!r.label||r.label.length>64||all.has(r.label)||
         !int(r.this_sum,0,50000*d.matched_hours)||!int(r.prior_sum,0,50000*d.matched_hours)||
         Math.sign(r.this_sum-r.prior_sum)!==sign)return false;
      all.add(r.label);return true;
    });
  }
  if(!validate(d.increases,1)||!validate(d.decreases,-1)||all.size+d.unchanged!==d.area_count)
    throw Error("invalid area week rank");
  const avg=n=>{
    const rounded=Math.round(n/d.matched_hours*10)/10;
    return n>0&&rounded===0?"0.1대 미만":unified.measure(rounded)+"대";
  };
  pane.append(el("p","시간당 마지막 확인값의 평균 차이입니다. 지금 수집기 실행에서 모든 구역에 공통으로 확인된 시간만 비교하며, 미측정은 0대가 아닙니다.","obs-note"));
  for(const [title,rows] of [["증가 순위",d.increases],["감소 순위",d.decreases]]){
    pane.append(el("h4",title));
    if(!rows.length){pane.append(el("p","해당 없음","obs-note"));continue;}
    pane.append(table(["순위","구역","이번 주 평균","지난주 평균","증감"],rows.map((r,i)=>{
      const delta=r.this_sum-r.prior_sum;
      return [String(i+1),r.label,avg(r.this_sum),avg(r.prior_sum),
              (delta<0?"−":"+")+avg(Math.abs(delta))];
    }),false));
  }
  if(d.unchanged)pane.append(el("p","변동 없는 구역 "+d.unchanged+"개","obs-note"));
}

async function openOperatorFloorClients(group,weekly=false){
  if(expired||document.body.dataset.sessionPending||!group.controller||!unified.operatorApToken(group.id))return;
  const kind=weekly?"area-client-week":"area-client-trend";
  const ticket={kind,id:group.id}, generation=sessionGeneration;
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  const q=new URLSearchParams({id:group.id});
  const active=()=>{
    const current=new URLSearchParams({id:group.id});
    return selected===ticket&&!expired&&generation===sessionGeneration&&view==="observations"&&
      obsHubState.tab==="ap"&&obsHubState.areaGrouped&&current.toString()===q.toString()&&
      !document.body.dataset.sessionPending;
  };
  const pane=el("section",null,"obs-detail-section"),status=el("p","같은 구역의 단말 기록을 읽고 있습니다.","obs-note");
  pane.id=weekly?"operator-floor-client-week":"operator-floor-client-trend";status.setAttribute("role","status");
  pane.append(el("h3",weekly?"이번 주·지난주 구역 증감 순위":"구역 전체 단말 추이"),
    el("p",(weekly?"이름이 확인된 구역 · ":group.label+" · ")+group.controller+" · 전체 대역","obs-note"),status);
  $("detailBody").replaceChildren(pane);
  try{
    const response=await request("/api/observations/"+kind+"?"+q);
    if(!active())return;
    if(response?.id!==group.id||response.label!==group.label)throw Error("area trend scope changed");
    if(weekly){
      renderOperatorFloorWeek(response.week,pane,status);
      return;
    }
    const d=response.trend;
    if(d===null){status.textContent="현재 구역의 AP 구성이 모두 확인되지 않았거나 단말 기록이 없습니다.";return;}
    const integer=(v,lo,hi)=>Number.isSafeInteger(v)&&v>=lo&&v<=hi;
    if(d?.tz!=="KST"||!integer(d.start,1,253402268400)||!integer(d.end,d.start,253402268400)||
       d.start%3600!==0||d.end-d.start!==336*3600||!integer(d.roster_size,1,4096)||
       !Array.isArray(d.points)||!d.points.length||d.points.length>336||
       !d.points.every((p,i)=>integer(p?.bucket,d.start,d.end-3600)&&p.bucket%3600===0&&
           (!i||p.bucket>d.points[i-1].bucket)&&integer(p.at,p.bucket,p.bucket+3599)&&integer(p.clients,0,50000)))
      throw Error("invalid floor client trend");
    const kst=unified.operatorAbsoluteKst, first=d.points[0], last=d.points.at(-1);
    const hi=Math.max(1,...d.points.map(p=>p.clients)), from=first.bucket, to=last.bucket+3600;
    const chart=el("div",null,"history-chart");
    const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 360 132");svg.setAttribute("role","img");
    svg.setAttribute("aria-label","구역 단말 수 추이. 미측정 구간은 잇지 않습니다.");
    const shape=(tag,attrs,label)=>{
      const item=document.createElementNS(ns,tag);
      for(const [key,value] of Object.entries(attrs))item.setAttribute(key,String(value));
      if(label!==undefined)item.textContent=label;
      svg.append(item);
    };
    shape("line",{x1:44,x2:348,y1:98,y2:98,class:"chart-grid"});
    shape("text",{x:40,y:99,"text-anchor":"end",class:"chart-text"},"0");
    shape("text",{x:40,y:18,"text-anchor":"end",class:"chart-text"},String(hi));
    shape("text",{x:44,y:118,class:"chart-text"},kst(from).slice(5,16));
    shape("text",{x:348,y:118,"text-anchor":"end",class:"chart-text"},kst(to).slice(5,16)+" KST");
    const x=p=>44+304*(p.at-from)/(to-from),y=p=>98-83*p.clients/hi;
    for(let i=1;i<d.points.length;i++){
      const a=d.points[i-1],b=d.points[i];
      if(b.bucket-a.bucket===3600)shape("line",{x1:x(a),y1:y(a),x2:x(b),y2:y(b),
                                                class:"chart-util floor-client-segment"});
    }
    for(const point of d.points)shape("circle",{cx:x(point),cy:y(point),r:3,class:"chart-util"});
    chart.append(svg);
    const rows=el("details");
    rows.append(el("summary","관측값 표 보기"),table(["관측 시각 KST","고유 단말 수"],
      d.points.map(p=>[kst(p.at),p.clients+"대"]),false));
    status.textContent="같은 WLC의 AP "+d.roster_size+"대 · 최근 14일 중 "+d.points.length+
      "시간 관측 · 현재 수집기 실행에서 각 시간의 마지막 확인값만 표시합니다. 검색·대역 필터와 별개이며, 미측정은 0대가 아닙니다.";
    pane.append(chart,rows);
  }catch{if(active())status.textContent="이 구역의 단말 기록을 확인할 수 없습니다.";}
}

// Desktop client lookups never enter the navigation, preset, export or shared read pipeline.
let clientEpoch=0;
function clearPrivateClients(){
  ++clientEpoch;
  for(const host of document.querySelectorAll("[data-private-clients]"))host.clearPrivate?.();
}
function clientScope(){
  return Object.fromEntries(applyObservationScope(new URLSearchParams()));
}
function ageText(seconds){
  return seconds<60?seconds+"초 전":Math.floor(seconds/60)+"분 전";
}
function clientFinder(){
  const box=el("details"), fields=el("form",null,"client-lookup-form"), result=el("div");
  box.id="obs-client-find";box.dataset.privateClients="";
  box.append(el("summary","단말 검색"),
    el("p","저장하지 않는 로컬 검색입니다. 업무시간 약 5분, 그 외 약 10분마다 수집하며 장비 보호 중에는 늦어질 수 있습니다. 마지막 관측으로 현재 접속을 확정할 수 없습니다.","obs-note"));
  fields.autocomplete="off";
  const makeField=(label,id,limit)=>{
    const wrap=el("label",label), control=el("input");
    control.id=id;control.autocomplete="off";control.spellcheck=false;control.maxLength=limit;
    wrap.append(control);fields.append(wrap);return control;
  };
  const mac=makeField("전체 MAC 주소","client-mac",17);
  mac.required=true;mac.placeholder="00:11:22:33:44:55";
  const ap=makeField("AP 이름 포함 (선택)","client-ap",256);
  const ssid=makeField("SSID 일치 (선택)","client-ssid",128);
  const submit=el("button","마지막 관측 찾기"),clear=el("button","지우기");
  submit.type="submit";clear.type="button";
  fields.append(submit,clear);
  result.setAttribute("role","status");
  box.append(fields,result);
  let seq=0,expiry;
  const reset=()=>{
    ++seq;clearTimeout(expiry);submit.disabled=false;result.replaceChildren();
    document.querySelector(".client-selected")?.clearPrivate?.();
  };
  box.clearPrivate=()=>{reset();fields.reset();};
  clear.onclick=()=>{box.clearPrivate();mac.focus();};
  fields.oninput=reset;
  box.ontoggle=()=>{if(!box.open)box.clearPrivate();};
  fields.onsubmit=async event=>{
    event.preventDefault();
    if(expired||submit.disabled)return;
    reset();
    const value=mac.value.trim();
    if(!/^(?:[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4})$/i.test(value)){
      result.textContent="구분 기호를 통일해 12자리 전체 MAC 주소를 입력하세요.";return;
    }
    const scope=clientScope(),ticket=seq,generation=sessionGeneration;
    const valid=()=>box.isConnected&&!expired&&generation===sessionGeneration&&ticket===seq&&
      JSON.stringify(clientScope())===JSON.stringify(scope);
    submit.disabled=true;result.textContent="마지막 관측 조회 중";
    mac.value="";
    try{
      const data=await window.awqmClientAction({action:"lookup",mac:value,ap:ap.value.trim(),ssid:ssid.value,...scope});
      if(!valid())return;
      const expiresAt=Math.min(Date.now()+60000,Number.isFinite(data.expires_at)?data.expires_at*1000:Infinity);
      if(expiresAt<=Date.now()){box.clearPrivate();return;}
      const states={observed:"마지막 정상 관측",no_match:"선택 범위에 일치하는 활성 연결 관측 없음",
        partial:"일부 장비 미수집 또는 부분 결과",ambiguous:"로밍·중복 가능성 · 후보별 시각과 출처를 확인하세요",
        stale:"오래된 관측",unavailable:"유효한 관측 없음",blocked:"현재 범위에서 조회 불가"};
      result.replaceChildren(el("p",[data.masked_mac,data.reason==="disabled"?"단말 검색 사용 중지":states[data.status]||"조회 불가",data.truncated?"최대 50건 표시":""].filter(Boolean).join(" · ")));
      for(const c of data.coverage||[]){
        if(c.state==="observed"&&!c.partial)continue;
        const reason=c.partial?"일부 미수집":({expired:"관측 만료",stale:"오래된 관측"})[c.state]||"미수집";
        result.append(el("p",c.controller+" · "+reason+(c.observed_at?" · "+kst(c.observed_at)+" KST":"")));
      }
      for(const row of data.rows||[]){
        const line=el("div",null,"client-match");
        const summary=[row.controller,row.ap_name,row.ssid||"SSID 미확인",row.band||"대역 미확인",
          "BSSID "+row.bssid,"활성 연결",row.authenticated?"인증됨":"인증 안 됨",
          kst(row.observed_at)+" KST",ageText(row.age_seconds)].join(" · ");
        line.append(el("span",summary));
        if(row.ap_token){
          const open=el("button","AP 상세 열기");open.type="button";
          open.onclick=()=>{if(valid())openApDetail(row.ap_token,0,row.controller,
            {caption:data.masked_mac+" · "+summary,epoch:clientEpoch,valid,expiresAt});};
          line.append(open);
        }else line.append(el("span","물리 AP 식별 보류"));
        result.append(line);
      }
      expiry=setTimeout(()=>{if(ticket===seq)box.clearPrivate();},Math.max(0,expiresAt-Date.now()));
    }catch(error){
      if(error.sessionClosed)invalidate();
      else if(valid())result.textContent="단말 관측을 조회할 수 없습니다. 수집 상태와 범위를 확인하세요.";
    }finally{if(ticket===seq)submit.disabled=false;}
  };
  return box;
}

function clientTablePanel(token,detail,current){
  const host=el("section",null,"client-diagnostic"),state=el("p"),body=el("div"),buttons=el("div",null,"panel-tools");
  host.dataset.privateClients="";
  const title=el("strong","AP 단말 표 정밀 진단");
  host.append(title,state,buttons,body);
  const reasons={disabled:"단말 표 진단 사용 중지",core_only:"기본 수집 모드에서 정밀 진단 잠김",unavailable:"수집 자료 없음",
    approval_required:"현장 지원 확인과 별도 진단 승인 필요",target_unverified:"담당 WLC 또는 AP 확인 필요",
    target_changed:"담당 장비 또는 대상 변경",role_unverified:"장비 역할 미확인",cpu_protection:"CPU 미확인 또는 70% 이상",
    budget_deferred:"수집 부하 한도 도달",busy:"다른 요청 실행 중",paused:"수집 중지 또는 전환 중",
    awaiting_round:"같은 회차의 AP 목록과 활성 상태 확인 대기",expired:"진단 요청 또는 결과 만료",
    cancelled:"요청 취소",permission_denied:"권한 필요",unsupported:"미지원",parse_error:"해석 실패",
    transport_error:"장비 응답 확인 불가",timeout:"응답 시간 초과"};
  let serial=0,busy=false,timer;
  host.clearPrivate=()=>{++serial;clearTimeout(timer);buttons.replaceChildren();body.replaceChildren();state.textContent="관측 범위 변경 또는 만료 · AP 상세에서 다시 확인하세요.";};
  const action=async kind=>{
    if(busy||!current())return;
    const scope=clientScope(),ticket=++serial;
    const valid=()=>current()&&ticket===serial&&host.isConnected&&JSON.stringify(scope)===JSON.stringify(clientScope());
    busy=true;buttons.replaceChildren();body.replaceChildren();state.textContent="진단 가능 여부 확인 중";
    clearTimeout(timer);
    try{
      const r=await window.awqmClientAction({action:kind,ap_token:token,...scope});
      if(!valid())return;
      const labels={ready:"요청 가능",pending:"정기 수집 대기",running:"진단 중",success:"관측 완료",failed:"관측 실패",cancelled:"취소됨",blocked:"진단 보류"};
      state.textContent=[labels[r.status],reasons[r.reason],r.observed_at?kst(r.observed_at)+" KST":"",r.command_count!=null?"추가 명령 "+r.command_count+"개":""].filter(Boolean).join(" · ");
      const button=(text,act)=>{const b=el("button",text);b.type="button";b.onclick=act;buttons.append(b);};
      if(r.status==="ready"&&r.controller&&r.ap_name===detail.ap_name){
        button("단말 표 조회 요청",()=>{
          if(valid()&&confirm(r.controller+" · "+r.ap_name+"의 단말 표를 조회할까요? 다음 정기 수집에서 조건이 맞으면 추가 명령을 최대 1개 실행합니다."))action("request");
        });
      }else if(r.status==="pending"||r.status==="running"){
        if(r.status==="pending")button("요청 취소",()=>action("cancel"));
        button("진행 상태 확인",()=>action("status"));
      }else if(r.status==="success"){
        body.append(el("p",(r.truncated?"일부 결과 · 최대 256건 · ":"")+"show ap debug client-table · 구간 재시도율은 유효한 Station Stats 표본이 없으면 산출 불가"));
        if(r.rows?.length)body.append(table(["단말","Health %","ACK SNR dB","송신","수신","PHY"],
          r.rows.map(row=>[row.masked_mac,row.health,row.ack_snr,row.tx_rate,row.rx_rate,row.phy].map(v=>v??"미측정"))));
        else body.append(el("p","확인된 단말 행 없음"));
      }
      if(r.expires_at)timer=setTimeout(host.clearPrivate,Math.max(0,r.expires_at*1000-Date.now()));
    }catch(error){
      if(error.sessionClosed)invalidate();
      else if(valid())state.textContent="진단 상태 확인 불가 · 요청은 자동 재전송하지 않습니다.";
    }finally{busy=false;}
  };
  queueMicrotask(()=>{if(host.isConnected)action("status");});
  return host;
}

let apDetailRead=null;
function bindApDetailDraft(field, apToken, kind, isCurrent, status){
  const key=kind+":"+apToken, generation=sessionGeneration;
  const valid=()=>!expired&&generation===sessionGeneration&&isCurrent();
  let persisted="";
  const update=()=>{
    if(!valid())return;
    apDetailDrafts.delete(key);
    if(field.value!==persisted){
      apDetailDrafts.set(key,field.value.slice(0,field.maxLength));
      if(apDetailDrafts.size>64)apDetailDrafts.delete(apDetailDrafts.keys().next().value);
    }
    status.textContent=apDetailDrafts.has(key)?"저장하지 않은 입력 · 현재 연결에서만 유지됩니다.":"";
  };
  field.addEventListener("input",update);
  const reset=el("button","미저장 입력 취소");
  reset.type="button";
  reset.onclick=()=>{if(valid()&&!field.disabled){field.value=persisted;update();field.focus();}};
  return {reset, fill(value){
    if(!valid())return;
    persisted=value;
    field.value=apDetailDrafts.get(key)??value;
    update();
  }, saved(value){
    if(!valid())return;
    apDetailDrafts.delete(key);
    this.fill(value);
  }};
}
function physicalApHangHistory(detail, apToken, current){
  const panel=el("details",null,"obs-detail-section"), radio=el("section"), formal=el("section");
  const radioRows=el("div"), rows=el("div"), state=el("p");
  state.setAttribute("role","status");
  let offset=0, serial=0, read=null;
  const ready=()=>current()&&panel.isConnected&&panel.open;
  const load=async next=>{
    if(!ready())return;
    if(!unified.operatorApToken(detail.anchor_radio_id)||typeof detail.controller!=="string"||!detail.controller){
      state.textContent="현재 소속 WLC 또는 물리 AP를 확인할 수 없습니다.";return;
    }
    read?.abort();read=new AbortController();
    const ticket=++serial, q=new URLSearchParams({anchor:detail.anchor_radio_id,
      owner_wlc_id:detail.controller,physical_ap_id:apToken,offset:String(next)});
    const retry=el("button","신고·조사 이력 다시 조회");retry.type="button";retry.onclick=()=>void load(next);
    try{
      const result=await readJson("/api/v15/hang/incidents?"+q,read.signal);
      if(!ready()||ticket!==serial)return;
      if(result?.source!=="physical_ap_incidents"||result.offset!==next||
         !Array.isArray(result.rows)||result.rows.length>8||typeof result.has_next!=="boolean")throw Error("invalid page");
      offset=next;state.textContent="";
      rows.replaceChildren(result.rows.length?table(["사건 번호","출처","증상","단계","등록 시각"],result.rows.map(r=>
        [r.incident_id,r.channel,r.symptom_type,r.state,kst(r.recorded_at)])):
        el("p","현재 확인된 AP와 담당 WLC에 해당하는 신고·조사 기록이 없습니다."));
      if(offset>0){const prev=el("button","신고·조사 이전");prev.type="button";prev.onclick=()=>void load(offset-8);rows.append(prev);}
      if(result.has_next){const more=el("button","신고·조사 다음");more.type="button";more.onclick=()=>void load(offset+8);rows.append(more);}
    }catch{
      if(ready()&&ticket===serial){
        state.textContent="일부 이력 조회 실패: 신고·조사 이력을 확인하지 못했습니다.";
        rows.querySelector("[data-formal-retry]")?.remove();
        retry.dataset.formalRetry="";rows.append(retry);
      }
    }
  };
  const reloadRadio=el("button","Radio 관측 근거 다시 조회");reloadRadio.type="button";
  const readRadio=()=>{
    if(!ready()||!unified.operatorApToken(detail.anchor_radio_id))return;
    radioRows.replaceChildren();hangPanel.list(radioRows,{anchor:detail.anchor_radio_id,readOnly:true});
  };
  reloadRadio.onclick=readRadio;
  radio.append(el("h5","대표 Radio 관측 근거"),radioRows,reloadRadio);
  formal.append(el("h5","현재 담당 WLC의 물리 AP 신고·조사"),state,rows);
  panel.append(el("summary","통신 정지 의심 근거와 신고·조사 이력"),radio,formal);
  panel.addEventListener("toggle",()=>{
    if(panel.open){readRadio();void load(offset);}
    else{serial++;read?.abort();}
  });
  return panel;
}
function apCountsCurrent(data,review){
  return data.available===true&&!data.paused&&(!review?.collection_state||review.collection_state==="active");
}
function apOwnerIfDuplicate(name,ap){
  if(!ap.duplicate_name)return;
  const owners=(ap.controllers||[]).join(", ")||ap.controller||"소속 미확인";
  name.append(el("small",owners,"ap-owner-label obs-note"));
}
function apMeasurementText(measurement){
  if(!Number.isSafeInteger(measurement?.observed_at))return "";
  const values=[];
  for(const [field,label,unit] of [["utilization","사용률","%"],["interference","간섭률","%"],["noise","잡음"," dBm"]]){
    if(Number.isFinite(measurement[field]))values.push(label+" "+measurement[field]+unit);
  }
  if(!values.length)return "";
  const band=[measurement.band,Number.isSafeInteger(measurement.channel)?"CH "+measurement.channel:""].filter(Boolean).join(" ");
  return [unified.operatorAbsoluteKst(measurement.observed_at),band,...values].filter(Boolean).join(" · ");
}
function apReadingNote(target,review){
  if(!review)return;
  const msg=({paused:"수집 일시정지",awaiting:"새 측정값 대기",unavailable:"수집 자료 미확인"})[review.collection_state];
  if(msg){
    target.append(el("div",(review.status==="review"?"":"판단 불가 · ")+msg,"ap-inactive-state"));
  }else if(review.unknown||review.partial){
    const reason=review.unknown&&review.partial===false?"추가 측정 필요":
      ["connected","disconnected"].includes(review.connection_state)?"일부 무선 측정값 미확인":"연결 상태 미확인";
    target.append(el("div",(review.unknown?"판단 불가 · ":"")+reason+
      (review.last_valid?" · 마지막 확인 "+kst(review.last_valid)+" KST":""),"obs-note"));
  }else if(review.status==="normal")target.append(el("span","정상","ap-normal-state"));
  const last=apMeasurementText(review.last_measurement);
  if(last)target.append(el("div","마지막 측정 · "+last,"obs-note ap-last-measurement"));
}
function apReviewOverview(detail,{total=null,actions={},caseLink=null}={}){
  const review=detail.review||{}, kind=review.representative||"unknown";
  const labels={impact:"서비스 영향 확인",down:"AP 연결 끊김",hang:"통신 정지 의심(Hang)",repeat:"끊김·재연결 반복",
    rf_danger:"무선 위험 기준 도달",rf_watch:"같은 무선 지표에서 연속 주의",
    unknown:"판단 불가",no_current_reason:"현재 확인 사유 없음"};
  const next={impact:"진행 중인 사건과 실제 조치를 확인하세요.",down:"전환 이력과 현장 전원·포트를 확인하세요.",
    hang:"신규 접속과 기존 단말 통신 근거를 확인하세요.",repeat:"최근 24시간 연결 전환 이력을 확인하세요.",
    rf_danger:"RF 추세와 동일 채널 관측을 비교하세요.",rf_watch:"같은 지표의 연속 관측과 다음 수집을 확인하세요.",
    unknown:"소속 WLC의 수집 기록과 마지막 유효 자료를 확인하세요.",
    no_current_reason:"기존 관측을 유지하되 현장 상태와 비교하세요."};
  const section=el("section",null,"obs-detail-section ap-incident-summary");
  section.setAttribute("aria-label","현재 문제와 판단 근거");
  section.dataset.tone=["impact","down","rf_danger"].includes(kind)?"bad":
    ["hang","repeat","rf_watch"].includes(kind)?"warn":kind==="no_current_reason"?"ok":"muted";
  section.append(el("h4","현재 문제 · "+(labels[kind]||labels.unknown)),
    el("p",kind==="no_current_reason"?"저장된 유효 근거에서 현재 확인 사유가 없습니다. 실제 정상 여부는 별도 확인이 필요합니다.":
      kind==="unknown"?"유효한 근거가 부족하여 현재 문제를 판단할 수 없습니다.":
      "현재 저장 관측에서 "+(labels[kind]||labels.unknown)+" 상태가 확인되었습니다. 원인은 별도 확인이 필요합니다."));
  apReadingNote(section,review);
  const stamp=review.last_valid;
  const connection={connected:"연결됨",disconnected:"연결 끊김"}[review.connection_state]||"연결 상태 미확인";
  const count=Number.isSafeInteger(review.connection_count)?review.connection_count+"회":"미확인";
  section.append(el("p",connection+" · 최근 24시간 끊김 "+count+(review.connection_partial?" (일부 기록)":"")+
    " · 마지막 연결 상태 확인 시각: "+(Number.isSafeInteger(stamp)?kst(stamp)+" KST":"미확인")+
    (review.unknown||review.coverage_incomplete?" · 일부 출처 미확인 / 해당 구간의 지속 시간 미확정":""),"obs-note"));
  const impact={confirmed:"서비스 영향 확인 · 아직 회복이 관측되지 않았습니다.",not_confirmed:"서비스 영향 확인 근거 없음",unconfirmed:"서비스 영향 미확인"};
  const primary=el("div",null,"ap-incident-primary");
  primary.append(el("p",impact[review.service_impact]||impact.unconfirmed,"ap-incident-impact"));
  if(total)primary.append(total);
  section.append(primary,el("p","다음 확인: "+(next[kind]||next.unknown)));
  const reasons=Array.isArray(review.reasons)?review.reasons:[];
  if(reasons.length){
    const list=el("ul",null,"ap-incident-reasons");
    for(const reason of reasons){
      let text=labels[reason.kind]||"근거 미확인";
      if(reason.metric)text+=" · "+({utilization:"사용률",interference:"간섭률",noise:"잡음(NF)"}[reason.metric]||"측정값")+
        " "+reason.value+(reason.metric==="noise"?" dBm":"%")+" · "+(reason.band||"대역 미확인")+" CH "+(reason.channel??"미확인");
      if(reason.kind==="impact")text+=" · 영향 확인 "+(Number.isSafeInteger(reason.impact_at)?kst(reason.impact_at)+" KST":"시각 미확인");
      if(Number.isSafeInteger(reason.first_at))text+=" · 최초 "+kst(reason.first_at)+" KST";
      else if(reason.onset_unconfirmed===true)text+=" · 최초 관측 미확인";
      if(Number.isSafeInteger(reason.last_at))text+=" · 최근 "+kst(reason.last_at)+" KST";
      if(Number.isSafeInteger(reason.observed_seconds)&&reason.observed_seconds>=0)text+=(reason.onset_unconfirmed===true?" · 최소 유효 관측 ":" · 유효 관측 ")+downElapsed(reason.observed_seconds);
      if(Number.isSafeInteger(reason.occurrences))text+=" · 최근 24시간 "+reason.occurrences+"회";
      const item=el("li",text);
      if(typeof actions[reason.kind]==="function"){
        const button=el("button","근거 보기");button.type="button";button.addEventListener("click",actions[reason.kind]);item.append(" ",button);
      }
      list.append(item);
    }
    section.append(list);
  }
  const prior=detail.prior_client_total;
  if(Number.isSafeInteger(prior?.count)&&Number.isSafeInteger(prior.observed_at))
    section.append(el("p","이탈 전 확인 단말 "+prior.count+"대 · "+kst(prior.observed_at)+" KST (현재·피해 단말 수 아님)","obs-note"));
  if(typeof actions[kind]==="function"&&!reasons.length){
    const link=el("button","관련 근거 보기");link.type="button";link.onclick=actions[kind];section.append(link);
  }
  for(const event of review.cases||[]){
    const detail=el("p","현재 사건 · "+event.id+
      (Number.isSafeInteger(event.started)?" · 발생 "+kst(event.started)+" KST":"")+
      (Number.isSafeInteger(event.updated)?" · 처리 갱신 "+kst(event.updated)+" KST":""));
    if(caseLink){const link=el("button","진행 중인 사건 보기");link.type="button";link.onclick=()=>caseLink(event);detail.append(" ",link);}
    section.append(detail);
  }
  return section;
}

async function openApDetail(apToken,trendHours=0,controller=boardFilters.controller||"",clientMatch=null,investigation=null,apOrigin=null){
  if(!unified?.operatorApToken(apToken)||expired)return;
  apDetailRead?.abort();
  const readController=new AbortController();
  apDetailRead=readController;
  const detailEpoch=sessionGeneration;
  obsHubState.returnToAp=null;
  const ticket={kind:"ap",id:apToken,physical:true,origin:apOrigin};
  if(!ticket.origin&&selected?.physical&&selected.id===apToken)ticket.origin=selected.origin;
  const current=()=>!expired&&detailEpoch===sessionGeneration&&selected===ticket;
  for(const host of $("detailBody").querySelectorAll("[data-private-clients]"))host.clearPrivate?.();
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  syncPhysicalApSelection();
  const out=$("detailBody");
  out.replaceChildren(el("p","물리 AP 상세 조회 중"));
  try{
    const params=new URLSearchParams({id:apToken});
    if(!detailRoute&&!boardFilters.cluster_group)params.set("area_reference","1");
    if(controller)params.set("controller",controller);
    const requestedAt=performance.now();
    const d=await readJson(scopeRequestPath("/api/observations/ap?"+params),readController.signal);
    if(!current())return;
    if(d.id!==apToken||d.identity_verified!==true||controller&&d.controller!==controller&&!d.controllers?.includes(controller))
      throw Object.assign(Error("physical AP scope mismatch"),{status:409});
    if(ticket.origin)ticket.origin={...ticket.origin,name:d.ap_name||ticket.origin.name,owner:d.controller};
    const representative=operatorRepresentativeRadio(d);
    const actions=el("div",null,"obs-detail-actions");
    const reload=el("button","상세 다시 조회");
    reload.addEventListener("click",()=>openApDetail(apToken,trendHours,controller));
    const goDiag=el("button","소속 WLC 수집 진단");
    goDiag.addEventListener("click",()=>openDiagnostics(d.controller||""));
    const goHistory=el("button","대표 Radio 이력·추세 열기");
    goHistory.disabled=!d.anchor_radio_id;
    goHistory.addEventListener("click",()=>{if(d.anchor_radio_id){obsHubState.returnToAp=apToken;openRadio(d.anchor_radio_id);}});
    const goManual=el("button","발생 시각 전후 조회");
    goManual.type="button";
    const goCompare=el("button","전후 비교");
    goCompare.type="button";
    goCompare.addEventListener("click",()=>openV15Comparison({
      scope:"ap",
      physical_ap_id:d.ap_id||apToken,
      radio_id:representative?.id||d.anchor_radio_id||"",
      band:["2.4GHz","5GHz","6GHz"].includes(representative?.band)?representative.band:"5GHz",
      t_utc:representative?.observed_at||Math.floor(Date.now()/1000)-600,
      target_label:d.ap_name||apToken,
    }));
    const backBtn=(!detailRoute&&v15ReturnStack.length)?el("button","이전 화면으로"):null;
    if(backBtn){backBtn.type="button";backBtn.addEventListener("click",()=>restoreV15ReturnState());}
    const currentTools=el("div",null,"obs-detail-actions");
    currentTools.append(reload,goDiag);
    const historyTools=el("div",null,"obs-detail-actions");
    historyTools.append(goCompare,goHistory);
    const more=el("details",null,"obs-detail-section");
    more.append(el("summary","더보기"));
    if(backBtn)actions.append(backBtn);
    if(unified){
      const compare=unified.operatorApComparisonSnapshot(d,representative);
      if(compare&&comparisonContext()){
        const add=el("button","다른 AP와 비교");add.type="button";
        add.addEventListener("click",()=>{if(selected===ticket)addApComparison(compare);});
        actions.append(add);
      }
      actions.append(operatorCopyButton(representative||{}));
      historyTools.append(operatorIncidentLineButton("ap",representative,current));
    }
    if(d.interest_group_id&&d.anchor_radio_id){
      more.append(interestButton("aps",{id:d.interest_group_id,anchor:d.anchor_radio_id,ap_name:d.ap_name}));
      if(unified)more.append(operatorPinButton(d.interest_group_id,d.anchor_radio_id));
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
      ...(inv.flap_threshold_met===true?[["30분 내 상태 전환","같은 WLC에서 연결·끊김 상태가 최근 30분에 2회 이상 바뀌었습니다."]]:[]),
    ]));
    const recheck=inv.inventory_recheck;
    if(desktopHost&&["queued","held"].includes(recheck?.state)){
      const reasons={protected:"장비 보호 중",cooldown:"중복 확인 제한",stale:"이전 응답이 오래됨",
        minimum_gap:"최소 수집 간격 유지",scheduled_soon:"정기 수집 예정"};
      const queue=recheck.state==="queued"?"활성 목록 누락으로 우선 확인 대기":
        "우선 확인 보류: "+(reasons[recheck.reason]||"수집 조건 확인 필요");
      const due=Number.isFinite(recheck.scheduled_at)?" · 정기 예정 "+kst(recheck.scheduled_at)+" KST":"";
      invSec.append(el("p","같은 WLC의 인벤토리 · "+queue+due+" (AP 끊김 확정 아님)","obs-note"));
    }
    if(desktopHost&&d.anchor_radio_id){
      const form=el("form",null,"obs-hub-filters"), loc=el("input"), save=el("button","설치 위치 저장"), status=el("p");
      const label=el("label","설치 위치");label.append(loc);
      loc.maxLength=120;loc.disabled=true;save.type="submit";save.disabled=true;status.setAttribute("role","status");
      const draft=bindApDetailDraft(loc,apToken,"location",current,status);
      form.append(label,save,draft.reset,status);invSec.append(form);
      request("/api/ap-focus/location?anchor="+encodeURIComponent(d.anchor_radio_id)).then(value=>{
        if(selected!==ticket||expired)return;
        draft.fill(value.location||"");loc.disabled=save.disabled=false;
      }).catch(()=>{if(selected===ticket)status.textContent="확인된 물리 AP의 설치 위치를 읽을 수 없습니다.";});
      form.onsubmit=async ev=>{
        ev.preventDefault();if(!current()||save.disabled)return;
        loc.disabled=save.disabled=true;
        try{
          const data=await focusWrite("location",{anchor:d.anchor_radio_id,location:loc.value});
          if(typeof data?.location!=="string")throw Error("invalid location");
          if(current()){draft.saved(data.location);status.textContent="설치 위치를 저장했습니다.";}
        }catch{if(selected===ticket)status.textContent="설치 위치를 저장하지 못했습니다.";}
        finally{loc.disabled=save.disabled=false;}
      };
    }
    if(!desktopHost&&sessionView&&d.identity_verified&&unified.operatorApToken(d.anchor_radio_id)){
      const editor=el("div"), load=el("button","내 위치 별칭 편집"), form=el("form",null,"obs-hub-filters"),
        field=el("input"), save=el("button","내 위치 별칭 저장"), status=el("p");
      const label=el("label","내 위치 별칭");
      const active=()=>editor.isConnected&&selected===ticket&&!expired&&!document.body.dataset.sessionPending;
      const path="/api/observations/ap-alias";
      load.type="button";save.type="submit";field.type="text";field.maxLength=60;field.autocomplete="off";
      label.append(field);form.hidden=true;status.setAttribute("role","status");
      const draft=bindApDetailDraft(field,apToken,"alias",active,status);
      form.append(label,save,draft.reset,el("small","이 계정에서만 보입니다. 빈 칸으로 저장하면 삭제됩니다. 장비 설정은 바뀌지 않습니다."));
      editor.append(load,form,status);invSec.append(editor);
      let ready=false, saved="";
      load.onclick=async()=>{
        if(!active()||load.disabled)return;
        load.disabled=field.disabled=save.disabled=true;status.textContent="별칭 확인 중";
        try{
          const value=await request(path+"?anchor="+encodeURIComponent(d.anchor_radio_id));
          if(!active())return;
          if(value.label!==null&&typeof value.label!=="string")throw Error("invalid alias");
          saved=value.label||"";draft.fill(saved);
          ready=true;form.hidden=false;load.textContent="내 위치 별칭 다시 읽기";
          field.disabled=save.disabled=false;field.focus();
        }catch{if(active())status.textContent="현재 관측된 AP의 별칭을 읽을 수 없습니다.";}
        finally{if(active())load.disabled=false;}
      };
      form.onsubmit=async event=>{
        event.preventDefault();
        if(!active()||!ready||save.disabled)return;
        const value=field.value.trim();
        if(value===saved){status.textContent="별칭에 변경이 없습니다.";return;}
        const csrf=document.querySelector("input[name=csrf]")?.value;
        if(!csrf)return;
        load.disabled=field.disabled=save.disabled=true;
        try{
          const response=await hostFetch(path,{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
            body:new URLSearchParams({csrf,anchor:d.anchor_radio_id,label:value})});
          if(!active())return;
          if(!response.ok)throw Error("alias not saved");
          const result=await response.json();
          if(!active()||typeof result.changed!=="boolean")return;
          saved=value;draft.saved(value);
          status.textContent=result.changed?(value?"내 위치 별칭을 저장했습니다.":"내 위치 별칭을 지웠습니다."):"별칭에 변경이 없습니다.";
        }catch{if(active())status.textContent="별칭을 저장하지 못했습니다. AP가 다시 관측되는지와 입력 내용을 확인하세요.";}
        finally{if(active())load.disabled=field.disabled=save.disabled=false;}
      };
    }
    if(inv.anchors?.length){
      invSec.append(el("p","Standby / UAC 앵커 관측"),table(["관측 WLC","유형","역할","관측 시각 KST"],
        inv.anchors.map(a=>[a.source,a.kind==="standby"?"Standby AP":"UAC AP DB",(a.roles||[]).join(", ")||"미확인",kst(a.observed_at)])));
    }

    let focusBusy=false;
    const radioSec=el("section",null,"obs-detail-section ap-summary-radio");
    radioSec.append(el("h4","Radio · RF 관측 ("+(d.radios?.length||0)+"개)"));
    if(d.radios?.length){
      radioSec.append(table(["대역","채널","사용률 %","간섭률 %","NF dBm","단말 수"],
        d.radios.map(r=>{
          const cell=el("div",null,"obs-detail-actions");
          const btn=el("button","Radio 상세·이력");
          btn.addEventListener("click",()=>{obsHubState.returnToAp=apToken;openRadio(r.id);});
          cell.append(btn);
          if(desktopHost&&Object.hasOwn(r,"focus_id")&&["2.4GHz","5GHz"].includes(r.band)){
            const running=Boolean(r.focus_id);
            const action=el("button",running?"집중 관측 종료":"집중 관측 시작");
            action.type="button";action.disabled=!running&&!r.display_fresh;
            action.dataset.focusKey="focus-detail-"+r.id;
            action.setAttribute("aria-label",r.band+" "+action.textContent);
            action.setAttribute("aria-pressed",String(running));
            action.onclick=async()=>{
              if(expired||selected!==ticket||focusBusy||!action.isConnected||action.disabled)return;
              focusBusy=true;
              action.disabled=true;
              try{
                const result=await focusWrite(running?"end":"start",running?{id:r.focus_id}:{anchor:r.id});
                if(expired||selected!==ticket)return;
                notice(running?"집중 관측을 종료 이력에 남겼습니다.":result.already_active?"이미 집중 관측 중입니다.":
                  result.measurement==="local_provider"?"집중 관측 지정됨 · 첫 표본 대기":"집중 관측 기록만 저장됨 · 연결과 승인 상태를 확인하세요.");
                await openApDetail(apToken,trendHours,controller);
              }catch{
                if(!expired&&selected===ticket)notice("집중 관측을 변경하지 못했습니다. 최근 관측과 권한을 확인하세요.");
              }finally{focusBusy=false;if(action.isConnected)action.disabled=false;}
            };
            cell.append(action);
            if(running){
              const note=el("small",r.focus_generation?"집중 관측 · 측정 상태 확인 중":"집중 관측 · 기록만 저장됨");
              note.dataset.focusMeasurement=String(r.focus_id);
              cell.append(note);
            }
          }
          if(r.incident_id){
            const incBtn=el("button","위험 이력");
            incBtn.addEventListener("click",()=>openIncident(r.incident_id));
            cell.append(incBtn);
          }
          const obsText=unified?.radioObservationText?unified.radioObservationText(r):(r.freshness==="observed"?"최근 관측":"오래됨");
          const attText=unified?.radioAttestationText?unified.radioAttestationText(r):"현장 미검증";
          const refText=r.observation_attention?(unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status):"미확인";
          const band=el("div",r.band);
          const evidence=el("details");
          evidence.append(el("summary","Radio 근거 및 상세"),
            el("p",obsText+(r.observed_at?" · "+kst(r.observed_at)+" KST":""),"obs-note"),el("p",refText+" · "+attText+
            (r.quality_score!=null?" ("+r.quality_score+")":"")),cell);
          const latest=d.available===true&&!d.paused&&r.display_fresh===true;
          const observed=latest&&unified.operatorAbsoluteKst(r.observed_at);
          if(observed){
            const stamp=el("time",observed.slice(11),"rf-sample-time");
            stamp.dateTime=new Date(r.observed_at*1000).toISOString();
            stamp.title=observed;
            band.append(stamp);
          }
          band.append(evidence);
          const metric=(value,kind)=>latest?unified.radioMetric(value,kind,false,r):"미확인";
          return [band,r.channel??"미측정",metric(r.utilization,"utilization"),
            metric(r.interference,"interference"),metric(r.noise,"noise"),metric(r.clients,"clients")];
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
        more.append(pickWrap,neighborHost);
        renderNeighbor();
      }else{
        neighborHost.append(neighborPanel(d.radios[0]));
        more.append(neighborHost);
      }
    }else{
      radioSec.append(el("p","연결된 Radio 관측이 없습니다."));
    }

    const ssidSec=el("section",null,"obs-detail-section");

    const cross=d.ssids?.radio_grid;
    if(desktopHost&&d.source==="desktop"&&cross?.radios?.length&&cross.rows?.length){
      const panel=el("details");
      panel.append(el("summary","SSID별 Radio 관측"),
        el("p","관측은 연결 성공이나 장애 판정이 아닙니다. 미측정은 0이 아닙니다.","obs-note"),
        table(["SSID",...cross.radios.map(r=>r.band+" · 채널 "+r.channel)],
          cross.rows.map(r=>[r.ssid===""?"(빈 SSID)":r.ssid,...r.cells.map(c=>{
            const base=c.status!=="observed"?"미측정":c.connections==null?
              "BSS "+c.bss_count+"개 관측 · 연결 수 미측정":"BSS 관측 · 연결 "+c.connections+"건";
            const packet={suspected:"송수신 정체 의심",normal:"양방향 증가 대조군",unmeasured:"통신 미측정"}[c.packet_state];
            return packet?base+" · "+packet:base;
          })])));
      const impact=cross.impact;
      if(impact?.status==="unconfirmed"&&impact.reason==="measurement_only"){
        const status=el("p","부분 장애 미확인 · 영향 단말 미확인 · 정상 대조군 미확인","obs-note");
        status.setAttribute("role","note");
        status.setAttribute("aria-label","부분 장애 판정 근거");
        if(Number.isInteger(impact.observed_cells)&&Number.isInteger(impact.unmeasured_cells)){
          status.append(" · 관측 "+impact.observed_cells+"칸 · 미측정 "+impact.unmeasured_cells+"칸");
        }
        panel.append(status);
      }
      if(impact?.reason==="verified_packet_comparison"){
        const patterns={radio_multiple_ssids:"한 Radio의 여러 SSID 정체 의심",
          ssid_multiple_bands:"한 SSID의 여러 대역 정체 의심",
          shared_service:"공통 서비스 단서 · 부분 장애 판정 보류",insufficient:"부분 장애 범위 판정 보류"};
        const summary=el("p",(patterns[impact.pattern]||patterns.insufficient)+
          " · 영향 의심 단말 "+(Number.isSafeInteger(impact.affected_clients)?impact.affected_clients+"대":"미확인")+
          " · 양방향 증가 대조군 "+impact.normal_controls+"칸 · 통신 미측정 "+impact.packet_unmeasured_cells+"칸","obs-note");
        summary.setAttribute("role","note");summary.setAttribute("aria-label","부분 장애 판정 근거");
        panel.append(summary,el("p","동일 수집 회차에서 확인한 통신 표본입니다. 실제 서비스 장애나 복구를 확정하지 않습니다.","obs-note"));
      }
      ssidSec.append(panel);
    }
    if(d.ssids?.available && d.ssids.rows?.length){
      const sources=new Map(), proof=new Map();
      const ssidKey=(kind,name)=>JSON.stringify([kind,name]);
      for(const item of d.ssids.groups||[]){
        if((item.kind==="hidden"&&item.name===null)||(item.kind==="named"&&typeof item.name==="string"))
          proof.set(ssidKey(item.kind,item.name),item);
      }
      for(const row of d.ssids.rows){
        const [kind,name]=row.ssid===""?["hidden",null]:
          typeof row.ssid==="string"?["named",row.ssid]:["unknown",null];
        const key=ssidKey(kind,name);
        if(!sources.has(key))sources.set(key,{kind,name,rows:[]});
        sources.get(key).rows.push(row);
      }
      for(const [key,group] of sources){
        const counts=proof.get(key), label=group.kind==="hidden"?"(빈 SSID)":group.name??"SSID 미확인";
        const observation={observed:"최근 관측",partial:"일부 관측",unavailable:"관측 확인 불가"}[counts?.status]||"관측 확인 불가";
        const counted=Number.isSafeInteger(counts?.clients)&&counts.clients>=0;
        const held=Number.isSafeInteger(counts?.uncertain)&&counts.uncertain>0;
        const count=held?((counted?"확인 단말 "+counts.clients+"대 · ":"")+"단말 "+counts.uncertain+"대 판정 보류"):
          counted?"고유 단말 "+counts.clients+"대":"고유 단말 미확인";
        const row=el("details",null,"ap-ssid-group");
        row.append(el("summary",label+" · "+observation+" · "+count),
          table(["BSSID","대역","채널","BSS 연결 수","연관 단말","관측 시각"],
            group.rows.map(b=>[
              desktopHost&&d.source==="desktop"?operatorCopyField("bssid",b.bssid,()=>selected===ticket):b.bssid,
              b.band||"미확인",b.channel??"미확인",b.bss_clients==null?"미측정":String(b.bss_clients),
              b.assoc_clients==null?"미측정":String(b.assoc_clients),b.bss_at||"—"])));
        ssidSec.append(row);
      }
    }else{
      ssidSec.append(el("p",unified?.radioReasonLabel?unified.radioReasonLabel(d.ssids?.reason):d.ssids?.reason||"표시할 SSID/BSSID 자료가 없습니다."));
    }

    const clSec=el("section",null,"obs-detail-section");
    clSec.append(el("h4","연결 단말"));
    const genCl=d.clients?.general_association||{};
    const apTotal=el("p","AP 전체 연결 단말: ");
    apTotal.append(dom.apClientTotal(d.operator_reading,{current:apCountsCurrent(d,d.review),explain:true}));
    clSec.append(apTotal);
    clSec.append(el("p","일반 Association 집계: "+(genCl.assoc_clients_sum==null?"미측정":genCl.assoc_clients_sum+"건")+
      " · BSS 연결 수 합계: "+(genCl.bss_clients_sum==null?"미측정":genCl.bss_clients_sum+"건")+" ("+(genCl.note||"")+")"));
    const drop=d.clients?.recent_drop;
    if(Number.isInteger(drop?.previous)&&Number.isInteger(drop?.current)){
      clSec.append(el("p","최근 단말 급감: "+drop.previous+"대 → "+drop.current+"대 (동일 WLC의 연결 단말 관측)"));
    }
    const attCl=d.clients?.attested_detail||{};
    if(attCl.ambiguous)clSec.append(el("p","같은 WLC에 이름이 같은 AP가 있어 소속을 확인할 수 없는 단말은 제외했습니다.","notice"));
    if(attCl.truncated)clSec.append(el("p","확인된 임시 단말 중 처음 100건을 표시합니다.","notice"));
    if(attCl.rows?.length){
      const clients=el("div",null,"ap-client-evidence");
      clients.dataset.privateClients="";
      let timer;
      clients.clearPrivate=()=>{
        clearTimeout(timer);
        clients.replaceChildren(el("p","관측 만료 · 구간 재시도율 산출 불가 · 상세 다시 조회로 확인하세요."));
      };
      const remaining=attCl.refresh_after*1000-(performance.now()-requestedAt);
      if(Number.isFinite(remaining)&&remaining>0){
        clients.append(el("p","임시 단말 상세 (표시 "+attCl.rows.length+"건 · AP 전체 단말 수 아님 · Airtime 미수집 · DB 미저장)"),
          table(["임시 단말 ID","대역","Health %","ACK SNR dB","PHY Mbps","부분 점수","성공 프레임 재시도 %","Station Stats 구간 KST","단말 표 관측 시각 KST"],
            attCl.rows.map(c=>[clientButton(c),c.band,c.health??"미확인",c.snr??"미확인",c.last_phy_rate??"미확인",
              clientScore(c),stationRatio(c),stationInterval(c),kst(c.observed_at)])));
        timer=setTimeout(clients.clearPrivate,remaining);
      }else clients.clearPrivate();
      clSec.append(clients);
    }else{
      clSec.append(el("p",attCl.enabled?"이 AP에 해당하는 최근 단말 상세 관측이 없습니다. 수집 조건이 맞으면 자동으로 조회합니다.":
        "단말 상세 수집 비활성"));
    }

    if(d.identity_verified&&(desktopHost||["operator","admin"].includes($("role")?.dataset.role)))
      clSec.append(operatorApWeekdaysPanel(apToken,controller,()=>selected===ticket));

    const histSec=el("section",null,"obs-detail-section");
    histSec.append(el("h4","장애 이력"),
      el("p","위 Radio 표의 ‘Radio 상세·이력’에서 원본(7일)·5분(30일)·1시간(365일) 차트, CSV/HTML, RF Neighbor, 수동 정밀 예약을 바로 조회할 수 있습니다."));
    if(d.identity_verified&&(desktopHost||["operator","admin"].includes($("role")?.dataset.role)))
      histSec.append(operatorApAsOfPanel(apToken,controller,()=>selected===ticket));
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

    const surge=apClientSurgeBadge(d.client_surge_reference);
    if(surge){
      clSec.prepend(el("p",surge.title+" · 같은 AP의 10분 이내 검증된 관측값을 비교한 참고 신호이며, 과밀이나 장애를 확정하지 않아요.","obs-note"));
      clSec.prepend(surge);
    }
    const loss=apLossCountBadge(d.loss_reference);
    if(loss){
      invSec.append(loss,el("p",apLossCaveat+". 이탈 전에 확인한 관측값만 사용해요.","obs-note"));
    }
    const intermittent=apIntermittentBadge(d.intermittent_reference);
    if(intermittent){
      invSec.append(intermittent,el("p",intermittent.title,"obs-note"));
    }
    const ownerMove=apWlcMoveBadge(d.wlc_move_reference);
    if(ownerMove){
      invSec.append(ownerMove,el("p","수집에서 확인한 소속 WLC 변경입니다. 실제 서비스 장애 여부나 원인을 확정하지 않습니다.","obs-note"));
    }
    const summaryTotal=el("p","AP 전체 연결 단말: ","ap-summary-total");
    summaryTotal.append(dom.apClientTotal(d.operator_reading,{current:apCountsCurrent(d,d.review),explain:true}));
    const equipment=el("details",null,"obs-detail-section ap-summary-equipment");
    equipment.append(el("summary","장비·메모"),invSec);
    const clientElements=[clSec];
    const historyElements=[historyTools,histSec,operatorEventTimelinePanel({ap:apToken},current)];
    const heading=el("div",null,"ap-detail-heading");
    heading.append(el("h3",d.ap_name+" · AP 요약"),
      el("p","담당 WLC: "+(d.controller||"미확인")+" · Radio별 최근 측정 중 가장 이른 시각: "+
        (d.operator_reading?.oldest_observed_at?kst(d.operator_reading.oldest_observed_at)+" KST":"미확인")+
        " · "+(d.available&&!d.paused?"저장 관측 기준":"현재 관측 미확인"),"obs-note"),
      el("p","저장된 관측입니다. 실제 가동 상태와 장애 여부는 현장에서 확인하세요.","obs-note"),actions);
    out.replaceChildren(heading);
    if(desktopHost){
      if(clientMatch?.epoch===clientEpoch&&clientMatch.valid()&&clientMatch.expiresAt>Date.now()){
        const found=el("mark","선택한 단말 · "+clientMatch.caption,"client-selected");
        found.dataset.privateClients="";
        const expire=setTimeout(()=>found.remove(),clientMatch.expiresAt-Date.now());
        found.clearPrivate=()=>{clearTimeout(expire);found.remove();};
        out.querySelector("h3").after(found);
      }

    }
    const ownerActions=[goManual,goDiag,goHistory,goCompare];
    let ownerStale=false;
    const ownerCurrent=()=>current()&&!ownerStale;
    if(d.anchor_radio_id)historyElements.push(physicalApHangHistory(d,apToken,ownerCurrent));
    let fieldRecord=null;
    if(window.AwqmV15Panels?.manualHangReportPanel){
      // The incident history is keyed by the physical AP token. A Radio
      // anchor can change between observations of the same AP.
      const report=window.AwqmV15Panels.manualHangReportPanel({
        physical_ap_id:apToken,anchor:d.anchor_radio_id,
        ap_name:d.ap_name||apToken,
        owner_wlc_id:d.controller||"",
      });
      fieldRecord=report;
      ownerActions.push(report);
    }
    if(window.AwqmV15Panels?.manualApRebootPanel){
      const readiness=window.AwqmV15Panels.manualApRebootPanel({
        physical_ap_id:d.ap_id||d.anchor_radio_id||apToken,
        ap_name:d.ap_name||apToken,
        owner_wlc_id:d.controller||(d.controllers||[])[0]||"",
        clients_count:typeof d.clients_total==="number"?d.clients_total:null,
        canControl:false,
        readinessOnly:true,
      });
      historyElements.push(readiness);
      ownerActions.push(readiness);
    }
    ticket.observeOwnerRows=data=>{
      if(!ownerCurrent()||!d.controller||data.available!==true||data.paused||!Array.isArray(data.rows))return;
      const matches=data.rows.filter(row=>row.id===apToken);
      if(matches.length!==1)return;
      const row=matches[0];
      if(row.identity_verified!==true||row.freshness!=="observed"||
         !Array.isArray(row.controllers)||row.controllers.length!==1||
         row.controller!==row.controllers[0]||!row.controller||row.controller===d.controller)return;
      ownerStale=true;
      for(const control of ownerActions){
        if(control.tagName==="BUTTON")control.disabled=true;
        else control.inert=true;
      }
      const warning=el("p","담당 WLC 변경이 확인됐습니다. 조치 전에 상세를 다시 조회하세요.","obs-note");
      warning.setAttribute("role","status");
      heading.append(warning);
    };
    if(unified){
      rememberOperatorAp(d);
      const areaNeighbors=operatorAreaNeighbors(d.area_neighbors,()=>selected===ticket);
      if(areaNeighbors)more.append(areaNeighbors);
      const scope=representative?("대표 Radio "+(representative.band||"대역 미확인")+" · "):"";
      const brief=el("p",scope+unified.operatorRadioBrief(representative),"operator-rf-brief");
      actions.before(brief);
      const ref=d.cochannel_reference;
      if(ref&&typeof ref.area==="string"&&ref.count>=2){
        const note=el("div",null,"operator-cochannel");
        const compare=el("button",ref.label+" 이름 기준 · "+ref.band+" ch"+ref.channel+" AP "+ref.count+"대 비교");
        compare.type="button";
        compare.addEventListener("click",()=>{if(selected===ticket)openOperatorCochannel(ref);});
        note.append(compare,el("small","해당 AP 포함 · 같은 WLC의 같은 수집 주기에서 확인한 채널입니다. 실제 위치·간섭 원인은 미확정입니다."));
        more.append(note);
      }
      if(representative)more.append(operatorMiniTrend(representative,{valid:()=>selected===ticket,initialHours:trendHours}));
      if(d.identity_verified&&unified.operatorApToken(d.maintenance_id)){
        const editor=operatorApNoteEditor(d.operator_note_id,d.maintenance_id,current,apToken);
        if(editor)invSec.prepend(editor);
      }
    }
    const summary=el("section",null,"ap-detail-screen");
    summary.setAttribute("aria-label","AP 요약");
    const links=el("div",null,"obs-detail-actions ap-summary-links");
    const sub=el("section",null,"ap-detail-screen");
    sub.hidden=true;
    const scrollBox=detailRoute?document.scrollingElement:$("detail");
    let screen=0, origin=null, summaryScroll=0;
    const back=el("button","AP 요약으로 돌아가기");
    back.type="button";
    back.onclick=()=>{
      if(!current()||sub.hidden)return;
      ++screen;
      // Rebuilding only optional output on entry keeps delayed private reads
      // from resurfacing when the same AP's subpage is opened again.
      for(const node of sub.querySelectorAll("[data-ap-summary-optional]"))node.remove();
      sub.replaceChildren();
      sub.hidden=true;summary.hidden=false;
      scrollBox.scrollTop=summaryScroll;
      origin?.focus({preventScroll:true});
    };
    function openSection(label,nodes,makeOptional,first=false){
      const button=el("button",label);
      button.type="button";
      button.onclick=()=>{
        if(!current()||summary.hidden)return;
        const generation=++screen;
        const heading=el("h4",label);
        heading.tabIndex=-1;
        origin=button;summaryScroll=scrollBox.scrollTop;
        summary.hidden=true;sub.hidden=false;
        sub.setAttribute("aria-label",label);
        sub.replaceChildren(back,heading,...nodes);
        if(makeOptional){
          const valid=()=>ownerCurrent()&&screen===generation&&!sub.hidden;
          const optional=makeOptional(valid);
          optional.dataset.apSummaryOptional="";
          if(first)heading.after(optional);else sub.append(optional);
        }
        heading.focus({preventScroll:true});
        heading.scrollIntoView({block:"nearest"});
      };
      links.append(button);
      return button;
    }
    openSection("연결 단말·사용량",clientElements,desktopHost?valid=>{
      const extra=el("div");
      extra.append(clientTablePanel(apToken,d,valid),apTrafficEvidencePanel(d,apToken,valid));
      return extra;
    }:null);
    const historySection=openSection("장애 이력·조치",historyElements,d.review_connection_ref&&d.controller?()=>{
      const history=el("div");
      void availability.showDetail(history,d.review_connection_ref,()=>historySection.click(),"24h",d.controller);
      return history;
    }:null,true);
    links.append(goManual);
    goManual.onclick=()=>{
      if(!ownerCurrent()||!summary.isConnected||summary.hidden)return;
      const generation=++screen;
      origin=goManual;summaryScroll=scrollBox.scrollTop;
      summary.hidden=true;sub.hidden=false;
      sub.setAttribute("aria-label","발생 시각 전후 조회");
      const host=el("div"),title=el("h4",d.ap_name+" · 발생 시각 전후 조회");
      title.tabIndex=-1;
      sub.replaceChildren(back,title,host);
      const valid=()=>ownerCurrent()&&screen===generation&&!sub.hidden;
      renderStoredMeasurements(host,{targetKind:"ap",targetId:apToken,reportTime:true,
        serial:0,reportValue:investigation?.reportValue,radius:investigation?.radius,
        autoRun:!!investigation},{controller:controller||d.controller,radioId:investigation?.radioId,valid});
      title.focus({preventScroll:true});
      title.scrollIntoView({block:"nearest"});
    };
    const rfEvidence=()=>{if(current()&&!goHistory.disabled)goHistory.click();};
    const historyEvidence=()=>{if(current())historySection.click();};
    const caseLink=event=>{
      if(!current()||!["hang","hang_v15","availability","rf"].includes(event.source)||!event.id||event.controller!==d.controller)return;
      saveV15ReturnState({selected:{kind:"ap",id:apToken,physical:true}});
      const kind={hang:"hang",hang_v15:"hang",availability:"availability",rf:"rf"}[event.source];
      Object.assign(incidentIndexState.current,{kind,page:1,q:event.id,notes:false,focus:false,confirmedOnly:false,
        workflow:"all",nocCohort:null,exactCase:{id:event.id,source:event.source,controller:event.controller}});
      Object.assign(incidentsHubState,{tab:"current",toolsOpen:false,hangGroup:null,autoRun:false});
      navigate("incidents");
    };
    const overview=apReviewOverview(d,{total:summaryTotal,actions:{down:historyEvidence,hang:historyEvidence,
      repeat:historyEvidence,rf_danger:rfEvidence,rf_watch:rfEvidence,unknown:()=>{if(current())goDiag.click();}},caseLink});
    // Keep the operating summary ahead of optional equipment and historical evidence.
    const ssidDetails=el("details",null,"ap-ssid-details");
    ssidDetails.append(el("summary","SSID·BSSID별 연결"),ssidSec);
    summary.append(overview,radioSec,links,ssidDetails);
    if(fieldRecord)summary.append(fieldRecord);
    summary.append(currentTools,equipment,more);
    out.append(summary,sub);
    if(investigation&&ownerCurrent())goManual.click();
  }catch(e){
    if(current())out.replaceChildren(el("p",apAccessMessage(e)));
  }finally{
    if(apDetailRead===readController)apDetailRead=null;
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
  const reqSeq=++diagRequestSeq, generation=sessionGeneration;
  const out=$("content");
  const stillCurrent=()=>!expired&&reqSeq===diagRequestSeq&&view==="diagnostics"&&generation===sessionGeneration;
  const frame=diagCache, primary=primaryBookmarkId();
  const frameAge=()=>Date.now()/1000-(frame?.published??0);
  const sameFrame=()=>frame&&frame.controllerFilter===controllerFilter&&frame.primary===primary&&frame.generation===generation&&
    out.contains(frame.badge);
  const sameDatedFrame=()=>sameFrame()&&frameAge()>=0&&frameAge()<=120;
  const failed=(error,fromRequest=false)=>{
    if(!stillCurrent())return;
    const message="공통 수집 진단 정보를 조회할 수 없습니다.";
    if(background&&fromRequest&&browserTransportError(error)&&sameDatedFrame()&&Number.isFinite(frame.verifiedAt)){
      frame.retained=true;
      frame.badge.textContent="직전 정상 데이터 유지 중 · 표시 범위 내 가장 오래된 Radio 수집 "+
        kst(frame.verifiedAt)+" KST · 새 데이터가 아닙니다.";
      frame.badge.hidden=false;
      notice(message);
    }else{
      diagCache=null;
      out.replaceChildren(el("p",message));
    }
  };
  let d=null;
  if(useCache&&sameDatedFrame()&&!frame.retained){
    d=frame.data;
  }else{
    if(!background||!sameFrame())out.replaceChildren(el("p","공통 수집 진단 조회 중"));
    try{
      const params=new URLSearchParams();
      if(controllerFilter)params.set("controller",controllerFilter);
      d=await request("/api/observations/diagnostics"+(params.toString()?"?"+params:""));
      if(!stillCurrent())return;
      // A user may start interacting after the automatic request was sent.
      if(background&&diagnosticsInteracting(out))return;
    }catch(e){
      failed(e,true);
      return;
    }
  }
  try{
    if(d.observation_scope?.problem){
      out.replaceChildren(el("p",scopeIssue(d.observation_scope.problem),"obs-note"));
      return;
    }
    const pub=d.publication||{};
    const headerNote="화면 데이터 갱신 상태: "+(pub.status==="ok"?"정상":(unified?.radioObsLabels?.[pub.status]||pub.status||"미확인"))+
      " · 화면 데이터 갱신 시각 "+kst(d.published_at)+" · 추가 SSH 실행 없음";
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
      ...(d.observation_scope?.choices??registeredWlcCatalog.map(item=>item.id)),
      ...original.map(c=>c.controller),
      ...(controllerFilter?[controllerFilter]:[]),
    ].filter(Boolean)));
    for(const cid of wlcIds)wlcPick.append(new Option(cid,cid));
    wlcPick.value=controllerFilter||"";
    wlcPick.addEventListener("change",()=>openDiagnostics(wlcPick.value));
    wlcLabel.append(wlcPick);
    const refreshDiag=el("button","새로고침");
    refreshDiag.type="button";
    refreshDiag.addEventListener("click",()=>refresh(true));
    controls.append(wlcLabel,refreshDiag);

    const okCount=stateRows.filter(r=>r.level==="ok").length;
    const waiting=stateRows.filter(r=>r.level==="waiting").length;
    const check=stateRows.length-okCount-waiting;
    const counters=el("div",null,"panel-tools");
    counters.setAttribute("role","group");
    counters.setAttribute("aria-label","수집 상태별 조회");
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
    const now=Date.now()/1000;
    const sane=at=>Number.isFinite(at)&&at>0&&at<=d.published_at;
    const snapshotOk=d.available===true&&d.paused===false&&pub.status==="ok"&&
      Number.isFinite(d.published_at)&&d.published_at>0&&d.published_at<=now&&now-d.published_at<=120;
    const timedFailures=snapshotOk?visibleRows.filter(({c})=>{
      const radio=c.radio;
      return c.ssh_connection?.status!=="auth_blocked"&&radio?.observation_status==="failed"&&
        radio.reason!=="auth_blocked"&&radio.commands?.["show ap radio-summary"]?.status==="transport_error"&&
        sane(radio.last_radio_success_at)&&sane(radio.last_radio_attempt_at)&&radio.last_radio_attempt_at>radio.last_radio_success_at;
    }).map(({c})=>c.radio.last_radio_success_at):[];
    const badge=el("p",null,"operator-retained-collection");
    badge.id="diag-retained-collection";badge.setAttribute("role","status");
    badge.hidden=!timedFailures.length;
    if(timedFailures.length)badge.textContent="장비 수집 실패 "+timedFailures.length+"대 · 직전 정상 데이터 유지 중 · "+
      "실패 장비의 가장 오래된 Radio 정상 수집 "+kst(Math.min(...timedFailures))+" KST · 새 데이터가 아닙니다.";
    const verifiedAt=snapshotOk&&visibleRows.length&&visibleRows.every(({c,level})=>
      level==="ok"&&sane(c.radio?.last_radio_success_at))
      ?Math.min(...visibleRows.map(({c})=>c.radio.last_radio_success_at)):null;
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
      detailActions.push(el("p","수집 실패 원인 상위 3개 · "+collectionFailureSummary(c.collection_failures)));
      detailActions.push(el("p",(group?group+" · ":"")+"마지막 확인된 수집 "+kst(c.last_success_at)+
        " · 연결 "+(c.ssh_connection?.label||"미확인")+" · 다음 예정 "+kst(c.next_due_at)));
      if(desktopHost&&window.awqmSelectWlcAccount){
        const account=el("button","장비 및 계정 설정");account.type="button";
        account.onclick=()=>{selectSettings("devices");window.awqmSelectWlcAccount(c.controller);};
        detailActions.push(account);
      }
      if(desktopHost)detailActions.push(unified.button("이 장비 수집 관리",()=>openControllerOverview(c.controller)));
    }
    const children=[
      el("h3","공통 수집 진단"+(controllerFilter?" · "+controllerFilter:"")),
      el("p",headerNote), badge,
      el("p","화면 표시·수집·파싱 지연은 실제 장비 또는 무선 장애 판정이 아닙니다."),
      controls, counters,
      summaryTable, ...detailActions,
      ...(typeof availability!=="undefined"&&availability?[availability.diagnostics(controllerFilter)]:[]),
      ...(controllerFilter&&typeof wlcDailyCollectionPanel==="function"?[wlcDailyCollectionPanel(controllerFilter,()=>!expired&&view==="diagnostics"&&diagScope===controllerFilter)]:[]),
      ...(typeof window!=="undefined"&&window.AwqmV15Panels?.selfDiagnosticsPanel?[window.AwqmV15Panels.selfDiagnosticsPanel()]:[]),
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
      // #8: 사용자 개입 미수집 이력 분리 표기
      const uiSec=el("section",null,"card user-intervention-section");
      uiSec.id="diag-user-interventions";
      uiSec.append(el("h4","사용자 개입 미수집 이력"),el("p","수동 중지·일시정지·설정 변경 등 사용자 개입으로 수집이 중단된 구간을 장비/네트워크 장애와 분리해 기록합니다.","notice"));
      const filterRow=el("div",null,"toolbar");
      const wlcSel=el("select");
      wlcSel.setAttribute("aria-label","개입 이력 장비 필터");
      wlcSel.append(new Option("전체 장비","all"));
      for(const c of (d.controllers||[])){
        wlcSel.append(new Option(c.controller+(c.hostname?" ("+c.hostname+")":""),c.controller));
      }
      if(controllerFilter)wlcSel.value=controllerFilter;
      const kindSel=el("select");
      kindSel.setAttribute("aria-label","개입 유형 필터");
      for(const [val,lbl] of [["all","전체 유형"],["stop_all","전체 정기 수집 중지"],["stop_wlc","개별 장비 중지"],["pause_wlc","장비 일시정지"],["pause_all","전체 수집 일시정지"],["config_change","장비·계정 설정 변경"]]){
        kindSel.append(new Option(lbl,val));
      }
      const uiBody=el("div");
      let interventionSeq=0;
      const loadInterventions=async()=>{
        const seq=++interventionSeq;
        const current=()=>seq===interventionSeq&&uiBody.isConnected&&!expired&&generation===sessionGeneration;
        uiBody.replaceChildren(el("p","개입 이력을 불러오는 중입니다.","notice"));
        try{
          const qs=new URLSearchParams();
          if(wlcSel.value&&wlcSel.value!=="all")qs.set("controller",wlcSel.value);
          if(kindSel.value&&kindSel.value!=="all")qs.set("kind",kindSel.value);
          const res=await request("/api/user-interventions"+(qs.toString()?"?"+qs.toString():""));
          if(!current())return;
          const warning=res.history_incomplete?
            [el("p","일부 중단 이력을 기록하지 못했습니다. 실제 수집 상태와 다를 수 있습니다.","notice")]:[];
          const rows=res.events;
          if(!rows.length){
            uiBody.replaceChildren(...warning,el("p","기록된 사용자 개입 미수집 이력이 없습니다.","notice"));
            return;
          }
          const uiTbl=table(["시작 (KST)","종료 (KST)","공백(초)","개입 유형","대상 장비","중단된 명령","비고"],rows.map(ev=>[
            ev.started_kst||kst(ev.started_at),
            ev.ongoing?"진행 중(미재개)":(ev.ended_kst||kst(ev.ended_at)),
            ev.duration_s!=null?String(ev.duration_s):"—",
            ev.kind_label||ev.kind,
            ev.target==="ALL"?"전체"+(ev.targets?.length?" ("+ev.targets.length+"대)":""):ev.target,
            ev.interrupted_commands?.length?ev.interrupted_commands.join(", "):"—",
            ev.detail||"—"
          ]));
          uiBody.replaceChildren(...warning,uiTbl);
        }catch(_e){
          if(current())uiBody.replaceChildren(el("p","사용자 개입 이력을 불러오지 못했습니다.","notice"));
        }
      };
      wlcSel.addEventListener("change",loadInterventions);
      kindSel.addEventListener("change",loadInterventions);
      filterRow.append(wlcSel,kindSel);
      uiSec.append(filterRow,uiBody);
      children.push(uiSec);
      loadInterventions();
    }else{
      const helpText="서비스 화면은 수집 원문을 보관하거나 표시하지 않습니다. 저장된 진단 요약만 볼 수 있습니다.";
      children.push(unified?.operatorHelp?.("서비스 화면의 수집 원문 안내",helpText)||el("p",helpText));
    }
    out.replaceChildren(...children);
    diagCache={controllerFilter,primary,generation,badge,data:d,published:d.published_at,verifiedAt,retained:false};
  }catch(e){
    failed(e);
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

function downElapsed(seconds){
  const hours=Math.floor(seconds/3600),minutes=Math.floor(seconds%3600/60);
  return [hours?hours+"시간":"",minutes?minutes+"분":"",!hours&&!minutes||seconds%60?seconds%60+"초":""].filter(Boolean).join(" ");
}

function openDownInventory(trigger){
  if(expired||document.body.dataset.sessionPending||document.querySelector("dialog[open]"))return;
  const dialog=el("dialog",null,"operator-daily-report obs-down-dialog"), title=el("h2","Down AP");
  dialog.id="obs-down-dialog";title.id="obs-down-title";
  dialog.setAttribute("aria-labelledby",title.id);
  const controls=el("div",null,"panel-tools"),close=el("button","닫기"),reload=el("button","다시 조회");
  const mode=el("select"),search=el("input"),modeLabel=el("label","Down 조건 "),searchLabel=el("label","검색 ");
  mode.id="obs-down-mode";mode.append(new Option("현재 Down 전체","current"),new Option("1시간 이상 Down","hour"));
  modeLabel.append(mode);
  search.id="obs-down-search";search.type="search";search.maxLength=1280;
  search.placeholder="AP 이름 · MAC · WLC";searchLabel.append(search);
  const q=obsHubState.q.trim(),channel=/^ch\s*[1-9]\d{0,2}$/i.test(q);
  search.value=channel?"":q;
  const scoped=applyObservationScope(new URLSearchParams());
  const rf=observationKey()==="radios"&&obsHubState.rfGroup;
  if(rf)scoped.set("rf_group",rf);
  const caption=$("scope-summary")?.textContent||"무선 서비스를 제공하는 모든 WLC";
  const status=el("p"),results=el("div");
  status.id="obs-down-status";status.setAttribute("role","status");
  controls.append(modeLabel,searchLabel,reload,close);
  dialog.append(title,el("p",caption+(rf?" · "+obsHubState.rfGroupLabel:"")),controls,
    el("p","대역·채널·RF 상태와 목록의 빠른 필터는 이 창에서 해제됩니다. 닫으면 원래 목록으로 돌아갑니다.","obs-note"),
    el("p","같은 WLC에서 연속으로 Down을 확인한 경과입니다. 실제 서비스 장애 시간은 알 수 없습니다. 중복 보고는 최장 관측 경과를 표시합니다.","obs-note"),
    status,results);
  const generation=sessionGeneration;
  let serial=0,timer=null;
  function current(id){
    return !expired&&generation===sessionGeneration&&serial===id&&dialog.open&&dialog.isConnected&&
      trigger.isConnected&&view==="observations";
  }
  async function read(page){
    const id=++serial;
    clearTimeout(timer);
    results.replaceChildren();
    status.textContent="현재 인벤토리 확인 중…";
    const params=new URLSearchParams(scoped);
    params.set("down",mode.value);params.set("page",String(page));params.set("size","50");
    if(search.value.trim())params.set("q",search.value.trim());
    try{
      const result=await request("/api/observations/aps?"+params);
      if(!current(id))return;
      if(result.observation_scope?.problem){
        status.textContent=scopeIssue(result.observation_scope.problem)+" · 원래 목록에서 범위를 확인하세요.";return;
      }
      if(!result.available){
        status.textContent=result.status==="unsupported"?"현재 모드에서는 Down 인벤토리 조회를 지원하지 않습니다.":
          "확인 불가 · 유효한 인벤토리가 없습니다. 수집 상태와 마지막 관측 시각을 확인하세요.";
        return;
      }
      const partial=result.status==="partial";
      status.textContent=(partial?"일부 미수집 · 확인한 범위에서 ":"")+"Down AP "+result.total+"대 · Down 보고 "+result.report_count+"건";
      if(partial)results.append(el("p","미수집 또는 만료된 WLC "+result.missing.join(", ")+" · 전체 Down 수는 확인할 수 없습니다.","obs-note"));
      const stamps=Object.values(result.observed_at);
      if(stamps.length)results.append(el("p","관측 "+kst(Math.min(...stamps))+" ~ "+kst(Math.max(...stamps))+" KST","obs-note"));
      if(!result.total){
        results.append(el("p",mode.value==="hour"?"확인한 범위에서 1시간 이상 연속 Down으로 관측된 AP가 없습니다.":
          "확인한 범위에서 현재 Down으로 관측된 AP가 없습니다."));
        return;
      }
      if(!result.rows.length&&page>1){void read(1);return;}
      results.append(table(["AP 이름","보고 WLC","Down 보고","연속 Down 관측 경과","관측 시각 KST"],
        result.rows.map(r=>[r.ap_name,r.controllers.join(", "),r.report_count+"건",downElapsed(r.elapsed_seconds),kst(r.observed_at)])));
      if(result.total>result.size)results.append(renderObsPager(result.total,result.page,result.size,read));
    }catch{
      if(current(id))status.textContent="Down 인벤토리를 불러올 수 없습니다. 검색 조건이나 연결 상태를 확인하세요.";
    }
  }
  search.oninput=()=>{
    serial++;clearTimeout(timer);status.textContent="검색 중…";results.replaceChildren();
    timer=setTimeout(()=>void read(1),200);
  };
  search.onkeydown=event=>{if(event.key==="Enter"&&!event.isComposing){event.preventDefault();void read(1);}};
  mode.onchange=reload.onclick=()=>void read(1);
  close.onclick=()=>dialog.close();
  dialog.onkeydown=event=>{
    if(event.key==="Escape"&&!event.isComposing){
      event.preventDefault();event.stopPropagation();dialog.close();
    }
  };
  dialog.onclose=()=>{
    clearTimeout(timer);serial++;dialog.remove();
    // Native close can restore focus before this queued event runs. Avoid
    // stealing it from the next control during keyboard navigation.
    if(!expired&&trigger.isConnected&&document.activeElement===document.body)
      trigger.focus({preventScroll:true});
  };
  $("obs-hub").append(dialog);dialog.showModal();mode.focus();void read(1);
}

function observationKey(){
  if(obsHubState.tab==="rf-cluster")return "rf-cluster";
  return obsHubState.tab==="ap"&&obsHubState.apSubView!=="physical"?obsHubState.apSubView:obsHubState.tab;
}
function changePrimaryScope(value){
  // Rebuild from the selected primary. Retain free text, never a former controller or detail.
  const {q,tab,apSubView}=obsHubState;
  clearObservationContext();
  Object.assign(obsHubState,{q,tab,apSubView});
  obsHubState.tabQueries[observationKey()]=q;
  incidentVersion++;incidentsHubState.serial++;incidentsHubState.candidatePage=1;
  incidentCutoff=null;v15ReturnStack=[];viewContext.clear();
  if($("restore-target"))$("restore-target").hidden=true;
  syncControllerScope("",false,false);
  setPrimaryFilter(value);
  syncPrivateWlcBookmark("");
  overviewData=null;overviewRfDetail=null;trendCache=null;
  rfViewState.groupId="";rfViewState.controller="";rfViewState.groupsData=null;
  rfViewState.lastRanking=null;rfViewState.fetchedAt=0;
  updateScopeBar();
}
const scopeReasons={
  role_unconfirmed:"역할 미확인",configuration_invalid:"표시 그룹 설정 오류",
  membership_unconfirmed:"관측된 클러스터 없음",membership_unknown:"소속 정보 없음",
  membership_conflict:"소속 상충",membership_stale:"소속 관측 만료",incomplete_group:"그룹 구성 미완료",
  configured_group_unavailable:"선택한 그룹 확인 불가",rf_membership_stale:"RF 소속 만료 또는 미확인",
  controller_outside_scope:"선택 WLC가 범위에 없습니다",invalid_group:"잘못된 그룹",
  management_area_unavailable:"선택한 MM 관리 영역을 확인할 수 없습니다",
  empty_scope:"조건에 맞는 서비스 WLC가 없습니다"
};
function scopeIssue(key){return scopeReasons[key]||"소속 근거 부족";}
function observationScope(){
  const s=obsHubState;
  return JSON.stringify([boardFilters.cluster_group,boardFilters.rf_group,boardFilters.management_area,boardFilters.service_scope,s.controller,s.band,s.freshness,s.risk_status,s.ssidKind,s.ssidValue,s.rfGroup,s.radioSort,s.quickRadio,
    s.areaGrouped,s.areaId,s.areaChannel,s.areaChipId,s.apModelId,s.pinsOnly]);
}
function clearObservationContext(){
  clearTimeout(obsHubState.debounceTimer);
  clearTimeout(obsHubState.clientTimer);
  obsHubState.serial++;
  apLastViewed=null;
  apSelection.clear();apSelectionScope=null;
  Object.assign(obsHubState,{pinsOnly:false,debounceTimer:null,clientTimer:null,lastWlcRows:[],returnToAp:null,
    q:"",searchReturnPage:null,tabQueries:{},pages:{},page:1,controller:"",band:"",freshness:"",risk_status:"",
    areaGrouped:false,areaId:"",areaPicked:false,areaChipId:"",apModelId:"",areaCollapsed:false,areaChannel:null,
    ssidKind:"all",ssidValue:"",ssidOptions:[],wlcOptions:[],reload:null,rfGroup:"",rfGroupLabel:"",radioSort:uiViewPrefs.sort||"severity",quickRadio:"",radioFilterDetails:false,radioBands:[]});
}

function operatorObservationPresets(tab,reload){
  if(!operatorApContextUsable()||!["ap","radios","ssids","client"].includes(tab))return null;
  const key=viewPrefsKey.replace("awqm_ui_prefs_v1-","awqm_filter_presets_v1-");
  const section=el("details",null,"obs-quick-presets");
  section.id="obs-quick-presets";
  const summary=el("summary","저장한 필터");
  const picks=el("div",null,"panel-tools");
  const form=el("form",null,"panel-tools"), name=el("input"), label=el("label","프리셋 이름 ");
  name.type="text";name.maxLength=32;name.autocomplete="off";
  label.append(name);
  const save=el("button","현재 필터 저장"), status=el("small");
  save.type="submit";status.setAttribute("role","status");
  const usable=()=>operatorApContextUsable()&&section.isConnected&&view==="observations"&&observationKey()===tab;
  const read=()=>{
    try{
      const raw=readLocal(key);
      if(raw&&raw.length<=4096)return unified.operatorFilterPresets(JSON.parse(raw));
    }catch{}
    return [];
  };
  const write=items=>{
    try{localStorage.setItem(key,JSON.stringify(unified.operatorFilterPresets(items)));return true;}
    catch{status.textContent="이 브라우저에 저장하지 못했습니다.";return false;}
  };
  let pending=false;
  const persist=async operation=>{
    if(pending||!usable())return;
    pending=true;
    try{
      if(await checkSession()&&usable())operation(read());
    }finally{pending=false;}
  };
  const renderPicks=()=>{
    picks.replaceChildren();
    for(const item of read().filter(item=>unified.operatorReadShare(item.filter).tab===tab)){
      const apply=el("button",item.name), remove=el("button","삭제");
      apply.type=remove.type="button";
      remove.setAttribute("aria-label",item.name+" 삭제");
      apply.onclick=async()=>{
        if(!usable()||!await checkSession()||!usable()||
           !read().some(saved=>saved.name===item.name&&saved.filter===item.filter))return;
        const state=unified.operatorReadShare(item.filter);
        clearTimeout(obsHubState.debounceTimer);
        obsHubState.debounceTimer=null;
        Object.assign(obsHubState,{band:state.band||"",page:1});
        if(tab==="ap"||tab==="radios"){
          obsHubState.quickRadio=state.quick||"";obsHubState.radioSort=state.sort||"severity";
        }
        if(tab==="ap"&&!obsHubState.areaId&&!obsHubState.areaChipId&&!obsHubState.apModelId&&obsHubState.areaChannel==null){
          obsHubState.areaGrouped=state.area===true;
          obsHubState.areaCollapsed=false;
        }
        clearDetail();reload();
        $("obs-quick-presets")?.setAttribute("open","");
        $("obs-quick-presets")?.querySelector("summary")?.focus({preventScroll:true});
      };
      remove.onclick=()=>void persist(items=>{
        if(write(items.filter(saved=>saved.name!==item.name||saved.filter!==item.filter))){
          renderPicks();summary.focus();status.textContent="프리셋을 삭제했습니다.";
        }
      });
      const pair=el("span",null,"panel-tools");
      pair.append(apply,remove);picks.append(pair);
    }
  };
  form.onsubmit=event=>{
    event.preventDefault();
    const value=unified.operatorFilterPresetName(name.value);
    if(!value){status.textContent="프리셋 이름을 1~32자로 입력해 주세요.";return;}
    const filter=unified.operatorShareFragment({view:"observations",tab,band:obsHubState.band,
      quick:obsHubState.quickRadio,sort:obsHubState.radioSort,area:obsHubState.areaGrouped===true});
    void persist(items=>{
      if(items.some(item=>item.name.toLowerCase()===value.toLowerCase())){
        status.textContent="같은 이름이 있습니다. 다른 이름을 사용해 주세요.";return;
      }
      if(items.length>=8){status.textContent="최대 8개를 저장할 수 있습니다.";return;}
      if(write([...items,{name:value,filter}])){name.value="";renderPicks();status.textContent="프리셋을 저장했습니다.";}
    });
  };
  form.append(label,save);
  section.append(summary,el("small","이 브라우저의 현재 계정에만 저장됩니다. 검색어·장비 선택은 저장하거나 바꾸지 않습니다. 이름에 민감한 정보를 넣지 마세요."),picks,form,status);
  renderPicks();
  return section;
}

function openDefaultApList(mode="review"){
  const controller=boardFilters.controller||"";
  // Keep each secondary tool's query for this session, but always start
  // a direct AP-menu visit on the unfiltered review list.
  const tabQueries={...obsHubState.tabQueries,ap:""};
  clearObservationContext();
  Object.assign(obsHubState,{controller,tabQueries,tab:"ap",apSubView:"physical",
    reviewMode:["normal","unknown","all"].includes(mode)?mode:"review"});
  clearDetail();
  if(view==="observations")renderObservationsHub($("content"));else navigate("observations");
}

async function renderObservationsHub(parent){
  if(!operatorDisplaySupported())resetOperatorDisplay();
  else showOperatorDisplay();
  if(expired||!parent)return;
  // UI-009 legacy route migration: WLC -> Overview WLC cards; RF cluster -> Overview RF History/Distribution deck.
  if(obsHubState.tab==="wlc"){
    obsHubState.tab="ap";obsHubState.apSubView="physical";
    notice("현황에서 WLC 구성을 확인하세요.");
    navigate("overview");
    return;
  }
  if(obsHubState.tab==="rf-cluster"){
    obsHubState.tab="ap";obsHubState.apSubView="physical";
    pendingOpenOverviewHistory=true;
    notice("클러스터 RF 분석은 현황 → RF 이력·분포 보기에서 확인합니다.");
    navigate("overview");
    return;
  }
  clearTimeout(obsHubState.debounceTimer);
  obsHubState.debounceTimer=null;
  const hub=el("section",null,"obs-hub");
  hub.id="obs-hub";
  const isClientView=obsHubState.tab==="client";
  const isPhysicalList=observationKey()==="ap";
  if(isPhysicalList)hub.classList.add("ap-list-hub");
  const pageTitle=({client:"AP 상태 · 연결 단말",radios:"AP 상태 · Radio 비교",ssids:"AP 상태 · SSID·BSSID 검색"})[observationKey()]||"AP 상태";
  if($("heading"))$("heading").textContent=pageTitle;
  if($("current-location"))$("current-location").textContent=pageTitle;
  const top=el("div",null,"obs-hub-top");
  top.setAttribute("aria-label",pageTitle);
  const topTools=el("div",null,"panel-tools");
  if(v15ReturnStack.length){
    const backBtn=el("button","이전 화면으로 돌아가기");
    backBtn.type="button";
    backBtn.addEventListener("click",()=>restoreV15ReturnState());
    topTools.append(backBtn);
  }
  const clientMode=el("button",isClientView?"AP 목록으로":"연결 단말");
  clientMode.id="ap-client-mode";clientMode.type="button";
  clientMode.onclick=()=>window.awqmSwitchQualityTab(isClientView?"ap":"client");
  const moreTools=el("details",null,"ap-secondary-tools");
  moreTools.id="ap-secondary-tools";
  moreTools.open=Boolean(parent.querySelector("#ap-secondary-tools")?.open);
  const moreBody=el("div",null,"panel-tools");
  moreTools.append(el("summary",isPhysicalList?"도구":"더보기"),moreBody);
  (isClientView?topTools:moreBody).append(clientMode);
  let down=null;
  if(!isClientView){
    down=el("button","Down AP");
    down.id="obs-open-down";down.type="button";down.setAttribute("aria-haspopup","dialog");
    down.onclick=()=>openDownInventory(down);moreBody.append(down);
  }
  const reloadBtn=el("button","새로고침");
  reloadBtn.addEventListener("click",()=>{
    loadObsTab();
  });
  topTools.append(reloadBtn);
  if(!isClientView&&!isPhysicalList)topTools.append(moreTools);
  syncOperatorPageLink();
  top.append(topTools);

  const statusLine=el("p","관측 자료를 불러오는 중…","obs-hub-status");
  statusLine.setAttribute("role","status");
  const sortStatus=el("div",null,"obs-hub-status");
  sortStatus.setAttribute("role","status");
  sortStatus.dataset.observationSortStatus="";
  sortStatus.hidden=true;

  const activeKey=observationKey();
  const apOnlyQuick=["factory_name","long_down","intermittent"];
  const modeBar=el("div",null,"obs-subtabs ap-mode-actions");
  modeBar.hidden=isClientView;
  const compareMenu=el("details");
  compareMenu.id="ap-compare-search";
  compareMenu.open=activeKey==="radios"||activeKey==="ssids";
  compareMenu.append(el("summary","여러 AP의 Radio·SSID 조회"));
  const compareButtons=el("div",null,"panel-tools");
  compareButtons.setAttribute("role","group");
  compareButtons.setAttribute("aria-label","비교·검색");
  compareMenu.append(compareButtons);
  for(const [key,label] of [["ap","AP 목록"],["radios","전체 Radio 비교"],["ssids","SSID·BSSID 검색"]]){
    const b=el("button",label);
    b.type="button";
    b.dataset.apSubview=key==="ap"?"physical":key;
    b.id="ap-mode-"+key;
    b.setAttribute("aria-controls","obs-panel");
    b.setAttribute("aria-pressed",String(activeKey===key));
    b.addEventListener("click",()=>{
      if(activeKey===key){b.focus();return;}
      clearTimeout(obsHubState.debounceTimer);
      obsHubState.debounceTimer=null;
      const q=qInput.value.trim();
      obsHubState.tabQueries[activeKey]=q;
      obsHubState.pages??={};
      obsHubState.pages[activeKey]={page:q===obsHubState.q?obsHubState.page:1,scope:observationScope()};
      obsHubState.tab="ap";
      obsHubState.apSubView=b.dataset.apSubview;
      if(key!=="ap"&&apOnlyQuick.includes(obsHubState.quickRadio))obsHubState.quickRadio="";
      saveViewPreference({view:"observations",tab:key});
      obsHubState.q=obsHubState.tabQueries[key]||"";
      const prior=obsHubState.pages[key];
      obsHubState.page=prior?.scope===observationScope()?prior.page:1;
      clearDetail();
      renderObservationsHub(parent);
      $("ap-mode-"+key)?.focus({preventScroll:true});
    });
    (key==="ap"?modeBar:compareButtons).append(b);
  }
  modeBar.append(compareMenu);
  if(isPhysicalList){
    const time=el("button","시간대별 조회");
    time.type="button";time.id="ap-time-search";
    time.setAttribute("aria-controls","ap-review-tools");
    time.setAttribute("aria-expanded","false");
    time.onclick=()=>{
      if(time.getAttribute("aria-expanded")==="true"){closeApRecords();return;}
      openManualInvestigation({kind:"wlc",id:boardFilters.controller||"",reportTime:true});
    };
    topTools.prepend(time);
    const records=el("button","기록 검색");
    records.id="ap-record-search";records.type="button";
    records.setAttribute("aria-controls","ap-review-tools");
    records.onclick=()=>{
      moreTools.open=false;
      Object.assign(incidentIndexState.current,{kind:"all",page:1,q:"",notes:false,focus:false,
        confirmedOnly:false,workflow:"all",exactCase:null,nocCohort:null});
      Object.assign(incidentsHubState,{tab:"current",toolsOpen:false,hangGroup:null,autoRun:false});
      navigate("incidents");
    };
    const rf=el("button","무선 품질 상세");rf.type="button";rf.id="ap-review-rf";
    rf.onclick=()=>{moreTools.open=false;openBoardKpi("suspected-ap");};
    moreBody.prepend(records,rf);
    // The list itself needs no duplicate "AP 목록" tab. Keep cross-AP
    // comparisons in tools, and the return action on explicit secondary links.
    modeBar.querySelector("#ap-mode-ap").hidden=true;
    moreBody.append(modeBar);
  }
  const interestMenu=el("details");
  interestMenu.id="ap-interest-menu";
  const interestActions=el("div",null,"panel-tools");
  interestActions.id="ap-interest-actions";
  for(const [kind,label] of [["interest","관심 대상"],["pinned","내 관심 장비"]]){
    const open=el("button",label);open.type="button";
    open.onclick=()=>{if(!expired&&open.isConnected)navigate(kind);};
    interestActions.append(open);
  }
  interestMenu.append(el("summary","관심 대상 관리"),interestActions);
  moreBody.append(interestMenu);
  interestMenu.addEventListener("toggle",()=>{
    if(interestMenu.open&&interestMenu.isConnected)void loadOperatorPins(true);
  });

  const filterForm=el("form",null,"obs-hub-filters");
  filterForm.hidden=activeKey==="rf-cluster";
  const qWrap=el("label",isPhysicalList?"AP 찾기":"검색");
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
    wlc:"WLC ID · 호스트네임",ap:"AP 이름·MAC, SSID·BSSID, 임시 단말 ID",
    radios:desktopHost?"AP명 · 설치 위치 · WLC · 대역":"AP명 · WLC · 대역 · 채널 · Radio ID",ssids:"SSID · BSSID · AP명 · WLC",
    client:"임시 ID · AP · WLC"
  }[activeKey];
  qWrap.append(qInput);
  const scopeNote=el("small",null,"obs-note");
  scopeNote.id="obs-scope-note";scopeNote.setAttribute("role","status");scopeNote.hidden=true;
  function showPrimaryScope(scope){
    const issues=Object.entries(scope.unconfirmed_reasons||{});
    const reasons=issues.map(([k,n])=>scopeIssue(k)+(issues.length===1&&n===scope.unconfirmed_count?"":" "+n+"대"));
    scopeNote.hidden=!scope.unconfirmed_count&&!scope.problem&&!scope.management_area;
    scopeNote.textContent=scope.problem?scopeIssue(scope.problem):scope.management_area?
      "MM 관리 영역은 마지막 확인 소속입니다. 과거 사건 소속 이력이 없으면 표시하지 않습니다.":
      scopeNote.hidden?"":"소속 미확인 "+scope.unconfirmed_count+"대"+(reasons.length?" ("+reasons.join(" · ")+")":"");
    syncWlcOptions(scope.choices);
    updateScopeBar();
  }
  filterForm.append(qWrap);
  filterForm.append(scopeNote);
  if(activeKey==="wlc"){
    const exceptions=el("button","이상 항목만 보기");
    exceptions.id="obs-wlc-exceptions";
    exceptions.type="button";exceptions.setAttribute("aria-pressed",String(wlcExceptionsOnly));
    exceptions.title="수집·인증·저장·게시 또는 CPU 보호 신호만 표시 · 실제 장애 판정 아님";
    exceptions.onclick=()=>{
      wlcExceptionsOnly=!wlcExceptionsOnly;
      exceptions.setAttribute("aria-pressed",String(wlcExceptionsOnly));
      if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
      readHubControls();
      loadObsTab();
    };
    filterForm.append(exceptions);
  }
  const details = ["radios","ap"].includes(activeKey) ? el("details",null,"obs-radio-filter-details") : null;
  const detailedControls=details?el("div",null,"obs-radio-filter-fields"):filterForm;
  if(details){
    details.id="obs-radio-filter-details";
    details.open=obsHubState.radioFilterDetails;
    details.addEventListener("toggle",()=>{if(details.isConnected)obsHubState.radioFilterDetails=details.open;});
    details.append(el("summary",isPhysicalList?"필터":"상세 필터"),detailedControls);
  }

  const clientSort=activeKey==="ap"?"total_clients":"clients";
  let bandSel=null,freshSel=null,riskSel=null,ssidSel=null,ssidStatus=null,groupSel=null,radioSort=null;
  if(obsHubState.tab!=="wlc"){
    const bandWrap=el("label","대역");
    bandSel=el("select");bandSel.id="obs-hub-band";
    for(const [val,lbl] of [["","전체"],["2.4GHz","2.4 GHz"],["5GHz","5 GHz"],["6GHz","6 GHz"],["unknown","미확인"]])bandSel.append(new Option(lbl,val));
    bandSel.value=obsHubState.band;
    bandWrap.append(bandSel);detailedControls.append(bandWrap);
  }
  if(details){
    const sortWrap=el("label","정렬");
    radioSort=el("select");radioSort.id="obs-hub-radio-sort";
    for(const [val,lbl] of [["severity","이상 상태 우선"],["utilization","사용률 높은 순"],["interference","간섭률 높은 순"],
      ["clients",activeKey==="ap"?"Radio 최대 단말 많은 순":"동시 단말 많은 순"],["name","AP 이름순"],
      ["utilization_asc","사용률 낮은 순"],["interference_asc","간섭률 낮은 순"],
      ["clients_asc",activeKey==="ap"?"Radio 최대 단말 적은 순":"동시 단말 적은 순"]]){
      radioSort.append(new Option(lbl,val));
    }
    if(activeKey==="ap")radioSort.append(new Option("AP 연결 단말 많은 순","total_clients"),
      new Option("AP 연결 단말 적은 순","total_clients_asc"),new Option("최근 RF 상태·단말수 변경순","recent_change"));
    radioSort.value=Array.from(radioSort.options).some(o=>o.value===obsHubState.radioSort)?obsHubState.radioSort:"severity";
    sortWrap.append(radioSort);filterForm.append(sortWrap);
    if(activeKey==="radios"&&!boardFilters.rf_group){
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
  let pageOrder="", orderSource="", pageRfBasis="";
  const reorder=details?el("button","순서 다시 정렬"):null;
  if(reorder){
    reorder.type="button";
    reorder.id="obs-reorder";
    reorder.disabled=true;
    reorder.onclick=()=>{pageOrder="";loadObsTab();};
    moreBody.append(reorder);
  }
  let sizeLabel=null;
  if(activeKey==="ap"){
    sizeLabel=el("label","AP 표시 개수 ");
    const select=el("select");
    select.id="obs-ap-page-size";
    for(const size of [25,50,100,200])select.append(new Option(size+"개",String(size)));
    select.value=String(uiViewPrefs.apPageSize||25);
    select.onchange=async()=>{
      const apPageSize=Number(select.value);
      // An explicit page-size action commits the current query draft just
      // like other filter controls. Do not let a pending input debounce
      // silently ignore the user's selection or leave the old page visible.
      if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
      readHubControls();
      obsHubState.page=1;
      void loadObsTab();
      await saveDisplay("apPageSize",apPageSize);
    };
    sizeLabel.append(select);
  }
  const applyBtn=el("button","조회");applyBtn.type="submit";
  const clearBtn=el("button","모든 필터 해제");clearBtn.type="button";clearBtn.id="obs-hub-reset";
  const expandedReadings=new Set();
  const searchNotice=el("div",null,"ap-search-notice");
  searchNotice.id="ap-search-notice";searchNotice.hidden=true;
  searchNotice.setAttribute("role","status");
  const searching=()=>isPhysicalList&&Boolean(obsHubState.q);
  function updateSearchNotice(data){
    if(!isPhysicalList)return;
    searchNotice.hidden=!searching();
    if(searchNotice.hidden)return;
    const missing=[];
    if(data?.search_coverage?.bss===false)missing.push("SSID·BSSID 자료 없음");
    if(data?.search_coverage?.clients===false)missing.push("단말 상세 미수집");
    const scope=obsHubState.controller||$("global-cluster-scope")?.selectedOptions[0]?.textContent||"전체 WLC";
    searchNotice.textContent=[scope+" · 전체 AP에서 검색 중",
      "검색 중에는 상태·대역·채널 등 목록 필터를 잠시 해제합니다. 검색어를 지우면 이전 목록으로 돌아갑니다.",...missing].join(" · ");
  }
  function readHubControls(){
    if(!isPhysicalList&&obsHubState.q!==qInput.value.trim()){obsHubState.areaChipId="";obsHubState.apModelId="";}
    pageOrder="";  // A new operator query starts a new ranked page.
    obsHubState.q=qInput.value.trim();
    obsHubState.tabQueries[activeKey]=obsHubState.q;
    if(bandSel&&obsHubState.band!==bandSel.value){
      obsHubState.areaId="";obsHubState.areaPicked=false;obsHubState.areaChipId="";obsHubState.apModelId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
    }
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
    obsHubState.q="";obsHubState.tabQueries[activeKey]="";obsHubState.searchReturnPage=null;
    if(bandSel)obsHubState.band="";
    if(radioSort)obsHubState.radioSort=uiViewPrefs.sort||"severity";
    if(groupSel){obsHubState.rfGroup="";obsHubState.rfGroupLabel="";}
    if(freshSel)obsHubState.freshness="";
    if(riskSel)obsHubState.risk_status="";
    if(activeKey==="wlc")wlcExceptionsOnly=false;
    if(details)obsHubState.quickRadio="";
    if(isPhysicalList&&obsHubState.reviewMode==="confirmed")obsHubState.reviewMode="review";
    obsHubState.pinsOnly=false;
    obsHubState.areaId="";obsHubState.areaPicked=false;obsHubState.areaChipId="";obsHubState.apModelId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
    if(ssidSel){obsHubState.ssidKind="all";obsHubState.ssidValue="";}
    obsHubState.page=1;
    renderObservationsHub(parent);
    $("obs-hub-query")?.focus({preventScroll:true});
  });
  const quickBar=details?el("div",null,"obs-radio-quick"):null;
  const bandsBar=details?el("div",null,"obs-radio-bands"):null;
  const countBar=details?el("div",null,"obs-radio-count"):null;
  let areaTools=null, inventoryDownAvailable=false;
  let statusCards=null, allCount=null;
  let suspectCount=null,incidentCount=null,normalCount=null,unknownCount=null;
  const coverageNote=el("span",null,"hang-observation-coverage");
  const scopeWarning=el("span");
  scopeWarning.id="ap-count-scope";
  function syncReviewControls(){
    // A quick filter or a pin search queries all matching APs.
    const selected=obsHubState.quickRadio==="long_down"?"":
      obsHubState.quickRadio||obsHubState.pinsOnly?"all":obsHubState.reviewMode;
    for(const choice of hub.querySelectorAll("[data-ap-review-mode]")){
      const mode=choice.dataset.apReviewMode;
      choice.setAttribute("aria-pressed",String(selected===mode||mode==="review"&&selected==="confirmed"));
    }
  }
  function resetReviewCounts(){
    scopeNote.hidden=true;
    for(const count of [allCount,suspectCount,incidentCount,normalCount,unknownCount])count.textContent="대수 미확인";
    scopeWarning.textContent=coverageNote.textContent="";
  }
  function qualityCount(card,id,label){
    card.setAttribute("aria-label",label);
    const count=el("span","대수 미확인","obs-note");
    count.id=id;count.dataset.qualityCount="";
    card.setAttribute("aria-describedby",id+" "+scopeWarning.id);
    card.append(count);
    return count;
  }
  if(activeKey==="ap"&&down){
    statusCards=el("div",null,"ap-status-actions");
    statusCards.setAttribute("role","group");
    statusCards.setAttribute("aria-label","AP 상태별 조회");
    function reviewCard(label,mode,id){
      const card=el("button",mode==="confirmed"?label+"만":label);card.type="button";
      card.dataset.apReviewMode=mode;
      const count=qualityCount(card,id,label);
      card.onclick=()=>{
        if(expired||!card.isConnected)return;
        const next=mode==="confirmed"&&card.getAttribute("aria-pressed")==="true"?"review":mode;
        clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;
        if(obsHubState.reviewMode!==next||obsHubState.pinsOnly||obsHubState.quickRadio){
          // A different review cohort is an explicit scope change, not a
          // background refresh of the same list. Never leave the previous
          // cohort's rows actionable under the new selected card.
          body.replaceChildren(el("p","선택한 상태의 AP를 불러오는 중…","operator-initial-wait"));
          statusLine.textContent="선택한 상태의 AP 조회 중";
          previousRows=null;retainedObservationFrame=null;
        }
        const withinReview=["review","confirmed"].includes(obsHubState.reviewMode)&&
          ["review","confirmed"].includes(next)&&!obsHubState.pinsOnly&&!obsHubState.quickRadio;
        obsHubState.reviewMode=next;obsHubState.pinsOnly=false;obsHubState.quickRadio="";
        syncReviewControls();
        obsHubState.page=1;
        if(!withinReview)freshSel.value=riskSel.value="";
        readHubControls();loadObsTab();
      };
      return [card,count];
    }
    const [suspectCard,sCount]=reviewCard("확인 필요 AP","review","quality-suspect-count");
    suspectCount=sCount;
    const [normalCard,nCount]=reviewCard("정상 AP","normal","quality-normal-count");
    normalCount=nCount;
    const [unknownCard,uCount]=reviewCard("판단 불가 AP","unknown","quality-unknown-count");
    unknownCount=uCount;
    const [fullCard,aCount]=reviewCard("전체 AP","all","quality-all-count");
    allCount=aCount;
    // Confirmed impact is a subset of the review list, not another AP status.
    const [incidentsCard,iCount]=reviewCard("서비스 영향 확인 AP","confirmed","quality-confirmed-count");
    incidentCount=iCount;
    incidentsCard.title="확인 필요 AP 중 서비스 영향이 확인된 AP만 표시합니다. 다시 누르면 해제됩니다.";
    incidentsCard.setAttribute("aria-description",incidentsCard.title);
    detailedControls.append(incidentsCard);
    statusCards.append(suspectCard,normalCard,unknownCard,fullCard);
  }
  if(details){
    detailedControls.append(clearBtn);
    if(activeKey==="ap"){
      detailedControls.prepend(quickBar,bandsBar);
      filterForm.append(applyBtn,details);
    }else filterForm.append(applyBtn,quickBar,bandsBar,details);
    for(const [mode,label] of [["","전체"],["attention","주의/위험만"],["high_utilization","사용률 75%↑"],...(activeKey==="ap"?[["long_down","Down AP 전체"],["intermittent","24시간 연결·끊김 전환 2회 이상"],["factory_name","기본 이름 AP"]]:[]),["clients",activeKey==="ap"?"AP 연결 단말 많은 순":"단말 많은 순"]]){
      const btn=el("button",label);
      btn.type="button";btn.dataset.radioQuick=mode;
      if(activeKey==="ap"&&mode==="attention")btn.title="이상 항목만 보기 · 최근 RF 주의/위험 참고 · 실제 장애 판정 아님";
      btn.onclick=()=>{
        if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
        if(mode==="clients")radioSort.value=radioSort.value===clientSort?"severity":clientSort;
        else{
          if(obsHubState.quickRadio!==mode)obsHubState.areaChipId="";
          obsHubState.quickRadio=mode;
          if(mode==="long_down"){
            obsHubState.pinsOnly=false;
            bandSel.value="";freshSel.value="";riskSel.value="";
            obsHubState.areaId="";obsHubState.areaPicked=false;obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
          }
        }
        readHubControls();
        if(mode==="clients")saveViewPreference({sort:obsHubState.radioSort});
        loadObsTab();
      };
      quickBar.append(btn);
    }
  } else filterForm.append(applyBtn,clearBtn);
  function updateQuickControls(){
    if(!details)return;
    // The status card describes the selected review cohort, not absence
    // of secondary filters. Keep it consistent while responses are pending.
    if(statusCards){
      statusCards.hidden=searching();
      if(isPhysicalList){
        details.hidden=searching();
        const pins=filterForm.querySelector("#ap-pins-only");
        if(pins)pins.hidden=searching();
      }
      syncReviewControls();
    }
    const inventoryMode=!searching()&&obsHubState.quickRadio==="long_down";
    for(const selector of [bandSel,freshSel,riskSel,radioSort])if(selector)selector.disabled=inventoryMode;
    bandsBar.hidden=inventoryMode;
    if(areaTools)areaTools.hidden=inventoryMode;
    for(const b of quickBar.children){
      const key=b.dataset.radioQuick;
      b.hidden=(key==="long_down"&&!inventoryDownAvailable)||(inventoryMode&&key==="clients");
      b.setAttribute("aria-pressed",String(key==="clients"?radioSort.value===clientSort:key===obsHubState.quickRadio));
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
    if(allCount){
      const rs=data.review_summary;
      scopeWarning.textContent=rs&&!rs.complete?"일부 자료 부족 · 확인된 AP만 집계":"";
      const hang=data.hang_observation;
      const limited=hang?.state==="limited"&&Number.isSafeInteger(hang.observed_on_page)&&
        Number.isSafeInteger(hang.rows_on_page)&&hang.rows_on_page>0;
      coverageNote.textContent=limited?
        "통신 정지 판별 가능 "+hang.observed_on_page+"/"+hang.rows_on_page+"대 (이 페이지)":
        hangPanel.coverageNotice?.(hang)?.textContent||"";
      for(const [node,k] of [[allCount,"all"],[suspectCount,"review"],
                             [incidentCount,"confirmed"],[normalCount,"normal"],[unknownCount,"unknown"]]){
        const n=rs?.[k];
        node.textContent=Number.isInteger(n)?n+"대":"대수 미확인";
      }
      syncReviewControls();
    }
    if(!countBar)return;
    if(!summary){countBar.replaceChildren();delete countBar.dataset.updating;return;}
    const matched=data.areas?.matched_total??summary.matched, current=(data.rows||[]).length;
    delete countBar.dataset.updating;
    if(isPhysicalList){
      // RF counts exclude connection-only APs. Report the actual membership of this list.
      const title=searching()?"검색 결과":obsHubState.pinsOnly||obsHubState.quickRadio?"조건 일치":
        ({review:"확인 필요 AP",normal:"정상 AP",unknown:"판단 불가 AP",all:"전체 AP",
          confirmed:"서비스 영향 확인 AP"})[obsHubState.reviewMode]||"조건 일치";
      const total=data.total;
      countBar.replaceChildren(el("strong",(data.areas?"선택 구역 · ":"")+title+" "+unified.measure(total,"대")+
        (total>current?" · 이 페이지 "+unified.measure(current,"대"):"")));
      return;
    }
    const units="개", title="저장된 Radio";
    const labels=[obsHubState.q?"검색어 적용":"",obsHubState.controller?"WLC 선택":"",obsHubState.band,
      obsHubState.rfGroup?"클러스터 선택":"",obsHubState.freshness?"관측 상태":"",obsHubState.risk_status?"정책 상태":"",
      ({attention:"주의/위험만",high_utilization:"사용률 75%↑"})[obsHubState.quickRadio],obsHubState.radioSort===clientSort?"단말 많은 순":""].filter(Boolean);
    countBar.replaceChildren(el("span",title+" "+unified.measure(summary.inventory,units)+" · 조건 일치 "+
      unified.measure(matched,units)+" · 이 페이지 "+unified.measure(current,units)+" · 위험 기준 도달 "+
      unified.measure(summary.danger,"건")+" / 주의 기준 도달 "+unified.measure(summary.watch,"건")));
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
    if(isPhysicalList&&!obsHubState.q&&qInput.value.trim()){
      obsHubState.searchReturnPage={page:obsHubState.page,scope:observationScope()};
    }
    // Keep the draft before a header scope change can rebuild this form.
    // Only the request is debounced, and the previous reply is already stale.
    if(!isPhysicalList&&obsHubState.q!==qInput.value.trim()){obsHubState.areaChipId="";obsHubState.apModelId="";}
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
  for(const sel of [bandSel,groupSel,radioSort,freshSel,riskSel,ssidSel].filter(Boolean)){
    sel.addEventListener("change",()=>{
      if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
      readHubControls();
      if(sel===radioSort)saveViewPreference({sort:obsHubState.radioSort});
      loadObsTab(true,false,sel===radioSort&&activeKey==="ap");
    });
  }

  if(activeKey==="ap"){
    areaTools=el("label","보기 방식","operator-ap-area-tools");
    const modeSelect=el("select");
    modeSelect.id="ap-display-mode";
    modeSelect.append(new Option("목록 보기","list"),new Option("구역별 묶기","area"));
    modeSelect.value=obsHubState.areaGrouped?"area":"list";
    modeSelect.onchange=()=>{
      if(expired||!hub.isConnected)return;
      const grouped=modeSelect.value==="area";
      if(Boolean(obsHubState.areaGrouped)===grouped)return;
      readHubControls();
      obsHubState.areaGrouped=grouped;obsHubState.areaId="";obsHubState.areaPicked=false;
      obsHubState.areaChipId="";obsHubState.apModelId="";obsHubState.areaChannel=null;obsHubState.areaCollapsed=false;
      saveViewPreference({areaGrouped:grouped});
      loadObsTab();
    };
    areaTools.append(modeSelect);
    filterForm.prepend(areaTools);
    const only=el("button","관심 AP");
    only.id="ap-pins-only";only.type="button";
    only.setAttribute("aria-pressed",String(Boolean(obsHubState.pinsOnly)));
    only.title="이 계정에 고정한 AP 중 현재 범위의 관측만 표시합니다. 지난 자료는 관심 대상 관리에서 확인하세요.";
    only.onclick=()=>{
      if(expired||!only.isConnected)return;
      clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;
      obsHubState.quickRadio="";
      obsHubState.pinsOnly=true;
      freshSel.value="";riskSel.value="";
      readHubControls();
      loadObsTab();
    };
    const mainTools=el("div",null,"ap-primary-toolbar");
    mainTools.setAttribute("role","group");
    mainTools.setAttribute("aria-label","AP 목록 도구줄");
    mainTools.append(qWrap,only,details,moreTools);
    // Keep the ordinary submit control in the same form so Enter still
    // runs the current filters; the named actions keep their DOM order.
    filterForm.prepend(mainTools);

  }

  const appliedFilters=el("div",null,"obs-applied-filters");
  appliedFilters.hidden=true;
  appliedFilters.setAttribute("role","group");
  appliedFilters.setAttribute("aria-label","적용 중인 필터");
  function updateAppliedFilters(params,data){
    const state=obsHubState, filters=[];
    const pinsFilter=hub.querySelector("#ap-pins-only");
    if(pinsFilter)pinsFilter.setAttribute("aria-pressed",String(Boolean(state.pinsOnly)));
    const optionLabel=select=>select?.selectedOptions[0]?.textContent;
    const add=(key,name,value,clear)=>{
      if(value==null||value==="")return;
      filters.push({key,label:name+": "+value,clear});
    };
    const clearChannel=()=>{state.areaChannel=null;state.areaChannelAt=null;};
    const clearArea=()=>{state.areaId="";state.areaPicked=false;state.areaCollapsed=false;clearChannel();};
    add("q","검색",params.get("q"),()=>{qInput.value="";state.q="";state.tabQueries[activeKey]="";});
    if(params.get("review")==="confirmed")add("confirmed","확인 필요","서비스 영향 확인",()=>{state.reviewMode="review";});
    if(params.has("pins_only"))add("pins_only","상태","관심 AP",()=>{state.pinsOnly=false;});
    add("controller","WLC",params.get("controller"),()=>{syncControllerScope("");syncPrivateWlcBookmark("");});
    if(params.has("band"))add("band","대역",optionLabel(bandSel),()=>{
      state.band=bandSel.value="";clearChannel();
    });
    if(params.has("freshness"))add("freshness","관측 상태",optionLabel(freshSel),()=>{state.freshness=freshSel.value="";});
    if(params.has("risk_status"))add("risk_status","정책 상태",optionLabel(riskSel),()=>{state.risk_status=riskSel.value="";});
    if(params.has("quick"))add("quick","빠른 필터",
      [...quickBar.children].find(b=>b.dataset.radioQuick===params.get("quick"))?.textContent,
      ()=>{state.quickRadio="";state.areaChipId="";});
    if(params.has("exceptions"))add("exceptions","WLC 상태","이상 항목만",()=>{
      wlcExceptionsOnly=false;hub.querySelector("#obs-wlc-exceptions")?.setAttribute("aria-pressed","false");
    });
    // Only a local Radio filter has a corresponding clear control here.
    // A selected cluster remains in the scope bar across AP searches.
    if(groupSel&&params.has("rf_group"))add("rf_group","RF 클러스터",optionLabel(groupSel)||"선택 그룹",()=>{
      state.rfGroup=groupSel.value="";state.rfGroupLabel="";
    });
    if(params.has("ssid_kind"))add("ssid","SSID",formatExactSsid(params.get("ssid")||""),()=>{
      ssidSel.value="all:";state.ssidKind="all";state.ssidValue="";
    });
    // Only a response to this exact scope may attach labels to its opaque identifiers.
    const labels=updateAppliedFilters.labels??=new Map();
    function lookup(items,key,name){
      const id=params.get(key), old=labels.get(key);
      const known=items?.find(item=>item.id===id)?.label;
      if(known)labels.set(key,{id,value:known});
      return known||(old?.id===id?old.value:name);
    }
    if(params.has("chip"))add("chip","구역",lookup(data?.area_chips?.items,"chip","선택 구역"),()=>{state.areaChipId="";});
    if(params.has("model"))add("model","모델",lookup(data?.model_chips?.items,"model","선택 모델"),()=>{state.apModelId="";});
    if(params.has("area")&&state.areaPicked&&state.areaId===params.get("area"))
      add("area","구역",lookup(data?.areas?.groups,"area","선택 구역"),clearArea);
    if(params.has("channel"))add("channel","동일 채널",params.get("channel"),clearChannel);
    if(details&&activeKey==="ap"){
      const count=filters.filter(({key})=>key!=="q"&&key!=="controller").length;
      details.firstElementChild.textContent=(isPhysicalList?"필터":"상세 필터")+(count?" ("+count+")":"");
    }
    const signature=JSON.stringify(filters.map(({key,label})=>[key,label]));
    if(appliedFilters.dataset.signature===signature)return filters;
    appliedFilters.dataset.signature=signature;
    const focus=appliedFilters.contains(document.activeElement)?document.activeElement.dataset.filterKey:null;
    const buttons=filters.map(({key,label,clear})=>{
      const b=el("button",label+" ×","obs-applied-filter");
      b.type="button";b.dataset.filterKey=key;
      b.setAttribute("aria-label",label+" 해제");
      b.onclick=()=>{
        if(!b.isConnected)return;
        clearTimeout(state.debounceTimer);state.debounceTimer=null;
        clear();state.page=1;
        loadObsTab();
        (appliedFilters.querySelector("[data-filter-key]")||qInput).focus({preventScroll:true});
      };
      return b;
    });
    const reset=el("button","모두 초기화");
    reset.type="button";reset.dataset.filterKey="reset";reset.onclick=()=>clearBtn.click();
    if(params.has("controller"))reset.title="선택한 WLC와 조회 범위는 유지합니다.";
    appliedFilters.hidden=!buttons.length;
    appliedFilters.replaceChildren(...(buttons.length?[el("span","적용 중","obs-note"),...buttons,reset]:[]));
    if(focus)([...buttons,reset].find(button=>button.dataset.filterKey===focus&&button.isConnected)||qInput)
      .focus({preventScroll:true});
    return filters;
  }

  const quickPreview=el("div",null,"obs-quick-preview");
  quickPreview.id="obs-quick-preview";
  quickPreview.setAttribute("role","tooltip");
  quickPreview.hidden=true;
  let preview=null,leavePreviewTimer=null;
  function closeQuickPreview(){
    clearTimeout(leavePreviewTimer);
    if(!preview)return;
    preview.anchor.removeAttribute("aria-describedby");
    preview.touch.setAttribute("aria-expanded","false");
    preview.cleanup.abort();
    preview=null;quickPreview.hidden=true;quickPreview.replaceChildren();
  }
  function previewText(value, fallback="미등록"){
    return typeof value==="string"&&value.trim()?value.trim().slice(0,240):fallback;
  }
  function previewCurrent(data,at,seconds=120){
    const now=Date.now()/1000;
    return !expired&&data.available===true&&data.paused===false&&
      Number.isFinite(at)&&at>0&&at<=data.published_at&&data.published_at<=now&&now-at<seconds;
  }
  function previewCount(value){
    return Number.isSafeInteger(value)&&value>=0?unified.measure(value,"대"):"미측정";
  }
  function attachQuickPreview(host,anchor,name,fields){
    anchor.dataset.quickPreview="true";
    const touch=el("button","ⓘ","obs-preview-touch");
    touch.type="button";
    touch.setAttribute("aria-label",name+" 빠른 미리보기");
    touch.setAttribute("aria-controls",quickPreview.id);
    touch.setAttribute("aria-expanded","false");
    host.append(touch);
    function show(trigger){
      if(expired||!host.isConnected||!$("detail")?.hidden||
         document.body.dataset.sessionPending)return;
      clearTimeout(leavePreviewTimer);
      if(preview?.anchor===anchor)return;
      closeQuickPreview();
      const content=fields(), details=el("dl");
      details.append(...content.flatMap(([label,value])=>[el("dt",label),el("dd",value)]));
      quickPreview.replaceChildren(el("strong",name),details);
      quickPreview.style.left="0px";quickPreview.style.top="0px";quickPreview.hidden=false;
      function position(){
        const box=trigger.getBoundingClientRect(), size=quickPreview.getBoundingClientRect();
        const left=Math.max(8,Math.min(box.left,document.documentElement.clientWidth-size.width-8));
        const top=box.bottom+size.height+8<window.innerHeight?box.bottom:
          Math.max(8,box.top-size.height);
        quickPreview.style.left=left+"px";quickPreview.style.top=top+"px";
      }
      position();
      anchor.setAttribute("aria-describedby",quickPreview.id);
      touch.setAttribute("aria-expanded","true");
      const cleanup=new AbortController(), signal=cleanup.signal;
      preview={anchor,touch,cleanup};
      document.addEventListener("pointerdown",ev=>{
        if(!host.contains(ev.target)&&!quickPreview.contains(ev.target))closeQuickPreview();
      },{capture:true,signal});
      document.addEventListener("keydown",ev=>{
        if(ev.key==="Escape"){ev.preventDefault();ev.stopPropagation();closeQuickPreview();}
      },{capture:true,signal});
      let pendingFrame=null;
      const track=()=>{
        if(pendingFrame!=null)return;
        pendingFrame=requestAnimationFrame(()=>{
          pendingFrame=null;
          const rect=trigger.getBoundingClientRect();
          if(rect.bottom<=0||rect.top>=window.innerHeight||!trigger.isConnected)closeQuickPreview();else position();
        });
      };
      window.addEventListener("resize",track,{signal});
      document.addEventListener("scroll",ev=>{if(ev.target!==quickPreview)track();},{capture:true,passive:true,signal});
      signal.addEventListener("abort",()=>{if(pendingFrame!=null)cancelAnimationFrame(pendingFrame);},{once:true});
      document.addEventListener("visibilitychange",()=>{if(document.hidden)closeQuickPreview();},{signal});
      const detach=new MutationObserver(()=>{if(!hub.isConnected)closeQuickPreview();});
      detach.observe(parent,{childList:true});
      signal.addEventListener("abort",()=>detach.disconnect(),{once:true});
      // Do not keep measurements visible after their verified sample boundary.
      if(Number.isFinite(content.maxAgeMs)){
        const timeout=setTimeout(closeQuickPreview,Math.max(1,Math.min(content.maxAgeMs,2147483647)));
        signal.addEventListener("abort",()=>clearTimeout(timeout),{once:true});
      }
    }
    const leave=()=>{
      if(preview?.anchor!==anchor)return;
      clearTimeout(leavePreviewTimer);
      leavePreviewTimer=setTimeout(()=>{
        if(preview?.anchor===anchor&&!quickPreview.matches(":hover")&&!host.contains(document.activeElement))
          closeQuickPreview();
      },140);
    };
    anchor.addEventListener("pointerenter",ev=>{if(ev.pointerType!=="touch")show(anchor);});
    anchor.addEventListener("pointerleave",leave);
    anchor.addEventListener("focus",()=>show(anchor));
    host.addEventListener("focusout",ev=>{if(!host.contains(ev.relatedTarget))leave();});
    anchor.addEventListener("click",closeQuickPreview,{capture:true});
    touch.addEventListener("click",()=>{
      if(preview?.anchor===anchor)closeQuickPreview();else show(touch);
    });
  }
  quickPreview.addEventListener("pointerenter",()=>clearTimeout(leavePreviewTimer));
  quickPreview.addEventListener("pointerleave",()=>{
    if(preview&&!preview.anchor.parentElement?.contains(document.activeElement))closeQuickPreview();
  });

  const emptyResult=el("div",null,"obs-empty-result");
  emptyResult.id="obs-empty-result";
  emptyResult.hidden=true;
  const emptyText=el("p");
  emptyText.setAttribute("role","status");
  emptyResult.append(emptyText);
  function updateEmptyResult(data,total,filters){
    let text="", action=null;
    if(data&&total===0&&data.scope!=="service_redacted"){
      const local=filters.filter(f=>f.key!=="controller");
      const wlc=filters.find(f=>f.key==="controller");
      const label=({wlc:"WLC",ap:"확인된 물리 AP",radios:"Radio",ssids:"BSSID",client:"검증된 단말 상세"})[activeKey];
      const down=data.scope==="explicit_inventory_down_only";
      const client=data.attested_detail;
      if(data.paused===true){
        text="수집 일시 정지 · 최신 관측 결과를 확인할 수 없습니다.";
        if(isPhysicalList&&!local.length&&obsHubState.reviewMode==="review"&&data.review_summary?.unknown>0)
          action={label:"판단 불가 AP 보기",clear:()=>{obsHubState.reviewMode="unknown";}};
      }
      else if(activeKey==="client"&&client?.enabled===false)text="단말 상세 수집이 꺼져 있습니다. 연결 단말 0대를 뜻하지 않습니다.";
      else if(activeKey==="wlc"&&data.registered_total===0)text="현재 조회 범위에 등록된 WLC가 없습니다.";
      else if(down)text=data.down_inventory?"현재 조건에서 표시할 Down 보고가 없습니다.":"현재 Down 인벤토리를 확인할 수 없습니다.";
      else if(!down&&(data.available!==true||activeKey==="client"&&client?.available!==true)){
        if(activeKey==="ssids")text="조회할 수 있는 SSID·BSSID 수집 자료가 없습니다.";
        else if(data.published_at)text="갱신 지연 · 최신 관측 결과를 확인할 수 없습니다.";
        else text="게시된 관측 자료가 없습니다. 수집 상태를 먼저 확인하세요.";
      }else if(isPhysicalList&&!local.length&&["unknown","normal"].includes(obsHubState.reviewMode)&&data.review_summary){
        text=obsHubState.reviewMode==="normal"?"현재 정상으로 확인된 AP가 없습니다.":"현재 판단 불가로 분류된 AP가 없습니다.";
        action={label:"전체 AP 보기",clear:()=>{obsHubState.reviewMode="all";}};
      }else if(isPhysicalList&&local.every(f=>f.key==="confirmed")&&obsHubState.reviewMode==="confirmed"&&data.review_summary){
        text="조회한 범위에서 서비스 영향이 확인된 AP가 없습니다.";
        action={label:"확인 필요 AP 보기",clear:()=>{obsHubState.reviewMode="review";}};
      }else if(isPhysicalList&&!local.length&&obsHubState.reviewMode==="review"&&data.review_summary){
        const summary=data.review_summary;
        text=summary.complete&&summary.all>0&&!summary.unknown?
          "확인이 필요한 AP가 없습니다. 선택 범위의 AP "+summary.all+"대를 확인했습니다.":
          "확인 필요 목록이 비어 있습니다. 미수집 장비와 관측 범위를 확인하세요.";
        if(summary.unknown>0){
          text="확인 필요 AP는 없습니다. 판단 불가 AP "+summary.unknown+"대의 수집 상태를 확인하세요.";
          action={label:"판단 불가 AP 보기",clear:()=>{obsHubState.reviewMode="unknown";}};
        }else action={label:"전체 AP 보기",clear:()=>{obsHubState.reviewMode="all";}};
      }else if(local.length){
        text="현재 조건에 일치하는 관측 항목이 없습니다. 적용 중: "+local.map(f=>f.label).join(" · ")+".";
        if(wlc)text+=" 선택한 "+wlc.label+" 범위는 유지합니다.";
        action={label:searching()?"검색어 지우고 이전 목록 보기":"필터 풀고 다시 보기",clear:()=>local.forEach(f=>f.clear())};
      }else if(wlc){
        text="선택한 "+wlc.label+" 범위에 표시할 "+label+" 항목이 없습니다.";
        action={label:"전체 WLC에서 다시 보기",clear:wlc.clear};
      }else text="현재 확인된 관측 자료에 표시할 "+label+" 항목이 없습니다.";
    }
    const button=emptyResult.querySelector("button");
    const restoreFocus=button===document.activeElement;
    emptyResult.hidden=!text;
    if(emptyText.textContent!==text)emptyText.textContent=text;
    if(!action){
      if(restoreFocus)qInput.focus({preventScroll:true});
      button?.remove();
      return;
    }
    const control=button||el("button");
    control.type="button";
    if(control.textContent!==action.label)control.textContent=action.label;
    control.onclick=()=>{
      if(!control.isConnected||emptyResult.hidden)return;
      clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;
      action.clear();obsHubState.page=1;
      qInput.focus({preventScroll:true});
      loadObsTab();
    };
    if(!button)emptyResult.append(control);
  }

  const body=el("div",null,"obs-hub-body");
  let stopApRadioLayout=()=>{};
  let metadataFiltersOpen=false;
  body.append(el("p","관측 자료를 불러오는 중…","operator-initial-wait"));
  const panel=el("div");
  panel.id="obs-panel";
  panel.setAttribute("role","region");
  if(isClientView||isPhysicalList)panel.setAttribute("aria-label",pageTitle);
  else panel.setAttribute("aria-labelledby","ap-mode-"+activeKey);
  panel.append(filterForm,searchNotice,appliedFilters);
  if(isPhysicalList){
    const summary=el("div",null,"ap-result-summary");
    countBar.setAttribute("role","status");
    const coverage=el("div",null,"ap-result-coverage");
    coverage.append(scopeWarning,scopeNote,coverageNote);
    summary.append(countBar,statusLine,coverage);
    panel.append(summary);
  }else if(countBar)panel.append(countBar);
  panel.append(emptyResult,body);
  if(sizeLabel){
    const listOptions=el("div",null,"ap-list-options");
    listOptions.append(sizeLabel);panel.append(listOptions);
  }
  updateQuickControls();
  hub.append(top);
  if(statusCards)hub.append(statusCards);
  if(isPhysicalList){
    const toolsHost=el("div",null,"ap-review-tools");
    toolsHost.id="ap-review-tools";
    hub.append(toolsHost);
  }
  if(!isPhysicalList)hub.append(modeBar);
  const menuHost=isClientView?hub:moreBody;
  if(desktopHost)menuHost.append(clientFinder());
  if(!isPhysicalList)hub.append(statusLine);
  hub.append(sortStatus);
  const presets=operatorObservationPresets(activeKey,()=>renderObservationsHub(parent));
  if(presets)menuHost.append(presets);
  if(availability&&!isClientView&&activeKey==="ap"&&!primaryScopeSelected())menuHost.append(availability.observations(obsHubState.controller||boardFilters.controller||""));
  hub.append(panel,quickPreview);
  if(!isClientView){
    const wlcTools=el("details",null,"ui-collapsible-panel v15-ap-wlc-tools");
    wlcTools.id="ap-capacity-stability-tools";
    const wlcToolsBody=el("div");
    wlcTools.append(el("summary","AP 교체·증설 검토 및 주간 안정성 Top 10 (WLC 기준)"),wlcToolsBody);
    wlcTools.addEventListener("toggle",()=>{
      if(!wlcTools.open){wlcToolsBody.replaceChildren();return;}
      const targetWlc=primaryScopeSelected()&&!obsHubState.wlcOptions.includes(obsHubState.controller)
        ? "":obsHubState.controller||boardFilters.controller||obsHubState.wlcOptions[0]||"";
      if(!targetWlc){
        wlcToolsBody.replaceChildren(el("p","WLC 필터에서 대상 WLC를 선택하면 AP 교체·증설 검토 및 주간 안정성 순위를 조회합니다.","obs-note"));
        return;
      }
      const alive=()=>!expired&&view==="observations"&&wlcTools.isConnected&&wlcTools.open;
      wlcToolsBody.replaceChildren(
        operatorApCapacityPanel(targetWlc,alive),
        operatorApStabilityPanel(targetWlc,alive)
      );
    });
    hub.append(wlcTools);
  }
  parent.replaceChildren(hub);
  if(!isClientView){syncOperatorPins();void loadOperatorPins();}

  function syncWlcOptions(ids){
    const clean=Array.from(new Set((ids||[]).filter(Boolean)));
    if(clean.length&&!primaryScopeSelected()&&!obsHubState.rfGroup)syncGlobalWlcOptions(clean);
    obsHubState.wlcOptions=clean;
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
  let previousRows=null, flashTimer=null, retainedObservationFrame=null;
  function showChangedObservationRows(data,endpoint,scope,background){
    const ap=endpoint==="/api/observations/aps";
    if(!ap&&endpoint!=="/api/radios")return;
    clearTimeout(flashTimer);
    const rows=data.available&&!data.paused&&Array.isArray(data.rows)?data.rows.slice(0,50):[];
    const current={scope,at:data.published_at,rows:rows.flatMap(r=>{
      if(!unified.operatorApToken(r.id))return [];
      const op=r.operator_reading;
      const live=ap?(op?.fresh_rows>0&&op.fresh_rows===op.scope_rows):r.display_fresh===true;
      return live?[{id:r.id,at:r.observed_at,level:ap?op.level:r.observation_attention?.status,
        usage:ap?op.utilization:r.utilization}]:[];
    })};
    const changed=background&&!window.matchMedia("(prefers-reduced-motion: reduce)").matches?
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
    // A refreshed selection toolbar replaces its listeners. Match the following
    // scroll container by schema, independent of its previous sibling.
    if(schema)wrap.awqmRowKey="observation-wrap-"+schema;
    const columns=schema==="obs-ap"?[5,6,2]:schema==="obs-radios"?[4,5,7]:null;
    if(columns&&radioSort){
      const headings=Array.from(wrap.querySelectorAll("thead th"));
      for(const [i,metric] of ["utilization","interference",schema==="obs-ap"?"total_clients":"clients"].entries()){
        const label=headers[columns[i]], th=headings.find(heading=>heading.textContent===label);
        if(!th)continue;
        const ascending=metric+"_asc", value=radioSort.value;
        const direction=value===metric?"descending":value===ascending?"ascending":"";
        if(direction)th.setAttribute("aria-sort",direction);
        const btn=el("button",label,"observation-header-sort");
        btn.type="button";
        btn.dataset.focusKey="observation-sort-"+schema+"-"+metric;
        btn.dataset.sortDirection=direction;
        const next=direction==="descending"?"오름차순":direction==="ascending"?"심각도 기본":"내림차순";
        btn.setAttribute("aria-label",label+" · "+next+" 정렬");
        btn.title="다음: "+next+" 정렬";
        if(schema==="obs-ap")btn.title+=metric==="total_clients"?
          " · 단말 수는 전체 대역, RF는 표시 중인 대역. 합계가 확인되지 않은 AP는 뒤에 표시됩니다.":
          " · 표시 범위 내 Radio 최대값 기준";
        btn.onclick=()=>{
          radioSort.value=radioSort.value===metric?ascending:radioSort.value===ascending?"severity":metric;
          radioSort.dispatchEvent(new Event("change"));
        };
        th.replaceChildren(btn);
      }
    }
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

  async function loadObsTab(recoverPage=true,background=false,sorting=false){
    if(expired||!hub.isConnected||obsHubState.debounceTimer)return;
    if(isPhysicalList&&!searching()&&obsHubState.searchReturnPage){
      const saved=obsHubState.searchReturnPage;
      if(saved.scope===observationScope())obsHubState.page=saved.page;
      obsHubState.searchReturnPage=null;
    }
    if(!background)updateSearchNotice();
    // Keep the toolbar attached while a selection action is in flight.
    // User changes and session expiry still invalidate it.
    if(background&&body.querySelector('[data-ap-selection] dialog[open], [data-ap-selection][aria-busy="true"]'))return;
    const radioGroup=activeKey==="radios"?obsHubState.rfGroup||"":"";
    if(renderedRfGroup!==radioGroup){
      resetOperatorDisplay();
      renderedRfGroup=radioGroup;
    }
    if(!background)syncSafeBookmark();
    if(interestPath()!==operatorPinPath){
      syncOperatorPins();
      void loadOperatorPins();
    }
    clearTimeout(obsHubState.clientTimer);
    obsHubState.clientTimer=null;
    loadObsTab.closeQuickPreview?.();
    if(activeKey==="ap")syncLastViewedAp();
    const reqId=++obsHubState.serial;
    sortStatus.textContent=sorting?"정렬 중…":"";
    sortStatus.hidden=!sorting;
    const requestedDisplayEpoch=displayEpoch, requestedSession=sessionGeneration;
    const stillCurrent=()=>!expired&&view==="observations"&&hub.isConnected&&
      reqId===obsHubState.serial&&requestedSession===sessionGeneration&&requestedDisplayEpoch===displayEpoch;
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
      if(endpoint==="/api/observations/aps"&&obsHubState.quickRadio!=="long_down"){
        params.set("review",obsHubState.quickRadio||obsHubState.pinsOnly?"all":obsHubState.reviewMode);
      }
      if(details){
        params.set("sort",radioSort.value||"severity");
        if(obsHubState.quickRadio&&
          (!apOnlyQuick.includes(obsHubState.quickRadio)||endpoint==="/api/observations/aps"))params.set("quick",obsHubState.quickRadio);
        if(!searching()&&endpoint==="/api/observations/aps"&&obsHubState.quickRadio!=="long_down"&&obsHubState.pinsOnly){
          params.set("pins_only","1");
          if(operatorPinRows===null){
            const ok=await loadOperatorPins();
            if(!stillCurrent())return;
            if(!ok){body.replaceChildren(el("p","저장한 관심 AP를 확인할 수 없습니다."));return;}
          }
        }
        if(endpoint==="/api/observations/aps"&&obsHubState.quickRadio!=="long_down"&&operatorPinRows?.length)
          params.set("pins",operatorPinRows.map(row=>row.id).join(","));
        updateQuickControls();
        if(countBar && countBar.children.length) countBar.dataset.updating = "true";
      }
    }else if(obsHubState.tab==="client"){
      endpoint="/api/observations/clients";
    }else if(obsHubState.tab==="wlc"){
      if(wlcExceptionsOnly)params.set("exceptions","1");
      if(wlcListPins.size)params.set("pins",[...wlcListPins].join(","));
    }
    if(endpoint==="/api/observations/aps"&&obsHubState.areaGrouped&&obsHubState.quickRadio!=="long_down"){
      params.set("areas","1");
      if(obsHubState.areaId)params.set("area",obsHubState.areaId);
      if(obsHubState.areaChannel!=null&&obsHubState.areaId&&obsHubState.controller&&obsHubState.band){
        params.set("channel",obsHubState.areaChannel);
        if(Number.isSafeInteger(obsHubState.areaChannelAt))params.set("channel_at",obsHubState.areaChannelAt);
      }
    }
    if(endpoint==="/api/observations/aps"&&!obsHubState.areaGrouped&&obsHubState.quickRadio!=="long_down"){
      params.set("area_chips","1");
      if(obsHubState.areaChipId)params.set("chip",obsHubState.areaChipId);
    }
    if(endpoint==="/api/observations/aps"&&obsHubState.quickRadio!=="long_down"){
      params.set("model_chips","1");
      if(obsHubState.apModelId)params.set("model",obsHubState.apModelId);
    }
    if(searching()){
      // Keep the chosen WLC/group, paging and order. Suspend only local
      // narrowing filters while searching. The original choices stay intact.
      for(const key of ["quick","band","risk_status","freshness","pins_only","areas","area","chip",
                         "model","channel","channel_at","area_chips","model_chips"])params.delete(key);
      params.set("review","all");
    }
    if(observationReads.has(endpoint))applyObservationScope(params);
    updateAppliedFilters(params);
    const source=endpoint+"?"+params;
    if(loadObsTab.emptySource!==source){
      updateEmptyResult();
      loadObsTab.emptySource=source;
    }
    const selectionScope=endpoint==="/api/observations/aps"&&params.get("quick")!=="long_down"?
      requestedSession+"|"+source:undefined;
    if(apSelectionScope!==selectionScope){
      apSelectionScope=selectionScope;
      apSelection.clear();
      expandedReadings.clear();
      body.querySelector("[data-ap-selection]")?.remove();
      // The old page can remain visible while the newly pinned order loads.
      // Its checkboxes no longer belong to the active selection toolbar.
      for(const checkbox of body.querySelectorAll("[data-ap-statistics-checkbox]")){
        checkbox.checked=false;
        checkbox.disabled=true;
      }
    }
    if(retainedObservationFrame?.source!==source||
       retainedObservationFrame?.session!==requestedSession||
       retainedObservationFrame?.epoch!==requestedDisplayEpoch){
      if(retainedObservationFrame){
        body.replaceChildren(el("p","선택한 범위의 관측 자료를 불러오는 중…"));
        statusLine.textContent="선택한 범위 확인 중";
        countBar?.replaceChildren();
      }
      retainedObservationFrame=null;
    }
    if(details&&orderSource===source&&pageOrder){
      params.set("observed_order",pageOrder);
      if(endpoint==="/api/observations/aps"&&pageRfBasis)params.set("rf_basis",pageRfBasis);
    }
    const first=!!body.querySelector(".operator-initial-wait");
    const stopSkeleton=first?operatorSkeleton(body,()=>!expired&&reqId===obsHubState.serial&&hub.isConnected):()=>{};
    body.setAttribute("aria-busy","true");
    body.querySelector("[data-ap-selection]")?.updateSelection();
    body.toggleAttribute("data-operator-refreshing",background&&!first);
    if(background&&!first)showOperatorCollection();
    const retained=retainedObservationFrame;
    const retainable=()=>{
      const age=Date.now()/1000-(retained?.published??0);
      return background&&retained&&age>=0&&age<=120;
    };
    let awaitingResponse=true,investigationAnchor=null;
    try{
      let data=await request(endpoint+"?"+params);
      awaitingResponse=false;
      if(!stillCurrent())return;
      // The scope note above the hub can wrap onto another line before
      // the AP counts render. Preserve the position across both updates.
      if(isPhysicalList)investigationAnchor=captureInvestigationAnchor(hub);
      retainedObservationFrame=null;
      if(data.observation_scope){
        showPrimaryScope(data.observation_scope);
        if(data.observation_scope.problem){
          if(isPhysicalList)resetReviewCounts();
          statusLine.textContent=scopeIssue(data.observation_scope.problem)+" · 조회 범위를 확인하세요.";
          body.replaceChildren();
          countBar?.replaceChildren();bandsBar?.replaceChildren();
          updateEmptyResult();
          return;
        }
      }
      let collectionRetained=false;
      // A successful browser read can report a failed collector attempt.
      // Match the full displayed page before borrowing the prior numeric values;
      // use the new response for status, identity, controls, and permissions.
      if(endpoint==="/api/radios"&&retainable()&&data.available===true&&data.paused===false&&
         data.radio_observation?.publication?.status==="ok"&&Number.isFinite(data.published_at)&&
         data.published_at>=retained.published&&data.published_at<=Date.now()/1000&&
         data.total===retained.total&&retained.rows.size===retained.pageLength&&
         Array.isArray(data.rows)&&data.rows.length===retained.rows.size){
        const items=data.radio_observation.controllers?.items;
        if(Array.isArray(items)){
          const byController=new Map(items.map(c=>[c.controller,c]));
          const rowIds=new Set(data.rows.map(row=>row.id));
          collectionRetained=byController.size===items.length&&rowIds.size===data.rows.length&&
            data.rows.every(row=>{
              const old=retained.rows.get(row.id), state=byController.get(row.controller);
              const success=retained.successes.get(row.controller);
              return old&&old.controller===row.controller&&old.observed_at===row.observed_at&&
                Number.isFinite(success)&&success>=old.observed_at&&success<=retained.published&&
                row.display_fresh===false&&row.observation_status==="failed"&&row.observation_reason!=="auth_blocked"&&
                state?.observation_status==="failed"&&state.reason!=="auth_blocked"&&
                state.commands?.["show ap radio-summary"]?.status==="transport_error"&&
                state.last_radio_success_at===success&&Number.isFinite(state.last_radio_attempt_at)&&
                state.last_radio_attempt_at>success&&state.last_radio_attempt_at<=data.published_at;
            });
          if(collectionRetained)data={...data,rows:data.rows.map(row=>({...row,retained_radio:retained.rows.get(row.id)}))};
        }
      }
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
        pageRfBasis=endpoint==="/api/observations/aps"?data.rf_reference?.basis||"":"";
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
      const apBackground=background&&endpoint==="/api/observations/aps";
      const scrollAnchor=apBackground&&!investigationAnchor?dom.captureApScrollAnchor(body,document.activeElement):null;
      if(!data.observation_scope&&Array.isArray(data.registered_controllers))syncWlcOptions(data.registered_controllers);
      if(obsHubState.tab==="wlc"){
        if(!Array.isArray(data.registered_controllers))syncWlcOptions((data.topology?.nodes||data.rows||[]).map(n=>n.id||n.controller));
        obsHubState.lastWlcRows=data.rows||[];
        statusLine.textContent="WLC 탭 · 등록 "+data.registered_total+"대 · 조회 "+data.total+"건 · 게시 "+kst(data.published_at)+" (추가 SSH 없음)";
        renderObsWlcBody(nextBody,data);
      }else if(obsHubState.tab==="ap"){
        if(obsHubState.apSubView==="physical"){
          statusLine.textContent="화면 갱신 "+kst(data.published_at);
          obsHubState.radioBands=data.operator_summary?.bands || [];
          if(data.areas?.selected && obsHubState.areaChannel==null){
            if(obsHubState.areaId!==data.areas.selected){obsHubState.areaCollapsed=false;obsHubState.areaPicked=false;}
            obsHubState.areaId=data.areas.selected;
          }
          inventoryDownAvailable=data.source==="desktop"&&
            (data.down_inventory!=null||inventoryDownAvailable);
          if(data.scope==="explicit_inventory_down_only")statusLine.textContent=
            data.down_inventory?"현재 Down 보고 "+data.down_inventory.total+"건 · 첫 관측 0초 포함":"현재 Down 인벤토리 확인 불가";
          updateQuickControls();
          showRadioCount(data);
          renderObsApPhysicalBody(nextBody,data,endpoint+"?"+params);
        }else if(obsHubState.apSubView==="radios"){
          statusLine.textContent="전체 Radio 비교 · 총 "+data.total+"개 Radio · 게시 "+kst(data.published_at);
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
          if(collectionRetained){
            retainedObservationFrame=retained;
            statusLine.textContent="장비 수집 실패 · 직전 정상 데이터 유지 중 · 표시 행 중 가장 오래된 관측 "+
              kst(retained.measured)+" KST · 새 데이터가 아닙니다.";
          }
        }else{
          statusLine.textContent="SSID·BSSID 검색 · SSID "+data.ssid_total+"개 · BSSID "+data.bssid_total+"건";
          renderObsApSsidsBody(nextBody,data);
        }
      }else{
        const attTotal=data.attested_detail?.total??0;
        statusLine.textContent="단말 탭 · 단말 상세 "+attTotal+"건 · 게시 "+kst(data.published_at)+" (일반 Association·단말 상세 분리)";
        renderObsClientsBody(nextBody,data);
        const refreshAfter=data.attested_detail?.refresh_after;
        if(refreshAfter>0)obsHubState.clientTimer=setTimeout(()=>{
          if(expired||!hub.isConnected||reqId!==obsHubState.serial||obsHubState.tab!=="client")return;
          body.replaceChildren(el("p","관측 만료 · 구간 재시도율 산출 불가"));
          if(!document.hidden)loadObsTab();
        },refreshAfter*1000);
      }
      stopApRadioLayout();
      if(nextBody!==body)dom.patchChildren(body,nextBody);
      if(endpoint==="/api/observations/aps") stopApRadioLayout=dom.alignApRadioRows(body,{immediate:Boolean(scrollAnchor)});
      if(data.available===false&&!data.published_at)statusLine.textContent+=" · 관측 미게시";
      updateSearchNotice(data);
      updateEmptyResult(data,total,updateAppliedFilters(params,data));
      noteRenderedEvidence(data);
      showChangedObservationRows(data,endpoint,source,background);
      if(endpoint==="/api/observations/aps"&&!collectionRetained)selected?.observeOwnerRows?.(data);
      syncPhysicalApSelection();
      body.querySelectorAll(".table-wrap").forEach((n,i)=>{
        if(oldScroll[i]){n.scrollLeft=oldScroll[i][0];n.scrollTop=oldScroll[i][1];}
      });
      if(scrollAnchor)dom.restoreApScrollAnchor(body,scrollAnchor);
      if(selections.size)for(const row of body.querySelectorAll("tbody tr")){
        if(selections.has(rowIds.get(row)))row.classList.add("row-selected");
      }
      if(focusKey||previousKey){
        let restoredFocus=false;
        for(const control of body.querySelectorAll("[data-focus-key]")){
          if(control.dataset.focusKey===previousKey)lastFocus=control;
          if(control.dataset.focusKey===focusKey){
            control.focus({preventScroll:true});
            restoredFocus=document.activeElement===control;
          }
        }
        if(apBackground&&!restoredFocus&&/^(obs-ap|ap-statistics)-[a-f0-9]{32}$/.test(focusKey||"")){
          qInput.focus();
          if(previousKey===focusKey||!lastFocus?.isConnected)lastFocus=qInput;
        }
      }
      // Only keep displayed measured rows. A partial, paused or empty
      // envelope can render normally but cannot become a fallback frame.
      const now=Date.now()/1000;
      const seen=endpoint==="/api/radios"&&Array.isArray(data.rows)&&data.rows.length?
        data.rows.map(row=>row.display_fresh===true?row.observed_at:null):[];
      if(data.available===true&&data.paused===false&&seen.length&&
         Number.isFinite(data.published_at)&&data.published_at>0&&data.published_at<=now&&
         seen.every(at=>Number.isFinite(at)&&at>0&&at<=data.published_at)){
        const rows=new Map(data.rows.filter(row=>typeof row.id==="string"&&typeof row.controller==="string")
          .map(row=>[row.id,{controller:row.controller,observed_at:row.observed_at,
            utilization:Number.isFinite(row.utilization)?row.utilization:null,
            interference:Number.isFinite(row.interference)?row.interference:null,
            noise:Number.isFinite(row.noise)?row.noise:null,clients:Number.isSafeInteger(row.clients)?row.clients:null}]));
        const items=data.radio_observation?.controllers?.items;
        const successes=new Map();
        if(Array.isArray(items)){
          const ids=new Set();
          for(const item of items){
            if(ids.has(item.controller)){successes.clear();break;}
            ids.add(item.controller);
            if(item.observation_status==="observed"&&Number.isFinite(item.last_radio_success_at))
              successes.set(item.controller,item.last_radio_success_at);
          }
        }
        retainedObservationFrame={source,session:requestedSession,epoch:requestedDisplayEpoch,
          published:data.published_at,measured:Math.min(...seen),total:data.total,pageLength:data.rows.length,
          rows,successes};
      }
    }catch(e){
      if(!stillCurrent())return;
      if(awaitingResponse&&browserTransportError(e)&&retainable()){
        // Preserve the table, not live-only crowding warnings.
        for(const badge of body.querySelectorAll("[data-radio-crowd],[data-radio-duration]"))badge.remove();
        unified.tickObservationTimes(body,Date.now()/1000,true);
        statusLine.textContent="직전 정상 데이터 유지 중 · 표시 행 중 가장 오래된 관측 "+kst(retained.measured)+
          " KST · 새 데이터가 아닙니다.";
        return;
      }
      retainedObservationFrame=null;
      previousRows=null;
      updateEmptyResult();
      statusLine.textContent=e.status===403?"조회 권한이 없습니다. 현재 계정의 관측 범위를 확인하세요.":"관측 자료를 불러오지 못했습니다. 새로고침으로 다시 확인하세요.";
      countBar?.replaceChildren();
      if(isPhysicalList)resetReviewCounts();
      body.replaceChildren(el("p","현재 관측 조회 실패"));
    }finally{
      stopSkeleton();
      if(reqId===obsHubState.serial){
        sortStatus.textContent="";
        sortStatus.hidden=true;
        body.setAttribute("aria-busy","false");
        body.querySelector("[data-ap-selection]")?.updateSelection();
        body.removeAttribute("data-operator-refreshing");
        showOperatorCollection();
        if(investigationAnchor)restoreInvestigationAnchor(investigationAnchor);
        if(publicationPending&&hub.isConnected&&view==="observations")schedulePublicationRefresh();
      }
    }
  }
  obsHubState.reload=loadObsTab;
  loadObsTab.closeQuickPreview=closeQuickPreview;

  function renderObsWlcBody(target,data){
    const out=[];
    out.push(el("p",wlcExceptionsOnly?
      "이상 항목만 표시합니다. 정보 없음·계획 점검은 제외하며 실제 장비 장애를 확정하지 않습니다.":
      "등록 WLC 고정 목록입니다. 연결 끊김·미확인은 실제 장비 장애 판정이 아닙니다.","obs-legacy-note"));
    const rows=data.rows||[];
    if(rows.length){
      const fmtC=v=>unified?.countOrUnknown?unified.countOrUnknown(v):(v==null?"미확인":String(v));
      const cross=unified?.crossCheckLabels||{};
      out.push(observationTable(
        ["WLC","호스트네임 / IP","관측 역할","SSH 연결","CPU / 메모리","멤버십 / 교차 확인","AP 부하 (Active/Standby)","단말 부하 (Active/Standby)","Radio 상태","마지막 성공 / 다음 예정"],
        rows.map(r=>{
          const b=el("button",r.id);
          b.dataset.focusKey="obs-wlc-"+r.id;
          b.onclick=()=>openWlcDetail(r,data);
          b.awqmRefreshAction=true;
          const shown=el("span",null,"operator-ap-name");
          const pin=wlcPinControl(r.id,r.operator_note_id,()=>hub.isConnected,()=>{
            obsHubState.page=1;loadObsTab();
          });
          if(pin)shown.append(pin);
          shown.append(b);
          const memo=operatorNoteBadge(r.operator_note_id,"wlc");
          if(memo)shown.append(memo);
          const signals=(r.attention_reasons||[]).map(key=>wlcAttentionLabels[key]).filter(Boolean);
          if(signals.length){
            const badge=el("span","확인 필요","attention-badge");
            badge.title=signals.join(" · ")+" · 실제 장애 미확정";
            badge.setAttribute("aria-label",badge.title);
            shown.append(badge);
          }
          attachQuickPreview(shown,b,r.id,()=>{
            const cc=r.client_count, at=cc?.last_success_at;
            const windowSeconds=Number.isFinite(cc?.freshness_window_seconds)&&cc.freshness_window_seconds>0?
              cc.freshness_window_seconds:120;
            const measured=cc?.fresh===true&&previewCurrent(data,at,windowSeconds);
            const active=measured?previewCount(cc.active_clients):"미측정";
            const fields=[
              ["위치 별칭 / 표시 그룹",previewText(r.display_group?.name)],
              ["현장 메모",operatorApContextUsable()&&unified.operatorApToken(r.operator_note_id)?previewText(wlcNotes[r.operator_note_id],"미등록"):"미등록"],
              ["WLC 단독 고유 단말",active],
              ["상태 근거",validPlannedWlcSeconds(r.planned_maintenance_seconds)&&r.planned_maintenance_seconds>0?
                "계획 점검 중":signals.length?signals.join(" · ")+" · 실제 장애 미확정":
                previewText(r.ssh_connection?.label,"현재 수집 상태 미확인")+" · 수집 상태 참고"]
            ];
            if(measured)fields.maxAgeMs=(at+windowSeconds)*1000-Date.now();
            return fields;
          });
          const idLine=[r.hostname||"이름 미확인",r.management_ip||null].filter(Boolean).join(" · ");
          const mState=(unified?.stateLabel?unified.stateLabel(r.membership?.state||"unknown"):r.membership?.state||"미확인")+
            " · "+(cross[r.cross_check?.status]||"미관측");
          const apL=r.ap_load?.data_source==="unavailable"?"미확인":(fmtC(r.ap_load?.active)+" / "+(r.ap_load?.standby==null?"미확인":fmtC(r.ap_load?.standby))+(r.ap_load?.official?"":" (보조)"));
          const clL=r.client_load?.data_source==="unavailable"?"미확인":(fmtC(r.client_load?.active)+" / "+fmtC(r.client_load?.standby));
          const rObs=r.radio_observation?(unified?.radioObsLabels?.[r.radio_observation.observation_status]||r.radio_observation.observation_status):"미확인";
          const timing=el("div");
          const ages=el("div");
          ages.append(unified.observationTime(r.last_success_at,data.available===true&&data.paused===false&&
            r.ssh_connection?.status==="connected"&&!r.recent_error&&r.last_success_at<=data.published_at),
            " / "+kst(r.next_due_at));
          timing.append(ages,unified.collectionSuccessCell(r.collection_success));
          if(validPlannedWlcSeconds(r.planned_maintenance_seconds)&&r.planned_maintenance_seconds>0){
            const plan=el("div");plan.dataset.badge="true";
            updatePlannedWlcLabel(plan,r.planned_maintenance_seconds);
            timing.append(plan);
          }
          const apLoad=el("div",apL);
          const inventoryDelta=apInventoryDeltaLabel(r.ap_inventory_delta);
          if(inventoryDelta)apLoad.append(el("div",inventoryDelta));
          return [shown,idLine,unified.observedRole(r),r.ssh_connection?.label||"미확인",wlcResourcePair(r),mState,apLoad,clL,rObs,timing];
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

  const priorNormalClock=new Intl.DateTimeFormat("ko-KR",{
    timeZone:"Asia/Seoul",year:"numeric",month:"2-digit",day:"2-digit",
    hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23",
  });
  function operatorNewRfBadge(issue,data){
    const first=issue?.first_abnormal_at,published=data?.published_at,now=Date.now()/1000;
    if(data?.available!==true||data?.paused!==false||!Number.isSafeInteger(first)||first<=0||
       !Number.isSafeInteger(published)||first>published||published>now||now-published>20||now>=first+3600)
      return null;
    const badge=el("span","신규","status-badge");
    badge.dataset.operatorRfNewUntil=String(Math.min(published+20,first+3600));
    badge.title="최근 1시간 내 RF 기준 초과를 처음 관측: "+priorNormalClock.format(first*1000)+
      " KST. 서비스 장애 시작 시각이 아닙니다.";
    badge.setAttribute("aria-label",badge.title);
    return badge;
  }

  function decoratePriorNormal(value,prior,suffix,data){
    const at=prior?.observed_at, v=prior?.value, published=data?.published_at;
    const now=Date.now()/1000;
    if(data?.available!==true||data?.paused!==false||!Number.isFinite(published)||
       published>now||now-published>20||!Number.isFinite(at)||at<=0||at>published||
       !Number.isFinite(v)||v<0)return value;
    const cell=value instanceof HTMLElement?value:el("span",value);
    const mark=el("button","ⓘ","operator-rf-trend");
    mark.type="button";
    mark.dataset.operatorPriorNormalUntil=String(published+20);
    const label="직전 정상 참고값: "+unified.measure(v,suffix)+" ("+
      priorNormalClock.format(at*1000)+" KST). 운영 참고 기준이며 장애 판정이 아닙니다.";
    mark.title=label;
    mark.setAttribute("aria-label",label);
    mark.setAttribute("aria-expanded","false");
    mark.onclick=()=>{
      const open=mark.getAttribute("aria-expanded")==="true";
      mark.setAttribute("aria-expanded",String(!open));
      mark.textContent=open?"ⓘ":label;
    };
    cell.append(mark);
    return cell;
  }

  function decorateRfTrend(value,direction){
    const trends={up:["↑","상승"],down:["↓","하락"],flat:["→","유지"]};
    if(typeof direction!=="string"||!Object.hasOwn(trends,direction))return value;
    const cell=value instanceof HTMLElement?value:el("span",value);
    const change=el("small",trends[direction][0],"operator-rf-trend");
    change.title="최근 연속 수집 3회: "+trends[direction][1]+" (품질 판정 아님)";
    change.setAttribute("aria-label",change.title);
    change.setAttribute("role","img");
    cell.append(change);
    return cell;
  }

  function renderApInventoryDown(data){
    const panel=data.down_inventory;
    const box=el("section",null,"obs-unidentified-box");
    box.setAttribute("aria-label","WLC 인벤토리에서 확인한 Down AP");
    box.append(el("h4","현재 Down 보고 전체 · 첫 관측 0초 포함"),
      el("p","같은 WLC에서 처음·마지막으로 Down을 연속 확인한 시점의 차이예요. 실제 장애 시작 시각이나 RF 품질을 뜻하지 않아요.","obs-note"));
    if(!panel?.rows?.length){
      box.append(el("p",panel?"현재 검색·WLC 조건에서 표시할 Down 보고가 없습니다.":"이 화면에서는 WLC 인벤토리 Down 기록을 확인할 수 없어요."));
      return box;
    }
    box.append(table(["보고 WLC","AP 이름","Down 관측 경과"],
      panel.rows.map(row=>[row.controller,row.ap_name,downElapsed(row.elapsed_seconds)])));
    box.append(renderObsPager(panel.total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    return box;
  }

  function renderApInventoryIdle(data){
    const panel=data.idle_inventory;
    if(!panel?.rows?.length)return null;
    const box=el("section",null,"obs-unidentified-box");
    box.setAttribute("aria-label","24시간 이상 단말 0대 관측 AP");
    box.append(el("h4","24시간 이상 단말 0대 관측 AP"),
      el("p","같은 WLC가 AP의 Up과 단말 0대를 연속 확인한 결과예요. 수집 사이의 접속이나 장애 여부까지 판단하는 표시는 아니에요.","obs-note"));
    box.append(table(["보고 WLC","AP 이름","확인한 관측 경과","구분"],
      panel.rows.map(row=>[row.controller,row.ap_name,Math.floor(row.elapsed_seconds/3600)+"시간",
        el("span","참고","status-badge")])));
    if(panel.total>panel.rows.length)
      box.append(el("p",panel.total+"건 중 "+panel.rows.length+"건을 표시해요. 검색이나 WLC 선택으로 좁힐 수 있어요."));
    return box;
  }

  function renderApAreaLoss(data){
    if(!data.ap_area_loss?.length)return null;
    const title="같은 구역 AP 동시 이탈 · 스위치/PoE 점검 참고";
    const box=el("section",null,"obs-unidentified-box obs-ap-area-loss");
    box.setAttribute("aria-label",title);
    const hasImpact=data.ap_area_loss.some(row=>row.loss_reference?.reference_only===true);
    box.append(el("h4",title),el("p","같은 WLC에서 AP 이름 접두사가 같은 장비들의 Down 전환을 함께 확인했어요. 실제 위치나 장애 원인을 확정한 것은 아니에요.","obs-note"));
    if(hasImpact)box.append(el("p",apLossCaveat+". 이탈 시점의 AP 집계를 표시해요.","obs-note"));
    box.append(table(["보고 WLC","AP 이름 접두사","Down 전환","관측 시각 KST",...(hasImpact?["직전 단말 수(참고)"]:[])],
      data.ap_area_loss.map(row=>[row.controller,row.area_prefix,row.ap_count+"대",kst(row.observed_at),
        ...(hasImpact?[apLossCountBadge(row.loss_reference)||"—"]:[])])));
    return box;
  }

  function renderApInventoryLoss(data){
    if(!data.ap_inventory_loss?.length)return null;
    const title="최근 AP 연결 끊김 전환 · Radio 미연결";
    const box=el("section",null,"obs-unidentified-box obs-ap-inventory-loss");
    box.setAttribute("aria-label",title);
    box.append(el("h4",title),el("p","장비 목록에서는 Down 전환을 확인했으나 Radio 관측과 연결되지 않았어요. "+apLossCaveat+".","obs-note"));
    box.append(table(["보고 WLC","AP 이름","관측 시각 KST","직전 단말 수(참고)"],
      data.ap_inventory_loss.map(row=>[row.controller,row.ap_name,kst(row.loss_reference.observed_at),apLossCountBadge(row.loss_reference)||"—"])));
    return box;
  }

  function renderApInventoryIntermittent(data){
    if(!data.ap_inventory_intermittent?.length)return null;
    const title="최근 24시간 AP 상태 전환 · Radio 미연결";
    const box=el("section",null,"obs-unidentified-box obs-ap-inventory-intermittent");
    box.setAttribute("aria-label",title);
    box.append(el("h4",title),el("p","장비 목록에서 확인한 상태 전환이에요. 실제 장애 여부나 원인을 확정하지 않아요.","obs-note"));
    box.append(table(["보고 WLC","AP 이름","마지막 확인 KST","구분"],
      data.ap_inventory_intermittent.map(row=>[row.controller,row.ap_name,kst(row.intermittent_reference.observed_at),apIntermittentBadge(row.intermittent_reference)||"—"])));
    return box;
  }

  function renderInventorySummary(data){
    const details=el("details",null,"ui-collapsible-panel obs-inventory-summary");
    details.id="obs-inventory-summary";details.open=$("obs-inventory-summary")?.open||false;
    const head=el("summary"),area=data.ap_area_loss,loss=data.ap_inventory_loss,
      intermittent=data.ap_inventory_intermittent,idle=data.idle_inventory;
    const shown=(n,unit)=>n==null?"미확인":n+unit;
    const idleAvailable=!obsHubState.band&&!obsHubState.freshness&&!obsHubState.risk_status&&!obsHubState.areaId;
    head.append(el("strong","인벤토리 요약"),el("span","같은 구역 동시 이탈 "+shown(area?.length,"구역")),
      el("span","최근 Down 전환·Radio 미연결 "+shown(loss?.length,"건")),
      el("span","간헐적 상태 전환 "+shown(intermittent?.length,"대")),
      el("span","24시간 이상 단말 0대 "+shown(idleAvailable?idle?.total:null,"건")),
      el("small","게시 "+kst(data.published_at)+" KST · 항목별 최근 최대 10건"));
    if(area?.length){details.dataset.attention="true";head.prepend(el("strong","동시 이탈 확인 "));}
    details.append(head,el("p","같은 AP가 여러 항목에 포함될 수 있습니다. 간헐적 전환은 최근 24시간의 상태 변화 횟수입니다. 장애 건수를 뜻하지 않습니다. 단말 0대는 WLC별 보고 건수입니다.","obs-note"),
      el("p","미확인은 수집 근거나 현재 조건에서 표시할 기록이 없다는 뜻입니다. 일부 전환 이력은 첫 페이지에만 제공됩니다.","obs-note"));
    for(const render of [renderApAreaLoss,renderApInventoryLoss,renderApInventoryIntermittent,renderApInventoryIdle]){
      const section=render(data);
      if(section)details.append(section);
    }
    return details;
  }

  function renderFlatApAreaChips(value){
    if(!value||!Array.isArray(value.items)||(!value.items.length&&!value.selected))return null;
    const section=el("section",null,"operator-ap-area-chip-box");
    section.setAttribute("aria-label","AP 이름 기준 빠른 구역 필터");
    section.append(el("p","이름 접두어가 같은 물리 AP 2대 이상 · 실제 위치 확정 아님","obs-note"));
    const chips=el("div",null,"operator-ap-area-tools");
    const options=[{id:"",label:"전체 구역"},...value.items];
    const shown=new Map();
    for(const {label,controller} of value.items){
      const key=label+" "+controller;
      shown.set(key,(shown.get(key)||0)+1);
    }
    const seen=new Map();
    for(const item of options){
      if(item.id&&!/^[a-f0-9]{32}$/.test(item.id))continue;
      const key=item.label+" "+item.controller;
      const occurrence=(seen.get(key)||0)+1;
      seen.set(key,occurrence);
      const suffix=shown.get(key)>1?" · 그룹 "+occurrence:"";
      const label=item.id?[item.label,item.controller,item.total+"대"].join(" · ")+suffix:item.label;
      const button=el("button",label);
      button.type="button";button.dataset.focusKey="operator-ap-area-chip-"+(item.id||"all");
      button.setAttribute("aria-pressed",String(item.id===value.selected));
      button.onclick=()=>{
        if(!section.isConnected||item.id===obsHubState.areaChipId)return;
        readHubControls();
        obsHubState.areaChipId=item.id;
        loadObsTab();
      };
      chips.append(button);
    }
    section.append(chips);
    if(value.selection_unavailable)section.append(el("p","선택 구역을 확인할 수 없습니다. 전체 구역으로 돌아가 다시 선택하세요.","obs-note"));
    if(value.eligible_total>value.items.length)section.append(el("p","일부 구역만 표시됩니다. 검색 또는 WLC로 좁힐 수 있습니다.","obs-note"));
    return section;
  }

  function renderApModelChips(value, source){
    if(!value||!Array.isArray(value.items))return null;
    const section=el("section",null,"operator-ap-area-chip-box");
    section.setAttribute("aria-label","AP 모델별 필터");
    section.append(el("p",source==="service"?"서비스 화면에는 AP 모델 정보가 제공되지 않습니다.":
      "현재 필터 범위의 물리 AP · 확인된 인벤토리 모델 기준", "obs-note"));
    const tools=el("div",null,"operator-ap-area-tools");
    if(value.items.length||value.selected){
      for(const item of [{id:"",label:"전체 모델"},...value.items]){
        if(item.id&&!/^[a-f0-9]{32}$/.test(item.id))continue;
        const button=el("button",item.id?item.label+" · "+item.total+"대":item.label);
        button.type="button";
        button.dataset.focusKey="operator-ap-model-"+(item.id||"all");
        button.setAttribute("aria-pressed",String(item.id===value.selected));
        button.onclick=()=>{
          if(!section.isConnected||item.id===(obsHubState.apModelId||""))return;
          readHubControls();
          obsHubState.apModelId=item.id;
          loadObsTab();
        };
        tools.append(button);
      }
      section.append(tools);
    }
    if(value.unknown>0)section.append(el("p","모델 미확인 · "+value.unknown+"대","obs-note"));
    if(value.selection_unavailable)section.append(el("p","현재 범위에서 선택 모델을 확인할 수 없습니다. 전체 모델로 돌아가 다시 선택하세요.","obs-note"));
    if(value.distinct>value.items.length)section.append(el("p","상위 모델만 표시됩니다. 검색 또는 WLC로 범위를 좁힐 수 있습니다.","obs-note"));
    return section;
  }

  function apRfGradeBadge(grade, rowButton){
    const labels={danger:"무선 위험 기준 도달",watch:"주의 기준 도달",normal_reference:"기준 이내",unknown:"판정 보류"};
    const status=grade?.status;
    if(status==="unknown"&&grade?.has_metrics===false)labels.unknown="측정값 없음";
    else if(status==="unknown"&&grade?.has_metrics&&grade.complete===false)labels.unknown="일부 지표 미측정";
    if(typeof status!=="string"||!Object.hasOwn(labels,status))return null;
    const badge=unified.radioReferenceBadge(status, labels[status]);
    badge.classList.add("ap-rf-grade");
    const grounds=Array.isArray(grade.reasons)?grade.reasons.filter(x=>typeof x==="string").slice(0,3):[];
    const info=status==="normal_reference"?"선택 범위의 최신 Radio 사용률·간섭률·노이즈가 모두 참고 기준선 이내":
      status==="unknown"?"현재 유효한 관측값이 없거나 일부 Radio·지표가 미측정":
      grounds.join(" · ")+(grade.complete?"":" · 일부 Radio·지표 미측정");
    badge.title=labels[status]+": "+info+" · AP 장애·서비스 품질 판정 아님";
    rowButton.setAttribute("aria-description",badge.title);
    return badge;
  }

  function apSelectionToolbar(data,rows,listPath){
    const region=el("section",null,"ap-selection-toolbar");
    // Only the current rendered rows may be used after a background publication.
    region.awqmLiveHost=true;
    region.dataset.apSelection="true";
    region.setAttribute("role","group");
    region.setAttribute("aria-label","선택 AP 작업");
    const total=el("strong");
    const clear=el("button","선택 해제"), compare=el("button","선택한 AP 2대 비교");
    const batchPin=el("button","선택 AP 일괄 고정"), exportSelected=el("button","선택 AP CSV 다운로드");
    compare.dataset.focusKey="selection-compare";batchPin.dataset.focusKey="selection-pin";
    exportSelected.dataset.focusKey="selection-csv";clear.dataset.focusKey="selection-clear";
    const selectedRows=()=>rows.filter(row=>apSelection.has(row.id));
    const selectedIds=()=>selectedRows().map(row=>row.id);
    const pinReady=chosen=>chosen.length>0&&chosen.length<=INTEREST_LIMIT&&
      new Set(chosen.map(row=>row.interest_group_id)).size===chosen.length&&
      chosen.every(row=>interestKey("aps",row.interest_group_id)&&interestKey("radios",row.anchor_radio_id));
    let pinning=false, selectionVersion=0;
    const scopeAtRender=apSelectionScope;
    const scopeFields=()=>applyObservationScope(new URLSearchParams());
    const filters=scopeFields(), narrowed=filters.size>1||filters.get("service_scope")!=="all";
    const matchesScope=record=>{
      if(!narrowed)return true;
      const s=record?.observation_scope;
      return s&&!s.problem&&Array.isArray(s.controllers)&&s.controllers.length>0&&
        ["service_scope","rf_group","cluster_group","management_area"].every(key=>s[key]===(filters.get(key)||""))&&
        (!filters.has("controller")||s.controllers.length===1&&s.controllers[0]===filters.get("controller"));
    };
    const validScope=()=>apSelectionContext()&&scopeAtRender&&scopeAtRender===apSelectionScope&&
      filters.toString()===scopeFields().toString()&&matchesScope(data);
    const usable=()=>region.isConnected&&validScope()&&
      !obsHubState.debounceTimer&&body.getAttribute("aria-busy")!=="true";
    const startAction=()=>{
      region.setAttribute("aria-busy","true");
      compare.disabled=batchPin.disabled=exportSelected.disabled=true;
    };
    const finishAction=()=>{
      region.removeAttribute("aria-busy");
      if(region.isConnected)region.updateSelection();
    };
    clear.type=compare.type=batchPin.type=exportSelected.type="button";
    exportSelected.onclick=async()=>{
      if(exportSelected.disabled||!usable())return;
      const scope=apListReadingScope(), selection=selectionVersion;
      const active=()=>usable()&&scope===apListReadingScope()&&
        selection===selectionVersion&&!document.body.dataset.sessionPending;
      startAction();
      const anchor=el("a");let url;
      try{
        if((!desktopHost&&!await checkSession())||!active())return;
        const chosen=selectedRows();
        if(narrowed){
          // Keep the displayed snapshot, but do not export it after a change
          // of membership or a move off the server-authorized list.
          const current=await readScoped(listPath);
          if(!active())return;
          const allowed=new Set(current?.rows?.map(row=>row.id));
          if(!matchesScope(current)||chosen.some(row=>!allowed.has(row.id))){
            notice("선택한 범위에서 AP를 확인할 수 없습니다. 목록을 새로고침한 후 다시 선택하세요.");return;
          }
        }
        const csv=unified.operatorSelectedApCsv(chosen,data);
        if(!csv){notice("현재 선택의 안전한 내보내기를 확인하지 못했습니다.");return;}
        url=URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
        anchor.href=url;anchor.download="AWQM-selected-APs.csv";anchor.hidden=true;
        region.append(anchor);anchor.click();
      }catch{if(active())notice("선택한 AP의 CSV를 만들지 못했습니다.");}
      finally{
        anchor.remove();
        if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);
        finishAction();
      }
    };
    batchPin.onclick=()=>{
      if(batchPin.disabled||pinning||operatorPinMutating||!usable()||document.querySelector("dialog[open]"))return;
      const chosen=selectedRows(), selection=selectionVersion, scope=apListReadingScope(), generation=sessionGeneration;
      if(!scope||!pinReady(chosen))return;
      const targets=chosen.map(row=>({id:row.interest_group_id,anchor:row.anchor_radio_id}));
      const sameSession=()=>!expired&&generation===sessionGeneration;
      const active=()=>sameSession()&&usable()&&scope===apListReadingScope()&&
        selection===selectionVersion&&!document.body.dataset.sessionPending;
      const dialog=el("dialog",null,"operator-shortcut-help");
      dialog.setAttribute("aria-label","선택 AP 일괄 고정");
      const cancel=el("button","취소"), accept=el("button","고정");
      cancel.type=accept.type="button";
      cancel.onclick=()=>dialog.close();
      dialog.append(el("h3","선택 AP 일괄 고정"),
        el("p","선택한 "+targets.length+"대를 현재 계정 관심 목록에 추가합니다. 기존 고정과 수집 설정은 바뀌지 않습니다."),
        cancel,accept);
      dialog.addEventListener("close",()=>{dialog.remove();if(active()&&!batchPin.disabled)batchPin.focus();},{once:true});
      accept.onclick=async()=>{
        if(!active()||operatorPinMutating||pinning)return;
        pinning=operatorPinMutating=true;startAction();dialog.close();
        total.textContent="AP "+targets.length+"대 고정 중";
        clearOperatorActionUndo("ap-pin");interestSyncSeq++;syncOperatorPins();
        let existing=null, stopped="";
        const attempted=new Set();
        try{
          if(!await loadOperatorPins(true)||!active()){
            if(sameSession())notice("현재 목록이나 선택 범위가 바뀌어 일괄 고정을 시작하지 않았습니다.");
            return;
          }
          const already=new Set(operatorPinRows.map(row=>row.id));
          existing=targets.filter(row=>already.has(row.id)).length;
          const csrf=document.querySelector("input[name=csrf]").value;
          for(const target of targets){
            if(!active())break;
            if(already.has(target.id))continue;
            attempted.add(target.id);
            const response=await hostFetch("/api/interests/add-ap",{
              method:"POST",cache:"no-store",headers:{"Content-Type":"application/x-www-form-urlencoded"},
              body:new URLSearchParams({csrf,...target,...(narrowed?Object.fromEntries(filters):{})}),
            });
            const answer=await response.json();
            if(answer.error==="ap_scope_changed")stopped=" 선택한 범위에서 AP 소속을 확인할 수 없습니다. 목록을 새로고침하세요.";
            if(answer.error==="interest_limit_reached")stopped=" 계정의 관심 목록이 가득 찼습니다. 최대 "+INTEREST_LIMIT+"개까지 고정할 수 있습니다.";
            if(!response.ok||answer.error)break;
          }
        }catch{
          // A response may fail after committing. Re-read, do not retry blindly.
        }finally{
          if(sameSession()){
            const recovered=!attempted.size||await loadOperatorPins(true);
            if(sameSession()){
              if(existing!==null){
                const confirmed=recovered&&operatorPinRows?operatorPinRows.filter(row=>attempted.has(row.id)).length:0;
                const unconfirmed=targets.length-existing-confirmed;
                notice("일괄 고정 결과: 새 고정 "+confirmed+"대 · 이미 고정 "+existing+"대"+
                  (unconfirmed>0?" · 미저장 또는 미확인 "+unconfirmed+"대":"")+"."+stopped);
              }
              operatorPinMutating=false;syncOperatorPins();
            }
          }
          pinning=false;
          finishAction();
        }
      };
      region.append(dialog);dialog.showModal();cancel.focus();
    };
    compare.onclick=async()=>{
      if(compare.disabled||!usable())return;
      const scope=apListReadingScope(), ids=selectedIds(), chosen=selectionVersion;
      const controller=obsHubState.controller||"";
      const active=()=>usable()&&scope===apListReadingScope()&&
        chosen===selectionVersion&&ids.every(id=>apSelection.has(id));
      if(!scope||ids.length!==2||new Set(ids).size!==2||!ids.every(id=>unified.operatorApToken(id)))return;
      startAction();
      try{
        if((!desktopHost&&!await checkSession())||!active())return;
        const details=await Promise.all(ids.map(id=>{
          const query=new URLSearchParams({id});
          if(controller)query.set("controller",controller);
          return request("/api/observations/ap?"+applyObservationScope(query));
        }));
        if(!active())return;
        const snapshots=details.map((detail,i)=>matchesScope(detail)&&detail?.id===ids[i]?
          unified.operatorApComparisonSnapshot(detail,operatorRepresentativeRadio(detail)):null);
        if(snapshots.some(value=>!value)){
          notice("선택한 두 AP의 현재 식별을 확인하지 못해 비교하지 않았습니다.");return;
        }
        apComparison=snapshots;apComparisonCollapsed=false;renderApComparison();
      }catch{if(active())notice("선택한 AP 비교에 필요한 관측값을 불러오지 못했습니다.");}
      finally{finishAction();}
    };
    clear.onclick=()=>{
      apSelection.clear();
      for(const control of body.querySelectorAll("[data-ap-statistics-checkbox]"))control.checked=false;
      region.updateSelection();
      body.querySelector("[data-ap-statistics-checkbox]")?.focus({preventScroll:true});
    };
    const hint=el("small");
    hint.setAttribute("role","status");
    region.append(total,compare,batchPin,exportSelected,clear,hint);
    region.updateSelection=()=>{
      const selected=selectedRows(), valid=validScope(), ready=pinReady(selected);
      const identified=selected.every(row=>unified.operatorApToken(row.id));
      selectionVersion++;
      const busy=region.hasAttribute("aria-busy")||body.getAttribute("aria-busy")==="true";
      compare.disabled=busy||selected.length!==2||!valid||!identified;
      batchPin.disabled=busy||operatorPinMutating||!valid||!ready;
      exportSelected.disabled=busy||!valid||!identified||!selected.length||selected.length>200;
      const reasons=[];
      if(!valid||!identified)reasons.push("선택 범위와 AP를 확인할 수 없습니다. 목록을 새로고침하세요.");
      else{
        if(selected.length!==2)reasons.push("비교하려면 AP 2대를 선택하세요.");
        if(selected.length>INTEREST_LIMIT)reasons.push("일괄 고정은 최대 "+INTEREST_LIMIT+"대까지 가능합니다.");
        else if(!ready)reasons.push("고정할 AP의 식별 정보를 확인할 수 없습니다.");
        if(selected.length>200)reasons.push("CSV는 최대 200대까지 저장할 수 있습니다.");
      }
      hint.textContent=reasons.join(" ");
      hint.hidden=!hint.textContent;
      total.textContent="AP "+selected.length+"대 선택";
      region.hidden=!selected.length;
    };
    region.updateSelection();
    return region;
  }

  function toggleReading(button,open){
    const key=button.dataset.apReadings;
    if(open)expandedReadings.add(key);else expandedReadings.delete(key);
    button.setAttribute("aria-expanded",String(open));
    button.textContent=open?"수치 접기":"대역별 수치";
    button.nextElementSibling.hidden=!open;
  }
  function syncReadingToggle(){
    const all=body.querySelector("[data-all-readings]");
    if(!all)return;
    const expanded=!body.querySelector('[data-ap-readings][aria-expanded="false"]');
    all.textContent="이 페이지 대역별 수치 "+(expanded?"접기":"모두 보기");
    all.setAttribute("aria-expanded",String(expanded));
  }
  function readingDisclosure(ap,columns){
    const box=el("div",null,"ap-row-disclosure"),toggle=el("button"),summary=el("div",null,"ap-reading-grid");
    toggle.type="button";toggle.dataset.apReadings=ap.id;
    toggle.dataset.focusKey="ap-readings-"+ap.id;
    toggle.setAttribute("aria-description",ap.ap_name+" · 대역별 채널과 사용률·간섭률");
    summary.id="ap-readings-"+ap.id;
    toggle.setAttribute("aria-controls",summary.id);
    toggle.onclick=event=>{
      const target=event.currentTarget;
      toggleReading(target,target.getAttribute("aria-expanded")!=="true");
      syncReadingToggle();
    };
    summary.append(el("strong","대역 / 채널"),el("strong","사용률"),el("strong","간섭률"));
    // Copy the already validated paired lines, never combine independent maxima.
    const records=ap.operator_reading.band_readings;
    for(const [i,line] of Array.from(columns[0].children).entries()){
      const reading=records.find(r=>r.id===line.dataset.apRadioLine);
      const peers=records.filter(r=>r.band===reading?.band);
      for(const [j,column] of columns.entries()){
        const value=column.children[i].firstElementChild;
        const cell=el("span",value.textContent);
        if(j===0&&peers.length>1)cell.append(" · Radio "+(peers.indexOf(reading)+1));
        // Full Radio columns may use personal thresholds. Compare lengths
        // here without assigning a second grade to the official AP reason.
        const bar=value.querySelector("progress.radio-metric-bar");
        if(bar)cell.append(comparisonBar(bar.value,bar.max));
        summary.append(cell);
      }
    }
    box.append(toggle,summary);
    toggleReading(toggle,expandedReadings.has(ap.id));
    return box;
  }

  function renderObsApPhysicalBody(target,data,listPath){
    if(data.scope==="explicit_inventory_down_only"){
      target.replaceChildren(renderApInventoryDown(data));
      return;
    }
    const out=[];
    const chips=renderFlatApAreaChips(data.area_chips);
    const models=renderApModelChips(data.model_chips,data.source);
    const options=el("details",null,"ap-metadata-filters");
    options.open=metadataFiltersOpen;
    const label=el("summary","상세 옵션");
    label.dataset.focusKey="ap-metadata-filters";
    label.title="열 설정, 대역별 수치, 구역·모델 조건";
    label.setAttribute("aria-description",label.title);
    options.addEventListener("toggle",()=>{
      if(options.isConnected)metadataFiltersOpen=options.open;
    });
    const toolbar=el("div",null,"ap-readings-toolbar");
    options.append(label,toolbar,...[chips,models].filter(Boolean));
    if(data.areas&&data.rows?.length||!data.rows?.length&&(chips||models))out.push(options);
    const basis=[el("p","Wired MAC·AAC로 확인된 AP만 표시합니다. AP를 식별할 수 없는 자료는 별도 집계합니다.","obs-legacy-note")];
    const reference=data.rf_reference;
    if(reference){
      const t=reference.thresholds;
      const label=reference.state==="unverified"||!t
        ? "공통 품질 기준 미확인 · 현재 관측값은 표시하되 주의·위험 평가를 보류합니다."
        : `${reference.state==="standard"?"표준":"저장된"} 공통 기준 · 현재 Radio 관측 · 사용률 ${t.utilization.watch}/${t.utilization.danger}% 이상 · 간섭률 ${t.interference.watch}/${t.interference.danger}% 이상 · NF ${t.noise.watch}/${t.noise.danger} dBm 초과. 1시간 평균과 화면의 참고 색상은 별도입니다.`;
      const note=el("p",label+(!data.available||data.paused?" · 현재 관측 자료를 확인하지 못해 평가를 보류합니다.":""),"obs-note");
      note.dataset.apRfReference=reference.state;
      // Missing evidence changes how a reading should be interpreted. Keep
      // that warning above the result and put ordinary thresholds after it.
      if(reference.state==="unverified"||!t||!data.available||data.paused)out.push(note);
      else basis.push(note);
    }
    const rows=data.rows||[];
    const availableIds=new Set(rows.map(row=>row.id));
    for(const id of apSelection)if(!availableIds.has(id))apSelection.delete(id);
    const selectionBar=apSelectionToolbar(data,rows,listPath);
    out.push(selectionBar);
    const expandable=rows.filter(ap=>!ap.ledger_only&&ap.operator_reading?.band_readings?.length);
    if(expandable.length){
      const all=el("button");
      all.type="button";all.dataset.allReadings="";all.dataset.focusKey="all-ap-readings";
      const expanded=expandable.every(ap=>expandedReadings.has(ap.id));
      all.textContent="이 페이지 대역별 수치 "+(expanded?"접기":"모두 보기");
      all.setAttribute("aria-expanded",String(expanded));
      all.onclick=event=>{
        const open=event.currentTarget.getAttribute("aria-expanded")!=="true";
        for(const button of body.querySelectorAll("[data-ap-readings]"))toggleReading(button,open);
        syncReadingToggle();
      };
      toolbar.append(all);
      if(!searching()&&obsHubState.band){
        const channel=obsHubState.areaChannel;
        out.push(el("p",obsHubState.band+(channel!=null?" CH "+channel:"")+
          " 범위의 무선 품질입니다. AP 이름을 누르면 전체 대역을 볼 수 있습니다.","obs-note"));
      }
    }
    const areaData=data.areas;
    const list=[];
    if(!rows.length){
      list.push(el("p","현재 조건에 해당하는 AP가 없습니다."));
    }else{
      const listing=observationTable(
        ["AP명","확인 사유·상태","AP 연결 단말 수","WLC","대역 / 채널","채널 사용률 (%)","간섭률 (%)",
         "Radio","기준선 참고 / 품질 검증","모델 / 그룹","관측 시각 KST"],
        rows.map(ap=>{
          if(ap.ledger_only){
            const review=ap.review||{}, labels={impact:"서비스 영향 확인",down:"AP 연결 끊김",repeat:"끊김·재연결 반복"};
            const state=el("div",(review.reasons||[]).map(r=>labels[r.kind]||r.kind).join(" / ")||
              (review.unknown?"수집 미확인":"연결 관측 확인"),"obs-note");
            for(const r of review.reasons||[]){
              if(Number.isInteger(r.first_at))state.append(el("div","최초 확인 "+kst(r.first_at)+" KST"));
              else if(r.kind==="down")state.append(el("div","끊김 시작 시각 미확인"));
              if(Number.isInteger(r.occurrences))state.append(el("div","24시간 "+r.occurrences+"회"+(review.connection_partial?" (일부 기록)":"")));
            }
            const name=el("div",null,"operator-ap-name"), b=el("button",ap.ap_name);
            b.type="button";b.dataset.focusKey="ap-connection-"+ap.id;
            b.setAttribute("aria-controls","detail");
            markOperatorMatch(b,ap.ap_name,obsHubState.q,false,true);
            b.awqmRefreshAction=true;
            b.onclick=event=>{
              if(expired||!event.currentTarget.isConnected)return;
              clearDetail();lastFocus=event.currentTarget;
              selected={kind:"connection",id:ap.id};$("detail").hidden=false;
              const load=()=>availability.showDetail($("detailBody"),ap.ledger_ref,load,"24h",ap.controller);
              void load();
              $("close").focus({preventScroll:true});
            };
            name.append(b);
            apOwnerIfDuplicate(name,ap);
            name.append(el("small","연결 이력만 있음","obs-note"));
            apReadingNote(state,review);
            return [name,state,"미측정",ap.controller,"미측정","미측정","미측정","미측정",
                    "Radio 근거 없음","미확인",review.last_valid?kst(review.last_valid):"미확인"];
          }
          const b=el("button",ap.ap_name);
          b.dataset.focusKey="obs-ap-"+ap.id;
          markOperatorMatch(b,ap.ap_name,obsHubState.q,false,true);
          b.dataset.physicalAp=ap.id;
          b.setAttribute("aria-expanded","false");b.setAttribute("aria-controls","detail");
          b.addEventListener("click",()=>activatePhysicalApRow(b));
          const obsLbl=unified?.radioObsLabels?.[ap.observation_status]||ap.observation_status||"미확인";
          const candidates=ap.operator_reading?.reference_candidate_count??ap.attention_count;
          const reading=ap.operator_reading||{};
          const grade=reading.rf_grade;
          const assessment=candidates>0?"주의·위험 Radio "+candidates+"개"+(grade?.complete===false?" · 일부 지표 미측정":""):
            !reading.fresh_rows||grade?.has_metrics===false?"최근 측정값 없음":
            reference?.state==="unverified"?"판정 보류":grade?.complete&&reading.level==="normal_reference"?"기준 이내":
            reading.fresh_rows<reading.scope_rows||grade?.complete===false?"일부 지표 미측정":"판정 보류";
          const attLbl=assessment+" · "+
            (unified?.radioAttestationText?.(ap)||"현장 미검증") +
            (ap.risk_status&&ap.risk_status!=="UNKNOWN"?" ("+(radioPolicyLabels[ap.risk_status]||ap.risk_status)+")":"");
          const metaTxt=(ap.model||"—")+" / "+(ap.ap_group||"—");
          const op=ap.operator_reading||{}, partial=op.fresh_rows>0 && op.fresh_rows!==op.scope_rows;
          const review=ap.review;
          const state=el("div",review?.status?null:
            partial?"부분 관측":!op.fresh_rows?"최근 관측 미확인":review?.reasons?.length?null:obsLbl,"ap-row-status");
          if(review?.status)state.dataset.apStatus=review.status;
          if(review?.reasons?.length){
            const reasonLabels={impact:"서비스 영향 확인",down:"AP 연결 끊김",hang:"통신 정지 의심(Hang)",
              repeat:"끊김·재연결 반복",rf_danger:"무선 위험 기준 도달",rf_watch:"같은 무선 지표에서 연속 주의"};
            const reasons=el("div",null,"ap-row-reasons");
            const byRadio=new Map(),rfGroups=new Map();
            for(const r of review.reasons){
              const label=reasonLabels[r.kind]||"추가 확인 필요";
              if(r.metric&&Number.isFinite(r.value)){
                const key=[r.kind,r.band,r.channel,r.radio_id].join("/");
                let line=byRadio.get(key);
                if(!line){
                  line=el("div");
                  const peers=(op.band_readings||[]).filter(v=>v.band===r.band);
                  const position=peers.findIndex(v=>v.id===r.radio_id);
                  const radio=peers.length>1&&position>=0?" Radio "+(position+1):"";
                  let group=rfGroups.get(r.kind);
                  if(!group){
                    group=el("div");
                    group.dataset.rfReason=r.kind;
                    rfGroups.set(r.kind,group);
                    group.append(el("strong",label));
                    reasons.append(group);
                  }
                  line.textContent=(r.band||"대역 미확인")+radio+" CH "+(r.channel??"미확인");
                  byRadio.set(key,line);
                  group.append(line);
                }
                const metric={utilization:"사용률",interference:"간섭률",noise:"잡음(NF)"}[r.metric]||"측정값";
                const figure=el("strong",metric+" "+r.value+(r.metric==="noise"?" dBm":"%"));
                appendRfBar(figure,r.metric,r.value,r.kind==="rf_danger"?"danger":r.kind==="rf_watch"?"watch":null);
                line.append(" · ",figure);
                const stamp=unified.operatorAbsoluteKst(r.last_at);
                if(stamp){
                  const time=el("time",stamp.slice(11),"obs-note ap-metric-time");
                  time.dateTime=new Date(r.last_at*1000).toISOString();
                  time.title="측정 시각 "+stamp;
                  line.append(" ",time);
                }
                continue;
              }
              const line=el("div");line.append(el("strong",label));
              if(Number.isInteger(r.occurrences))line.append(" · 24시간 "+r.occurrences+"회"+(review.connection_partial?" (일부 기록)":""));
              if(Number.isInteger(r.first_at))line.append(" · 최초 "+kst(r.first_at)+" KST");
              else if(r.kind==="down"||r.onset_unconfirmed===true)line.append(" · 최초 관측 미확인");
              if(Number.isInteger(r.observed_seconds))line.append((r.onset_unconfirmed===true?" · 최소 유효 관측 ":" · 유효 관측 ")+downElapsed(r.observed_seconds));
              reasons.append(line);
            }
            state.prepend(reasons);
          }
          apReadingNote(state,review);
          const {delta,trend,prior_normal:priorNormal}=op;
          const gradeBadge=apCountsCurrent(data,review)&&apRfGradeBadge(op.rf_grade,b);
          const danger=state.querySelector('[data-rf-reason="rf_danger"] strong');
          if(gradeBadge&&danger&&gradeBadge.textContent===danger.textContent)danger.replaceWith(gradeBadge);
          else if(gradeBadge)state.append(gradeBadge);
          const newRf=apCountsCurrent(data,review)&&operatorNewRfBadge(op.new_issue,data);
          if(newRf)state.append(newRf);
          const name=el("span",null,"operator-ap-name");name.append(b);
          apOwnerIfDuplicate(name,ap);
          const matchLabel={client:"임시 단말 ID",ssid:"SSID",bssid:"BSSID"}[ap.search_match];
          if(matchLabel)name.append(el("small",matchLabel+" 일치","ap-search-hit"));
          attachQuickPreview(name,b,ap.ap_name,()=>{
            const ref=op.client_reference, at=ref?.observed_at, stamp=op.oldest_observed_at;
            const measured=previewCurrent(data,at);
            const currentRF=previewCurrent(data,stamp);
            const fields=[
              ["위치 별칭",previewText(ap.location,ap.ap_group?"미등록 · AP 그룹 "+previewText(ap.ap_group):"미등록")],
              ["현장 메모",operatorApContextUsable()?previewText(operatorNoteValue(apNotes,ap.operator_note_id,ap.maintenance_id)):"미등록"],
              ["Radio 최대 단말 (고유 합계 아님)",measured?previewCount(ref.clients):"미측정"],
              ["상태 근거",currentRF?
                previewText(b.getAttribute("aria-description"),"기준선 판단 보류 · 관측 근거 부족"):
                "기준선 판단 보류 · 최신 관측 미확인"]
            ];
            const expires=Math.min(measured?at+120:Infinity,currentRF?stamp+120:Infinity);
            if(Number.isFinite(expires))fields.maxAgeMs=expires*1000-Date.now();
            return fields;
          });
          {
            const choose=el("input");
            choose.type="checkbox";
            choose.awqmLiveHost=true;
            choose.checked=apSelection.has(ap.id);
            choose.dataset.apStatisticsCheckbox="true";
            choose.dataset.focusKey="ap-statistics-"+ap.id;
            choose.setAttribute("aria-label",ap.ap_name+" 선택");
            choose.onchange=()=>{
              if(choose.checked)apSelection.add(ap.id);else apSelection.delete(ap.id);
              selectionBar.updateSelection();
            };
            name.prepend(choose);
          }
          const locationAlias=desktopHost?ap.location:ap.operator_location_alias;
          if(typeof locationAlias==="string"&&locationAlias){
            const alias=el("span",(desktopHost?"위치 별칭: ":"내 위치 별칭: ")+locationAlias,"obs-note ap-location-alias");
            alias.title="화면 표시 전용 · 장비 이름은 그대로입니다.";
            name.append(alias);
          }
          if(ap.factory_name===true){
            const label=el("span","기본 이름","status-badge");
            label.title="AP 이름이 확인된 장비의 MAC 주소와 같아요. 장애나 설정 오류 판정은 아닙니다.";
            name.append(label);
          }
          const ownerMove=apWlcMoveBadge(ap.wlc_move_reference);
          if(ownerMove)name.append(ownerMove);
          const surge=apClientSurgeBadge(ap.client_surge_reference);
          if(surge)name.append(surge);
          const loss=apLossCountBadge(ap.loss_reference);
          if(loss)name.append(loss);
          const intermittent=apIntermittentBadge(ap.intermittent_reference);
          if(intermittent)name.append(intermittent);
          hangPanel.rowStatus(state,ap.hang_status);
          const memo=operatorApNoteBadge(ap.operator_note_id,ap.maintenance_id);
          if(memo)name.append(memo);
          if(ap.interest_group_id&&ap.anchor_radio_id)name.prepend(operatorPinButton(ap.interest_group_id,ap.anchor_radio_id));
          let clientDisplay=dom.apClientTotal(op,{current:apCountsCurrent(data,review)});
          if(ap.prior_client_total&&Number.isInteger(ap.prior_client_total.count)){
            const wrap=el("div",null,"ap-client-cell");
            wrap.append(clientDisplay,el("small","직전 관측 "+ap.prior_client_total.count+"대 · "+kst(ap.prior_client_total.observed_at),"obs-note"));
            clientDisplay=wrap;
          }
          const selectedBand=searching()||!apCountsCurrent(data,review)?"":obsHubState.band;
          const bandClients=op.clients_by_band?.[selectedBand];
          if(data.available===true&&data.paused===false&&
             ["2.4GHz","5GHz","6GHz"].includes(selectedBand)&&
             ["confirmed","radio_sum"].includes(op.client_total?.state)&&
             Number.isSafeInteger(bandClients)&&bandClients>=0&&
             Number.isSafeInteger(op.total_clients)&&bandClients<=op.total_clients){
            const wrap=el("div",null,"ap-client-cell");
            const bandLabel=el("small",selectedBand+" "+bandClients+"대");
            bandLabel.title="선택한 대역의 단말 수입니다. 위의 숫자는 AP 전체 단말 수입니다.";
            wrap.append(clientDisplay,bandLabel);clientDisplay=wrap;
          }
          const margin=apCountsCurrent(data,review)&&unified.apClientHeadroom(op.client_reference,data,false,undefined,uiViewPrefs.referenceThresholds);
          if(margin){
            const badge=el("span",margin.text,"ap-client-alert-badge");
            if(margin.tone)badge.dataset.tone=margin.tone;
            badge.dataset.apClientReferenceUntil=String(margin.expires);
            const peak=op.client_peak_radio;
            const identifiedPeak=["2.4GHz","5GHz","6GHz"].includes(peak?.band)&&
              Number.isInteger(peak.channel)&&peak.channel>0&&peak.channel<=233;
            const evidence=(identifiedPeak?peak.band+" · ch"+peak.channel+" · ":"Radio 최대 ")+op.client_reference.clients+"대";
            badge.textContent=margin.text+" · "+evidence;
            badge.title="선택 범위의 Radio 기준: "+evidence+" (AP 전체 합계 아님)";
            const wrap=el("div",null,"ap-client-cell");
            wrap.append(clientDisplay,badge);
            clientDisplay=wrap;
          }
          const rowsByRadio=dom.apRadioColumns(op.band_readings,{
            labelNode:label=>markOperatorMatch(null,label,obsHubState.q,true),
            metricNode:(value,kind)=>unified.radioMetric(value,kind,
              data.available===true&&data.paused===false,null,null,uiViewPrefs.referenceThresholds)
          });
          const legacyMaximum=(kind,decorated)=>{
            const wrap=el("div",null,"ap-radio-legacy-maximum");
            wrap.append(decorated,el("small"," · 범위 내 최대값","obs-note"));
            if(kind==="utilization")wrap.title="이전 응답의 요약값이며 Radio별 값이 아닙니다.";
            return wrap;
          };
          const rfColumns=rowsByRadio??[
            markOperatorMatch(null,(op.band_channels||[]).join(", ")||"미확인",obsHubState.q,true),
            legacyMaximum("utilization",decoratePriorNormal(decorateRfTrend(decorateRadioDelta(
              unified.radioMetric(op.utilization,"utilization",data.available===true&&!data.paused,null,op.metric_availability?.utilization,uiViewPrefs.referenceThresholds),
              delta?.utilization,"%p"),trend?.utilization),priorNormal?.utilization,"%",data)),
            legacyMaximum("interference",unified.radioMetric(op.interference,"interference",data.available===true&&!data.paused,null,op.metric_availability?.interference))
          ];
          if(rowsByRadio?.[0] instanceof Node)state.append(readingDisclosure(ap,rowsByRadio));
          return [name,state,clientDisplay,(ap.controllers||[]).join(", ")||ap.controller,...rfColumns,
            ap.fresh_radio_count+" / "+ap.radio_count,
            attLbl,metaTxt,unified.observationTime(op.oldest_observed_at,data.available===true&&data.paused===false&&
              op.fresh_rows>0&&!partial&&op.oldest_observed_at<=data.published_at)];
        }), "obs-ap", rows.map(r=>r.id)
      );
      const columns=listing.querySelector("button.column-settings");
      if(columns)toolbar.prepend(columns);
      if(!areaData)listing.prepend(options);
      list.push(listing);
      list.push(renderObsPager(data.total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    }
    if(areaData){
      const region=el("div",null,"operator-ap-areas");
      const title=areaData.channel==null?"AP 이름 기준 구역 · RF 상태는 선택 범위의 참고값이며 실제 층·장애를 확정하지 않습니다.":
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
        const head=el("summary");
        const label=[group.label,group.controller,"전체 "+group.total+"대"].filter(Boolean).join(" · ");
        head.append(el("strong",label,"operator-area-title"));
        const counts=group.rf_counts, summary=el("span",null,"operator-area-rf-counts");
        if(counts){
          for(const [key,text,tone] of [["normal","양호","good"],["watch","주의","warn"],
              ["congestion","혼잡","bad"],["unknown","판단 불가",""]]){
            if(!Number.isSafeInteger(counts[key])||counts[key]<0)continue;
            const chip=el("span",text+" "+counts[key]+"대","operator-area-rf-count");
            if(tone&&counts[key]>0)chip.dataset.tone=tone;
            summary.append(chip);
          }
          head.append(summary);
        }
        const top=unified.areaTopClientReference(group.top_client_reference,data);
        if(top){
          const line=el("span",top.text,"operator-area-top-client");
          line.dataset.apClientReferenceUntil=String(top.expires);
          line.title="현재 선택 범위의 Radio별 단말 최댓값이며 AP 전체 단말 수가 아닙니다.";
          head.append(line);
        }
        head.dataset.focusKey="operator-area-"+group.id;
        if(group.attention>0)head.dataset.attention="true";
        box.open=active&&!obsHubState.areaCollapsed;
        head.onclick=ev=>{
          if(active){
            obsHubState.areaPicked=true;syncPrivateAreaBookmark(group);
            obsHubState.areaCollapsed=box.open;return;
          }
          ev.preventDefault();
          obsHubState.areaId=group.id;obsHubState.areaPicked=true;obsHubState.areaCollapsed=false;obsHubState.page=1;
          syncPrivateAreaBookmark(group);
          loadObsTab();
        };
        box.append(head);
        if(active){
          if(group.controller&&areaData.channel==null){
            const trend=el("button","구역 전체 단말 추이 보기");
            trend.type="button";
            trend.onclick=()=>void openOperatorFloorClients(group);
            const weekly=el("button","이번 주·지난주 구역 증감 순위");
            weekly.type="button";
            weekly.onclick=()=>void openOperatorFloorClients(group,true);
            box.append(trend,weekly);
          }
          box.append(...list);
        }
        region.append(box);
      }
      out.push(region);
    }else out.push(...list);
    out.push(...basis,renderInventorySummary(data));
    target.replaceChildren(...out);
  }

  function renderObsApRadiosBody(target,data){
    const out=[];
    const hangCoverage=hangPanel.coverageNotice?.(data.hang_observation);
    if(hangCoverage)out.push(hangCoverage);
    out.push(el("p",(desktopHost?"설치 위치는 물리 AP 상세에서 등록합니다. ":"")+"전체 Radio 비교입니다. 각 Radio를 선택하면 시계열 이력(원본·5분·1시간·CSV/HTML)·동일 물리 AP·RF Neighbor·수동 정밀 예약으로 이동합니다.","obs-legacy-note"));
    const goCluster=el("button","RF 클러스터 분석 탭 열기");
    goCluster.type="button";
    goCluster.onclick=()=>{
      obsHubState.tab="rf-cluster";
      clearDetail();
      renderObservationsHub($("content"));
    };
    out.at(-1).append(" ",goCluster);
    if(desktopHost){
      const searchSsids=el("button","SSID·BSSID 검색 열기");
      searchSsids.type="button";
      searchSsids.onclick=()=>$("ap-mode-ssids")?.click();
      out.at(-1).append(" ",searchSsids);
    }
    const rows=data.rows||[];
    if(rows.length){
      out.push(observationTable(
        ["AP명","WLC","대역 / 채널","채널","채널 사용률 (%)","간섭률 (%)","NF dBm","연결 단말 수","관측 상태","기준선 참고","품질 검증 / 점수","위험 관측","관측 시각 KST","설치 위치"],
        rows.map(r=>{
          const b=el("button",r.ap_name);
          b.dataset.focusKey="radio-"+r.id;
          markOperatorMatch(b,r.ap_name,obsHubState.q,false,true);
          b.addEventListener("click",()=>openRadio(r.id));
          const cell=el("div");cell.append(b);
          if(desktopHost && r.ap_token && ["5GHz","2.4GHz"].includes(r.band)){
            const starred=Boolean(r.focus_id), star=el("button",starred?"집중 관측 종료":"집중 관측 시작");
            star.type="button";star.dataset.focusKey="focus-"+r.id;
            star.setAttribute("aria-label",r.ap_name+" "+star.textContent);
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
          if(r.incident_id&&!r.retained_radio){
            const incBtn=el("button","위험 이력");
            incBtn.addEventListener("click",()=>openIncident(r.incident_id));
            cell.append(incBtn);
          }
          const obsText=unified?.radioObservationText?unified.radioObservationText(r):(r.freshness==="observed"?"최근 관측":"오래됨");
          const attText=unified?.radioAttestationText?unified.radioAttestationText(r):"현장 미검증";
          const refText=r.observation_attention?(unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status):"미확인";
          const riskText=r.risk_status==="UNKNOWN"?"미확인":(radioPolicyLabels[r.risk_status]||r.risk_status);
          const ref = r.observation_attention;
          const current = !r.retained_radio && r.display_fresh === true && ref?.status !== "unavailable";
          const badge=unified.radioReferenceBadge(current ? ref?.status : null,
            ({danger:"위험 참고",watch:"주의 참고",normal_reference:"기준선 이내(참고)"})[ref?.status]||"기준선 미확인");
          const status=el("div",obsText,"radio-default-status");
          status.append(badge);
          const newRf=current?operatorNewRfBadge(r.operator_new_issue,data):null;
          if(newRf)status.append(newRf);
          if(r.retained_radio)status.append(el("small","직전 수집값 (실시간 아님)"));
          const duration=r.operator_threshold_duration;
          const metricLabel=({utilization:"사용률",interference:"간섭률",noise:"잡음"})[duration?.metric];
          if(current&&metricLabel&&["watch","danger"].includes(duration?.level)&&
             Number.isSafeInteger(duration.seconds)&&duration.seconds>0){
            const sec=duration.seconds;
            const elapsed=sec<60?sec+"초째":sec<3600?Math.floor(sec/60)+"분째":
              Math.floor(sec/3600)+"시간 "+Math.floor(sec%3600/60)+"분째";
            const dwell=el("small",metricLabel+" 기준 초과 "+elapsed,"operator-threshold-duration");
            dwell.dataset.radioDuration="true";
            dwell.title="동일 Radio에서 연속 확인된 첫 관측과 마지막 관측 사이의 시간입니다. 현재까지의 실제 장애 시간이 아닙니다.";
            status.append(dwell);
          }
          hangPanel.rowStatus(status,r.hang_status);
          const channel=r.channel == null ? (r.band || "미확인") : (r.band || "대역 미확인")+" / "+r.channel;
          const delta=current?r.operator_delta:null;
          const trend=current?r.operator_trend:null;
          const priorNormal=current&&!r.retained_radio?r.operator_prior_normal:null;
          const prior=r.retained_radio;
          const numeric=(key,bar)=>prior
            ?(prior[key]==null?"미측정":String(prior[key])+" (이전)")
            :unified.radioMetric(r[key],key,bar,r,undefined,uiViewPrefs.referenceThresholds);
          const clientCell=decorateRfTrend(decorateRadioDelta(numeric("clients",false),delta?.clients,"대"),trend?.clients);
          const crowd=unified.radioClientCrowding(r,data,false,undefined,uiViewPrefs.referenceThresholds);
          let shownClients=decoratePriorNormal(clientCell,priorNormal?.clients,"대",data);
          if(crowd){
            const clientBadge=el("span",crowd.text,"radio-reference-badge");
            clientBadge.dataset.tone=crowd.tone;
            clientBadge.dataset.radioCrowd="true";
            const limits=unified.operatorReferenceThresholds(uiViewPrefs.referenceThresholds);
            clientBadge.title="이 Radio의 동시 관측 단말이 화면 기준("+limits.clientWatch+
              "대 주의 / "+limits.clientDanger+"대 과밀)에 도달했습니다. AP 전체 단말 수나 장애 판정이 아닙니다.";
            const combined=el("span",null,"radio-default-status");
            combined.append(shownClients,clientBadge);
            shownClients=combined;
          }
          return [cell,r.controller,markOperatorMatch(null,channel,obsHubState.q,true),r.channel??"미측정",
            decoratePriorNormal(decorateRfTrend(decorateRadioDelta(numeric("utilization",current),delta?.utilization,"%p"),trend?.utilization),
              priorNormal?.utilization,"%",data),
            numeric("interference",current),numeric("noise",false),
            shownClients,
            status,r.retained_radio?"현재 기준선 평가 없음":refText,
            r.retained_radio?"현재 품질 평가 없음":attText+(r.quality_score!=null?" ("+r.quality_score+")":""),
            r.retained_radio?"미확인":riskText,unified.observationTime(r.observed_at,data.available===true&&data.paused===false&&
              !r.retained_radio&&r.display_fresh===true&&r.observation_status==="observed"&&r.observed_at<=data.published_at),
            r.location||"미등록"];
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
      open.dataset.focusKey="bss-capture-"+warning.controller;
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
    }
    target.replaceChildren(...out);
  }

  function renderObsClientsBody(target,data){
    const out=[];
    const cap=data.capability_disclosure||{};
    const notes=el("div",null,"obs-client-scope");
    notes.append(el("p",cap.general_association?.scope||"고유 활성 단말 집계 · 원시 MAC 비노출","obs-note"));
    if(cap.association_history?.permitted&&!desktopHost){
      const adminBtn=el("button","운영 관리에서 단말 MAC 로밍 이력 조회");
      adminBtn.addEventListener("click",()=>navigate("admin"));
      notes.append(adminBtn);
    }else notes.append(el("p",cap.association_history?.note||"로밍 이력은 서비스 관리자 인증이 필요합니다.","obs-note"));
    out.push(notes);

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
      att.enabled?diagnosticNote("client-observation","임시 관측 · 현장 미검증 · 원인 미확정","계산 기준과 미저장 항목",
        "AP 정밀 조회의 임시 단말 관측입니다. 임시 관측은 DB에 저장하지 않으며 MAC·SSID 원문도 표시하지 않습니다. 품질은 Health·ACK SNR 기반 부분 점수이며 Station Stats는 유효한 통계 구간에서 성공 프레임 중 재시도 비율만 표시합니다. Airtime은 미확인입니다. RF03은 동시간대 재시도·비교 단말 저하 후보입니다.",
        noteIsOpen(target,"client-observation")):el("p","단말 상세 수집 비활성 · "+(cap.attested_health_snr?.scope||"AP 정밀 조회 승인 필요"),"obs-note"),
      el("p","구간 재시도율 · "+(cap.station_retry_stats?.enabled?"유효한 두 표본 필요":"산출 불가 · Station Stats 미수집")+
        " · "+(cap.client_airtime?.note||"단말별 Airtime 미지원"),"obs-note")
    );
    if(!att.rows?.length){
      if(att.enabled)out.push(el("p","수집 조건 충족 시 자동 조회하며 미관측을 정상으로 판단하지 않습니다."));
    }else{
      const txActivity={successful_tx_observed:"증가 관측",no_successful_tx_increase:"성공 Tx 증가 없음"};
      out.push(observationTable(
        ["임시 단말 ID","AP","WLC","대역","Health %","ACK SNR dB","최근 PHY Mbps","부분 품질 점수","성공 Tx 관측","성공 프레임 재시도 %","통계 구간","Airtime","간접 후보","비교 단말 저하","관측 시각 KST"],
        att.rows.map(r=>{
          const b=clientButton(r);
          b.dataset.focusKey="obs-client-"+r.id;
          return [b,r.ap_name,r.controller,r.band,r.health??"미확인",r.snr??"미확인",r.last_phy_rate??"미확인",
          clientScore(r),txActivity[r.station_tx_activity]||"미확인",
          stationRatio(r),stationInterval(r),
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

const incidentsHubState={tab:"current",toolsOpen:false,candidatePage:1,formalPage:1,candidateQuery:"",candidateBand:"",candidateMode:"all",targetKind:"wlc",targetId:"",targetLabel:"",resolution:"raw",hours:"24",endValue:"",autoRun:false,serial:0,reload:null};
function resetIncidentRFReview(){
  Object.assign(incidentsHubState,{candidatePage:1,candidateQuery:"",candidateBand:"",candidateMode:"all"});
}
const manualFindingLabels={danger:"위험 기준 도달",watch:"주의 기준 도달",incomplete:"일부 지표 미측정",normal_reference:"기준 이내",unmeasured:"저장된 측정값 없음",policy_unconfirmed:"당시 기준 미확인",partial:"일부 기록만 확인"};

function openManualInvestigation(spec={}){
  if(expired)return;
  if(spec.kind==="wlc"&&spec.id)syncControllerScope(spec.id);
  incidentsHubState.tab="manual";
  if(spec.kind)incidentsHubState.targetKind=spec.kind;
  if(spec.id!=null)incidentsHubState.targetId=spec.id;
  incidentsHubState.targetLabel=spec.label||"";
  incidentsHubState.reportTime=Boolean(spec.reportTime);
  incidentsHubState.autoRun=Boolean(spec.id)&&!spec.reportTime;
  clearDetail();
  navigate("incidents");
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
  const filters=el("form",null,"obs-hub-filters"), status=el("p"), actionStatus=el("p"), tableHost=el("div"), detailHost=el("div");
  status.setAttribute("role","status");
  // Action receipts are independent of the automatically refreshed list.
  actionStatus.setAttribute("role","status");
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
    focusPaneState.revision++;actionStatus.textContent="";detailHost.replaceChildren();load();
  };
  impact.addEventListener("change",()=>{
    focusPaneState.query=q.value.trim();focusPaneState.impact=impact.value;
    focusPaneState.page=1;focusPaneState.revision++;actionStatus.textContent="";detailHost.replaceChildren();load();
  });
  filters.append(searchLabel,impactLabel,search,resetBtn);
  filters.hidden=!ended;
  body.append(el("p",ended?"종료한 집중 관측과 증상·조치 기록입니다.":
    "AP 상세에서 집중 관측을 시작하세요. 연결이나 최근 관측을 확인할 수 없으면 기록만 남습니다.","obs-legacy-note"),
    filters,status,actionStatus,tableHost,detailHost);

  async function openEpisode(id, keep=false){
    if(expired||!body.isConnected)return;
    const rev=++focusPaneState.revision;
    focusPaneState.episode=id;
    if(!keep){actionStatus.textContent="";detailHost.replaceChildren(el("p","집중 관측 기록을 불러오는 중…"));}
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
      }else if(!ended)evidence.append(el("p","상세 수집이 시작되지 않았거나 중단되었습니다. 수집 상태를 확인한 뒤 집중 관측을 종료하고 다시 시작하세요."));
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
        edit.onclick=()=>{record.open=true;noteId=n.id;textBox.value=n.text;impactSel.value=n.impact||"";save.textContent="수정 저장";clear.hidden=false;textBox.focus();};
        notes.append(li);
      }
      // A write may complete after the operator opens another episode.
      // Only its owning card can change the current detail or action receipt.
      const currentEpisode=()=>!expired&&body.isConnected&&card.isConnected&&
        rev===focusPaneState.revision&&focusPaneState.episode===id;
      editor.onsubmit=async ev=>{
        ev.preventDefault();
        if(!currentEpisode())return;
        save.disabled=true;actionStatus.textContent="";
        try{
          await focusWrite("note",{id,text:textBox.value,impact:impactSel.value||null,note:noteId});
          if(currentEpisode())await openEpisode(id,true);
          else if(!expired&&body.isConnected)void load();
        }catch{if(currentEpisode())actionStatus.textContent="메모를 저장하지 못했습니다. 작성 내용은 유지했습니다.";}
        finally{save.disabled=false;}
      };
      const record=el("details",null,"field-record");
      record.append(el("summary","현장 기록"),editor);
      card.append(el("h5","신고·조치 메모"),notes,record);
      if(!ended){
        const close=el("button","집중 관측 종료");close.type="button";
        close.onclick=async()=>{
          if(!currentEpisode())return;
          if(textBox.value.trim() && !confirm("작성 중인 메모를 저장하지 않고 종료할까요?"))return;
          close.disabled=true;actionStatus.textContent="";
          try{
            await focusWrite("end",{id});
            if(currentEpisode()){
              focusPaneState.episode=null;
              detailHost.replaceChildren();
              actionStatus.textContent="종료 이력에 남겼습니다.";
            }
            if(!expired&&body.isConnected)await load();
          }catch{close.disabled=false;if(currentEpisode())actionStatus.textContent="종료 여부를 확인할 수 없습니다.";}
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
      if(incidentIndexState[ended?"history":"current"].notes)params.set("notes","1");
      if(ended){
        const {start,end}=incidentDateRange("history");params.set("start",start);params.set("end",end);
      }
      const result=await request("/api/ap-focus?"+params);
      if(expired||!body.isConnected||ticket!==serial)return;
      if(result.history_basis==="membership_unconfirmed"){
        tableHost.replaceChildren();detailHost.replaceChildren();
        status.textContent="당시 WLC 소속 미확인 · 종료된 집중 관측의 근거가 없습니다.";
        return;
      }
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
    focusPaneState.page=1;focusPaneState.revision++;actionStatus.textContent="";detailHost.replaceChildren();load();
  };
  incidentsHubState.reload=load; // updating rows does not replace a note draft or observation band.
  return load();
}

let operatorHourlyRequest=null, operatorHourlyManual=false;
function readHourlyBusinessHours(){
  const values=new URLSearchParams(location.search).getAll("biz_hours");
  return values.length===1&&values[0]==="1";
}
function hourlyBusinessHoursControl(){
  const toggle=el("input"), label=el("label","업무시간만 (평일 08:00~17:00 KST) ");
  toggle.type="checkbox";toggle.checked=readHourlyBusinessHours();
  toggle.onchange=()=>{
    if(expired||view!=="overview")return;
    const url=new URL(location.href);
    if(toggle.checked)url.searchParams.set("biz_hours","1");
    else url.searchParams.delete("biz_hours");
    history.replaceState(history.state,"",url.pathname+url.search+url.hash);
    operatorHourlyRequest=null;operatorHourlyManual=true;
    const host=toggle.closest("[data-hourly-choice]");
    if(host?.isConnected)host.replaceWith(operatorHourlyPanel());
  };
  label.append(toggle);
  return label;
}

function operatorHourlyParams(){
  const params=new URLSearchParams();
  for(const key of ["controller","cluster_group","band"]){
    if(boardFilters[key])params.set(key,boardFilters[key]);
  }
  if(readHourlyBusinessHours())params.set("biz_hours","1");
  return params;
}
let operatorDailyReportCurrent=null;
function openOperatorDailyReport(data,query,scope,generation,returnFocus){
  const report=unified.operatorDailyReport(data);
  const canOpen=()=>!expired&&!document.body.dataset.sessionPending&&view==="overview"&&
    sessionGeneration===generation&&operatorHourlyParams().toString()===query;
  if(!report||!canOpen()||document.querySelector("dialog[open]"))return;
  const dialog=el("dialog",null,"operator-daily-report"), headline=el("h2","AWQM 일일 무선 요약");
  dialog.id="operator-daily-report";headline.id="operator-daily-report-title";
  dialog.setAttribute("aria-labelledby",headline.id);
  const built=Math.floor(Date.now()/1000), checked=unified.operatorAbsoluteKst(built);
  dialog.append(headline,el("p","기준일: "+unified.operatorAbsoluteKst(report.day)+" · 작성 "+checked),
    el("p","집계 범위: "+scope.slice(0,128)+(query.includes("biz_hours=1")?" · 평일 08:00~17:00만":"")));
  const coverage=el("dl",null,"daily-report-coverage");
  for(const [label,value] of [["관측 시간",report.known],["기준 초과 관측 시간",report.known?report.flagged:null],
     ["현재까지 미측정·보류",report.missing],["집계 제외 시간",report.excluded]]){
    const summary=el("div");
    summary.append(el("dt",label),el("dd",value===null?"미확인":value+"시간"));
    coverage.append(summary);
  }
  dialog.append(coverage,el("p",report.peak?
    "참고 피크: "+unified.operatorAbsoluteKst(report.peak.start)+"부터 1시간 · 위험 "+report.peak.danger+
    "대 / 주의 "+report.peak.watch+"대 / 측정 "+report.peak.measured+"대":
    (report.known?"측정한 시간대에서 기준 초과 근거 없음":"측정 근거 없음 · 상태 확인 불가")));
  const hourValue=r=>r.state==="observed"?"측정 "+r.measured+" / 위험 "+r.danger+" / 주의 "+r.watch:
    ({future:"미도래",excluded:"집계 제외",capacity:"한도 초과·보류"}[r.state]||"미측정");
  const hourLabel=n=>String(n).padStart(2,"0")+":00";
  const rows=report.hours.slice(0,12).map((r,i)=>{
    const later=report.hours[i+12];
    return [hourLabel(r.hour),hourValue(r),hourLabel(later.hour),hourValue(later)];
  });
  const hourlyTable=table(["시각 (KST)","무선 품질 관측","시각 (KST)","무선 품질 관측"],rows,false);
  dialog.append(hourlyTable,el("p","현재 실행에서 보존한 RF 참고 관측입니다. AP 수는 시간대별 집계이며 합산하지 않습니다. 미측정은 정상이나 장애가 아니며, 기준 초과는 실제 장애 건수가 아닙니다.","obs-note"));
  const actions=el("div",null,"daily-report-actions"),print=el("button","인쇄 / PDF 저장"),close=el("button","닫기");
  print.type=close.type="button";
  const current=()=>canOpen()&&dialog.isConnected&&dialog.open&&
    Math.floor((Date.now()/1000+32400)/86400)===Math.floor((report.day+32400)/86400);
  print.onclick=()=>{
    if(current())window.print();
    else notice("집계 범위나 날짜가 바뀌었습니다. 일일 요약을 다시 열어 주세요.");
  };
  close.onclick=()=>dialog.close();
  actions.append(print,close);dialog.append(actions);
  operatorDailyReportCurrent=current;
  dialog.addEventListener("close",()=>{
    operatorDailyReportCurrent=null;
    delete document.body.dataset.dailyReportPrint;
    dialog.remove();
    if(!expired&&returnFocus.isConnected)returnFocus.focus({preventScroll:true});
  },{once:true});
  document.body.append(dialog);
  dialog.showModal();
}
function openOperatorHour(start,params,label){
  if(expired||!Number.isSafeInteger(start)||view!=="overview")return;
  incidentsHubState.hourly={start,params,label,generation:sessionGeneration,page:1};
  incidentsHubState.tab="hourly";
  navigate("incidents");
}
async function openOperatorRadioPeak(peak,scopeLabel,stillCurrent){
  if(!stillCurrent()||!Number.isSafeInteger(peak?.day)||!Number.isSafeInteger(peak.at)||
     (peak.day+32400)%86400!==0||peak.at<peak.day||peak.at>=peak.day+86400||
     Math.floor((Date.now()/1000+32400)/86400)*86400-32400!==peak.day||
     !unified.operatorApToken(peak.radio))return;
  const ticket={kind:"radio-peak",id:peak.radio};
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  const out=$("detailBody");
  const active=()=>stillCurrent()&&selected===ticket&&!expired;
  const status=el("p","최고 사용률을 기록한 Radio를 확인하고 있습니다.","obs-note");
  status.setAttribute("role","status");
  out.replaceChildren(el("h3","오늘 최고 채널 사용률"),el("p",scopeLabel,"obs-note"),status);
  try{
    const radio=await request("/api/radio?"+new URLSearchParams({id:peak.radio}));
    if(!active())return;
    if(radio?.id!==peak.radio||radio.controller!==peak.controller||radio.band!==peak.band||
       radio.freshness!=="observed"||!Number.isSafeInteger(radio.observed_at)||radio.observed_at<peak.at)
      throw Error("peak Radio scope changed");
    status.remove();
    const chart=focusedRadioHistoryPanel(radio,active);
    out.append(chart);
    await chart.show(peak.at,radio.ap_name+" · "+radio.band+" · "+radio.controller,"최고 사용률 전후 30분");
  }catch{
    if(active())status.textContent="최고 사용률을 기록한 Radio를 다시 확인할 수 없습니다.";
  }
}
async function openOperatorClientPeak(peak,query,scopeLabel,stillCurrent){
  if(!stillCurrent()||document.body.dataset.sessionPending||
     !Number.isSafeInteger(peak?.day)||!Number.isSafeInteger(peak.at)||
     (peak.day+32400)%86400!==0||peak.at<peak.day||peak.at>=peak.day+86400||
     Math.floor((Date.now()/1000+32400)/86400)*86400-32400!==peak.day)return;
  const ticket={kind:"client-peak",id:peak.at};
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  const out=$("detailBody"), start=peak.at-1800, end=peak.at+1800;
  const active=()=>stillCurrent()&&selected===ticket&&!expired&&!document.body.dataset.sessionPending;
  const pane=el("section",null,"client-peak-focus");
  const status=el("p","같은 범위의 단말 수 관측을 읽고 있습니다.","obs-note");
  status.setAttribute("role","status");
  pane.append(el("h3","최다 단말 전후 30분"),el("p",scopeLabel,"obs-note"),
    el("p",unified.operatorAbsoluteKst(start)+" ~ "+unified.operatorAbsoluteKst(end)+" (종료 미포함)","obs-note"),status);
  out.replaceChildren(pane);
  const q=new URLSearchParams(query);
  q.set("client_focus_at",String(peak.at));
  try{
    const data=(await request("/api/rf/hourly?"+q))?.client_focus;
    if(!active())return;
    if(data?.at!==peak.at||data.start!==start||data.end!==end||data.bucket_seconds!==300||
       data.controllers!==peak.controllers||!Array.isArray(data.points)||data.points.length>13||
       !data.points.every((point,i)=>Number.isSafeInteger(point?.at)&&point.at>=start&&point.at<end&&
         (!i||point.at>data.points[i-1].at)&&Number.isSafeInteger(point.clients)&&point.clients>=0)||
       !data.points.some(p=>p.at===peak.at&&p.clients===peak.clients))
      throw Error("client peak scope changed");
    const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 360 110");
    svg.setAttribute("role","img");
    svg.setAttribute("aria-label","고유 단말 수 관측점. 미측정 구간은 비어 있습니다.");
    const shape=(tag,attrs,text)=>{
      const part=document.createElementNS(ns,tag);
      for(const [key,value] of Object.entries(attrs))part.setAttribute(key,String(value));
      if(text!==undefined)part.textContent=text;
      svg.append(part);
    };
    shape("line",{x1:45,y1:85,x2:346,y2:85,stroke:"currentColor",opacity:0.45});
    shape("line",{x1:195.5,y1:12,x2:195.5,y2:85,stroke:"currentColor","stroke-dasharray":"3 3",opacity:0.45});
    shape("text",{x:42,y:85,fill:"currentColor","text-anchor":"end","font-size":10},"0");
    if(peak.clients)shape("text",{x:42,y:19,fill:"currentColor","text-anchor":"end","font-size":10},String(peak.clients));
    for(const [x,label] of [[45,"−30분"],[195.5,"최고점"],[346,"+30분"]])
      shape("text",{x,y:104,fill:"currentColor","text-anchor":"middle","font-size":10},label);
    for(const point of data.points)
      shape("circle",{cx:45+301*(point.at-start)/3600,cy:85-68*point.clients/Math.max(1,peak.clients),
        r:point.at===peak.at?5:3,fill:"currentColor"});
    const rows=el("details");
    rows.append(el("summary","관측값 표 보기"),table(["관측 시각","고유 단말 수"],
      data.points.map(p=>[unified.operatorAbsoluteKst(p.at),p.clients+"대"]),false));
    status.textContent="5분 구간별 실제 관측 최댓값입니다. 현재 실행·오늘 범위만 표시하며, 미측정 구간을 0으로 처리하거나 잇지 않습니다.";
    const chart=el("div",null,"history-chart");
    chart.append(svg);pane.append(chart,rows);
  }catch{
    if(active())status.textContent="현재 범위의 최고점이 바뀌었거나 관측을 확인할 수 없습니다. 시간대별 화면을 다시 열어 주세요.";
  }
}
function attachOperatorClientComparison(panel,query,scope,stillCurrent){
  const badge=panel.querySelector(".operator-daily-peaks");
  if(!badge)return;
  const trigger=el("button","최근 30일 단말 최고치 비교"),out=el("section",null,"obs-note");
  const status=el("p"),summary=el("div");
  trigger.type="button";trigger.awqmLiveHost=true;out.awqmLiveHost=true;
  out.id="operator-client-peak-comparison";out.hidden=true;status.setAttribute("role","status");
  out.append(status,summary);
  badge.append(document.createTextNode(" "),trigger);badge.after(out);
  trigger.onclick=async()=>{
    const active=()=>!expired&&!document.body.dataset.sessionPending&&out.isConnected&&stillCurrent();
    if(trigger.disabled||!active())return;
    trigger.disabled=true;out.hidden=false;summary.replaceChildren();status.textContent="같은 범위의 단말 기록을 확인 중입니다.";
    const q=new URLSearchParams(query);q.set("client_peak_days","30");
    try{
      const payload=await request("/api/rf/hourly?"+q);
      if(!active())return;
      const d=payload?.client_peak_comparison;
      if(d===null){status.textContent="이 범위에는 확인된 고유 단말 비교 기록이 없습니다.";return;}
      const integer=(n,lo,hi)=>Number.isSafeInteger(n)&&n>=lo&&n<=hi;
      if(d?.basis!=="same_scope_runtime"||!integer(d.start,1,253402268400)||!integer(d.end,d.start,253402268400)||
         d.end-d.start!==30*86400||(d.end+32400)%86400!==0||d.business_hours!==q.has("biz_hours")||
         !integer(d.eligible_days,0,30)||!integer(d.observed_days,0,d.eligible_days)||!integer(d.controllers,1,64))
        throw Error("client comparison scope mismatch");
      const peak=(row,lo,hi)=>row===null||integer(row?.clients,0,Number.MAX_SAFE_INTEGER)&&row.controllers===d.controllers&&
        integer(row.at,lo,hi-1)&&integer(row.newest_at,row.at,Math.min(row.at+45,hi-1));
      if(!peak(d.today,d.end,d.end+86400)||!peak(d.reference,d.start,d.end)||
         Boolean(d.reference)!==Boolean(d.observed_days)||
         d.delta!==(d.today&&d.reference?d.today.clients-d.reference.clients:null))throw Error("client comparison value mismatch");
      const date=t=>unified.operatorAbsoluteKst(t);
      const display=v=>v?unified.measure(v.clients)+"대 · "+date(v.at):"미측정";
      status.textContent=scope+" · 관측 "+d.observed_days+"/"+d.eligible_days+"일"+(d.business_hours?" · 평일 08:00~17:00 KST":"");
      summary.append(el("p","오늘 "+display(d.today)),el("p","이전 30일 관측 최고 "+display(d.reference)),
        el("p",d.delta===null?"같은 범위의 값이 모두 확인될 때만 차이를 표시합니다.":
          "오늘 − 이전 관측 최고: "+(d.delta>0?"+":"")+unified.measure(d.delta)+"대"),
        el("p",date(d.start)+" ~ "+date(d.end)+" (종료 제외) · 현재 수집기 실행·같은 구성의 기록만 비교합니다. 미측정일은 0대가 아닙니다."));
    }catch{if(active())status.textContent="같은 범위의 단말 기록을 확인할 수 없습니다.";}
    finally{if(active())trigger.disabled=false;}
  };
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
      entry.at&&(now-entry.at<30000&&!manual)))return entry.element;
  const host=entry?.key===key?entry.element:el("div");
  host.awqmRowKey="hourly-"+key;
  host.awqmLiveHost=true;
  host.dataset.hourlyChoice="";
  let paint=0;
  const activeScope=()=>!expired&&generation===sessionGeneration&&view==="overview"&&
    epoch===displayEpoch&&operatorHourlyParams().toString()===query;
  const render=data=>{
    const painted=++paint;
    const draft=el("div"), strip=unified.operatorHourlyStrip(data,start=>openOperatorHour(start,query,scope),peak=>{
      if(host.isConnected&&paint===painted&&activeScope())void openOperatorRadioPeak(peak,scope,activeScope);
    },peak=>{
      if(host.isConnected&&paint===painted&&activeScope())void openOperatorClientPeak(peak,query,scope,activeScope);
    });
    strip.insertBefore(el("p",scope,"obs-note"),strip.children[1]||null);
    strip.insertBefore(hourlyBusinessHoursControl(),strip.children[1]||null);
    if(data?.peak_clients_scope_unsupported===false)
      attachOperatorClientComparison(strip,query,scope,()=>paint===painted&&activeScope());
    if(unified.operatorDailyReport(data)){
      const report=el("button","일일 요약 보고서");report.type="button";
      report.awqmRefreshAction=true;
      report.onclick=event=>openOperatorDailyReport(data,query,scope,generation,event.currentTarget);
      strip.append(report);
    }
    draft.append(strip);
    dom.patchChildren(host,draft);
  };
  render(entry?.key===key?entry.data:null);
  if(document.hidden)return host;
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
    renderApRecords();
  };
  const heading=el("h4",title), status=el("p","선택한 시간대의 RF 참고 관측 조회 중");
  status.setAttribute("role","status");
  body.replaceChildren(heading,el("p",selection.label,"obs-note"),leave,status);
  incidentsHubState.reload=()=>renderOperatorHourlyHistory(body,selection);
  const q=new URLSearchParams(selection.params);
  q.set("start",selection.start);q.set("page",selection.page);
  try{
    const data=await request("/api/rf/hourly?"+q);
    if(expired||!listView(view)||serial!==incidentsHubState.serial||!body.isConnected||
      selection.generation!==sessionGeneration||data.start!==selection.start||data.end!==selection.start+3600)return;
    status.textContent=data.state==="excluded"?"업무시간 필터에서 제외된 시간입니다.":
      data.state==="capacity"?"관측 한도 초과로 이 시간은 확인할 수 없습니다.":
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

const rfAcknowledgments=new Map();
let rfAcknowledgmentGeneration=-1;
function rfAcknowledgment(item,published,tone,panel){
  const key=item?.ack_key,id=item?.id,now=Date.now()/1000;
  const valid=()=>Number.isSafeInteger(published)&&published<=Date.now()/1000&&Date.now()/1000<=published+20;
  if(expired||!unified.operatorApToken(key)||!unified.operatorApToken(id)||
     !["watch","danger"].includes(item.status)||!Number.isFinite(now)||!valid())return null;
  const generation=sessionGeneration;
  if(rfAcknowledgmentGeneration!==generation){
    rfAcknowledgments.clear();
    rfAcknowledgmentGeneration=generation;
  }
  if(rfAcknowledgments.has(id)&&rfAcknowledgments.get(id)!==key)rfAcknowledgments.delete(id);
  const wrap=el("label",null,"rf-ack-toggle");
  wrap.dataset.rfAckKey=key;
  wrap.dataset.rfAckUntil=String(published+20);
  const check=el("input");
  check.type="checkbox";
  check.dataset.focusKey="rf-ack-"+panel+"-"+id;
  check.setAttribute("aria-label",(item.ap_name||"Radio")+" 경고 확인함");
  wrap.title="이 탭의 강조 표시만 줄입니다. 경고와 알림, 장애 이력은 그대로입니다.";
  wrap.append(check,document.createTextNode(" 확인함"));
  wrap.syncRfAck=()=>{
    const checked=rfAcknowledgments.get(id)===key&&valid()&&generation===sessionGeneration;
    check.checked=checked;
    tone.classList.toggle("rf-ack-muted",checked);
  };
  wrap.expireRfAck=()=>{tone.classList.remove("rf-ack-muted");wrap.remove();};
  check.onchange=()=>{
    if(expired||generation!==sessionGeneration||!valid()||!wrap.isConnected){wrap.expireRfAck();return;}
    if(check.checked){
      if(rfAcknowledgments.size>=128&&!rfAcknowledgments.has(id))
        rfAcknowledgments.delete(rfAcknowledgments.keys().next().value);
      rfAcknowledgments.set(id,key);
    }else rfAcknowledgments.delete(id);
    for(const control of $("content").querySelectorAll("[data-rf-ack-key]"))control.syncRfAck?.();
  };
  wrap.syncRfAck();
  return wrap;
}

const incidentIndexState={
  current:{kind:"all",page:1,q:"",notes:false,focus:false,confirmedOnly:false,workflow:"all",exactCase:null,nocCohort:null},
  history:{kind:"all",page:1,q:"",notes:false,days:30,end:"",workflow:""}
};
function incidentScopeParams(params){
  if(boardFilters.controller)params.set("controller",boardFilters.controller);
  if(typeof applyObservationScope==="function")applyObservationScope(params);
  return params;
}
function incidentDateRange(section){
  const filters=incidentIndexState[section];
  const end=filters.end?Date.parse(filters.end+"+09:00")/1000:Math.floor(Date.now()/1000)+1;
  // NOC counts current cases over its 366-day lookup window.
  const days=section==="current"&&filters.nocCohort?366:(filters.days||365);
  return {start:Math.max(0,end-days*86400),end};
}
// AP counts can grow above a control the operator has already reached.
// Measure at the moment the AP response is applied.
function captureInvestigationAnchor(root){
  const node=root?.querySelector("#incident-investigation-tools > summary");
  if(!node?.isConnected)return null;
  // The disclosure can already be visible near the bottom at scrollY=0.
  // Preserve that real on-screen position when a delayed index inserts
  // rows above; zero scroll is not evidence of an invisible control.
  const rect=node.getBoundingClientRect();
  // A partially clipped disclosure is still usable. Fractional CSS
  // pixels at Windows scaling/forced colors must not drop its anchor.
  const top=Math.max(0,rect.top),bottom=Math.min(innerHeight,rect.bottom);
  const left=Math.max(0,rect.left),right=Math.min(innerWidth,rect.right);
  if(bottom-top<4||right-left<4)return null;
  const hit=document.elementFromPoint((left+right)/2,(top+bottom)/2);
  return node.contains(hit)?{node,top:rect.top}:null;
}
function restoreInvestigationAnchor(anchor){
  if(!anchor?.node.isConnected)return;
  const delta=anchor.node.getBoundingClientRect().top-anchor.top;
  if(Math.abs(delta)>1)window.scrollBy({left:0,top:delta,behavior:"instant"});
}
function incidentIndex(section,openPanel){
  const state=incidentIndexState[section], history=section==="history";
  const box=el("section",null,"inc-section incident-index");
  box.id="incident-index";
  const form=el("form",null,"panel-tools");
  const types=el("div",null,"obs-radio-quick");
  types.setAttribute("role","group");
  types.setAttribute("aria-label","사건 유형");
  function recordState(source,value){
    if(source==="hang_v15")return window.AwqmV15Panels.reportState(value);
    if(source==="hang")return hangPanel.label(value);
    return ({open:"진행 중",closed:"종료",HELD:"보류",UNCONFIRMED:"미확인"})[value]||value;
  }
  const typeNames={all:"전체",hang:"AP 통신 정지 의심(Hang)",availability:"연결 끊김·재부팅",rf:"무선 품질 이상"};
  const sources={hang:"AP 통신 정지 의심 기록",hang_v15:"통신 정지 신고·조사",availability:"AP 가용성",
    rf:"RF 정책 위험",reboot:"수동 재부팅",focus:"집중 관측"};
  const status=el("p",null,"obs-note"), results=el("div"), action=el("div");
  const workflowGroup=el("div",null,"panel-tools incident-workflow");
  workflowGroup.setAttribute("role","group");
  workflowGroup.setAttribute("aria-label","현재 사건 처리 단계");
  const workflowLabels={all:"현재 사건",action_needed:"조치 필요",working:"조치 중",
    recovery_pending:"복구 확인 대기",held:"보류·예외"};
  const stageButtons=new Map();
  const stageLabel=el("p",null,"obs-note");
  if(!history)for(const [key,label] of Object.entries(workflowLabels)){
    const b=el("button",label+" 미확인");b.type="button";b.disabled=true;
    b.onclick=()=>{state.workflow=key;state.page=1;state.exactCase=null;void load();};
    b.setAttribute("aria-pressed",String((state.workflow||"all")===key));
    stageButtons.set(key,b);workflowGroup.append(b);
  }
  function showWorkflow(data){
    const totals=data?.workflow_summary;
    for(const [key,b] of stageButtons){
      const value=totals?.[key==="all"?"total":key];
      b.textContent=workflowLabels[key]+" "+(Number.isSafeInteger(value)?
        (data.complete?value+"건":"확인 "+value+"건 · 전체 미확인"):"미확인");
      b.disabled=!Number.isSafeInteger(value);
      b.setAttribute("aria-pressed",String((state.workflow||"all")===key));
    }
    stageLabel.textContent=totals?
      "서비스 영향 확인 "+totals.impact_confirmed+"건 · 식별 AP "+totals.confirmed_aps+"대"+
      (totals.unidentified_impact?" · AP 연결 미확인 "+totals.unidentified_impact+"건":"")+
      (data.complete?"":state.nocCohort&&!data.failed?.length?" · NOC 선택 범위 집계":" · 일부 출처만 집계"):"처리 단계 전체 건수 미확인";
  }
  status.setAttribute("role","status");
  const button=(label,fn)=>{
    const b=el("button",label);b.type="button";b.onclick=fn;return b;
  };
  const field=(label,node)=>{
    const wrap=el("label",label);wrap.append(node);return wrap;
  };
  for(const [kind,label] of Object.entries(typeNames)){
    const b=button(label,()=>{
      state.kind=kind;
      for(const control of types.children)
        control.setAttribute("aria-pressed",String(control.dataset.caseKind===kind));
      apply();
    });
    b.dataset.caseKind=kind;
    b.setAttribute("aria-pressed",String(state.kind===kind));
    types.append(b);
  }
  form.append(types);
  if(!history&&state.nocCohort){
    const scopeNote=el("div",null,"panel-tools");
    scopeNote.append(el("strong","NOC 선택 범위 · "+(state.nocCohort.band||"현재 관제 범위")),
      button("NOC 범위 해제",()=>{state.nocCohort=null;state.page=1;openPanel("current");}));
    form.append(scopeNote);
  }
  if(history){
    const follow=button(state.workflow==="follow_up"?"전체 이력 보기":"종료된 사건에 남은 점검",()=>{
      state.workflow=state.workflow==="follow_up"?"":"follow_up";state.page=1;
      follow.textContent=state.workflow==="follow_up"?"전체 이력 보기":"종료된 사건에 남은 점검";
      follow.setAttribute("aria-pressed",String(state.workflow==="follow_up"));
      void load();
    });
    follow.id="incident-closed-followup";follow.setAttribute("aria-pressed",String(state.workflow==="follow_up"));
    form.append(follow);
  }else{
    const follow=button("종료된 사건에 남은 점검",()=>{
      Object.assign(incidentIndexState.history,{workflow:"follow_up",kind:state.kind,q:state.q,
        notes:state.notes,days:365,end:"",page:1});
      openPanel("history");
    });
    follow.id="incident-open-followup";form.append(follow);
  }
  if(!history){
    const mode=el("div",null,"panel-tools");
    if(state.confirmedOnly)mode.append(el("strong","장애 AP · 서비스 영향 확인 기록"),
      button("전체 사건 보기",()=>{state.confirmedOnly=false;openPanel("current",true);}));
    else mode.append(button("서비스 영향 확인 사건만",()=>{
      state.confirmedOnly=true;state.page=1;state.workflow="all";state.exactCase=null;
      openPanel("current");
    }));
    form.append(mode);
  }
  const query=el("input");query.type="search";query.value=state.q;
  query.id="incident-index-query";query.maxLength=128;query.placeholder="AP명 · WLC · 사건 ID";
  form.append(field("대상 검색",query));
  const advanced=el("details",null,"incident-index-advanced");
  advanced.id="incident-index-advanced";
  const advancedLabel=el("summary");
  const advancedFields=el("div",null,"panel-tools");
  advanced.append(advancedLabel,advancedFields);
  function showAdvancedCount(){
    const active=[state.notes,state.focus,history&&state.days!==30,history&&state.end].filter(Boolean).length;
    advancedLabel.textContent=active?"상세 필터 ("+active+")":"상세 필터";
  }
  if(history){
    const days=selectOptions(["1","7","30","90","365"],{1:"1일",7:"7일",30:"30일",90:"90일",365:"365일"},String(state.days));
    days.onchange=()=>{state.days=Number(days.value);apply();};
    const end=el("input");end.type="datetime-local";end.value=state.end;
    end.onchange=()=>{
      if(!end.value||Date.parse(end.value+"+09:00")<=Date.now()+60000){state.end=end.value;apply();}
      else{end.value=state.end;notice("미래 시각은 조회할 수 없습니다.");}
    };
    advancedFields.append(field("이력 기간",days),field("종료 시각 KST (비우면 현재)",end));
  }
  for(const [key,title] of [["notes","메모 있음"],...(!history&&desktopHost?[["focus","집중 관측 중"]]:[])]){
    const filter=el("input");filter.type="checkbox";filter.checked=state[key];
    filter.onchange=()=>{state[key]=filter.checked;apply();};
    advancedFields.append(field(title,filter));
  }
  const go=el("button","사건 조회");go.type="submit";form.append(go,advanced);
  showAdvancedCount();
  form.onsubmit=event=>{event.preventDefault();apply();};
  function apply(){
    state.page=1;state.q=query.value.trim();state.exactCase=null;showAdvancedCount();void load();
    if(["history","focus","ended"].includes(incidentsHubState.tab))incidentsHubState.reload?.();
  }
  let ticket=0;
  async function load({background=false}={}){
    const interacting=()=>results.querySelector("details[open]")||box.contains(document.activeElement);
    if(background&&interacting())return;
    const serial=++ticket;
    // The as-of ledger reconstructs RF evidence only. Keep present-day
    // incident counts, attached actions and drafts out of that snapshot.
    if(history&&incidentsHubState.tab==="history"&&incidentCutoff!==null){
      form.hidden=true;
      status.textContent="과거 시점 조회 중 · 선택한 시각까지 보존된 RF 근거만 표시합니다.";
      results.replaceChildren();action.replaceChildren();
      return;
    }
    form.hidden=false;
    const active=()=>!expired&&serial===ticket&&box.isConnected&&listView(view);
    const p=incidentScopeParams(new URLSearchParams({section,kind:state.kind,page:String(state.page),...incidentDateRange(section)}));
    if(state.q)p.set("q",state.q);
    if(state.notes)p.set("notes","1");
    if(state.focus)p.set("focus","1");
    if(!history){
      if(state.nocCohort){
        p.set("noc_cohort","1");
        // Explicit empty controller prevents a prior AP-list filter from
        // narrowing a broad NOC cohort through applyObservationScope.
        p.set("controller",state.nocCohort.controller||"");
        for(const key of ["q","band","freshness","risk_status"])
          if(state.nocCohort[key])p.set("noc_"+key,state.nocCohort[key]);
      }
      if(state.confirmedOnly)p.set("impact","confirmed");
      p.set("workflow",state.workflow||"all");
    }else if(state.workflow==="follow_up")p.set("workflow","follow_up");
    const retry=button("사건 다시 조회",()=>load());
    if(!background){
      // Clear previous-filter rows before a user-requested query so a fast
      // interaction cannot operate on evidence from the previous result.
      action.replaceChildren();results.replaceChildren();
      status.textContent="사건 기록을 확인하는 중입니다.";
    }
    results.setAttribute("aria-busy","true");
    try{
      const data=await request("/api/incidents/cases?"+p);
      if(!active()||background&&interacting())return;
      if(data.observation_scope?.problem||history&&data.observation_scope?.history_basis==="membership_unconfirmed"){
        if(!history)showWorkflow(null);
        results.replaceChildren();status.replaceChildren(el("span","선택 범위의 당시 소속 근거 부족 · 총계 미확인"),retry);return;
      }
      if(!Array.isArray(data.rows)||!Array.isArray(data.failed)||!data.counts)throw Error("invalid case page");
      if(data.total>0&&(state.page-1)*data.size>=data.total){state.page=1;return load();}
      if(!history)showWorkflow(data);
      const verifiedTargetSummary = !history&&state.confirmedOnly
        ? (data.complete&&data.unidentified===0 ? "식별된 장애 AP "+data.targets+"대" : "장애 AP 대수 미확인")
        : "대상 AP "+data.targets+"대";
      const summary=verifiedTargetSummary+" · 관련 기록 "+data.total+"건"+
        (data.unidentified?" · 대상 식별 보류 "+data.unidentified+"건":"")+
        " · 장애 의심 "+data.suspected+"건 · 영향 확인 "+data.confirmed+"건 · 신고만 "+data.reported+"건";
      status.replaceChildren(el("strong",(data.complete?"":"일부 자료만 집계 · ")+(history&&state.workflow==="follow_up"?"종료된 사건에 남은 점검 · ":"")+summary),
        el("span"," · 조회 기준 "+kst(data.as_of)+" KST"));
      if(!data.complete){
        const note=state.nocCohort&&!data.failed.length?
          "NOC 선택 범위로 집계했습니다. 전체 건수는 미확인입니다.":
          data.failed.map(id=>sources[id]||id).join(", ")+" 조회 불가 · 전체 건수 미확인";
        status.append(el("p",note,"notice"),retry);
      }
      const counts=Object.entries(data.counts).map(([key,count])=>sources[key]+" "+count+"건");
      if(data.counts.rf!=null)counts.push("RF 서비스 영향 확인 "+data.rf_confirmed+"건");
      const nodes=[el("p",counts.join(" · ")+" · 확인 후보, 메모, 집중 관측, 공통 원인 묶음은 장애 건수에서 제외합니다.","obs-note")];
      const exact=!history?state.exactCase:null;
      const shown=exact?data.rows.filter(row=>row.id===exact.id&&row.source===exact.source&&row.controller===exact.controller):data.rows;
      if(exact){
        nodes.push(el("p","선택한 정확한 사건 · "+exact.id),
          button("전체 현재 사건",()=>{state.exactCase=null;state.q="";query.value="";state.page=1;void load();}));
      }
      if(!shown.length)nodes.push(el("p",exact?"선택한 원본 사건을 현재 범위에서 다시 확인할 수 없습니다.":data.complete?"조건에 맞는 사건 기록이 없습니다. 보존 범위와 수집 공백을 확인하세요.":state.nocCohort&&!data.failed.length?"NOC 선택 범위에서 확인된 사건이 없습니다. 전체 정상 여부는 미확인입니다.":"확인된 기록이 없습니다. 미조회 출처가 있습니다."));
      else nodes.push(table(history?["발생 KST","대상 · WLC","유형 · 근거","확인 상태","담당 · 조치","마지막 확인 KST","원본 기록"]:
        ["AP · WLC","증상 · 시작 및 경과","처리 단계 · 담당","다음 조치 · 당시 근거"],
        shown.map(r=>{
          const details=el("details");
          details.append(el("summary","출처·근거"));
          for(const src of r.sources)details.append(el("p",sources[src.source]+" · "+src.id+" · "+recordState(src.source,src.state||r.state)));
          if(r.impact)details.append(el("p","영향 확인 "+(Number.isSafeInteger(r.impact_at)?kst(r.impact_at)+" KST":"시각 미확인")));
          if(r.ended)details.append(el("p","종료 "+kst(r.ended)));
          if(r.observed_recovery)details.append(el("p","관측상 회복 "+kst(r.observed_recovery)+
            (r.service_recovery||r.ended?"":" · 서비스 복구 확인 대기")));
          if(r.service_recovery)details.append(el("p","서비스 복구 확인 "+kst(r.service_recovery)));
          if(r.source==="rf"){
            if(r.evidence_rev)details.append(el("p","근거 #"+r.evidence_rev));
            if(r.review)details.append(el("p","검토 근거 #"+r.review.revision+" · "+kst(r.review.at)+" KST"));
            details.append(button(history&&state.end?"현재 원본 열기":"정책 근거 열기",()=>openIncident(r.id)));
          }
          if(r.source==="hang_v15"){
            const job={QUEUED:"대기",RUNNING:"진행 중",COMPLETED:"완료",FAILED:"실패",CANCELLED:"취소"}[r.action];
            details.append(el("p","신고·조사 원본 사건 "+r.id),
              el("p","조사 작업 상태 · "+(job||"미확인")));
          }
          if(r.source==="hang")details.append(button("사건·조치 기록",()=>hangPanel.detail(action,r.id,{readOnly:primaryScopeSelected()||Boolean(boardFilters.controller)})));
          if(r.source==="availability"&&r.ref&&r.controller&&!(history&&state.end))
            details.append(button("가용성 근거 열기",()=>availability.showDetail(action,r.ref,load,"30d",r.controller)));
          // A current AP summary is linked only when the projected physical AP
          // and owner are verified, never by a similar name or a saved old event.
          if(history&&r.target&&r.can_open&&r.controller)details.append(button("현재 AP 요약",()=>openApDetail(r.target,0,r.controller)));
          if(r.target&&r.started&&r.owner_basis!=="current_radio")details.append(button("전후 비교",()=>openV15Comparison({
            scope:"ap",physical_ap_id:r.target,target_label:r.name,t_utc:Math.floor(r.started),
            controller:r.controller,band:r.source==="rf"?r.reason:undefined
          })));
          const basis=r.impact?"장애 확인":r.reported?"신고 · 영향 미확인":r.suspected?"장애 의심":"영향 미확인";
          const ended=r.ended?(r.state==="RECOVERED_CONFIRMED"?"복구 완료":"종료"):"";
          const outcome=r.history_unavailable?"과거 근거 복원 불가":
            r.source==="reboot"?"전송 기록 · "+r.state:[ended,r.workflow?(r.workflow.follow_up?"종료 · 남은 점검":workflowLabels[r.workflow.stage]):r.working?"조치 중":"",basis,recordState(r.source,r.state),r.service_state&&hangPanel.label(r.service_state)].filter(Boolean).join(" · ");
          const reason=r.source==="hang_v15"?window.AwqmV15Panels.reportSymptom(r.reason):
            r.source==="hang"?hangPanel.label(r.reason):
            ({STATE_DOWN:"AP 연결 끊김",UPTIME_RESET:"재부팅 추정",MANUAL_SENT:"수동 재부팅 명령 전송",OPERATOR_REPORT:"운영자 신고"})[r.reason]||r.reason;
          const owner=r.owner_basis==="current_radio"?"현재 관측 "+r.controller+" (신고 당시 소속 미확인)":r.controller||"소속 미확인";
          if(!history){
            const open=el("div"), symptom=el("div"), processing=el("div"), next=el("div");
            open.append(el("strong",r.name),el("p",owner,"obs-note"));
            if(r.target&&r.can_open&&r.controller)open.append(button("현재 AP 요약",()=>openApDetail(r.target,0,r.controller)));
            symptom.append(el("p",[sources[r.source],reason,r.recurrence?"반복 단절":null,r.common?"공통 사건 연계":null].filter(Boolean).join(" · ")),
              el("p",r.started==null?"발생 미확인":kst(r.started)+" KST · 사건 경과 "+downElapsed(Math.max(0,data.as_of-r.started)),"obs-note"));
            const stage=r.workflow?.stage||"";
            const badge=el("span",outcome,"incident-stage-badge");
            badge.dataset.stage=stage;badge.dataset.impact=String(Boolean(r.impact));
            processing.append(badge,el("p",r.assignee||(r.workflow?.assignee_state==="unassigned"?"미배정":"담당 미확인")),
              el("p","마지막 확인 "+kst(r.updated)+" KST","obs-note"));
            const stepLabels={assign:"담당 배정 검토",verify_impact:"서비스 영향 확인",review_connection:"연결·단절 근거 검토",review_rf:"RF 근거 검토",
              review_evidence:"사건 근거 확인",verify_recovery:"복구 확인·재시험",review_exception:"보류·예외 검토",review_work:"조치 내역 확인"};
            const nextButton=button(stepLabels[r.workflow?.next_action]||"사건 근거 확인",()=>{details.open=true;details.querySelector("summary")?.focus();});
            next.append(nextButton,details);
            return [open,symptom,processing,next];
          }
          return [kst(r.started),r.name+" · "+owner,
            [sources[r.source],reason,r.recurrence?"반복 단절":null,r.common?"공통 사건 연계":null].filter(Boolean).join(" · "),
            outcome,[r.assignee||(!history&&r.workflow?(r.workflow.assignee_state==="unassigned"?"미배정":"담당 미확인"):null),r.source==="rf"?incidentVerdict(r):r.action,r.close,r.noted?"메모 있음":""].filter(Boolean).join(" · ")||"—",kst(r.updated),details];
        })));
      if(data.page>1||data.total>data.size)nodes.push(renderObsPager(data.total,data.page,data.size,n=>{state.page=n;load();}));
      results.replaceChildren(...nodes);
    }catch{
      if(active()&&!(background&&interacting())){
        if(!history)showWorkflow(null);
        status.replaceChildren(el("span","사건 집계 조회 불가 · 전체 건수 미확인"),retry);
      }
    }finally{
      if(active())results.removeAttribute("aria-busy");
    }
  }
  box.append(form,...(!history?[workflowGroup,stageLabel]:[]),status,results,action);
  box.reload=load;
  return box;
}

// Read the same physical AP projection as the default list. The page size
// only limits the returned rows, never the summary. Share reads within a frame.
let overviewReview=null;
const previewReasons={impact:"서비스 영향 확인",down:"연결 끊김",hang:"통신 정지 의심",
  repeat:"끊김 반복",rf_danger:"무선 품질 위험",rf_watch:"무선 품질 주의"};

function openOverviewReview(row,opener,entry){
  if(expired||view!=="overview"||!opener.isConnected||entry!==overviewReview||
     entry.scope!==overviewReviewScope()||!(entry.result||entry.previous)?.rows.includes(row))return;
  clearDetail();
  lastFocus=opener;
  if(!row.ledger_only){
    // The reporting WLC can change while a physical AP stays in the same cluster.
    void openApDetail(row.id);
    return;
  }
  // An inventory-only AP has no Radio to resolve. Use the same scoped
  // connection history as its row in AP status, even for a duplicate name.
  const body=$("detailBody");
  selected={kind:"connection",id:row.id};
  $("detail").hidden=false;
  const load=()=>availability.showDetail(body,row.ledger_ref,load,"24h",row.controller);
  void load();
  $("close").focus({preventScroll:true});
}

// The adjacent label carries the value and unit, including a measured zero.
// Native progress is decorative and works without inline styles or scripts.
function comparisonBar(value,max,tone){
  const bar=el("progress",null,"radio-metric-bar");
  bar.max=max;bar.value=value;
  if(tone)bar.dataset.tone=tone;
  bar.setAttribute("aria-hidden","true");
  return bar;
}
function appendRfBar(cell,metric,value,level,style="rf-percent"){
  if(!["utilization","interference"].includes(metric)||!Number.isFinite(value)||value<0||value>100)return;
  cell.classList.add(style);
  cell.append(comparisonBar(value,100,level==="danger"?"bad":level==="watch"?"warn":null));
}

// Keep the reason tied to this AP's representative event. Whole-AP maxima
// may come from another radio or from a different point in time.
function reviewPreviewEvidence(review,reason){
  if(!reason)return "";
  const stamp=at=>Number.isSafeInteger(at)&&at>0&&at<=253402300799?kst(at)+" KST":"";
  switch(reason.kind){
    case "rf_danger":
    case "rf_watch":{
      const {metric,value,band,channel}=reason;
      const label={utilization:"사용률",interference:"간섭률",noise:"잡음"}[metric];
      if(typeof label!=="string"||!Number.isFinite(value)||
         (metric==="noise"?value< -130||value>0:value<0||value>100))return "";
      const radio=["2.4GHz","5GHz","6GHz"].includes(band)?band.replace("GHz"," GHz")+
        (Number.isSafeInteger(channel)&&channel>0?" 채널 "+channel:""):"";
      return label+" "+value+(metric==="noise"?" dBm":"%")+(radio?" · "+radio:"");
    }
    case "repeat":
      return reason.window_seconds===86400&&Number.isSafeInteger(reason.occurrences)&&reason.occurrences>=2?
        "최근 24시간 끊김 "+reason.occurrences+"회"+(review.connection_partial?" (일부 기록)":""):"";
    case "down":
      return stamp(reason.last_at)?"마지막 확인 "+stamp(reason.last_at):"";
    case "hang":
      return Number.isSafeInteger(reason.observed_seconds)&&reason.observed_seconds>0?
        "유효 관측 "+downElapsed(reason.observed_seconds):"";
    case "impact":
      return review.confirmed&&stamp(reason.impact_at)?"영향 확인 "+stamp(reason.impact_at):"";
    default:return "";
  }
}

function renderReviewPreview(host,entry){
  const {summary,rows}=entry.result||entry.previous;
  const fragment=document.createDocumentFragment();
  if(rows.length){
    const rest=new Map();
    const group=kind=>kind==="rf_watch"||kind==="rf_danger"?"무선 품질 이상":previewReasons[kind];
    for(const kind of Object.keys(previewReasons)){
      const label=group(kind), count=summary.by_reason?.[kind];
      if(Number.isSafeInteger(count)&&count>0)rest.set(label,(rest.get(label)||0)+count);
    }
    fragment.append(el("h3","먼저 확인할 AP"));
    for(const row of rows){
      const kind=row.review.representative, label=group(kind);
      if(rest.has(label))rest.set(label,rest.get(label)-1);
      const line=el("div",null,"review-preview-row");
      line.awqmRowKey=JSON.stringify([row.controller,row.id]);
      const opener=unified.button(row.ap_name||"AP 이름 미확인",event=>{
        openOverviewReview(row,event.currentTarget,entry);
      },"overview-ap-"+row.controller+"-"+row.id);
      opener.dataset.apPreview=row.id;
      opener.setAttribute("aria-controls","detail");
      const reason=el("span",previewReasons[kind]||"확인 필요","review-preview-reason");
      reason.dataset.kind=kind;
      const event=Array.isArray(row.review.reasons)&&row.review.reasons.find(r=>r?.kind===kind);
      const evidence=reviewPreviewEvidence(row.review,event);
      if(evidence){
        const reading=el("span",evidence,"review-preview-evidence");
        if(kind==="rf_danger"||kind==="rf_watch")appendRfBar(reading,event.metric,event.value,kind.slice(3));
        reason.append(reading);
      }
      reason.id="preview-reason-"+rows.indexOf(row);
      opener.setAttribute("aria-describedby",reason.id);
      if(row.duplicate_name&&row.controller)opener.append(el("span"," · "+row.controller,"review-preview-owner"));
      if(row.review.partial)reason.append(el("small"," · 일부 자료 미확인","review-preview-partial"));
      line.append(opener,reason);
      fragment.append(line);
    }
    const remaining=summary.review-rows.length;
    if(remaining>0){
      const counts=[...rest].filter(([,n])=>n>0);
      const valid=counts.reduce((total,[,n])=>total+n,0)===remaining;
      const text=valid?counts.map(([reason,n])=>reason+" "+n+"대").join(" · "):"AP 상태에서 확인";
      const line=el("div",null,"review-remaining");
      line.append(el("strong","나머지 "+remaining.toLocaleString("ko-KR")+"대"),el("span",text));
      fragment.append(line);
    }
  }
  const active=host.contains(document.activeElement)?document.activeElement:null;
  host.hidden=!rows.length;
  dom.patchChildren(host,fragment);
  if(active&&!active.isConnected&&document.activeElement===document.body)
    host.parentElement?.querySelector('[data-focus-key="overview-quality"]')?.focus({preventScroll:true});
}
function overviewReviewParams(){
  const params=new URLSearchParams({page:"1",size:"3",review:"review",sort:"severity"});
  if(boardFilters.controller)params.set("controller",boardFilters.controller);
  applyObservationScope(params);
  if(!primaryScopeSelected()&&!params.has("controller"))params.set("clusters","1");
  return params;
}
function overviewReviewScope(params=overviewReviewParams()){
  return JSON.stringify([sessionGeneration,params.toString()]);
}
// A user who has returned to the directory must not jump into the only
// remaining cluster on the next publication (e.g. after a peer timeout).
let autoScopeGeneration=null;
function selectOverviewCluster(id){
  if(expired||view!=="overview")return;
  autoScopeGeneration=sessionGeneration;
  changePrimaryScope(id);
  applyScope({controller:""});
  $("global-cluster-scope").focus({preventScroll:true});
}
// One representative reason per review AP. Never total overlapping groups.
function clusterReasons(group){
  if(!group.review||group.stale||!group.by_reason)return "";
  const parts=Object.entries(group.by_reason);
  if(!parts.every(([k,n])=>Object.hasOwn(previewReasons,k)&&Number.isSafeInteger(n)&&n>0)||
     parts.reduce((sum,[,n])=>sum+n,0)!==group.review)return "";
  return parts.sort((a,b)=>b[1]-a[1]).map(([kind,n])=>
    previewReasons[kind]+" "+n.toLocaleString("ko-KR")+"대").join(" · ");
}
function drawClusterDirectory(directory,entry){
  const {clusters,catalog}=entry.result||entry.previous;
  const covered=new Set((clusters||[]).filter(g=>g.kind!=="manual").flatMap(g=>g.controllers||[]));
  const rows=(clusters||[]).filter(group=>group.controllers?.length&&
    (group.kind!=="manual"||group.controllers.every(id=>!covered.has(id))));
  const groups=rows.filter(group=>group.kind==="observed");
  const draft=document.createDocumentFragment();
  const current=()=>!expired&&view==="overview"&&overviewReview===entry&&entry.scope===overviewReviewScope();
  const visible=groups.length>0;
  directory.hidden=!visible;
  if(!visible){
    directory.replaceChildren();
    return false;
  }
  if(entry.result&&rows.length===1&&!groups[0].stale&&
     !catalog?.unconfirmed_count&&!catalog?.standalone_count&&!pendingPrivateBookmark&&
     autoScopeGeneration!==sessionGeneration){
    // Wait for the off-screen board patch to finish before changing scope.
    queueMicrotask(()=>{if(current()&&autoScopeGeneration!==sessionGeneration)selectOverviewCluster(groups[0].id);});
  }
  // An incomplete inventory can still have known counts. Do not turn a
  // pending group or an unavailable inventory into a zero-sized sample.
  const available=g=>!g.stale&&(g.all>0||g.complete);
  const comparable=g=>available(g)&&Number.isSafeInteger(g.all)&&
    [g.review,g.unknown,g.normal].every(n=>Number.isSafeInteger(n)&&n>=0)&&
    g.review+g.unknown+g.normal===g.all;
  const maximum=rows.reduce((max,g)=>comparable(g)?Math.max(max,g.review,g.unknown):max,0);
  const header=el("div",null,"cluster-overview-heading");
  header.append(el("h3","클러스터별 AP 현황"));
  if(maximum)header.append(el("span","확인 필요 · 판단 불가 비교  0–"+maximum.toLocaleString("ko-KR")+"대","cluster-scale"));
  header.append(el("span",entry.result?"클러스터 "+groups.length+"개":"직전 결과 · 갱신 중"));
  draft.append(header);
  const columns=[["name","클러스터"],["all","전체 AP"],["review","확인 필요"],
    ["unknown","판단 불가"],["normal","정상"],["collection","WLC 수집"]];
  const labels=el("div",null,"cluster-overview-grid cluster-overview-labels");
  labels.setAttribute("aria-hidden","true");
  for(const [,title] of columns)labels.append(el("span",title));
  draft.append(labels);
  const names=new Map(observedClusterChoices(catalog).map(g=>[g.id,g.name]));
  const quantity=value=>Number.isSafeInteger(value)&&value>=0?value.toLocaleString("ko-KR")+"대":"미확인";
  const issues=[];
  for(const group of rows){
    const name=group.kind==="manual"?"수동 그룹 · "+group.name:names.get(group.id)||group.name;
    const row=unified.button("",()=>{
      if(current()&&!group.stale)selectOverviewCluster(group.id);
    },"cluster-"+group.id);
    row.className="cluster-overview-grid cluster-overview-row";
    row.dataset.clusterId=group.id;
    row.disabled=Boolean(group.stale);
    const count=group.controller_count??group.controllers.length;
    const collected=group.collected, valid=Number.isSafeInteger(collected)&&collected>=0&&collected<=count;
    const partial=!valid||collected<count;
    const collection=group.stale?"갱신 대기":valid?collected+"/"+count+"대":"미확인";
    const description=[];
    for(const [key,title] of columns){
      const cell=el("span",null,"cluster-stat-"+key);
      if(key!=="name")cell.append(el("span",title+" ","cluster-cell-label"));
      const value=key==="name"?name:key==="collection"?collection:
        !available(group)?"—":quantity(group[key]);
      description.push(title+" "+(value==="—"?"미확인":value));
      cell.append(document.createTextNode(value));
      if(key==="name"&&comparable(group)){
        const text=clusterReasons(group);
        if(text){
          cell.append(el("small",text,"cluster-reasons"));
          description.push("확인 사유 "+text);
        }
      }
      if((key==="review"||key==="unknown")&&comparable(group)&&maximum){
        cell.append(comparisonBar(group[key],maximum,key==="review"?"bad":"warn"));
      }
      if(key==="collection"&&partial||key==="unknown"&&group.unknown>0)cell.classList.add("warn");
      if(key==="review"&&group.review>0)cell.classList.add("bad");
      if(key==="normal"&&group.normal>0)cell.classList.add("good");
      row.append(cell);
    }
    row.setAttribute("aria-label",description.join(", "));
    draft.append(row);
    if(group.stale)issues.push(name+" · 소속 정보를 다시 확인하고 있습니다.");
    else if(partial)issues.push(name+" · "+(valid?"WLC "+count+"대 중 "+collected+"대에서만 자료를 받았습니다.":"최근 수집 상태를 확인할 수 없습니다."));
  }
  if(issues.length)draft.append(el("div",issues.join("  "),"cluster-overview-note"));
  dom.patchChildren(directory,draft);
  return true;
}
function overviewApSummary(tile,preview){
  const params=overviewReviewParams(),scope=overviewReviewScope(params);
  const key=JSON.stringify([scope,overviewData?.published_at,overviewData?.paused]);
  if(!overviewReview||overviewReview.key!==key||(overviewReview.result&&Date.now()-overviewReview.at>5000)){
    // Keep the last scoped rows during a refresh. Clearing them while the
    // request is in flight moves the history controls under the operator.
    const previous=overviewReview?.scope===scope?(overviewReview.result||overviewReview.previous):null;
    const entry={key,scope,previous,at:Date.now()};
    overviewReview=entry;
    entry.value=request("/api/observations/aps?"+params).then(data=>{
      const summary=data.observation_scope?.problem?null:data.review_summary;
      const rows=summary?.review>0&&Array.isArray(data.rows)?data.rows.slice(0,3):[];
      const clusters=params.has("clusters")&&Array.isArray(data.cluster_summary)?data.cluster_summary:[];
      return {summary,rows,clusters,catalog:data.observation_scope};
    }).catch(()=>({summary:null,rows:[]})).then(result=>{entry.result=result;entry.previous=null;});
  }
  const entry=overviewReview;
  function draw(card,host){
    const pending=!entry.result;
    const summary=(entry.result||entry.previous).summary;
    const next=host.isConnected?(host.nextElementSibling||host.parentElement):null;
    const edge=()=>next?.getBoundingClientRect()[next===host.parentElement?"bottom":"top"];
    const before=edge();
    card.setAttribute("aria-busy",String(pending));
    const count=summary?.review, unknown=summary?.unknown;
    const hasCount=Number.isSafeInteger(count)&&count>=0;
    const cards=card.parentElement;
    const directory=host.parentElement.querySelector("#overview-clusters");
    const listing=drawClusterDirectory(directory,entry);
    cards.hidden=listing;
    const empty=summary?.all===0;
    const unavailable=!hasCount||empty&&!summary?.complete;
    const setCount=(target,value,text,tone)=>{
      const valid=!unavailable&&Number.isSafeInteger(value)&&value>=0;
      target.setAttribute("aria-busy",String(pending));
      target.querySelector("strong").textContent=valid?value.toLocaleString("ko-KR")+"대":"미확인";
      target.querySelector(".basis").textContent=pending?"직전 결과 · 갱신 중":
        !valid?"AP 자료 확인 필요":empty?"등록된 AP 없음":text;
      target.dataset.tone=!valid?"warn":value>0?tone:"";
    };
    setCount(card,count,count?"확인 사유 보기":"확인 필요 목록 보기","bad");
    setCount(cards.querySelector('[data-focus-key="overview-normal"]'),summary?.normal,"정상 AP 보기","good");
    setCount(cards.querySelector('[data-focus-key="overview-unknown"]'),unknown,unknown?"자료 부족 원인 보기":"판단 불가 목록 보기","warn");
    if(listing){host.hidden=true;host.replaceChildren();}
    else renderReviewPreview(host,entry);
    // A different number of matching APs can still change the height of
    // the completed preview. Do not move a reader below the summary.
    if(next&&before<=0){
      const delta=edge()-before;
      if(Math.abs(delta)>1)window.scrollBy({top:delta,behavior:"instant"});
    }
  }
  if(entry.result){draw(tile,preview);return;}
  if(entry.previous)draw(tile,preview);
  // The automatic refresh patches the existing DOM, so the off-screen
  // render's tile may already have been discarded when the response arrives.
  return entry.value.then(()=>{
    if(entry!==overviewReview||expired||view!=="overview"||scope!==overviewReviewScope())return;
    const host=$("overview-review-preview"),card=host?.parentElement?.querySelector('[data-focus-key="overview-quality"]');
    if(card&&host)draw(card,host);
  });
}

function closeApRecords(){
  const time=incidentsHubState.tab==="manual";
  incidentsHubState.serial++;incidentVersion++;
  incidentsHubState.caseReload=incidentsHubState.reload=null;
  $("ap-review-tools")?.replaceChildren();
  $("ap-time-search")?.setAttribute("aria-expanded","false");
  const origin=time?$("ap-time-search"):$("ap-secondary-tools")?.querySelector("summary");
  origin?.focus({preventScroll:true});
  syncOperatorPageLink();rememberRoute(true);
}
async function renderApRecords(){
  const parent=$("ap-review-tools");
  if(expired||view!=="observations"||!parent)return;
  incidentsHubState.serial++;incidentVersion++;
  incidentsHubState.caseReload=incidentsHubState.reload=null;
  const manual=incidentsHubState.tab==="manual";
  $("ap-time-search")?.setAttribute("aria-expanded",String(manual));
  const hub=el("section",null,"inc-hub");
  hub.id="incidents-hub";
  const top=el("div",null,"obs-hub-top");
  const qualityOnly=incidentsHubState.tab==="quality";
  const title=manual?"시간대별 조회":qualityOnly?"무선 품질 상세":"기록 검색";
  const caption=el("h3",title);caption.tabIndex=-1;
  top.append(caption);
  top.setAttribute("aria-label",title);
  if(v15ReturnStack.length){
    const backToAp=el("button","이전 화면으로 돌아가기");backToAp.type="button";
    backToAp.onclick=()=>restoreV15ReturnState();
    top.append(backToAp);
  }
  const topTools=el("div",null,"panel-tools");
  const reloadBtn=el("button","새로고침");
  reloadBtn.type="button";
  const close=el("button","접기");close.type="button";close.onclick=closeApRecords;
  if(!manual)topTools.append(reloadBtn);
  topTools.append(close);top.append(topTools);
  hub.append(top);
  parent.replaceChildren(hub);
  syncOperatorPageLink();
  caption.focus({preventScroll:true});
  parent.scrollIntoView({block:"nearest"});
  if(manual){
    const host=el("div",null,"ap-history-form");hub.append(host);
    return renderStoredMeasurements(host,incidentsHubState);
  }

  const tabBar=el("div",null,"obs-tabs inc-tabs");
  tabBar.setAttribute("role","tablist");
  tabBar.setAttribute("aria-label","장애 기록");
  if(incidentsHubState.hourly?.generation!==sessionGeneration)incidentsHubState.hourly=null;
  const key=incidentsHubState.tab;
  const section=unified.operatorRoute?.("incidents",key)?.section||
    (["manual","history","ended","hourly"].includes(key)?"history":"current");
  const toolPanel=el("details",null,"ui-collapsible-panel");
  toolPanel.id="incident-investigation-tools";
  toolPanel.open=incidentsHubState.toolsOpen||key!==section;
  const toolSummary=el("summary",key==="manual"?"저장된 관측 조사":"조사 도구");
  toolPanel.append(toolSummary);
  const tools=el("div",null,"panel-tools incident-actions");
  tools.setAttribute("role","group");tools.setAttribute("aria-label","사건별 업무");
  const panel=el("div");panel.id="incident-page";panel.setAttribute("role","tabpanel");
  panel.setAttribute("aria-labelledby","incident-tab-"+section);
  const openPanel=(next,reset=false)=>{
    if(expired||!hub.isConnected)return;
    if(next!=="history"||reset)incidentCutoff=null;
    if(reset&&incidentIndexState[next])Object.assign(incidentIndexState[next],{kind:"all",page:1,workflow:next==="history"?"":"all",exactCase:null,nocCohort:null});
    incidentsHubState.hangGroup=null;
    incidentsHubState.tab=next;
    if(next==="manual")incidentsHubState.reportTime=false;
    incidentsHubState.toolsOpen=reset;
    incidentsHubState.autoRun=false;
    clearDetail();renderApRecords();
    ($("incident-tab-"+next)||document.querySelector('[data-inc-panel="'+next+'"]'))?.focus({preventScroll:true});
  };
  syncSafeBookmark();
  const reportAction=el("button","시간대별 조회 열기","incident-report-action");
  reportAction.id="incident-report-time";reportAction.type="button";
  reportAction.onclick=()=>{
    if(!hub.isConnected||expired)return;
    openManualInvestigation({kind:"wlc",id:boardFilters.controller||"",reportTime:true});
    $("manual-report-at")?.focus();
  };
  if(key!=="manual"&&!qualityOnly)topTools.prepend(reportAction);
  for(const [tab,label] of [["current","미종결 기록"],["history","기간별 기록"]]){
    const b=el("button",label);
    b.type="button";b.dataset.incTab=tab;b.setAttribute("role","tab");
    b.id="incident-tab-"+tab;b.setAttribute("aria-controls","incident-page");
    b.setAttribute("aria-selected",String(section===tab));
    b.tabIndex=section===tab?0:-1;
    b.onclick=()=>openPanel(tab);
    tabBar.append(b);
  }
  bindTablistKeys(tabBar);
  const links=section==="current"?[
    ["current","무선 품질 주의·위험 AP"],...(desktopHost?[["focus","집중 관측"]]:[]),
    ["common-cause","공통 원인 분석"],["hang","AP 통신 정지 의심 기록"]
  ]:[
    ["history","RF 사건 기록"],["manual","수동 조사"],["hourly","시간대별 RF 이력"],
    ...(desktopHost?[["ended","종료된 집중 관측·메모"]]:[])
  ];
  for(const [target,label] of links){
    const b=el("button",label);b.type="button";
    b.dataset.incPanel=target;b.setAttribute("aria-pressed",String(key===target));
    b.onclick=()=>openPanel(target,true);
    tools.append(b);
  }
  const index=qualityOnly?null:incidentIndex(section,openPanel);
  const body=el("div",null,"obs-hub-body");
  const wlcTools=el("details",null,"ui-collapsible-panel v15-wlc-incident-tools");
  wlcTools.id="incidents-wlc-tools";
  const wlcToolsBody=el("div");
  wlcTools.append(el("summary","WLC 24시간 이벤트 · WLC 수동 조사 및 사건 기록"),wlcToolsBody);
  wlcTools.addEventListener("toggle",()=>{
    if(!wlcTools.open){wlcToolsBody.replaceChildren();return;}
    const wlcId=$("global-wlc")?.value||boardFilters.controller||"";
    if(!wlcId){
      wlcToolsBody.replaceChildren(el("p","상단 WLC 필터에서 대상 WLC를 선택하세요.","obs-note"));
      return;
    }
    const alive=()=>!expired&&listView(view)&&wlcTools.isConnected&&wlcTools.open;
    const act=el("div",null,"obs-detail-actions");
    const man=el("button","이 WLC 수동 조사 ("+wlcId+")");
    man.type="button";
    man.addEventListener("click",()=>openManualInvestigation({kind:"wlc",id:wlcId,label:wlcId}));
    act.append(man);
    const wlcRow=(overviewData?.controllers||[]).find(r=>r.id===wlcId);
    if(unified){
      act.append(operatorIncidentLineButton("wlc",{
        available:overviewData?.available,paused:overviewData?.paused,published_at:overviewData?.published_at,
        ssh_connection:wlcRow?.ssh_connection,
      },alive));
    }
    wlcToolsBody.replaceChildren(act, operatorEventTimelinePanel({wlc:wlcId},alive));
  });
  hub.append(tabBar,panel);
  toolPanel.append(tools);
  if(section==="history")toolPanel.append(wlcTools);
  toolPanel.append(body);
  if(qualityOnly){
    tabBar.remove();
    toolPanel.open=true;
    panel.removeAttribute("aria-labelledby");
    panel.setAttribute("role","region");
    panel.setAttribute("aria-label","이상 징후가 있는 AP와 Radio");
    panel.append(body);
  }else{
    // Keep the disclosure above asynchronous results. A long or wrapped
    // result set must never push the next action out from under a tap.
    panel.append(toolPanel,index);
  }
  let priorToolOpen=toolPanel.open;
  toolPanel.addEventListener("toggle",()=>{
    if(!hub.isConnected||expired||priorToolOpen===toolPanel.open)return;
    priorToolOpen=incidentsHubState.toolsOpen=toolPanel.open;
    if(!toolPanel.open){
      wlcTools.open=false;
      if(key==="manual")return;
      ++incidentsHubState.serial;
    }
    if(key===section&&toolPanel.open)incidentsHubState.reload?.();
  });
  incidentsHubState.caseReload=index?.reload;
  const indexReady=index?.reload();
  if(!qualityOnly&&key===section)$("incident-tab-"+section)?.focus({preventScroll:true});
  reloadBtn.onclick=()=>{index?.reload();if(toolPanel.open||key==="manual")incidentsHubState.reload?.();};

  if(incidentsHubState.tab==="availability"){
    incidentsHubState.reload=availability.list(body,boardFilters.controller||"",true,indexReady);
    return;
  }
  if(incidentsHubState.tab==="hang"){
    if(trayHangTarget){
      const id=trayHangTarget;
      trayHangTarget=null;
      const target=el("section",null,"inc-section");
      body.append(target);
      hangPanel.detail(target,id,{readOnly:true});
      return;
    }
    const scoped=primaryScopeSelected()||Boolean(boardFilters.controller);
    if(scoped)body.append(el("p","발생 당시의 확인된 WLC 소속을 기준으로 사건을 표시합니다.","obs-note"));
    incidentsHubState.reload=hangPanel.list(body,scoped?{scopeFiltered:true,readOnly:true}:
      {group:incidentsHubState.hangGroup});
    return;
  }
  if(incidentsHubState.tab==="common-cause"){
    const renderCC=()=>{
      if(window.AwqmV15Panels?.commonCausePanel){
        body.replaceChildren(window.AwqmV15Panels.commonCausePanel({
          controller:boardFilters.controller||"",
          observationScope:{service_scope:boardFilters.service_scope,cluster_group:boardFilters.cluster_group,rf_group:boardFilters.rf_group,management_area:boardFilters.management_area},
          onOpenComparison:openV15Comparison,
          onOpenIncident:id=>{
            if(expired||!hub.isConnected||typeof id!=="string")return;
            Object.assign(incidentIndexState.current,{kind:"all",q:id,page:1,notes:false,focus:false,workflow:"all",exactCase:null,nocCohort:null});
            openPanel("current");
          },
        }));
      }
    };
    incidentsHubState.reload=renderCC;
    renderCC();
    return;
  }
  if(incidentsHubState.tab==="hourly"){
    if(incidentsHubState.hourly)return renderOperatorHourlyHistory(body,incidentsHubState.hourly);
    const show=async()=>{
      const q=operatorHourlyParams().toString();
      try{
        const data=await request("/api/rf/hourly"+(q?"?"+q:""));
        if(expired||!body.isConnected)return;
        body.replaceChildren(unified.operatorHourlyStrip(data,start=>{
          incidentsHubState.hourly={start,params:q,label:boardFilters.controller||"선택 범위",generation:sessionGeneration,page:1};
          renderApRecords();
        }));
      }catch{if(body.isConnected)body.replaceChildren(el("p","시간대별 RF 이력 조회 불가 · 다시 조회하세요."));}
    };
    incidentsHubState.reload=show;
    return show();
  }
  if(["focus","ended"].includes(incidentsHubState.tab)){
    return renderFocusHub(body,incidentsHubState.tab==="ended");
  }
  if(incidentsHubState.tab==="history"){
    const host=el("div");host.id="incidents-history-host";
    body.replaceChildren(host);
    incidentsHubState.reload=()=>toolPanel.open?loadIncidents(host):null;
    return incidentsHubState.reload();
  }

  if(qualityOnly||incidentsHubState.tab==="current"){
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
      syncSafeBookmark();
      loadCurrent();
    }
    async function loadCurrent(){
      if(expired||!hub.isConnected||!toolPanel.open)return;
      const reqId=++incidentsHubState.serial;
      for(const button of quick.children)
        button.setAttribute("aria-pressed",String(button.dataset.rfMode===state.candidateMode));
      results.setAttribute("aria-busy","true");
      const openNotes=new Set([...results.querySelectorAll("[data-diagnostic-note] > details[open]")]
        .map(details=>details.parentElement.dataset.diagnosticNote));
      results.replaceChildren(el("p","현재 이상 관측과 미종료 정식 위험 이력을 불러오는 중…"));
      try{
        const {start,end}=incidentDateRange("current");
        const ovParams=applyObservationScope(scopeParams(boardFilters));
        ovParams.set("candidate_page",String(state.candidatePage));
        ovParams.set("candidate_mode",state.candidateMode);
        if(state.candidateQuery)ovParams.set("q",state.candidateQuery);
        if(state.candidateBand)ovParams.set("band",state.candidateBand);
        const incParams=new URLSearchParams({page:String(incidentsHubState.formalPage||1),size:"50",status:"open",start:String(start),end:String(end)});
        if(boardFilters.controller)incParams.set("controller",boardFilters.controller);
        const [observation,policies]=await Promise.allSettled([
          request("/api/operations/overview"+(ovParams.toString()?"?"+ovParams:"")),
          qualityOnly?null:request("/api/incidents?"+incParams),
        ]);
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        const ov=observation.value||{},inc=policies.value||{};
        if(ov.controllers&&!primaryScopeSelected())syncGlobalWlcOptions(ov.controllers);
        if($("last-published"))$("last-published").textContent="화면 데이터 갱신 시각 "+kst(ov.published_at)+" KST";

        const out=[];
        out.push(diagnosticNote("risk-intro","실제 서비스 영향·원인 미확인",qualityOnly?"표시 기준":"두 목록의 차이",
          qualityOnly?"사용률·간섭률·잡음이 주의 또는 위험 기준에 도달한 AP입니다.":"무선 측정값이 기준에 도달한 AP와 정책에 따라 기록된 위험 이력을 구분합니다.",openNotes.has("risk-intro")));

        const att=ov.rf_candidates||{};
        const candSec=el("section",null,"inc-section");
        candSec.id="inc-current-candidates";
        candSec.append(
          el("h4",qualityOnly?"무선 품질 주의·위험 AP":"1. 무선 품질 주의·위험 AP"),
          diagnosticNote("current-radio","현장 미검증 · 장애 판정 아님","Radio 기준선과 확인 범위",
            "기준선(사용률 50/75% · 간섭률 10/30% · NF >-90/>-80 dBm) 초과 관측 참고입니다. 이 기준선만으로 장애(Incident)를 생성하지 않습니다.",
            openNotes.has("current-radio"))
        );
        const obsReady=Boolean(ov.available && att.status && att.status!=="unavailable");
        const summaryParts=[];
        if(obsReady){
          summaryParts.push("위험 참고 "+(att.danger_count??0)+"건");
          summaryParts.push("주의 참고 "+(att.watch_count??0)+"건");
          summaryParts.push("평가 "+(att.evaluated_rows??0)+" / "+(att.scope_rows??0)+" Radio");
          summaryParts.push("미측정 "+(att.unmeasured_rows??0)+"건");
          summaryParts.push("무선 품질 주의·위험 AP "+(att.suspected_aps?.total==null?"미측정":att.suspected_aps.total+"대"));
        }else{
          summaryParts.push("현재 관측 확인 불가 (실제 정상 상태 확정 아님)");
        }
        if(att.review_matches!=null)summaryParts.push("조건 일치 "+att.review_matches+"건");
        candSec.append(el("p",summaryParts.join(" · "),"attention-summary"));
        const byAP=att.suspected_aps;
        const apMode=state.candidateMode==="all"||state.candidateMode==="attention";
        if(apMode && byAP?.items?.length){
          const aps=el("ul",null,"obs-suspected-ap-list");
          aps.setAttribute("aria-label","무선 품질 주의·위험 AP 상세 목록");
          for(const ap of byAP.items){
            const card=el("li");
            card.append(markOperatorMatch(null,ap.ap_name,state.candidateQuery,false,true),
              el("p",ap.controllers.join(", ")+" · "+
                [...new Set(ap.radios.map(r=>r.band))].join(", ")+" · "+kst(ap.observed_at)+
                " KST · "+(ap.partial?"부분 관측":"유효 관측")));
            const explanations=el("ul",null,"obs-ap-reasons");
            for(const radio of ap.radios){
              const item=el("li");
              const drilldown=el("button","Radio 상세");
              drilldown.type="button";
              drilldown.addEventListener("click",()=>openRadio(radio.id));
              item.append(document.createTextNode(radio.band+" · "+radio.controller+" · "+
                (radio.triggers||[]).map(trigger=>trigger.summary||trigger.metric).join(" · ")+" "),drilldown);
              explanations.append(item);
            }
            card.append(explanations);aps.append(card);
          }
          candSec.append(aps,el("h5","Radio별 관측"));
        }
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
              const memo=operatorApNoteBadge(ov.operator_stable_ap_note_ids?.[item.id],ov.operator_ap_note_ids?.[item.id]);
              if(memo)act.append(memo);
              if(unified)act.append(operatorCopyButton({...item,display_fresh:true,observation_attention:{status:item.status}},
                                                       {includeClients:true}));
              const ack=rfAcknowledgment(item,ov.published_at,badge,"current");
              const level=el("span",null,"radio-default-status");
              level.append(badge);
              if(ack)level.append(ack);
              const reasons=(item.triggers||[]).map(r=>r.summary||r.metric).join(" · ")||"—";
              return [markOperatorMatch(null,item.ap_name,state.candidateQuery,false,true),item.controller,item.band,item.channel??"미측정",level,
                item.utilization??"미측정",item.interference??"미측정",item.noise??"미측정",
                item.clients??"미측정",reasons,kst(item.observed_at),act];
            })
          ));
        }else{
          candSec.append(el("p",att.review_matches===0?"조건에 맞는 현재 관측이 없습니다. 실제 서비스가 정상이라는 뜻은 아닙니다.":"최근 게시 관측이 유효하지 않아 결과를 표시할 수 없습니다."));
        }
        const hasNext=apMode&&byAP?byAP.has_next:att.has_next;
        if(att.page>1||hasNext){
          const pages=el("nav",null,"panel-tools");pages.setAttribute("aria-label","무선 품질 주의·위험 AP 페이지");
          const prev=el("button","이전 페이지"), next=el("button","다음 페이지");
          for(const b of [prev,next])b.type="button";
          prev.disabled=att.page<=1;next.disabled=!hasNext;
          prev.addEventListener("click",()=>{incidentsHubState.candidatePage=att.page-1;loadCurrent();});
          next.addEventListener("click",()=>{incidentsHubState.candidatePage=att.page+1;loadCurrent();});
          pages.append(prev,el("span",att.page+"페이지"),next);candSec.append(pages);
        }
        const unavailable=(section,title)=>{
          const retry=el("button","다시 조회");retry.type="button";retry.onclick=loadCurrent;
          section.replaceChildren(el("p",title+" 조회 불가 · 전체 건수 미확인","notice"),retry);
        };
        if(observation.status!=="fulfilled"||!ov.rf_candidates)unavailable(candSec,"무선 품질 주의·위험 AP");
        out.push(candSec);

        const openSec=el("section",null,"inc-section");
        openSec.id="inc-current-formal";
        openSec.append(
          el("h4","2. 정책 위험 관측 (미종료 · 확인 불가)"),
          diagnosticNote("formal-risk","정책 위험 이력 · 실제 장애 미확정","정책 위험의 해석 범위",
            "Radio의 정책 위험 이력입니다. 관측 기반 확인 후보와 별개이며 실제 서비스 장애를 확정하지 않습니다.",openNotes.has("formal-risk"))
        );
        if(inc.observation_scope?.problem||inc.observation_scope?.history_basis==="membership_unconfirmed"){
          openSec.append(el("p","당시 WLC 소속 미확인 · 선택한 범위의 장애 이력을 확인할 수 없습니다."));
        }else if(policies.status!=="fulfilled"||inc.scope==="ledger_unavailable"){
          unavailable(openSec,"RF 정책 위험");
        }else if(inc.rows?.length){
          openSec.append(el("p","현재 미종료 / 확인 불가 정식 위험 이력 "+inc.total+"건","attention-summary"),
            table(["AP","WLC","대역","최초 관측","마지막 관측","관측 상태","후보","검증","동작"],
              inc.rows.map(r=>{
                const b=el("button",r.ap_name);b.type="button";
                b.addEventListener("click",()=>openIncidentApSummary(r.incident_id,b));
                const act=el("div",null,"obs-detail-actions");
                const goHist=el("button","상세");goHist.type="button";
                goHist.addEventListener("click",()=>openIncident(r.incident_id));
                act.append(goHist);
                if(unified)act.append(operatorCopyButton(incidentShareRow(r),{recorded:true}));
                return [b,r.controller,r.band,kst(r.first_at),kst(r.last_at),
                  incidentStateWithDuration(r),
                  (r.evidence?.candidates||[]).map(x=>candidateLabels[x.code]||x.code).join(" / ")||"원인 미확인",
                  incidentVerdict(r),act];
              })));
          if(inc.total>inc.size||(incidentsHubState.formalPage||1)>1){
            openSec.append(renderObsPager(inc.total,inc.page,inc.size,p=>{incidentsHubState.formalPage=p;loadCurrent();}));
          }
        }else{
          const goManual=el("button","시간대별 조회 열기");
          goManual.type="button";
          goManual.addEventListener("click",()=>{incidentsHubState.tab="manual";renderApRecords();});
          openSec.append(el("p","미종결 RF 위험 기록이 없습니다. 발생 시각으로 저장된 무선 품질을 확인할 수 있습니다."),goManual);
        }
        if(!qualityOnly)out.push(openSec);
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

}

function renderStoredMeasurements(body,incidentsHubState,detail=null){
  const hub=body;
  const active=()=>!expired&&hub.isConnected&&(!detail||detail.valid());
  const localId=name=>detail?"ap-"+name:name;
  body.classList.add("ap-history-form");
  const intro=diagnosticNote(localId("manual-intro"),"저장된 자료 기준","조회 범위와 한계",
    "저장된 무선 품질만으로 장애 원인이나 이용자 영향을 확정할 수 없습니다. 과거 단말별 접속 이력과 무선 사용 시간은 제공하지 않습니다.");
  const form=el("form",null,"manual-inv-form");
  form.id=localId("manual-inv-form");

  const kindWrap=el("label","조회 대상");
  const kindSel=el("select");kindSel.id=localId("manual-target-kind");
  for(const [val,lbl] of [["wlc","전체 AP"],["ap","개별 AP"],["radio","Radio"],["client","현재 임시 단말"]]){
    if(val==="client"&&!(incidentsHubState.targetKind==="client"&&incidentsHubState.targetId))continue;
    kindSel.append(new Option(lbl,val));
  }
  kindSel.value=incidentsHubState.targetKind||"wlc";
  kindWrap.append(kindSel);

  const targetWrap=el("label","대상 선택");
  const targetSel=el("select");targetSel.id=localId("manual-target-select");
  targetSel.append(new Option("대상 목록 조회 중…",""));
  targetWrap.append(targetSel);

  const targetSearch=el("div",null,"panel-tools");
  const targetQuery=el("input"),searchTargets=el("button","전체 대상 찾기");
  targetQuery.id=localId("manual-target-query");targetQuery.type="search";targetQuery.maxLength=128;
  targetQuery.setAttribute("aria-label","조회 대상 검색");
  targetQuery.placeholder="AP명 · WLC · 설치 위치";
  const back=el("button","이전 대상"),forward=el("button","다음 대상"),pageText=el("span");
  pageText.setAttribute("role","status");
  back.type=forward.type=searchTargets.type="button";
  targetSearch.append(targetQuery,searchTargets,back,pageText,forward);

  const resWrap=el("label","자료 집계 간격");
  const resSel=el("select");resSel.id=localId("manual-resolution");
  for(const [val,lbl] of [["raw","원본 관측 (최대 7일)"],["5m","5분 집계 (최대 30일)"],["1h","1시간 집계 (최대 365일)"]]){
    resSel.append(new Option(lbl,val));
  }
  resSel.value=incidentsHubState.resolution||"raw";
  resWrap.append(resSel);

  const hoursWrap=el("label","조회 기간");
  const hoursSel=el("select");hoursSel.id=localId("manual-hours");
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
  const endInput=el("input");endInput.id=localId("manual-end");endInput.type="datetime-local";
  endInput.value=incidentsHubState.endValue||new Date((Math.ceil(Date.now()/60000)*60+60+32400)*1000).toISOString().slice(0,16);
  endWrap.append(endInput);

  const reportMode=el("select");reportMode.id=localId("manual-window-kind");
  reportMode.append(new Option("발생 시각 전후","report"),new Option("기간 지정","range"));
  reportMode.value=incidentsHubState.reportTime?"report":"range";
  const modeWrap=el("label","조회 기준");modeWrap.append(reportMode);
  const reportInput=el("input");reportInput.id=localId("manual-report-at");reportInput.type="datetime-local";
  const nowKst=()=>new Date(Date.now()+32400000).toISOString().slice(0,16);
  reportInput.value=incidentsHubState.reportValue||nowKst();
  const reportWrap=el("label","발생 시각 (KST)");reportWrap.append(reportInput);
  const radius=el("select");radius.id=localId("manual-report-radius");
  for(const n of [15,30,60])radius.append(new Option("앞뒤 "+n+"분",String(n)));
  radius.value=incidentsHubState.radius||"15";
  const radiusWrap=el("label","조회 범위");radiusWrap.append(radius);
  const runBtn=el("button","기간별 조회");
  runBtn.type="submit";runBtn.id=localId("manual-run-btn");
  const unavailableNote=el("span",null,"obs-note");
  unavailableNote.setAttribute("role","status");
  const retryTargets=el("button","대상 목록 다시 불러오기");
  retryTargets.id=localId("manual-target-retry");retryTargets.type="button";retryTargets.hidden=true;
  form.append(kindWrap,targetSearch,targetWrap,modeWrap,reportWrap,radiusWrap,resWrap,hoursWrap,endWrap,runBtn,unavailableNote,retryTargets);
  function updateWindowMode(){
    const around=reportMode.value==="report";
    reportWrap.hidden=radiusWrap.hidden=!around;
    resWrap.hidden=hoursWrap.hidden=endWrap.hidden=around;
    runBtn.textContent=around?"발생 시각 전후 조회":"기간별 조회";
    incidentsHubState.reportTime=around;
  }
  updateWindowMode();

  const resultBox=el("div");resultBox.id=localId("manual-inv-result");
  const jobsNode=jobsPanel();

  const guide=el("p","장애 기록이 없어도 저장된 무선 품질을 조회할 수 있습니다. 장비에 추가로 접속하거나 신고를 등록하지 않습니다.","obs-note");
  const queue=el("details",null,"manual-queue");
  queue.append(el("summary","추가 조회 승인 및 진행 상태"),jobsNode);
  if(detail){
    kindWrap.hidden=targetWrap.hidden=true;
    kindSel.disabled=true;
  }
  const progress=el("div",null,"ap-investigation-progress");
  progress.setAttribute("role","status");
  body.replaceChildren(guide,form,progress,resultBox,intro,queue);

  const ALL_WLCS="*";
  let analysisSequence=0, targetPage=1, targetAvailable=false, roster=[];
  const scope=boardFilters.controller||(!primaryScopeSelected()&&!detail?.radioId&&detail?.controller)||"";
  const scopeKey=()=>incidentScopeParams(new URLSearchParams()).toString();
  const initialScope=scopeKey();
  function resetAnalysis(){
    analysisSequence++;
    runBtn.disabled=!targetAvailable||!targetSel.value;
    progress.replaceChildren();
    resultBox.replaceChildren(el("p",reportMode.value==="report"?
      "발생 시각과 앞뒤 범위를 선택하세요. 원본 관측은 최대 7일간 보관합니다. 더 오래된 자료는 기간 지정에서 집계 이력을 확인하세요.":
      "대상과 기간을 선택해 저장된 이력을 조회하세요.","obs-note"));
  }
  async function populateTargets(){
    if(!active())return;
    const kind=kindSel.value, wanted=incidentsHubState.targetKind===kind?incidentsHubState.targetId:"";
    resetAnalysis();
    const reqId=++incidentsHubState.serial;
    targetAvailable=false;retryTargets.hidden=true;
    unavailableNote.textContent="";
    targetSel.disabled=runBtn.disabled=back.disabled=forward.disabled=true;
    targetSearch.hidden=!!detail||kind==="client"||kind==="wlc";
    targetWrap.hidden=!!detail||kind==="wlc";
    targetSel.replaceChildren(new Option("목록 불러오는 중…",""));
    try{
      const params=incidentScopeParams(new URLSearchParams({kind,page:String(targetPage),size:"50"}));
      if(detail&&scope)params.set("controller",scope);
      if(targetQuery.value.trim())params.set("q",targetQuery.value.trim());
      if(kind!=="wlc"&&wanted)params.set("wanted",wanted);
      const data=await request("/api/incidents/targets?"+params);
      if(!active()||reqId!==incidentsHubState.serial)return;
      const opts=data.rows||[];
      const total=data.total||0;
      targetPage=data.page||1;
      const wholeScope=kind==="wlc"&&!detail&&!scope&&!targetQuery.value.trim();
      roster=wholeScope&&total>1?opts.map(item=>item.id):[];
      // The server is authoritative even when the WLC selector is paged.
      // Do not present the first page as a complete list of controllers.
      if(roster.length){
        for(let i=1;i<=Math.ceil(total/50);i++){
          if(i===targetPage)continue;
          const pageParams=new URLSearchParams(params);
          pageParams.delete("wanted");pageParams.set("page",String(i));
          const next=await request("/api/incidents/targets?"+pageParams);
          if(!active()||reqId!==incidentsHubState.serial)return;
          if(next.total!==total||next.page!==i||next.observation_scope?.problem)throw Error("조회 범위 변경");
          roster.push(...next.rows.map(item=>item.id));
        }
        if(roster.length!==total||new Set(roster).size!==total)throw Error("조회 대상 변경");
      }
      if(kind==="wlc"&&!targetQuery.value.trim()&&total<=50)targetSearch.hidden=true;
      back.hidden=forward.hidden=pageText.hidden=total<=50;
      const unavailable=data.observation_scope?.problem||data.observation_scope?.history_basis==="membership_unconfirmed";
      unavailableNote.textContent=unavailable?"당시 WLC 소속을 확인할 수 없어 이 범위에서는 조회할 수 없습니다.":"";
      pageText.textContent=total+"대 · "+targetPage+" / "+Math.max(1,Math.ceil(total/50))+"쪽";
      back.disabled=targetPage<=1;forward.disabled=targetPage*50>=total;
      targetSel.replaceChildren();
      if(roster.length)targetSel.append(new Option("전체 AP",ALL_WLCS));
      else for(const item of opts)targetSel.append(new Option(item.label,item.id));
      const desired=kind==="wlc"?scope:wanted;
      const missing=Boolean(desired&&!opts.some(r=>r.id===desired));
      if(!opts.length||missing){
        targetSel.prepend(new Option(missing?"대상 만료 또는 소속 변경 · 재선택 필요":"보존된 대상 없음",""));
        targetSel.value="";
        resultBox.replaceChildren(el("p",kind==="client"?
          "현재 단말 문맥을 확인할 수 없습니다. 단말 화면에서 다시 선택하세요.":
          "대상 식별 또는 보존 자료가 부족합니다. 조회 범위와 기간을 확인하고 다시 선택하세요."));
      }else if(desired)targetSel.value=desired;
      targetSel.disabled=!!detail;
      targetAvailable=!unavailable&&opts.length>0;
      runBtn.disabled=!targetAvailable||!targetSel.value;
      if(incidentsHubState.autoRun&&incidentsHubState.targetKind===kind){
        incidentsHubState.autoRun=false;
        if(!missing&&wanted&&(targetSel.value===wanted||kind==="wlc"))runAnalysis();
      }
    }catch{
      if(active()&&reqId===incidentsHubState.serial){
        targetSel.replaceChildren(new Option("대상 목록 조회 불가 · 다시 조회하세요.",""));
        unavailableNote.textContent="조회 대상을 불러오지 못했습니다. 입력한 조회 조건은 유지됩니다.";
        retryTargets.hidden=false;
        pageText.textContent="총계 미확인";
      }
    }
  }
  function changeTargets(page){
    targetPage=page;incidentsHubState.targetId="";incidentsHubState.autoRun=false;
    populateTargets();
  }
  retryTargets.onclick=populateTargets;
  targetQuery.oninput=()=>{
    ++incidentsHubState.serial;
    targetAvailable=false;retryTargets.hidden=true;unavailableNote.textContent="";
    resetAnalysis();runBtn.disabled=true;targetSel.disabled=true;
  };
  targetQuery.onkeydown=event=>{if(event.key==="Enter"){event.preventDefault();changeTargets(1);}};
  searchTargets.onclick=()=>changeTargets(1);
  back.onclick=()=>changeTargets(targetPage-1);forward.onclick=()=>changeTargets(targetPage+1);
  targetSel.onchange=()=>{incidentsHubState.targetId=targetSel.value;runBtn.disabled=!targetAvailable||!targetSel.value;};
  async function runAnalysis(){
    if(!active()||runBtn.disabled)return;
    if(scopeKey()!==initialScope){
      if(!detail)renderApRecords();
      return;
    }
    const kind=kindSel.value;
    const targetId=(targetSel.value||"").trim();
    if(!targetId){
      resultBox.replaceChildren(el("p","대상을 다시 선택하세요."));
      return;
    }
    const around=reportMode.value==="report";
    const reportAt=Date.parse(reportInput.value+"+09:00")/1000;
    const now=Math.floor(Date.now()/1000), span=Number(radius.value)*60;
    if(around&&(!Number.isInteger(reportAt)||reportAt>now||reportAt<now-7*86400)){
      resultBox.replaceChildren(el("p","최근 7일 이내의 발생 시각을 입력하세요. 이전 기록은 기간 지정에서 5분·1시간 집계를 확인하세요."));
      return;
    }
    // The history store uses [start, end), so include a sample precisely at +span.
    // Freeze the actual cutoff once, including for retries and exports. A future
    // minute in the range picker must not advance the authorized time window.
    const endSec=around?Math.min(now,reportAt+span)+1:Math.min(now+1,Date.parse(endInput.value+"+09:00")/1000);
    const startSec=around?Math.max(now-7*86400,reportAt-span):endSec-Number(hoursSel.value)*3600;
    if(!Number.isFinite(endSec)||startSec<0||startSec>=endSec){
      resultBox.replaceChildren(el("p","유효한 조회 시간 범위를 선택하세요."));
      return;
    }
    incidentsHubState.targetKind=kind;
    incidentsHubState.targetId=targetId;
    incidentsHubState.resolution=resSel.value;
    incidentsHubState.hours=hoursSel.value;
    if(around){
      incidentsHubState.reportValue=reportInput.value;
      incidentsHubState.radius=radius.value;
    }else incidentsHubState.endValue=endInput.value;

    const reqId=++analysisSequence;
    runBtn.disabled=true;
    resultBox.replaceChildren();
    progress.textContent="저장된 측정값 조회 중…";
    const q=new URLSearchParams({
      target_kind:kind,target_id:targetId,...(scope?{controller:scope}:{}),
      start:String(startSec),end:String(endSec),resolution:around?"raw":resSel.value,
      ...(around?{report_at:String(reportAt)}:{}),
    });
    const valid=()=>active()&&reqId===analysisSequence&&initialScope===scopeKey();
    if(kind==="ap"&&!scope&&q.get("resolution")==="raw")applyObservationScope(q);
    const load=params=>request("/api/incidents/manual-investigation?"+params);
    function displayError(error){
      const label=error.status===409?"조회 대상이 변경되었거나 만료되었습니다. 다시 조회하세요.":
        error.status===400?"WLC와 조회 시간, 자료 보존 기간을 확인하세요.":
        error.status===403?"이 자료를 조회할 권한이 없습니다.":"저장된 이력을 조회하지 못했습니다. 다시 조회하세요.";
      progress.textContent=label;
      resultBox.replaceChildren();
    }
    if(kind!=="wlc"){
      try{
        const report=await load(q);
        if(valid()){
          progress.replaceChildren();
          renderManualReport(report,q);
        }
      }catch(error){if(valid())displayError(error);}
      finally{if(valid())runBtn.disabled=false;}
      return;
    }

    // One serial scan per authorized WLC. Its pages stay in their original
    // slots on retry. A shared token binds all controllers to the same query.
    const grouped=targetId===ALL_WLCS;
    const ids=grouped?roster:[targetId];
    if(grouped)q.set("all_wlcs","1");
    const scans=ids.map(id=>({id,pages:new Map(),total:1,latest:null,
      findings:[],measured:0,known:0,complete:false}));
    const position={pageIndex:0,filter:"review",openId:null,explicit:false};
    let snapshot="",finished=false,loading=false;
    const current=scans[0];
    const rank={danger:0,watch:1,incomplete:2,normal_reference:3,unmeasured:4};
    const status=el("span"),bar=el("progress");
    bar.setAttribute("aria-label",grouped?"조회한 WLC":"조회한 Radio");
    const mismatch=()=>{throw Object.assign(Error("조회 범위 불일치"),{status:409});};
    const paramsFor=scan=>{
      const params=new URLSearchParams(q);
      params.set("target_id",scan.id);
      if(snapshot)params.set("snapshot",snapshot);
      return params;
    };
    function showReport(){
      if(!valid())return;
      const win=scans.find(scan=>scan.latest)?.latest.window;
      if(!win){
        resultBox.replaceChildren();
        return;
      }
      renderPeriodList(scans,win,paramsFor,finished,loading,position,showReport);
    }
    function accept(scan,report,index){
      const batch=report.batch,cov=report.coverage,rows=report.findings;
      if(report.target?.id!==scan.id||!batch?.snapshot||batch.index!==index||
         !Number.isSafeInteger(batch.total)||batch.total<index||!Number.isSafeInteger(cov?.radios_in_scope)||
         !Array.isArray(rows)||rows.some(row=>row.controller!==scan.id)||
         (snapshot&&snapshot!==batch.snapshot)||(scan.latest&&(scan.total!==batch.total||scan.known!==cov.radios_in_scope)))mismatch();
      if(!snapshot&&grouped){
        const members=new Set(batch.controllers);
        if(members.size!==ids.length||ids.some(id=>!members.has(id)))mismatch();
      }
      snapshot=batch.snapshot;
      scan.latest=report;scan.total=batch.total;scan.known=cov.radios_in_scope;
      scan.pages.set(index,rows);
      scan.measured+=rows.filter(row=>row.samples>0).length;
    }
    function summarize(scan){
      const rows=[...scan.pages.keys()].sort((a,b)=>a-b).flatMap(i=>scan.pages.get(i));
      if(rows.length>scan.known||new Set(rows.map(r=>r.radio_id)).size!==rows.length)mismatch();
      scan.complete=scan.pages.size===scan.total;
      if(scan.complete&&(!scan.latest?.batch.complete||rows.length!==scan.known))mismatch();
      scan.findings=rows.sort((a,b)=>(rank[a.status]??5)-(rank[b.status]??5));
    }
    async function loadAll(){
      if(!valid()||loading)return;
      loading=true;
      runBtn.disabled=true;
      progress.replaceChildren(bar,status);
      try{
        showReport();
        for(const scan of scans){
          if(scan.complete)continue;
          for(let index=1;index<=scan.total;index++){
            if(!valid())return;
            if(scan.pages.has(index))continue;
            bar.max=grouped?ids.length:Math.max(1,scan.known);
            bar.value=grouped?scans.filter(item=>item.complete).length:scan.findings.length;
            status.textContent=(grouped?"WLC "+bar.value+" / "+ids.length+"대 완료 · ":"")+scan.id+
              (scan.latest?" · Radio "+scan.findings.length+" / "+scan.known+"개 조회 완료 · "+index+"쪽 조회 중":" 조회 중");
            const params=paramsFor(scan);
            params.set("batch",String(index));
            let report;
            try{report=await load(params);}
            catch(error){
              if(!valid())return;
              if([400,401,403,409].includes(error.status))throw error;
              continue;
            }
            if(!valid())return;
            accept(scan,report,index);
            summarize(scan);
            if(!scan.complete||scan!==scans[scans.length-1])showReport();
          }
        }
        if(!valid())return;
        loading=false;
        const failed=scans.filter(scan=>!scan.complete);
        const count=scans.reduce((n,s)=>n+s.findings.length,0);
        const measured=scans.reduce((n,s)=>n+s.measured,0);
        const uncertain=scans.filter(s=>s.latest?.coverage.history_basis==="membership_unconfirmed")
          .reduce((n,s)=>n+s.findings.length-s.measured,0);
        finished=failed.length===0;
        if(!finished){
          const retry=el("button",grouped?"실패한 WLC만 다시 조회":"실패한 항목 다시 조회");
          retry.type="button";retry.onclick=loadAll;
          const label=grouped?"WLC "+(ids.length-failed.length)+" / "+ids.length+"대 완료 · "+failed.length+"대 조회 실패 ("+
            failed.map(item=>item.id).join(", ")+")":
            !current.latest?current.id+" 조회 실패":current.id+" · Radio "+count+"개 조회 성공 · "+(current.known-count)+"개 조회 실패";
          progress.replaceChildren(el("span",label+(count?" · 조회된 자료만 표시합니다.":" · 표시할 결과가 없습니다.")),retry);
        }else{
          const prefix=grouped?"WLC "+ids.length+" / "+ids.length+"대 조회 완료":current.id+" · 조회 완료";
          progress.textContent=prefix+" · Radio "+count+"개 · 측정값 확인 "+measured+"개 · 측정 기록 없음 "+
            (count-measured-uncertain)+"개"+(uncertain?" · 당시 소속 확인 불가 "+uncertain+"개":"");
        }
        showReport();
      }catch(error){if(valid())displayError(error);}
      finally{if(valid())runBtn.disabled=false;}
    }
    await loadAll();
  }

  const historyMetrics=[["utilization","사용률","%"],["interference","간섭률","%"],["noise","잡음"," dBm"]];
  const historyGrades={danger:"위험",watch:"주의",normal_reference:"기준 이내"};
  const historyRank={danger:0,watch:1,normal_reference:2};
  const historyTime=stamp=>new Date((stamp+32400)*1000).toISOString().slice(0,19).replace("T"," ");
  // Use the classification stored with the sample, never today's display thresholds.
  function historyPoint(key,point,win,showName=false){
    const node=el("span",null,"history-reading");
    if(!point){node.textContent="—";return node;}
    const [,name,unit]=historyMetrics.find(([metric])=>metric===key);
    const aggregate=win.resolution==="raw"?"":win.resolution==="5m"?"최고 5분 평균 ":"최고 1시간 평균 ";
    const full=historyTime(point.at);
    const short=historyTime(win.start).slice(0,10)===historyTime(win.end-1).slice(0,10);
    const clock=stamp=>historyTime(stamp).slice(short?11:0,point.end?16:19);
    const when=point.end?clock(point.at)+" ~ "+clock(point.end):clock(point.at);
    const value=el("strong",aggregate+name+" "+Number(point.value.toFixed(2))+unit);
    appendRfBar(value,key,point.value,point.level,"history-percent");
    node.append(value,el("time",when),el("small",historyGrades[point.level]||"당시 기준 미확인"));
    const radio=[point.band,Number.isSafeInteger(point.channel)?"CH "+point.channel:""].filter(Boolean);
    if(showName&&point.ap_name)radio.push("당시 "+point.ap_name);
    if(radio.length)node.append(el("span",radio.join(" · "),"history-radio"));
    node.dataset.level=point.level||"unknown";
    node.title=[full+" KST",point.controller||"당시 소속 확인 불가",point.band].filter(Boolean).join(" · ");
    return node;
  }

  // Use the same controls and cells after reflow. Explicit roles keep the
  // header relationships when the narrow layout turns rows into grids.
  function historyTable(labels,rows){
    const wrap=table(labels,rows,false);
    wrap.classList.add("history-table");
    const grid=wrap.querySelector("table");
    grid.setAttribute("role","table");
    grid.tHead.setAttribute("role","rowgroup");
    grid.tBodies[0].setAttribute("role","rowgroup");
    for(const row of grid.rows){
      row.setAttribute("role","row");
      for(const cell of row.cells){
        if(cell.tagName==="TH"){
          cell.scope="col";
          cell.setAttribute("role","columnheader");
        }else{
          cell.setAttribute("role","cell");
          const label=el("span",null,"obs-card-label");
          label.setAttribute("aria-hidden","true");
          label.dataset.label=labels[cell.cellIndex];
          cell.prepend(label);
        }
      }
    }
    return wrap;
  }

  function periodBand(row){
    return row.period_bands?.join(" / ")||"당시 대역 미확인";
  }

  // A Radio slot can change bands. Number colliding Radios consistently in
  // the all-AP results and the single-AP drawer, independent of severity order.
  function comparisonRadioLabels(rows){
    const byAp=new Map(),labels=new Map();
    for(const row of rows){
      const id=row.physical_ap_id||row.radio_id;
      if(!byAp.has(id))byAp.set(id,[]);
      byAp.get(id).push(row);
    }
    for(const group of byAp.values()){
      const first=new Map(),duplicates=new Set();
      for(const row of group){
        for(const band of new Set([row.band,...(row.period_bands||[])])){
          if(!band)continue;
          if(first.has(band)){
            duplicates.add(first.get(band));
            duplicates.add(row);
          }else first.set(band,row);
        }
      }
      const numbered=[...duplicates].sort((a,b)=>(a.band||"").localeCompare(b.band||"")||
        (a.channel??234)-(b.channel??234)||a.radio_id.localeCompare(b.radio_id));
      numbered.forEach((r,index)=>labels.set(r.radio_id," · Radio "+(index+1)));
    }
    return labels;
  }

  function periodApLabel(current,names=[],more=false){
    return names.length?"당시 "+names.slice(0,3).join(" / ")+(more||names.length>3?" 외":"")+" · 현재 "+current:current;
  }

  function periodComparison(row,win,radioSuffix="",grouped=false){
    const block=el("div",null,"report-radio-comparison");
    const changed=row.recent?.band&&row.period_bands?.length&&!row.period_bands.includes(row.recent.band);
    const prefix=grouped&&row.previous_ap_names?.length?"":periodApLabel(row.ap_name,row.previous_ap_names,row.more_ap_names)+" · ";
    block.append(el("h5",prefix+(changed?"당시 ":"")+periodBand(row)+radioSuffix));
    if(Number.isSafeInteger(win.report_at)){
      const sides=[["before","발생 전"],["at","발생 시각"],["after","발생 후"],["recent","최근 측정"]];
      const points=sides.map(([side,label])=>{
        const current=side==="recent", point=current?row.recent:row.report_samples?.find(p=>p.offset===side);
        const reason=current?({paused:"수집 일시정지",delayed:"수집 지연",owner_unconfirmed:"소속 미확인",
          unmeasured:"미측정"}[point?.status]||(point?.status==="observed"&&point.controller===row.controller?"":"최근 측정값 없음")):
          point?"":row.history_basis==="membership_unconfirmed"?"당시 소속 확인 불가":
          row.identity_mismatch?"당시 AP 미확인":"미측정 · 해당 시각 측정 기록 없음";
        const stamp=el("div");
        stamp.append(el("strong",label));
        if(current)stamp.append(el("span","비교용","history-reference"));
        const at=point?.at??(side==="at"?win.report_at:null);
        if(Number.isSafeInteger(at))stamp.append(el("small",historyTime(at)));
        if(reason){
          stamp.append(el("small",reason));
          return [stamp,"—","—","—","—","—"];
        }
        stamp.append(el("small",(point.band||"대역 미확인")+" · "+(point.controller||"당시 소속 확인 불가")));
        if(row.multiple_period_names&&point.ap_name)stamp.append(el("small","당시 "+point.ap_name));
        if(point.policy_unknown)stamp.append(el("small","당시 기준 미확인"));
        const values=historyMetrics.map(([key,,unit])=>{
          const cell=el("span",Number.isFinite(point[key])?point[key]+unit:"미측정");
          const level=point.levels?.[key];
          appendRfBar(cell,key,point[key],level,"history-percent");
          if(level==="danger"||level==="watch")cell.append(el("small",historyGrades[level]));
          return cell;
        });
        const count=point.client_count_unconfirmed?"확인 불가":point.clients==null?"미측정":point.clients+"대";
        return [stamp,point.channel??"미측정",...values,count];
      });
      block.append(historyTable(["측정 시각 (KST)","채널","사용률","간섭률","잡음","단말"],points));
      if(points.some(cells=>cells[5]==="확인 불가"))
        block.append(el("p","해당 시각에 대역별로 측정한 단말 수인지 확인되지 않는 값은 제외했습니다.","obs-note"));
    }
    const peaks=el("div",null,"history-peaks");
    for(const [key] of historyMetrics){
      const top=row.metric_peaks?.[key],alert=row.metric_alerts?.[key];
      if(!top)continue;
      const item=el("div");
      item.append(historyPoint(key,top,win,row.multiple_period_names),el("small",top.controller||"당시 소속 확인 불가"));
      if(alert&&alert.at!==top.at){
        item.append(historyPoint(key,alert,win,row.multiple_period_names),el("small",alert.controller||"당시 소속 확인 불가"));
      }
      peaks.append(item);
    }
    if(peaks.childElementCount){
      block.append(el("p",win.resolution==="raw"?"기간 중 지표별 최댓값과 주요 이상 수치":"기간 중 지표별 평균값 비교","obs-note"),peaks);
    }
    return block;
  }

  const historyNameOrder=new Intl.Collator("ko",{numeric:true});
  function periodGroups(scans){
    const groups=new Map(), names=new Map(), unidentified=[];
    for(const scan of scans)for(const row of scan.findings){
      const id=row.physical_ap_id;
      if(!unified.operatorApToken(id)){unidentified.push(row);continue;}
      if(!groups.has(id))groups.set(id,{id,name:row.ap_name,radios:[],owners:new Set(),status:"normal",
        priority:2,notes:new Set(),points:{}});
      const ap=groups.get(id);
      ap.radios.push(row);
      if(row.last_at!=null&&row.last_at>(ap.last||0)){ap.last=row.last_at;ap.name=row.ap_name;}
      for(const owner of row.period_controllers||[])ap.owners.add(owner);
      if(row.history_basis==="membership_unconfirmed")ap.notes.add("당시 소속 확인 불가");
      else if(row.identity_mismatch)ap.notes.add("당시 AP 미확인");
      else if(!row.samples)ap.notes.add("측정 기록 없음");
      if(row.policy_unknown_samples)ap.notes.add("당시 기준 미확인");
      if(row.incomplete_samples)ap.notes.add("일부 지표 미측정");
      if(row.truncated)ap.notes.add("일부 기록만 확인");
      if(row.status==="danger"||row.status==="watch"){
        ap.status="review";
        ap.priority=Math.min(ap.priority,historyRank[row.status]);
      }else if(ap.status!=="review"&&(row.status!=="normal_reference"||ap.notes.size))ap.status="unknown";
      for(const [key] of historyMetrics){
        const point=row.metric_alerts?.[key]||row.metric_peaks?.[key];
        if(!point)continue;
        const prior=ap.points[key],rank=historyRank[point.level]??2;
        const oldRank=historyRank[prior?.level]??2;
        if(!prior||rank<oldRank||rank===oldRank&&point.value>prior.value)ap.points[key]=point;
      }
    }
    const list=[...groups.values()];
    for(const ap of list)names.set(ap.name,(names.get(ap.name)||0)+1);
    for(const ap of list){
      const owner=ap.owners.size?[...ap.owners].sort().join(" / "):"당시 소속 확인 불가";
      const previous=[...new Set(ap.radios.flatMap(row=>row.previous_ap_names||[]))];
      ap.multipleNames=previous.length>1||ap.radios.some(row=>row.multiple_period_names);
      ap.label=periodApLabel(ap.name,previous,ap.radios.some(row=>row.more_ap_names))+
        (names.get(ap.name)>1?" · "+owner:"");
    }
    list.sort((a,b)=>a.priority-b.priority||historyNameOrder.compare(a.name,b.name)||a.id.localeCompare(b.id));
    return {list,unidentified};
  }

  function periodExports(scans,paramsFor){
    const links=el("div",null,"manual-inv-actions");
    for(const scan of scans)for(const [ext,label] of [["csv","CSV"],["html","HTML"]]){
      const a=el("a",scan.id+" · "+label);
      a.href="/api/incidents/manual-investigation."+ext+"?"+paramsFor(scan);
      a.download="awqm-manual-investigation."+ext;
      a.dataset.manualExport=ext;
      queueReportDownload(a);
      links.append(a);
    }
    const exports=el("details",null,"field-record");
    exports.append(el("summary","조회 결과 저장 (CSV · HTML)"),
      el("p","조회 대상 Radio의 소속 WLC별로 저장합니다. 측정 당시 WLC는 각 수치에서 확인하세요.","obs-note"),links);
    return exports;
  }

  function renderPeriodList(scans,win,paramsFor,finished,loading,position,refresh){
    const origin=resultBox.contains(lastFocus)&&lastFocus?.dataset.historyDetail?lastFocus:null;
    const {list,unidentified}=periodGroups(scans);
    const counts={review:0,unknown:0,normal:0,all:list.length};
    for(const ap of list)counts[ap.status]++;
    // Only the completed list can tell us whether no AP needs review. Never
    // override a filter, a page or a detail the operator selected meanwhile.
    if(finished&&!position.explicit&&!position.openId&&!counts.review&&counts.unknown)
      position.filter="unknown";
    const filters=el("div",null,"investigation-controllers");
    filters.setAttribute("role","group");filters.setAttribute("aria-label","조회 기간의 AP 판정");
    const out=[el("p",historyTime(win.start)+" ~ "+historyTime(win.end-1)+" KST · 측정 당시 기준"+
      (finished?"":loading?" · 전체 조회 후 대수가 확정됩니다.":" · 조회 실패로 전체 대수를 확정할 수 없습니다."),"obs-note"),filters];
    const event=Number.isSafeInteger(win.report_at);
    if(scans.some(scan=>scan.latest?.coverage.history_basis==="membership_unconfirmed"))
      out.push(el("p","당시 소속 확인 불가 · 해당 구간은 AP 판정에서 제외했습니다.","notice"));
    else if(win.resolution!=="raw")
      out.push(el("p","집계 기록은 당시 WLC 소속을 확인할 수 없습니다. 하루가 끝난 뒤 집계된 구간만 표시합니다.","obs-note"));
    if(scans.some(scan=>scan.latest?.coverage.policy_unconfirmed))
      out.push(el("p","당시 기준 미확인 · 적용 기준이 없는 측정값은 판단 불가에서 확인할 수 있습니다.","obs-note"));
    const choices=[["review","확인 필요"],["unknown","판단 불가"],["normal","정상"],["all","전체 AP"]];
    for(const [key,label] of choices){
      const suffix=finished?" "+counts[key]+"대":key==="review"&&counts.review?" "+counts.review+"대 발견":"";
      const button=el("button",label+suffix);button.type="button";
      button.dataset.historyFilter=key;
      button.setAttribute("aria-pressed",String(key===position.filter));
      button.onclick=()=>{
        Object.assign(position,{filter:key,openId:null,pageIndex:0,explicit:true});
        refresh();
        resultBox.querySelector('[data-history-filter="'+key+'"]')?.focus({preventScroll:true});
      };
      filters.append(button);
    }
    const all=position.filter==="all"?list:list.filter(ap=>ap.status===position.filter);
    const index=all.findIndex(ap=>ap.id===position.openId);
    if(index>=0)position.pageIndex=Math.floor(index/50);
    position.pageIndex=Math.min(position.pageIndex,Math.max(0,Math.ceil(all.length/50)-1));
    const first=position.pageIndex*50, shown=all.slice(first,first+50);
    if(all.length>50){
      const nav=el("div",null,"panel-tools");
      nav.append(el("span","AP "+(first+1)+"–"+(first+shown.length)+(finished?" / "+all.length+"대":" · 조회된 결과")));
      for(const [label,step] of [["이전 결과",-1],["다음 결과",1]]){
        const button=el("button",label);button.type="button";
        button.disabled=first+step*50<0||first+step*50>=all.length;
        button.onclick=()=>{position.explicit=true;position.openId=null;position.pageIndex+=step;refresh();resultBox.scrollIntoView({block:"nearest"});};
        nav.append(button);
      }
      out.push(nav);
    }
    const section=el("section",null,"report-comparison history-ap-list");section.id=localId("manual-report-comparison");
    // A later Radio of the same physical AP may promote it out of the active
    // filter. Keep the opened row visible without changing the filter totals.
    if(position.openId&&index<0){
      const moved=list.find(ap=>ap.id===position.openId);
      if(moved){
        shown.unshift(moved);
        section.append(el("p","추가 측정값으로 판정이 바뀌었습니다. 열어 둔 AP는 상세를 닫을 때까지 함께 표시합니다.","obs-note"));
      }
    }
    if(shown.length){
      const rows=shown.map(ap=>{
        const button=el("button",ap.label);button.type="button";
        button.dataset.resultRadio=ap.radios[0].radio_id;
        button.dataset.historyAp=ap.id;
        button.setAttribute("aria-expanded",String(ap.id===position.openId));
        button.onclick=()=>{
          position.openId=position.openId===ap.id?null:ap.id;
          refresh();
          resultBox.querySelector('[data-history-ap="'+ap.id+'"]')?.focus({preventScroll:true});
        };
        const status=el("span",choices.find(([id])=>id===ap.status)[1]);
        status.dataset.historyStatus=ap.status;
        if(ap.notes.size)status.append(el("small",[...ap.notes].join(" · ")));
        const points=el("div",null,"history-points");
        for(const [key] of historyMetrics){
          const point=ap.points[key];
          if(point&&(ap.status!=="review"||["watch","danger"].includes(point.level)))points.append(historyPoint(key,point,win,ap.multipleNames));
        }
        return [button,status,points.childElementCount?points:"—"];
      });
      const wrap=historyTable(["AP","조회 기간 판정","측정값 · 시각 (KST)"],rows);
      section.append(wrap);
      const selected=shown.find(ap=>ap.id===position.openId);
      if(selected){
        const tr=el("tr"),td=el("td"),panel=el("section",null,"history-detail");
        tr.setAttribute("role","row");td.setAttribute("role","cell");
        panel.id=localId("manual-history-detail");
        panel.append(el("h4",selected.label+(event?" · 발생 시각 "+historyTime(win.report_at)+" KST":" · 기간별 측정값")));
        if(event)panel.append(el("p","발생 전·후는 가장 가까운 측정값입니다. 최근 측정값은 조회 기간 판정에 포함하지 않습니다.","obs-note"));
        const radioLabel=comparisonRadioLabels(selected.radios);
        for(const row of selected.radios)panel.append(periodComparison(row,win,radioLabel.get(row.radio_id),!selected.multipleNames));
        const open=el("button","AP 상세 보기");open.type="button";
        const source=selected.radios.find(row=>row.radio_id===origin?.dataset.resultRadio)||selected.radios[0];
        open.dataset.resultRadio=source.radio_id;
        open.dataset.historyDetail=selected.id;
        if(origin?.dataset.historyDetail===selected.id&&origin.dataset.resultRadio===source.radio_id){
          if(origin.dataset.returnTop)open.dataset.returnTop=origin.dataset.returnTop;
          lastFocus=open;
        }
        open.onclick=()=>{
          if(!active()||!open.isConnected||initialScope!==scopeKey()||source.physical_ap_id!==selected.id||
             !unified.operatorApToken(source.radio_id)||scope&&scope!==source.controller)return;
          lastFocus=open;
          open.dataset.returnTop=String(open.getBoundingClientRect().top);
          openApDetail(selected.id,0,scope,null,event?
            {reportValue:reportInput.value,radius:radius.value,radioId:source.radio_id}:null);
        };
        panel.append(open);td.colSpan=3;td.append(panel);tr.append(td);
        wrap.querySelector('[data-history-ap="'+selected.id+'"]').closest("tr").after(tr);
      }
    }else section.append(el("p",!finished?(loading?"AP를 조회하는 중입니다.":"조회된 자료에서 이 분류에 해당하는 AP를 찾지 못했습니다."):
        !list.length?"조회할 수 있는 물리 AP가 없습니다.":
        position.filter==="review"?"이 기간에 확인 필요로 판정된 AP가 없습니다.":"해당 분류의 AP가 없습니다.","obs-note"));
    out.push(section);
    if(unidentified.length){
      const unverified=el("details",null,"field-record");
      unverified.append(el("summary","물리 AP 미확인 · Radio "+unidentified.length+"개 (AP 대수에서 제외)"));
      for(const row of unidentified)unverified.append(periodComparison(row,win));
      out.push(unverified);
    }
    if(finished)out.push(periodExports(scans,paramsFor));
    const activeId=document.activeElement?.dataset.historyAp;
    const activeFilter=resultBox.contains(document.activeElement)&&document.activeElement.dataset.historyFilter;
    const refocus=origin&&document.activeElement===origin;
    resultBox.replaceChildren(...out);
    if(refocus&&lastFocus?.isConnected)lastFocus.focus({preventScroll:true});
    if(activeFilter)resultBox.querySelector('[data-history-filter="'+activeFilter+'"]')?.focus({preventScroll:true});
    if(activeId&&unified.operatorApToken(activeId))
      resultBox.querySelector('[data-history-ap="'+activeId+'"]')?.focus({preventScroll:true});
  }

  // Individual AP, Radio and temporary client investigations have no WLC batches.
  function renderManualReport(report,queryParams,pageIndex=0){
    const out=[];
    const t=report.target||{},win=report.window||{},cov=report.coverage||{};
    const eventWindow=Number.isSafeInteger(win.report_at);
    const rows=report.findings||[];
    const findings=rows.slice(pageIndex*50,(pageIndex+1)*50);
    const radioLabel=comparisonRadioLabels(rows);
    const detailsFor=row=>{
      const name=periodApLabel(row.ap_name,row.previous_ap_names,row.more_ap_names)+" · "+
        periodBand(row)+(radioLabel.get(row.radio_id)||"");
      if(detail||!unified.operatorApToken(row.physical_ap_id)||!row.controller||!Number.isSafeInteger(win.report_at))return name;
      const link=el("button",name);link.type="button";
      link.title="이 AP의 발생 시각 전후 조회";
      link.dataset.resultRadio=row.radio_id;
      link.dataset.resultWlc=row.controller;
      link.onclick=()=>{
        if(!active()||!link.isConnected)return;
        lastFocus=link;
        link.dataset.returnTop=String(link.getBoundingClientRect().top);
        openApDetail(row.physical_ap_id,0,row.controller,null,{reportValue:reportInput.value,radius:radius.value,radioId:row.radio_id});
      };
      return link;
    };
    if(rows.length>50){
      const nav=el("div",null,"panel-tools");
      for(const [label,step] of [["이전 결과",-1],["다음 결과",1]]){
        const button=el("button",label);button.type="button";
        button.disabled=pageIndex+step<0||(pageIndex+step)*50>=rows.length;
        button.onclick=()=>{
          renderManualReport(report,queryParams,pageIndex+step);
          resultBox.scrollIntoView({block:"nearest"});
        };
        nav.append(button);
      }
      nav.prepend(el("span","Radio "+(pageIndex*50+1)+"–"+(pageIndex*50+findings.length)+" / "+rows.length+"개"));
      out.push(nav);
    }
    const kpis=el("div",null,"kpis investigation-summary");
    kpis.append(
      metric("대상",t.label||t.id),
      metric("조회한 Radio",Number.isSafeInteger(cov.radios_analyzed)&&Number.isSafeInteger(cov.radios_in_scope)?cov.radios_analyzed+" / "+cov.radios_in_scope:"확인 불가"),
      metric("저장된 측정 기록",Number.isSafeInteger(cov.total_samples)?cov.total_samples+"건":"확인 불가"),
      metric("관련 RF 위험 기록",cov.related_incidents_total==null?"집계 확인 불가":
        cov.related_incidents_total===0?"저장된 위험 기록 없음":
        cov.related_incidents_truncated?cov.related_incidents_total+"건 중 "+report.related_incidents.length+"건 표시":cov.related_incidents_total+"건"),
      metric("분석 기준","저장된 측정값")
    );
    const compareAp=eventWindow&&t.kind==="ap";
    if(!compareAp)out.push(kpis);
    if(cov.history_basis==="membership_unconfirmed")
      out.push(el("p","당시 WLC 소속을 확인할 수 없어 일부 이력을 표시하지 않습니다.","notice"));
    // The backend stores an exclusive upper bound. Around an event the
    // final second is included, so show the selected endpoint to the user.
    out.push(el("p","조회 기간(KST) "+kst(win.start)+" ~ "+kst(eventWindow?win.end-1:win.end)+
      (eventWindow?"":" (종료 시각 제외)")+
      " · 자료 집계 간격 "+({raw:"원본", "5m":"5분","1h":"1시간"}[win.resolution]||"미확인"),"obs-note"));

    if(Number.isSafeInteger(win.report_at)){
      const comparison=el("section",null,"report-comparison");
      comparison.id=localId("manual-report-comparison");
      comparison.append(el("h4","발생 시각 "+kst(win.report_at)+" KST · 전후 관측"),
        el("p","발생 전·후는 가장 가까운 측정값입니다. 발생 시각에는 그 시각에 측정한 값만 표시합니다."+
          (t.kind==="ap"?" 최근 측정은 조회 시점의 같은 Radio 기준입니다.":" 단말 수는 해당 Radio의 관측값입니다."),"obs-note"));
      const cell=point=>{
        if(!point)return el("span",cov.history_basis==="membership_unconfirmed"?"당시 소속 확인 불가":"해당 시각 측정 기록 없음","obs-note");
        const node=el("div",null,"report-sample");
        node.append(el("strong",kst(point.at)+" KST"),
          el("span",[point.controller,point.band||"대역 미확인","채널 "+(point.channel??"미측정"),
            "단말 "+(point.clients==null?"미측정":point.clients+"대")].join(" · ")),
          el("span","사용률 "+(point.utilization==null?"미측정":point.utilization+"%")+
             " · 간섭 "+(point.interference==null?"미측정":point.interference+"%")+
             " · 잡음 "+(point.noise==null?"미측정":point.noise+" dBm")));
        return node;
      };
      const sides=[["before","발생 전"],["at","발생 시각"],["after","발생 후"]];
      if(compareAp&&findings.length){
        const ordered=[...findings].sort((a,b)=>Number(b.radio_id===detail?.radioId)-Number(a.radio_id===detail?.radioId));
        for(const row of ordered)comparison.append(periodComparison(row,win,radioLabel.get(row.radio_id)||""));
      }else if(findings.length){
        comparison.append(table(["AP · 대역",...sides.map(([,name])=>name)],findings.map(row=>[
          detailsFor(row),
          ...sides.map(([side])=>cell(row.report_samples?.find(r=>r.offset===side))),
        ])));
      }else comparison.append(el("p","이 범위에서 확인할 수 있는 Radio 관측이 없습니다."));
      out.push(comparison);
      if(compareAp)out.push(kpis);
    }
    const exportsBar=el("div",null,"manual-inv-actions");
    for(const [ext,label] of [["csv","조회 결과 저장 (CSV)"],["html","조회 결과 저장 (HTML)"]]){
      const a=el("a",queryParams.has("all_wlcs")?t.id+" "+label:label);
      a.href="/api/incidents/manual-investigation."+ext+"?"+queryParams;
      a.download="awqm-manual-investigation."+ext;
      a.dataset.manualExport=ext;
      queueReportDownload(a);
      exportsBar.append(a);
    }
    out.push(exportsBar);

    if(Array.isArray(report.missing_and_limits)&&report.missing_and_limits.length){
      const limBox=el("section",null,"manual-inv-limits");
      limBox.id=localId("manual-inv-limits");
      limBox.append(el("h4","자료 범위와 확인할 사항"));
      const ul=el("ul");
      for(const item of report.missing_and_limits)ul.append(el("li",item));
      limBox.append(ul);
      out.push(limBox);
    }

    const findSec=el("section",null,"inc-section");
    findSec.id=localId("manual-inv-findings");
    const reserveStatus=el("p","","obs-legacy-note");
    reserveStatus.setAttribute("role","status");
    findSec.append(
      el("h4","조회 기간의 Radio별 측정 결과 ("+rows.length+"개)"),
      diagnosticNote("manual-radio","측정 당시 기준","기준과 누락 자료",
        "각 지표를 측정할 때 적용한 기준으로 판정합니다. 기준을 확인할 수 없는 수치는 판정에서 제외합니다."),
      reserveStatus
    );
    if(findings.length){
      findSec.append(table(
        ["AP","당시 WLC","대역","조회 기간 판정","측정 수 (위험/주의/누락)","지표별 최댓값 · 시각 (KST)","확인 사유","상세 · 단말 정보 추가 조회"],
        findings.map(item=>{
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
          const metrics=el("div",null,"history-points");
          for(const [key] of historyMetrics)metrics.append(historyPoint(key,item.metric_peaks?.[key],win,item.multiple_period_names));
          return [
            periodApLabel(item.ap_name,item.previous_ap_names,item.more_ap_names),
            item.period_controllers?.join(" / ")||"미확인",periodBand(item)+(radioLabel.get(item.radio_id)||""),
            (manualFindingLabels[item.status]||"판정 보류")+(item.incomplete_samples&&item.status!=="incomplete"?" · 일부 지표 미측정":""),
            item.samples+" ("+item.danger_samples+"/"+item.watch_samples+"/"+item.incomplete_samples+")",
            metrics,cands,ctrlCell,
          ];
        })
      ));
    }else{
      findSec.append(el("p","선택한 대상에 해당하는 저장 Radio가 없습니다."));
    }
    out.push(findSec);

    const incSec=el("section",null,"inc-section");
    incSec.id=localId("manual-inv-incidents");
    incSec.append(el("h4","관련 RF 위험 기록 · 최대 50건"));
    if(cov.related_incidents_total==null)incSec.append(el("p","관련 RF 위험 기록을 확인할 수 없습니다."));
    else if(report.related_incidents?.length){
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
      incSec.append(el("p","해당 기간에 저장된 RF 위험 기록이 없습니다."));
    }
    out.push(incSec);

    const clRows=report.current_clients||report.current_attested_clients||[];
    if(t.kind==="client"||clRows.length){
      const clSec=el("section",null,"inc-section");
      clSec.id=localId("manual-inv-clients");
      clSec.append(el("h4","현재 연결 단말 · 과거 단말별 자료 없음"));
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

    if(detail&&compareAp)resultBox.querySelector(".report-comparison")?.scrollIntoView({block:"start"});
  }

  reportMode.onchange=()=>{updateWindowMode();resetAnalysis();};
  for(const field of [targetSel,resSel,hoursSel,endInput,reportInput,radius]){
    field.addEventListener("input",resetAnalysis);
  }
  kindSel.addEventListener("change",()=>{
    incidentsHubState.targetKind=kindSel.value;
    incidentsHubState.targetId="";
    incidentsHubState.targetLabel="";
    incidentsHubState.autoRun=false;
    targetQuery.value="";targetPage=1;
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

let displayReturnView=null;
const settingsControls = () => document.querySelectorAll("#settings-tabs [data-settings-tab]");
const settingsKeys = ["devices","collection","quality","data","display"];
const legacySettingsTabMap = {home:"devices",groups:"devices",account:"devices",hang:"quality",
  "advanced-menu":"devices",advanced:"collection",program:"display"};
let settingsTab="devices", diagScope="", restoring=false;
const isSettings=v=>["settings","admin"].includes(v);
function normalizeSettingsTab(tab){
  const mapped=Object.hasOwn(legacySettingsTabMap,tab)?legacySettingsTabMap[tab]:tab;
  return settingsKeys.includes(mapped)?mapped:null;
}
function syncSettingsTabs(){
  const bar=$("settings-tabs"),pane=$("workspace-panels"), toggle=$("settings-menu-toggle");
  const active=view==="settings"&&!expired;
  $("settings-menu").hidden=bar.hidden=!active;
  toggle.setAttribute("aria-expanded","false");
  if(active){
    pane.setAttribute("role","tabpanel");
    pane.setAttribute("aria-labelledby","settings-tab-"+settingsTab);
    pane.dataset.category=settingsTab;
    pane.tabIndex=0;
  }else{
    for(const attr of ["role","aria-labelledby","tabindex","data-category"])pane.removeAttribute(attr);
  }
  for(const b of settingsControls()){
    const current=b.dataset.settingsTab===settingsTab;
    b.setAttribute("aria-selected",String(current));
    b.setAttribute("aria-pressed",String(current));
    b.tabIndex=current?0:-1;
    if(current)toggle.textContent="설정 메뉴 · "+b.textContent;
  }
}
function confirmSettingsExit(){
  if(view!=="settings")return true;
  const pane=$("workspace-panels");
  if(pane.querySelector('[data-settings-saving="true"]')){
    notice("저장 결과를 확인한 뒤 이동하세요.");return false;
  }
  if(pane.querySelector('[data-settings-dirty="true"]')&&
    !confirm("저장하지 않은 설정이 있습니다. 변경을 취소하고 이동할까요?"))return false;
  return !desktopHost||!window.awqmConfirmDiscardDeviceEdits||window.awqmConfirmDiscardDeviceEdits();
}
function selectSettings(tab, push=true){
  if(expired||!tab)return;
  const normalized=normalizeSettingsTab(tab);
  if(!normalized)return;
  const changed=normalized!==settingsTab;
  if(view==="settings"){
    if(!changed)return;
    if(!confirmSettingsExit())return;
  }
  settingsTab=normalized;
  if(view!=="settings"){navigate("settings",push,true);return;}
  if(push)rememberRoute();
  notice("");clearDetail();setLocation(view);render();
  window.scrollTo(0,0);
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
function confirmOperatorDisplayReset(opener){
  if(expired||!viewPrefsKey||document.body.dataset.sessionPending||document.querySelector("dialog[open]"))return;
  const generation=sessionGeneration;
  const dialog=el("dialog",null,"operator-shortcut-help");
  dialog.id="operator-display-reset-confirm";
  const title=el("h2","화면 표시 설정만 초기화");title.id="operator-display-reset-title";
  dialog.setAttribute("aria-labelledby",title.id);
  const message=el("p","");
  message.setAttribute("role","status");
  const cancel=el("button","취소"), apply=el("button","초기화");
  cancel.type=apply.type="button";
  cancel.onclick=()=>dialog.close();
  dialog.addEventListener("cancel",event=>{if(apply.disabled)event.preventDefault();});
  dialog.addEventListener("close",()=>{
    dialog.remove();
    if(!expired&&opener.isConnected)opener.focus({preventScroll:true});
  },{once:true});
  apply.onclick=async()=>{
    if(apply.disabled||expired||sessionGeneration!==generation)return;
    apply.disabled=cancel.disabled=true;
    let columnsReset=false;
    try{
      await dom.resetColumns();
      if(expired||sessionGeneration!==generation||!dialog.open)return;
      columnsReset=true;
      if(desktopHost)await window.awqmDisplayPreferences.save({collapsed:false});
      if(expired||sessionGeneration!==generation||!dialog.open)return;
      const keep=unified.operatorScreenResetPrefs(readViewPreferences());
      localStorage.setItem(viewPrefsKey,JSON.stringify(keep));
      localStorage.removeItem(menuKey);
      uiViewPrefs=keep;
      clearObservationContext();
      obsHubState.tab="ap";obsHubState.apSubView="physical";
      syncControllerScope("",false);resetRfViewState();resetIncidentRFReview();
      $("global-search").reset();submittedSearch="";submittedFilters={};
      incidentPage=1;incidentCutoff=null;wlcExceptionsOnly=false;expandedLoadGroups.clear();collapsedWlcGroups.clear();mmRoleHistory.clear();
      boardRfBand="5GHz";recentRecoveryScope=null;viewContext.clear();overviewData=null;overviewRfDetail=null;
      trendHours=1;resizeDrawer(420);applyRowDensity();
      applyCollapse(false);resetOperatorDisplay();
      dialog.close();
      render();mountDisplayOptions();$("operator-display-settings").querySelector("summary").focus({preventScroll:true});
      notice("화면 배치와 필터를 기본값으로 되돌렸습니다.");
    }catch{
      if(expired||sessionGeneration!==generation||!dialog.open)return;
      message.textContent=columnsReset?"표 열은 초기화됐지만 나머지 화면 설정을 저장하지 못했습니다. 다시 시도해 주세요.":
        "화면 설정을 초기화하지 못했습니다. 다시 시도해 주세요.";
      apply.disabled=cancel.disabled=false;
    }
  };
  const actions=el("div",null,"obs-detail-actions");actions.append(cancel,apply);
  dialog.append(title,el("p","표 열, 화면 배치와 검색 조건을 기본값으로 되돌립니다. 장비 등록, 관측 이력, 메모, 관심 장비 및 접근성 설정은 그대로 유지합니다."),actions,message);
  document.body.append(dialog);dialog.showModal();cancel.focus();
}
function overviewLayoutSettings(){
  const panel=el("section",null,"operator-overview-layout-settings");
  panel.id="operator-overview-layout-settings";
  const names={rf:"클러스터 RF·위험 관측",history:"RF 이력·분포",radio:"Radio 검증 상태",client:"단말 집계 상태"};
  const defaults=()=>unified.operatorOverviewLayout({order:[],hidden:[]});
  let draft=readViewPreferences().overviewLayout||defaults();
  const list=el("ol"), status=el("p");
  status.setAttribute("role","status");
  const draw=(focusKey,direction)=>{
    list.replaceChildren();
    draft.order.forEach((key,index)=>{
      const li=el("li"), label=el("label"), check=el("input");
      check.type="checkbox";check.checked=!draft.hidden.includes(key);
      check.onchange=()=>{
        draft.hidden=check.checked?draft.hidden.filter(item=>item!==key):[...draft.hidden,key];
        status.textContent="";
      };
      label.append(check,document.createTextNode(" "+names[key]+" 표시"));
      li.append(label);
      for(const [step,caption] of [[-1,"위로"],[1,"아래로"]]){
        const btn=el("button",caption);btn.type="button";
        btn.setAttribute("aria-label",names[key]+" "+caption);
        btn.disabled=index+step<0||index+step>=draft.order.length;
        btn.onclick=()=>{
          [draft.order[index],draft.order[index+step]]=[draft.order[index+step],draft.order[index]];
          status.textContent="";
          draw(key,step);
        };
        li.append(btn);
        if(focusKey===key&&direction===step&&!btn.disabled)
          queueMicrotask(()=>{if(btn.isConnected)btn.focus();});
      }
      list.append(li);
      if(focusKey===key&&(index+direction<0||index+direction>=draft.order.length))check.focus();
    });
  };
  const save=el("button","배치 저장"), reset=el("button","기본 배치 복원");
  save.type=reset.type="button";
  const persist=value=>{
    if(expired||!viewPrefsKey||detailRoute||document.body.dataset.sessionPending)return false;
    const prefs={...readViewPreferences(),overviewLayout:unified.operatorOverviewLayout(value)};
    try{
      localStorage.setItem(viewPrefsKey,JSON.stringify(prefs));
      uiViewPrefs=prefs;
      return true;
    }catch{
      status.textContent="이 브라우저에서는 배치를 저장할 수 없습니다.";
      return false;
    }
  };
  save.onclick=()=>{if(persist(draft))status.textContent="현황 배치를 저장했습니다.";};
  reset.onclick=()=>{
    const baseline=defaults();
    if(persist(baseline)){draft=baseline;draw();status.textContent="기본 배치를 복원했습니다.";}
  };
  panel.append(el("h4","현황 상세 배치"),el("p","운영 요약, WLC 상태, 최근 AP 관측은 항상 표시됩니다. 관제실 화면은 바뀌지 않습니다."),list,save,reset,status);
  draw();return panel;
}
function referenceThresholdSettings(){
  const form=el("form",null,"operator-reference-thresholds");
  form.id="operator-reference-thresholds";
  const title=el("h4","단말·채널 사용률 표시 기준");
  const fields=el("div",null,"reference-threshold-fields"), inputs={};
  const status=el("p");status.setAttribute("role","status");
  const history=el("details"), historyBody=el("div");
  history.id="operator-threshold-history";
  history.append(el("summary","이 브라우저의 표시 기준 변경 기록"),historyBody);
  function showHistory(){
    const formatter=new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",dateStyle:"short",timeStyle:"medium"});
    const rows=unified.operatorThresholdAudit(readViewPreferences().thresholdAudit)
      .map(row=>[formatter.format(new Date(row.at*1000)),row.event==="reset"?"기본 표시 기준 복원":"표시 기준 변경"]);
    historyBody.replaceChildren(rows.length?table(["시각 (KST)","변경 항목"],rows):el("p","이 계정의 표시 기준 변경 기록이 없습니다."));
  }
  history.addEventListener("toggle",()=>{if(history.open)showHistory();});
  const definitions=[
    ["clientWatch","단말 주의 (대)",1000],["clientDanger","단말 과밀 (대)",1000],
    ["rfWatch","채널 사용률 주의 (%)",100],["rfDanger","채널 사용률 위험 (%)",100]
  ];
  for(const [key,label,max] of definitions){
    const wrap=el("label",label), input=el("input");
    input.type="number";input.min="1";input.max=String(max);input.step="1";input.required=true;
    input.oninput=()=>{status.textContent="";};
    wrap.append(input);fields.append(wrap);inputs[key]=input;
  }
  const fill=values=>{for(const [key,input] of Object.entries(inputs))input.value=String(values[key]);};
  fill(unified.operatorReferenceThresholds(uiViewPrefs.referenceThresholds));
  form.addEventListener("input",()=>{form.dataset.settingsDirty="true";});
  function preview(value, reset, opener){
    if(expired||detailRoute||!viewPrefsKey||document.body.dataset.sessionPending||document.querySelector("dialog[open]"))return;
    const checked=unified.operatorViewPrefs({referenceThresholds:value}).referenceThresholds;
    if(!checked){
      status.textContent="주의 기준은 위험 또는 과밀 기준보다 낮아야 합니다. 범위 안의 정수를 입력하세요.";
      return;
    }
    const before=unified.operatorReferenceThresholds(readViewPreferences().referenceThresholds);
    const rows=definitions.filter(([key])=>before[key]!==checked[key]);
    if(!rows.length){fill(before);delete form.dataset.settingsDirty;status.textContent="변경된 표시 기준이 없습니다.";return;}
    const generation=sessionGeneration, keyAtOpen=viewPrefsKey;
    const dialog=el("dialog",null,"operator-shortcut-help"),
      title=el("h3","표시 기준 변경 확인"), list=el("ul");
    dialog.id="reference-threshold-confirm";title.id="reference-threshold-confirm-title";
    dialog.setAttribute("aria-labelledby",title.id);
    for(const [key,label] of rows)list.append(el("li",label+": "+before[key]+" → "+checked[key]));
    const cancel=el("button","취소"), apply=el("button","적용");
    cancel.type=apply.type="button";
    cancel.onclick=()=>dialog.close();
    dialog.addEventListener("close",()=>{
      dialog.remove();
      if(!expired&&opener?.isConnected)opener.focus({preventScroll:true});
    },{once:true});
    apply.onclick=()=>{
      if(!dialog.isConnected||!dialog.open||expired||sessionGeneration!==generation||
         keyAtOpen!==viewPrefsKey||document.body.dataset.sessionPending){dialog.close();return;}
      const next=readViewPreferences();
      const current=unified.operatorReferenceThresholds(next.referenceThresholds);
      if(definitions.some(([key])=>current[key]!==before[key])){
        status.textContent="다른 탭에서 표시 기준이 바뀌었습니다. 변경 전후를 다시 확인하세요.";
        dialog.close();return;
      }
      if(reset)delete next.referenceThresholds;else next.referenceThresholds=checked;
      next.thresholdAudit=unified.operatorThresholdAudit([
        {at:Math.floor(Date.now()/1000),event:reset?"reset":"saved"},...(next.thresholdAudit||[])
      ]);
      try{localStorage.setItem(keyAtOpen,JSON.stringify(next));}
      catch{status.textContent="이 브라우저에 표시 기준을 저장할 수 없습니다.";dialog.close();return;}
      uiViewPrefs=next;fill(checked);delete form.dataset.settingsDirty;if(history.open)showHistory();
      status.textContent=reset ? "기본 표시 기준으로 바꿨습니다." : "이 브라우저에 표시 기준을 저장했습니다.";
      dialog.close();
    };
    const actions=el("div",null,"actions");actions.append(cancel,apply);
    dialog.append(title,list,actions);form.append(dialog);dialog.showModal();cancel.focus();
  }
  const save=el("button","표시 기준 저장"),reset=el("button","표시 기준 기본값 복원");
  save.type="submit";reset.type="button";
  reset.onclick=()=>preview(unified.operatorReferenceThresholds(),true,reset);
  form.onsubmit=event=>{
    event.preventDefault();
    preview(Object.fromEntries(Object.entries(inputs).map(([key,input])=>[key,input.valueAsNumber])),false,event.submitter||save);
  };
  const controls=el("div",null,"actions");controls.append(save,reset);
  form.append(title,el("p","현재 관측값의 화면 강조에만 적용합니다. 수집 보호, 장애 판정, 알림 기준은 바뀌지 않습니다."),
    fields,controls,status,history);
  return form;
}
function settingsAuditPanel(){
  const panel=el("section",null,"panel");
  panel.id="operator-settings-audit";
  const output=el("div"), load=el("button","최근 운영 변경 기록 조회");
  const labels=Object.freeze({
    wlc_pause_requested:"WLC 수집 일시 정지 요청",wlc_resume_requested:"WLC 수집 재개 요청",
    wlc_planned_maintenance_off:"WLC 계획 점검 해제",wlc_planned_maintenance_1h:"WLC 계획 점검 1시간",
    wlc_planned_maintenance_4h:"WLC 계획 점검 4시간",wlc_planned_maintenance_undo:"WLC 계획 점검 변경 복원",
    desktop_interval_changed:"수집 주기 변경",desktop_quiet_collection_changed:"저빈도 수집 설정 변경",
    desktop_device_role_changed:"장비 등록 유형 변경",
    desktop_wlc_metadata_restored:"WLC 메타 설정 복원",
    desktop_alerts_changed:"수집 오류 알림 설정 변경",verified_backup_completed:"검증된 백업 생성 완료",
  });
  const formatter = new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",dateStyle:"short",timeStyle:"medium"});
  const path=desktopHost?"/api/operations/settings-audit":"/api/admin/settings-audit";
  output.setAttribute("aria-live","polite");
  load.type="button";
  load.onclick=async()=>{
    if(expired||load.disabled||document.body.dataset.sessionPending)return;
    const generation=sessionGeneration;
    const active=()=>panel.isConnected&&!expired&&generation===sessionGeneration;
    load.disabled=true;output.textContent="변경 기록 조회 중";
    try{
      const data=await request(path);
      if(!active())return;
      if(!Array.isArray(data.events)||data.events.length>50)throw Error("Invalid audit projection");
      const rows=data.events.filter(row=>row&&Object.hasOwn(labels,row.event)&&
        Number.isSafeInteger(row.at)&&row.at>=0&&row.at<8640000000000)
        .map(row=>[formatter.format(new Date(row.at*1000)),labels[row.event]]);
      output.replaceChildren(rows.length?table(["시각 (KST)","운영 변경"],rows):el("p","표시할 운영 변경 기록이 없습니다."));
    }catch{if(active())output.textContent="운영 변경 기록을 조회할 수 없습니다.";}
    finally{if(active())load.disabled=false;}
  };
  panel.append(el("h4","최근 운영 변경 기록"),el("p","이 호스트의 운영 설정, 계획 점검, 수집 제어 요청과 검증된 백업 기록을 최대 50건 표시합니다. 요청 기록은 수집 완료를 뜻하지 않습니다."),load,output);
  return panel;
}
function settingsBackupPreviewPanel(){
  const api=window.AwqmPortableBackup;
  if(!api||!viewPrefsKey||detailRoute||(!desktopHost&&!sessionView))return null;
  const tableStore=desktopHost?window.awqmDisplayPreferences:dom.serviceColumnBackup;
  const panel=el("section",null,"panel");
  panel.id="operator-backup-preview";
  const fileLabel=el("label","설정 백업 JSON 파일 "), picker=el("input");
  picker.type="file";picker.accept=".json,application/json";fileLabel.append(picker);
  const modeLabel=el("label","미리보기 방식 "), mode=el("select");
  mode.append(new Option("없는 항목만 병합","merge"),new Option("파일에 포함된 항목 덮어쓰기","replace"));
  modeLabel.append(mode);
  const output=el("div");
  output.setAttribute("aria-live","polite");
  const generation=sessionGeneration;
  const active=()=>panel.isConnected&&!expired&&!document.body.dataset.sessionPending&&generation===sessionGeneration;
  // A successful restore rebuilds this panel. Keep the operator's current
  // disclosure open on both hosts, without opening it on entry.
  const renderRestoredBackup=()=>{
    const wasOpen=panel.closest("#settings-backup-primary")?.open===true;
    render();
    if(wasOpen&&!expired&&generation===sessionGeneration&&view==="settings"&&settingsTab==="data"){
      const restored=$("settings-backup-primary");
      if(restored){restored.open=true;restored.querySelector("summary")?.focus({preventScroll:true});}
    }
  };
  const names=Object.freeze({
    display:"화면 설정",referenceThresholds:"표시 임계치",overviewLayout:"카드 배치",columns:"관측 표",presets:"필터 프리셋",
    theme:"테마",font:"글꼴 크기",density:"표 행 간격",shortcuts:"단축키",highContrast:"고대비",drawerWidth:"상세 창 너비",
    "obs-wlc":"WLC", "obs-ap":"AP", "obs-radios":"Radio", "obs-ssids":"SSID·BSSID", "obs-client":"단말"
  });
  const actions=Object.freeze({add:"추가",update:"변경",remove:"제거"});
  let candidate=null, ticket=0, revisionRequest=0, offer=null;
  const apply=el("button","이 브라우저에 적용");
  apply.type="button";apply.disabled=true;
  const presetKey=viewPrefsKey.replace("awqm_ui_prefs_v1-","awqm_filter_presets_v1-");
  const readRevision=(presetOnly=false)=>{
    const raw=localStorage.getItem(presetOnly?presetKey:viewPrefsKey);
    if(raw!=null&&raw.length>4096)throw Error("preferences unavailable");
    const record=raw==null?(presetOnly?[]:{}):JSON.parse(raw);
    if(!record||typeof record!=="object"||Array.isArray(record)!==presetOnly)throw Error("preferences unavailable");
    return {raw,record};
  };
  const project=(includeColumns=false,prefs=readViewPreferences())=>{
    const display={};
    for(const key of ["theme","font","density","shortcuts","highContrast","drawerWidth"])
      if(Object.hasOwn(prefs,key))display[key]=prefs[key];
    const result=Object.keys(display).length?{display}:{};
    if(Object.hasOwn(prefs,"referenceThresholds"))result.referenceThresholds=prefs.referenceThresholds;
    if(Object.hasOwn(prefs,"overviewLayout"))result.overviewLayout=prefs.overviewLayout;
    if(includeColumns){
      const columns=dom.portableColumnsSnapshot();
      if(Object.keys(columns).length)result.columns=columns;
    }
    return result;
  };
  const renderPreview=async()=>{
    const version=++revisionRequest, currentFile=candidate, selection=ticket, currentMode=mode.value;
    const current=()=>active()&&version===revisionRequest&&selection===ticket&&currentFile===candidate&&currentMode===mode.value;
    offer=null;apply.disabled=true;apply.textContent="이 브라우저에 적용";
    if(!active()||!candidate)return;
    try{
      // Validate the file against an empty projection before reading its sections.
      api.preview({},candidate,mode.value);
      const presetOnly=Object.hasOwn(candidate.settings,"presets");
      if(presetOnly&&Object.keys(candidate.settings).length!==1){
        output.textContent="필터 프리셋은 다른 설정과 별도의 파일로 복원하세요.";
        return;
      }
      const includeColumns=Object.hasOwn(candidate.settings,"columns"), tableOnly=includeColumns&&Object.keys(candidate.settings).length===1;
      if(tableStore&&includeColumns&&!tableOnly){
        output.textContent="관측 표는 다른 설정과 별도의 파일로 복원하세요.";
        return;
      }
      if(tableStore&&tableOnly){
        output.textContent="현재 관측 표 설정 확인 중";
        const snapshot=await tableStore.backupColumns();
        if(!current())return;
        if(desktopHost&&!/^[a-f0-9]{64}$/.test(snapshot?.revision||""))throw Error("invalid column snapshot");
        if(!desktopHost&&(!snapshot?.revision||typeof snapshot.revision!=="object"))throw Error("invalid column snapshot");
        const plan=api.preview({columns:snapshot.columns},currentFile,currentMode);
        const changes=desktopHost?plan.changes:plan.changes.filter(row=>row.action!=="remove");
        const rows=changes.map(row=>[names[row.section],names[row.field],actions[row.action]]);
        output.replaceChildren(rows.length?table(["구분","항목","예정 변경"],rows):el("p","변경할 설정이 없습니다."));
        apply.textContent=desktopHost?"이 데스크톱에 적용":"이 브라우저에 관측 표 적용";
        const setOffer=tableKey=>{
          if(!current()||!rows.length)return;
          offer=(tableKey||desktopHost)?{document:currentFile,mode:currentMode,ticket,tableKey,
            columns:tableKey?{[tableKey]:plan.settings.columns[tableKey]}:plan.settings.columns,revision:snapshot.revision}:null;
          apply.disabled=!offer;
        };
        if(desktopHost)setOffer();
        else if(rows.length){
          output.append(el("p","선택한 관측 표 하나만 이 브라우저에 저장합니다. 파일에 없는 표는 유지됩니다."));
          if(rows.length===1)setOffer(changes[0].field);
          else {
            const choiceLabel=el("label","복원할 관측 표 "), choice=el("select");
            choice.append(new Option("표 선택",""));
            for(const row of changes)choice.append(new Option(names[row.field],row.field));
            choice.onchange=()=>setOffer(choice.value);
            choiceLabel.append(choice);output.append(choiceLabel);
          }
        }
        return;
      }
      const previous=readRevision(presetOnly);
      const before=presetOnly?{presets:previous.record}:project(includeColumns,unified.operatorViewPrefs(previous.record));
      const plan=api.preview(before,candidate,mode.value);
      const writeable=plan.changes.length>0&&!plan.changes.some(row=>row.section==="columns");
      if(writeable){offer={raw:previous.raw,document:candidate,mode:mode.value,ticket,presetOnly,themeEdit:plan.changes.some(row=>row.section==="display"&&row.field==="theme"),themeStamp:displayChanges.get("theme")||0};apply.disabled=false;}
      const rows=plan.changes.map(row=>[names[row.section],row.field?names[row.field]:"전체",actions[row.action]]);
      output.replaceChildren(rows.length?table(["구분","항목","예정 변경"],rows):el("p","변경할 설정이 없습니다."));
      if(presetOnly&&rows.length)output.append(el("p","프리셋 "+previous.record.length+"개 → "+
        plan.settings.presets.length+"개. 현재 적용된 필터는 바뀌지 않습니다."));
      if(rows.length&&!writeable)output.append(el("p","관측 표 변경이 포함된 파일은 아직 미리보기만 지원합니다."));
    }catch{
      if(current()){candidate=null;output.textContent="지원되는 설정 백업 파일이 아닙니다.";}
    }
  };
  apply.onclick=()=>{
    if(!active()||!offer||apply.disabled||document.querySelector("dialog[open]"))return;
    const shown=offer;
    const dialog=el("dialog",null,"operator-shortcut-help");
    const title=shown.columns?"관측 표 복원 확인":"화면 설정 복원 확인";
    dialog.setAttribute("aria-label",title);
    const cancel=el("button","취소"), confirm=el("button","적용");
    cancel.type=confirm.type="button";
    cancel.onclick=()=>dialog.close();
    dialog.append(el("h3",title),
      el("p",shown.columns?(desktopHost?"현재 데스크톱의 관측 표 설정만 저장합니다.":
        "이 브라우저의 "+names[shown.tableKey]+" 관측 표 설정만 저장합니다.")+" 다른 표, 장비, 인증, 수집은 바뀌지 않습니다.":
        "미리보기의 변경을 현재 브라우저에만 저장합니다. 장비, 인증, 수집 설정은 바뀌지 않습니다."),cancel,confirm);
    dialog.addEventListener("close",()=>{
      dialog.remove();
      if(active()&&!apply.disabled)apply.focus({preventScroll:true});
    },{once:true});
    confirm.onclick=async()=>{
      confirm.disabled=cancel.disabled=true;
      let tableSaved=false;
      const guardClose=event=>event.preventDefault();
      dialog.addEventListener("cancel",guardClose,{once:true});
      try{
        if((!desktopHost&&!await checkSession())||!active()||!dialog.open||shown!==offer||
            shown.ticket!==ticket||shown.mode!==mode.value)return;
        if(shown.columns){
          const restored=await tableStore.restoreColumns(shown.columns,shown.revision);
          if(restored?.ok!==true)throw Error("restore not confirmed");
          tableSaved=restored.changed===true;
          if(!active())return;
          if(desktopHost){
            const fresh=await tableStore.read();
            if(!active())return;
            dom.setColumnStore(fresh.columns||{},columns=>tableStore.save({columns}));
          }
          dialog.close();renderRestoredBackup();
          notice(tableSaved?"관측 표 설정을 복원했습니다.":"관측 표 설정에 변경이 없습니다.");
          return;
        }
        const latest=readRevision(shown.presetOnly);
        if(latest.raw!==shown.raw||(shown.themeEdit&&(displayChanges.get("theme")||0)!==shown.themeStamp)){
          offer=null;apply.disabled=true;
          output.textContent="다른 창에서 설정이 바뀌었습니다. 파일을 다시 선택해 변경 내용을 확인하세요.";
          dialog.close();return;
        }
        const before=shown.presetOnly?{presets:latest.record}:project(Object.hasOwn(shown.document.settings,"columns"),
          unified.operatorViewPrefs(latest.record));
        const next=api.preview(before,shown.document,shown.mode);
        if(!next.changes.length||next.changes.some(row=>row.section==="columns")){
          offer=null;apply.disabled=true;
          output.textContent="설정이 바뀌었습니다. 파일을 다시 선택해 변경 내용을 확인하세요.";
          dialog.close();return;
        }
        if(shown.presetOnly){
          const encoded=JSON.stringify(next.settings.presets);
          if(encoded.length>4096)throw Error("settings too large");
          localStorage.setItem(presetKey,encoded);
          dialog.close();renderRestoredBackup();
          notice("이 브라우저의 필터 프리셋을 복원했습니다.");
          return;
        }
        const write={...latest.record};
        const display=next.settings.display||{};
        for(const row of next.changes){
          const key=row.section==="display"?row.field:row.section;
          if(row.action==="remove")delete write[key];
          else write[key]=row.section==="display"?display[key]:next.settings[row.section];
        }
        const encoded=JSON.stringify(write);
        if(encoded.length>4096)throw Error("settings too large");
        localStorage.setItem(viewPrefsKey,encoded);
        uiViewPrefs=unified.operatorViewPrefs(write);
        if(next.changes.some(row=>row.section==="display"&&row.field==="theme"))
          chooseTheme(uiViewPrefs.theme??readLocal(themeKey));
        applyFontScale(uiViewPrefs.font);applyRowDensity(uiViewPrefs.density);
        applyOperatorContrast(uiViewPrefs.highContrast);resizeDrawer(uiViewPrefs.drawerWidth??420);
        dialog.close();renderRestoredBackup();
        notice("이 브라우저의 화면 설정을 복원했습니다.");
      }catch(error){
        if(active()&&shown.columns){
          offer=null;apply.disabled=true;
          output.textContent=tableSaved?"관측 표는 저장됐지만 화면에 다시 불러오지 못했습니다. 새로고침하세요.":
            (error.message==="다른 창에서 표 또는 화면 설정을 변경했습니다. 새로 확인하세요."||
              error.message==="stale column restore")?
              "다른 창에서 표 또는 화면 설정이 바뀌었습니다. 파일을 다시 선택하세요.":
              "관측 표 설정을 저장했는지 확인할 수 없습니다. 설정을 다시 확인하세요.";
        }else if(active())output.textContent="이 브라우저에 설정을 저장할 수 없습니다.";
      }finally{
        if(dialog.open)dialog.close();
      }
    };
    panel.append(dialog);dialog.showModal();cancel.focus();
  };
  picker.onchange=async()=>{
    const number=++ticket;
    candidate=null;offer=null;apply.disabled=true;output.replaceChildren();
    const file=picker.files?.[0];
    if(!file||!active())return;
    output.textContent="백업 파일 확인 중";
    try{
      const value=await api.readFile(file);
      if(!active()||number!==ticket)return;
      candidate=value;renderPreview();
    }catch{if(active()&&number===ticket)output.textContent="지원되는 설정 백업 파일이 아닙니다.";}
    finally{if(active()&&number===ticket)picker.value="";}
  };
  mode.onchange=renderPreview;
  const download=el("button","화면 설정 백업 다운로드"), presetsDownload=el("button","필터 프리셋만 백업 다운로드"),
    tableDownload=tableStore?el("button","관측 표만 백업 다운로드"):null, downloadStatus=el("p");
  download.type=presetsDownload.type="button";downloadStatus.setAttribute("role","status");
  if(tableDownload)tableDownload.type="button";
  const downloadBackup=async(button,kind)=>{
    if(!active()||button.disabled)return;
    button.disabled=true;downloadStatus.textContent="";
    let url;
    const anchor=el("a");
    try{
      if((!desktopHost&&!await checkSession())||!active())return;
      const data=kind==="tables"?{columns:(await tableStore.backupColumns()).columns}:
        kind==="presets"?{presets:readRevision(true).record}:project(!tableStore);
      if(!active())return;
      const body=api.encode(data);
      url=URL.createObjectURL(new Blob([body],{type:"application/json"}));
      anchor.href=url;anchor.download=kind==="tables"?"AWQM-observation-columns.json":
        kind==="presets"?"AWQM-filter-presets.json":"AWQM-display-settings.json";anchor.hidden=true;
      panel.append(anchor);anchor.click();
      downloadStatus.textContent="백업 파일을 내려받습니다.";
    }catch{if(active())downloadStatus.textContent=kind==="presets"?"프리셋 이름이나 조건이 안전한 백업 형식과 맞지 않습니다.":"화면 설정 백업을 만들 수 없습니다.";}
    finally{
      anchor.remove();
      if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);
      if(panel.isConnected&&generation===sessionGeneration&&!expired)button.disabled=false;
    }
  };
  download.onclick=()=>downloadBackup(download,"display");
  presetsDownload.onclick=()=>downloadBackup(presetsDownload,"presets");
  if(tableDownload)tableDownload.onclick=()=>downloadBackup(tableDownload,"tables");
  panel.append(el("h4","설정 백업 미리보기"),
    el("p","화면 설정과 필터 프리셋은 별도 파일로 관리합니다. 프리셋 파일에는 이름이 포함됩니다. 내부 정보가 들어간 이름은 백업하지 마세요. 파일은 전송하지 않으며 미리보기에서 설정은 저장되지 않습니다."),
    download,presetsDownload,...(tableDownload?[tableDownload]:[]),downloadStatus,fileLabel,modeLabel,apply,output);
  return panel;
}
function apAliasBackupPanel(){
  if((!desktopHost&&!sessionView)||detailRoute||!window.AwqmPortableBackup?.readAliasFile)return null;
  const panel=el("details",null,"panel");
  panel.id="ap-alias-backup";
  const path="/api/settings/ap-alias-backup", epoch=sessionGeneration;
  const download=el("button","내 위치 별칭 백업 다운로드"), picker=el("input"), mode=el("select");
  const pickLabel=el("label","위치 별칭 JSON 파일 "), modeLabel=el("label","별칭 복원 방식 ");
  const choices=el("div",null,"column-list"), status=el("p"), preview=el("button","선택한 별칭 미리보기"),
    apply=el("button","선택한 별칭 복원");
  const current=()=>panel.isConnected&&panel.open&&!expired&&epoch===sessionGeneration&&!document.body.dataset.sessionPending;
  let items=[], chosen=new Set(), ticket=0, offer=null;
  download.type=preview.type=apply.type="button";picker.type="file";picker.accept=".json,application/json";
  status.setAttribute("role","status");
  pickLabel.append(picker);modeLabel.append(mode);
  mode.append(new Option("없는 별칭만 추가","merge"),new Option("선택한 별칭 덮어쓰기","replace"));
  function invalidate(message=""){
    ticket++;offer=null;apply.disabled=true;
    preview.disabled=!chosen.size||chosen.size>10;status.textContent=message;
  }
  invalidate();
  async function post(selection, selectedMode, revision){
    const csrf=document.querySelector("input[name=csrf]")?.value;
    if(!desktopHost&&!csrf)throw Error("invalid session");
    const body=new URLSearchParams({mode:selectedMode,selection});
    if(!desktopHost)body.set("csrf",csrf);
    if(revision)body.set("revision",revision);
    const r=await hostFetch(path,{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body});
    if(!r.ok)throw Error(r.status===409?"stale":"alias backup error");
    return r.json();
  }
  picker.onchange=async()=>{
    chosen=new Set();choices.replaceChildren();invalidate();
    const file=picker.files?.[0], id=ticket;
    picker.value="";
    if(!file||!current())return;
    try{
      const records=await window.AwqmPortableBackup.readAliasFile(file);
      if(!current()||ticket!==id)return;
      items=records;
      status.textContent=items.length?"복원할 별칭을 최대 10개까지 선택하세요.":"복원할 별칭이 없는 파일입니다.";
      for(const [index,[,name]] of items.entries()){
        const row=el("div"), label=el("label"), box=el("input");box.type="checkbox";
        label.append(box,el("span",name));row.append(label);choices.append(row);
        box.onchange=()=>{
          if(box.checked)chosen.add(index);else chosen.delete(index);
          invalidate("선택 "+chosen.size+"개 · 최대 10개");
        };
      }
    }catch{if(current()&&ticket===id)status.textContent="지원되는 위치 별칭 백업 파일이 아닙니다.";}
  };
  panel.addEventListener("toggle",()=>{if(!panel.open)invalidate();});
  mode.onchange=()=>invalidate();
  preview.onclick=async()=>{
    if(!current()||preview.disabled)return;
    const selectedMode=mode.value, selected=Object.fromEntries(items.filter((_,i)=>chosen.has(i)));
    const selection=JSON.stringify({version:1,aliases:selected});
    invalidate("선택한 별칭 확인 중");
    preview.disabled=true;
    const id=ticket;
    try{
      const result=await post(selection,selectedMode);
      if(!current()||id!==ticket)return;
      if(!Number.isInteger(result.changes)||!Number.isInteger(result.unavailable)||
          !/^[a-f0-9]{64}$/.test(result.revision||""))throw Error("invalid preview");
      status.textContent="변경 "+result.changes+"개 · 같은 계정에서 현재 확인되지 않는 AP "+result.unavailable+"개";
      if(result.changes){offer={id,selection,selectedMode,revision:result.revision};apply.disabled=false;}
    }catch{if(current()&&id===ticket)status.textContent="선택한 별칭을 확인할 수 없습니다.";}
    finally{if(current()&&id===ticket)preview.disabled=false;}
  };
  apply.onclick=()=>{
    if(!current()||!offer||document.querySelector("dialog[open]"))return;
    const shown=offer, dialog=el("dialog",null,"operator-shortcut-help"), title="내 위치 별칭 복원 확인";
    dialog.setAttribute("aria-label",title);
    const cancel=el("button","취소"), commit=el("button","복원");cancel.type=commit.type="button";
    cancel.onclick=()=>dialog.close();
    dialog.append(el("h3",title),el("p",status.textContent+"입니다. 선택한 별칭만 바뀝니다."),cancel,commit);
    dialog.addEventListener("close",()=>dialog.remove(),{once:true});
    commit.onclick=async()=>{
      if(!current()||shown!==offer||shown.id!==ticket){dialog.close();return;}
      commit.disabled=cancel.disabled=true;
      try{
        const result=await post(shown.selection,shown.selectedMode,shown.revision);
        if(!current()||shown.id!==ticket)return;
        if(!Number.isInteger(result.changed)||!Number.isInteger(result.unavailable))throw Error("invalid result");
        invalidate("별칭 "+result.changed+"개를 복원했습니다. 확인되지 않은 AP "+result.unavailable+"개는 변경하지 않았습니다.");
      }catch(error){
        if(current()&&shown.id===ticket)invalidate(error.message==="stale"?
          "장비 또는 별칭이 바뀌었습니다. 다시 미리보기를 실행하세요.":"별칭 복원을 확인할 수 없습니다.");
      }finally{if(dialog.open)dialog.close();}
    };
    panel.append(dialog);dialog.showModal();cancel.focus();
  };
  download.onclick=async()=>{
    if(!current()||download.disabled)return;
    download.disabled=true;
    let url;
    try{
      const response=await hostFetch(path,{cache:"no-store"});
      if(!response.ok)throw Error("backup download failed");
      const blob=await response.blob();
      await window.AwqmPortableBackup.readAliasFile(blob);
      if(!current())return;
      url=URL.createObjectURL(blob);
      const link=el("a");link.href=url;link.download="AWQM-ap-location-aliases.json";link.hidden=true;
      panel.append(link);link.click();link.remove();
    }catch{if(current())status.textContent="위치 별칭 백업을 내려받을 수 없습니다.";}
    finally{if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);if(panel.isConnected)download.disabled=false;}
  };
  panel.append(el("summary","내 AP 위치 별칭 백업·복원"),
    el("p",desktopHost?"현재 확인된 AP의 표시 별칭만 백업합니다. 지원되지 않는 기존 별칭은 파일에서 제외하고 원래 설정은 유지합니다. 선택한 항목만 이 PC의 AWQM에 적용합니다.":
      "현재 확인된 AP의 내 표시 별칭만 백업합니다. 파일을 읽기만 하면 서버로 보내지 않습니다. 미리보기나 복원을 누르면 선택한 별칭만 현재 Service에 보냅니다."),
    download,pickLabel,modeLabel,choices,preview,apply,status);
  return panel;
}

function apPinBackupPanel(){
  const api=window.AwqmPortableBackup;
  if(!api?.readApPinBackup||detailRoute||(!desktopHost&&!sessionView))return null;
  const panel=el("details",null,"panel"), picker=el("input"), status=el("p"),
    download=el("button","고정 AP 백업 다운로드"), apply=el("button","고정 AP 추가 복원");
  panel.id="ap-pin-backup";
  const epoch=sessionGeneration,path="/api/settings/ap-pin-backup";
  const active=()=>panel.isConnected&&panel.open&&!expired&&epoch===sessionGeneration&&!document.body.dataset.sessionPending;
  let generation=0,offer=null;
  const invalidate=()=>{generation++;offer=null;apply.disabled=true;status.textContent="";};
  async function post(selection,revision){
    const body=new URLSearchParams({selection});
    const csrf=document.querySelector("input[name=csrf]")?.value;
    if(!desktopHost){
      if(!csrf)throw Error("invalid session");
      body.set("csrf",csrf);
    }
    if(revision)body.set("revision",revision);
    const r=await hostFetch(path,{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body});
    if(!r.ok)throw Error(r.status===409?"stale":"pin backup error");
    return r.json();
  }
  const label=el("label","고정 AP JSON 파일 ");
  picker.type="file";picker.accept=".json,application/json";label.append(picker);
  download.type=apply.type="button";status.setAttribute("role","status");
  picker.onchange=async()=>{
    invalidate();
    const file=picker.files?.[0], id=generation;picker.value="";
    if(!file||!active())return;
    let selection;
    try{selection=JSON.stringify(await api.readApPinBackup(file));}
    catch{if(active()&&generation===id)status.textContent="지원되는 고정 AP 백업 파일이 아닙니다.";return;}
    if(!active()||generation!==id)return;
    try{
      const info=await post(selection);
      if(!active()||generation!==id)return;
      if(!Number.isInteger(info.additions)||!Number.isInteger(info.unavailable)||!(/^[a-f0-9]{64}$/).test(info.revision||""))throw Error("invalid preview");
      status.textContent="추가 "+info.additions+"개 · 지금 확인할 수 없는 AP "+info.unavailable+"개";
      if(info.additions){offer={selection,revision:info.revision,id};apply.disabled=false;}
    }catch{if(active()&&generation===id)status.textContent="고정 AP 목록을 미리 볼 수 없습니다.";}
  };
  apply.onclick=()=>{
    const shown=offer;
    if(!active()||!shown||document.querySelector("dialog[open]"))return;
    const dialog=el("dialog",null,"operator-shortcut-help"), title="고정 AP 복원 확인";
    const cancel=el("button","취소"), commit=el("button","복원");cancel.type=commit.type="button";
    dialog.setAttribute("aria-label",title);
    dialog.append(el("h3",title),el("p",status.textContent+"입니다. 이미 고정한 AP는 그대로 둡니다."),cancel,commit);
    cancel.onclick=()=>dialog.close();
    dialog.addEventListener("close",()=>dialog.remove(),{once:true});
    const still=()=>active()&&dialog.open&&generation===shown.id&&shown===offer;
    commit.onclick=async()=>{
      if(!still()){dialog.close();return;}
      commit.disabled=cancel.disabled=true;
      try{
        const result=await post(shown.selection,shown.revision);
        if(!still())return;
        if(!Number.isInteger(result.changed)||!Number.isInteger(result.unavailable))throw Error("invalid result");
        invalidate();status.textContent="고정 AP "+result.changed+"개를 추가했습니다. 확인되지 않은 AP "+result.unavailable+"개는 유지했습니다.";
        void loadOperatorPins(true);
      }catch(error){
        if(still()){invalidate();status.textContent=error.message==="stale"?
          "고정 목록 또는 확인된 AP가 바뀌었습니다. 파일을 다시 열어 주세요.":"고정 AP 복원을 확인할 수 없습니다.";}
      }finally{if(dialog.open)dialog.close();}
    };
    panel.append(dialog);dialog.showModal();cancel.focus();
  };
  download.onclick=async()=>{
    if(!active()||download.disabled)return;
    download.disabled=true;
    let url;
    try{
      const r=await hostFetch(path,{cache:"no-store"});
      if(!r.ok)throw Error("backup failed");
      const blob=await r.blob();
      await api.readApPinBackup(blob);
      if(!active())return;
      url=URL.createObjectURL(blob);
      const link=el("a");link.href=url;link.download="AWQM-ap-pins.json";link.hidden=true;
      panel.append(link);link.click();link.remove();
    }catch{if(active())status.textContent="고정 AP 백업을 내려받을 수 없습니다.";}
    finally{if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);if(panel.isConnected)download.disabled=false;}
  };
  panel.addEventListener("toggle",()=>{if(!panel.open)invalidate();});
  panel.append(el("summary","고정 AP 백업·복원"),el("p","같은 계정에서 현재 확인되는 고정 AP만 백업합니다. 복원은 빠진 고정 AP만 추가하며, 기존 고정이나 수집 설정은 바뀌지 않습니다."),
    download,label,apply,status);
  invalidate();return panel;
}

function wlcPinBackupPanel(){
  const api=window.AwqmPortableBackup;
  if(!api?.readWlcPinBackup||detailRoute||(!desktopHost&&!sessionView))return null;
  const panel=el("details",null,"panel"), picker=el("input"), status=el("p"),
    download=el("button","고정 WLC 백업 다운로드"), apply=el("button","현재 화면에 WLC 복원");
  panel.id="wlc-pin-backup";
  const epoch=sessionGeneration;
  const active=()=>panel.isConnected&&panel.open&&!expired&&epoch===sessionGeneration&&!document.body.dataset.sessionPending;
  let generation=0,offer=null;
  const invalidate=()=>{generation++;offer=null;apply.disabled=true;status.textContent="";};
  const readBindings=async()=>{
    const data=await request("/api/settings/note-identities?kind=wlc-pins");
    if(data?.kind!=="wlc-pins"||!Array.isArray(data.bindings))throw Error("invalid pin scope");
    return data.bindings;
  };
  const label=el("label","고정 WLC JSON 파일 ");
  picker.type="file";picker.accept=".json,application/json";label.append(picker);
  download.type=apply.type="button";status.setAttribute("role","status");
  picker.onchange=async()=>{
    invalidate();
    const file=picker.files?.[0], id=generation;picker.value="";
    if(!file||!active())return;
    let doc;
    try{doc=await api.readWlcPinBackup(file);}
    catch{if(active()&&generation===id)status.textContent="지원되는 고정 WLC 백업 파일이 아닙니다.";return;}
    if(!active()||generation!==id)return;
    try{
      const proof=await readBindings();
      if(!active()||generation!==id)return;
      const saved=[...wlcListPins], plan=api.previewWlcPins(doc,saved,proof);
      status.textContent="추가 "+plan.additions.length+"개 · 지금 확인할 수 없는 WLC "+plan.unavailable+"개";
      if(plan.additions.length){offer={doc,plan,saved,id};apply.disabled=false;}
    }catch{if(active()&&generation===id)status.textContent="WLC 고정 범위 또는 20대 한도를 확인하세요.";}
  };
  apply.onclick=()=>{
    const shown=offer;
    if(!active()||!shown||document.querySelector("dialog[open]"))return;
    const dialog=el("dialog",null,"operator-shortcut-help"), title="고정 WLC 복원 확인";
    const cancel=el("button","취소"), commit=el("button","복원");cancel.type=commit.type="button";
    dialog.setAttribute("aria-label",title);
    dialog.append(el("h3",title),el("p",status.textContent+"입니다. 이번 화면의 고정만 바뀌고 수집 순서는 바뀌지 않습니다."),cancel,commit);
    cancel.onclick=()=>dialog.close();
    dialog.addEventListener("close",()=>dialog.remove(),{once:true});
    const still=()=>active()&&dialog.open&&generation===shown.id&&shown===offer;
    commit.onclick=async()=>{
      if(!still()){dialog.close();return;}
      commit.disabled=cancel.disabled=true;
      try{
        const proof=await readBindings();
        if(!still())return;
        const current=[...wlcListPins], plan=api.previewWlcPins(shown.doc,current,proof);
        if(JSON.stringify(current)!==JSON.stringify(shown.saved)||JSON.stringify(plan)!==JSON.stringify(shown.plan))
          throw Error("stale");
        for(const {slot,ref} of plan.additions){wlcListPins.add(slot);wlcListPinRefs.set(slot,ref);}
        invalidate();status.textContent="고정 WLC "+plan.additions.length+"개를 추가했습니다.";
      }catch(error){
        if(still()){invalidate();status.textContent=error.message==="stale"?
          "고정 목록 또는 WLC가 바뀌었습니다. 파일을 다시 선택하세요.":"고정 WLC를 복원할 수 없습니다.";}
      }finally{if(dialog.open)dialog.close();}
    };
    panel.append(dialog);dialog.showModal();cancel.focus();
  };
  download.onclick=async()=>{
    if(!active()||download.disabled)return;
    download.disabled=true;
    let url;
    try{
      const proof=await readBindings();
      if(!active())return;
      const body=api.exportWlcPins(Object.fromEntries(wlcListPinRefs),proof);
      url=URL.createObjectURL(new Blob([body],{type:"application/json"}));
      const link=el("a");link.href=url;link.download="AWQM-wlc-pins.json";link.hidden=true;
      panel.append(link);link.click();link.remove();
    }catch{if(active())status.textContent="고정 WLC 백업을 내려받을 수 없습니다.";}
    finally{if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);if(panel.isConnected)download.disabled=false;}
  };
  panel.addEventListener("toggle",()=>{if(!panel.open)invalidate();});
  panel.append(el("summary","고정 WLC 백업·복원"),el("p","확인된 장비만 백업합니다. 복원은 이번 화면에만 추가하며, 새로고침이나 로그아웃 후에는 고정이 유지되지 않습니다."),
    download,label,apply,status);
  invalidate();return panel;
}

function wlcMetadataBackupPanel(){
  const parse=window.AwqmPortableBackup?.readWlcMetadataFile;
  if(!desktopHost||detailRoute||!unified?.wlcMetadataBackup||!parse)return null;
  const panel=el("details",null,"panel"), kind=el("select"), mode=el("select"), picker=el("input");
  const download=el("button","WLC 백업 다운로드"), preview=el("button","변경 미리보기"),
    apply=el("button","미리본 변경 복원"), status=el("p"), changes=el("div");
  panel.id="wlc-metadata-backup";
  for(const [name,key] of [["지점·건물 표시명","sites"],["표시 그룹","groups"],["저속망 설정","links"]])
    kind.append(new Option(name,key));
  mode.append(new Option("없는 항목만 병합","merge"),new Option("파일에 있는 항목만 덮어쓰기","replace"));
  const label=(text,control)=>{const value=el("label",text+" ");value.append(control);return value;};
  picker.type="file";picker.accept=".json,application/json";
  download.type=preview.type=apply.type="button";status.setAttribute("role","status");
  const session=sessionGeneration;
  const active=()=>panel.isConnected&&panel.open&&!expired&&sessionGeneration===session&&!document.body.dataset.sessionPending;
  let revision=0, offer=null, busy=false;
  const controls=()=>{
    preview.disabled=busy||!picker.files?.length;apply.disabled=busy||!offer;
    download.disabled=busy;kind.disabled=mode.disabled=picker.disabled=busy;
  };
  function clear(message=""){
    revision++;offer=null;changes.replaceChildren();status.textContent=message;controls();
  }
  const call=async payload=>{
    const response=await unified.wlcMetadataBackup(payload);
    if(!response.ok)throw Error("backup failed");
    return response.json();
  };
  kind.onchange=()=>{picker.value="";clear();};
  picker.onchange=()=>clear();
  mode.onchange=()=>clear();
  panel.addEventListener("toggle",()=>{if(!panel.open){picker.value="";clear();}});
  download.onclick=async()=>{
    if(!active()||busy)return;
    clear();busy=true;controls();
    const type=kind.value;const round=revision;
    let url;
    try {
      const result=await call({action:"export",kind:type});
      if(!active()||revision!==round)return;
      if(typeof result.file!=="string")throw Error("backup failed");
      url=URL.createObjectURL(new Blob([result.file],{type:"application/json"}));
      const link=el("a");link.href=url;link.download="AWQM-wlc-"+type+".json";link.hidden=true;
      panel.append(link);link.click();link.remove();
      status.textContent="백업 파일을 내려받습니다."+(result.omitted?" 제외 "+result.omitted+"개.":"");
    }catch{if(active()&&revision===round)status.textContent="백업을 만들 수 없습니다. 현재 수집에서 확인된 WLC가 있는지 확인하세요.";}
    finally{if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);busy=false;controls();}
  };
  preview.onclick=async()=>{
    const file=picker.files?.[0];
    if(!active()||busy||!file)return;
    clear();const round=revision,type=kind.value,method=mode.value;
    const still=()=>active()&&round===revision&&picker.files?.[0]===file&&kind.value===type&&mode.value===method;
    busy=true;controls();
    try {
      let raw;
      try{raw=await parse(file,type);}
      catch{if(still())status.textContent="지원하지 않는 백업 형식입니다. 선택한 종류와 파일을 확인하세요.";return;}
      if(!still())return;
      const payload={kind:type,file:raw,mode:method};
      const data=await call({action:"preview",...payload});
      if(!still())return;
      if(!/^[0-9a-f]{144}$/.test(data.receipt||"")||!Number.isInteger(data.unavailable))throw Error("invalid preview");
      const count=type==="sites"?data.changes.length:type==="links"?data.enabled+data.disabled:data.changed;
      if(type==="sites"&&count)
        changes.replaceChildren(table(["현재 표시명","복원할 표시명"],data.changes.map(row=>[row.before??"미지정",row.after])));
      if(type==="groups"&&count)
        changes.replaceChildren(table(["기존 그룹","복원할 그룹","유형·역할"],data.details.map(row=>[
          row.before??"추가",row.after,(row.kind==="ha"?"HA":"클러스터")+(row.roles_changed?" · 역할 변경":"")
        ])));
      if(type==="links"&&count)
        changes.replaceChildren(table(["장비","예정 변경"],data.details.map(row=>[
          row.label,row.enabled?"저속망 꺼짐 → 켜짐":"저속망 켜짐 → 꺼짐"
        ])));
      const summary=type==="links"?"저속망 켜기 "+data.enabled+"개 · 끄기 "+data.disabled+"개":"변경 "+count+"개";
      status.textContent=summary+" · 확인할 수 없어 제외 "+data.unavailable+"개. 아직 저장하지 않았습니다.";
      if(count>0)offer={payload,round,receipt:data.receipt,summary};
    }catch{if(still())status.textContent="파일 종류와 현재 WLC 수집 상태를 확인한 뒤 다시 미리보세요.";}
    finally{busy=false;controls();}
  };
  apply.onclick=()=>{
    if(!active()||busy||!offer||document.querySelector("dialog[open]"))return;
    const selected=offer, title="WLC 메타 설정 복원 확인", dialog=el("dialog",null,"operator-shortcut-help");
    const cancel=el("button","취소"), confirm=el("button","복원");
    cancel.type=confirm.type="button";dialog.setAttribute("aria-label",title);
    dialog.append(el("h3",title),el("p",selected.summary+". 현재 PC에만 적용합니다. 장비 명령은 실행하지 않습니다."),cancel,confirm);
    cancel.onclick=()=>dialog.close();
    dialog.addEventListener("close",()=>{dialog.remove();if(active())(apply.disabled?preview:apply).focus();},{once:true});
    confirm.onclick=async()=>{
      if(!dialog.open||!active()||busy||offer!==selected||selected.round!==revision){dialog.close();return;}
      busy=true;controls();confirm.disabled=cancel.disabled=true;
      const guard=event=>event.preventDefault();dialog.addEventListener("cancel",guard);
      try {
        const data=await call({action:"apply",...selected.payload,receipt:selected.receipt});
        if(active()&&selected.round===revision){
          picker.value="";clear(data.changed+"개를 복원했습니다."+(data.audit_recorded===false?" 운영 기록은 저장하지 못했습니다.":""));
        }
      }catch{if(active()&&selected.round===revision)clear("복원하지 않았습니다. 미리보기를 다시 확인하세요.");}
      finally{busy=false;controls();if(dialog.open)dialog.close();}
    };
    panel.append(dialog);dialog.showModal();cancel.focus();
  };
  panel.append(el("summary","WLC 메타 설정 백업·복원"),
    el("p","현재 수집에서 확인된 WLC만 대상으로 합니다. 다른 PC나 운영 서비스에는 적용하지 않습니다. 표시명에 사내 정보가 있다면 백업 파일은 현장 PC에 보관하세요."),
    label("WLC 백업 종류",kind),download,label("WLC 백업 JSON 파일",picker),label("WLC 복원 방식",mode),preview,apply,status,changes);
  controls();return panel;
}

function memoBackupPanel(){
  const api=window.AwqmPortableBackup;
  if(!api?.readNoteBackup||!apNoteKey||!wlcNoteKey||detailRoute||!navigator.locks?.request||(!desktopHost&&!sessionView))return null;
  const panel=el("details",null,"panel"), picker=el("input"), kind=el("select"), mode=el("select"),
    status=el("p"), download=el("button","장비 메모 백업 다운로드"), apply=el("button","이 브라우저에 메모 복원");
  panel.id="operator-memo-backup";
  const epoch=sessionGeneration, active=()=>panel.isConnected&&panel.open&&!expired&&epoch===sessionGeneration&&!document.body.dataset.sessionPending;
  const fileLabel=el("label","메모 백업 JSON 파일 "), kindLabel=el("label","메모 종류 "), modeLabel=el("label","메모 복원 방식 ");
  kind.append(new Option("AP","ap"),new Option("WLC","wlc"));
  mode.append(new Option("없는 메모만 추가","merge"),new Option("파일의 메모로 덮어쓰기","replace"));
  picker.type="file";picker.accept=".json,application/json";download.type=apply.type="button";
  fileLabel.append(picker);kindLabel.append(kind);modeLabel.append(mode);status.setAttribute("role","status");
  let stamp=0, doc=null, offer=null;
  const invalidate=()=>{stamp++;offer=null;apply.disabled=true;status.textContent="";};
  const storeFor=category=>category==="wlc"?wlcNoteKey:apNoteKey;
  const readRaw=key=>{
    const raw=localStorage.getItem(key);
    if(raw!==null&&raw.length>12000)throw Error("memo store too large");
    return {raw,values:raw===null?{}:JSON.parse(raw)};
  };
  const fetchRefs=async category=>{
    const proof=await request("/api/settings/note-identities?kind="+category);
    if(proof?.kind!==category||!Array.isArray(proof.refs))throw Error("invalid memo scope");
    return proof.refs;
  };
  async function preview(){
    invalidate();
    if(!doc||!active())return;
    const category=kind.value, chosenMode=mode.value, file=doc, id=stamp;
    if(file.kind!==category){status.textContent="백업 파일의 AP·WLC 종류가 선택한 종류와 다릅니다.";return;}
    try{
      const proof=await fetchRefs(category);
      if(!active()||stamp!==id)return;
      const key=storeFor(category), saved=readRaw(key);
      const plan=api.previewNoteBackup(category,saved.values,file,proof,chosenMode);
      status.textContent="변경 "+plan.changed.length+"개 · 복원할 수 없는 메모 "+plan.unavailable+"개";
      if(plan.changed.length){offer={id,category,chosenMode,key,file,plan,raw:saved.raw};apply.disabled=false;}
    }catch{if(active()&&stamp===id)status.textContent="현재 장비나 메모를 확인할 수 없습니다.";}
  }
  picker.onchange=async()=>{
    doc=null;invalidate();
    const file=picker.files?.[0], id=stamp;picker.value="";
    if(!file||!active())return;
    try{
      const parsed=await api.readNoteBackup(file);
      if(!active()||stamp!==id)return;
      doc=parsed;void preview();
    }catch{if(active()&&stamp===id)status.textContent="지원되는 메모 백업 파일이 아닙니다.";}
  };
  kind.onchange=mode.onchange=preview;
  panel.addEventListener("toggle",()=>{if(!panel.open)invalidate();});
  apply.onclick=()=>{
    const shown=offer;
    if(!active()||!shown||document.querySelector("dialog[open]"))return;
    const dialog=el("dialog",null,"operator-shortcut-help"), title="장비 메모 복원 확인";
    dialog.setAttribute("aria-label",title);
    const cancel=el("button","취소"), commit=el("button","복원");cancel.type=commit.type="button";
    cancel.onclick=()=>dialog.close();
    dialog.append(el("h3",title),el("p",status.textContent+"입니다. 메모는 이 브라우저에만 저장됩니다."),cancel,commit);
    dialog.addEventListener("close",()=>dialog.remove(),{once:true});
    const still=()=>active()&&dialog.open&&stamp===shown.id&&shown===offer;
    commit.onclick=async()=>{
      if(!still()){dialog.close();return;}
      commit.disabled=cancel.disabled=true;
      try{
        const proof=await fetchRefs(shown.category);
        if(!still())return;
        await withOperatorNoteLock(shown.key,()=>{
          if(!still())return;
          const latest=readRaw(shown.key);
          if(latest.raw!==shown.raw)throw Error("stale");
          const plan=api.previewNoteBackup(shown.category,latest.values,shown.file,proof,shown.chosenMode);
          if(JSON.stringify(plan.changed)!==JSON.stringify(shown.plan.changed)||plan.unavailable!==shown.plan.unavailable)throw Error("stale");
          localStorage.setItem(shown.key,JSON.stringify(plan.settings));
          if(shown.category==="wlc")wlcNotes=plan.settings;else apNotes=plan.settings;
          document.querySelectorAll("[data-operator-ap-note]").forEach(applyOperatorApNoteBadge);
          invalidate();status.textContent="메모 "+plan.changed.length+"개를 복원했습니다.";
        });
      }catch(error){
        if(still()){invalidate();status.textContent=error.message==="stale"?
          "메모 또는 장비 범위가 바뀌었습니다. 파일을 다시 선택하세요.":"메모를 저장할 수 없습니다.";}
      }finally{if(dialog.open)dialog.close();}
    };
    panel.append(dialog);dialog.showModal();cancel.focus();
  };
  download.onclick=async()=>{
    if(!active()||download.disabled)return;
    download.disabled=true;
    const category=kind.value;
    let url;
    try{
      const refs=await fetchRefs(category);
      if(!active()||kind.value!==category)return;
      const body=api.exportNoteBackup(category,readRaw(storeFor(category)).values,refs);
      url=URL.createObjectURL(new Blob([body],{type:"application/json"}));
      const link=el("a");link.href=url;link.download="AWQM-"+category+"-notes.json";link.hidden=true;
      panel.append(link);link.click();link.remove();
    }catch{if(active())status.textContent="메모 백업을 내려받을 수 없습니다.";}
    finally{if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);if(panel.isConnected)download.disabled=false;}
  };
  panel.append(el("summary","장비 메모 백업·복원"),
    el("p","내용은 서버로 보내지 않습니다. 현재 확인된 장비의 지원되는 메모만 포함되며, 원래 메모는 지워지지 않습니다."),
    kindLabel,download,fileLabel,modeLabel,apply,status);
  invalidate();
  return panel;
}

function wlcPerDeviceCollectionSettingsPanel(){
  const box=el("section",null,"panel v15-wlc-per-device-settings");
  box.id="v15-wlc-collection-settings";
  box.append(
    el("h3","장비별 수집 설정 (계획 점검 · 메모리 · 저속망)"),
    el("p","계획 점검 중에도 수집은 계속하고, 해당 장비는 알림과 성공률 집계에서 제외합니다. 수집을 멈추려면 현황에서 ‘일시정지’ 또는 ‘장비별 관리’를 열고 대상 장비를 선택하세요.","obs-note")
  );
  const pickerWrap=el("label","대상 WLC ");
  const select=el("select");
  select.id="v15-per-wlc-select";
  pickerWrap.append(select);
  const host=el("div",null,"v15-per-wlc-body");
  box.append(pickerWrap,host);
  const generation=sessionGeneration;
  const stillCurrent=()=>!expired&&generation===sessionGeneration&&box.isConnected&&isSettings(view);
  let rowsById=new Map();

  function renderSelected(id){
    host.replaceChildren();
    const row=rowsById.get(id);
    if(!row){
      host.append(el("p","선택할 수 있는 등록 WLC가 없습니다.","obs-note"));
      return;
    }
    host.append(wlcPlannedMaintenancePanel(row,stillCurrent));
    if(desktopHost){
      host.append(wlcMemoryPanel(row.id,stillCurrent));
      host.append(wlcSlowLinkPanel(row.id,stillCurrent));
    }
  }

  select.addEventListener("change",()=>renderSelected(select.value));
  request("/api/operations/overview").then(d=>{
    if(!stillCurrent())return;
    const ctrls=d?.controllers||[];
    rowsById=new Map(ctrls.map(r=>[r.id,r]));
    select.replaceChildren();
    for(const r of ctrls){
      select.append(new Option(r.hostname?`${r.hostname} (${r.id})`:r.id,r.id));
    }
    if(ctrls.length){
      const preferred=boardFilters.controller&&rowsById.has(boardFilters.controller)?boardFilters.controller:ctrls[0].id;
      select.value=preferred;
      renderSelected(preferred);
    }else{
      renderSelected("");
    }
  }).catch(()=>{
    if(stillCurrent())host.replaceChildren(el("p","WLC 목록을 불러오지 못했습니다.","obs-note"));
  });
  return box;
}

function hangAdvancedDetails(canEdit){
  const wrap=el("details",null,"panel v15-hang-advanced");
  wrap.id="v15-hang-advanced-details";
  const body=el("div");
  wrap.append(el("summary","AP 통신 정지 의심 감시(Hang)"),body);
  let loaded=false;
  wrap.addEventListener("toggle",()=>{
    if(!wrap.open||loaded)return;
    loaded=true;
    hangPanel.settings(body,canEdit);
  });
  return wrap;
}

function unifiedSettingsBundlePanel(canPolicy){
  const api=window.AwqmPortableBackup, policyPost=window.AwqmV15Panels?.postPolicyFile;
  if(!api?.readBundle||!viewPrefsKey||detailRoute)return null;
  const tableStore=desktopHost?window.awqmDisplayPreferences:dom.serviceColumnBackup;
  const tableTitles={"obs-wlc":"WLC","obs-ap":"AP","obs-radios":"Radio","obs-ssids":"SSID·BSSID","obs-client":"단말"};
  const tableSnapshot=async()=>{
    const snap=await tableStore.backupColumns();
    if(!snap?.columns||typeof snap.columns!=="object"||
       (desktopHost?!/^[a-f0-9]{64}$/.test(snap.revision||""):!snap.revision||typeof snap.revision!=="object"))
      throw Error("column proof unavailable");
    return snap;
  };
  const metadataNames={sites:"지점·건물 표시명",groups:"표시 그룹",links:"저속망 설정"};
  const canMetadata=Boolean(desktopHost&&unified.wlcMetadataBackup&&api.readWlcMetadataFile);
  const metadataCall=async payload=>{
    const result=await unified.wlcMetadataBackup(payload);
    if(!result.ok)throw Error("WLC metadata not confirmed");
    return result.json();
  };
  const canPin=Boolean(desktopHost||sessionView);
  const canNote=Boolean(apNoteKey&&wlcNoteKey&&navigator.locks?.request);
  const panel=el("section",null,"panel");
  panel.id="operator-unified-settings-bundle";
  const categories={display:"화면 설정",aliases:"AP 위치 별칭",notes:"장비 메모",apPins:"AP 핀",
    wlcPins:"WLC 핀",wlcMetadata:"WLC 메타데이터",policy:"장비·운영 정책"};
  const epoch=sessionGeneration;
  const active=()=>panel.isConnected&&!expired&&!document.body.dataset.sessionPending&&epoch===sessionGeneration;
  const localPrefs=()=>localStorage.getItem(viewPrefsKey);
  const readLocalObject=key=>{
    const text=localStorage.getItem(key);
    if(text!==null&&text.length>12000)throw Error("unsupported store");
    return {text, value:text===null?{}:JSON.parse(text)};
  };
  const noteKeys={ap:apNoteKey,wlc:wlcNoteKey};
  const refsFor=async kind=>{
    const data=await request("/api/settings/note-identities?kind="+kind);
    if(data?.kind!==kind||!Array.isArray(data.refs))throw Error("invalid note references");
    return data.refs;
  };
  const wlcBindings=async()=>{
    const data=await request("/api/settings/note-identities?kind=wlc-pins");
    if(data?.kind!=="wlc-pins"||!Array.isArray(data.bindings))throw Error("invalid pin scope");
    return data.bindings;
  };
  const pinPath="/api/settings/ap-pin-backup", aliasPath="/api/settings/ap-alias-backup";
  async function postScopedFile(path,selection,revision,restoreMode){
    const body=new URLSearchParams({selection});
    if(restoreMode)body.set("mode",restoreMode);
    if(!desktopHost){
      const csrf=document.querySelector("input[name=csrf]")?.value;
      if(!csrf)throw Error("invalid session");
      body.set("csrf",csrf);
    }
    if(revision)body.set("revision",revision);
    const r=await hostFetch(path,{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body});
    if(!r.ok)throw Error(r.status===409?"stale":"pin backup error");
    return r.json();
  }
  const postPins=(selection,revision)=>postScopedFile(pinPath,selection,revision);
  const postAliases=(selection,revision,restoreMode)=>postScopedFile(aliasPath,selection,revision,restoreMode);
  const presetKey=viewPrefsKey.replace("awqm_ui_prefs_v1-","awqm_filter_presets_v1-");
  const stock=()=>{
    const prefs=readViewPreferences(), display={};
    for(const key of ["theme","font","density","shortcuts","highContrast","drawerWidth"])
      if(Object.hasOwn(prefs,key))display[key]=prefs[key];
    const settings=Object.keys(display).length?{display}:{};
    for(const key of ["referenceThresholds","overviewLayout"])if(Object.hasOwn(prefs,key))settings[key]=prefs[key];
    const presets=readLocal(presetKey);
    if(presets)settings.presets=JSON.parse(presets);
    return {settings};
  };
  const info=el("p","메모는 기본 제외입니다. 장비 이름과 메모에 사내 정보가 있다면 백업 파일을 외부에 공유하지 마세요.","obs-note");
  const includeNotes=el("input");includeNotes.type="checkbox";includeNotes.disabled=!canNote;
  const noteLabel=el("label","브라우저 메모도 포함 ");noteLabel.append(includeNotes);
  const save=unified.button("통합 백업 다운로드",null), status=el("p");
  status.setAttribute("role","status");
  const exportScope=el("p","","obs-note");
  const exportPreview=()=>{
    exportScope.textContent="포함: 화면 설정"+(canPolicy?"·장비 운영 정책":"")+(includeNotes.checked?"·메모":"")+
      (canPin?"·AP 위치 별칭·AP 핀·WLC 핀":"")+(tableStore?"·관측 표":"")+(canMetadata?"·확인된 WLC 메타데이터":" / WLC 메타데이터는 Desktop 전용")+
      (canPolicy?"":" / 관리자 권한 필요: 장비 운영 정책");
  };
  includeNotes.onchange=exportPreview;exportPreview();
  save.onclick=async()=>{
    if(!active())return;
    save.disabled=true;
    const include=canNote&&includeNotes.checked;
    const data={}, exclusions={};
    let url;
    try{
      data.display=stock();
      if(tableStore){
        const snapshot=await tableSnapshot();
        if(!active()||includeNotes.checked!==include)return;
        if(Object.keys(snapshot.columns).length)data.display.settings.columns=snapshot.columns;
      }
      if(!include)exclusions.notes=canNote?"excluded":"unsupported";
      if(include){
        data.notes={};
        for(const kind of ["ap","wlc"]){
          const refs=await refsFor(kind);
          if(!active()||includeNotes.checked!==include)return;
          data.notes[kind]=JSON.parse(api.exportNoteBackup(kind,readLocalObject(noteKeys[kind]).value,refs));
        }
      }
      if(canPin){
        try{
          const response=await hostFetch(aliasPath,{cache:"no-store"});
          if(!response.ok)throw Error("alias export unavailable");
          const aliases=await api.readAliasFile(await response.blob());
          data.aliases={version:1,aliases:Object.fromEntries(aliases)};
        }catch{exclusions.aliases="unavailable";}
        if(!active()||includeNotes.checked!==include)return;
        try{
          const pins=await hostFetch(pinPath,{cache:"no-store"});
          if(!pins.ok)throw Error("pin export unavailable");
          data.apPins=await api.readApPinBackup(await pins.blob());
        }catch{exclusions.apPins="unavailable";}
        if(!active()||includeNotes.checked!==include)return;
        try{data.wlcPins=JSON.parse(api.exportWlcPins(Object.fromEntries(wlcListPinRefs),await wlcBindings()));}
        catch{exclusions.wlcPins="unavailable";}
        if(!active()||includeNotes.checked!==include)return;
      }else{for(const key of ["aliases","apPins","wlcPins"])exclusions[key]="insufficient_permission";}
      if(canMetadata){
        const valid={};
        for(const kind of Object.keys(metadataNames)){
          try{
            const result=await metadataCall({action:"export",kind});
            const raw=await api.readWlcMetadataFile(new Blob([result.file],{type:"application/json"}),kind);
            valid[kind]=JSON.parse(raw);
          }catch{/* A missing verified export is never projected from general policy. */}
          if(!active()||includeNotes.checked!==include)return;
        }
        if(Object.keys(valid).length)data.wlcMetadata=valid;else exclusions.wlcMetadata="unavailable";
      }else exclusions.wlcMetadata="unsupported";
      if(canPolicy){
        const existing=await request("/api/v15/backup/policy-export");
        if(!active()||includeNotes.checked!==include)return;
        data.policy=api.policyBundleFromLegacy(existing);
      }else exclusions.policy="insufficient_permission";
      const rawVersion=$("awqm-runtime-version")?.textContent.trim().replace(/^AWQM\s+/,"")||"";
      const appVersion=/^[0-9]+\.[0-9]+\.[0-9]+(?:[+-][A-Za-z0-9.-]{1,28})?$/.test(rawVersion)?rawVersion:"unknown";
      const body=api.encodeBundle(data,{createdAt:Math.floor(Date.now()/1000),appVersion,exclusions});
      url=URL.createObjectURL(new Blob([body],{type:"application/json"}));
      const link=el("a");link.href=url;link.download="AWQM-settings-bundle.json";link.hidden=true;
      panel.append(link);link.click();link.remove();
      status.textContent="현재 지원 범위의 통합 백업을 만들었습니다.";
    }catch{if(active())status.textContent="통합 백업을 만들지 못했습니다. 현재 설정과 권한을 확인하세요.";}
    finally{if(url)setTimeout(()=>URL.revokeObjectURL(url),1000);save.disabled=false;}
  };
  const picker=el("input");picker.type="file";picker.accept=".json,application/json";
  const label=el("label","통합 설정 파일 ");label.append(picker);
  const mode=el("select");mode.append(new Option("없는 항목만 추가","merge"),new Option("선택한 값 덮어쓰기","replace"));
  const modeLabel=el("label","복원 방식 ");modeLabel.append(mode);
  const checklist=el("div"), preview=unified.button("선택한 설정 미리보기",null), apply=unified.button("미리 본 설정 복원",null);
  const controls=new Map(), aliasControls=new Map();
  const tableChoice=el("select"), tableLabel=el("label","복원할 관측 표 ");
  tableLabel.append(tableChoice);tableLabel.hidden=true;
  const metadataChoice=el("select"), metadataLabel=el("label","복원할 WLC 메타데이터 ");
  metadataLabel.append(metadataChoice);metadataLabel.hidden=true;
  let revision=0, parsed=null, offer=null, busy=false;
  function revoke(){
    revision++;offer=null;apply.disabled=true;preview.disabled=busy||!parsed;
  }
  mode.onchange=tableChoice.onchange=metadataChoice.onchange=revoke;
  const supported=key=>key==="display"||key==="notes"&&canNote||key==="policy"&&canPolicy&&Boolean(policyPost)||canPin&&["aliases","apPins","wlcPins"].includes(key);
  picker.onchange=async()=>{
    parsed=null;checklist.replaceChildren();controls.clear();aliasControls.clear();
    tableChoice.replaceChildren(new Option("변경하지 않음",""));tableLabel.hidden=true;
    metadataChoice.replaceChildren(new Option("변경하지 않음",""));metadataLabel.hidden=true;revoke();
    const file=picker.files?.[0], mark=revision;
    if(!file||!active())return;
    try{
      const type=await api.fileCategoryHint(file);
      if(!active()||mark!==revision)return;
      if(type==="analysis"){
        status.textContent="수집 데이터 분석 파일입니다. 데이터 및 백업의 ‘수집 데이터 불러오기’를 사용하세요. 설정은 바뀌지 않았습니다.";
        return;
      }
      let doc, legacyKind="";
      try{doc=await api.readBundle(file);}
      catch{
        if(!active()||mark!==revision)return;
        doc=await api.readLegacyRestore(file);
        legacyKind=Object.keys(doc.sections)[0];
      }
      if(!active()||mark!==revision)return;
      parsed=doc;
      for(const [key,title] of Object.entries(categories)){
        const entry=doc.sections[key], check=el("input"), item=el("label",title+" ");
        check.type="checkbox";check.disabled=!entry||!supported(key);
        check.checked=Boolean(entry&&supported(key)&&!["notes","aliases","apPins","wlcPins"].includes(key)&&legacyKind!=="policy");
        if(entry&&supported(key))controls.set(key,check);
        check.onchange=()=>{
          if(key==="aliases") for(const [box] of aliasControls.values()) box.disabled=!check.checked;
          revoke();
        };
        const scopeLabel=entry?(supported(key)?entry.count+"개":"기존 개별 복원 사용"):
          ({insufficient_permission:"파일 생성 시 권한 부족",excluded:"파일에서 제외",unsupported:"파일 생성 환경에서 미지원",
            unavailable:"파일 생성 시 확인 불가"})[doc.excluded[key]]||"파일에 없음";
        item.prepend(check);item.append(" · "+(key==="wlcMetadata"&&entry&&canMetadata?"아래에서 복원할 항목 선택":scopeLabel));
        const row=el("div");
        row.append(item);checklist.append(row);
        if(key==="aliases"&&entry&&supported(key)){
          const choices=el("fieldset");
          choices.append(el("legend","복원할 AP 위치 별칭 선택 (최대 10개)"));
          for(const [ref,name] of Object.entries(entry.payload.aliases)){
            const option=el("input"), optionLabel=el("label",name+" ");
            option.type="checkbox";option.disabled=true;
            optionLabel.prepend(option);const line=el("div");line.append(optionLabel);choices.append(line);
            aliasControls.set(ref,[option,name]);option.onchange=revoke;
          }
          row.append(choices);
        }
      }
      const columns=doc.sections.display?.payload.settings.columns;
      if(columns&&tableStore){
        for(const name of Object.keys(columns))if(Object.hasOwn(tableTitles,name))tableChoice.append(new Option(tableTitles[name],name));
        tableLabel.hidden=tableChoice.options.length<2;
      }
      const metadata=doc.sections.wlcMetadata?.payload;
      if(metadata&&canMetadata){
        for(const kind of Object.keys(metadataNames))
          if(Object.hasOwn(metadata,kind))metadataChoice.append(new Option(metadataNames[kind],kind));
        metadataLabel.hidden=metadataChoice.options.length<2;
      }
      revoke();status.textContent=legacyKind==="display"?"구버전 화면 설정입니다. 이 브라우저에 적용할 변경을 먼저 미리보세요.":
        legacyKind==="aliases"?(canPin?"구버전 AP 위치 별칭입니다. 적용할 AP를 선택해 미리보세요.":
          "구버전 AP 위치 별칭입니다. 이 계정에는 별칭을 복원할 권한이 없습니다."):
        legacyKind==="apPins"?(canPin?"구버전 AP 핀입니다. AP 핀을 선택해 추가할 항목을 미리보세요.":
          "구버전 AP 핀입니다. 이 계정에는 AP 핀을 복원할 권한이 없습니다."):
        legacyKind==="wlcPins"?(canPin?"구버전 WLC 핀입니다. 지금 화면에만 추가할 항목을 미리보세요.":
          "구버전 WLC 핀입니다. 이 계정에는 WLC 핀을 복원할 권한이 없습니다."):
        legacyKind==="notes"?(canNote?"구버전 장비 메모입니다. 이 브라우저에만 저장할 변경을 미리보세요.":
          "구버전 장비 메모입니다. 이 계정에는 메모를 복원할 권한이 없습니다."):
        legacyKind==="wlcMetadata"?(canMetadata?"구버전 WLC 메타데이터입니다. 확인된 장비의 복원 항목을 선택해 미리보세요.":
          "구버전 WLC 메타데이터입니다. 확인된 Desktop 장비에서만 복원할 수 있습니다."):
        legacyKind==="policy"?(canPolicy?("구버전 운영 정책입니다. 복원할 항목을 직접 선택해 미리보세요."+
          (doc.excluded.wlcMetadata==="unsupported"?" 이 파일의 WLC 그룹·지점은 장비 식별을 확인할 수 없어 적용하지 않습니다.":"")):
          "구버전 운영 정책입니다. 이 계정에는 운영 정책을 복원할 권한이 없습니다."):
        "복원할 항목을 선택해 미리보세요. 관측 표는 선택한 한 개만 바뀝니다.";
    }catch{if(active()&&mark===revision)status.textContent="지원되는 통합 설정 파일이 아닙니다.";}
  };
  const current=(mark)=>active()&&revision===mark;
  preview.onclick=async()=>{
    if(!active()||busy||!parsed)return;
    revoke();
    const mark=revision, chosen=[...controls].filter(([,box])=>box.checked).map(([key])=>key), method=mode.value;
    if(!chosen.length&&!tableChoice.value&&!metadataChoice.value){status.textContent="선택한 복원 항목이 없습니다.";return;}
    busy=true;preview.disabled=true;
    try{
      const plan={mark,method,notes:[]}, messages=[];
      if(tableChoice.value&&tableStore){
        const key=tableChoice.value, columns=parsed.sections.display.payload.settings.columns;
        if(!Object.hasOwn(columns,key))throw Error("no column selection");
        const snapshot=await tableSnapshot();
        if(!current(mark))return;
        const proposed=api.preview({columns:snapshot.columns},
          {version:1,settings:{columns:{[key]:columns[key]}}},method);
        if(proposed.changes.some(row=>row.section==="columns"&&row.field===key&&row.action!=="remove")){
          const write=desktopHost?{...snapshot.columns,[key]:proposed.settings.columns[key]}:{[key]:proposed.settings.columns[key]};
          plan.columns={key,write,revision:snapshot.revision};
          messages.push(tableTitles[key]+" 관측 표 1개 변경");
        }else messages.push(tableTitles[key]+" 관측 표: 변경 없음");
      }
      if(chosen.includes("display")){
        const snapshot=localPrefs(), presets=readLocal(presetKey), themeStamp=displayChanges.get("theme")||0;
        const {columns:_columns,...settings}=parsed.sections.display.payload.settings;
        const read=stock().settings;
        const proposed=api.preview(read,{version:1,settings},method);
        // Do not delete settings that weren't included in this combined file.
        proposed.changes=proposed.changes.filter(row=>row.action!=="remove");
        plan.display={snapshot,presets,themeStamp,proposed};
        messages.push("화면 변경 "+proposed.changes.length+"건");
      }
      if(chosen.includes("notes")){
        for(const [kind,doc] of Object.entries(parsed.sections.notes.payload)){
          const refs=await refsFor(kind);
          if(!current(mark))return;
          const key=noteKeys[kind], snapshot=readLocalObject(key);
          const notes=api.previewNoteBackup(kind,snapshot.value,doc,refs,method);
          plan.notes.push({kind,key,doc,snapshot,notes});
          messages.push((kind==="ap"?"AP":"WLC")+" 메모 "+notes.changed.length+"건 · 미확인 "+notes.unavailable+"건");
        }
      }
      if(chosen.includes("aliases")){
        const picked=[...aliasControls].filter(([, [checkbox]])=>checkbox.checked).map(([ref,[,name]])=>[ref,name]);
        if(!picked.length||picked.length>10){
          status.textContent="복원할 AP 별칭을 1개 이상, 최대 10개까지 직접 선택하세요.";return;
        }
        const selection=JSON.stringify({version:1,aliases:Object.fromEntries(picked)});
        const found=await postAliases(selection,null,method);
        if(!current(mark))return;
        if(!Number.isInteger(found.changes)||!Number.isInteger(found.unavailable)||
           !/^[a-f0-9]{64}$/.test(found.revision||""))throw Error("invalid alias preview");
        if(found.changes)plan.aliases={selection,revision:found.revision};
        messages.push("AP 별칭 변경 "+found.changes+"건 · 미확인 "+found.unavailable+"건");
      }
      if(chosen.includes("apPins")){
        const selection=JSON.stringify(parsed.sections.apPins.payload);
        const found=await postPins(selection);
        if(!current(mark))return;
        if(!Number.isInteger(found.additions)||!Number.isInteger(found.unavailable)||
           !/^[a-f0-9]{64}$/.test(found.revision||""))throw Error("invalid pin preview");
        if(found.additions)plan.apPins={selection,revision:found.revision};
        messages.push("AP 핀 추가 "+found.additions+"건 · 미확인 "+found.unavailable+"건");
      }
      if(chosen.includes("wlcPins")){
        const doc=parsed.sections.wlcPins.payload, saved=[...wlcListPins];
        const proof=await wlcBindings();
        if(!current(mark))return;
        const next=api.previewWlcPins(doc,saved,proof);
        if(next.additions.length)plan.wlcPins={doc,saved,next};
        messages.push("현재 화면 WLC 핀 추가 "+next.additions.length+"건 · 미확인 "+next.unavailable+"건");
      }
      if(metadataChoice.value&&canMetadata){
        const kind=metadataChoice.value, doc=parsed.sections.wlcMetadata.payload;
        if(!Object.hasOwn(metadataNames,kind)||!Object.hasOwn(doc,kind))throw Error("invalid metadata choice");
        const requestBody={kind,file:JSON.stringify(doc[kind]),mode:method};
        const found=await metadataCall({action:"preview",...requestBody});
        if(!current(mark))return;
        const count=kind==="sites"?found.changes?.length:kind==="links"?found.enabled+found.disabled:found.changed;
        if(!Number.isInteger(count)||!Number.isInteger(found.unavailable)||
           !/^[0-9a-f]{144}$/.test(found.receipt||""))throw Error("invalid metadata proof");
        if(count>0)plan.metadata={...requestBody,receipt:found.receipt};
        messages.push(metadataNames[kind]+" 변경 "+count+"건 · 미확인 "+found.unavailable+"건");
      }
      if(chosen.includes("policy")){
        const raw=new TextEncoder().encode(api.policyUpload(parsed,chosen));
        const found=await policyPost("/api/v15/backup/policy-preview",{raw,mode:method,selected_sections:null});
        if(!current(mark))return;
        if(found.preview_token)plan.policy={raw,mode:method,selected_sections:found.confirmed_sections,preview_token:found.preview_token};
        const sourceAreas=parsed.sections.policy.payload.sections.areas;
        const listedAreas=Array.isArray(sourceAreas)?" · 파일 내 AP 구역 "+sourceAreas.length.toLocaleString("ko-KR")+"행":"";
        messages.push("운영 정책 (항목 기준) 추가 "+(found.counts?.add||0)+" · 변경 "+(found.counts?.update||0)+
          " · 충돌 "+(found.counts?.conflict||0)+listedAreas);
      }
      if(!current(mark))return;
      const actionable=plan.policy||plan.metadata||plan.columns||plan.aliases||plan.apPins||plan.wlcPins||plan.display?.proposed.changes.length||plan.notes.some(item=>item.notes.changed.length);
      offer=actionable?plan:null;apply.disabled=!offer;
      status.textContent=messages.join(" / ")||"변경할 설정이 없습니다.";
    }catch{if(current(mark))status.textContent="현재 설정과 권한을 다시 확인한 뒤 미리보세요.";}
    finally{busy=false;preview.disabled=!parsed;}
  };
  apply.onclick=async()=>{
    const plan=offer;
    if(!plan||busy||!current(plan.mark))return;
    busy=true;apply.disabled=preview.disabled=true;
    picker.disabled=mode.disabled=tableChoice.disabled=metadataChoice.disabled=true;
    for(const checkbox of controls.values())checkbox.disabled=true;
    for(const [checkbox] of aliasControls.values())checkbox.disabled=true;
    const outcomes=[];
    const displayUnchanged=d=>localPrefs()===d.snapshot&&readLocal(presetKey)===d.presets&&
      (displayChanges.get("theme")||0)===d.themeStamp;
    try{
      if(!desktopHost&&!await checkSession())throw Error("session unavailable");
      if(!current(plan.mark))return;
      if(plan.display&&!displayUnchanged(plan.display))throw Error("display changed");
      if(plan.policy){
        const result=await policyPost("/api/v15/backup/policy-apply",plan.policy);
        if(!current(plan.mark))return;
        outcomes.push(result.ok?"운영 정책 확인 완료":"운영 정책: "+(
          result.outcome==="rollback_verified"?"실패 후 복구됨":
          result.outcome==="rollback_unverified"?"복구 확인 필요":"미적용"));
        const sectionLabels={collection_policy:"수집 정책",rf_policy:"무선 품질 기준",areas:"AP 구역 배정"};
        const restoreLabels={applied:"적용됨",rolled_back:"복구됨",rollback_unverified:"복구 확인 필요",
          failed:"실패",not_attempted:"미적용",kept:"유지",not_selected:"선택 제외"};
        for(const [key,item] of Object.entries(result.sections||{})){
          const label=sectionLabels[key],detail=restoreLabels[item?.status];
          if(label&&detail)outcomes.push(label+": "+detail);
        }
      }
      if(plan.display?.proposed.changes.length){
        if(!displayUnchanged(plan.display))outcomes.push("화면 설정: 최신 선택 유지, 다시 미리보기 필요");
        else{
          const write=JSON.parse(plan.display.snapshot||"{}");
          let themeChanged=false;
          const settings=plan.display.proposed.settings;
          for(const change of plan.display.proposed.changes){
            if(change.section==="presets"){localStorage.setItem(presetKey,JSON.stringify(settings.presets));continue;}
            const key=change.section==="display"?change.field:change.section;
            write[key]=change.section==="display"?settings.display[key]:settings[key];
            if(key==="theme")themeChanged=true;
          }
          localStorage.setItem(viewPrefsKey,JSON.stringify(write));
          uiViewPrefs=unified.operatorViewPrefs(write);
          if(themeChanged){
            displayChanges.set("theme",(displayChanges.get("theme")||0)+1);
            applyTheme(uiViewPrefs.theme);
          }
          applyFontScale(uiViewPrefs.font);applyRowDensity(uiViewPrefs.density);
          applyOperatorContrast(uiViewPrefs.highContrast);resizeDrawer(uiViewPrefs.drawerWidth??420);
          outcomes.push("화면 설정 적용");
        }
      }
      for(const item of plan.notes){
        if(!item.notes.changed.length)continue;
        const refs=await refsFor(item.kind);
        if(!current(plan.mark))return;
        await withOperatorNoteLock(item.key,()=>{
          if(!current(plan.mark))return;
          const stored=readLocalObject(item.key);
          const next=api.previewNoteBackup(item.kind,stored.value,item.doc,refs,plan.method);
          if(stored.text!==item.snapshot.text||JSON.stringify(next.changed)!==JSON.stringify(item.notes.changed)||
              next.unavailable!==item.notes.unavailable){outcomes.push("메모: 범위 변경으로 미적용");return;}
          localStorage.setItem(item.key,JSON.stringify(next.settings));
          if(item.kind==="ap")apNotes=next.settings;else wlcNotes=next.settings;
          document.querySelectorAll("[data-operator-ap-note]").forEach(applyOperatorApNoteBadge);
          outcomes.push("이 브라우저에 메모 "+next.changed.length+"개 저장");
        });
      }
      if(plan.metadata){
        try{
          const saved=await metadataCall({action:"apply",...plan.metadata});
          if(!current(plan.mark))return;
          if(!Number.isInteger(saved.changed))throw Error("metadata save unverified");
          outcomes.push(metadataNames[plan.metadata.kind]+" "+saved.changed+"개 적용"+
            (saved.audit_recorded===false?" · 운영 기록 미저장":""));
        }catch{if(!current(plan.mark))return;outcomes.push("WLC 메타데이터: 미적용 또는 미확인 · 다시 미리보기 필요");}
      }
      if(plan.columns){
        let saved=false;
        try{
          const result=await tableStore.restoreColumns(plan.columns.write,plan.columns.revision);
          if(result?.ok!==true)throw Error("column restore unverified");
          saved=result.changed===true;
          if(!current(plan.mark))return;
          if(desktopHost){
            const fresh=await tableStore.read();
            if(!current(plan.mark))return;
            dom.setColumnStore(fresh.columns||{},columns=>tableStore.save({columns}));
          }
          outcomes.push(tableTitles[plan.columns.key]+(saved?" 관측 표 저장":" 관측 표 변경 없음"));
        }catch{if(!current(plan.mark))return;outcomes.push(saved?"관측 표는 저장됨 · 화면에서 다시 불러오기 필요":"관측 표: 설정이 바뀌었거나 저장 미확인 · 다시 미리보기 필요");}
      }
      if(plan.aliases){
        try{
          const result=await postAliases(plan.aliases.selection,plan.aliases.revision,plan.method);
          if(!current(plan.mark))return;
          if(!Number.isInteger(result.changed)||!Number.isInteger(result.unavailable))throw Error("invalid alias result");
          outcomes.push("AP 별칭 "+result.changed+"개 적용");
        }catch{if(!current(plan.mark))return;outcomes.push("AP 별칭: 적용 미확인, 다시 미리보기 필요");}
      }
      if(plan.apPins){
        try{
          const pins=await postPins(plan.apPins.selection,plan.apPins.revision);
          if(!current(plan.mark))return;
          if(!Number.isInteger(pins.changed)||!Number.isInteger(pins.unavailable))throw Error("invalid pin response");
          outcomes.push("AP 핀 "+pins.changed+"개 추가");
          void loadOperatorPins(true);
        }catch{if(!current(plan.mark))return;outcomes.push("AP 핀: 추가 미확인, 다시 미리보기 필요");}
      }
      if(plan.wlcPins){
        try{
          const proof=await wlcBindings();
          if(!current(plan.mark))return;
          const saved=[...wlcListPins], next=api.previewWlcPins(plan.wlcPins.doc,saved,proof);
          if(JSON.stringify(saved)!==JSON.stringify(plan.wlcPins.saved)||
             JSON.stringify(next)!==JSON.stringify(plan.wlcPins.next))throw Error("stale");
          for(const {slot,ref} of next.additions){wlcListPins.add(slot);wlcListPinRefs.set(slot,ref);}
          outcomes.push("현재 화면에만 WLC 핀 "+next.additions.length+"개 추가");
        }catch{if(!current(plan.mark))return;outcomes.push("WLC 핀: 미적용, 다시 미리보기 필요");}
      }
      if(current(plan.mark))status.textContent=outcomes.join(" / ")||"변경할 설정이 없습니다.";
    }catch{if(current(plan.mark))status.textContent=[...outcomes,"나머지는 적용을 확인하지 못했습니다. 다시 미리보세요."].join(" / ");}
    finally{
      busy=false;picker.disabled=mode.disabled=tableChoice.disabled=metadataChoice.disabled=false;
      for(const checkbox of controls.values())checkbox.disabled=false;
      for(const [checkbox] of aliasControls.values())checkbox.disabled=!controls.get("aliases")?.checked;
      if(current(plan.mark))revoke();
    }
  };
  revoke();
  const excludedScope=el("p","백업·복원 제외: 장비 등록 IP·역할, 개별 계정 예외, AP 가용성·보관 설정, 권한·동의 상태. 복원해도 이 PC의 기존 값은 유지됩니다.","obs-note");
  panel.append(el("h3","통합 설정 백업·복원"),info,exportScope,excludedScope,noteLabel,save,
    label,modeLabel,checklist,tableLabel,metadataLabel,preview,apply,status);
  return panel;
}

function buildUserSettingsLegacyHost(){
  const host=el("div");
  const backupPreview=settingsBackupPreviewPanel();
  if(backupPreview)host.append(backupPreview);
  const aliasBackup=apAliasBackupPanel();
  if(aliasBackup)host.append(aliasBackup);
  const memos=memoBackupPanel(), pins=apPinBackupPanel(), wlcPins=wlcPinBackupPanel();
  if(memos)host.append(memos);
  if(pins)host.append(pins);
  if(wlcPins)host.append(wlcPins);
  const wlcMetadata=wlcMetadataBackupPanel();
  if(wlcMetadata)host.append(wlcMetadata);
  return host;
}

function openSettingsShortcut(target,focus){
  selectSettings(target);
  if(settingsTab!==target)return;
  const panel=focus?$(focus):null;
  if(!panel)return;
  for(let parent=panel.parentElement?.closest("details");parent;parent=parent.parentElement?.closest("details")){
    parent.open=true;
  }
  if(panel.tagName==="DETAILS"){panel.open=true;panel.querySelector("summary").focus();}
  else {panel.tabIndex=-1;panel.focus();}
}

function serviceResetScopePanel(){
  const panel=el("section");panel.id="service-reset-scope";
  panel.append(el("h3","초기화"),el("p","서비스의 공유 데이터는 모든 사용자에게 영향을 줍니다. Windows 서비스 등록·실행 계정과 접근 권한은 별도로 보호합니다.","obs-note"));
  const review=el("button","공유 범위 및 권한 확인");review.type="button";
  const status=el("p");status.setAttribute("role","status");
  panel.append(review,status);
  const epoch=sessionGeneration;
  const active=()=>panel.isConnected&&!expired&&view==="settings"&&settingsTab==="data"&&epoch===sessionGeneration;
  review.addEventListener("click",async()=>{
    if(!active()||review.disabled)return;
    review.disabled=true;
    status.textContent="서비스 초기화 권한 확인 중";
    try{
      const data=await request("/api/admin/service-data-reset");
      if(!active())return;
      if(data.scope!=="service"||data.shared!==true||data.host_admin_required!==true||data.remote_execute!==false)throw Error("service_scope_unavailable");
      status.textContent="호스트의 Windows 관리자 권한 및 서비스 수집 중지 확인이 필요합니다. 이 원격 화면에서는 데이터를 삭제하지 않습니다. 현재 서비스 초기화 실행은 검증 중이므로 사용할 수 없습니다.";
    }catch{if(active())status.textContent="서비스 관리자 권한 또는 공유 범위를 확인하지 못했습니다. 데이터를 변경하지 않습니다.";}
    finally{if(active())review.disabled=false;}
  });
  return panel;
}

function desktopResetReviewPanel(){
  const panel=el("section");panel.id="desktop-reset-review";
  panel.append(el("h3","초기화"),el("p","일부 날짜의 이력만 지우려면 ‘저장 공간·보존 기간·날짜별 이력 삭제’를 여세요. 전체 초기화는 수집 이력과 설정을 함께 삭제합니다. 미리보기는 데이터를 변경하지 않습니다.","obs-note"));
  const action=el("select"),backup=el("select"),preview=el("button","초기화 미리보기"),status=el("p");
  status.setAttribute("role","status");
  for(const [value,label] of [["","초기화 범위 선택"],["history","수집 이력 초기화"],["full","전체 초기화"]]){
    const option=el("option",label);option.value=value;action.append(option);
  }
  for(const [value,label] of [["","백업 여부 선택"],["yes","백업 가능한 항목 확인 후 초기화"],["no","백업 없이 초기화"]]){
    const option=el("option",label);option.value=value;backup.append(option);
  }
  const label=(name,node)=>{const item=el("label",name+" ");item.append(node);return item;};
  panel.append(label("초기화 범위",action),label("백업 여부",backup),preview,status);
  const route="/api/operations/data-reset-review",epoch=sessionGeneration;
  const active=()=>panel.isConnected&&!expired&&view==="settings"&&settingsTab==="data"&&epoch===sessionGeneration;
  const post=async payload=>{
    const response=await hostFetch(route,{method:"POST",body:new URLSearchParams({payload:JSON.stringify(payload)})});
    const result=await response.json();
    if(!response.ok)throw Error(String(result?.error || "reset_review_unavailable"));
    return result;
  };
  const retained=el("details");
  retained.append(el("summary","초기화 이후 보존된 기록"),
    el("p","수집을 중지한 상태에서 보존된 조치 유형과 기록 시각을 확인합니다. 메모 원문은 이 화면에 표시하지 않습니다.","obs-note"));
  const retainedButton=el("button","보존된 조치 기록 보기");
  retainedButton.type="button";
  const retainedOutput=el("div");
  retainedOutput.dataset.retainedOperatorRecords="";
  retainedOutput.setAttribute("role","status");
  retained.append(retainedButton,retainedOutput);
  panel.append(retained);
  const retainedKind={hang_action:"Hang 운영자 조치",rf_review:"RF 운영자 검토"};
  const retainedCategory={REPORT:"신고",CONFIRM_IMPACT:"영향 확인",MITIGATION:"완화 조치",RETEST:"재검사",CLOSE:"종료",
    supported:"근거 확인",not_supported:"근거 부족",inconclusive:"판정 보류"};
  let retainedRequest=0;
  retainedButton.addEventListener("click",async()=>{
    if(!active()||retainedButton.disabled)return;
    retained.open=true;
    const request=++retainedRequest;
    retainedButton.disabled=true;
    retainedOutput.replaceChildren(el("p","보존 기록 조회 중"));
    try{
      const answer=await post({action:"retained_operator_records",group:"actions"});
      if(!active()||request!==retainedRequest)return;
      const records=Array.isArray(answer.records)?answer.records.slice(0,50):[];
      const rows=records.filter(row=>row&&Object.hasOwn(retainedKind,row.kind)).map(row=>[
        retainedKind[row.kind],Object.hasOwn(retainedCategory,row.category)?retainedCategory[row.category]:"미분류",
        Number.isSafeInteger(row.at)&&row.at>0?kst(row.at):"미확인"]);
      retainedOutput.replaceChildren(rows.length?table(["유형","조치","기록 시각 (KST)"],rows):el("p","보존된 조치 기록이 없습니다."));
      if(answer.more===true)retainedOutput.append(el("p","최근 50개만 표시합니다.","obs-note"));
    }catch{
      if(active()&&request===retainedRequest)retainedOutput.replaceChildren(el("p","현재 보존 기록을 조회할 수 없습니다. 수집 중지와 초기화 완료 상태를 확인해 주세요."));
    }finally{
      if(active()&&request===retainedRequest)retainedButton.disabled=false;
    }
  });
  let busy=false;
  const controls=()=>{
    preview.disabled=busy||!action.value||!backup.value;
    action.disabled=backup.disabled=busy;
  };
  async function cancel(receipt){if(receipt)try{await post({action:"cancel",receipt});}catch{}}
  action.addEventListener("change",controls);backup.addEventListener("change",controls);
  preview.addEventListener("click",async()=>{
    if(!active()||busy||!action.value||!backup.value)return;
    busy=true;controls();status.textContent="초기화 대상 확인 중";
    let review=null;
    try{
      review=await post({action:"preview",mode:action.value,backup:backup.value==="yes"});
      if(!active()){await cancel(review.receipt);return;}
      const plan=review.plan,dialog=el("dialog");dialog.setAttribute("aria-label","초기화 범위 확인");
      const title=el("h3",plan.mode==="history"?"수집 이력 초기화":"전체 초기화");
      const scope=el("p","현재 Windows 사용자의 AWQM 데이터 폴더 · "+review.local_folder);
      const counts=el("p","삭제할 파일 "+plan.file_count+"개 · 일부 기록만 지울 데이터베이스 "+plan.mixed_database_count+"개");
      const capacity=el("p","파일 기준 예상 확보 용량 "+plan.reclaim_bytes.toLocaleString("ko-KR")+" 바이트"+
        (plan.mixed_reclaim_unknown?" · 일부 기록만 지우는 파일은 용량 계산에서 제외":""));
      const keep=el("p","보존: "+plan.retain.join(" · "));
      const consent=el("p",review.backup?"저장한 비밀번호와 개인 키는 백업하지 않습니다. 백업을 만들어도 초기화는 별도 승인이 필요합니다.":"백업 없이 초기화 선택");
      const exit=el("button","취소");exit.type="button";exit.autofocus=true;
      let queued=false,submitting=false,failed=false,verifiedBackupJob=null;
      const partialResetAvailable=review.can_queue_verified_partial_backup===true;
      const omittedCount=partialResetAvailable?(review.backup_coverage.excluded_credentials+review.backup_coverage.excluded_unsupported+(review.backup_coverage.review_only_projections||0)):0;
      let updateResetQueue=()=>{};
      dialog.append(title,scope);
      if(review.backup){
        const coverage=review.backup_coverage||{};
        const labelCount=key=>Number.isSafeInteger(coverage[key])&&coverage[key]>=0?coverage[key].toLocaleString("ko-KR"):"미확인";
        const managementCapsule=coverage.included_management_continuity===1
          &&coverage.management_continuity_restore==="offline_review_only"
          &&coverage.management_continuity_excludes_registry===true;
        const focusCapsule=coverage.included_focus_observations===1
          &&coverage.focus_observations_restore==="offline_review_only"
          &&coverage.focus_observations_exclude_notes===true;
        const coreTimingCapsule=coverage.included_core_radio_timing_review_only===1;
        const hangTimingCapsule=coverage.included_hang_timing_relations_review_only===1;
        const knownExclusions=["excluded_credentials","excluded_unsupported"].every(k=>Number.isSafeInteger(coverage[k])&&coverage[k]>=0);
        const reviewOnly=coverage.review_only_projections??0;
        const partial=knownExclusions&&(coverage.excluded_unsupported>0||coverage.excluded_credentials>0||reviewOnly>0);
        const unsupported=!knownExclusions||!Number.isSafeInteger(reviewOnly)||reviewOnly<0
          ||!(coverage.included_radio>0||coverage.included_collection_policy>0||managementCapsule||focusCapsule||coreTimingCapsule||hangTimingCapsule);
        if(partial||unsupported){
          const limits=el("section",null,"warn");
          limits.dataset.resetBackupLimits="";
          limits.append(el("strong",unsupported?"선택한 범위는 초기화용 백업을 만들 수 없습니다.":"이 백업에서 원본을 복원할 수 없는 항목"),
            el("p","계정 정보가 들어 있을 수 있어 제외 "+labelCount("excluded_credentials")+"개 · 복원 미지원 "+labelCount("excluded_unsupported")+
              "개 · 확인용 요약만 저장 "+(Number.isSafeInteger(reviewOnly)&&reviewOnly>=0?reviewOnly:"미확인")+"개"));
          dialog.append(limits);
        }
        dialog.append(consent,counts,capacity,keep,el("p",
          "백업 범위: 월별 Radio 집계 "+labelCount("included_radio")+"개 · 가져올 수 있는 수집 정책 "+labelCount("included_collection_policy")+
          "개 · 초기화해도 유지 "+labelCount("kept_by_reset")+"개. 수집 정책 백업만으로 수집 이력은 복구되지 않습니다.","obs-note"));
        if(managementCapsule){
          dialog.append(el("p","관리 영역 관측 구간은 익명 검토용입니다. 장비 주소·등록 정보·계정·SSH 신뢰 정보는 내보내지 않으며, 이 파일을 AWQM에 다시 불러올 수 없습니다.","obs-note"));
        }
        if(focusCapsule){
          dialog.append(el("p","집중 AP 관측은 검토용이며 저장된 메모·위치·장비 식별자를 내보내지 않습니다. 이 파일을 AWQM에 다시 불러올 수 없습니다.","obs-note"));
        }
        if(coreTimingCapsule){
          dialog.append(el("p","Core DB에서는 최신·대기 Radio 관측 시각과 임시 번호만 백업합니다. 원시 수집값, 품질·장애 이력, 설정 및 운영자 기록은 포함되지 않으며 AWQM으로 복구할 수 없습니다.","obs-note"));
        }
        if(hangTimingCapsule){
          dialog.append(el("p","Hang DB에서는 자동 관측 시각과 조사 시작·종료 시각, 임시 번호 연결만 백업합니다. 수집 원문, 판정, 운영자 메모, 실행 명령 및 조사 결과는 포함되지 않으며 AWQM으로 복구할 수 없습니다.","obs-note"));
        }
        if(!unsupported){
          const destination=el("input");destination.type="text";destination.maxLength=260;destination.autocomplete="off";
          const verify=el("button","선택한 저장 위치 확인");verify.type="button";verify.disabled=true;
          const consentBox=el("input");consentBox.type="checkbox";consentBox.disabled=true;
          const partialConsent=el("input");partialConsent.type="checkbox";partialConsent.disabled=true;
          const acknowledge=el("button",partial?"선택된 일부 백업 파일만 만들기":"백업 파일만 만들기");acknowledge.type="button";acknowledge.disabled=true;
          const result=el("p","초기화 범위 밖의 기존 전용 폴더만 입력하세요. 이 단계에서는 파일을 만들지 않습니다.");
          result.setAttribute("role","status");
          let backupReceipt=null,pathVersion=0,jobStarted=false;
          const updateBackup=()=>{
            verify.disabled=submitting||jobStarted||!destination.value||Boolean(backupReceipt);
            consentBox.disabled=submitting||!backupReceipt;
            partialConsent.disabled=submitting||!backupReceipt;
            acknowledge.disabled=submitting||jobStarted||!backupReceipt||!consentBox.checked||(partial&&!partialConsent.checked);
            destination.disabled=jobStarted;
          };
          dialog.append(label("사용자가 선택한 백업 폴더",destination),verify,
            label("이 위치와 표시된 백업 범위를 확인했습니다",consentBox));
          if(partial)dialog.append(label(reviewOnly>0?
            "제외되거나 요약만 저장된 항목의 원본은 복원할 수 없습니다. 지금은 백업 파일만 만듭니다.":
            "제외된 항목은 이 백업에서 복원할 수 없습니다. 지금은 백업 파일만 만듭니다.",partialConsent));
          dialog.append(acknowledge,result);
          destination.addEventListener("input",()=>{
            pathVersion++;backupReceipt=null;consentBox.checked=false;partialConsent.checked=false;
            result.textContent="저장 위치가 변경되었습니다. 파일이 생성되지 않았습니다.";
            updateBackup();
          });
          consentBox.addEventListener("change",updateBackup);
          partialConsent.addEventListener("change",updateBackup);
          verify.addEventListener("click",async()=>{
            if(!active()||submitting||!destination.value||!dialog.open)return;
            const version=pathVersion;
            submitting=true;updateBackup();
            try{
              const checked=await post({action:"backup_destination_review",receipt:review.receipt,
                mode:plan.mode,destination:destination.value,...(partial?{partial:true}:{})});
              if(!dialog.open||version!==pathVersion||!active())return;
              if(checked.destination_verified!==true||typeof checked.backup_receipt!=="string")throw Error("unavailable");
              backupReceipt=checked.backup_receipt;consentBox.checked=false;partialConsent.checked=false;
              result.textContent="로컬 전용 백업 폴더를 확인했습니다. 아직 백업과 초기화는 실행되지 않았습니다.";
            }catch{if(dialog.open&&version===pathVersion)result.textContent="이 백업 위치를 검증할 수 없습니다. 위치, 소유권, 수집 중지 상태를 확인해 주세요.";}
            finally{submitting=false;updateBackup();}
          });
          async function loadBackupOnly(job, attempts=0){
            if(!active()||attempts>=1200)return;
            try{
              const state=await post({action:"backup_only_status",job});
              if(!active())return;
              const text=state.state==="verified_partial"?
                "일부 백업 검증 완료 · 선택한 폴더 안의 "+state.snapshot_folder+" · "+(reviewOnly>0?
                  "제외되거나 요약만 저장된 항목의 원본은 복원할 수 없습니다. 아직 초기화하지 않았습니다.":
                  "제외 항목은 복구되지 않으며 초기화하지 않았습니다."):
                state.state==="verified"?
                "백업 검증 완료 · 선택한 폴더 안의 "+state.snapshot_folder+" · 초기화하거나 삭제하지 않았습니다.":
                state.state==="running"?"백업 파일만 생성·검증 중입니다. 초기화는 예약하지 않았습니다.":
                "백업을 검증하지 못했습니다. 원본은 보존됐습니다. 선택 폴더의 미검증 사본은 복원에 사용하지 마세요.";
              status.textContent=text;
              if(dialog.open)result.textContent=text;
              if(state.state==="running")setTimeout(()=>loadBackupOnly(job,attempts+1),1000);
              else if(dialog.open){
                if((state.state==="verified"&&review.can_queue_verified_backup===true)||(state.state==="verified_partial"&&partialResetAvailable)){
                  verifiedBackupJob=job;updateResetQueue();
                }else jobStarted=false;
                updateBackup();
              }
            }catch{
              if(active())status.textContent="백업 결과 미확인 · 초기화는 예약하지 않았습니다.";
            }
          }
          acknowledge.addEventListener("click",async()=>{
            if(!active()||submitting||!backupReceipt||!consentBox.checked||(partial&&!partialConsent.checked)||!dialog.open)return;
            const token=backupReceipt;
            backupReceipt=null;submitting=true;updateBackup();
            try{
              const approved=await post({action:"backup_create_only",receipt:review.receipt,mode:plan.mode,
                backup_receipt:token,acknowledged:true,...(partial?{partial_acknowledged:true}:{})});
              if(approved.state!=="running"||typeof approved.job!=="string")throw Error("unavailable");
              jobStarted=true;
              if(dialog.open)result.textContent="백업 파일만 생성·검증 중입니다. 초기화는 예약하지 않았습니다.";
              if(active())loadBackupOnly(approved.job);
            }catch{if(dialog.open)result.textContent="확인이 만료됐거나 대상이 변경됐습니다. 위치를 다시 확인해 주세요.";}
            finally{submitting=false;updateBackup();}
          });
        }
      }else dialog.append(consent,counts,capacity,keep);
      if(review.can_queue||review.can_queue_verified_backup===true||partialResetAvailable){
        const phrase=plan.mode==="full"?"전체 초기화":"수집 이력 초기화";
        const input=el("input");input.type="text";input.autocomplete="off";
        const queue=el("button","종료 시 초기화 예약");queue.type="button";queue.disabled=true;
        const feedback=el("p");feedback.setAttribute("role","status");
        const finalOmissions=el("input");finalOmissions.type="checkbox";finalOmissions.disabled=true;
        if(partialResetAvailable)dialog.append(el("p","초기화하면 "+omittedCount+"개 항목의 원본을 이 백업에서 복원할 수 없습니다. 백업 파일을 만든 뒤 삭제 여부를 다시 확인하세요.","obs-note"),
          label("별도 최종 승인: "+((review.backup_coverage?.review_only_projections||0)>0?
            "제외되거나 요약만 저장된 "+omittedCount+"개 항목의 원본은 초기화 후 이 백업에서 복원할 수 없음을 확인합니다":
            "제외된 "+omittedCount+"개 항목은 이 백업에서 복원할 수 없음을 확인합니다"),finalOmissions));
        dialog.append(el("p","예약 후 3분 안에 트레이에서 AWQM 종료를 선택하면 앱이 모든 수집·저장 작업을 닫은 뒤 초기화합니다. 브라우저를 닫거나 Windows를 종료하는 경우에는 실행하지 않습니다.","obs-note"),
          label("확인 문구 입력: "+phrase,input),queue,feedback);
        updateResetQueue=()=>{
          finalOmissions.disabled=submitting||!verifiedBackupJob;
          queue.disabled=submitting||input.value!==phrase||(review.backup&&!verifiedBackupJob)||(partialResetAvailable&&!finalOmissions.checked);
        };
        input.addEventListener("input",updateResetQueue);finalOmissions.addEventListener("change",updateResetQueue);
        dialog.addEventListener("cancel",event=>{if(submitting)event.preventDefault();});
        queue.addEventListener("click",async()=>{
          if(!active()||submitting||input.value!==phrase||(review.backup&&!verifiedBackupJob)||(partialResetAvailable&&!finalOmissions.checked))return;
          submitting=true;queue.disabled=exit.disabled=input.disabled=finalOmissions.disabled=true;
          try{
            const answer=await post(partialResetAvailable?
              {action:"execute_partial",receipt:review.receipt,mode:plan.mode,confirmation:input.value,
                backup_job:verifiedBackupJob,final_omissions_confirmed:true,omitted_count:omittedCount}:
              {action:"execute",receipt:review.receipt,mode:plan.mode,backup:review.backup,confirmation:input.value,
                ...(review.backup?{backup_job:verifiedBackupJob}:{})});
            if(answer.status!=="queued_for_explicit_exit")throw Error("reset_review_unavailable");
            queued=true;
            if(!active()){
              try{await post({action:"cancel_pending",receipt:review.receipt});}catch{}
              dialog.close();return;
            }
            status.textContent="초기화 예약 완료 · 3분 안에 트레이에서 AWQM 종료를 선택하세요.";
            const undo=el("button","초기화 예약 취소");undo.type="button";
            undo.addEventListener("click",async()=>{
              if(!active())return;
              undo.disabled=true;
              try{
                await post({action:"cancel_pending",receipt:review.receipt});
                status.textContent="초기화 예약 취소 · 데이터 변경 없음";
                undo.remove();
              }catch{status.textContent="예약을 취소하지 못했거나 이미 만료됐습니다.";undo.disabled=false;}
            });
            status.after(undo);dialog.close();
          }catch(error){
            failed=true;
            feedback.textContent=error.message==="reset_preview_changed"?
              "대상이 변경됐습니다. 취소 후 다시 미리보기를 확인하세요.":
              "초기화 예약을 확인하지 못했습니다. 예약이 불확실하면 AWQM 종료를 선택하지 말고 3분 뒤 다시 확인하세요.";
            exit.disabled=false;submitting=false;
          }
        });
      }else{
        dialog.append(el("p",review.backup?"검증된 백업을 초기화에 연결하기 전에는 이 선택으로 초기화할 수 없습니다.":
          "지금은 초기화를 예약할 수 없습니다. 이 PC에서 AWQM을 열어 수집이 중지됐는지 확인하세요.","obs-note"));
      }
      dialog.append(exit);
      dialog.addEventListener("close",()=>{
        dialog.remove();
        if(!queued){
          cancel(review.receipt);
          if(active())status.textContent=failed?"예약을 확인하지 못했습니다. 불확실하면 3분 동안 종료하지 마세요.":
            "미리보기 취소 · 데이터 변경 없음";
        }
        if(active())preview.focus({preventScroll:true});
      },{once:true});
      exit.addEventListener("click",()=>dialog.close());
      document.body.append(dialog);dialog.showModal();exit.focus();
      status.textContent="미리보기 확인 완료";
    }catch(error){if(review?.receipt)await cancel(review.receipt);if(active())status.textContent=
      error.message==="history_recovery_pending"?"이전 수집 이력 정리의 완료를 확인할 수 없어 초기화를 시작하지 않습니다.":
      error.message==="reset_storage_scope_unavailable"?"현재 저장 경로가 기본 위치와 다르거나 범위 확인이 필요한 상태입니다. 초기화를 시작하지 않습니다.":
      "초기화 범위를 확인할 수 없습니다. 수집을 중지한 뒤 다시 확인하세요.";}
    finally{busy=false;if(active())controls();}
  });
  controls();return panel;
}

function desktopStorageThresholdPanel(){
  const section=el("section");
  section.id="desktop-storage-threshold";
  section.append(el("h3","수집 보호 중지 기준"),
    el("p","수집 드라이브의 여유 공간이 20 GB 이하면 주의, 5 GB 이하면 수집을 중지합니다. 중지 후에는 10 GB를 초과하고 저장소 쓰기 확인을 통과해야 재개할 수 있습니다. 백업 기준은 유지됩니다.","obs-note"));
  return section;
}

// Only a visible desktop start panel may consume the migration notice.
// Neither opening Settings nor polling startup/tray status is a display.
function observeStorageNotice(){
  const title=$("collection-target-title"),route="/api/operations/storage-notice";
  if(!desktopHost||!title||!window.IntersectionObserver)return;
  let notice=null,busy=false,done=false;
  const visible=node=>{
    if(document.hidden||expired||view!=="overview"||kioskActive||title.dataset.mode!=="start"||
       !$("overview-device-control")?.open||document.querySelector("dialog[open]"))return false;
    const rect=node.getBoundingClientRect();
    return rect.width>0&&rect.height>0&&rect.bottom>0&&rect.top<innerHeight&&rect.right>0&&rect.left<innerWidth;
  };
  const paint=()=>new Promise(resolve=>{
    const timer=setTimeout(()=>resolve(false),1500);
    requestAnimationFrame(()=>requestAnimationFrame(()=>{clearTimeout(timer);resolve(true);}));
  });
  async function show(){
    if(!visible(notice||title))return;
    const epoch=sessionGeneration;
    const response=await hostFetch(route);
    if(!response.ok)return;
    const {revision}=await response.json();
    if(epoch!==sessionGeneration||!visible(notice||title))return;
    if(!revision){notice?.remove();finish();return;}
    if(!notice){
      notice=el("p",null,"obs-note");
      notice.append(el("strong","수집 보호 기준 변경")," · 기존 비율 설정은 적용되지 않습니다.",el("br"),
        "여유 공간 20 GB 이하 주의 · 5 GB 이하 수집 중지",el("br"),"10 GB 초과 및 쓰기 확인 후 재개 가능");
      notice.id="collection-space-notice";
      notice.setAttribute("role","status");
      title.after(notice);
      observer.observe(notice);
    }
    if(!await paint()||epoch!==sessionGeneration||!visible(notice))return;
    const ack=await hostFetch(route,{method:"POST",body:new URLSearchParams({payload:JSON.stringify({revision,shown:true})})});
    if(ack.ok){
      finish();
      const panel=$("overview-device-control");
      const retire=new MutationObserver(()=>{
        if(!panel.open||panel.hidden||title.dataset.mode!=="start"||view!=="overview"){
          notice.remove();
          retire.disconnect();
        }
      });
      retire.observe(panel,{attributes:true,attributeFilter:["open","hidden"]});
      retire.observe(title,{attributes:true,attributeFilter:["data-mode"]});
      retire.observe($("overview"),{attributes:true,attributeFilter:["hidden"]});
    }
  }
  function check(){
    if(busy||done||!visible(notice||title))return;
    busy=true;
    const job=navigator.locks?navigator.locks.request("awqm-storage-notice",show):show();
    job.catch(()=>{}).finally(()=>{busy=false;});
  }
  const observer=new IntersectionObserver(check),mode=new MutationObserver(check);
  function finish(){
    done=true;
    observer.disconnect();mode.disconnect();
    document.removeEventListener("visibilitychange",check);
    document.removeEventListener("close",check,true);
  }
  observer.observe(title);
  mode.observe(title,{attributes:true,attributeFilter:["data-mode"]});
  document.addEventListener("visibilitychange",check);
  document.addEventListener("close",check,true);
}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",observeStorageNotice,{once:true});
else observeStorageNotice();

function desktopStorageResumePanel(){
  const section=el("section"), status=el("p","현재 실행의 자동 재개 설정 확인 중");
  const enable=el("button","다음 저장소 보호 중지 한 번만 자동 재개"), disable=el("button","자동 재개 취소");
  const note=el("p","이 실행에서 메모리 전용 공통 계정으로 수집 중인 장비만 대상입니다. 같은 앱 실행에서 복구를 기다립니다. 저장소 조치를 위해 수집 소유권을 비울 때는 자동 재개를 취소하세요. 앱을 다시 열면 꺼져 있습니다.","obs-note");
  const epoch=sessionGeneration;
  status.setAttribute("role","status");
  enable.type=disable.type="button";
  enable.disabled=disable.disabled=true;
  section.append(el("h3","저장 공간 복구 후 수집 재개"),note,status,enable,disable);
  const active=()=>section.isConnected&&!expired&&epoch===sessionGeneration&&view==="settings"&&settingsTab==="data";
  async function send(fields){
    enable.disabled=disable.disabled=true;
    try{
      const response=await hostFetch("/api/operations/storage-resume",{method:"POST",
        body:new URLSearchParams({payload:JSON.stringify(fields)})});
      const value=await response.json();
      if(!active())return;
      if(!response.ok)throw Error(value?.error||"자동 재개 설정을 확인하지 못했습니다.");
      status.textContent=value.held>0?"저장소 복구 대기 중입니다. 자동 재개를 취소하면 이 대기를 끝냅니다.":value.requested?"다음 저장 공간 보호 중지 1회에 한해 자동 재개가 승인됐습니다.":"다음 자동 재개는 승인되지 않았습니다.";
      enable.disabled=value.requested===true;
      disable.disabled=false;
    }catch(error){
      if(!active())return;
      status.textContent=error.message||"자동 재개 설정을 확인하지 못했습니다.";
      enable.disabled=disable.disabled=false;
    }
  }
  enable.addEventListener("click",()=>{
    if(active()&&window.confirm("이번 실행에서 지금 정상 수집 중인 장비만, 다음 저장 공간 보호 중지 후 한 번 재연결할까요?"))
      void send({action:"configure",enabled:true,confirmed:true});
  });
  disable.addEventListener("click",()=>{if(active())void send({action:"configure",enabled:false,confirmed:true});});
  queueMicrotask(()=>{if(active())void send({action:"status"});});
  return section;
}

function desktopBackupLocationPanel(onSelectionChanged, collect=false){
  const section=el(collect?"details":"section");section.id=collect?"desktop-collection-location":"desktop-backup-location";
  const kind=collect?"수집":"백업";
  const route=collect?"/api/operations/collection-location":"/api/operations/backup-location",epoch=sessionGeneration;
  const collection=el("p","수집 위치 확인 중"),backup=el("p","백업 위치 확인 중"),result=el("p");
  result.setAttribute("role","status");result.setAttribute("aria-label","저장 위치 변경 상태");
  const target=el("input");target.type="text";target.autocomplete="off";target.maxLength=220;
  target.placeholder=collect?"E:\\AWQM Collection":"E:\\AWQM Backup";
  const preview=el("button",kind+" 위치 미리보기"),apply=el("button","이번만 "+kind+" 복사 및 위치 변경"),
    cancel=el("button","위치 변경 취소"),assessment=el("p");
  for(const button of [preview,apply,cancel])button.type="button";
  const label=el("label","새 "+kind+" 위치의 빈 폴더 ");label.append(target);
  section.append(el(collect?"summary":"h3",collect?"수집 위치 변경":"저장 위치"),collection,backup,
    el("p",collect?
      "수집 중지 후 로컬 고정 NTFS의 사용자 전용 빈 폴더를 선택하세요. 수집 위치를 바꿔도 이전 원본과 백업은 그대로 남습니다. 완료 후 AWQM을 직접 다시 시작해야 합니다.":
      "수집과 백업 위치를 각각 바꿀 수 있습니다. 위치를 변경하려면 수집을 중지하고 이 PC의 고정 드라이브(NTFS)에서 현재 사용자만 접근할 수 있는 빈 폴더를 선택하세요.","obs-note"),
    label,preview,assessment,apply,cancel,result);
  let busy=false,offer=null,generation=0;
  const active=()=>section.isConnected&&!expired&&view==="settings"&&settingsTab==="data"&&epoch===sessionGeneration;
  const update=()=>{
    const changed=!!target.value.trim();
    section.dataset.settingsDirty=String(changed);
    if(changed)section.dataset.edited="1";
    else delete section.dataset.edited;
    if(!busy)delete section.dataset.settingsSaving;
    target.disabled=busy;preview.disabled=busy||!target.value||!!offer;
    apply.disabled=busy||!offer;cancel.disabled=busy||!offer;
  };
  const format=value=>Number.isSafeInteger(value)?value.toLocaleString("ko-KR"):"미확인";
  function show(current){
    const restart=current.activation==="restart_required";
    collection.textContent="수집 데이터: "+current.collection+(collect&&restart?
      " · 앱을 다시 시작해야 적용됩니다":(collect?"":" (변경되지 않음)"));
    const state=current.activation==="unavailable"?" · 선택한 볼륨 사용 불가 (이전 위치로 돌아가지 않음)":
      restart&&!collect?" · 앱을 다시 열어야 백업에 적용됩니다":
      current.activation==="current_startup_selection"?" · 현재 실행 기준 선택 위치 사용":"";
    backup.textContent="백업 데이터: "+current.backup+state;
  }
  async function send(fields){
    const response=await hostFetch(route,{method:"POST",body:new URLSearchParams({payload:JSON.stringify(fields)})});
    if(response.status===423)return {state:"running"};
    if(!response.ok)throw Error("location_unavailable");
    return response.json();
  }
  async function refresh(){
    if(!active())return;
    try{const current=await request(route);if(active())show(current);}
    catch{if(active()){collection.textContent="수집 위치 확인 불가";backup.textContent="백업 위치 확인 불가";}}
  }
  async function revoke(){
    const old=offer;offer=null;generation++;assessment.textContent="";update();
    if(old&&active())try{await send({action:"cancel",receipt:old.receipt});}catch{}
  }
  target.addEventListener("input",()=>{revoke();result.textContent="경로가 변경됐습니다. 다시 미리보세요.";});
  cancel.addEventListener("click",async()=>{
    target.value="";
    await revoke();
    if(active())result.textContent="취소했습니다. 기존 위치는 변경되지 않았습니다.";
  });
  preview.addEventListener("click",async()=>{
    if(!active()||busy||!target.value)return;
    const before=generation;busy=true;update();
    try{
      const value=await send({action:"preview",target:target.value});
      if(!active()||before!==generation)return;
      if(value.state==="running")throw Error("location_busy");
      offer=value;
      assessment.textContent=`원본: ${value.source} · 새 위치: ${value.destination} · ${collect?"수집 파일 "+format(value.files):"검증된 백업 "+format(value.snapshots)}개 / ${format(value.copy_bytes)}바이트 · 복사 후 예상 여유 ${format(value.available_after_copy)}바이트. 원본은 그대로 남고, 작업 중 새 수집은 시작하지 않습니다.`;
      result.textContent="복사와 위치 변경은 아직 시작하지 않았습니다.";
    }catch{if(active())result.textContent="위치를 검증할 수 없습니다. 폴더가 비어 있고 현재 사용자 전용인지, 수집이 중지됐는지 확인하세요.";}
    finally{busy=false;update();}
  });
  async function poll(job,attempt=0){
    if(!active())return;
    if(attempt>=1200){
      delete section.dataset.settingsSaving;
      result.textContent="복사 결과를 확인하지 못했습니다. 다시 변경하기 전에 현재 위치를 확인하세요.";
      return;
    }
    try{
      const value=await send({action:"status",job});
      if(!active())return;
      if(value.state==="running"){
        result.textContent=kind+" 데이터를 복사하고 무결성을 확인하는 중입니다.";
        setTimeout(()=>poll(job,attempt+1),1000);return;
      }
      if(value.state==="verified")target.value="";
      busy=false;update();
      if(value.state==="verified"){
        result.textContent=collect?
          "검증 후 수집 위치를 선택했습니다. 이전 원본과 백업을 보존했습니다. 트레이에서 ‘AWQM 종료’를 선택한 뒤 다시 실행하세요.":
          "검증 후 백업 위치를 선택했습니다. 이전 백업과 수집 위치는 그대로입니다.";
        await refresh();
        if(active()&&!collect)onSelectionChanged?.();
      }else{
        result.textContent=value.state==="unconfirmed"?"전환 여부를 다시 확인하세요. 이전 원본은 보존했습니다.":
          "복사 또는 검증을 완료하지 못했습니다. 이전 원본은 보존했습니다.";
        await refresh();
        if(active()&&!collect)onSelectionChanged?.();
      }
    }catch{if(active()){busy=false;update();result.textContent="응답을 확인할 수 없습니다. 변경을 다시 누르기 전에 현재 위치를 확인하세요.";refresh();}}
  }
  apply.addEventListener("click",async()=>{
    if(!active()||busy||!offer)return;
    if(collect&&!window.confirm("검토한 폴더로 수집 데이터를 복사하고 검증 후 위치를 바꿀까요? 이 작업은 한 번만 승인됩니다. 기존 수집 원본과 백업은 보존합니다."))return;
    const prior=offer;offer=null;busy=true;section.dataset.settingsSaving="true";update();
    try{
      const value=await send({action:"apply",receipt:prior.receipt,approved:true});
      if(typeof value.job!=="string")throw Error("location_busy");
      if(active())poll(value.job);
    }catch{if(active()){busy=false;update();result.textContent="승인이 만료됐거나 조건이 바뀌었습니다. 위치를 다시 확인하세요.";}}
  });
  update();queueMicrotask(refresh);return section;
}

function desktopRestoreReviewPanel(){
  const panel=el("section");panel.id="desktop-restore-review";
  const epoch=sessionGeneration, input=el("input"), label=el("label","이 시각까지 생성된 백업 찾기 (한국 시간) ");
  input.type="datetime-local";input.required=true;label.append(input);
  const target=el("input"), destination=el("label","새 복원 위치의 빈 폴더 ");
  target.type="text";target.autocomplete="off";target.maxLength=220;
  target.placeholder="E:\\AWQM Restore";destination.append(target);
  const review=el("button","검증된 백업 시점 확인"), preview=el("button","복원 범위 미리보기"),
    apply=el("button","이번만 복원 승인"),cancel=el("button","복원 취소"),out=el("p"),
    rollback=el("button","이전 수집 원본 되돌리기 검토"),
    capture=el("button","복원 전 정상 수집 장비 기록"),resume=el("div"),historyDetails=el("div");
  const route="/api/operations/observation-restore";
  out.setAttribute("role","status");out.setAttribute("aria-label","시점 복원 상태");
  for(const control of [review,preview,apply,cancel,rollback,capture])control.type="button";
  resume.setAttribute("role","status");resume.setAttribute("aria-label","복원 후 수집 재개 대상");
  panel.append(el("h3","시점 복원"),el("p","입력한 시각까지 만든 백업 중 검증된 가장 최근 백업을 찾습니다. 실제 복원 시점은 백업을 만든 시각입니다.","obs-note"),label,review,destination,capture,resume,preview,rollback,apply,cancel,out,historyDetails,
    el("p","수집을 중지한 후 사용자 전용 빈 폴더에 관측 이력을 복원합니다. 기존 수집 원본과 백업, 현재 장비 설정은 그대로 둡니다. 완료 후 AWQM을 직접 다시 시작합니다.","obs-note"));
  let generation=0,ready=false,offer=null,busy=false;
  const active=()=>!expired&&panel.isConnected&&sessionGeneration===epoch&&view==="settings"&&settingsTab==="data";
  function controls(){
    input.disabled=target.disabled=review.disabled=busy;capture.disabled=busy||!!offer;
    preview.disabled=busy||!ready||!target.value||!!offer;
    apply.disabled=cancel.disabled=busy||!offer;
    rollback.disabled=busy||!!offer;
    apply.textContent=offer?.state==="rollback_confirmation_required"?"이번만 되돌리기 승인":"이번만 복원 승인";
  }
  function stamp(){
    if(!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(input.value)){input.reportValidity();return null;}
    const requested=Math.floor(Date.parse(input.value+"+09:00")/1000);
    return Number.isSafeInteger(requested)&&requested>0?requested:null;
  }
  async function send(fields){
    const response=await hostFetch(route,{method:"POST",body:new URLSearchParams({payload:JSON.stringify(fields)})});
    if(response.status===423)return {state:"running"};
    if(!response.ok)throw Error("restore unavailable");
    return response.json();
  }
  capture.addEventListener("click",async()=>{
    if(!active()||busy||offer)return;
    try{
      const result=await send({action:"capture_resume"});
      if(active())resume.textContent=result.state==="captured"?
        "현재 정상 수집 장비 "+result.count+"대를 기록했습니다. 수집 중지 후 복원을 진행하세요. 복원 성공과 앱 재시작 후 직접 확인할 수 있습니다. 자동 시작하지 않습니다.":
        "지금 검증된 정상 수집 장비를 기록할 수 없습니다. 기존 수집 상태는 변경되지 않았습니다.";
    }catch{if(active())resume.textContent="재개 대상 기록을 확인할 수 없습니다.";}
  });
  async function showResumeOffer(){
    if(!active())return;
    try{
      const result=await send({action:"resume_offer"});
      if(!active()||!result.offer)return;
      const item=result.offer;
      const check=el("button","이전 수집 장비만 재개할 대상 확인");check.type="button";
      resume.replaceChildren(el("p","복원 전 정상 수집 장비: "+item.targets.join(", ")+
        " · 자동 시작하지 않습니다. 직접 로그인한 후 이 장비만 선택하여 시작하세요."),check);
      check.onclick=async()=>{
        if(!active())return;check.disabled=true;
        try{
          const data=await send({action:"review_resume",receipt:item.receipt,approved:true});
          if(active())resume.textContent="확인한 재개 대상: "+data.targets.join(", ")+
            " · 장비 및 계정에서 새로 인증하고 해당 장비만 시작하세요. 시작된 장비 0대.";
        }catch{if(active())resume.textContent="대상 등록이나 복원 상태가 변경되어 이전 재개 안내를 사용할 수 없습니다.";}
      };
    }catch{}
  }
  async function revoke(){
    const old=offer;offer=null;controls();
    if(old&&active())try{await send({action:"cancel",receipt:old.receipt});}catch{}
  }
  input.addEventListener("input",()=>{++generation;ready=false;void revoke();out.textContent="";historyDetails.replaceChildren();});
  target.addEventListener("input",()=>{++generation;void revoke();out.textContent="복원 위치가 변경됐습니다.";});
  review.addEventListener("click",async()=>{
    const requested=stamp();
    if(!requested||busy||!active())return;
    const current=++generation, alive=()=>active()&&generation===current;
    await revoke();
    if(!alive())return;
    ready=false;busy=true;controls();historyDetails.replaceChildren();out.textContent="백업 무결성과 포함 범위를 확인 중입니다.";
    try{
      const response=await hostFetch("/api/operations/observation-restore-review",{method:"POST",
        body:new URLSearchParams({requested_at:String(requested)})});
      if(!response.ok)throw Error("restore review unavailable");
      const result=await response.json();
      if(!alive())return;
      const point=result.candidate;
      const reasons={legacy_owner_unverified:"현재 설치한 AWQM에서 만든 백업인지 확인할 수 없어 내용만 볼 수 있습니다. 이 앱에서 새 백업을 만든 후 선택하세요.",
        backup_owner_mismatch:"현재 설치한 AWQM에서 만든 백업인지 확인할 수 없어 복원하지 않습니다.",
        modern_backup_unavailable:"현재 RF 시간대 이력이 포함되지 않은 이전 백업입니다. 이력 범위가 확인된 새 백업을 선택하세요."};
      ready=result.activation_available===true;
      const historical=value=>value?.historical_projection;
      const scopeText=projection=>projection
        ?" · 이 시점 읽기 전용 AP 통신 정지 의심 이력: 사건 "+projection.incidents+"건, 종료 조사 "+projection.terminal_jobs+"건. 현재 승인·제어 기록과 분리됩니다."
        :" · 이 시점의 별도 AP 통신 정지 의심 조사 이력은 포함되지 않습니다. 현재 승인·제어 기록은 유지됩니다.";
      const currentArchive=result.current_historical_archive;
      const enumText={auto:"자동",manual:"수동",ap_drop:"AP 관측 소실",comm_stall:"통신 정체",
        join_fail:"신규 접속 실패",radio_bss_loss:"Radio/BSSID 소실",client_drop:"단말 활동 급감",other:"기타",
        OPEN:"진행 중",OPEN_MANUAL:"수동 접수",RECOVERED_CONFIRMED:"복구 확인",
        UNKNOWN:"미확인",OBSERVED:"이상 미관측",SUSPECTED:"의심",STRONG_SUSPECTED:"강한 의심",UNOBSERVABLE:"관측 불가",
        COMPLETED:"완료",PARTIAL:"일부 완료",DEFERRED:"보류",CANCELLED:"취소",EXPIRED:"만료",
        FAILED:"실패",UNSUPPORTED:"미지원",PERMISSION_DENIED:"권한 거부",HOLD_OWNER_CHANGED:"소유자 변경 보류"};
      const labelEnum=value=>enumText[value]||"미확인";
      function showHistory(title,projection){
        if(!projection||!Array.isArray(projection.recent_incidents)||!Array.isArray(projection.recent_jobs))return;
        const details=el("details"),summary=el("summary",title+" (최근 사건·종료 조사 각 최대 20개)");
        details.append(summary,el("p","익명 역사 자료입니다. 미종결 기록·조사 대기열과 연결되지 않으며 장비 조작에 사용할 수 없습니다.","obs-note"));
        const incidents=el("ul"),jobs=el("ul");
        for(const row of projection.recent_incidents)incidents.append(el("li",
          "사건 "+row.number+" · "+kst(row.updated_at)+" · "+labelEnum(row.symptom_type)+
          " · "+labelEnum(row.state)+" · "+labelEnum(row.passive_quality)+
          " · 서비스 영향 "+(row.service_impact_confirmed===1?"확인":"미확인")+" · 종료 조사 "+row.terminal_jobs+"건"));
        for(const row of projection.recent_jobs)jobs.append(el("li",
          "조사 "+row.number+" / 사건 "+row.incident_number+" · "+labelEnum(row.state)+
          " · 종료 "+(row.finished_at==null?"미확인":kst(row.finished_at))));
        details.append(el("h4","역사 사건"),incidents,el("h4","종료 조사"),jobs);historyDetails.append(details);
      }
      showHistory("선택한 백업의 읽기 전용 AP 통신 정지 의심 이력",historical(point));
      showHistory("현재 복원된 읽기 전용 AP 통신 정지 의심 이력",currentArchive);

      const archiveText=currentArchive?.unavailable?" · 기존 복원 이력 확인 불가":
        currentArchive?" · 현재 보유한 복원 이력(읽기 전용): "+currentArchive.created_at+
          " 사건 "+currentArchive.incidents+"건, 종료 조사 "+currentArchive.terminal_jobs+"건":"";
      const totals=" · 제한 보호본 "+result.protected_only+"개 · 확인 실패 "+result.verification_failed+"개";
      if(point){
        const seconds=result.difference_seconds;
        const difference=seconds===0?"입력한 시각과 일치":seconds%60===0?
          "입력한 시각보다 "+(seconds/60)+"분 이전":"입력한 시각보다 "+Math.floor(seconds/60)+"분 "+(seconds%60)+"초 이전";
        out.replaceChildren(el("strong",(ready?"실제 복원 시점: ":"확인한 백업 시점: ")+kst(point.created_at)),
          " · "+difference+totals+scopeText(historical(point))+archiveText+" · "+
          (ready?"복원 위치를 선택하고 범위를 미리보세요.":reasons[result.activation_reason]||"복원할 수 없는 백업입니다."));
      }else out.textContent="입력한 시각까지 생성된 전체 관측 이력 백업 중 검증을 통과한 백업이 없습니다."+totals;
    }catch{if(alive())out.textContent="백업을 확인할 수 없습니다. 현재 선택한 백업 위치를 확인하세요.";}
    finally{if(alive()){busy=false;controls();}}
  });
  preview.addEventListener("click",async()=>{
    const requested=stamp();
    if(!requested||!active()||!ready||busy||!target.value)return;
    busy=true;controls();
    try{
      const plan=await send({action:"preview",requested_at:requested,target:target.value});
      if(!active())return;
      if(plan.state!=="confirm_required"){
        out.textContent=plan.activation_reason==="separately_scoped_data"?
          "이 백업에 포함되지 않는 별도 이력이 있어 전체 수집 위치를 바꿀 수 없습니다.":
          "지금은 이 지점으로 복원할 수 없습니다. 백업 시점, 저장 공간과 수집 중지 상태를 확인하세요.";
        return;
      }
      offer=plan;
      out.replaceChildren(el("strong","실제 복원 시점: "+kst(plan.restore_at)), " · 새 수집 위치: "+plan.destination+
        " · 기존 원본은 보존됩니다. 현재 조사·승인 기록은 유지됩니다."+
        (plan.historical_projection?" · 선택한 시점 읽기 전용 AP 통신 정지 의심 기록 "+plan.historical_projection.incidents+
          "건, 종료 조사 "+plan.historical_projection.terminal_jobs+"건을 별도 복원합니다.":" · 과거 AP 통신 정지 의심 조사 이력은 포함되지 않습니다."));
    }catch{if(active())out.textContent="복원할 빈 전용 폴더와 저장 공간을 확인하고 수집이 중지됐는지 확인하세요.";}
    finally{if(active()){busy=false;controls();}}
  });
  rollback.addEventListener("click",async()=>{
    if(!active()||busy||offer)return;
    busy=true;controls();
    try{
      const plan=await send({action:"rollback_preview"});
      if(!active())return;
      if(plan.state!=="rollback_confirmation_required")throw Error("no retained original");
      offer=plan;
      out.textContent="확인된 이전 수집 원본: "+plan.destination+
        " · 현재 설정·메모·장애 조치 기록을 잃지 않는 경우에만 되돌릴 수 있습니다.";
    }catch{if(active())out.textContent="다시 선택할 수 있는 이전 원본이 없거나 위치·용량·무결성을 확인할 수 없습니다.";}
    finally{if(active()){busy=false;controls();}}
  });
  cancel.addEventListener("click",async()=>{
    await revoke();if(active())out.textContent="취소했습니다. 원본과 저장 위치는 변경되지 않았습니다.";
  });
  async function poll(job,attempt=0){
    if(!active()||attempt>=1200)return;
    try{
      const value=await send({action:"status",job});
      if(!active())return;
      if(value.state==="running"){
        out.textContent="선택한 백업을 복사하고 무결성을 확인 중입니다.";
        setTimeout(()=>poll(job,attempt+1),1000);
        return;
      }
      busy=false;ready=false;controls();
      out.textContent=value.state==="rollback_verified"?
        "검증된 이전 수집 원본을 다시 선택했습니다. 현재 자료도 그대로 남습니다. 트레이에서 ‘AWQM 종료’를 선택한 뒤 다시 실행하세요.":
        value.state==="verified"?
        "검증된 관측 이력을 선택했습니다. 기존 원본을 보존했습니다. 트레이에서 ‘AWQM 종료’를 선택한 뒤 다시 실행하세요."+
        (value.historical_projection?" 과거 AP 통신 정지 의심 조사 요약은 별도 읽기 전용으로 복원했습니다.":"")+
        (value.resume_offer_saved===true?" 재시작 후 복원 전 정상 수집 장비를 확인할 수 있습니다.":""):
        value.state==="recovery_required"?
          "복원 결과에 별도 확인이 필요합니다. 이전 원본을 보존했으며 자동으로 재시도하지 않습니다.":
        value.state==="operator_records_changed"?
          "현재 메모·정책 또는 장애 검토·조치 기록을 잃을 수 있어 저장 위치를 바꾸지 않았습니다.":
          "복원할 수 없습니다. 이전 원본을 보존했습니다. 백업과 현재 자료를 다시 확인하세요.";
    }catch{if(active()){busy=false;controls();out.textContent="복원 상태를 확인할 수 없습니다. 다시 승인하기 전에 현재 상태를 확인하세요.";}}
  }
  apply.addEventListener("click",async()=>{
    if(!active()||!offer||busy)return;
    const message=offer.state==="rollback_confirmation_required"?
      "검증된 이전 수집 원본을 다시 선택할까요? 두 저장 위치는 지우거나 덮어쓰지 않습니다.":
      kst(offer.restore_at)+"의 검증된 관측 이력으로 복원할까요? 현재 AP 통신 정지 의심 조사와 승인 기록, 기존 원본은 그대로 유지합니다. "+
        (offer.historical_projection?"과거 조사 요약은 별도 읽기 전용으로 복원합니다.":"과거 조사 요약은 포함되지 않습니다.");
    if(!window.confirm(message))return;
    const prior=offer;offer=null;busy=true;controls();
    try{
      const result=await send({action:"apply",receipt:prior.receipt,approved:true});
      if(typeof result.job!=="string")throw Error("restore approval unavailable");
      if(active())void poll(result.job);
    }catch{if(active()){busy=false;ready=false;controls();out.textContent="복원 승인이 만료됐거나 조건이 바뀌었습니다. 다시 확인하세요.";}}
  });
  controls();setTimeout(showResumeOffer,0);
  return panel;
}

function localManualHistoryPanel(){
  const section=el("details");section.id="local-manual-history";
  const epoch=sessionGeneration,route="/api/operations/manual-history-review";
  const first=el("input"),last=el("input"),form=el("form"),days=el("div"),kinds=el("fieldset");
  first.type=last.type="date";first.required=last.required=true;
  const load=el("button","기간 집계"),review=el("button","선택 내용 확인");
  const reset=el("button","선택·검토 취소"),output=el("p"),selection=el("p","선택 날짜 0개");
  const backupPanel=el("div");
  output.setAttribute("role","status");output.setAttribute("aria-label","이력 검토 상태");selection.setAttribute("aria-live","polite");
  load.type="submit";review.type=reset.type="button";review.disabled=reset.disabled=true;kinds.disabled=true;
  const label=(name,input)=>{const item=el("label",name+" ");item.append(input);return item;};
  const names={raw:"Radio 원시",five_minute:"5분 집계",hourly:"1시간 집계",modern_rf:"별도 품질 RF 이력"};
  kinds.append(el("legend","검토 자료 종류 (직접 선택)"));
  const types=Object.entries(names).map(([name,title])=>{
    const input=el("input");input.type="checkbox";input.value=name;kinds.append(label(title,input));return input;
  });
  form.append(label("시작일",first),label("종료일",last),load);
  section.append(el("summary","수집 이력 정리"),el("p",
    "기간 집계는 읽기 전용이고, 날짜나 자료를 자동 선택하지 않습니다. 보호 범위, 백업, 사용 중인 저장소 확인이 끝나기 전에는 삭제할 수 없습니다.","obs-note"),
    form,kinds,days,selection,review,reset,output,backupPanel);
  const active=()=>section.isConnected&&!expired&&view==="settings"&&settingsTab==="data"&&epoch===sessionGeneration;
  let revision=0,busy=false,receipt=null;const chosen=new Set(),dateKinds=new Map(),mixedKinds=new Map();
  const selectedTypes=()=>types.filter(input=>input.checked).map(input=>input.value);
  const dateText=value=>String(value).replace(/^(\d{4})(\d{2})(\d{2})$/,"$1-$2-$3");
  const integer=value=>Number.isSafeInteger(value)&&value>=0?value.toLocaleString("ko-KR"):"미확인";
  const update=()=>{
    selection.textContent=`선택 날짜 ${chosen.size}개`;
    const selected=selectedTypes();
    const families=new Set([...chosen].map(day=>dateKinds.get(day)));
    const requiredMixed=new Set([...chosen].flatMap(day=>mixedKinds.get(day)||[]));
    const compatible=families.size===1&&families.has("mixed")?
      requiredMixed.size===selected.length&&selected.every(kind=>requiredMixed.has(kind)):
      families.size===1&&families.has("modern_rf")?selected.length===1&&selected[0]==="modern_rf":
      families.size===1&&families.has("legacy")&&selected.length>0&&!selected.includes("modern_rf");
    review.disabled=busy||!chosen.size||!compatible||Boolean(receipt);
    reset.disabled=!chosen.size&&!selectedTypes().length&&!receipt;
  };
  const resetBlockedMessage=error=>error?.message==="reset_recovery_pending"?
    "이전 초기화의 완료를 확인할 수 없거나 초기화 예약이 남아 있어 수집 이력 정리를 시작하지 않습니다.":null;
  async function send(value){
    const response=await hostFetch(route,{method:"POST",body:new URLSearchParams({payload:JSON.stringify(value)})});
    let body=null;try{body=await response.json();}catch{}
    if(!response.ok)throw Error(body?.state||"unavailable");
    return body;
  }
  const invalidateReceipt=()=>{
    revision+=1;
    const old=receipt;receipt=null;backupPanel.replaceChildren();
    if(old&&active())send({action:"cancel",receipt:old}).catch(()=>{});
  };
  const clear=(clearDates=false)=>{
    invalidateReceipt();chosen.clear();types.forEach(input=>{input.checked=false;});
    days.querySelectorAll("input").forEach(box=>{box.checked=false;});
    if(clearDates){days.replaceChildren();dateKinds.clear();mixedKinds.clear();kinds.disabled=true;}
    update();
  };
  function render(data){
    const list=el("div");
    const rows=Array.isArray(data.days)?data.days:[];
    const modern=new Map((data.parallel_history?.days||[]).map(row=>[row.day,row]));
    for(const row of rows){
      const box=el("input");box.type="checkbox";box.checked=false;
      const legacy=[row.raw_rows,row.five_minute_rows,row.hourly_rows].some(value=>Number.isSafeInteger(value)&&value>0);
      const extra=modern.get(row.day),states=data.parallel_history?.states||{};
      const modernPresent=extra&&[extra.modern_hourly,extra.modern_five_minute]
        .some(value=>Number.isSafeInteger(value)&&value>0);
      const associationClear=states.association==="absent"||
        states.association==="observed"&&extra?.association_segments===0;
      const modernClear=states.modern_rf==="absent"||
        states.modern_rf==="observed"&&extra?.modern_hourly===0&&extra?.modern_five_minute===0;
      const mixedLegacy=[["five_minute",row.five_minute_rows],["hourly",row.hourly_rows]]
        .filter(([,count])=>Number.isSafeInteger(count)&&count>0).map(([kind])=>kind);
      const rawClear=row.raw_rows===0||row.raw_rows===null&&row.raw_bytes===null;
      const family=legacy&&modernClear&&associationClear?"legacy":
        !legacy&&modernPresent&&states.modern_rf==="observed"&&associationClear?"modern_rf":
        mixedLegacy.length&&rawClear&&modernPresent&&states.modern_rf==="observed"&&associationClear?"mixed":null;
      if(family)dateKinds.set(row.day,family);
      if(family==="mixed")mixedKinds.set(row.day,[...mixedLegacy,"modern_rf"]);
      box.disabled=!family;
      const title=`${dateText(row.day)} · 원시 ${integer(row.raw_rows)}건 · 5분 ${integer(row.five_minute_rows)}건 · 1시간 ${integer(row.hourly_rows)}건`;
      box.addEventListener("change",()=>{
        invalidateReceipt();
        if(box.checked&&chosen.size>=31){box.checked=false;output.textContent="한 번에 날짜를 31개까지 검토할 수 있습니다.";}
        else if(box.checked&&[...chosen].some(day=>dateKinds.get(day)!==family)){
          box.checked=false;output.textContent="기존 Radio와 별도 품질 날짜는 서로 다른 검토가 필요합니다. 기존 선택을 먼저 취소하세요.";
        }else{if(box.checked)chosen.add(row.day);else chosen.delete(row.day);output.textContent="선택이 변경되었습니다. 다시 검토하세요.";}
        update();
      });
      list.append(el("div"));list.lastElementChild.append(label(title,box),
        el("span",` · 일별 원시 파일 ${integer(row.raw_bytes)}바이트`));
      if(extra&&[extra.modern_hourly,extra.modern_five_minute,extra.association_segments]
          .some(value=>Number.isSafeInteger(value)&&value>0)){
        const mode=Number.isSafeInteger(extra.association_segments)&&extra.association_segments>0?"별도 승인 대상 · 보호 중 · 이 작업에서 삭제하지 않음 (겹치는 날짜의 통합 정리도 보류)":family==="mixed"?"기존 집계·별도 품질 함께 검토 가능 (보호 범위와 백업 확인 필요)":family==="modern_rf"?"별도 품질 날짜 검토 가능 (보호 범위와 백업 확인 필요)":"이 날짜의 통합 삭제는 확인 필요";
        list.lastElementChild.append(el("p",`별도 이력 보유 · 품질 1시간 ${integer(extra.modern_hourly)}건 / 5분 ${integer(extra.modern_five_minute)}건 / 연결 구간 ${integer(extra.association_segments)}건 · ${mode}`,"obs-note"));
      }
    }
    const parallelDays=[...modern.values()].filter(row=>[row.modern_hourly,row.modern_five_minute,row.association_segments]
      .some(value=>Number.isSafeInteger(value)&&value>0)).length;
    days.replaceChildren(el("p",`기존 Radio 이력 보유 ${integer(data.retained_days)}일 · 별도 품질·연결 이력이 확인된 날짜 ${parallelDays}일 · 일별 원시 파일 합계 ${integer(data.retained_raw_bytes)}바이트 · 공유 월별 집계 파일 ${integer(data.monthly_shared_bytes)}바이트 (선택 자료의 반환량 아님)`),list);
    if(Object.values(data.parallel_history?.states||{}).includes("unavailable"))
      days.prepend(el("p","별도 품질·연결 이력 일부를 확인할 수 없습니다. 미확인을 0건으로 계산하지 않습니다.","obs-note"));
    kinds.disabled=!Array.from(list.querySelectorAll("input")).some(box=>!box.disabled);
    update();
  }
  for(const input of types)input.addEventListener("change",()=>{
    invalidateReceipt();output.textContent="자료 종류가 변경되었습니다. 다시 검토하세요.";update();
  });
  for(const input of [first,last])input.addEventListener("change",()=>{
    clear(true);output.textContent="조회 기간이 변경되었습니다. 다시 집계하세요.";
  });
  reset.addEventListener("click",()=>{clear();output.textContent="선택과 검토를 취소했습니다. 삭제된 자료는 없습니다.";});
  form.addEventListener("submit",async event=>{
    event.preventDefault();if(!active()||busy||!first.value||!last.value)return;
    clear(true);const started=revision;busy=true;load.disabled=true;update();
    output.textContent="읽기 전용으로 집계 중입니다.";
    try{
      const data=await send({action:"inventory",first:first.value.replaceAll("-",""),last:last.value.replaceAll("-","")});
      if(active()&&revision===started){
        render(data);
        const hasParallel=(data.parallel_history?.days||[]).some(row=>
          [row.modern_hourly,row.modern_five_minute,row.association_segments].some(n=>Number.isSafeInteger(n)&&n>0));
        output.textContent=dateKinds.size?"집계가 끝났습니다. 검토할 수 있는 날짜를 직접 선택하세요.":
          hasParallel?"별도 품질·연결 이력이 확인됐습니다. 이 범위의 통합 삭제는 아직 확인이 필요합니다.":
          Object.values(data.parallel_history?.states||{}).includes("unavailable")?"일부 이력은 확인하지 못했습니다.":"이 기간에 확인된 이력이 없습니다.";
      }
    }catch(error){if(active()&&revision===started)output.textContent=resetBlockedMessage(error)||"기간 또는 저장소를 확인해 주세요. 현재 쓰는 파일은 읽기 전용으로도 확인되지 않을 수 있습니다.";}
    finally{busy=false;load.disabled=false;update();}
  });
  function backupReview(plan){
    if(plan.kinds.includes("raw")&&(plan.kinds.length!==1||plan.days.length>9)){
      backupPanel.replaceChildren(el("p","Radio 원시는 집계와 별도로 한 번에 9일 이하를 직접 선택해 검토하세요.","obs-note"));return;
    }
    const choices=el("button","검토할 백업 후보 보기"),select=el("select"),
      verify=el("button","선택한 백업 검증"),ack=el("button","이 백업 검토만 확인"),message=el("p"),
      final=el("button","선택한 날짜 삭제");
    for(const button of [choices,verify,ack,final])button.type="button";
    final.hidden=true;final.disabled=true;
    message.setAttribute("role","status");message.setAttribute("aria-label","백업 검토 상태");
    let token=null,locked=false,ready=false;
    const stamp=revision,current=()=>active()&&stamp===revision&&receipt===plan.receipt;
    const adjust=()=>{choices.disabled=locked;select.disabled=locked||select.options.length<2;
      verify.disabled=locked||!select.value;ack.disabled=locked||!token;final.hidden=!ready;final.disabled=locked||!ready;};
    const blank=el("option","백업을 직접 선택하세요.");blank.value="";select.append(blank);
    backupPanel.replaceChildren(choices,label("선택 날짜 검토용 백업",select),verify,ack,final,message);
    adjust();
    select.addEventListener("change",()=>{token=null;ready=false;message.textContent="백업이 변경되었습니다. 다시 검증하세요.";adjust();});
    async function act(fields,success){
      if(locked||!current())return;
      locked=true;adjust();
      try{const result=await send({...fields,receipt:plan.receipt});if(current())success(result);}
      catch(error){if(current())message.textContent=resetBlockedMessage(error)||"현재 백업과 보호 범위를 확인할 수 없습니다. 원본은 그대로입니다.";}
      finally{locked=false;if(current())adjust();}
    }
    choices.addEventListener("click",()=>{
      token=null;ready=false;select.replaceChildren(blank);
      act({action:"backup_choices"},data=>{
        for(const point of data.backup_choices||[]){
          const option=el("option",point.created_at);option.value=point.id;select.append(option);
        }
        message.textContent=select.options.length>1?"아래 백업 후보 중 하나를 직접 선택하세요. 후보를 나열한 것만으로는 검증되지 않습니다.":
          "확인 가능한 백업 후보가 없습니다.";
      });
    });
    verify.addEventListener("click",()=>{
      token=null;ready=false;
      act({action:"backup_select",backup_id:select.value},value=>{
        if(value.verified_backup!==true||typeof value.backup_receipt!=="string")throw Error("unavailable");
        token=value.backup_receipt;
        message.textContent="선택한 백업에서 해당 날짜의 자료와 보호 범위를 확인했습니다. 이 화면에서는 삭제하지 않습니다.";
      });
    });
    ack.addEventListener("click",()=>{
      act({action:"backup_acknowledge",backup_receipt:token,acknowledged:true},value=>{
        token=null;
        if(value.state!=="backup_acknowledged_not_queued")throw Error("unavailable");
        ready=value.execution_available===true;
        message.textContent="백업 검토를 확인했습니다. 수집 이력 삭제는 실행하거나 예약하지 않았습니다."+
          (ready?" 삭제하려면 선택한 날짜와 자료를 마지막으로 승인하세요.":"");
      });
    });
    final.addEventListener("click",async()=>{
      if(locked||!ready||!current())return;
      const counts=plan.selected_rows_by_kind.map(([kind,count])=>`${names[kind]||kind} ${integer(count)}건`).join(" · ");
      const question=`선택한 날짜: ${plan.days.map(dateText).join(", ")}\n삭제 대상: ${counts}\n검증된 백업은 유지됩니다. 실제 확보 용량은 미확인입니다. 정말 이 날짜의 자료만 삭제하시겠습니까?`;
      if(!window.confirm(question)||!current())return;
      // The exact one-time backend receipt, dates and kinds are still
      // authoritative. Do not allow a second action while the result is unknown.
      locked=true;ready=false;busy=true;adjust();
      const others=[first,last,load,review,reset,...types,...days.querySelectorAll("input")];
      const disabled=others.map(control=>control.disabled);
      others.forEach(control=>{control.disabled=true;});
      message.textContent="선택한 날짜만 정리 중입니다. 결과가 확인되기 전에는 다시 요청하지 마세요.";
      try{
        const value=await send({action:"approve",receipt:plan.receipt,days:plan.days,kinds:plan.kinds,approved:true});
        if(current()){
          if(value.state!=="completed"||!Array.isArray(value.results)||value.results.length!==plan.days.length*plan.kinds.length||
             value.results.some(row=>row.status!=="completed"||!Number.isSafeInteger(row.deleted_rows)))throw Error("unconfirmed");
          output.textContent=`선택한 날짜 ${plan.days.length}개, ${integer(value.results.reduce((sum,row)=>sum+row.deleted_rows,0))}건 정리 완료. 실제 확보 용량은 미확인입니다. 기간을 다시 집계하세요.`;
          receipt=null;chosen.clear();types.forEach(input=>{input.checked=false;});days.replaceChildren();kinds.disabled=true;
          backupPanel.replaceChildren();
        }
      }catch{
        if(current()){
          receipt=null;output.textContent="정리 완료를 확인하지 못했습니다. 자동 재시도하지 않습니다. 저장소와 이전 작업의 복구 상태를 확인하세요.";
          backupPanel.replaceChildren();chosen.clear();days.replaceChildren();kinds.disabled=true;types.forEach(input=>{input.checked=false;});
        }
      }finally{
        locked=false;busy=false;
        others.forEach((control,i)=>{if(control.isConnected)control.disabled=disabled[i];});
        update();if(current())adjust();
      }
    });
  }
  review.addEventListener("click",async()=>{
    if(!active()||busy||!chosen.size||!selectedTypes().length)return;
    const started=revision;busy=true;update();
    try{
      const plan=await send({action:"preview",days:[...chosen],kinds:selectedTypes()});
      if(!active()||revision!==started){if(active()&&plan.receipt)send({action:"cancel",receipt:plan.receipt}).catch(()=>{});return;}
      receipt=plan.receipt;backupReview(plan);
      const counts=plan.selected_rows_by_kind.map(([kind,count])=>`${names[kind]||kind} ${integer(count)}건`).join(" · ");
      output.textContent=`검토 대상: ${plan.days.map(dateText).join(", ")}. ${counts}. 실제 확보 용량과 복구 가능 여부는 미확인입니다. 보호 조건, 검증된 백업 및 전용 쓰기 경로가 확인되지 않아 삭제할 수 없습니다.`;
    }catch(error){if(active()&&revision===started)output.textContent=resetBlockedMessage(error)||"선택을 검토할 수 없습니다. 수집이 중지됐는지, 날짜의 이력과 저장소 상태가 유효한지 확인해 주세요.";}
    finally{busy=false;update();}
  });
  return section;
}

function desktopBackupDeletePanel(){
  const panel=el("details"), select=el("select"), msg=el("p");
  panel.id="local-backup-delete"; msg.setAttribute("role","status");
  const label=el("label","삭제할 백업 시점 "), load=el("button","백업 목록 확인"),
    remove=el("button","선택한 백업 삭제");
  label.append(select);load.type=remove.type="button";remove.disabled=true;
  panel.append(el("summary","백업본 삭제"),
    el("p","수집을 중지한 뒤 백업본 하나를 선택하세요. 매번 확인해야 삭제되며 운영 원본은 변경되지 않습니다.","obs-note"),
    load,label,remove,msg);
  const epoch=sessionGeneration, route="/api/operations/backup-delete";
  const active=()=>panel.isConnected&&!expired&&view==="settings"&&settingsTab==="data"&&epoch===sessionGeneration;
  let busy=false;
  function controls(){load.disabled=select.disabled=busy;remove.disabled=busy||!select.value;}
  async function send(fields){
    const response=await hostFetch(route,{method:"POST",
      body:new URLSearchParams({payload:JSON.stringify(fields)})});
    return response.json();
  }
  load.addEventListener("click",async()=>{
    if(!active()||busy)return;
    busy=true;select.replaceChildren();controls();
    try{
      const data=await send({action:"list"});
      if(!active())return;
      if(data.state!=="listed")throw Error("list unavailable");
      for(const point of data.points){
        const option=el("option",kst(point.created_at));option.value=point.point;select.append(option);
      }
      msg.textContent=data.interrupted?"중단된 삭제의 남은 파일은 보존 중입니다. 자동 재시도하지 않습니다.":
        (data.points.length?"백업 시점을 확인하고 삭제 대상을 선택하세요.":"삭제할 관리 백업본이 없습니다.");
      if(data.protected_only)msg.textContent+=" 현재 설치한 AWQM에서 만든 것인지 확인할 수 없는 백업 "+data.protected_only+"개는 삭제 대상에서 제외했습니다.";
    }catch{if(active())msg.textContent="백업 목록을 확인할 수 없습니다. 수집 중지와 저장소 상태를 확인하세요.";}
    finally{busy=false;if(active())controls();}
  });
  remove.addEventListener("click",async()=>{
    if(!active()||busy||!select.value)return;
    busy=true;controls();
    try{
      const plan=await send({action:"preview",point:select.value});
      if(!active())return;
      if(plan.state!=="confirm_required")throw Error("preview unavailable");
      const approved=confirm(kst(plan.created_at)+" 백업본 하나를 삭제할까요? 이 작업은 되돌릴 수 없으며 원본은 보존됩니다.");
      const result=await send({action:approved?"confirm":"cancel",receipt:plan.receipt,
        ...(approved?{approved:true}:{})});
      if(!active())return;
      select.replaceChildren();
      msg.textContent=({deleted:"선택한 백업본을 삭제했습니다.", cancelled:"삭제하지 않았습니다.",
        deletion_interrupted:"삭제가 중단되었습니다. 남은 파일을 보존하고 자동으로 재시도하지 않습니다."})[result.state]||
        "삭제를 완료하지 못했습니다. 백업 목록을 다시 확인하세요.";
    }catch{if(active())msg.textContent="삭제 요청을 확인할 수 없습니다. 백업 목록을 다시 확인하세요.";}
    finally{busy=false;if(active())controls();}
  });
  select.addEventListener("change",controls);
  return panel;
}

function localManualBackupPanel(){
  const panel=el("section");panel.id="local-manual-backup";
  const route="/api/operations/manual-backup",epoch=sessionGeneration;
  const start=el("button","지금 수동 백업"),refresh=el("button","백업 상태 다시 확인"),result=el("p");
  result.setAttribute("role","status");start.type=refresh.type="button";start.disabled=true;
  panel.append(el("h3","수집 데이터 수동 백업"),
    el("p","예약과 독립적으로 새 백업을 만듭니다. 핵심·Radio 원시/집계 및 현재 백업 지원 자료를 검증하며 설정·계정은 변경하지 않습니다. 기존 백업은 보존됩니다.","obs-note"),
    start,refresh,result);
  let busy=false,timer=null;
  const active=()=>panel.isConnected&&!expired&&view==="settings"&&settingsTab==="data"&&epoch===sessionGeneration;
  const labels={idle:"수동 백업 대기",running:"백업 진행 중",verified:"검증된 백업 생성 완료",
    owner_unavailable:"현재 수집 저장소에서 백업할 수 있는지 확인하지 못했습니다.",disk_protection:"저장 공간 부족으로 백업 보류",
    location_unavailable:"백업 위치 확인 필요",pending_writes:"저장 대기 중 · 나중에 다시 실행",
    failed:"백업 실패 · 원본 보존",cancelled:"백업을 취소했습니다. 새 파일을 만들지 않았습니다."};
  function render(value){
    result.textContent=(labels[value.state]||"백업 결과 미확인")+(value.at!=null?" · "+kst(value.at):"");
    start.disabled=busy||value.state==="running";
    if(value.state==="running"&&active())timer=setTimeout(load,1000);
  }
  async function load(){
    clearTimeout(timer);if(!active())return;
    try{const value=await request(route);if(active())render(value);}
    catch{if(active()){start.disabled=true;result.textContent="수집 자료의 저장 위치를 확인한 뒤 백업 상태를 다시 확인하세요.";}}
  }
  async function send(fields){
    const response=await hostFetch(route,{method:"POST",body:new URLSearchParams({payload:JSON.stringify(fields)})});
    if(!response.ok)throw Error("manual_backup_unavailable");
    return response.json();
  }
  start.addEventListener("click",async()=>{
    if(!active()||busy)return;
    busy=true;start.disabled=true;clearTimeout(timer);
    try{
      const plan=await send({action:"preview"});
      if(!active())return;
      const confirmed=confirm("새 수집 데이터 백업을 생성하고 검증할까요? 기존 백업과 원본은 그대로 둡니다.");
      const state=await send({action:confirmed?"confirm":"cancel",receipt:plan.receipt});
      if(active()){busy=false;render(state);}
    }catch{if(active()){result.textContent="백업 요청을 확인하지 못했습니다. 상태를 다시 확인하세요.";}}
    finally{busy=false;}
  });
  refresh.addEventListener("click",load);
  queueMicrotask(load);return panel;
}

function localBackupSchedulePanel(){
  const panel=el("section");panel.id="local-backup-schedule";
  const route="/api/operations/backup-schedule", epoch=sessionGeneration;
  panel.append(el("h3","수집 데이터 예약 백업"));
  const result=el("p","예약 설정 확인 중");result.setAttribute("role","status");
  const form=el("form"),enabled=el("input"),mode=el("select"),hours=el("input"),
    anchor=el("input"),weekday=el("select");
  enabled.type="checkbox";hours.type="number";hours.min="1";hours.max="24";hours.step="1";
  anchor.type="time";anchor.required=true;
  for(const [value,label] of [["interval","시간 간격"],["daily","매일"],["weekly","매주"]]){
    const o=el("option",label);o.value=value;mode.append(o);
  }
  ["월","화","수","목","금","토","일"].forEach((day,i)=>{const o=el("option",day);o.value=i;weekday.append(o);});
  const labeled=(label,input)=>{const l=el("label",label+" ");l.append(input);return l;};
  const save=el("button","예약 설정 저장"),next=el("p"),lastEvent=el("p"),manualEvents=el("div"),refresh=el("button","현재 예약 다시 확인");
  lastEvent.className="obs-note";
  save.type="submit";refresh.type="button";
  form.append(labeled("자동 백업 활성화",enabled),labeled("주기",mode),
    labeled("간격(시간)",hours),labeled("기준 시각(KST)",anchor),labeled("요일",weekday),save);
  panel.append(el("p","처음에는 꺼져 있습니다. 활성화 후 직접 저장해야 실행됩니다. 기존 백업을 자동 삭제하지 않습니다.","obs-note"),form,next,lastEvent,manualEvents,result,refresh);
  let current=null,busy=false,savedForm="";
  const readForm=()=>JSON.stringify([enabled.checked,mode.value,hours.value,anchor.value,weekday.value]);
  function trackChange(){
    if(!current||busy)return;
    const changed=readForm()!==savedForm;
    panel.dataset.settingsDirty=String(changed);
    if(changed)panel.dataset.edited="1";
    else delete panel.dataset.edited;
    result.textContent=changed?"저장하지 않은 예약 변경이 있습니다.":"현재 저장된 예약 설정";
  }
  const active=()=>panel.isConnected&&!expired&&view==="settings"&&settingsTab==="data"&&epoch===sessionGeneration;
  function controls(){
    for(const control of [enabled,mode,hours,anchor,weekday,save])control.disabled=busy||!current;
    if(current&&!busy){
      hours.disabled=mode.value!=="interval";
      weekday.disabled=mode.value!=="weekly";
    }
    refresh.disabled=busy;
  }
  function render(value){
    current=value;enabled.checked=value.enabled===true;mode.value=value.mode;hours.value=value.hours;
    anchor.value=String(Math.floor(value.anchor_minutes/60)).padStart(2,"0")+":"+String(value.anchor_minutes%60).padStart(2,"0");
    weekday.value=String(value.weekday);
    savedForm=readForm();
    delete panel.dataset.settingsDirty;
    delete panel.dataset.edited;
    next.textContent=value.enabled?"다음 예약: "+(value.next_at==null?"확인 불가":kst(value.next_at)):"예약 꺼짐 · 수동 실행과 독립";
    const event=value.event,reasons={failed:"검증 실패",owner_unavailable:"수집 저장소 사용 가능 여부 미확인",location_unavailable:"백업 위치 사용 불가",
      pending_writes:"수집 기록 저장 중이라 백업 보류",disk_protection:"백업 공간 부족",verified:"백업 검증 완료"};
    lastEvent.textContent=event?`최근 예약 상태 변경: ${event.state==="recovered"?"예약 백업 정상화 · 새 백업 검증 완료":reasons[event.cause]||"미확인"} · ${kst(event.at)} · ${event.retry==="when_available"?"조건이 회복될 때 확인":event.next_at==null?"다음 시각 미확인":"당시 다음 예약 "+kst(event.next_at)}`:"기록된 예약 상태 변경이 없습니다.";
    manualEvents.replaceChildren(...(Array.isArray(value.manual_events)?value.manual_events:[])
      .filter(text=>typeof text==="string").slice(0,2).map(text=>el("p",text,"obs-note")));
    controls();
  }
  async function load(){
    current=null;busy=true;controls();result.textContent="예약 설정 확인 중";
    try{
      const value=await request(route);
      if(active()){render(value);result.textContent="현재 저장된 예약 설정";}
    }catch{if(active())result.textContent="이 PC에 저장된 백업 일정을 읽을 수 없습니다. ‘현재 예약 다시 확인’을 누르세요.";}
    finally{busy=false;if(active())controls();}
  }
  refresh.addEventListener("click",()=>{
    if(panel.dataset.settingsDirty==="true"&&!confirm("입력한 변경을 버리고 저장된 예약을 다시 확인할까요?"))return;
    void load();
  });
  mode.addEventListener("change",controls);
  form.addEventListener("input",trackChange);
  form.addEventListener("change",trackChange);
  form.addEventListener("submit",async event=>{
    event.preventDefault();
    if(!active()||busy||!current||!form.reportValidity())return;
    const [h,m]=anchor.value.split(":").map(Number);
    const payload={revision:current.revision,confirmed:true,enabled:enabled.checked,
      mode:mode.value,hours:Number(hours.value),anchor_minutes:h*60+m,weekday:Number(weekday.value)};
    if(!confirm(payload.enabled?"이 예약으로 자동 백업을 실행하도록 승인할까요?":"자동 백업 예약을 끄시겠습니까? 기존 백업은 보존됩니다."))return;
    busy=true;panel.dataset.settingsSaving="true";controls();
    try{
      const response=await hostFetch(route,{method:"POST",body:new URLSearchParams({payload:JSON.stringify(payload)})});
      if(!response.ok)throw Error("backup_schedule_not_saved");
      const value=await response.json();
      if(active()){render(value);result.textContent="예약 설정 저장 완료";}
    }catch{if(active()){current=null;result.textContent="설정 결과를 확인하지 못했습니다. 다시 확인 후 저장하세요.";}}
    finally{busy=false;delete panel.dataset.settingsSaving;if(active())controls();}
  });
  controls();queueMicrotask(()=>{if(active())load();});return panel;
}


function showSettings(c){
  // Native storage workspace is outside #content in Desktop. Remove the
  // prior generated controls before every settings rebuild.
  $("settings-storage-actions")?.remove();
  const admin=$("role")?.dataset.role==="admin";
  const tab=normalizeSettingsTab(settingsTab)||"devices";
  settingsTab=tab;
  function disclosure(id,label,...contents){
    const group=el("details",null,"panel settings-disclosure");
    group.id=id;
    group.append(el("summary",label),...contents);
    return group;
  }
  if(tab==="devices"){
    const extra=el("div");extra.id="settings-device-extras";
    if(desktopHost){
      extra.hidden=$("device-health").hidden;
    }else{
      const box=el("div","등록 장비 조회 중");
      c.append(el("h3","등록 장비"),el("p","장비와 조회 계정은 서비스 관리자가 Windows 서비스 호스트에서 관리합니다.","obs-note"),box);
      request("/api/operations/overview").then(d=>{
        if(expired||!box.isConnected)return;
        const rows=(d.controllers||[]).map(r=>[r.id,r.hostname||"미확인",r.display_group_error?"설정 검토 필요":r.display_group?.name||"미지정",r.display_group?.role||"—",unified.observedRole(r,"미확인"),
          unified.button("현황 보기",()=>openControllerOverview(r.id))]);
        box.replaceChildren(rows.length?table(["장비","이름","설정 그룹","설정 역할","관측 역할","현황"],rows):el("p","등록된 장비가 없습니다."));
        if(d.controllers_truncated)box.append(el("p","조회 상한에 도달했습니다."));
      }).catch(()=>{if(box.isConnected)box.textContent="서비스 등록 정보를 조회할 수 없습니다.";});
    }
    if(window.AwqmV15Panels?.areaManagementPanel){
      const area=disclosure("settings-ap-areas","AP 구역 설정");
      area.addEventListener("toggle",()=>{
        if(area.open&&area.childElementCount===1)area.append(window.AwqmV15Panels.areaManagementPanel());
      });
      extra.append(area);
    }
    if((desktopHost||admin)&&window.AwqmV15Panels?.controlAccountPanel){
      extra.append(disclosure("settings-control-account","AP 재부팅용 제어 전용 계정",
        el("p","조회 계정과 별도로 관리합니다. 이 계정은 승인된 AP 한 대를 수동 재부팅할 때만 사용합니다.","obs-note"),
        window.AwqmV15Panels.controlAccountPanel({canEdit:true})));
    }
    c.append(extra);
    return;
  }
  if(tab==="collection"){
    if(window.AwqmV15Panels?.collectionPolicyPanel){
      c.append(window.AwqmV15Panels.collectionPolicyPanel({
        canEdit:desktopHost||admin,compactDesktop:desktopHost,
        cadenceOwner:()=>expired||(desktopHost&&operatorLocal?.handoff)?null:sessionGeneration,
      }));
    }
    c.append(disclosure("settings-device-collection-advanced","장비별 수집 보호와 계획 점검",
      wlcPerDeviceCollectionSettingsPanel()));
    if(!desktopHost)c.append(serviceCommandPeriods());
    return;
  }
  if(tab==="quality"){
    if(!desktopHost)c.append(el("p","Windows 트레이 알림은 로컬 앱에서 설정합니다.","obs-note"));
    const rf=el("p",null,"obs-note");rf.id="settings-rf-notice";
    c.append(rf);
    syncOperatorNotificationButton();
    if(window.AwqmV15Panels?.qualityPolicyPanel){
      c.append(disclosure("settings-collection-quality","무선 품질 판단 기준",
        window.AwqmV15Panels.qualityPolicyPanel({canEdit:desktopHost||admin})));
    }
    c.append(hangAdvancedDetails(desktopHost||admin));
    return;
  }
  if(tab==="display"){
    c.append(disclosure("settings-personal-colors","내 화면의 주의·위험 색상 기준",
      el("p","이 브라우저에서 현재 계정에만 적용됩니다. 공통 품질 판정은 유지됩니다.","obs-note"),
      referenceThresholdSettings()));
    if(desktopHost)c.append(disclosure("settings-program","프로그램 및 업데이트",
      el("p","작업 표시줄 시계 옆 AWQM 아이콘을 오른쪽 클릭하고 ‘시작 옵션’에서 Windows 로그인 시 AWQM 실행 여부를 선택하세요. 장비 수집은 직접 시작하세요."),
      el("p","업데이트하려면 변경을 저장하고 설치 폴더 밖에서 새 AWQM.exe를 실행하세요.")));
    return;
  }

  if(tab==="data"){
    const canPolicy=desktopHost||admin;
    const backupHost=disclosure("settings-backup-primary","설정 백업 및 복원",
      el("p",canPolicy?"화면 설정과 운영 정책을 파일로 저장합니다. 장비 비밀번호, 호스트 키, 수집 이력은 포함하지 않습니다.":
        "개인 화면 설정을 파일로 저장하거나 복원합니다. 공통 운영 정책은 관리자만 변경할 수 있습니다.","obs-note"));
    const bundle=unifiedSettingsBundlePanel(canPolicy);
    if(bundle)backupHost.append(bundle);
    const userSettingsLegacyHost=buildUserSettingsLegacyHost();
    backupHost.append(window.AwqmV15Panels?.unifiedDataBackupPanel?.({userSettingsLegacyHost,canPolicy})||userSettingsLegacyHost);
    const obsHost=disclosure("settings-observation-backup","수집 데이터 백업 및 복원");
    obsHost.dataset.backupCategory="observation_data";
    const intro=el("p",canPolicy?
      "화면과 운영 정책은 ‘설정 백업’, 측정 이력은 ‘수집 데이터 백업’에서 저장하세요. 설정 백업에는 장비 비밀번호와 SSH 호스트 키가 포함되지 않습니다.":
      "개인 화면 설정을 백업하거나 복원할 수 있습니다.","obs-note");
    intro.id="settings-backup-scope";
    c.append(intro,backupHost,obsHost);
    if(desktopHost&&window.AwqmOfflineAnalysisEntry){
      const offline=el("section",null,"panel");offline.id="settings-offline-analysis";
      offline.append(el("h3","오프라인 분석"),
        el("p","불러온 자료는 분석용으로만 열립니다. 운영 데이터를 바꾸거나 장비 수집을 시작하지 않습니다.","obs-note"),
        window.AwqmOfflineAnalysisEntry(),window.AwqmOfflineCreateDataEntry(),
        el("p","여러 자료를 내보내려면 최근 관측의 Radio 상세에서 대상을 먼저 추가하세요.","obs-note"));
      c.append(offline);
    }
    if(availability?.retentionSettings){
      c.append(disclosure("settings-retention-reference","이전 AP 보관 기간 확인 (참고용)",availability.retentionSettings()));
    }
    if(desktopHost){
      const receipt=el("p");receipt.id="retention-save-receipt";receipt.setAttribute("role","status");
      receipt.setAttribute("aria-label","보관 정책 저장 결과");
      for(const part of ["radio","ap"]){const line=el("span");line.dataset.retentionPart=part;receipt.append(line,el("br"));}
      if(retentionReceipts.radio||retentionReceipts.ap){
        c.append(receipt);
        renderRetentionReceipts();
      }
      c.append(disclosure("settings-reset-primary","수집 이력 또는 전체 설정 초기화",desktopResetReviewPanel()));
      obsHost.append(el("p","수집 이력과 집계 자료를 백업합니다. 예약을 처음 켤 때 기본 간격은 6시간입니다. 복원 전에 범위를 확인하세요. 장비 재부팅 확인 중에는 복원할 수 없습니다.","obs-note"));
      const generation=sessionGeneration, settingsAudit=settingsAuditPanel();
      const showStorage=info=>{
        if(view!=="settings"||settingsTab!=="data"||expired||generation!==sessionGeneration)return;
        unified.storage(info);
        $("storage-policy").replaceChildren(maintenancePanel(info,true,true),settingsAudit);
      };
      let capacityRequest=0;
      const refreshCapacity=()=>{
        const revision=++capacityRequest;
        request("/api/operations/overview").then(d=>{if(revision===capacityRequest)showStorage(d.storage);})
          .catch(()=>{if(revision===capacityRequest)showStorage(null);});
      };
      const storageActions=el("div");storageActions.id="settings-storage-actions";
      storageActions.append(desktopStorageThresholdPanel(),desktopStorageResumePanel(),localManualHistoryPanel());
      ($("data-settings")||obsHost).append(storageActions);
      obsHost.append(localBackupSchedulePanel(),localManualBackupPanel(),
        desktopBackupLocationPanel(refreshCapacity),desktopBackupLocationPanel(null,true),
        desktopRestoreReviewPanel(),desktopBackupDeletePanel());
      showStorage(null);
      refreshCapacity();
    }else{
      obsHost.append(el("p","서비스 저장 경로는 호스트에서 보호합니다. 복구는 관리자가 수집을 중지하고 검증한 백업을 복원한 뒤 확인합니다.","obs-note"));
      if(admin){
        c.append(serviceResetScopePanel());
        const box=el("div");
        const storage=el("dl",null,"storage-values");storage.id="service-storage";
        obsHost.append(storage);
        request("/api/operations/overview").then(d=>{
          if(!expired&&storage.isConnected)unified.storage(d.storage,storage);
        }).catch(()=>{if(!expired&&storage.isConnected)unified.storage(null,storage);});
        const read=unified.button("백업 상태 및 보존 정책 조회",async()=>{
          read.disabled=true;
          try{
            const d=await request("/api/admin/status");
            if(!expired&&box.isConnected)box.replaceChildren(maintenancePanel(d.maintenance,false,true),selectedHistoryCapacityPanel(d.selected_history_capacity));
          }catch{if(!expired)box.textContent="관리자 상태 조회 불가";}
          finally{read.disabled=false;}
        });
        obsHost.append(read,box,settingsAuditPanel(),unified.button("관리자 상태 화면 열기",()=>navigate("admin",true,true)));
      }else{
        obsHost.append(el("p","백업 상태와 보존 정책은 관리자만 조회할 수 있습니다.","obs-note"));
      }
    }
  }
}
let privatePrimaryBookmark=null, privateWlcBookmark=null, privateAreaBookmark=null, privateBookmarkEpoch=0, areaBookmarkEpoch=0, pendingPrivateBookmark=null;
let handledOperatorHistory=null;
let bookmarkFailure="";
function awaitBookmarkScope(){
  if(!(pendingPrivateBookmark || bookmarkFailure) || !["overview","incidents","observations"].includes(view))return false;
  // Collection controls live outside #content and may already be mounted
  // when the user navigates back to a saved cluster in the same tab.
  if(desktopHost){
    window.awqmSyncCollectionScope?.();
    paintGlobalClusterScope();
    showOperatorCollection();
    if($("notice")?.textContent==="저장된 관측을 확인하고 있습니다.")notice("");
  }
  const host=$("content");
  if (!host) return true;
  const box=el("section",null,"panel");
  box.id="bookmark-scope-check";
  box.append(el("p",bookmarkFailure||"저장된 조회 범위와 접근 권한을 확인하고 있습니다."));
  if(desktopHost)box.append(el("p",bookmarkFailure?
    "수집을 시작하거나 중지하려면 조회 범위를 다시 선택하거나 저장된 조건을 해제하세요.":
    "범위를 확인한 뒤 수집을 시작하거나 중지할 수 있습니다.","obs-note"));
  if(bookmarkFailure){
    $("scope-note").textContent=desktopHost?"":bookmarkFailure;
    const choose=el("button","저장된 조건을 해제하고 전체 허용 범위 보기");
    choose.type="button";
    choose.onclick=()=>{
      bookmarkFailure="";
      syncControllerScope("",true,false);
      clearObservationContext();
      syncPrivateWlcBookmark("");
      render();
      if(boardView(view))refresh(true);
    };
    box.append(choose);
  }
  host.replaceChildren(box);
  host.setAttribute("aria-busy",String(Boolean(pendingPrivateBookmark)));
  return true;
}
function desktopBookmarkEnvelope(hash=location.hash.slice(1)){
  if(!desktopHost||!["/","/devices"].includes(location.pathname)||
     !["127.0.0.1","localhost"].includes(location.hostname)||location.protocol!=="http:"||
     typeof hash!=="string"||hash.length>750)return null;
  const route=new URLSearchParams(hash);
  const grant=route.get("settings");
  if(!grant||!/^[-_A-Za-z0-9]{1,128}$/.test(grant)||
     [...route].some(([name])=>!["settings","bm"].includes(name)||route.getAll(name).length!==1))return null;
  return route;
}
function privateBookmarkAvailable(){
  return !detailRoute&&!expired&&!document.body.dataset.sessionPending&&
    (desktopHost?Boolean(desktopBookmarkEnvelope()):location.protocol==="https:"&&location.pathname==="/");
}
function invalidPrivateBookmark(own){
  if(own||!privateBookmarkAvailable())return false;
  const raw=desktopHost?desktopBookmarkEnvelope()?.get("bm"):location.hash.slice(1);
  return !!raw&&new URLSearchParams(raw).has("bookmark");
}
function readCurrentBookmark(){
  if(!privateBookmarkAvailable())return null;
  if(!desktopHost)return unified.operatorReadPrivateBookmark(location.hash.slice(1));
  const nested=desktopBookmarkEnvelope()?.get("bm");
  if(!nested)return null;
  const own=unified.operatorReadPrivateBookmark(nested);
  const common=own?null:unified.operatorReadShare(nested);
  return own||(common?{screen:common,wlc:null,area:null}:null);
}
function privateBookmarkKey(){
  return unified.operatorPrivateBookmarkKey(prefScope,desktopHost?"desktop":$("role")?.dataset.role);
}
async function privateBookmarkWlcChoices(){
  const data=await request("/api/settings/note-identities?kind=wlc-pins");
  if(data?.kind!=="wlc-pins"||!Array.isArray(data.bindings)||data.bindings.length>200)return [];
  return data.bindings.map(row=>({id:row?.slot,proof:row?.ref}));
}
function setPrimaryFilter(value){
  if(value?.startsWith("management:"))boardFilters.management_area=value.slice(11);
  if(value?.startsWith("group:"))boardFilters.cluster_group=value.slice(6);
  if(value?.startsWith("rf:"))boardFilters.rf_group=value.slice(3);
  if(["standalone","unconfirmed"].includes(value))boardFilters.service_scope=value;
}
function observedClusterChoices(scope){
  const held=new Set((scope?.retained_groups||[]).map(group=>group.id));
  return [...(scope?.observed_groups||[]),...(scope?.retained_groups||[])].map((group,index)=>{
    const alias=(scope.groups||[]).filter(g=>g.controllers.length===group.controllers.length&&
      g.controllers.every(id=>group.controllers.includes(id)));
    const name=alias.length===1?alias[0].name:"관측 클러스터 "+(index+1);
    return {id:"rf:"+group.id,controllers:group.controllers,name:name+(held.has(group.id)?" · 갱신 대기":"")};
  });
}
function primaryBookmarkId(){
  if(boardFilters.management_area)return "management:"+boardFilters.management_area;
  if(boardFilters.rf_group)return "rf:"+boardFilters.rf_group;
  if(boardFilters.cluster_group)return "group:"+boardFilters.cluster_group;
  return boardFilters.service_scope||"";
}
async function primaryBookmarkChoices(){
  // This read only resolves current membership, not any saved device rows.
  const data=await request("/api/interests?service_scope=all&scope_only=1");
  const scope=data.observation_scope;
  const choices=(scope?.groups||[]).map(group=>({id:"group:"+group.id,controllers:group.controllers}));
  choices.push(...observedClusterChoices(scope));
  choices.push(...(scope?.management_areas||[]).map(a=>({id:"management:"+a.id,controllers:a.controllers})));
  choices.push(...(scope?.retired_groups||[]).map(id=>({id:"rf:"+id,controllers:[],retired:true})));
  if(scope?.standalone_count)choices.push({id:"standalone",controllers:scope.standalone_controllers});
  if(scope?.unconfirmed_count)choices.push({id:"unconfirmed",controllers:scope.unconfirmed_controllers});
  return choices.map(item=>({...item,proof:item.id}));
}
function syncPrivateWlcBookmark(controller){
  const number=++privateBookmarkEpoch, epoch=sessionGeneration;
  privatePrimaryBookmark=privateWlcBookmark=privateAreaBookmark=null;
  areaBookmarkEpoch++;pendingPrivateBookmark=null;
  if(!privateBookmarkAvailable())return;
  syncSafeBookmark();
  const key=privateBookmarkKey(), primary=primaryBookmarkId();
  if(!key)return;
  if(primary)void unified.operatorPrivateBookmarkRef(key,"primary",primary).then(tag=>{
    if(!tag||number!==privateBookmarkEpoch||epoch!==sessionGeneration||!privateBookmarkAvailable()||
       primary!==primaryBookmarkId())return;
    privatePrimaryBookmark={id:primary,tag};
    syncSafeBookmark();
  });
  const listed=()=>registeredWlcCatalog.some(row=>row.id===controller)||obsHubState.wlcOptions.includes(controller);
  if(!controller||!listed())return;
  void (async()=>{
    try{
      const candidates=(await privateBookmarkWlcChoices()).filter(row=>row.id===controller);
      if(candidates.length!==1||number!==privateBookmarkEpoch)return;
      const tag=await unified.operatorPrivateBookmarkRef(key,"wlc",candidates[0].proof);
      if(!tag||number!==privateBookmarkEpoch||epoch!==sessionGeneration||!privateBookmarkAvailable()||
         boardFilters.controller!==controller||!listed())return;
      privateWlcBookmark={controller,tag};
      syncSafeBookmark();
    }catch{}
  })();
}
function syncPrivateAreaBookmark(group){
  if(!privateBookmarkAvailable()||!group?.controller||!obsHubState.areaGrouped||obsHubState.areaChannel!=null||
     obsHubState.q||!group.id||observationKey()!=="ap")return;
  const controller=boardFilters.controller||"", number=++areaBookmarkEpoch, epoch=sessionGeneration;
  const key=privateBookmarkKey();
  if(!key||controller&&group.controller!==controller)return;
  void (async()=>{
    const tag=await unified.operatorPrivateBookmarkRef(key,"area",group.id);
    if(!tag||number!==areaBookmarkEpoch||epoch!==sessionGeneration||!privateBookmarkAvailable()||
       view!=="observations"||observationKey()!=="ap"||(boardFilters.controller||"")!==controller||
       obsHubState.areaId!==group.id||!obsHubState.areaPicked)return;
    privateAreaBookmark={controller,id:group.id,tag};
    syncSafeBookmark();
  })();
}
async function privateBookmarkAreaChoices(controller,screen,primary){
  if(screen?.view!=="observations"||screen.tab!=="ap"||screen.area!==true)return [];
  const params=new URLSearchParams({areas:"1",page:"1",size:"1"});
  if(controller)params.set("controller",controller);
  if(screen.band)params.set("band",screen.band);
  if(screen.quick)params.set("quick",screen.quick);
  if(screen.sort)params.set("sort",screen.sort);
  params.set("service_scope",["standalone","unconfirmed"].includes(primary)?primary:"all");
  if(primary?.startsWith("management:"))params.set("management_area",primary.slice(11));
  if(primary?.startsWith("rf:"))params.set("rf_group",primary.slice(3));
  if(primary?.startsWith("group:"))params.set("cluster_group",primary.slice(6));
  const data=await readScoped("/api/observations/aps?"+params);
  const groups=data?.areas?.groups;
  if(!Array.isArray(groups)||groups.length>200)return [];
  return groups.filter(row=>row?.controller&&(!controller||row.controller===controller))
    .map(row=>({id:row.id,proof:row.id}));
}
async function restorePrivateWlcBookmark(bookmark){
  if(!privateBookmarkAvailable()||!bookmark||(!bookmark.wlc&&!bookmark.area&&!bookmark.primary))return;
  const number=++privateBookmarkEpoch, epoch=sessionGeneration, hash=location.hash;
  pendingPrivateBookmark=bookmark;
  bookmarkFailure="";
  clearDetail();
  awaitBookmarkScope();
  const active=()=>number===privateBookmarkEpoch&&epoch===sessionGeneration&&privateBookmarkAvailable()&&
    location.hash===hash&&view===bookmark.screen.view;
  let controller=null,area=null,primary=null,retired=false;
  try{
    const key=privateBookmarkKey();
    if(key&&bookmark.wlc)
      controller=await unified.operatorResolvePrivateBookmark(key,"wlc",bookmark.wlc,await privateBookmarkWlcChoices());
    if(key&&bookmark.primary&&active()){
      const choices=await primaryBookmarkChoices();
      primary=await unified.operatorResolvePrivateBookmark(key,"primary",bookmark.primary,choices);
      const choice=choices.find(row=>row.id===primary);
      retired=choice?.retired===true;
      if(controller&&!choice?.controllers?.includes(controller))controller=null;
    }
    if(key&&!retired&&bookmark.area&&active()&&(!bookmark.wlc||controller)&&(!bookmark.primary||primary))
      area=await unified.operatorResolvePrivateBookmark(key,"area",bookmark.area,
        await privateBookmarkAreaChoices(controller,bookmark.screen,primary));
  }catch{}
  if(pendingPrivateBookmark!==bookmark)return;
  pendingPrivateBookmark=null;
  if(!active()){
    if(desktopHost&&epoch===sessionGeneration&&!expired&&number===privateBookmarkEpoch){
      bookmarkFailure="저장된 조회 범위를 확인하지 못했습니다. 조회 범위를 다시 선택하세요.";
      awaitBookmarkScope();
    }
    return;
  }
  $("content").setAttribute("aria-busy","false");
  if(retired&&!desktopHost){
    syncControllerScope("",false,false);
    clearObservationContext();
    syncPrivateWlcBookmark("");
    if(view==="observations")renderObservationsHub($("content"));
    else applyScope({controller:""});
    const reason="저장된 클러스터의 소속이 종료되어 무선 서비스를 제공하는 모든 WLC로 전환했습니다.";
    if($("scope-note"))$("scope-note").textContent=reason;
    notice(reason);
    return;
  }
  if(retired||(bookmark.primary&&!primary)||(bookmark.wlc&&!controller)||(bookmark.area&&!area)){
    bookmarkFailure=retired?"저장된 클러스터 소속이 종료되었습니다. 조회 범위를 다시 선택하세요.":
      bookmark.primary&&!primary?"저장된 조회 범위를 복원할 수 없습니다. 클러스터 소속과 접근 권한을 확인하세요.":
      bookmark.wlc&&!controller?"저장된 WLC를 복원할 수 없습니다. 장비 등록과 접근 권한을 확인하세요.":
      "저장된 구역을 복원할 수 없습니다. 다시 선택하세요.";
    privatePrimaryBookmark=privateWlcBookmark=privateAreaBookmark=null;
    awaitBookmarkScope();
    return;
  }
  syncControllerScope(controller||"",false,false);
  setPrimaryFilter(primary);
  privatePrimaryBookmark=primary?{id:primary,tag:bookmark.primary}:null;
  privateWlcBookmark=controller?{controller,tag:bookmark.wlc}:null;
  privateAreaBookmark=area?{controller:controller||"",id:area,tag:bookmark.area}:null;
  if(view==="observations"){
    syncControllerScope(controller||"");
    if(area)Object.assign(obsHubState,{areaGrouped:true,areaId:area,areaPicked:true,areaCollapsed:false,page:1});
    renderObservationsHub($("content"));
  }else applyScope({controller:controller||""});
  syncSafeBookmark();

}
function safeBookmarkURL(){
  const local=desktopHost?desktopBookmarkEnvelope():null;
  if(detailRoute||(desktopHost?!local:location.protocol!=="https:"||location.pathname!=="/"))return null;
  const state=operatorScreenShareState();
  const controller=boardFilters.controller||"";
  // While a tag is pending, the address must not become a wider public
  // bookmark. An unresolvable reference prompts an explicit scope choice.
  const waiting="0".repeat(32), id=primaryBookmarkId();
  const primary=id?(privatePrimaryBookmark?.id===id?privatePrimaryBookmark.tag:waiting):null;
  const wlc=privateWlcBookmark?.controller===controller?privateWlcBookmark.tag:primary&&controller?waiting:null;
  const area=state?.view==="observations"&&state.tab==="ap"&&state.area&&obsHubState.areaPicked&&
    obsHubState.areaChannel==null&&privateAreaBookmark?.controller===controller&&privateAreaBookmark.id===obsHubState.areaId&&
    (!controller||wlc)?privateAreaBookmark.tag:null;
  const fragment=unified.operatorPrivateBookmarkFragment(state,{wlc,area,primary})||unified.operatorShareFragment(state);
  // Desktop keeps its existing native launch grant in place. Bookmark
  // information is nested, non-authorizing and never used for public copy.
  if(local){
    if(pendingPrivateBookmark||bookmarkFailure)return location.pathname+location.search+location.hash;
    if(fragment)local.set("bm",fragment);
    else local.delete("bm");
    return location.pathname+location.search+"#"+local.toString();
  }
  const old=location.hash.slice(1);
  const route=new URLSearchParams(old);
  if(old&&!route.has("share")&&!route.has("bookmark")&&!/^(overview|observations|incidents)(?:\/|$)/.test(old))return null;
  if(pendingPrivateBookmark||bookmarkFailure)return location.pathname+location.search+location.hash;
  return location.pathname+location.search+(fragment?"#"+fragment:"");
}
function syncSafeBookmark(){
  if(!unified||restoring||expired||pendingPrivateBookmark||history.state?.analysis)return;
  const url=safeBookmarkURL();
  if(url&&url!==location.pathname+location.search+location.hash)
    history.replaceState(history.state,"",url);
}
function applySafeBookmark(shared){
  bookmarkFailure="";
  if(!shared)return;
  const route=unified.operatorRoute(shared.view,shared.tab);
  if(!route.tab)return;
  shared={...shared,tab:route.tab};
  if(shared?.view==="observations"){
    const tab=shared.tab;
    Object.assign(obsHubState,{tab:["wlc","client","rf-cluster"].includes(tab)?tab:"ap",
      apSubView:["radios","ssids"].includes(tab)?tab:"physical",
      reviewMode:tab==="ap"&&["all","confirmed","normal","unknown"].includes(shared.review)?shared.review:"review",
      band:shared.band||"",quickRadio:shared.quick||"",radioSort:shared.sort||"severity",
      areaGrouped:shared.area===true,q:"",controller:"",areaId:"",areaChannel:null,rfGroup:"",ssidKind:"all",page:1});
  }else if(shared?.view==="incidents"){
    Object.assign(incidentsHubState,{tab:shared.tab,candidateBand:shared.band||"",
      candidateMode:shared.quick||"all",candidateQuery:"",autoRun:false,candidatePage:1,formalPage:1});
  }
}
function rememberRoute(replace=false){
  if(!unified||detailRoute||restoring||expired)return;
  const state=listView(view)?{awqm:"incidents",tab:incidentsHubState.tab}:
    {awqm:view,tab:isSettings(view)?settingsTab:view==="observations"?observationKey():null};
  if(!replace)saveViewPreference({view:isSettings(view)?"settings":view});
  const url=safeBookmarkURL();
  if(url===null)history[replace?"replaceState":"pushState"](state,"");
  else history[replace?"replaceState":"pushState"](state,"",url);
}
function openBoardKpi(kind,confirmedOnly=false){
  if(kind==="incidents"||kind==="suspected-ap"){
    if(kind==="suspected-ap")Object.assign(incidentsHubState,{
      candidateQuery:boardFilters.q||"",candidateBand:boardFilters.band||"",candidateMode:"all",
    });
    incidentsHubState.tab=kind==="suspected-ap"?"quality":"current";
    incidentsHubState.toolsOpen=kind==="suspected-ap";
    Object.assign(incidentIndexState.current,{kind:"all",page:1,notes:false,focus:false,q:"",confirmedOnly,workflow:"all",exactCase:null,nocCohort:null});
    incidentsHubState.candidatePage=1;
    incidentsHubState.formalPage=1;
    incidentsHubState.autoRun=false;
    navigate("incidents");
    return;
  }
  Object.assign(obsHubState,{band:"",freshness:"",risk_status:"",quickRadio:"",rfGroup:"",rfGroupLabel:""});
  jumpObservation(kind);
}
function jumpObservation(kind,controller=boardFilters.controller||""){
  const changed=(boardFilters.controller||"")!==controller;
  if(kind==="wlc"){
    syncControllerScope(controller);
    clearDetail();
    navigate("overview");
    if(changed)syncPrivateWlcBookmark(controller);
    return;
  }
  if(kind==="rf-cluster"){
    syncControllerScope(controller);
    clearDetail();
    navigate("overview");
    if(changed)syncPrivateWlcBookmark(controller);
    requestAnimationFrame(()=>{
      const deck=$("operator-overview-history");
      if(deck){deck.selectHistory("weekly");deck.scrollIntoView({block:"start"});}
    });
    return;
  }
  obsHubState.tabQueries[observationKey()]=obsHubState.q;
  // A total AP KPI represents the complete inventory of its explicit
  // source scope, not the separate default AP investigation list.
  if(kind==="ap"){obsHubState.reviewMode="all";obsHubState.pinsOnly=false;}
  obsHubState.tab=["radios","ssids"].includes(kind)?"ap":kind;
  obsHubState.apSubView=["radios","ssids"].includes(kind)?kind:"physical";
  obsHubState.q="";obsHubState.tabQueries[kind]="";obsHubState.controller=controller;obsHubState.page=1;
  syncControllerScope(controller);
  clearDetail();
  if(view==="observations")renderObservationsHub($("content"));else navigate("observations");
  if(changed)syncPrivateWlcBookmark(controller);
}
function setKioskURL(enabled){
  const u=new URL(location.href);
  if(enabled)u.searchParams.set("kiosk","1");
  else u.searchParams.delete("kiosk");
  history.replaceState(history.state,"",u.pathname+u.search+u.hash);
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

function renderClusterResourceSummary(host,data,peak){
  if(!data?.members)return;
  const box=el("section",null,"panel");
  box.id="cluster-resource-summary";
  box.append(el("h3","선택 클러스터 수집 요약"),
    el("p","WLC "+data.members+"대 · SSH 연결 "+data.connection.connected+
       " · 끊김 "+data.connection.disconnected+" · 미확인 "+data.connection.unconfirmed),
    el("p",["cpu","memory"].map(key=>{
      const row=data[key], label=key==="cpu"?"CPU":"메모리";
      return row?.samples?label+" 평균 "+row.mean+"% · 최대 "+row.max+
        "% (측정 "+row.samples+"/"+data.members+"대)":label+" 미측정";
    }).join(" / ")),
    el("p","마지막 수집 성공: "+kst(data.last_success_at)));
  if(data.members>=2)box.append(el("p",peak?.basis==="aligned_unique_associations"
    ?"최근 24시간 확인된 고유 단말 최대 "+peak.clients+"대 · "+kst(peak.at)+
      " · 전체 구성원이 시간 정렬된 관측 "+peak.samples+"회 중 최대"
    :"최근 24시간 고유 단말 최대 미확인 · 전체 구성원의 시간 정렬 관측 필요"));
  host.prepend(box);
}
function overviewRfKey(){
  return JSON.stringify([overviewHistoryEpoch,sessionGeneration,boardFilters,boardRfBand]);
}
function requestOverviewRfDetail(control, retry=false){
  // Transient view-only cache. Automatic board redraws never initiate a
  // history read; a disclosure/band change is the only initiating action.
  if(view!=="overview"||expired||!control?.isConnected||!control.open)return;
  const key=overviewRfKey();
  if(overviewRfDetail?.key===key && (overviewRfDetail.pending || !retry))return;
  const requestState={key,pending:true,result:null,error:false,at:0};
  overviewRfDetail=requestState;
  const params=scopeParams(boardFilters);
  if(boardRfBand!=="5GHz")params.set("rf_band",boardRfBand);
  void request("/api/operations/overview?"+params).then(data=>{
    requestState.result=data.rf_clusters;
    requestState.error=data.rf_clusters==null;
    requestState.at=Date.now();
  }).catch(()=>{
    requestState.error=true;
  }).finally(()=>{
    requestState.pending=false;
    if(!expired&&view==="overview"&&overviewRfDetail===requestState&&overviewRfKey()===key
       &&$("overview-optional-details")?.open)render();
  });
}
// Keep the live device form in place. DOM and keyboard order follow the
// displayed order even when collection starts or a real warning clears.
function placeOverviewItem(node,before){
  if(node.nextElementSibling===before)return;
  const parent=before.parentElement,active=document.activeElement;
  if(parent.moveBefore)parent.moveBefore(node,before);
  else{
    parent.insertBefore(node,before);
    if(node.contains(active)&&document.activeElement===document.body)active.focus({preventScroll:true});
  }
}
function positionOverviewPriority(){
  const lead=$("overview-priority");
  if(!desktopHost||!lead)return;
  if(expired||view!=="overview"||!overviewData){
    lead.hidden=true;
    if(lead.firstChild)lead.replaceChildren();
    return;
  }
  if(!lead.firstChild)return;
  const hc=operatorLocal?.header_control;
  const running=hc?.state==="running"&&!hc.tray_paused&&!hc.accountRequired&&!operatorLocal.testing&&
    hc.controllers?.some(c=>c.running&&!c.paused);
  const health=$("operator-collector-health"),warningsEnd=$("operator-return-summary");
  const end=running?warningsEnd:$("content");
  if(health.classList.contains("operator-collection-alert")){
    placeOverviewItem(lead,end);
    placeOverviewItem(health,running?lead:warningsEnd);
  }else{
    placeOverviewItem(health,end);
    placeOverviewItem(lead,health);
  }
  lead.hidden=false;
}
function mountOverviewPriority(root){
  if(!desktopHost||view!=="overview")return;
  const lead=$("overview-priority");
  const cards=root.querySelector('[data-overview-region="summary"] > .status-cards');
  const preview=root.querySelector("#overview-review-preview");
  if(!lead||!cards||!preview)return;
  const fragment=document.createDocumentFragment();
  fragment.append(root.querySelector("#overview-clusters"),cards,preview);
  const active=lead.contains(document.activeElement)?document.activeElement:null;
  dom.patchChildren(lead,fragment);
  if(active&&!active.isConnected&&document.activeElement===document.body)
    lead.querySelector('[data-focus-key="overview-quality"]')?.focus({preventScroll:true});
  positionOverviewPriority();
}
function updateBoard(content) {
  const active=document.activeElement, focusKey=active?.dataset.focusKey;
  const x=window.scrollX, y=window.scrollY;
  const scrollers=[...content.querySelectorAll(".table-wrap")];
  if(document.fullscreenElement)scrollers.push(document.fullscreenElement);
  const scrolls=scrollers.map(node=>[node,node.scrollLeft,node.scrollTop]);
  const next=el("div");
  renderBoard(next,true,content);
  dom.patchChildren(content,next);
  if(focusKey&&!active.isConnected&&document.activeElement===document.body){
    Array.from(content.querySelectorAll("[data-focus-key]")).find(b=>b.dataset.focusKey===focusKey)?.focus({preventScroll:true});
  }
  for(const [node,left,top] of scrolls)if(node.isConnected&&(node.scrollLeft!==left||node.scrollTop!==top))node.scrollTo(left,top);
  if(window.scrollX!==x||window.scrollY!==y)window.scrollTo(x,y);
}

function archivedConnectionBoard(data,patching,stateRoot){
  const group=el("details",null,"panel");
  group.id="ap-connection-archive";
  group.open=!!(patching&&stateRoot.querySelector("#ap-connection-archive[open]"));
  group.append(el("summary","이전 AP 연결 이력"),apConnectionBoard(data,patching,stateRoot));
  return group;
}

function apConnectionBoard(data,patching,stateRoot){
  const scope=overviewData?.observation_scope;
  const scopeKey=JSON.stringify([sessionGeneration,boardFilters,scope?.controllers,
    scope?.service_scope,scope?.management_area,scope?.cluster_group,scope?.rf_group,data.admin]);
  return availability.board(data,{
    scopeKey,
    liveRows:patching?[...stateRoot.querySelectorAll("#availability-board > .ap-connection-row")]:null,
    retain:dom.retainedSlot,
  });
}

async function loadNocConnection(pane,row){
  if(expired||view!=="noc"||kioskActive||!pane.isConnected)return;
  const frame=JSON.stringify([sessionGeneration,boardFilters]);
  const current=()=>!expired&&!kioskActive&&view==="noc"&&pane.isConnected&&
    frame===JSON.stringify([sessionGeneration,boardFilters]);
  pane.dataset.loaded="pending";
  pane.textContent="연결 이력 확인 중";
  const labels={STATE_DOWN:"끊김 확인",RECOVERED:"복구 확인",OBS_GAP:"관측 공백",UPTIME_RESET:"재시작 근거"};
  try{
    const params=new URLSearchParams({view:"detail",ref:row.ref,expected_controller:row.controller,window:"24h"});
    const d=await request("/api/ap-availability?"+params);
    if(!current())return;
    const events=Array.isArray(d.timeline)?d.timeline.filter(e=>Object.hasOwn(labels,e.kind)).slice(0,12):[];
    pane.replaceChildren(d.history_basis==="membership_unconfirmed"?
      el("p","당시 담당 장비가 미확인이라 연결 이력을 표시할 수 없습니다."):
      events.length?table(["시각 (KST)","연결 상태"],events.map(e=>[kst(e.at),labels[e.kind]])):
      el("p","최근 24시간 안에 확인된 연결 이력이 없습니다."));
    pane.dataset.loaded="complete";
  }catch(e){
    if(!current())return;
    delete pane.dataset.loaded;
    pane.textContent="연결 이력을 확인하지 못했습니다. 닫았다가 다시 열어 주세요.";
  }
}

// The compact NOC opens stored evidence only. The ordinary AP detail has
// operational controls; do not mount those inside the read-only NOC surface.
async function openNocApSummary(ref,opener,scope){
  if(expired||view!=="noc"||kioskActive||!opener?.isConnected||
     scope!==JSON.stringify([sessionGeneration,boardFilters])||
     !unified.operatorApToken(ref?.id)||!ref.controller)return;
  clearDetail();lastFocus=opener;
  const ticket={kind:"noc-ap-summary",id:ref.id};
  selected=ticket;
  const read=new AbortController();apDetailRead=read;
  const current=()=>!expired&&view==="noc"&&!kioskActive&&selected===ticket&&
    scope===JSON.stringify([sessionGeneration,boardFilters]);
  $("detail").hidden=false;
  const out=$("detailBody");
  out.replaceChildren(el("p","현재 AP 요약 조회 중"));
  $("close").focus({preventScroll:true});
  try{
    const q=new URLSearchParams({id:ref.id,controller:ref.controller,summary:"1"});
    const summary=await readJson(scopeRequestPath("/api/observations/ap?"+q),read.signal);
    if(!current())return;
    if(summary.summary!==true||summary.identity_verified!==true||summary.id!==ref.id||
       summary.controller!==ref.controller)throw Error("AP scope changed");
    const panel=el("section",null,"obs-detail-section");
    panel.setAttribute("aria-label","AP 요약");
    panel.append(el("h3",summary.ap_name+" · AP 요약"),
      el("p","저장 관측 · "+(summary.published_at?kst(summary.published_at)+" KST":"시각 미확인")));
    if(summary.operator_reading){
      const total=el("div");
      total.append(el("strong","AP 연결 단말 수"),dom.apClientTotal(summary.operator_reading,
        {current:summary.status==="current",explain:true}));
      panel.append(total);
    }
    panel.append(el("h4","SSID 상태 및 고유 단말 수"),summary.ssids.length?
      table(["SSID","관측 상태","고유 단말 수"],summary.ssids.map(row=>[
        row.kind==="hidden"?"숨김 SSID":row.name,row.status==="observed"?"AP에서 확인":row.status==="partial"?"일부 확인":"미확인",
        (row.clients==null?"미측정":row.clients+"대")+(row.uncertain?" · 확인 필요 "+row.uncertain+"대":"")]),false):
      el("p","현재 확인 가능한 SSID 정보가 없습니다."));
    panel.append(el("h4","Radio"),summary.radios.length?
      table(["대역","채널","사용률 %","간섭률 %","관측 KST"],summary.radios.map(row=>[
        row.band,row.channel,row.utilization??"미측정",row.interference??"미측정",row.observed_at?kst(row.observed_at):"미확인"]),false):
      el("p","현재 확인 가능한 Radio 정보가 없습니다."));
    out.replaceChildren(panel);
  }catch(e){
    if(current())out.replaceChildren(el("p","현재 범위의 물리 AP를 확인할 수 없습니다."));
  }
}

function renderBoard(c,patching=false,stateRoot=c) {
  if(kioskActive&&view==="noc")c.dataset.kioskSlide=kioskSlides[kioskSlide];
  else delete c.dataset.kioskSlide;
  if(kioskActive&&view==="noc"&&kioskSlide!==0){
    unified.renderKioskSummary(c,kioskSlides[kioskSlide],overviewData);
    syncNocClock();return;
  }
  if(!overviewData && (view!=="noc"||nocDetailed)){
    c.replaceChildren(el("p",overviewError || "저장된 관측 조회 중",overviewError?"":"operator-initial-wait"));return;
  }
  if(view==="noc"&&!nocDetailed){
    const scope=JSON.stringify([sessionGeneration,boardFilters]);
    if(nocScope!==scope){nocPage=0;nocEvidenceMode=false;nocScope=scope;nocNext=performance.now()+nocAutoIntervalMs;}
    const frame=unified.operatorNocFrame(overviewData,Object.values(boardFilters).some(Boolean),nocPage,Date.now()/1000,nocEvidenceMode&&!kioskActive);
    nocPage=frame.page;
    if(frame.pages<=1)nocAutoTurn=false;
    unified.renderView(c,view,overviewData,{
      limited:Object.values(boardFilters).some(Boolean),nocDetailed:()=>false,
      loadNocConnection:kioskActive?null:loadNocConnection,
      openNocHang:kioskActive?null:(id,opener)=>{
        if(expired||view!=="noc"||kioskActive||!opener?.isConnected||
           scope!==JSON.stringify([sessionGeneration,boardFilters])||
           Object.values(boardFilters).some(Boolean)||!unified.operatorApToken(id))return;
        clearDetail();lastFocus=opener;$("detail").hidden=false;
        hangPanel.detail($("detailBody"),id,{readOnly:true});
        $("close").focus({preventScroll:true});
      },
      openNocAp:kioskActive?null:(ref,opener)=>void openNocApSummary(ref,opener,scope),
      openNocCase:kioskActive?null:(event,opener)=>{
        if(expired||view!=="noc"||kioskActive||!opener?.isConnected||scope!==JSON.stringify([sessionGeneration,boardFilters])||
           typeof event?.id!=="string"||!event.id||event.id.length>128||
           !["hang","hang_v15","availability","rf"].includes(event.source))return;
        const kind={hang:"hang",hang_v15:"hang",availability:"availability",rf:"rf"}[event.source];
        Object.assign(incidentIndexState.current,{kind,page:1,q:event.id,notes:false,focus:false,
          confirmedOnly:false,workflow:"all",nocCohort:null,exactCase:{id:event.id,source:event.source,controller:event.controller}});
        Object.assign(incidentsHubState,{tab:"current",toolsOpen:false,hangGroup:null,autoRun:false});
        navigate("incidents");
      },
      openNocWorkflow:kioskActive?null:(stage,opener)=>{
        if(expired||view!=="noc"||kioskActive||!opener?.isConnected||scope!==JSON.stringify([sessionGeneration,boardFilters])||
           !["all","action_needed","working","recovery_pending","held","impact"].includes(stage))return;
        if(!overviewSource || (boardOverviewRequest&&boardOverviewRequest.source!==overviewSource))return;
        const counted=new URLSearchParams(overviewSource.split("?",2)[1]||"");
        if(counted.get("noc_current")!=="1")return;
        const currentScope=scopeParams(boardFilters);
        for(const key of ["controller","service_scope","management_area","cluster_group","rf_group","q","band","freshness","risk_status"])
          if((counted.get(key)||"")!==(currentScope.get(key)||""))return;
        const band=counted.get("band")||counted.get("rf_band")||"";
        if((counted.get("rf_band")||"")!==(boardRfBand!=="5GHz"?boardRfBand:""))return;
        const cohort={controller:counted.get("controller")||"",band};
        for(const key of ["q","freshness","risk_status"])
          if(counted.has(key))cohort[key]=counted.get(key);
        // Even broad NOC links keep their own controller scope rather
        // than inheriting a stale filter from a previously viewed AP list.
        Object.assign(incidentIndexState.current,{kind:"all",page:1,q:"",notes:false,focus:false,
          workflow:stage==="impact"?"all":stage,confirmedOnly:stage==="impact",exactCase:null,
          nocCohort:cohort});
        Object.assign(incidentsHubState,{tab:"current",toolsOpen:false,hangGroup:null,autoRun:false});
        navigate("incidents");
      },
      openNocReview:kioskActive?null:(mode,opener)=>{
        if(expired||view!=="noc"||kioskActive||!opener?.isConnected||scope!==JSON.stringify([sessionGeneration,boardFilters])||
           !["review","unknown"].includes(mode))return;
        Object.assign(obsHubState,{reviewMode:mode,tab:"ap",apSubView:"physical",page:1,
          q:boardFilters.q||"",controller:boardFilters.controller||"",band:boardFilters.band||
            (boardRfBand!=="5GHz"?boardRfBand:""),freshness:boardFilters.freshness||"",
          risk_status:boardFilters.risk_status||"",quickRadio:"",pinsOnly:false,areaId:"",areaPicked:false,
          areaChipId:"",apModelId:"",areaChannel:null,areaCollapsed:false,areaGrouped:false});
        navigate("observations");
      },
      nocHistoryScope:scope,
      retainNocHistory:patching?key=>{
        const history=[...stateRoot.querySelectorAll("details[data-noc-connection-history]")]
          .find(node=>node.awqmRowKey===key);
        return history?dom.retainedSlot(history):null;
      }:null,
      nocPage:()=>nocPage,nocPaused:()=>nocPaused,
      nocEvidenceMode:()=>nocEvidenceMode&&!kioskActive,
      toggleNocEvidence:kioskActive?null:()=>{
        if(expired||view!=="noc"||scope!==JSON.stringify([sessionGeneration,boardFilters]))return;
        nocEvidenceMode=!nocEvidenceMode;nocPage=0;nocAutoTurn=false;
        nocNext=performance.now()+nocAutoIntervalMs;render();
        $("content").querySelector('[data-focus-key="noc-evidence-mode"]')?.focus({preventScroll:true});
      },
      nocAutoTurn:()=>nocAutoTurn,
      nocAutoIntervalMs:()=>nocAutoIntervalMs,
      prevNocPage:()=>stepNocPage(-1),
      nextNocPage:()=>stepNocPage(1),
      toggleNocAutoTurn:()=>{
        nocAutoTurn=!nocAutoTurn;
        nocNext=performance.now()+nocAutoIntervalMs;
        render();
      },
      setNocAutoInterval:ms=>{
        nocAutoIntervalMs=ms===30000?30000:15000;
        nocNext=performance.now()+nocAutoIntervalMs;
        render();
      },
      toggleNocPause:()=>{nocPaused=!nocPaused;nocNext=performance.now()+nocAutoIntervalMs;render();}
    });
    // The compact NOC never duplicates the availability rows. The detailed
    // NOC and ordinary overview still expose the existing availability board.
    syncNocClock();
    return;
  }
  const previousSparklines=overviewSparklines;
  overviewSparklines=new Map();
  const sparkScope=JSON.stringify([view,sessionGeneration,boardFilters]);
  const rfDetail=view==="overview"&&overviewRfDetail?.key===overviewRfKey()?overviewRfDetail:null;
  unified.renderView(c,view,overviewData,{
    stateRoot,
    retainSection:patching?dom.retainedSlot:null,
    overviewDetailScope:JSON.stringify([overviewHistoryEpoch,sparkScope]),
    overviewLayout:uiViewPrefs.overviewLayout,
    rfDetails:rfDetail,
    readRfDetails:requestOverviewRfDetail,
    invalidateRfDetails:()=>{
      if(overviewRfDetail?.pending||Date.now()-(overviewRfDetail?.at||0)>=300000)overviewRfDetail=null;
    },
    navigate,radio:(id,controller)=>openRadio(id,boardFilters.cluster_group?controller||(overviewData.attention||[]).find(row=>row.id===id)?.controller||"":""),
    incident:openIncident,diagnostics:()=>openDiagnostics($("global-wlc").value||boardFilters.controller||""),diagnosticsFor:openDiagnostics,
    notify:notice,limited:Object.values(boardFilters).some(Boolean),
    historyScope:JSON.stringify([overviewHistoryEpoch,sessionGeneration,boardFilters,boardRfBand]),
    hours:()=>trendHours,setHours:(value,rerender=true)=>{
      trendHours=value;saveViewPreference({hours:value});if(rerender)render();
    },
    trend:(target,hours,draft)=>{
      if(view==="overview")return void drawTrend(target,hours,draft);
      const key=JSON.stringify([sessionGeneration,target.id,target.controller,hours,boardFilters]);
      const host=patching&&boardTrendElement?.awqmRowKey===key?boardTrendElement:draft;
      host.awqmRowKey=key;host.awqmLiveHost=true;
      if(host!==draft)draft.replaceWith(dom.retainedSlot(host));
      boardTrendElement=host;
      void drawTrend(target,hours,host);
    },
    hourly:operatorHourlyPanel,
    clearHourly:()=>{operatorHourlyRequest=null;},
    clearWeekly:()=>{rfViewState.seq++;rfViewState.inFlightGroups=null;},
    apNote:radioId=>operatorApNoteBadge(overviewData?.operator_stable_ap_note_ids?.[radioId],overviewData?.operator_ap_note_ids?.[radioId]),
    rfEpisode:id=>openApDetail(id,24),
    rfAck:(row,tone,panel)=>rfAcknowledgment(row,overviewData?.published_at,tone,panel),
    recoveryOpen:recentRecoveryScope===sparkScope,
    setRecoveryOpen:open=>{recentRecoveryScope=open?sparkScope:null;},
    miniTrend:row=>{
      const key=JSON.stringify([sparkScope,row.controller,row.id]);
      const currentStatus=overviewData.radio_observation?.controllers?.items?.find(item=>item.controller===row.controller);
      const observed={...row,controller_radio_status:currentStatus};
      const pane=previousSparklines.get(key)||operatorMiniTrend(observed,{row:true,preserveOverviewFocus:true,
        valid:()=>overviewSparklines.has(key)});
      pane.awqmRowKey=key;pane.awqmLiveHost=true;
      pane._updateTarget(observed);
      overviewSparklines.set(key,pane);
      return patching?dom.retainedSlot(pane):pane;
    },
    expandedLoad:expandedLoadGroups,collapsedWlcGroups,mmRoleHistory,paused:()=>refreshPaused,togglePause:()=>{
      refreshPaused=!refreshPaused;
      if(refreshPaused&&boardOverviewRequest){
        // Do not let a response already in flight replace the frozen frame.
        revision++;boardOverviewRequest=null;busy=false;
        $("content").setAttribute("aria-busy","false");
      }
      render();
      if(!refreshPaused)refresh(true);
    },
    controller:(id,row,data)=>openWlcDetail(row,data),
    controllerFilter:boardFilters.controller||"",
    openComparison:openV15Comparison,
    rfClusterPanel:host=>{
      if(!host)return;
      host.replaceChildren(rfClusterWorkspace(rfViewState,{
        openRfRadio:(gid,tok,opts)=>openRfRadioDetail(gid,tok,opts),
        onStateChange:()=>{}
      }));
    },
    kpi:openBoardKpi,
    openReviewAps:openDefaultApList,
    overviewApSummary,
    collectionDetail:()=>desktopHost&&deviceWlcCatalog.length===0&&!overviewData?.expected_controllers?
      navigate("settings"):openDiagnostics(boardFilters.controller||""),
    nocDetailed:()=>true,
    nocRfGroup:()=>nocRfGroupId,
    setNocRfGroup:gid=>{nocRfGroupId=gid||"";render();},
    overviewBand:boardRfBand,
    setOverviewBand:band=>{
      if(!["5GHz","2.4GHz"].includes(band)||boardRfBand===band)return;
      boardRfBand=band;
      refresh(true);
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
  mountOverviewPriority(c);
  if(availability&&overviewData.ap_availability&&(!desktopHost||view!=="overview"||(!overviewData.ap_availability.regular&&overviewData.ap_availability.connection?.rows?.length))){
    (c.querySelector('[data-overview-region="summary"]')||c).append(
      desktopHost&&view==="overview"?
        archivedConnectionBoard(overviewData.ap_availability,patching,stateRoot):
        apConnectionBoard(overviewData.ap_availability,patching,stateRoot));
  }

  if(view==="overview")renderClusterResourceSummary(c.querySelector('[data-overview-region="summary"]')||c, overviewData.cluster_resource_summary,overviewData.cluster_client_peak);
  if(overviewData.hang_summary_unavailable || overviewData.hang_write_unavailable){
    const section=el("section",null,"panel");
    section.append(el("h3","AP 통신 정지 의심(Hang)"),el("p",overviewData.hang_write_unavailable
      ?"새 자료를 분석하거나 저장할 수 없습니다. 기존 이력과 저장 공간을 확인하세요."
      :"AP 통신 정지 의심 대수를 확인할 수 없습니다."));
    (c.querySelector('[data-overview-region="summary"]')||c).append(section);
  }else if(Array.isArray(overviewData.hang_groups)){
    const section=el("section",null,"panel");
    section.append(el("h3","AP 통신 정지 의심(Hang)"));
    const groups=overviewData.hang_groups;
    section.append(groups.length?table(["클러스터","통신 정지 의심 AP","관측 AP","마지막 유효 관측 (KST)","사건"],groups.map(g=>[
      g.cluster_group||"그룹 미확인",g.suspected,g.observed,hangPanel.time(g.last_valid_utc),
      primaryScopeSelected()?"해당 범위 집계":unified.button("사건 보기",()=>{incidentsHubState.tab="hang";incidentsHubState.hangGroup=g.cluster_group;navigate("incidents");})
    ])):el("p","담당 WLC(MD)에서 AP 자료를 수집하면 여기에 표시됩니다."));
    (c.querySelector('[data-overview-region="summary"]')||c).append(section);
  }
  if(!patching&&view==="overview"){
    if(pendingOpenOverviewHistory){
      const deck=c.querySelector("#operator-overview-history");
      if(deck){
        pendingOpenOverviewHistory=false;
        if(deck.selectHistory)deck.selectHistory("weekly");
        else{
          const existing=deck.querySelector("#rf-cluster-panel");
          if(existing&&typeof existing.refreshData==="function")void existing.refreshData();
        }
        (deck.querySelector("#overview-rf-cluster-section")||deck).scrollIntoView?.({block:"start"});
      }
    }
  }
}
function render(){
  const focusKey=document.activeElement?.dataset.focusKey;
  const priorKey=lastFocus?.dataset?.focusKey;
  const action=renderContent();
  syncOperatorPageLink();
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
  if(expired||awaitBookmarkScope())return;
  if(view!=="settings")$("settings-storage-actions")?.remove();
  const c=$("content");
  c.removeAttribute("data-operator-refreshing");delete c.dataset.kioskSlide;$("heading").textContent=names[view];
  if(unified && boardView(view)){
    if(view==="noc"&&!nocDetailed&&!kioskActive&&c.querySelector(".operator-noc"))updateBoard(c);
    else renderBoard(c);
    return;
  }
  c.replaceChildren();
  if(view==="observations"){return renderObservationsHub(c);}
  if(view==="diagnostics")return renderDiagnostics(diagScope);
  if(view==="settings")return showSettings(c);
  if(deviceSection(view))return;
  if(view==="operations"){
    const admin=$("role")?.dataset.role==="admin";
    c.append(unified.button("현황으로 돌아가기",()=>navigate("overview")));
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
      if($("role")?.dataset.role==="admin")c.append(associationPanel(submittedSearch,submittedFilters));
    }
    return;
  }
  if(view==="interest"){interestPanel(c);return;}
  if(view==="pinned"){pinnedDevicesPanel(c);return;}

  if(view==="admin"){
    if($("role")?.dataset.role!=="admin"){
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
  if(expired||busy&&!force||awaitBookmarkScope()||(view==="noc"&&nocDetailed&&refreshPaused))return;
  if(view==="observations"){
    if(desktopHost && force)window.awqmRefreshDevices?.();
    if($("obs-hub")?.isConnected && obsHubState.reload)return obsHubState.reload(true,!force);
    return renderObservationsHub($("content"));
  }
  if(view==="diagnostics"){
    if(desktopHost && force)await window.awqmRefreshDevices?.();
    return renderDiagnostics(diagScope,false,!force);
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
  if(board&&view==="noc"&&!nocDetailed&&!kioskActive&&(desktopHost||["admin","operator"].includes($("role")?.dataset.role)))
    params.set("noc_current","1");
  if(board&&operatorNotificationsReady())params.set("operator_notify","1");
  if(board&&(view==="overview"||(view==="noc"&&!nocDetailed&&!kioskActive)))params.set("rf_summary","omit");
  if(board&&view!=="overview"&&boardRfBand!=="5GHz")params.set("rf_band",boardRfBand);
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
    if(serial!==revision||expired||requestedDisplayEpoch!==displayEpoch)return;
    if(board&&data.observation_scope?.problem){
      overviewData=null;
      c.replaceChildren(el("p",scopeIssue(data.observation_scope.problem)+" · 조회 범위를 확인하세요.","obs-note"));
      updateScopeBar();return;
    }
    if(board){
      overviewData=data;overviewSource=source;overviewError="";
      if(!primaryScopeSelected())syncGlobalWlcOptions(data.controllers||[]);
      updateScopeBar();
    }else snapshot=data;
    if($("last-published"))$("last-published").textContent="화면 데이터 갱신 시각 "+kst(data.published_at)+" KST";
    const pubState=data.radio_observation?.publication;
    const unavailableDetail=pubState?.status==="storage_failed"?"저장 실패":"게시 지연";
    const unavailableReason=pubState?.reason && unified?.radioReasonLabel ? " ("+unified.radioReasonLabel(pubState.reason)+")" : "";
    // A stopped Desktop has no fresh publication by design. Keep a real
    // storage error or a stale running collector visible.
    const local=desktopHost&&board&&Date.now()/1000-operatorLocal?.seenAt<=10?operatorLocal?.header_control:null;
    const stopped=local&&!operatorLocal.testing&&["stopped","no_devices"].includes(local.state);
    const prior=data.last_saved_radio_at;
    const previous=Number.isFinite(prior)&&prior>0?" · 마지막 Radio 측정 "+kst(prior)+" KST":"";
    if(stopped&&pubState?.status!=="storage_failed"&&(data.paused||pubState?.reason==="paused"||previous)){
      notice(local.state==="no_devices"?"설정에서 장비를 등록하세요.":
        (local.caption||(local.tray_paused?"전체 수집 일시정지":"수집 시작 전"))+previous);
    }else if(local?.state==="running"&&pubState?.reason==="paused"&&pubState?.status!=="storage_failed"){
      notice("최근 관측 확인 불가 · 현재 실행의 Radio 측정값을 확인하지 못했습니다."+previous);
    }else notice(data.available?(data.paused?"수집 일시 중지 · 마지막 저장 관측":""):"최근 관측 확인 불가 · "+unavailableDetail+unavailableReason+" · 마지막 관측 시각을 확인하세요 (실제 장비 장애 판정 아님).");
    if(force&&view==="overview")operatorHourlyManual=true;
    if(board&&!force&&c.querySelector(".wlc-coverage,.operator-noc,.panel-heading"))updateBoard(c);
    else render();
    if(board){
      noteRenderedEvidence(data);
      if(noticeEpoch===operatorNotificationEpoch)checkOperatorNotifications(data,source);
    }
  }catch(error){
    if(serial!==revision||expired||requestedDisplayEpoch!==displayEpoch)return;
    overviewError=error.status===403?"권한 부족 · 장비 설정을 연 Windows 계정이나 서비스 로그인 권한을 확인하세요.":"관측 조회 실패 · 연결을 확인하고 새로 고치세요.";
    const retained=board&&browserTransportError(error)&&overviewSource===source&&
      overviewData?.available===true&&Number.isFinite(overviewData.published_at)&&overviewData;
    if(board)resetOperatorNotifications();
    if(retained){
      notice("직전 정상 데이터 유지 중 · 화면 데이터 갱신 시각 " + kst(retained.published_at)+" KST · 새 데이터가 아닙니다.");
      return;
    }
    notice(overviewError);
    overviewData=null;overviewSource=null;snapshot=null;
    if($("last-published"))$("last-published").textContent="화면 데이터 갱신 시각 미확인";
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
  window.awqmCloseIncidentApSummary?.();
  apDetailRead?.abort();apDetailRead=null;
  for(const host of $("detailBody").querySelectorAll("[data-private-clients]"))host.clearPrivate?.();
  clearTimeout(clientRefreshTimer);clientRefreshTimer=null;
  setExpanded(false);
  selected=null;incidentPanel=null;obsHubState.returnToAp=null;$("detail").hidden=true;$("detailBody").replaceChildren();
  syncPhysicalApSelection();
  cancelDrawerResize();
  if(apComparison.length===2&&!apComparisonCollapsed){apComparisonCollapsed=true;renderApComparison();}
}
function setLocation(v){
  if(unified){
    document.body.dataset.screen=v;
    if(v==="noc"&&kioskActive)document.body.dataset.kiosk="true";
    else delete document.body.dataset.kiosk;
    $("current-location").textContent=names[v];
  }
  for(const b of $("nav").querySelectorAll("button")){
    if(b.dataset.view===(isSettings(v)?"settings":["noc","operations","diagnostics"].includes(v)?"overview":v==="incidents"?"overview":v))b.setAttribute("aria-current","page");
    else b.removeAttribute("aria-current");
  }
  $("search").disabled=unified || v!=="overview";
  $("list-filter").hidden=$("search").disabled;
  if(unified){
    if($("global-search"))$("global-search").hidden=isSettings(v)||v==="operations";
    syncOperatorNotificationButton();
    if($("scope-note"))$("scope-note").textContent="";
    updateScopeBar();
    $("restore-target").hidden=!viewContext.get(v)?.target;
    settingsTab=normalizeSettingsTab(settingsTab)||"devices";
    const displayOptions=$("operator-display-settings");
    displayOptions.hidden=expired||v!=="settings"||settingsTab!=="display";
    displayOptions.open=!displayOptions.hidden;
    $("display-return").hidden=!displayReturnView;
    $("awqm-settings-version").hidden=!isSettings(v);
    syncSettingsTabs();
    syncKioskRotation();
    $("noc-mode").hidden=!boardView(v);
    $("noc-mode").textContent=v==="noc"?(kioskActive?"키오스크 나가기":"나가기"):"NOC 전체화면";
    const nocDetails=$("noc-detail-mode");
    nocDetails.hidden=v!=="noc"||kioskActive;
    nocDetails.setAttribute("aria-pressed",String(v==="noc"&&nocDetailed));
    nocDetails.textContent=nocDetailed?"간단 보기":"관제 상세";
    window.awqmDevicePanel?.(v,settingsTab);
    showOperatorDisplay();
    syncHeaderCollectionControl();
  }
}
function navigate(v,push=true,internal=false){
  if(expired||!Object.hasOwn(names,v))return;
  // Old links and NOC selections resolve to a tool in AP status. There is
  // no standalone incidents screen and the AP list stays mounted underneath.
  if(v==="incidents"){
    const from=view;
    if(from!=="noc"&&!listView(view))incidentIndexState.current.nocCohort=null;
    if(from!=="observations"||!$("ap-review-tools")){
      const controller=boardFilters.controller||"";
      clearObservationContext();
      Object.assign(obsHubState,{controller,tab:"ap",apSubView:"physical",reviewMode:"review"});
      if(from==="observations")renderObservationsHub($("content"));
      else navigate("observations",push,internal);
    }
    if(view==="observations"&&$("ap-review-tools")){
      clearDetail();
      renderApRecords();
      rememberRoute(true);
    }
    return;
  }
  if(v!=="overview")overviewReview=null;
  if(!internal&&v==="operations")return selectSettings("collection",push);
  if(!internal&&isSettings(v))return selectSettings(v==="admin"?"data":"devices",push);
  if(view===v)return;
  if(view==="overview"){overviewHistoryEpoch++;overviewRfDetail=null;}
  if(!confirmSettingsExit())return;
  if(kioskActive&&v!=="noc"){kioskActive=false;setKioskURL(false);}
  if(isSettings(v)&&!isSettings(view))displayReturnView=view;
  else if(!isSettings(v))displayReturnView=null;
  const sameBoard=boardView(v)&&boardView(view)&&overviewData;
  if(boardView(v)!==boardView(view)){resetOperatorNotifications();overviewSparklines.clear();}
  const afterExit=view==="noc"&&document.fullscreenElement
    ? document.exitFullscreen().catch(()=>{}) : null;
  const c=$("content");
  viewContext.set(view,{page,incidentPage,query:$("search").value,
    nocPage:view==="noc"?nocPage:null,nocScope:view==="noc"?nocScope:null,nocEvidenceMode:view==="noc"?nocEvidenceMode:false,
    scroll:window.scrollY,tableScroll:Array.from(c.querySelectorAll(".table-wrap"),n=>[n.scrollLeft,n.scrollTop]),
    target:incidentPanel?{kind:"incident",id:incidentPanel.id}:selected?.id&&["radio","rf-radio","client","ap","diagnostics"].includes(selected.kind)?{kind:selected.kind,id:selected.id}:selected?.id&&!selected.kind?{kind:"radio",id:selected.id}:null});
  if(v!=="observations")apLastViewed=null;
  if(!isSettings(v)&&(!isSettings(view)||v!=="observations")){apSelection.clear();apSelectionScope=null;}
  revision++;incidentVersion++;obsHubState.serial++;incidentsHubState.serial++;busy=false;clearDetail();resetApComparison();
  resetOperatorDisplay();
  if(view==="noc"||v==="noc")resetNocDisplay();
  refreshSearchClients=null;view=v;
  if(push)rememberRoute();
  const previous=viewContext.get(v);
  if(v==="noc"&&previous?.nocScope===JSON.stringify([sessionGeneration,boardFilters])){
    nocScope=previous.nocScope;nocPage=previous.nocPage||0;nocEvidenceMode=previous.nocEvidenceMode===true;
  }
  page=previous?.page||1;incidentPage=previous?.incidentPage||1;
  $("search").value=previous?.query||"";
  if(!deviceSection(v)&&!sameBoard)notice("");
  if(!sameBoard&&$("last-published"))$("last-published").textContent="";
  setLocation(v);
  snapshot=null;if(!sameBoard)overviewData=null;overviewError="";
  let action=render();
  if(boardView(v)&&(!sameBoard||v==="noc")){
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
      const restoreScroll=()=>{
        if(revision!==visit||view!==v)return;
        // Opening the inline investigation supersedes the saved list scroll
        // position even if the first AP response has not arrived yet.
        if(v==="observations"&&$("ap-review-tools")?.childElementCount)return;
        window.scrollTo(0,previous.scroll);
        // After a short scroll to a card on a scaled desktop, the restored
        // fullscreen action can land underneath the sticky application bar.
        if(v==="overview"&&previous.scroll>0){
          const button=$("noc-mode").getBoundingClientRect();
          const bar=document.querySelector(".topbar")?.getBoundingClientRect();
          if(bar&&button.bottom>0&&button.top<bar.bottom)window.scrollTo(0,0);
        }
      };
      restoreScroll();
      if(afterExit)requestAnimationFrame(restoreScroll);
    });
  }
}
if(unified)window.awqmNavigate=navigate;
if(desktopHost){
  window.awqmOpenDiagnostics=window.awqmOpenWlcDiagnostics=openDiagnostics;
  window.awqmRefreshOverview=()=>{if(boardView(view))return refresh(true);};
}
if(unified)window.awqmSyncRegisteredWlcs=slots=>syncGlobalWlcOptions(slots,{source:"devices"});
if(desktopHost)window.awqmDeviceScopeChanged=closed=>{
  delete retentionReceipts.radio;delete retentionReceipts.ap;renderRetentionReceipts();
  clearPrivateClients();
  if(expired)return;
  resetOperatorReturnScope();
  if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
  revision++;incidentVersion++;busy=false;
  resetOperatorDisplay();
  resetOperatorPins();
  clearOperatorActionUndo("wlc-maintenance");
  resetOperatorNotifications(true);
  overviewSparklines.clear();
  overviewData=null;overviewRfDetail=null;operatorLocal=null;operatorRetry=null;trendCache=null;boardTrendElement=null;overviewError="";snapshot=null;
  showOperatorCollection();
  viewContext.clear();clearDetail();$("restore-target").hidden=true;
  if(closed){invalidate();return;}
  browserLink.reset();showBrowserLink();
  window.AwqmResetOfflineCreate?.();
  window.AwqmV15Panels?.clearCollectionDraft?.();
  overviewWlcCatalog=[];deviceWlcCatalog=[];registeredWlcCatalog=[];
  $("global-wlc").replaceChildren(new Option("전체 WLC",""));
  clearObservationContext();resetRfViewState();diagScope="";diagCache=null;diagStatusFilter="all";analysisTarget=null;sessionGeneration++;apDetailDrafts.clear();interestSyncSeq++;interestTargets.clear();knownServerUnloaded=0;
  resetApComparison();boardFilters={};page=incidentPage=1;
  resetIncidentRFReview();
  submittedSearch="";submittedFilters={};refreshSearchClients=null;incidentCutoff=null;
  for(const key of ["search","global-query","global-wlc","global-band","global-radio-risk","global-radio-freshness","global-incident-status"])$(key).value="";
  if($("global-search-advanced"))$("global-search-advanced").open=false;
  updateScopeBar();
  if(detailRoute){notice("장비·계정 범위가 변경되었습니다. 목록에서 다시 조회하세요.");return;}
  if(view==="results"||view==="interest"){navigate("overview");return;}
  if(view==="observations"){obsHubState.page=1;obsHubState.controller="";obsHubState.ssidKind="all";obsHubState.ssidValue="";obsHubState.wlcOptions=[];renderObservationsHub($("content"));return;}

  if(!deviceSection(view)){render();if(boardView(view))refresh(true);}
};
$("nav").addEventListener("click",e=>{
  const v=e.target.closest?.("button[data-view]")?.dataset.view || e.target.dataset.view;
  if(v==="diagnostics")openDiagnostics($("global-wlc").value);
  else if(v==="observations"&&unified){
    openDefaultApList();
  }else if(v)navigate(v);
});
window.addEventListener("pagehide",()=>{closeIncidentApSummary();clearPrivateClients();interestTargets.clear();window.AwqmV15Panels?.clearCollectionDraft?.();});
window.addEventListener("pageshow",event=>{if(event.persisted)location.reload();});
if($("role")?.dataset.role==="admin"){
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
  const scope=apListReadingScope();
  const origin=scope&&selected?.physical&&!$("detail").hidden&&selected.origin?.scope===scope?
    selected.origin:null;
  const row=scope&&selected?.physical&&markedApButton?.isConnected&&
    markedApButton.dataset.physicalAp===selected.id?markedApButton:null;
  if(origin||row)apLastViewed={id:selected.id,scope};
  clearDetail();
  if(origin&&!row){
    showApReturnNotice(origin);
    if(apReturnNotice)return;
  }
  if(origin&&row)lastFocus=row;
  if(lastFocus?.isConnected){
    lastFocus.focus({preventScroll:true});
    const top=Number(lastFocus.dataset.returnTop);
    if(lastFocus.dataset.resultRadio&&Number.isFinite(top)){
      restoreInvestigationAnchor({node:lastFocus,top});
      delete lastFocus.dataset.returnTop;
    }
  }
  else $("nav").querySelector('[aria-current="page"]')?.focus();
}
$("close").addEventListener("click",()=>{if(!dismissExpanded(false))closeAndFocus();});
const operatorTourSteps=[
  ["WLC 수집 상태","현황에서 최근 자료를 확인한 WLC 수를 확인하세요.",
    ".wlc-coverage",'#nav [data-view="overview"]'],
  ["확인 필요 AP","AP를 선택하면 확인 사유와 장애 이력을 볼 수 있습니다.",
    "[data-focus-key=overview-quality], #content [data-physical-ap]",'#nav [data-view="observations"]'],
  ["3줄 요약 복사","상세 화면의 ‘요약 복사’로 관측 요약만 공유할 수 있어요. 원문은 포함되지 않아요.",
    "#detailBody .operator-share-copy",'#nav [data-view="observations"]'],
  ["장비 등록","설정 → 장비 및 계정에서 장비를 등록하세요. 현황 → WLC 수집 상태에서 수집 내역을 확인할 수 있습니다.",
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
  if(operatorDailyReportCurrent?.())document.body.dataset.dailyReportPrint="true";
  else delete document.body.dataset.dailyReportPrint;
  $("operator-print-title").textContent=expired?"AWQM · 로그인 필요":("AWQM · "+$("heading").textContent);
  $("operator-print-time").textContent="출력 시각 "+kst(Date.now()/1000)+" KST";
});
window.addEventListener("afterprint",()=>{delete document.body.dataset.dailyReportPrint;});
function openOperatorShortcutHelp(){
  if(expired||detailRoute||document.body.dataset.sessionPending||document.querySelector("dialog[open]"))return;
  // Native close() clears open synchronously but delivers close later.
  // A rapid reopen must not leave a stale hidden node with the same ID.
  document.querySelectorAll("dialog#operator-shortcut-help:not([open])").forEach(node=>node.remove());
  const returnFocus=document.activeElement, dialog=el("dialog",null,"operator-shortcut-help");
  const title=el("h2","키보드 단축키"), keys=el("dl");
  dialog.id="operator-shortcut-help";title.id="operator-shortcut-title";
  dialog.setAttribute("aria-labelledby",title.id);
  for(const [key,text] of [
    ["/","검색창으로 이동"],["A","현재 WLC·AP·Radio 목록의 이상 항목 필터 전환"],
    ["D","라이트·다크 전환"],["?","이 도움말"],["Esc","열린 도움말·상세 패널 닫기"]
  ])keys.append(el("dt",key),el("dd",text));
  const close=el("button","닫기");close.type="button";close.onclick=()=>dialog.close();
  dialog.append(title,keys,el("p","입력 중에는 문자 단축키가 동작하지 않습니다. 환경 설정의 화면 표시 옵션에서 끌 수 있습니다."),close);
  dialog.addEventListener("close",()=>{
    const focused=document.activeElement;
    const needsFallback=!focused||focused===document.body||focused===document.documentElement||dialog.contains(focused);
    dialog.remove();
    // Native dialog.close() normally restores focus before its queued close
    // event. Respect a new control selected during that interval.
    if(needsFallback&&!expired&&!document.querySelector("dialog[open]")&&visibleOperatorControl(returnFocus))
      returnFocus.focus({preventScroll:true});
  },{once:true});
  document.body.append(dialog);dialog.showModal();
}
const operatorKeysEditable="input,textarea,select,[role=textbox],[contenteditable]:not([contenteditable=false])";
function operatorKeyEditing(event){
  const editing=target=>target?.isContentEditable||target?.closest?.(operatorKeysEditable);
  return editing(event.target)||editing(document.activeElement);
}
function visibleOperatorControl(node){
  return Boolean(node?.isConnected&&!node.closest("[hidden],[inert]")&&!node.matches(":disabled")
    &&node.getAttribute("aria-disabled")!=="true"&&node.getClientRects().length&&getComputedStyle(node).visibility==="visible");
}
function runOperatorShortcut(event){
  if(expired||detailRoute||document.hidden||document.body.dataset.sessionPending||uiViewPrefs.shortcuts===false
     ||event.defaultPrevented||event.isComposing||event.repeat||event.ctrlKey||event.metaKey||event.altKey
     ||(event.shiftKey&&event.key!=="?")||operatorKeyEditing(event)
     ||document.querySelector("dialog[open]")||!$("detail").hidden)return;
  const key=event.key?.toLowerCase();
  let node=null;
  if(key==="/"){
    const local=view==="observations"?$("obs-hub-query"):null;
    node=visibleOperatorControl(local)?local:$("global-query");
  }else if(key==="a"&&view==="observations"){
    const attention=$("content").querySelector('[data-radio-quick="attention"]');
    node=$("obs-wlc-exceptions")||(attention?.getAttribute("aria-pressed")==="true"
      ?$("content").querySelector('[data-radio-quick=""]'):attention);
  }
  else if(key==="d")node=$("theme-toggle");
  else if(key==="?"){
    event.preventDefault();openOperatorShortcutHelp();return;
  }
  if(!visibleOperatorControl(node))return;
  event.preventDefault();
  if(key==="/")node.focus();
  else if(key==="d")node.click();
  else node.click();
}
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
  window.awqmSwitchQualityTab=(targetTab)=>{
    if(view==="observations"){
      const curKey=observationKey();
      const qEl=$("obs-hub-query");
      if(qEl)obsHubState.tabQueries[curKey]=qEl.value.trim();
    }
    obsHubState.tab=targetTab;
    obsHubState.apSubView="physical";
    const nextKey=observationKey();
    obsHubState.q=obsHubState.tabQueries[nextKey]||"";
    obsHubState.page=1;
    clearDetail();
    if(view==="observations")renderObservationsHub($("content"));else navigate("observations");
  };
  $("global-wlc").addEventListener("change",()=>{
    if(expired)return;
    const controller=$("global-wlc").value;
    if(view==="observations"){
      const keepRecords=listView(view);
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
      if(keepRecords)renderApRecords();
      syncPrivateWlcBookmark(controller);
      return;
    }
    applyScope({controller});
    syncPrivateWlcBookmark(controller);
  });
  if($("global-cluster-scope")){
    $("global-cluster-scope").addEventListener("focus",loadGlobalClusterScope);
    $("global-cluster-scope").addEventListener("change",event=>{
      if(expired)return;
      autoScopeGeneration=sessionGeneration;
      changePrimaryScope(event.target.value);
      applyScope({controller:""});
    });
  }
  if($("clear-global-wlc"))$("clear-global-wlc").addEventListener("click",()=>{
    if(expired)return;
    autoScopeGeneration=sessionGeneration;
    autoScopeGeneration=sessionGeneration;
    if(!boardFilters.controller&&primaryScopeSelected())changePrimaryScope("all");
    $("global-wlc").value="";
    $("global-wlc").dispatchEvent(new Event("change"));
  });
  $("restore-target").addEventListener("click",()=>{
    const previous=viewContext.get(view)?.target;
    if(previous)({radio:openRadio,"rf-radio":id=>{const [g,t]=id.split("/");if(g&&t)openRfRadioDetail(g,t);},client:openClient,incident:openIncident,ap:openApDetail,diagnostics:id=>openDiagnostics(id==="all"?"":id)})[previous.kind]?.(previous.id);
  });
  document.querySelector(".skip-link").addEventListener("click",e=>{e.preventDefault();$("workspace").focus();});
  document.addEventListener("focusin",e=>{if($("detail").hidden)lastFocus=e.target;});
  const menuToggle=$("settings-menu-toggle");
  menuToggle.onclick=()=>{
    const open=menuToggle.getAttribute("aria-expanded")!=="true";
    menuToggle.setAttribute("aria-expanded",String(open));
    if(open)$("settings-tab-"+settingsTab).focus({preventScroll:true});
  };
  $("settings-menu").addEventListener("keydown",e=>{
    if(e.key==="Escape"&&menuToggle.getAttribute("aria-expanded")==="true"){
      menuToggle.setAttribute("aria-expanded","false");menuToggle.focus();
    }
  });
  $("settings-tabs").addEventListener("click",e=>{
    const target=e.target.closest("[data-settings-tab]");
    if(!target)return;
    selectSettings(target.dataset.settingsTab);
    if(menuToggle.offsetWidth&&settingsTab===target.dataset.settingsTab){
      menuToggle.setAttribute("aria-expanded","false");menuToggle.focus({preventScroll:true});
    }
  });
  bindTablistKeys($("settings-tabs"));
  $("expand-detail").onclick=()=>{
    if(!dismissExpanded(true))setExpanded(true);
  };
  $("kiosk-slide-next").onclick=()=>{
    if(expired||view!=="noc"||!kioskActive||document.hidden||document.body.dataset.sessionPending)return;
    stepKioskSlide();
  };
  $("noc-detail-mode").onclick=toggleNocDetail;
  $("noc-mode").onclick=()=>{
    if(view==="noc")return leaveNoc();
    navigate("noc");
    const target=document.querySelector(".workspace-body");
    target.requestFullscreen?.().then(()=>{
      // Escape can navigate back while the browser is still entering fullscreen.
      if ((expired || view!=="noc") && document.fullscreenElement===target) return document.exitFullscreen();
    }).catch(()=>{if(view==="noc")notice("전체 화면 권한이 없어 창 안에서 NOC 모드를 사용합니다.");});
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
    if(e.key!=="Escape"){runOperatorShortcut(e);return;}
    if(e.isComposing||operatorKeyEditing(e))return;
    if(!$("detail").hidden){e.preventDefault();if(!dismissExpanded(false))closeAndFocus();}
    else if(view==="noc")leaveNoc();
  });
  window.addEventListener("popstate",e=>{
    if(expired||detailRoute)return;
    const own=readCurrentBookmark();
    if(invalidPrivateBookmark(own)){
      pendingPrivateBookmark=null;
      bookmarkFailure="저장된 조회 범위를 복원할 수 없습니다. 개인 북마크 형식을 확인하세요.";
      clearDetail();
      if(view!=="overview")navigate("overview",false);
      else awaitBookmarkScope();
      return;
    }
    const knownRoute=Object.hasOwn(names,e.state?.awqm);
    if(!own&&!knownRoute)return;
    if(knownRoute&&privateBookmarkAvailable()){
      const ticket={url:location.href};
      handledOperatorHistory=ticket;
      // Hashchange is queued separately from popstate. A zero-delay timer
      // can trigger a reload before the matching event on a busy dashboard.
      setTimeout(()=>{if(handledOperatorHistory===ticket)handledOperatorHistory=null;},1000);
    }
    restoring=true;
    if(!Object.hasOwn(names,e.state?.awqm)){
      try{
        if(own.wlc||own.area||own.primary)pendingPrivateBookmark=own;
        applySafeBookmark(own.screen);
        if(view!==own.screen.view)navigate(own.screen.view,false);
        if(own.wlc||own.area||own.primary)void restorePrivateWlcBookmark(own);
        else{syncControllerScope("");render();}
      }finally{restoring=false;}
      return;
    }
    try{
      const routeView=listView(view)?"incidents":view;
      const pending=analysisReturn;
      analysisReturn=null;
      if($("detail").classList.contains("expanded")&&!e.state.analysis){
        setExpanded(false);
        if(pending?.toDrawer&&pending.view===view)$("expand-detail").focus({preventScroll:true});
        else closeAndFocus();
        if(routeView===e.state.awqm)return;
      }
      if(e.state.analysis&&routeView===e.state.awqm){
        const target=analysisTarget;
        if(target?.id&&target.view===view&&target.generation===sessionGeneration&&target.scope===(boardFilters.controller||"")){
          const reopen={incident:openIncident,radio:openRadio,"rf-radio":id=>{const [g,t]=id.split("/");if(g&&t)openRfRadioDetail(g,t);},ap:openApDetail,client:openClient}[target.kind];
          if(reopen)reopen(target.id);
          if(!$("detail").hidden)setExpanded(true);
          return;
        }
      }
      if(privateBookmarkAvailable()){
        if(own&&(own.wlc||own.area||own.primary)&&own.screen.view===e.state.awqm){
          pendingPrivateBookmark=own;
          applySafeBookmark(own.screen);
          if(view!==own.screen.view)navigate(own.screen.view,false);
          void restorePrivateWlcBookmark(own);
          return;
        }
        privateBookmarkEpoch++;areaBookmarkEpoch++;privatePrimaryBookmark=privateWlcBookmark=privateAreaBookmark=null;pendingPrivateBookmark=null;
        const saved=own?.screen||unified.operatorReadShare(location.hash.slice(1));
        if(saved?.view===e.state.awqm){
          applySafeBookmark(saved);
          // A public share has no private bookmark. Its full filters already
          // won admission above, so do not overwrite them with the tab-only state.
          if(view!==saved.view)navigate(saved.view,false);
          else if(["observations","incidents"].includes(view)){clearDetail();render();}
          return;
        }
      }
      const internal=unified.operatorRoute(e.state.awqm,e.state.tab);
      if(internal.tab&&!own&&!isSettings(internal.view)){
        applySafeBookmark(internal);
        if(view===internal.view){clearDetail();render();return;}
      }
      if(e.state.awqm==="operations"&&!e.state.tab&&!desktopHost)navigate("operations",false,true);
      else if(isSettings(e.state.awqm))selectSettings(e.state.tab,false);
      else navigate(e.state.awqm,false);
    }finally{restoring=false;}
  });
  new MutationObserver(()=>{
    $("expand-detail").hidden=Boolean(detailRoute)||selected?.kind==="wlc";
    if(!$("detail").hidden&&!detailRoute)$("close").focus({preventScroll:true});
  })
    .observe($("detail"),{attributes:true,attributeFilter:["hidden"]});
  document.addEventListener("fullscreenchange",()=>{
    if(view!=="noc"||expired)return;
    // Back may restore a new NOC visit before the previous fullscreen exit
    // is delivered. Only close a visit that actually entered fullscreen.
    if(document.fullscreenElement){nocFullscreen=true;render();}
    else if(nocFullscreen)leaveNoc();
  });
}
async function showDetailPage(kind,id,extra){
  view="detail";
  document.body.classList.add("detail-page");
  const title={radio:"Radio 관측 상세","rf-radio":"클러스터 RF Radio 상세",client:"단말 관측 상세",incident:"위험 이력 상세"}[kind];
  $("heading").textContent=title;
  dom.setTabTitle(title+" · AWQM");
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
window.addEventListener("hashchange",event=>{
  const handled=handledOperatorHistory;
  handledOperatorHistory=null;
  if(handled?.url===event.newURL&&!detailRoute&&!expired){
    const from=new URL(event.oldURL), to=new URL(event.newURL);
    if(from.origin===to.origin&&from.pathname===to.pathname&&from.search===to.search){
      if(desktopHost){
        const source=desktopBookmarkEnvelope(from.hash.slice(1)), target=desktopBookmarkEnvelope(to.hash.slice(1));
        if(source&&target&&source.get("settings")===target.get("settings"))return;
      }else if(to.protocol==="https:"&&to.pathname==="/"){
        const known=hash=>!hash||Boolean(unified.operatorReadShare(hash.slice(1))||
          unified.operatorReadPrivateBookmark(hash.slice(1)));
        if(known(from.hash)&&known(to.hash))return;
      }
    }
  }
  // New or changed link/session/details still go through normal navigation.
  location.reload();
});
function closeUpdates(){
  if(publicationTimer!==null){clearTimeout(publicationTimer);publicationTimer=null;}
  publicationPending=false;
  if(updateTimer!==null){clearTimeout(updateTimer);updateTimer=null;}
  if(updateSocket){const s=updateSocket;updateSocket=null;try{s.close();}catch(e){}}
}
function schedulePublicationRefresh(){
  publicationPending=true;
  if(expired||document.hidden||busy||publicationTimer!==null)return;
  // A committed Radio revision is already deduplicated. Queue one task
  // without adding a second delay before fetching the published data.
  const delay=view==="observations"&&observationKey()==="radios"?0:120;
  publicationTimer=setTimeout(()=>{
    publicationTimer=null;
    if(busy)return;
    publicationPending=false;
    automaticRefresh(true);
  },delay);
}
function operatorDisplaySupported(){
  return Boolean(unified&&!expired&&!detailRoute&&(boardView(view)||
    (view==="observations"&&["ap","wlc"].includes(obsHubState.tab))));
}
function showOperatorDisplay(){
  const warning=$("operator-display-stale");
  const supported=operatorDisplaySupported();
  const age=supported?unified.operatorDisplayFreshness(renderedEvidenceAt,renderedCadence):{stale:false};
  warning.hidden=!age.stale;
  const text=age.stale?"자동 갱신 지연 · 마지막 유효 관측 "+kst(renderedEvidenceAt)+" KST ("+age.minutes+"분 전)":"";
  if($("operator-display-age").textContent!==text)$("operator-display-age").textContent=text;
  if(view==="overview"&&overviewData?.operator_quiet){
    const quiet=$("content").querySelector(".operator-quiet-summary");
    if(quiet)quiet.hidden=age.stale||!unified.operatorQuietSummary(overviewData,Object.values(boardFilters).some(Boolean));
  }
}
function resetOperatorDisplay(){
  displayEpoch++;
  renderedEvidenceAt=renderedCadence=null;
  renderedRfGroup="";
  showOperatorDisplay();
}
function noteRenderedEvidence(data){
  if(!operatorDisplaySupported()||data?.available!==true||data.paused===true||!Number.isFinite(data.published_at))return;
  const now=Date.now()/1000;
  const sane=at=>Number.isFinite(at)&&at>0&&at<=now;
  if(!sane(data.published_at))return;
  const controllers=data.radio_observation?.controllers?.items||
    (data.rows||[]).map(row=>row.radio_observation).filter(Boolean);
  const epochs=controllers.map(row=>row.last_radio_success_at).filter(sane);
  if(!epochs.length)for(const row of data.rows||[]){
    const at=row.observed_at;
    if((row.display_fresh===true||row.observation_status==="observed"||row.freshness==="observed")&&sane(at))
      epochs.push(at);
  }
  // A newly published envelope without a measurement isn't fresh evidence.
  if(!epochs.length)return;
  const evidenceAt=Math.min(data.published_at,Math.max(...epochs));
  // A new envelope, a retry or a cadence change cannot renew stale evidence.
  if(renderedEvidenceAt!==null&&evidenceAt<=renderedEvidenceAt)return;
  renderedEvidenceAt=evidenceAt;
  const periods=controllers.filter(row=>sane(row.last_radio_success_at))
    .map(row=>row.scheduled_radio_interval).filter(i=>Number.isFinite(i)&&i>0&&i<=3600);
  renderedCadence=periods.length?Math.max(...periods):
    desktopHost&&Number.isFinite(operatorLocal?.interval)?operatorLocal.interval:null;
  showOperatorDisplay();
}
$("operator-stale-refresh").addEventListener("click",async event=>{
  const button=event.currentTarget;
  if(!operatorDisplaySupported()||button.disabled||document.body.dataset.sessionPending)return;
  button.disabled=true;
  try{
    // Read the published scope only. Do not force a device poll or recreate open drawers.
    await refresh();
  }finally{
    button.disabled=false;
    showOperatorDisplay();
  }
});
function diagnosticsInteracting(out){
  const active=document.activeElement;
  return Boolean(out&&(out.querySelector("details[open]")||
    (out.contains(active)&&["INPUT","TEXTAREA","SELECT"].includes(active?.tagName))));
}
function automaticRefresh(committedPublication=false){
  if(expired||document.hidden||document.body?.dataset?.offlineAnalysis||(!committedPublication&&Date.now()-lastAutomatic<4000))return;
  lastAutomatic=Date.now();
  if(selected?.kind==="client")openClient(selected.id);
  if(detailRoute){
    if(detailRoute[1]==="client")return;
    request("/api/publication").then(state=>{
      if(!expired)notice(state.available?"저장된 상세 정보 · 조회 시점 기준":"현재 수집 상태 확인 불가 · 저장된 상세 정보");
    }).catch(()=>{if(!expired)notice("현재 수집 상태 확인 불가");});
  }else if(view==="results"){if(refreshSearchClients)refreshSearchClients();}
  else if(view==="observations"){
    if(listView(view)){
    const editing=$("incidents-hub")?.contains(document.activeElement)&&["INPUT","TEXTAREA","SELECT"].includes(document.activeElement?.tagName);
    const working=$("incident-index")?.querySelector("details[open],form textarea")||
      [...($("incidents-hub")?.querySelectorAll("textarea")||[])].some(field=>field.value.trim());
    if($("detail").hidden&&!["manual","availability"].includes(incidentsHubState.tab)&&!editing&&!working){
        const index=$("incident-index");
        if(!index?.contains(document.activeElement))incidentsHubState.caseReload?.({background:true});
        incidentsHubState.reload?.();
      }
    }
    if($("obs-hub")?.querySelector('.obs-hub-body[aria-busy="true"]')){
      // The in-flight response can predate this publication. Its finally drains the flag.
      if(committedPublication)publicationPending=true;
      return;
    }
    refresh();
  }else if(view==="diagnostics"){
    if($("detail").hidden&&!diagnosticsInteracting($("content")))refresh();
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
  dom.setTabTitle(state.title);
  const path={good:"/tab-good.svg",warn:"/tab-warn.svg",bad:"/tab-bad.svg"}[state.tone]||"/app.ico";
  if(icon.getAttribute("href")!==path)icon.setAttribute("href",path);
}
function showRestartHistory(data){
  const panel=$("operator-restart-gap");
  if(!panel)return;
  const status=$("operator-restart-status"), records=$("operator-restart-records");
  const health=data?.collector_health, gap=health?.restart_gap;
  const host=desktopHost?"desktop":"service";
  const storage=desktopHost?health?.history_storage:null;
  const conflict=storage?.failure?.reason==="storage_recovery_conflict";
  const stamp=at=>unified.operatorAbsoluteKst(at);
  const valid=gap?.source===host&&stamp(gap.last_at)&&stamp(gap.resumed_at)&&
    gap.seconds===gap.resumed_at-gap.last_at&&gap.seconds>=120;
  // Whole-collector evidence cannot follow a device, filter or session switch.
  if(data?.source!==host||(!valid&&!conflict)||primaryScopeSelected()||
      boardFilters.controller||boardFilters.band||boardFilters.q||boardFilters.freshness||boardFilters.risk_status){
    if(!panel.hidden){
      panel.hidden=true;panel.open=false;
      status.textContent="";records.replaceChildren();delete panel.dataset.restart;
    }
    return;
  }
  const publication=data.radio_observation?.publication;
  const pending=publication?.reason==="pending_writes";
  const failed=storage?.suspended||publication?.status==="storage_failed"||
    data.controllers?.some(row=>row.radio_db_status==="commit_failed");
  const first=valid&&stamp(gap.first_at)&&gap.first_at>=gap.resumed_at&&
    gap.first_at>(gap.replayed_last_at??gap.last_at)?gap.first_at:null;
  const current=conflict?"저장 중단":pending?"저장 대기 중":failed?"저장 중단":
    data.paused?"수집 일시 중지":first?"새 기록 저장 확인":"새 기록 확인 중";
  const message=current+(conflict?" · 이전 기록 복구 미확인":" · 이전 기록 일부 미확인");
  if(status.textContent!==message)status.textContent=message;
  const key=conflict?"conflict":JSON.stringify(gap);
  if(panel.dataset.restart!==key){
    const item=(label,at)=>{
      const line=el("li"), date=stamp(at);
      const value=el(date?"time":"span",date||"미확인");
      if(date)value.dateTime=new Date(at*1000).toISOString();
      line.append(el("span",label+" "),value);
      return line;
    };
    const lines=conflict?[el("li","저장 대기 자료를 다시 처리하지 못했습니다. 기존 기록을 보존하고 이력 저장 상태를 확인하세요.")]:[
      item("재시작 전 마지막으로 저장한 측정",gap.last_at),
      item("수집 재시작",gap.resumed_at),
      item("새로 저장된 첫 측정",first),
      Number.isSafeInteger(gap.replayed)&&gap.replayed>0&&stamp(gap.replayed_last_at)
        ?item("대기 자료 "+gap.replayed.toLocaleString("ko-KR")+"건 재처리 확인 · 마지막 측정",gap.replayed_last_at)
        :item("이전 기록 복구",null)
    ];
    records.replaceChildren(...lines);
    panel.dataset.restart=key;
  }
  panel.hidden=false;
}
function showCollectorHealth(){
  const panel=$("operator-collector-health");
  if(!panel)return;
  const data=!expired&&view==="overview"?overviewData:null;
  showRestartHistory(data);
  const value=desktopHost?data?.collector_health:null;
  panel.hidden=!value;
  if (desktopHost) window.awqmRenderStorageWarning?.(value?.history_storage);
  if(!value)return;
  const mib=bytes=>Number.isFinite(bytes)&&bytes>=0?
    (bytes/1048576).toLocaleString("ko-KR",{maximumFractionDigits:1})+" MiB":"미확인";
  const history=Array.isArray(value.gap_history)?value.gap_history.filter(row=>
    Number.isFinite(row?.at)&&Number.isFinite(row?.seconds)&&row.seconds>=60).slice(-24):[];
  const summary=(value.rss_warning===true?"메모리 사용 높음 · 작업이 없을 때 재시작 권장":"수집기 상세 정보")+
    (history.length?" · 최근 수집 공백 "+history.length+"건":"");
  panel.classList.toggle("operator-collection-alert",value.rss_warning===true||history.length>0);
  let usage=$("operator-collector-usage");
  if(!usage){
    usage=el("p");
    usage.id="operator-collector-usage";
    $("operator-collector-summary").after(usage);
  }
  const resourceText="저장 데이터 "+mib(value.database_bytes)+" · 메모리 "+mib(value.rss_bytes);
  if(usage.textContent!==resourceText)usage.textContent=resourceText;
  if($("operator-collector-summary").textContent!==summary)$("operator-collector-summary").textContent=summary;
  const rows=$("operator-collector-gaps");
  const key=JSON.stringify(history);
  if(rows.dataset.last===key)return;
  rows.dataset.last=key;
  rows.replaceChildren(...(history.length?history.slice().reverse().map(row=>el("li",
    kst(row.at)+" KST · 추정 공백 "+row.seconds.toLocaleString("ko-KR")+"초"))
    :[el("li","기록된 공백 없음")]));
}
function syncHeaderCollectionControl(){
  const host=$("operator-collection-control");
  if(!host||!window.AwqmV15Panels?.renderHeaderCollectionControl)return;
  window.AwqmV15Panels.renderHeaderCollectionControl(host,{
    view,
    kioskActive,
    expired,
    isAdmin:$("role")?.dataset.role==="admin",
    headerControl:operatorLocal?.header_control||null,
    allowStopAll:view==="overview"&&!collectionScope(),
    inSettings:isSettings(view),
    onOpenOverview:()=>navigate("overview"),
    onOpenDevices:()=>selectSettings("devices"),
    onOpenCollection:()=>openSettingsShortcut("collection","settings-device-collection-advanced"),
    onOpenServiceCollection:()=>navigate("operations",true,true),
    onNotify:msg=>notice(msg),
  });
}
function showOperatorCollection(){
  showCollectorHealth();
  positionOverviewPriority();
  syncHeaderCollectionControl();
  const badge=$("operator-collection-status"), banner=$("operator-collection-alert");
  if(!badge||!banner||!unified)return;
  const status=expired?{caption:"수집 상태 미확인",tone:"",issues:[]}
    : desktopHost&&(pendingPrivateBookmark||bookmarkFailure)?
      {caption:bookmarkFailure?"조회 범위 확인 필요":"조회 범위 확인 중",tone:"",issues:[]}
    : unified.operatorCollectionStatus(overviewData,operatorLocal,desktopHost);
  showOperatorTab(status);
  const content=$("content");
  const refreshing=!expired&&(
    view==="observations"&&!!content?.querySelector("[data-operator-refreshing]")||
    boardView(view)&&content?.hasAttribute("data-operator-refreshing"));
  const disconnected=!expired&&["checking","disconnected"].includes(browserLink.status());
  const caption=disconnected?"수집기 연결 확인 중":refreshing&&!["warn","bad"].includes(status.tone)?
    status.caption+" · 화면 갱신 중…":status.caption;
  const tone=disconnected?"warn":status.tone;
  if(badge.textContent!==caption)badge.textContent=caption;
  const next=!disconnected&&Number.isFinite(status.next)?"다음 수집 "+status.next+"초 후":"";
  if(badge.title!==next)badge.title=next;
  if(badge.dataset.tone!==tone)badge.dataset.tone=tone;
  showBrowserLink();
  const key=JSON.stringify([status.issues,status.sharedTransport===true,operatorRetry?.id||"",isSettings(view)]);
  if(key===operatorAlertKey)return;
  operatorAlertKey=key;
  banner.hidden=!status.issues.length&&!status.sharedTransport;
  banner.replaceChildren();
  if(banner.hidden)return;
  if(status.sharedTransport){
    banner.append(el("strong","모니터링 PC 네트워크 확인 필요"),
      el("p","모든 수집 중 WLC에서 비슷한 시각에 연결 오류가 발생했습니다. PC 연결과 공통 경로를 먼저 확인하세요. 장비별 장애 확정이 아닙니다."));
    return;
  }
  const summary=el("strong","수집 연결 확인 필요 · 실제 WLC 장애 판정 아님");
  banner.append(summary);
  const list=el("ul");
  for(const issue of status.issues.slice(0,4)){
    const li=el("li",issue.id+" · "+(issue.reconnecting?"기존 재연결 진행 중":"수집 연결 끊김")+
      " · 마지막 성공 "+unified.time(issue.last));
    if(isSettings(view)){
      li.append(" ",unified.button("현황 보기",()=>openControllerOverview(issue.id)));
    }else if(issue.canRetry && window.awqmDiagnosticsHelpers?.retryCollection){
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
if(desktopHost){
  window.awqmOperatorLocalCollection=value=>{
    const activeSet=v=>(v?.header_control?.controllers||[]).filter(row=>row.running&&!row.paused).map(row=>row.id).sort().join(",");
    if(operatorLocal&&(activeSet(value)!==activeSet(operatorLocal)||!value||value.handoff))clearPrivateClients();
    if(value?.handoff&&!operatorLocal?.handoff)window.AwqmV15Panels?.clearCollectionDraft?.();
    operatorLocal=value;showOperatorCollection();
  };
  // devices.js can finish its authenticated startup read before this module runs.
  operatorLocal=window.awqmTakeInitialLocalCollection?.()??null;
}

setInterval(()=>{
  if(!document.hidden){
    showOperatorDisplay();
    showOperatorCollection();
    for(const control of $("content").querySelectorAll("[data-rf-ack-until]"))
      if(Date.now()/1000>Number(control.dataset.rfAckUntil))control.expireRfAck?.();
    if(!expired){
      if(boardView(view))unified?.tickWlcCards($("content"));
      if(boardView(view)||view==="observations"){
        unified?.tickObservationTimes($("content"));
        for(const label of document.querySelectorAll("[data-planned-wlc-until]"))
          updatePlannedWlcLabel(label);
      }
    }
  }else showOperatorTab(null); // expire a stale display without keeping a hidden session active
},1000);
const themeOrder=["system","dark","light"],themeLabels={system:"시스템",dark:"다크",light:"라이트"};
let themeMode="dark";
let themeMedia=null;
try{themeMedia=window.matchMedia?.("(prefers-color-scheme: dark)")||null;}catch{}
const displayChanges=new Map();
let desktopThemeWrites=Promise.resolve();
const prefScope=desktopHost?"desktop":document.body.dataset.preferenceScope;
const themeKey="awqm-theme-v3-"+prefScope, menuKey="awqm-menu-v3-"+prefScope;
function readLocal(key){try{return localStorage.getItem(key);}catch{return null;}}
const viewPrefsKey=unified?.operatorViewPrefsKey(prefScope,desktopHost?"desktop":
  $("role")?.dataset.role);
function readViewPreferences(){
  if(!viewPrefsKey)return {};
  try{
    const serialized=readLocal(viewPrefsKey);
    if(serialized&&serialized.length<=4096)return unified.operatorViewPrefs(JSON.parse(serialized));
  }catch{}
  return {};
}
const apNoteKey=viewPrefsKey?.replace("awqm_ui_prefs_v1-","awqm_ap_notes_v1-");
const wlcNoteKey=viewPrefsKey?.replace("awqm_ui_prefs_v1-","awqm_wlc_notes_v1-");
const recentApKey=viewPrefsKey?.replace("awqm_ui_prefs_v1-","awqm_recent_aps_v1-");
let apNotes=readOperatorApNotes(), wlcNotes=readOperatorNotes(wlcNoteKey);
let recentApIds=readOperatorRecent(),recentApLabels=new Map(),recentApScope=null,recentApLookup=null;
let recentApChecked=null,recentApEpoch=0;
function readOperatorApNotes(){return readOperatorNotes(apNoteKey);}
function readOperatorNotes(key){
  if(!key)return {};
  try{
    const value=readLocal(key);
    if(value&&value.length<=12000)return unified.operatorApNotes(JSON.parse(value));
  }catch{}
  return {};
}
function withOperatorNoteLock(key, task){
  return navigator.locks?.request?navigator.locks.request(key,task):Promise.resolve().then(task);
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
  if(expired)apNotes=wlcNotes={};
}
function operatorApContextUsable(){
  return Boolean(viewPrefsKey&&!expired&&!detailRoute&&!document.body.dataset.sessionPending);
}
function operatorNoteValue(store,id,legacy){
  if(unified.operatorApToken(id)&&Object.hasOwn(store,id))return store[id];
  return unified.operatorApToken(legacy)&&Object.hasOwn(store,legacy)?store[legacy]:"";
}
function operatorApNoteBadge(id,legacy){return operatorNoteBadge(id,"ap",legacy);}
function operatorNoteBadge(id,kind,legacy){
  if(!operatorApContextUsable()||!(unified.operatorApToken(id)||unified.operatorApToken(legacy)))return null;
  const icon=el("span","📝","operator-ap-note-icon");
  icon.dataset.operatorApNote=unified.operatorApToken(id)?id:"";icon.dataset.noteKind=kind;
  if(unified.operatorApToken(legacy))icon.dataset.legacyNote=legacy;
  applyOperatorApNoteBadge(icon);
  return icon;
}
function applyOperatorApNoteBadge(icon){
  const store=icon.dataset.noteKind==="wlc"?wlcNotes:apNotes;
  const note=operatorNoteValue(store,icon.dataset.operatorApNote,icon.dataset.legacyNote);
  icon.hidden=!note;
  icon.title=note||"";
  if(note){icon.setAttribute("aria-label","현장 메모: "+note);icon.setAttribute("role","img");}
  else{icon.removeAttribute("aria-label");icon.removeAttribute("role");}
}
function operatorApNoteEditor(id,legacy,isCurrent,apToken){return operatorDeviceNoteEditor(id,isCurrent,"ap",legacy,apToken);}
function operatorWlcNoteEditor(id,isCurrent){return operatorDeviceNoteEditor(id,isCurrent,"wlc");}
function operatorDeviceNoteEditor(id,isCurrent,kind,legacy,apToken){
  if(!operatorApContextUsable())return null;
  id=unified.operatorApToken(id)?id:null;
  legacy=unified.operatorApToken(legacy)&&legacy!==id?legacy:null;
  const target=id||legacy;
  if(!target)return null;
  const wlc=kind==="wlc", key=wlc?wlcNoteKey:apNoteKey;
  const form=el("form",null,"operator-ap-note-editor"), label=el("label",wlc?"WLC 현장 메모 ":"현장 메모 "),
    input=el("input"), clear=el("button","메모 지우기"), status=el("small","이 브라우저에만 저장됩니다. 비밀번호나 개인정보는 적지 마세요.");
  if(wlc)form.id="operator-wlc-note-editor";
  clear.type="button";input.type="text";input.maxLength=120;input.autocomplete="off";
  const readMemo=()=>operatorNoteValue(readOperatorNotes(key),id,legacy);
  const draft=apToken?bindApDetailDraft(input,apToken,"note",isCurrent,status):null;
  if(draft)draft.fill(readMemo());else input.value=readMemo();
  status.setAttribute("role","status");
  label.append(input);form.append(label);
  if(wlc||draft){
    const save=el("button","메모 저장");save.type="submit";form.append(save);
  }
  if(draft)form.append(draft.reset);
  form.append(clear,status);
  let editVersion=0, undoControl=null, undoTimer=null;
  function closeUndo(){
    clearTimeout(undoTimer);
    undoControl?.remove();undoControl=null;
  }
  input.addEventListener("input",()=>{editVersion++;closeUndo();});
  function showClearUndo(snapshot, version){
    const saved=Object.fromEntries([target,legacy].filter(key=>key&&Object.hasOwn(snapshot,key))
      .map(key=>[key,snapshot[key]]));
    if(!Object.keys(saved).length)return;
    const deadline=performance.now()+5000, generation=sessionGeneration;
    const control=el("button","실행 취소 (5초)");
    control.type="button";
    control.className="operator-note-undo";
    control.setAttribute("aria-label","메모 지우기 실행 취소");
    undoControl=control;
    status.after(control);
    undoTimer=setTimeout(()=>{if(undoControl===control)closeUndo();},5000);
    const current=()=>undoControl===control&&performance.now()<deadline&&
      operatorApContextUsable()&&isCurrent()&&form.isConnected&&
      sessionGeneration===generation&&version===editVersion;
    control.onclick=async()=>{
      if(control.disabled||!current()){closeUndo();return;}
      control.disabled=true;
      if(!await checkSession()||!current()){if(undoControl===control)closeUndo();return;}
      try{await withOperatorNoteLock(key,()=>{
        if(!current())return;
        const all=readOperatorNotes(key);
        if(Object.hasOwn(all,target)||(legacy&&Object.hasOwn(all,legacy))){
          status.textContent="다른 창에서 메모가 변경돼 되돌리지 않았어요.";
          closeUndo();return;
        }
        const restored=unified.operatorApNotes({...all,...saved});
        if(Object.keys(restored).length!==Object.keys(all).length+Object.keys(saved).length){
          status.textContent="메모 보관 한도에 도달해 되돌리지 않았어요.";
          closeUndo();return;
        }
        try{localStorage.setItem(key,JSON.stringify(restored));}
        catch{status.textContent="이 브라우저에서 메모를 되돌리지 못했어요.";closeUndo();return;}
        if(wlc)wlcNotes=restored;else apNotes=restored;
        if(draft)draft.saved(operatorNoteValue(restored,id,legacy));
        else input.value=operatorNoteValue(restored,id,legacy);
        status.textContent="지운 메모를 되돌렸어요.";
        editVersion++;
        closeUndo();input.focus({preventScroll:true});
        document.querySelectorAll("[data-operator-ap-note]").forEach(applyOperatorApNoteBadge);
      });}catch{if(current()){status.textContent="이 브라우저에서 메모를 되돌리지 못했어요.";closeUndo();}}
    };
  }
  const commit=async (value,explicit=false,offerUndo=false)=>{
    if(!operatorApContextUsable()||!isCurrent()||!form.isConnected)return;
    const snapshot=readOperatorNotes(key), initial=operatorNoteValue(snapshot,id,legacy);
    const note=unified.operatorApNote(value);
    const redirect=Boolean(explicit&&id&&legacy&&Object.hasOwn(snapshot,legacy));
    if(note===initial&&!redirect){if(draft)draft.saved(note);return;}
    const version=++editVersion;
    if(!await checkSession())return;
    if(!operatorApContextUsable()||!isCurrent()||!form.isConnected||version!==editVersion||
       unified.operatorApNote(input.value)!==note)return;
    try{await withOperatorNoteLock(key,()=>{
      if(!operatorApContextUsable()||!isCurrent()||!form.isConnected||version!==editVersion||
         unified.operatorApNote(input.value)!==note)return;
      const all=readOperatorNotes(key);
      // An edit from another tab during session validation must not be silently lost.
      if(all[target]!==snapshot[target]||(legacy&&all[legacy]!==snapshot[legacy])){
        status.textContent="다른 창에서 메모가 변경됐어요. 메모를 다시 열어 주세요.";return;
      }
      delete all[target];
      if(id&&legacy)delete all[legacy];
      const next=unified.operatorApNotes(note?{[target]:note,...all}:all);
      try{localStorage.setItem(key,JSON.stringify(next));}
      catch{status.textContent="이 브라우저에 메모를 저장하지 못했습니다.";return;}
      closeUndo();
      if(wlc)wlcNotes=next;else apNotes=next;
      if(draft)draft.saved(note);else input.value=note;
      status.textContent=note?"이 브라우저에 저장했어요.":"메모를 지웠어요.";
      if(offerUndo&&!note)showClearUndo(snapshot,version);
      document.querySelectorAll("[data-operator-ap-note]").forEach(applyOperatorApNoteBadge);
    });}catch{if(form.isConnected)status.textContent="이 브라우저에 메모를 저장하지 못했습니다.";}
  };
  form.onsubmit=event=>{event.preventDefault();void commit(input.value,true);};
  if(!wlc&&!draft)input.onblur=event=>{if(event.relatedTarget!==clear)void commit(input.value);};
  clear.onclick=()=>{input.value="";void commit("",true,true);};
  return form;
}
function recentApController(){
  return primaryScopeSelected()?null:(boardFilters.controller||"");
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
  if(!operatorApContextUsable())return;
  if(event.key===apNoteKey)apNotes=readOperatorApNotes();
  else if(event.key===wlcNoteKey)wlcNotes=readOperatorNotes(wlcNoteKey);
  else return;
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
function applyOperatorContrast(enabled){
  if(enabled===true)document.documentElement.dataset.contrast="high";
  else delete document.documentElement.dataset.contrast;
}
function applyRowDensity(value){
  document.documentElement.dataset.rowDensity=value==="roomy"?"roomy":"compact";
}
function applyFontScale(size){
  const scale=["sm","md","lg"].includes(size)?size:"md";
  document.documentElement.dataset.fontScale=scale;
  $("operator-font-scale").querySelectorAll("button").forEach(button=>{
    button.setAttribute("aria-pressed",String(button.dataset.scale===scale));
  });
  $("v15-display-font")?.querySelectorAll("[data-setting-value]").forEach(button=>{
    button.setAttribute("aria-pressed",String(button.dataset.settingValue===scale));
  });
}
for(const button of $("operator-font-scale").querySelectorAll("button")){
  button.onclick=()=>{if(!expired){applyFontScale(button.dataset.scale);saveViewPreference({font:button.dataset.scale});}};
}
function operatorNoticeKey(){
  if(desktopHost)return "awqm-rf-notice-v1-desktop";
  const role=$("role")?.dataset.role;
  if(!/^[a-f0-9]{64}$/.test(prefScope||"")||!["operator","admin"].includes(role))return null;
  return "awqm-rf-notice-v1-"+prefScope+"-"+role;
}
const operatorNoticeTracker=unified?.operatorNotificationTracker();
let operatorNotificationEpoch=0, activeOperatorNotice=null, requestingNoticePermission=false, mutedNoticeKey=null;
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
  button.hidden=!supported||isSettings(view);
  button.setAttribute("aria-pressed",String(active));
  button.textContent=active?"🔔":"🔕";
  const rf=$("settings-rf-notice");
  if(rf)rf.textContent=supported?
    "이 브라우저의 RF 위험 알림 "+(active?"켜짐":"꺼짐")+" · 현황 상단의 종 아이콘으로 변경합니다.":
    "이 브라우저에서는 RF 위험 알림을 사용할 수 없습니다.";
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
function clearOperatorActionUndo(kind){
  const pending=operatorActionUndo;
  if(!pending||(kind&&pending.kind!==kind))return;
  operatorActionUndo=null;clearTimeout(pending.timer);
  pending.box.remove();
}
function offerOperatorActionUndo(kind,message,aria,restore){
  clearOperatorActionUndo();
  if(expired||document.body.dataset.sessionPending)return;
  const deadline=performance.now()+5000, generation=sessionGeneration;
  const box=el("div",null,"notice operator-action-undo"), control=el("button","실행 취소 (5초)");
  box.id="operator-action-undo";box.setAttribute("role","status");
  control.type="button";control.setAttribute("aria-label",aria);
  box.append(el("span",message+" "),control);
  $("notice").after(box);
  const entry={kind,box,timer:setTimeout(()=>{if(operatorActionUndo===entry)clearOperatorActionUndo();},5000)};
  operatorActionUndo=entry;
  const current=()=>operatorActionUndo===entry&&!expired&&generation===sessionGeneration&&
    !document.body.dataset.sessionPending&&performance.now()<deadline;
  control.onclick=async()=>{
    if(control.disabled||!current())return;
    control.disabled=true;
    try{
      if(await checkSession()&&current())await restore(current);
    }catch{if(current())notice("변경을 되돌리지 못했습니다.");}
    finally{if(operatorActionUndo===entry)clearOperatorActionUndo();}
  };
}
function effectiveTheme(){
  return themeMode==="system"?(themeMedia?.matches===false?"light":"dark"):themeMode;
}
function nextExplicitTheme(){
  return effectiveTheme()==="dark"?"light":"dark";
}
function syncThemeSwitch(){
  const actual=effectiveTheme(), toggle=$("theme-toggle");
  toggle.setAttribute("aria-checked",String(actual==="dark"));
  toggle.dataset.effectiveTheme=actual;
  $("theme-toggle-state").textContent="테마: "+themeLabels[themeMode];
  const setting=$("v15-display-theme");
  if(setting){
    setting.value=themeMode;
    for(const button of setting.querySelectorAll?.("[data-setting-value]")||[])
      button.setAttribute("aria-pressed",String(button.dataset.settingValue===themeMode));
  }
  if($("display-theme"))$("display-theme").value=themeMode;
}
function applyTheme(mode){
  themeMode=themeOrder.includes(mode)?mode:"dark";
  if(themeMode==="system"&&themeMedia)delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme=effectiveTheme();
  syncThemeSwitch();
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
  if(desktopHost){
    const generation=sessionGeneration;
    const reportFailure=()=>{if(!expired&&generation===sessionGeneration&&displayChanges.get(key)===change)
      notice("현재 화면은 바뀌었지만 사용자 프로필 저장을 확인하지 못했습니다.");};
    if(key==="theme"){
      // Preserve intent order: two fast inputs must not commit out of arrival order.
      desktopThemeWrites=desktopThemeWrites.then(async()=>{
        if(expired||generation!==sessionGeneration||displayChanges.get(key)!==change)return;
        await window.awqmDisplayPreferences.save({theme:value});
      }).catch(reportFailure);
    }else window.awqmDisplayPreferences.save({[key]:value}).catch(reportFailure);
  }
}
function chooseTheme(mode){applyTheme(mode);saveDisplay("theme",themeMode);}
$("theme-toggle").onclick=()=>{
  if(!expired&&!$("theme-toggle").disabled)chooseTheme(nextExplicitTheme());
};
themeMedia?.addEventListener?.("change",()=>{if(themeMode==="system")syncThemeSwitch();});
$("menu-toggle").onclick=()=>{
  const collapsed=!document.body.classList.contains("compact-menu");
  applyCollapse(collapsed);saveDisplay("collapsed",collapsed);
};
syncOperatorNotificationButton();
applyTheme(uiViewPrefs.theme??readLocal(themeKey)??(desktopHost?readLocal("awqm-display-theme"):null));
applyFontScale(uiViewPrefs.font);
applyRowDensity(uiViewPrefs.density);
applyOperatorContrast(uiViewPrefs.highContrast);
trendHours=uiViewPrefs.hours??1;
obsHubState.radioSort=uiViewPrefs.sort??"severity";
obsHubState.areaGrouped=uiViewPrefs.areaGrouped===true;
applyCollapse(readLocal(menuKey)==="true");
const displaySettings=$("operator-display-settings");
$("display-return").onclick=()=>{
  if(!expired&&displayReturnView&&isSettings(view))navigate(displayReturnView);
};
function mountDisplayOptions(){
  if(expired||!displaySettings.open||displaySettings.hidden)return;
  window.AwqmV15Panels.displaySettings($("display-options"),{
    getState:()=>({
      theme:themeMode,
      apPageSize:uiViewPrefs.apPageSize||25,
      font:document.documentElement.dataset.fontScale||"md",
      density:uiViewPrefs.density||"compact",
      highContrast:uiViewPrefs.highContrast===true,
      shortcuts:uiViewPrefs.shortcuts!==false,
    }),
    onTheme:val=>{if(!expired)chooseTheme(val);},
    onApPageSize:val=>{if(!expired&&!document.body.dataset.sessionPending){obsHubState.page=1;void saveDisplay("apPageSize",val);}},
    onFont:val=>{if(!expired){applyFontScale(val);saveViewPreference({font:val});}},
    onDensity:val=>{if(!expired&&!document.body.dataset.sessionPending){applyRowDensity(val);saveViewPreference({density:val});}},
    onContrast:checked=>{if(!expired&&!document.body.dataset.sessionPending){applyOperatorContrast(checked);saveViewPreference({highContrast:checked});}},
    onShortcuts:checked=>{if(!expired)saveViewPreference({shortcuts:checked});},
    onShortcutHelp:()=>openOperatorShortcutHelp(),
    onKiosk:()=>{
      if(expired||!isSettings(view)||document.body.dataset.sessionPending)return;
      kioskActive=true;
      navigate("noc");
      if(view==="noc"){setKioskURL(true);$("noc-mode").focus({preventScroll:true});}
      else kioskActive=false;
    },
    onResetScope:scope=>{
      if(scope==="columns"){
        dom.resetColumns().then(()=>{if(!expired)notice("기본 열 순서를 복원했습니다.");})
          .catch(()=>{if(!expired)notice("열 설정을 저장할 수 없습니다.");});
      }else if(scope==="display"){
        confirmOperatorDisplayReset(document.activeElement);
      }
    },
  });
}
displaySettings.addEventListener("toggle",mountDisplayOptions);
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
  const hash=location.hash.slice(1), initialRoute=new URLSearchParams(hash), sharedURL=initialRoute.has("share");
  if (desktopHost&&location.pathname==="/"&&["127.0.0.1","localhost"].includes(location.hostname)
      && initialRoute.getAll("settings").length===1
      && /^[-_A-Za-z0-9]{1,128}$/.test(initialRoute.get("settings"))
      && initialRoute.getAll("hang_incident").length===1
      && [...initialRoute].every(([key])=>key==="settings"||key==="hang_incident")
      && /^[a-f0-9]{32}$/.test(initialRoute.get("hang_incident"))) {
    trayHangTarget=initialRoute.get("hang_incident");
    incidentsHubState.tab="hang";
  }
  const own=readCurrentBookmark();
  const admitted=own&&(own.wlc||own.area||own.primary)?own:null;
  if(admitted)pendingPrivateBookmark=admitted;
  const shared=own?.screen||(sharedURL&&!desktopHost&&location.protocol==="https:"?unified.operatorReadShare(hash):null);
  const {view:initial,tab:oldTab}=shared||unified.operatorViewStart(
    sharedURL?"":hash,uiViewPrefs,desktopHost&&location.pathname==="/devices");
  if(shared)applySafeBookmark(shared);
  else if(oldTab){
    const route=unified.operatorRoute(initial,oldTab);
    if(initial==="observations"){
      obsHubState.tab=["wlc","client","rf-cluster"].includes(route.tab)?route.tab:"ap";
      obsHubState.apSubView=["radios","ssids"].includes(route.tab)?route.tab:"physical";
    }else if(initial==="incidents"){
      incidentsHubState.tab=route.tab;
      incidentsHubState.autoRun=false;
      if(route.tab==="hourly"&&!incidentsHubState.hourly)
        notice("시간대 조회가 만료되었습니다. 기간과 대상을 다시 선택하세요.");
    }
  }
  const kioskValues=new URLSearchParams(location.search).getAll("kiosk");
  kioskActive=!sharedURL&&location.pathname==="/"&&kioskValues.length===1&&kioskValues[0]==="1";
  if(invalidPrivateBookmark(own))bookmarkFailure="저장된 조회 범위를 복원할 수 없습니다. 개인 북마크 형식을 확인하세요.";
  if(admitted||bookmarkFailure)kioskActive=false;
  const openTargets=desktopHost&&!sharedURL&&!kioskActive&&location.pathname==="/"&&
    ["127.0.0.1","localhost"].includes(location.hostname)&&initialRoute.getAll("settings").length===1&&
    /^[-_A-Za-z0-9]{1,128}$/.test(initialRoute.get("settings"))&&
    initialRoute.getAll("collection").length===1&&initialRoute.get("collection")==="targets"&&
    [...initialRoute.keys()].every(key=>["settings","collection","awqm_window"].includes(key));
  const first=openTargets?"overview":trayHangTarget?"incidents":bookmarkFailure?"overview":kioskActive?"noc":initial;
  if(first==="settings"){
    // History state is tab-local, contains no device data, and is only used
    // after the local shell has admitted this settings route.
    const previousTab=history.state?.awqm==="settings"?normalizeSettingsTab(history.state.tab):null;
    selectSettings(previousTab||normalizeSettingsTab(oldTab)||"devices",false);
  }
  else if(first!=="overview")navigate(first,false);
  else{if(unified)setLocation(view);render();refresh();}
  rememberRoute(true);
  if(openTargets)window.awqmOpenCollectionTargets?.();
  if(admitted)void restorePrivateWlcBookmark(admitted);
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
let operatorAway=null,operatorReturnEpoch=0;
function hideOperatorReturnSummary(){
  const box=$("operator-return-summary");
  if(!box)return;
  box.hidden=true;
  box.querySelector("[role=status]").textContent="";
  $("operator-return-history").onclick=null;
  $("operator-return-dismiss").onclick=null;
}
function resetOperatorReturnScope(){
  operatorAway=null;incidentReturnWindow=null;operatorReturnEpoch++;
  hideOperatorReturnSummary();
}
function operatorReturnMatches(frame){
  return !expired&&!detailRoute&&!document.hidden&&!document.body.dataset.sessionPending&&
    frame.epoch===operatorReturnEpoch&&frame.generation===sessionGeneration&&
    frame.primary===primaryBookmarkId()&&frame.controller===(boardFilters.controller||"");
}
function recordOperatorAway(){
  if(detailRoute||operatorAway)return;
  hideOperatorReturnSummary();
  const epoch=++operatorReturnEpoch;
  const primary=primaryBookmarkId();
  if(primary==="standalone"||primary==="unconfirmed")return; // No historical membership windows.
  operatorAway={start:Math.ceil(Date.now()/1000),epoch,generation:sessionGeneration,
    primary,controller:boardFilters.controller||""};
}
function claimOperatorReturn(){
  const away=operatorAway;
  operatorAway=null;
  const end=Math.floor(Date.now()/1000)+1;
  if(!away||end<=away.start||end-away.start<2)return null;
  return {...away,end,start:Math.max(away.start,end-86400),capped:end-away.start>86400};
}
async function showOperatorReturnSummary(frame){
  if(!frame||!operatorReturnMatches(frame))return;
  const {start,end,controller,primary}=frame;
  const query=new URLSearchParams({page:"1",size:"1",status:"all",new_only:"1",start:String(start),end:String(end)});
  if(controller)query.set("controller",controller);
  if(primary?.startsWith("group:"))query.set("cluster_group",primary.slice(6));
  if(primary?.startsWith("rf:"))query.set("rf_group",primary.slice(3));
  try{
    const result=await readScoped("/api/incidents?"+query);
    if(!operatorReturnMatches(frame)||result.scope!=="radio_quality_observations"||
       (primary&&result.observation_scope?.history_basis!=="confirmed_intervals")||
       !Number.isSafeInteger(result.total)||result.total<=0)return;
    const box=$("operator-return-summary"), open=$("operator-return-history"), dismiss=$("operator-return-dismiss");
    box.hidden=false;
    box.querySelector("[role=status]").textContent=
      (frame.capped?"자리 비움 중 최근 24시간":"자리 비움 중")+" 새 RF 위험 관측 "+result.total+"건 · 실제 장애 확정 아님";
    open.onclick=()=>{
      if(!operatorReturnMatches(frame))return;
      hideOperatorReturnSummary();
      incidentReturnWindow={start,end};
      incidentFilter="all";incidentCutoff=null;incidentPage=1;
      incidentsHubState.tab="history";incidentsHubState.toolsOpen=true;
      if(listView(view)){clearDetail();renderApRecords();}
      else{
        const prior=viewContext.get("incidents");
        if(prior)viewContext.set("incidents",{...prior,incidentPage:1,scroll:0,tableScroll:[]});
        navigate("incidents");
      }
      const heading=$("heading");
      if(heading){heading.tabIndex=-1;heading.focus({preventScroll:true});}
    };
    dismiss.onclick=hideOperatorReturnSummary;
  }catch(_){/* Lack of evidence is never announced as zero or healthy. */}
}
window.addEventListener("awqm:desktop-shutdown",()=>{
  if(!desktopHost||expired)return;
  const unsaved=apDetailDrafts.size>0||Boolean(window.awqmDesktopDeviceDraft?.())||unified.desktopSaveUncertain();
  expired=true;revision++;sessionGeneration++;apDetailDrafts.clear();
  apDetailRead?.abort();apDetailRead=null;
  resetOperatorReturnScope();stopNocClock();closeUpdates();
  clearTimeout(clientRefreshTimer);clientRefreshTimer=null;
  clearPrivateClients();
  document.querySelectorAll('input[type="password"]').forEach(field=>{field.value="";});
  const banner=el("p",unsaved?"저장되지 않은 내용이 있을 수 있습니다. 닫기 전에 입력 내용과 저장 결과를 확인하세요.":"AWQM 종료 요청을 받아 자동 조회를 중지했습니다. 이 탭을 닫아도 됩니다.","obs-note");
  banner.id="desktop-shutdown-status";
  banner.setAttribute("role","status");
  $("notice").before(banner);
});
document.addEventListener("visibilitychange",async()=>{
  if(expired)return;
  if(document.hidden){recordOperatorAway();stopNocClock();resetOperatorNotifications();closeUpdates();setWsStatus("일시 중지");return;}
  const returning=claimOperatorReturn();
  if(await checkSession(true)&&!document.hidden){
    browserLink.reset();
    showBrowserLink();
    syncNocClock();
    syncOperatorNotificationButton();
    lastSignal=0;lastAutomatic=0;
    showOperatorDisplay();
    const stale=operatorDisplaySupported()&&unified.operatorDisplayFreshness(renderedEvidenceAt,renderedCadence).stale;
    automaticRefresh(stale||view==="noc");
    connectUpdates();
    showOperatorReturnSummary(returning);
  }
});
window.addEventListener("pagehide",()=>{resetOperatorReturnScope();stopNocClock();closeUpdates();});
window.addEventListener("pageshow",()=>syncNocClock());
if(desktopHost){
  setWsStatus("저장 관측 주기 조회");
  if(operatorLocal)showOperatorCollection();
}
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
// The server shell is visible before this deferred script runs. Only expose
// navigation as interactive once the route state and click handlers exist.
const bootNav=$("nav");
if(bootNav&&!expired){
  bootNav.querySelectorAll("button[data-view]").forEach(button=>{button.disabled=false;});
  bootNav.removeAttribute("aria-busy");
}
// Independent fallback also enforces expiry/staleness during a stalled event stream.
setInterval(async()=>{
  if(expired||document.hidden)return;
  if(!desktopHost && sessionView && !await checkSession())return;
  showOperatorDisplay();
  showBrowserLink();
  if(Date.now()-lastSignal>12000)automaticRefresh();
  if(!updateSocket&&updateTimer===null)connectUpdates();
},10000);

