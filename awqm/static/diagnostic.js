"use strict";
const $=id=>document.getElementById(id);
const unified = window.AwqmUnified;
const desktopHost = unified?.desktop === true;
const hostFetch = (...args) => desktopHost ? unified.localResponse(...args) : fetch(...args);
const boardView = v => ["overview","noc","rf"].includes(v);
const listView = v => v==="history" || v==="workbench";
let overviewData=null, trendHours=1, lastFocus=null;
const viewContext = new Map();
const deviceSection = v => desktopHost && ["observations","settings","operations"].includes(v);
const dom = window.AwqmDiagnosticDom;
const {kst, scopeParams, el, table, metric, radioBoundaryLabel, portBoundaryLabel} = dom;
let boardFilters={}, overviewError="", refreshPaused=false, trendCache=null;
const names={noc:"NOC 상황판",rf:"RF 분석",workbench:"장애 분석",observations:"실시간 관측",settings:"장비 설정",operations:"운영 설정",overview:"종합 현황",radios:"AP 품질 관측",clients:"사용자 분석",history:"장애 및 이력",admin:"운영 관리",results:"통합 검색 결과",interest:"관심 대상"};
let view="overview",page=1,snapshot=null,selected=null,busy=false,revision=0,expired=false,sessionGeneration=0;
let updateSocket=null,updateTimer=null,lastSignal=0,lastAutomatic=0,lastPublication=null;
let publicationTimer=null,publicationPending=false;
const desktopDetail = desktopHost ? new URLSearchParams(location.hash.slice(1)).get("detail") : null;
const detailRoute=/^(radio|incident|client)\/([0-9a-f]{32})$/.exec(desktopDetail || location.hash.slice(1));
function notice(s){$("notice").textContent=s;}
function invalidate(){for(const id of ["inventory-ip","inventory-group"]){const field=$(id);if(field){field.value="";field.disabled=true;}}sessionGeneration++;interestSyncSeq++;knownServerUnloaded=0;interestTargets.clear();$("interest-open").disabled=true;expired=true;closeUpdates();setWsStatus("세션 만료");snapshot=null;selected=null;incidentPanel=null;submittedSearch="";submittedFilters={controller:"",band:"",radioFreshness:"",radioRisk:"",incidentStatus:""};refreshSearchClients=null;for(const id of ["search","global-query","global-wlc","global-band","global-radio-freshness","global-radio-risk","global-incident-status"]){$(id).value="";$(id).disabled=true;}document.body.classList.remove("detail-page");$("content").replaceChildren(el("p","인증 만료. 새로고침 후 다시 로그인하세요."));$("detail").hidden=true;$("detailBody").replaceChildren();notice("인증 세션 만료");}
const request = dom.createRequest(hostFetch, invalidate);
const parseReasons={
  RESPONSE_EMPTY:"장비 응답이 비어 있음",RESPONSE_INVALID:"응답 크기 또는 자료형 오류",
  CLI_ERROR_RESPONSE:"CLI 오류 응답",PAGING_INCOMPLETE:"페이지 표시 또는 제어문자가 남음",
  TABLE_TITLE_MISSING:"예상 표 제목 없음",TABLE_TITLE_AMBIGUOUS:"반복 표의 연속성 미확인",
  TABLE_HEADER_UNRECOGNIZED:"필수 열 누락 또는 표 머리글 줄바꿈",TABLE_HEADER_MISMATCH:"반복 머리글의 열 구조 불일치",
  TABLE_ROW_LAYOUT:"데이터 행 줄바꿈 또는 예상 밖의 구분선",TABLE_FOOTER_MISSING:"표 끝의 합계 없음",
  TABLE_FOOTER_AMBIGUOUS:"표 끝의 합계가 여러 번 나타남",TABLE_ROW_COUNT_MISMATCH:"합계와 수신한 행 수가 다름",
  MULTIPLE_TABLE_BLOCKS:"여러 표 구획 감지",UNEXPECTED_TRAILING_DATA:"알려진 범례·부가 통계 외의 데이터 감지",
  TABLE_LEGEND_UNSUPPORTED:"미지원 범례 구조 감지",CLI_RESPONSE_MIXED:"다른 명령 응답 혼입 감지",
  CLI_BOUNDARY_UNCONFIRMED:"명령 응답 경계 미확인",FIELD_INVALID:"필드 값 또는 단위를 해석할 수 없음",
  AMBIGUOUS_TABLE_BLOCKS:"표 블록 연결 근거 부족",AMBIGUOUS_COLUMN_BOUNDARY:"열 경계 불명확",CAPTURE_INCOMPLETE:"수집 완결성 미확인",
  PROMPT_TRUNCATION_SUSPECTED:"프롬프트 경계에서 응답이 끊긴 것으로 추정",SCHEMA_VALIDATION_FAILED:"유효한 레코드로 변환한 행 없음"
};
const warningLabels={BSS_SECONDARY_TOTAL_MISMATCH:"BSS 연결 수 합계 차이"};
const {neighborPanel,jobsPanel,historyChart,physicalApPanel,drawTrend}=window.AwqmDiagnosticCharts.createCharts({
  el,table,kst,request,hostFetch,invalidate,
  isExpired:()=>expired,
  getSelected:()=>selected,
  getCandidateLabels:()=>candidateLabels,
  getOverviewData:()=>overviewData,
  getTrendCache:()=>trendCache,
  setTrendCache:value=>{trendCache=value;},
  detailRoute,
  interestKey:(...args)=>interestKey(...args),
  interestButton:(...args)=>interestButton(...args),
  openRadio:(...args)=>openRadio(...args)
});
const {
  clusterPanel,associationPanel,cl02HistoryPanel,selectedHistoryPanel,
  operationsPanel,selectedHistoryCapacityPanel,maintenancePanel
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
  link.href=desktopHost ? (detailRoute ? "/#"+new URLSearchParams({settings:new URLSearchParams(location.hash.slice(1)).get("settings") || ""}) : unified.detailHref(kind,id)) : detailRoute?"/":"/#"+kind+"/"+id;
  if(!detailRoute){link.target="_blank";link.rel="noopener";}
  return link;
}
async function openRadio(id){
  const ticket={kind:"radio",id},out=$("detailBody");
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  out.replaceChildren(el("p","Radio 관측 조회 중"));
  try{
    const row=await request("/api/radio?"+new URLSearchParams({id}));
    if(!expired&&selected===ticket)openHistory(row);
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","Radio 정보를 찾을 수 없습니다. 목록에서 다시 선택하세요."));
  }
}
function openInterestedAP(item){
  selected={kind:"ap",id:item.anchor};incidentPanel=null;$("detail").hidden=false;
  const panel=physicalApPanel({id:item.anchor,ap_name:item.label},item.id);
  $("detailBody").replaceChildren(el("h3",item.label+" · 물리 AP 관심 대상"),panel);
  panel.querySelector("button").click();
}
function openHistory(r){
  incidentPanel=null;selected={id:r.id,name:r.ap_name,band:r.band};$("detail").hidden=false;
  const d=$("detailBody");d.replaceChildren(el("h3",r.ap_name+" · "+r.band),el("p","원본·집계 이력 · 실제 서비스 영향 및 원인 미확인"));
  const measures=el("div",null,"kpis");
  measures.append(metric("채널",r.channel),metric("사용률 %",r.utilization),metric("간섭률 %",r.interference),metric("Noise Floor dBm",r.noise));
  d.append(el("p",(r.controller || "WLC 미확인")+" · "+kst(r.observed_at)+" KST · "+(r.freshness==="observed"?"최근 관측":"오래됨 / 확인 불가")),measures);
  d.append(detailLink("radio",r.id),...(detailRoute?[]:[interestButton("radios",r)]),el("p","AP 앵커 관측 (상세 화면을 연 시점의 자료, 현재 상태 보장 아님)"));
  if(r.ap_anchor?.observations?.length)d.append(table(["관측 WLC","자료 유형","보고 역할","관측 시각"],r.ap_anchor.observations.map(x=>[x.source,x.kind==="standby"?"Standby AP":"UAC AP DB",x.roles.join(", ")||"미확인",kst(x.observed_at)])));
  else d.append(el("p","현재 검증된 추가 앵커 관측 없음"));
  const end=el("input");end.type="datetime-local";end.setAttribute("aria-label","종료 시각 KST");
  end.value=new Date((Math.ceil(Date.now()/60000)*60+60+32400)*1000).toISOString().slice(0,16);
  const resolution=el("select"),hours=el("select"),button=el("button","이력 조회"),output=el("div");
  resolution.setAttribute("aria-label","관측 해상도");hours.setAttribute("aria-label","조회 기간");
  for(const [value,label] of [["raw","원본 관측 (최대 7일)"],["5m","5분 집계 (최대 30일)"],["1h","1시간 집계 (최대 365일)"]]){
    const o=el("option",label);o.value=value;resolution.append(o);
  }
  const periods={raw:[1,24,168],"5m":[24,168,720],"1h":[168,720,8760]};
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
    const inspect=el("button","연결된 장애 분석 열기");
    inspect.addEventListener("click",()=>{if(!detailRoute)navigate("workbench");openIncident(r.incident_id);});d.append(inspect);
  }else d.append(el("p","이 Radio 관측에 연결된 장애 이력이 없습니다."));
  const controls=el("div",null,"pager");controls.append(end,resolution,hours,button);d.append(controls,output,physicalApPanel(r),neighborPanel(r),jobsPanel(r));
}

const radioPolicyLabels={NORMAL:"정책 정상 범위",WATCH:"주의 관측",DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",RESOLVED:"RF 정책 정상화",UNKNOWN:"미확인"};
const incidentLabels={DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",RESOLVED:"RF 정책 정상화",TRANSIENT:"일시 위험",UNCONFIRMED:"현재 확인 불가",CONTEXT_LOST:"관측 조건 변경 · 정상화 아님"};
const candidateLabels={RF01:"단말 과점유/고부하",RF02:"저속 단말 영향",RF03:"재시도·동시 저하 후보(과거 근거)",RF04:"Radio 혼잡 관측",RF05:"동일 채널 경합 후보",RF06:"중첩 채널 경합 후보",RF07:"외부 RF 간섭 의심",RF08:"관리 프레임 과다",AP01:"AP Radio 이상",AP02:"AP 업링크 이상",CL01:"컨트롤러 부하",CL02:"클러스터 전환 영향",UNKNOWN:"원인 미확인"};
const verdictLabels={supported:"근거 지지",not_supported:"근거 불충분/반대",inconclusive:"판단 보류"};
const reviewReasonLabels={insufficient_evidence:"자료 부족",radio_evidence:"Radio 관측 근거",other_evidence:"별도 운영자 확인",conflicting_evidence:"상충 자료"};
let incidentPage=1,incidentFilter="all",incidentVersion=0,incidentPanel=null;
let incidentCutoff=null;
const reviewAttempts=new Map();
function selectOptions(values,labels,initial){
  const s=el("select");for(const value of values){const o=el("option",labels[value]||value);o.value=value;s.append(o);}s.value=initial;return s;
}
async function loadIncidents(){
  const rev=++incidentVersion,out=$("content");if(!listView(view)||expired)return;
  const end=Math.floor(Date.now()/1000)+1,start=Math.max(0,end-365*86400);
  const filters=el("div",null,"pager"),status=selectOptions(["all","open","closed"],{all:"전체",open:"관측 진행/확인 불가",closed:"종료 이력(정상화 아님 포함)"},incidentFilter),reload=el("button","이력 갱신");
  status.addEventListener("change",()=>{incidentFilter=status.value;incidentPage=1;loadIncidents();});
  reload.addEventListener("click",loadIncidents);
  const cutoffInput=el("input");cutoffInput.type="datetime-local";cutoffInput.step="1";
  cutoffInput.value=new Date(((incidentCutoff??(end-1))+32400)*1000).toISOString().slice(0,19);
  const cutoffLabel=el("label","조회 기준 시각 KST");cutoffLabel.append(cutoffInput);
  const past=el("button","과거 시점 조회"),current=el("button","현재 이력 조회");
  past.onclick=()=>{
    const at=Date.parse(cutoffInput.value+"+09:00")/1000,now=Math.floor(Date.now()/1000);
    if(!Number.isSafeInteger(at)||at<Math.max(0,now-365*86400)||at>now){notice("최근 365일 이내의 조회 기준 시각을 선택하세요.");return;}
    incidentCutoff=at;incidentPage=1;clearDetail();loadIncidents();
  };
  current.onclick=()=>{incidentCutoff=null;incidentPage=1;clearDetail();loadIncidents();};
  filters.append(status,reload,cutoffLabel,past);
  if(incidentCutoff!==null)filters.append(current);
  out.replaceChildren(el("p","현장 승인된 Radio의 정책 이상 관측입니다. 실제 서비스 장애나 특정 단말 원인을 확정하지 않습니다."),filters,el("p","최근 365일 이력 조회 중"));
  try{
    const historical=incidentCutoff!==null;
    const q=new URLSearchParams({page:String(incidentPage),status:incidentFilter});
    if(historical)q.set("at",String(incidentCutoff));
    else{
      q.set("start",String(start));q.set("end",String(end));
      for(const key of ["controller","band","q"])if(boardFilters[key])q.set(key,boardFilters[key]);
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
          return [r.ap_name,r.controller,r.band,kst(r.first_at),kst(evidence.observed_at),incidentLabels[r.state]||r.state,
            r.revision,evidence.utilization,evidence.interference,evidence.noise,
            candidates.map(c=>candidateLabels[c.code]||c.code).join(" / ")||"미확인",reviewText];
        })));
    }else out.append(table(["AP","WLC","대역","최초 관측","마지막 관측","관측 상태","후보","검증"],data.rows.map(r=>{
      const b=el("button",r.ap_name);b.addEventListener("click",()=>openIncident(r.incident_id));
      return [b,r.controller,r.band,kst(r.first_at),kst(r.last_at),incidentLabels[r.display_state]||r.display_state,
        r.evidence.candidates.map(x=>candidateLabels[x.code]||x.code).join(" / "),
        r.review?(verdictLabels[r.review.verdict]||r.review.verdict)+(r.review_current?"":" · 이전 근거"):"미검증"];
    })));
    const pager=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
    prev.disabled=incidentPage<=1;next.disabled=incidentPage*data.size>=data.total;
    prev.addEventListener("click",()=>{incidentPage--;loadIncidents();});next.addEventListener("click",()=>{incidentPage++;loadIncidents();});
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
    out.replaceChildren(el("h3",d.ap_name+" · "+d.band+" · "+id.slice(0,12)),
      el("p","조회 당시 상태 · "+(incidentLabels[d.display_state]||d.display_state)+" · "+kst(Date.now()/1000)),reload,
      el("p","서비스 영향: 미검증 · 실제 원인 확정 아님"),
      el("p","최초 "+kst(d.first_at)+" · 마지막 "+kst(d.last_at)),
      table(["근거 기록 시각","Radio 관측 시각","상태","사용률","간섭률","NF","후보"],d.timeline.map(x=>[
        kst(x.at),kst(x.evidence.observed_at),incidentLabels[x.state]||x.state,x.evidence.utilization,
        x.evidence.interference,x.evidence.noise,(Array.isArray(x.evidence.candidates)?x.evidence.candidates:[]).filter(c=>c&&typeof c==="object").map(c=>candidateLabels[c.code]||c.code).join(" / ")])));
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

let clientPage=1,clientVersion=0;
function clientButton(row){
  const button=el("button",row.id.slice(0,16));
  button.addEventListener("click",()=>{openClient(row.id);$("detail").scrollIntoView({block:"start"});});
  return button;
}
async function openClient(id){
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
      ["최근 PHY 속도",withUnit(row.last_phy_rate," Mbps")],["부분 품질 점수",row.quality_score],
      ["성공 프레임 재시도율",withUnit(row.station_retry,"%")],["성공 Tx 관측",activity[row.station_tx_activity]],
      ["Station Stats 구간 KST",row.station_start==null?"미확인":kst(row.station_start)+" ~ "+kst(row.station_end)],
      ["Airtime","미확인"],["원인 후보",candidateLabels[row.candidate]||"미확인"],
      ["비교 단말 중 저하",row.peer_comparable==null?"미확인":row.peer_degraded+" / "+row.peer_comparable]
    ];
    out.replaceChildren(el("h3","임시 단말 "+row.id),detailLink("client",id),reload,...(detailRoute?[]:[interestButton("clients",row)]),
      el("p","Health와 ACK SNR로 계산한 부분 점수입니다. 성공 프레임 재시도율은 승인된 Station Stats 구간의 관측값입니다."),
      table(["항목","관측값"],fields));
    setTimeout(()=>{if(!expired&&selected===ticket)openClient(id);},row.refresh_after*1000);
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","현재 승인된 단말 관측을 조회할 수 없습니다."),reload,detailLink("client",id));
  }
}
async function loadClients(){
  if(view!=="clients"||expired)return;
  const rev=++clientVersion,out=$("content");
  out.replaceChildren(el("p","단말 상세 관측 조회 중"));
  try{
    const q=scopeParams({controller:boardFilters.controller,band:boardFilters.band});
    q.set("q",$("search").value || boardFilters.q || "");q.set("page",String(clientPage));
    const d=await request("/api/clients?"+q);
    if(rev!==clientVersion||view!=="clients"||expired)return;
    out.replaceChildren(el("p",d.enabled?"현장 승인된 AP 정밀 조회의 임시 단말 관측입니다. MAC·SSID 원문 미표시, DB 미저장.":"단말 상세 수집 비활성 · 별도 현장 검증 필요"),
      el("p","품질은 Health·ACK SNR 기반 부분 점수입니다. 별도 검증된 Station Stats는 성공 프레임 중 재시도 비율만 표시합니다. Airtime은 미확인. RF03은 별도 승인된 동시간대 재시도·비교 단말 저하 후보이며 원인 확정이 아닙니다."));
    const refreshBtn=el("button","관측 갱신");refreshBtn.addEventListener("click",loadClients);out.append(refreshBtn);
    if(!d.rows.length)out.append(el("p","현재 조건을 충족하는 상세 관측이 없습니다. 단말이 없거나 정상이라는 의미는 아닙니다."));
    else out.append(table(["임시 단말 ID","AP","WLC","대역","Health %","ACK SNR dB","최근 PHY Mbps","부분 품질 점수","성공 Tx 관측","성공 프레임 재시도 %","통계 구간","Airtime","간접 후보","비교 단말 저하","관측 시각"],d.rows.map(r=>[clientButton(r),r.ap_name,r.controller,r.band,r.health,r.snr,r.last_phy_rate,r.quality_score==null?"미확인":r.quality_score+" (부분)",({successful_tx_observed:"증가 관측",no_successful_tx_increase:"성공 Tx 증가 없음"})[r.station_tx_activity]||"미확인",r.station_retry==null?"미확인":r.station_retry.toFixed(1),r.station_start==null?"미확인":kst(r.station_start)+" ~ "+kst(r.station_end),"미확인",r.candidate==="RF03"?"RF03 · 낮은 신뢰도":"미확인",r.peer_comparable==null?"미확인":r.peer_degraded+" / "+r.peer_comparable,kst(r.observed_at)])));
    if(d.refresh_after>0)setTimeout(()=>{if(view==="clients"&&!expired&&clientVersion===rev)loadClients();},d.refresh_after*1000);
    const controls=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
    prev.disabled=clientPage<=1;next.disabled=clientPage*d.size>=d.total;
    prev.addEventListener("click",()=>{clientPage--;loadClients();});next.addEventListener("click",()=>{clientPage++;loadClients();});
    controls.append(prev,el("span",clientPage+" / "+Math.max(1,Math.ceil(d.total/d.size))+" · "+d.total+"건"),next);out.append(controls);
  }catch(e){if(!expired&&rev===clientVersion&&view==="clients")out.replaceChildren(el("p","현재 상세 관측 확인 불가"));}
}

let submittedSearch="",submittedFilters={controller:"",band:"",radioFreshness:"",radioRisk:"",incidentStatus:""},refreshSearchClients=null;
// Tab-memory only: no localStorage, durable identity, or extra collection.
const interestTargets=new Map(),INTEREST_LIMIT=20;
let interestSyncSeq=0,knownServerUnloaded=0;
function interestKey(kind,id){
  if(!["radios","clients","aps"].includes(kind)||typeof id!=="string"||!/^[0-9a-f]{32}$/.test(id))return null;
  return kind+":"+id;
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
      params.set("start",String(Math.max(0,end-365*86400)));params.set("end",String(end));params.set("status",filters.incidentStatus||"all");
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
        const message=kind==="clients"&&!result.enabled?"단말 상세 수집 비활성":
          kind==="clients"&&!result.available?"현재 단말 관측을 확인할 수 없습니다.":"검색 결과 없음";
        body.append(el("p",message));
      }else{
        body.append(table(["AP","WLC","대역",kind==="clients"?"임시 단말 ID":kind==="incidents"?"최근 관측 KST":"관측 시각 KST",...(kind==="clients"?[]:["관측 / 이력 상태"]),...(kind==="radios"?["Radio 정책 상태"]:[]),"상세"],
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
            return [row.ap_name,row.controller,row.band,kind==="clients"?row.id.slice(0,16):
              kst(kind==="incidents"?row.last_at:row.observed_at),
              ...(kind==="clients"?[]:[kind==="radios"?(row.freshness==="observed"?"최근 관측":"오래됨 / 확인 불가"):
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
        if(!expired&&panel.isConnected&&attempt===serial)load(number);
      },result.refresh_after*1000);
    }catch(e){
      if(expired||!panel.isConnected||attempt!==serial)return;
      const retry=el("button","다시 조회");retry.onclick=()=>load(number);
      body.replaceChildren(el("p","조회할 수 없습니다."),retry);
    }
  }
  load(1);
}
function applyScope(fields) {
  boardFilters=fields;
  if(boardView(view)||view==="radios")$("scope-note").textContent="";
  overviewData=null;
  overviewError="";
  clearDetail();
  page=1;
  viewContext.clear();$("restore-target").hidden=true;
  if(boardView(view)||view==="radios"){render();refresh(true);}
  else if(view==="clients"){clientPage=1;loadClients();}
  else if(listView(view)){incidentPage=1;incidentCutoff=null;incidentFilter=$("global-incident-status").value||"all";loadIncidents();}
  else navigate("overview");
}
function renderBoard(c) {
  if(!overviewData){c.append(el("p",overviewError || "저장된 관측 조회 중"));return;}
  unified.renderView(c,view,overviewData,{
    navigate,radio:openRadio,incident:openIncident,notify:notice,limited:Object.values(boardFilters).some(Boolean),
    hours:()=>trendHours,setHours:value=>{trendHours=value;render();},trend:drawTrend,
    paused:()=>refreshPaused,togglePause:()=>{refreshPaused=!refreshPaused;render();if(!refreshPaused)refresh(true);},
    controller:id=>{$("global-wlc").value=id;boardFilters={...boardFilters,controller:id};viewContext.delete("radios");navigate("radios");}
  });
}
function render(){
  const focusKey=document.activeElement?.dataset.focusKey;
  const action=renderContent();
  if(focusKey && document.activeElement===document.body){
    const target=Array.from($("content").querySelectorAll("[data-focus-key]")).find(control=>control.dataset.focusKey===focusKey);
    target?.focus({preventScroll:true});
  }
  return action;
}
function renderContent(){
  if(expired)return;
  const c=$("content");c.replaceChildren();$("heading").textContent=names[view];
  if(unified && boardView(view)){renderBoard(c);return;}
  if(deviceSection(view))return;
  if(view==="settings" || view==="operations"){
    const admin=$("role").textContent.trim()==="권한: admin";
    if(view==="settings"){
      c.append(el("p","이 화면에서는 서비스가 게시한 장비 관측을 조회합니다. 계정과 장비 설정은 서비스 호스트에서 관리합니다."));
    }else{
      c.append(el("p","서비스가 관리하는 진단 이력과 보존 정책을 사용합니다."));
      if(admin)c.append(operationsPanel());else c.append(el("p","서비스 수집 제어에는 관리자 권한이 필요합니다."));
      c.append(jobsPanel());
    }
    return;
  }
  if(view==="results"){
    c.append(el("p","검색어 “"+(submittedSearch||"전체")+"” · WLC "+(submittedFilters.controller||"전체")+" · 대역 "+(submittedFilters.band||"전체")+" · 장애 이력은 최근 365일 기준"));
    const radioStatus={observed:"최근 관측",stale_or_unconfirmed:"오래됨 / 확인 불가"};
    const historyStatus={open:"미종료",closed:"종료 기록"};
    c.append(el("p","Radio 관측 상태: "+(radioStatus[submittedFilters.radioFreshness]||"전체")+
      " · Radio 정책 상태: "+(radioPolicyLabels[submittedFilters.radioRisk]||"전체")+
      " · 위험 이력 상태: "+(historyStatus[submittedFilters.incidentStatus]||"전체")+
      " · 각 상태 필터는 해당 결과 그룹에만 적용됩니다. 관측 및 이력 상태는 실제 서비스 정상/장애 판정이 아닙니다."));
    const end=Math.floor(Date.now()/1000)+1;
    if(submittedFilters.inventoryIp||submittedFilters.apGroup){
      c.append(el("p","입력한 AP 관리 IP·그룹과 정확히 일치하는 현재 승인 Radio만 표시합니다."));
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
  if(view==="clients")return loadClients();
  if(listView(view))return loadIncidents();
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
          el("p","단말 접속 이력 구성 "+(a.pseudonymous_association_history?"사용":"미구성")+" · 조회 시점에 WLC별 승인 유효기간을 확인합니다."),
          el("p","역할은 보호된 로컬 web.json에서, 분석 근거는 서비스의 로컬 승인 설정에서 관리합니다."),
          maintenancePanel(a.maintenance),selectedHistoryCapacityPanel(a.selected_history_capacity));
      }catch(e){if(!expired)out.textContent="관리자 상태 조회 불가";}
    });
    c.append(b,out,operationsPanel(),jobsPanel(),associationPanel(),selectedHistoryPanel(),cl02HistoryPanel());return;
  }
  if(!snapshot){c.append(el("p","자료 확인 중"));return;}
  if(view==="observations"){c.append(clusterPanel(snapshot.cluster));}
  if(view==="overview"){const k=el("div",null,"kpis");k.append(metric("관측 WLC",snapshot.coherent_controllers==null?null:snapshot.coherent_controllers+" / "+snapshot.expected_controllers),metric("저장된 Radio",snapshot.inventory_radios),metric("현재 매핑 Radio",snapshot.mapped_radios),metric("활성 단말 관측",snapshot.active_clients));c.append(k,el("p","최근 게시: "+kst(snapshot.published_at)+" · "+(snapshot.available?"관측 자료 제공":"현재 관측 확인 불가")),clusterPanel(snapshot.cluster));}
  c.append(table(["AP","WLC","대역","채널","사용률 %","간섭률 %","NF dBm","품질 점수","위험 관측","관측 시각 KST","수집 상태"],snapshot.rows.map(r=>{const b=el("button",r.ap_name);b.dataset.focusKey="radio-"+r.id;b.addEventListener("click",()=>openHistory(r));const cell=el("div");cell.append(b);if(r.incident_id){const i=el("button","위험 이력");i.addEventListener("click",()=>openIncident(r.incident_id));cell.append(i);}return [cell,r.controller,r.band,r.channel,r.utilization,r.interference,r.noise,r.quality_score==null?"미검증":r.quality_score,r.risk_status==="UNKNOWN"?"미확인":r.risk_status,kst(r.observed_at),r.freshness==="observed"?(r.quality==="local_operator_attested"?"최근 관측 · 현장 승인 지표":"최근 관측 · 미검증"):"오래됨 / 확인 불가"];})));
  if(!snapshot.rows.length)c.append(el("p","저장 자료 또는 검색 결과 없음"));
  const pager=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
  prev.disabled=page<=1;next.disabled=page*snapshot.size>=snapshot.total;
  prev.addEventListener("click",()=>{page--;refresh(true);});next.addEventListener("click",()=>{page++;refresh(true);});
  pager.append(prev,el("span",page+" / "+Math.max(1,Math.ceil(snapshot.total/snapshot.size))+" · "+snapshot.total+"건"),next);c.append(pager);
}
async function refresh(force=false){
  if(expired||busy&&!force)return;
  if(deviceSection(view)){if(force)window.awqmRefreshDevices?.();return;}
  const board=Boolean(unified && boardView(view));
  const radioPage=view==="radios"||view==="overview"||view==="observations";
  if(!board&&!radioPage){if(force)render();return;}
  const serial=++revision;
  busy=true;
  const c=$("content");
  c.setAttribute("aria-busy","true");
  try {
    const params=scopeParams(boardFilters);
    if(!board){params.set("page",String(page));params.set("q",$("search").value || boardFilters.q || "");}
    const data=await request((board?"/api/operations/overview?":"/api/radios?")+params);
    if(serial!==revision||expired)return;
    if(board){overviewData=data;overviewError="";}else snapshot=data;
    if($("last-published"))$("last-published").textContent="마지막 게시 "+kst(data.published_at)+" KST";
    notice(data.available?(data.paused?"수집 일시 중지 · 마지막 저장 관측":"저장된 관측 · 현장 승인된 지표만 정책 평가에 사용합니다."):"최근 관측 확인 불가 · 마지막 관측 시각을 확인하세요.");
    const offsets=force?[]:Array.from(c.querySelectorAll(".table-wrap"),n=>[n.scrollLeft,n.scrollTop]);
    render();
    c.querySelectorAll(".table-wrap").forEach((n,i)=>{if(offsets[i]){n.scrollLeft=offsets[i][0];n.scrollTop=offsets[i][1];}});
  }catch(error){
    if(serial!==revision||expired)return;
    overviewError=error.status===403?"권한 부족 · 장비 설정을 연 Windows 계정이나 서비스 로그인 권한을 확인하세요.":"관측 조회 실패 · 연결을 확인하고 새로 고치세요.";
    notice(overviewError);
    overviewData=null;snapshot=null;
    if($("last-published"))$("last-published").textContent="마지막 게시 미확인";
    if(board)render();else c.replaceChildren(el("p",overviewError));
  }finally{
    if(serial===revision){busy=false;c.setAttribute("aria-busy","false");if(publicationPending)schedulePublicationRefresh();}
  }
}
function clearDetail(){
  selected=null;incidentPanel=null;$("detail").hidden=true;$("detailBody").replaceChildren();
}
function setLocation(v){
  if(unified){document.body.dataset.screen=v;$("current-location").textContent=names[v];}
  for(const b of $("nav").querySelectorAll("button")){
    if(b.dataset.view===v)b.setAttribute("aria-current","page");
    else b.removeAttribute("aria-current");
  }
  $("search").disabled=!["clients","radios"].includes(v) && (unified || v!=="overview");
  $("list-filter").hidden=$("search").disabled;
  if(unified){
    $("board-filters").hidden=!boardView(v)&&!["radios","clients","history","workbench"].includes(v);
    $("scope-note").textContent=v==="clients"?"단말 조회에는 WLC·대역·검색어를 적용합니다.":listView(v)?"현재 이력은 WLC·대역·검색어·위험 이력 상태별로 조회할 수 있습니다.":"";
    $("restore-target").hidden=!viewContext.get(v)?.target;
    window.awqmDevicePanel?.(v);
  }
}
function navigate(v){
  if(expired||!Object.hasOwn(names,v)||view===v)return;
  const c=$("content");
  viewContext.set(view,{page,clientPage,incidentPage,query:$("search").value,
    scroll:window.scrollY,tableScroll:Array.from(c.querySelectorAll(".table-wrap"),n=>[n.scrollLeft,n.scrollTop]),
    target:incidentPanel?{kind:"incident",id:incidentPanel.id}:selected?.id?{kind:selected.kind==="client"?"client":"radio",id:selected.id}:null});
  revision++;clientVersion++;incidentVersion++;busy=false;clearDetail();
  refreshSearchClients=null;view=v;
  const previous=viewContext.get(v);
  page=previous?.page||1;clientPage=previous?.clientPage||1;incidentPage=previous?.incidentPage||1;
  $("search").value=previous?.query||"";
  if(!deviceSection(v))notice("");
  if($("last-published"))$("last-published").textContent="";
  setLocation(v);
  snapshot=null;overviewData=null;overviewError="";
  let action=render();
  if(boardView(v)||v==="radios"||(!desktopHost&&v==="observations")){
    action=refresh(true);
  } else if(desktopHost&&v==="operations"){
    request("/api/operations/overview").then(data=>{if(view===v&&!expired)unified.storage(data.storage);})
      .catch(()=>{if(view===v&&!expired)unified.storage(null);});
  }
  if(unified){
    window.scrollTo(0,0);
    const visit=revision;
    if(previous)Promise.resolve(action).then(()=>{
      if(revision!==visit||view!==v)return;
      c.querySelectorAll(".table-wrap").forEach((n,i)=>{
        const offset=previous.tableScroll[i];
        if(offset){n.scrollLeft=offset[0];n.scrollTop=offset[1];}
      });
      window.scrollTo(0,previous.scroll);
    });
  }
}
if(unified)window.awqmNavigate=navigate;
if(desktopHost)window.awqmDeviceScopeChanged=closed=>{
  if(expired)return;
  revision++;clientVersion++;incidentVersion++;busy=false;
  overviewData=null;trendCache=null;overviewError="";snapshot=null;
  viewContext.clear();clearDetail();$("restore-target").hidden=true;
  if(closed){invalidate();return;}
  sessionGeneration++;interestSyncSeq++;interestTargets.clear();knownServerUnloaded=0;
  boardFilters={};page=clientPage=incidentPage=1;
  submittedSearch="";submittedFilters={};refreshSearchClients=null;incidentCutoff=null;
  for(const key of ["search","global-query","global-wlc","global-band","global-radio-risk","global-radio-freshness","global-incident-status"])$(key).value="";
  if(detailRoute){notice("장비·계정 범위가 변경되었습니다. 목록에서 다시 조회하세요.");return;}
  if(view==="results"||view==="interest"){navigate("overview");return;}
  if(!deviceSection(view)){render();if(boardView(view)||view==="radios")refresh(true);}
};
$("nav").addEventListener("click",e=>{const v=e.target.closest?.("button[data-view]")?.dataset.view || e.target.dataset.view;if(v)navigate(v);});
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
  clearDetail();page=1;clientPage=1;
  if(view==="clients")loadClients();
  else if(view==="overview"||view==="radios"){snapshot=null;render();refresh(true);}
});
function closeAndFocus(){
  clearDetail();
  if(lastFocus?.isConnected)lastFocus.focus();
  else $("nav").querySelector('[aria-current="page"]')?.focus();
}
$("close").addEventListener("click",closeAndFocus);
if(unified){
  $("refresh").addEventListener("click",()=>refresh(true));
  $("restore-target").addEventListener("click",()=>{
    const previous=viewContext.get(view)?.target;
    if(previous)({radio:openRadio,client:openClient,incident:openIncident})[previous.kind](previous.id);
  });
  $("scope-ssid").addEventListener("click",()=>{
    if(!desktopHost){$("scope-note").textContent="이 서비스의 공개 관측에는 SSID 원문 매핑이 없습니다. 관리자 승인 범위의 단말 이력은 운영 관리에서 조회하세요.";return;}
    const message=window.awqmShowBss?.(boardFilters);
    if(message)$("scope-note").textContent=message;
  });
  $("apply-scope").addEventListener("click",()=>{
    const controller=$("global-wlc").value.trim();
    if(controller&&!/^[A-Za-z0-9_.-]{1,64}$/.test(controller)){notice("WLC ID 형식을 확인하세요.");return;}
    applyScope({controller,band:$("global-band").value,q:$("global-query").value.trim(),
      freshness:$("global-radio-freshness").value,risk_status:$("global-radio-risk").value});
  });
  $("reset-scope").addEventListener("click",()=>{
    for(const id of ["global-wlc","global-band","global-query","global-radio-risk","global-radio-freshness"])$(id).value="";
    $("global-incident-status").value="";applyScope({});
  });
  document.querySelector(".skip-link").addEventListener("click",e=>{e.preventDefault();$("workspace").focus();});
  document.addEventListener("focusin",e=>{if($("detail").hidden)lastFocus=e.target;});
  document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!$("detail").hidden&&!document.querySelector("dialog[open]")&&!detailRoute){e.preventDefault();closeAndFocus();}});
  new MutationObserver(()=>{if(!$("detail").hidden&&!detailRoute)$("close").focus({preventScroll:true});})
    .observe($("detail"),{attributes:true,attributeFilter:["hidden"]});
  document.addEventListener("fullscreenchange",()=>{if(view==="noc"&&!expired)render();});
}
async function showDetailPage(kind,id){
  view="detail";
  document.body.classList.add("detail-page");
  const title={radio:"Radio 관측 상세",client:"단말 관측 상세",incident:"위험 이력 상세"}[kind];
  $("heading").textContent=title;
  document.title=title+" · AWQM";
  $("detail").hidden=false;
  const out=$("detailBody");
  out.replaceChildren(el("p","상세 정보 조회 중"));
  if(kind==="incident"){
    await openIncident(id);
  }else if(kind==="client"){
    await openClient(id);
  }else{
    await openRadio(id);
  }
  if(!expired&&!out.querySelector('a[href="/"]'))out.append(detailLink(kind,id));
}
if(detailRoute)showDetailPage(detailRoute[1],detailRoute[2]);
else if(desktopHost&&location.pathname==="/devices"){navigate("settings");}
else{if(unified)setLocation(view);render();refresh();}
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
function automaticRefresh(committedPublication=false){
  if(expired||document.hidden||(!committedPublication&&Date.now()-lastAutomatic<4000))return;
  lastAutomatic=Date.now();
  if(selected?.kind==="client")openClient(selected.id);
  if(detailRoute){
    if(detailRoute[1]==="client")return;
    request("/api/publication").then(state=>{
      if(!expired)notice(state.available?"저장된 상세 정보 · 조회 시점 기준":"현재 수집 상태 확인 불가 · 저장된 상세 정보");
    }).catch(()=>{if(!expired)notice("현재 수집 상태 확인 불가");});
  }else if(view==="clients")loadClients();
  else if(view==="results"){if(refreshSearchClients)refreshSearchClients();}
  else if(!deviceSection(view) && (!unified || (!refreshPaused || view!=="noc") && (boardView(view)||view==="radios"||view==="observations")))refresh();
}
function setWsStatus(text){const n=$("ws-status");if(n)n.textContent="실시간 갱신: "+text;}
const themeOrder=["system","dark","light"],themeLabels={system:"시스템",dark:"다크",light:"라이트"};
let themeMode="system";
function applyTheme(mode){
  themeMode=themeOrder.includes(mode)?mode:"system";
  if(themeMode==="system")delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme=themeMode;
  const b=$("theme-toggle");if(b)b.textContent="테마: "+themeLabels[themeMode];
}
if($("theme-toggle"))$("theme-toggle").addEventListener("click",()=>{
  applyTheme(themeOrder[(themeOrder.indexOf(themeMode)+1)%themeOrder.length]);
  try{localStorage.setItem("awqm-display-theme",themeMode);}catch{}
});
if(unified){try{applyTheme(localStorage.getItem("awqm-display-theme"));}catch{applyTheme("system");}}
function connectUpdates(){
  // A session has one WSS slot. Detail tabs retain the HTTPS fallback.
  if(desktopHost||detailRoute||expired||document.hidden||updateSocket||location.protocol!=="https:"||!("WebSocket" in window))return;
  let s;
  try{s=new WebSocket("wss://"+location.host+"/ws/updates");}catch(e){setWsStatus("연결 불가");return;}
  updateSocket=s;lastPublication=null;setWsStatus("연결 중");
  s.addEventListener("open",()=>{if(updateSocket===s&&!expired)setWsStatus("연결됨");});
  s.addEventListener("message",e=>{
    if(updateSocket!==s||expired||typeof e.data!=="string"||e.data.length>256)return;
    try{
      const d=JSON.parse(e.data);
      if(d.type!=="publication"||!Number.isSafeInteger(d.revision)||d.revision<0||typeof d.available!=="boolean")return;
      lastSignal=Date.now();const key=d.revision+":"+d.available;
      if(key!==lastPublication){
        lastPublication=key;
        if(boardView(view)||view==="radios")schedulePublicationRefresh();
        else automaticRefresh();
      }
    }catch(e){}
  });
  s.addEventListener("close",()=>{
    if(updateSocket!==s)return;
    updateSocket=null;lastSignal=0;
    setWsStatus(expired?"세션 만료":document.hidden?"일시 중지":"재연결 대기");
    if(!expired&&!document.hidden)updateTimer=setTimeout(()=>{updateTimer=null;connectUpdates();},8000);
  });
  s.addEventListener("error",()=>{try{s.close();}catch(e){}});
}
document.addEventListener("visibilitychange",()=>{
  if(document.hidden){closeUpdates();setWsStatus("일시 중지");}
  else{lastSignal=0;automaticRefresh();connectUpdates();}
});
window.addEventListener("pagehide",closeUpdates);
if(desktopHost)setWsStatus("저장 관측 주기 조회");
connectUpdates();
// Independent fallback also enforces expiry/staleness during a stalled WS.
setInterval(()=>{
  if(expired||document.hidden)return;
  if(Date.now()-lastSignal>12000)automaticRefresh();
  if(!updateSocket&&updateTimer===null)connectUpdates();
},10000);

