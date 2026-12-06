"use strict";
const $=id=>document.getElementById(id);
const unified = window.AwqmUnified;
const desktopHost = unified?.desktop === true;
const hostFetch = (...args) => desktopHost ? unified.localResponse(...args) : fetch(...args);
const boardView = v => ["overview","noc"].includes(v);
const listView = v => v==="incidents";
let overviewData=null, trendHours=1, lastFocus=null;
const viewContext = new Map();
const deviceSection = v => desktopHost && ["observations","settings","operations"].includes(v);
let boardFilters={}, overviewError="", refreshPaused=false, trendCache=null;
function scopeParams(fields) {
  return new URLSearchParams(Object.entries(fields).filter(([,value])=>value));
}
const names={noc:"NOC 상황판",incidents:"장애 관리",observations:"실시간 관측",settings:"장비 설정",operations:"운영 설정",overview:"종합 현황",admin:"운영 관리",results:"통합 검색 결과",interest:"관심 대상"};
let view="overview",page=1,snapshot=null,selected=null,busy=false,revision=0,expired=false,sessionGeneration=0;
let updateSocket=null,updateTimer=null,lastSignal=0,lastAutomatic=0,lastPublication=null;
let publicationTimer=null,publicationPending=false;
const desktopDetail = desktopHost ? new URLSearchParams(location.hash.slice(1)).get("detail") : null;
const detailRoute=/^(radio|incident|client)\/([0-9a-f]{32})$/.exec(desktopDetail || location.hash.slice(1));
const kst=t=>t==null?"미확인":new Date(t*1000).toLocaleString("ko-KR",{timeZone:"Asia/Seoul"});
function el(tag,value,cls){const n=document.createElement(tag);if(value!=null)n.textContent=String(value);if(cls)n.className=cls;return n;}
function table(headers,rows){const wrap=el("div",null,"table-wrap"),t=el("table"),head=el("thead"),tr=el("tr");for(const h of headers)tr.append(el("th",h));head.append(tr);t.append(head);const b=el("tbody");for(const row of rows){const r=el("tr");for(const value of row){const c=el("td");if(value instanceof Node)c.append(value);else c.textContent=value??"미확인";r.append(c);}b.append(r);}t.append(b);wrap.append(t);return wrap;}
function radioBoundaryLabel(value){
  const labels={not_assessed:"비교 미평가",reported_decrease:"보고 카운터 감소 · 비교 보류",
    reported_reset_increase:"보고 Radio reset 증가 · 비교 보류",
    no_boundary_observed:"비교 대상 보고값에서 경계 미관측"};
  if(value===undefined)value="not_assessed";
  if(typeof value!=="string"||!Object.hasOwn(labels,value))throw Error("invalid Radio boundary hint");
  return "카운터 경계 참고: "+labels[value]+" (실제 Epoch 미검증)";
}
function portBoundaryLabel(value){
  const labels={not_assessed:"비교 미평가",reported_decrease:"보고 포트 카운터 감소 · 비교 보류",
    reported_port_context_changed:"보고 포트 문맥 변경 · 비교 보류",
    no_boundary_observed:"비교 대상 포트 보고값에서 경계 미관측"};
  if(value===undefined)value="not_assessed";
  if(typeof value!=="string"||!Object.hasOwn(labels,value))throw Error("invalid port boundary hint");
  return "포트 카운터 경계 참고: "+labels[value]+" (실제 Epoch 미검증)";
}
function metric(n,v){const b=el("div",null,"kpi");b.append(el("span",n),el("strong",v??"미확인"));return b;}
function notice(s){$("notice").textContent=s;}
function invalidate(){if(obsHubState?.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}for(const id of ["inventory-ip","inventory-group"]){const field=$(id);if(field){field.value="";field.disabled=true;}}sessionGeneration++;interestSyncSeq++;knownServerUnloaded=0;interestTargets.clear();$("interest-open").disabled=true;if($("topbar-diagnostics"))$("topbar-diagnostics").disabled=true;if($("clear-global-wlc"))$("clear-global-wlc").hidden=true;if($("global-search-advanced"))$("global-search-advanced").open=false;expired=true;closeUpdates();setWsStatus("세션 만료");snapshot=null;selected=null;incidentPanel=null;submittedSearch="";submittedFilters={controller:"",band:"",radioFreshness:"",radioRisk:"",incidentStatus:""};refreshSearchClients=null;for(const id of ["search","global-query","global-wlc","global-band","global-radio-freshness","global-radio-risk","global-incident-status"]){$(id).value="";$(id).disabled=true;}document.body.classList.remove("detail-page");$("content").replaceChildren(el("p","인증 만료. 새로고침 후 다시 로그인하세요."));$("detail").hidden=true;$("detailBody").replaceChildren();notice("인증 세션 만료");}
async function request(path){const r=await hostFetch(path,{cache:"no-store"});if(r.status===401){invalidate();throw Error("expired");}if(!r.ok)throw Object.assign(Error("unavailable"),{status:r.status});return r.json();}
function neighborPanel(r){
  const panel=el("section");panel.append(el("h3","RF Neighbor 관측"),el("p","논리적 RF 관계 · 물리 위치 또는 실제 간섭 원인 확정 아님"));
  const b=el("button","저장된 Neighbor 관측 조회"),out=el("div");b.addEventListener("click",async()=>{
    const wanted=selected;if(!wanted||expired)return;b.disabled=true;
    try{
      const d=await request("/api/neighbors?"+new URLSearchParams({id:r.id}));
      if(selected!==wanted||expired)return;
      out.replaceChildren(el("p",!d.enabled?"RF Neighbor 수집 비활성 · 별도 현장 검증 필요":!d.available?"현재 유효한 Neighbor 관측 없음":"관측 "+kst(d.observed_at)+" · "+d.rows.length+"건"+(d.truncated?" · 조회 상한 도달":"")));
      if(d.rows.length){
        const labels={same_block:"동일 블록",overlapping_block:"중첩",disjoint:"비중첩",different_band:"다른 대역",unknown:"미확인"};
        out.append(table(["이웃 AP","대역","채널","폭 MHz","SNR","탐지 방식","OTA 관측 시각","채널 관계","원인 후보"],d.rows.map(x=>[x.ap_name||"미등록 관측 "+x.neighbor_id.slice(0,8),x.band,x.channel,x.width,x.snr,x.discovery,kst(x.neighbor_at),labels[x.relation]||x.relation,candidateLabels[x.candidate]||"미확인"])));
      }
    }catch(e){if(!expired&&selected===wanted)out.textContent="현재 Neighbor 조회 불가";}
    finally{b.disabled=false;}
  });panel.append(b,out);return panel;
}


const manualAttempts=new Map();
const jobLabels={queued:"접수 완료 · 대기",deferred:"보호 정책 대기",running:"CLI 조회 중",completed:"CLI 조회 완료",failed:"조회 실패",cancelled:"예약 취소",expired:"예약 만료",skipped:"조회 불가",receipt_unavailable:"결과 확인 불가"};
const jobReasons={dispatch_context_changed:"실행 직전 대상·승인·부하 상태 변경",restart_context_lost:"서비스 재시작 후 예약 문맥 만료",interrupted_outcome_unknown:"중단된 작업의 결과 미확인",approval_changed:"승인 문맥 변경",collection_paused:"수집 일시정지",maintenance_context_changed:"점검 전 예약 종료",service_instance_changed:"서비스 인스턴스 변경 · 새로고침 필요",manual_detail_disabled:"수동 조사 비활성",current_attested_congestion_required:"현재 검증된 지속 혼잡 Radio 필요",observation_unavailable:"현재 관측 확인 불가",client_attestation_unavailable:"단말 지표 검증 필요",command_unavailable:"지원하지 않는 조회 명령",controller_ap_queue_full:"WLC 대기열 가득 참",ap_cooldown:"동일 AP 재조회 대기",queue_not_accepted:"예약 접수 불가",shared_job_not_cancellable:"공유 예약은 취소할 수 없음",receipt_capacity_reached:"접수 이력 상한 도달",service_stopping:"서비스 종료 중"};
async function jobPost(action,data){
  const csrf=document.querySelector("input[name=csrf]").value;
  const r=await hostFetch("/api/manual-jobs/"+action,{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},body:new URLSearchParams({...data,csrf}),cache:"no-store"});
  if(r.status===401){invalidate();throw Error("expired");}
  if(r.status===409){const d=await r.json();return {rejected:true,error:d.error};}
  if(!r.ok)throw Error("unconfirmed");
  return r.json();
}
function jobsPanel(r=null){
  const panel=el("section",null,"manual-jobs-panel"),out=el("div"),message=el("p"),refresh=el("button","내 예약 현황 조회"),reserve=el("button","Client Table 정밀 조회 예약");
  let epoch=null,busy=false;
  function show(result){return (jobLabels[result.status]||result.status)+(result.joined?" · 기존 작업 연결":"")+(result.queue_position?" · 상세 대기 순서 "+result.queue_position:"")+(result.reason?" · "+(jobReasons[result.reason]||result.reason):"");}
  async function load(){
    if(busy||expired)return;
    busy=true;refresh.disabled=true;reserve.disabled=true;
    try{
      const d=await request("/api/manual-jobs");
      if(expired||!panel.isConnected)return;
      epoch=d.epoch;
      out.replaceChildren(el("p",d.enabled?"내 예약 이력 "+d.total+"건 · CLI 완료는 분석 성공과 별개":"수동 예약 비활성"));
      if(d.enabled&&d.rows.length){
        out.append(table(["AP","WLC","예약 ID","상태","접수 시각","취소"],d.rows.map(x=>{
          const b=el("button","예약 취소");b.disabled=!x.can_cancel;
          b.addEventListener("click",async()=>{b.disabled=true;
            try{const result=await jobPost("cancel",{epoch:d.epoch,receipt_id:x.receipt_id});
              message.textContent=result.rejected?(jobReasons[result.error]||result.error):show(result);await load();}
            catch(e){if(!expired)message.textContent="취소 결과 미확인 · 예약 현황 재조회";}
            finally{b.disabled=!x.can_cancel;}
          });return [x.ap_name,x.controller,x.receipt_id,show(x),kst(x.accepted_at),b];
        })));
      }
      reserve.disabled=!d.enabled||!r;
    }catch(e){if(!expired&&panel.isConnected)out.textContent="예약 현황 확인 불가";}
    finally{busy=false;refresh.disabled=false;}
  }
  reserve.disabled=true;
  reserve.addEventListener("click",async()=>{
    if(!r||!epoch||busy||expired)return;
    let attempt=manualAttempts.get(r.id);
    if(attempt&&attempt.epoch!==epoch){
      message.textContent="서비스가 재시작되었습니다. 이전 예약은 재실행하지 않습니다. 새로고침 후 새 예약을 선택하세요.";return;
    }
    if(!attempt){
      if(manualAttempts.size>=100){message.textContent="미확인 요청 상한 · 예약 현황 확인 필요";return;}
      attempt={epoch,request_id:crypto.randomUUID()};manualAttempts.set(r.id,attempt);
    }
    reserve.disabled=true;refresh.disabled=true;busy=true;
    try{
      const d=await jobPost("reserve",{...attempt,id:r.id});
      if(expired||!panel.isConnected)return;
      if(d.rejected){message.textContent=jobReasons[d.error]||d.error;if(d.error!=="service_instance_changed")manualAttempts.delete(r.id);}
      else{message.textContent=show(d)+" · 접수 ID "+d.receipt_id;manualAttempts.delete(r.id);}
    }catch(e){if(!expired)message.textContent="접수 여부 미확인 · 같은 버튼 재시도는 동일 요청 ID 사용. 현황을 확인하세요.";}
    finally{busy=false;refresh.disabled=false;if(!expired){reserve.disabled=false;await load();}}
  });
  refresh.addEventListener("click",load);
  panel.append(el("h3","정밀 조사 예약"),el("p","현재 검증된 지속 혼잡 AP 대상 · 기존 수집과 동일한 보호 정책 적용 · 재시작 시 재실행하지 않음"));
  if(r)panel.append(reserve);
  panel.append(refresh,message,out);
  // The initial GET only reads receipts, never submits an investigation.
  panel._reload=load;
  queueMicrotask(load);
  return panel;
}

function historyChart(report){
  const box=el("section",null,"history-chart");box.append(el("h3","채널 사용률·간섭률 추세"));
  const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg");
  svg.setAttribute("viewBox","0 0 800 220");svg.setAttribute("role","img");svg.setAttribute("aria-label","관측 시각별 사용률과 간섭률. 결측 구간은 선을 잇지 않습니다.");
  function shape(tag,attrs,label){const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,String(v));if(label!=null)n.textContent=label;svg.append(n);return n;}
  for(const p of [0,25,50,75,100]){
    const y=190-p*1.7;shape("line",{x1:44,x2:788,y1:y,y2:y,class:"chart-grid"});
    shape("text",{x:34,y:y+4,"text-anchor":"end",class:"chart-text"},p+"%");
  }
  const raw=report.resolution==="raw",tf=raw?"observed_at":"bucket";
  const gap=raw?360:report.resolution==="5m"?300:3600;
  for(const [key,cls] of [[raw?"utilization":"utilization_avg","chart-util"],[raw?"interference":"interference_avg","chart-interf"]]){
    let path="",dots="",prev=null;
    for(const row of report.rows){
      const t=row[tf],value=row[key];
      if(!Number.isFinite(t)||!Number.isFinite(value)||value<0||value>100){prev=null;continue;}
      const x=44+744*(t-report.start)/(report.end-report.start),y=190-1.7*value;
      const join=prev&&t>prev.t&&t-prev.t<=gap&&prev.context===row.context_id;
      path+=(join?"L":"M")+x.toFixed(2)+","+y.toFixed(2)+" ";
      if(!join)dots+="M"+x.toFixed(2)+","+y.toFixed(2)+" l0.6,0 ";
      prev={t,context:row.context_id};
    }
    shape("path",{d:path,fill:"none",class:cls,"stroke-width":1.6,"stroke-linejoin":"round"});
    // Render all isolated observations in a single SVG path.
    shape("path",{d:dots,fill:"none",class:cls,"stroke-width":3,"stroke-linecap":"round"});
  }
  shape("text",{x:44,y:213,class:"chart-text"},kst(report.start));
  shape("text",{x:788,y:213,"text-anchor":"end",class:"chart-text"},kst(report.end));
  const legend=el("div",null,"history-legend");legend.append(el("span","● 사용률","legend-util"),el("span","● 간섭률","legend-interf"));
  box.append(svg,legend,el("p","조회 범위의 실제 저장 관측만 표시합니다. 빈 구간은 미수집·미집계·보존기간 만료 등일 수 있으며 정상 상태로 해석하지 않습니다."));
  return box;
}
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
function physicalApPanel(r,expectedGroup=null){
  const panel=el("section",null,"physical-ap-panel"),out=el("div"),button=el("button","동일 물리 AP Radio 조회");
  panel.append(el("h3","동일 물리 AP의 Radio"),el("p","저장된 식별 관계 기준 · 이름/IP로 합치지 않음 · AP Up/Down 및 전체 Radio 수 확정 아님"),button,out);
  let serial=0;
  async function load(page){
    const wanted=selected,attempt=++serial;
    if(!wanted||wanted.id!==r.id||expired)return;
    button.disabled=true;out.replaceChildren(el("p","조회 중"));
    try{
      const value=await request("/api/ap-radios?"+new URLSearchParams({id:r.id,page:String(page)}));
      if(expired||selected!==wanted||attempt!==serial)return;
      out.replaceChildren();
      if(!value.identity_available||!interestKey("aps",value.group_id)||(expectedGroup!==null&&value.group_id!==expectedGroup)){
        out.append(el("p","물리 AP 식별 관계 미확인 · 다른 Radio와 통합하지 않습니다."));
        return;
      }
      out.append(el("p",value.total+"개 저장 Radio · 조회 시점 기준"+(value.available?"":" · 현재 수집 확인 불가")));
      if(expectedGroup===null)out.append(interestButton("aps",{id:value.group_id,anchor:r.id,ap_name:r.ap_name}));
      if(value.rows.length)out.append(table(["AP 관측 이름","WLC","대역","채널","관측 시각 KST","관측 상태","품질 검증","품질 점수","Radio 상세"],value.rows.map(row=>{
        let control;
        if(row.id===r.id)control=el("span","선택한 Radio");
        else if(detailRoute){control=el("a","Radio 상세");control.href="/#radio/"+row.id;}
        else{control=el("button","Radio 상세");control.addEventListener("click",()=>openRadio(row.id));}
        const obsLabel=unified?.radioObservationText?unified.radioObservationText(row):(row.freshness==="observed"?"최근 관측":"오래됨 / 확인 불가");
        const attLabel=unified?.radioAttestationText?unified.radioAttestationText(row):(row.quality==="local_operator_attested"?"현장 승인 평가":"현장 미승인");
        return [row.ap_name,row.controller,row.band,row.channel,kst(row.observed_at),
          obsLabel,attLabel,row.quality_score??"미검증",control];
      })));
      const pages=Math.max(1,Math.ceil(value.total/value.size));
      if(pages>1||page>1){
        const controls=el("div",null,"pager"),prev=el("button","이전"),next=el("button","다음");
        prev.disabled=page<=1;next.disabled=page>=pages;
        prev.onclick=()=>load(page-1);next.onclick=()=>load(page+1);
        controls.append(prev,el("span",page+" / "+pages),next);out.append(controls);
      }
    }catch(e){if(!expired&&selected===wanted&&attempt===serial)out.replaceChildren(el("p","동일 AP 관측을 조회할 수 없습니다."));}
    finally{if(attempt===serial)button.disabled=false;}
  }
  button.addEventListener("click",()=>load(1));return panel;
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
  if(obsHubState.returnToAp && !detailRoute){
    const backToken=obsHubState.returnToAp;
    const backBtn=el("button","물리 AP 상세로 돌아가기");
    backBtn.id="obs-back-to-ap";
    backBtn.addEventListener("click",()=>openApDetail(backToken));
    d.append(backBtn);
  }
  const measures=el("div",null,"kpis");
  measures.append(metric("채널",r.channel),metric("사용률 %",r.utilization),metric("간섭률 %",r.interference),metric("Noise Floor dBm",r.noise));
  const obsText=unified?.radioObservationText?unified.radioObservationText(r):(r.freshness==="observed"?"최근 관측":"오래됨 / 확인 불가");
  const attText=unified?.radioAttestationText?unified.radioAttestationText(r):(r.quality==="local_operator_attested"?"현장 승인 평가":"현장 미승인");
  d.append(el("p",(r.controller || "WLC 미확인")+" · "+kst(r.observed_at)+" KST · 관측: "+obsText+" · 검증: "+attText),measures);
  if(r.observation_attention){
    const oaText=unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status;
    d.append(el("p","관측 기반 기준선 참고: "+oaText+" · 기준선(사용률 50/75%, 간섭률 10/30%, NF >-90/>-80 dBm) · 현장 미검증 참고 (정식 품질 평가·장애 이력과 별개)"));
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
  d.append(detailLink("radio",r.id),...(detailRoute?[]:[interestButton("radios",r),manualBtn]),el("p","AP 앵커 관측 (상세 화면을 연 시점의 자료, 현재 상태 보장 아님)"));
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
    const inspect=el("button","연결된 장애 이력 열기");
    inspect.addEventListener("click",()=>{if(!detailRoute){incidentsHubState.tab="history";navigate("incidents");}openIncident(r.incident_id);});d.append(inspect);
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
async function loadIncidents(targetEl=null){
  const rev=++incidentVersion,out=targetEl||$("incidents-history-host")||(typeof incidentsHubState==="undefined"?$("content"):null);if(!out||!listView(view)||expired)return;
  const end=Math.floor(Date.now()/1000)+1,start=Math.max(0,end-365*86400);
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
    const manualBtn=detailRoute?null:el("button","이 단말 수동 조사");
    if(manualBtn)manualBtn.addEventListener("click",()=>openManualInvestigation({kind:"client",id,label:"임시 단말 "+id.slice(0,16)+" ("+row.ap_name+")"}));
    out.replaceChildren(el("h3","임시 단말 "+row.id),detailLink("client",id),reload,...(detailRoute?[]:[interestButton("clients",row),manualBtn]),
      el("p","Health와 ACK SNR로 계산한 부분 점수입니다. 성공 프레임 재시도율은 승인된 Station Stats 구간의 관측값입니다."),
      table(["항목","관측값"],fields));
    setTimeout(()=>{if(!expired&&selected===ticket)openClient(id);},row.refresh_after*1000);
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","현재 승인된 단말 관측을 조회할 수 없습니다."),reload,detailLink("client",id));
  }
}

function clusterPanel(d){
  const c=el("section");c.append(el("h3","WLC 클러스터 관측"));
  if(!d){c.append(el("p","클러스터 관측 자료 미확인"));return c;}
  c.append(el("p","대표 조회 "+d.representative+" · 멤버십 수집 "+d.membership_sources+" / "+d.expected+" · 현장 검증 전 · 장비 Down/Hang 판단 아님"));
  const labels={connected_observed:"연결 교차 관측",self_only:"자체 관측",time_unaligned:"시각 불일치 · 교차 확인 보류",peer_disagreement:"Peer 상태 상충",peer_issue_observed:"Peer 이상 관측",self_issue_observed:"자체 이상 관측",peer_only:"Peer 관측만 있음",unknown:"미확인"};
  const m=Object.fromEntries(["ap","client"].map(k=>[k,new Map(d.load[k].rows.map(r=>[r.controller,r]))]));
  c.append(el("p","자체 관측과 30초 이내 Peer 관측만 교차 비교합니다. 시각 차이가 큰 개별 Peer 관측은 아래 링크에 유지됩니다."));
  c.append(table(["WLC","CPU %","멤버십","동시 Peer / 전체","Role","Active AP","Standby AP","Active Client","Standby Client"],d.nodes.map(r=>[r.controller,r.cpu,labels[r.state]||r.state,(r.aligned_peer_observations??"미확인")+" / "+r.peer_observations,r.role,m.ap.get(r.controller)?.active,m.ap.get(r.controller)?.standby,m.client.get(r.controller)?.active,m.client.get(r.controller)?.standby])));
  c.append(el("h3","AP Standby / UAC DB 관측"),el("p","현재 AP와 일치하는 양성 관측 수입니다. 미관측은 장애·Standby 미구성으로 확정하지 않습니다."),table(["WLC","Standby 관측/일치","UAC AP DB 관측/일치","Standby 시각","UAC DB 시각"],d.nodes.map(r=>{const a=r.ap_anchors?.standby,u=r.ap_anchors?.uac_database;const count=x=>x?.status==="observed"?x.total+" / "+x.matched:"미확인";return [r.controller,count(a),count(u),kst(a?.observed_at),kst(u?.observed_at)];})));
  c.append(el("h3","WLC 자원 관측"),el("p","메모리 보고 사용률과 Datapath CPU별 1초·4초 값은 서로 다른 지표입니다. 장비 장애나 RF 원인으로 확정하지 않습니다."));
  const resourceLabels={disabled:"비활성",unavailable:"미확인",withheld:"보호/검증 대기",stale:"오래된 관측",attestation_unavailable:"검증 만료/불일치",cpu_inventory_mismatch:"CPU 목록 불일치",parse_error:"출력 형식 불일치",permission_denied:"권한 없음",unsupported:"명령 미지원",transport_error:"통신 오류",observed:"최근 관측"};
  c.append(table(["WLC","메모리 보고 사용률 %","Free (Kb)","메모리 관측 시각","Datapath CPU 수","1초 최대 %","4초 최대 %","Datapath 관측 시각","수집 상태"],d.nodes.map(r=>{
    const m=r.resources?.memory,p=r.resources?.datapath;
    return [r.controller,m?.data?.reported_used_percent,m?.data?.free_kb,kst(m?.observed_at),p?.data?.cpu_count,p?.data?.max_1s_percent,p?.data?.max_4s_percent,kst(p?.observed_at),
      "Mem "+(resourceLabels[m?.status]||"미확인")+" / DP "+(resourceLabels[p?.status]||"미확인")];
  })));
  const cores=d.nodes.flatMap(r=>(r.resources?.datapath?.data?.rows||[]).map(x=>[r.controller,x.id,x.type,x.percent_1s,x.percent_4s]));
  if(cores.length){const detail=el("details");detail.append(el("summary","Datapath CPU별 상세 (64초 값 제외)"),table(["WLC","CPU ID","유형","1초 %","4초 %"],cores));c.append(detail);}
  const transition=d.transition_review;
  if(transition){
    c.append(el("h3","CL02 AAC 변경 및 RF 관측"),el("p","동일 물리 Radio의 이전·이후 관측 비교입니다. AAC 변경으로 Epoch가 다르면 원인 판정은 보류합니다. Failover 발생·서비스 영향·Counter 연속성을 확정하지 않습니다."));
    if(transition.status==="transition_observation"||transition.status==="comparison_observation"){
      c.append(el("p",`이전 ${kst(transition.prior_start)} ~ ${kst(transition.prior_end)} / 이후 ${kst(transition.current_start)} ~ ${kst(transition.current_end)}`));
      if(transition.status==="transition_observation")c.append(table(["이전 WLC","이후 WLC","물리 AP","Radio"],transition.rows.map(r=>[r.from,r.to,r.ap_count,r.radio_count])));
      else c.append(el("p","비교 기록 확보 · 해당 신규 위험 AAC 변경 집단 미관측. 전체 정상 또는 원인 배제 아님."));
      const coverage=transition.comparison_coverage;
      if(coverage?.scope==="accepted_radio_records_only"){
        c.append(el("p","비교 범위: 두 구간의 유효 수집 기록만 집계합니다. 전체 AP/Radio 인벤토리 또는 수집 성공률이 아니며 한쪽에만 있는 기록은 Down/신규 접속을 뜻하지 않습니다. 구성 불일치·모호한 품질은 비교 대상에서 제외합니다."),
          table(["이전 기록","이후 기록","이전에만 기록","이후에만 기록","구성·시각 불일치","품질 모호","비교 가능"],[[
            coverage.prior_accepted_radio_count,coverage.current_accepted_radio_count,
            coverage.prior_only_radio_count,coverage.current_only_radio_count,
            coverage.incompatible_radio_count,coverage.ambiguous_radio_count,
            coverage.comparable_radio_count
          ]]));
      }
      const outcomes=transition.comparison_outcomes;
      if(outcomes?.aac_changed&&outcomes?.aac_unchanged){
        c.append(el("p","비교 가능한 Radio의 관측 상태 조합입니다. AAC 변경/유지별 이전·이후 명시적 정상/위험 관측만 분리 집계하며 장애 발생·정상화·서비스 복구를 확정하지 않습니다."),
          table(["AAC 관측","정상 → 정상","정상 → 위험","위험 → 정상","위험 → 위험"],[["변경",outcomes.aac_changed],["유지",outcomes.aac_unchanged]].map(([label,r])=>[label,r.normal_to_normal,r.normal_to_risk,r.risk_to_normal,r.risk_to_risk])));
      }
      if(Array.isArray(transition.directional_outcomes)&&transition.directional_outcomes.length){
        c.append(el("p","WLC 방향별 비교 가능 Radio. 같은 WLC는 AAC 유지 관측이며 지속 연결을 증명하지 않습니다. 표에 없는 방향은 비교 가능한 관측 미확보이며 전체 이동 건수 또는 정상화 판정이 아닙니다."),
          table(["이전 WLC","이후 WLC","비교 Radio","정상 → 정상","정상 → 위험","위험 → 정상","위험 → 위험"],transition.directional_outcomes.map(r=>[
            r.from,r.to,r.radio_count,r.normal_to_normal,r.normal_to_risk,r.risk_to_normal,r.risk_to_risk
          ])));
      }
      if(Array.isArray(transition.gauge_comparisons)&&transition.gauge_comparisons.length){
        const range=(r)=>r&&Number.isFinite(r.min)&&Number.isFinite(r.max)?(r.min===r.max?String(r.min):r.min+" ~ "+r.max):"미확인";
        const comparisons=transition.gauge_comparisons;
        c.append(el("p","동일 변경 Radio 집단의 단계별 측정 범위 (최소~최대). 전체 AP 평균 또는 Counter 증가량이 아니며 원인·서비스 영향을 확정하지 않습니다."),
          table(["이전 WLC","이후 WLC","Radio","관측 단계","사용률 %","간섭률 %","Noise dBm"],comparisons.flatMap(r=>[
            [r.from,r.to,r.radio_count,"이전",range(r.prior?.utilization),range(r.prior?.interference),range(r.prior?.noise)],
            [r.from,r.to,r.radio_count,"이후",range(r.current?.utilization),range(r.current?.interference),range(r.current?.noise)]
          ])));
      }
      if(Array.isArray(transition.comparison_context)&&transition.comparison_context.length){
        c.append(el("p","별도 비교 관측: 이전 정책 정상이고 물리 Radio·채널·모드가 일치한 대상만 집계합니다. 0은 해당 조건의 관측 건수이며 전체 장비 정상·원인 배제 또는 전체 모집단 비율을 뜻하지 않습니다."),
          table(["이전 WLC","이후 WLC","이동 후 정상 관측","이전 WLC 잔류 정상 / 위험","이후 WLC 잔류 정상 / 위험"],transition.comparison_context.map(r=>[
            r.from,r.to,r.moved_normal_radio_count,
            r.source_unchanged_normal_radio_count+" / "+r.source_unchanged_risk_radio_count,
            r.destination_unchanged_normal_radio_count+" / "+r.destination_unchanged_risk_radio_count
          ])));
      }
      if(Array.isArray(transition.prior_risk_context)&&transition.prior_risk_context.length){
        c.append(el("p","이전부터 위험이 관측된 동일 방향 이동 Radio (별도 반대 근거). 이후 정상 관측은 RF 장애 정상화 또는 서비스 복구 판정이 아닙니다. 0은 해당 조건의 관측 건수이며 전체 모집단이 아닙니다."),
          table(["이전 WLC","이후 WLC","이전 위험 → 이후 위험","이전 위험 → 이후 정상"],transition.prior_risk_context.map(r=>[
            r.from,r.to,r.moved_prior_risk_current_risk_radio_count,r.moved_prior_risk_current_normal_radio_count
          ])));
      }
      const membership=transition.membership_context;
      if(membership?.status==="observed"){
        c.append(el("p",`별도 C03 멤버십 참고 관측 (현장 미검증): 이전 ${kst(membership.prior_start)} ~ ${kst(membership.prior_end)} / 이후 ${kst(membership.current_start)} ~ ${kst(membership.current_end)}. 자체·방향별 Peer 상태 ${membership.directional_observations}개 중 변경 ${membership.changed_observations}개, 이전 / 이후 자체·Peer 불일치 ${membership.prior_peer_self_disagreements} / ${membership.current_peer_self_disagreements}개, 새 불일치 ${membership.new_peer_self_disagreements}개, 이후 불일치 미관측 ${membership.ceased_peer_self_disagreements}개, 지속 불일치 ${membership.persistent_peer_self_disagreements}개. 불일치가 사라져도 복구를 뜻하지 않으며 변경이 없어도 Failover 배제 불가.`));
      }else if(membership){c.append(el("p","C03 멤버십 비교 제한: "+(membership.reason==="membership_observation_changed"?"같은 구간의 관측 변경":"전체 WLC의 정합한 별도 관측 필요")));}
    }else{
      const labels={complete_cluster_required:"전체 클러스터 관측 필요",matching_attestation_required:"동일 승인·연결 필요",time_unaligned:"시각 불일치",radio_observation_unusable:"Radio 관측 상충 또는 한도 초과",window_replay_or_overlap:"이전·중첩 관측 또는 시계 역행 · 새 관측 구간 필요",new_window_required:"새 비교 관측 필요",no_matched_change_observed:"해당 변경 미관측",stale_or_paused:"관측 만료/정지"};
      c.append(el("p",labels[transition.reason]||"미확인"));
    }
  }
  const reviews=d.nodes.filter(r=>r.load_review);
  if(reviews.length){
    const reasons={current_connection_required:"현재 연결 확인 필요",matching_attestation_required:"동일 승인·연결 근거 필요",resource_evidence_required:"유효 자원 근거 필요",resource_observation_conflict:"자원 관측값 상충 · 새 관측 쌍 대기",radio_observation_unusable:"Radio 관측 상충·재사용 또는 비교 한도 초과 · 새 관측 대기",time_unaligned:"시각 불일치",cpu_screen_not_met:"CPU 검토 기준 미충족",distinct_persistent_aps_required:"서로 다른 지속 위험 AP 2대 이상 필요",stale_or_paused:"관측 만료/정지"};
    c.append(el("h3","CL01 컨트롤러 부하 검토 후보"),el("p","동일 30초 구간의 CPU 70% 이상, 승인된 Datapath 관측 및 서로 다른 AP 2대 이상의 지속 RF 위험이 함께 관측된 경우입니다. 낮은 신뢰도 검토 후보입니다. 같은 시각에 다른 AP에서 관측한 정상 Radio는 제한적인 반대 근거이며 AP 전체 정상 또는 WLC 원인 배제를 뜻하지 않습니다. 미관측은 반대 근거 부재 확정이 아닙니다. 동일 승인·연결에서 최초 기록된 RF 위험보다 5~15분 이전의 CPU/Datapath 관측 쌍이 있으면 표시합니다. 이전 자원 쌍과 동일 30초 범위의 관측에서 현재 위험 Radio 전체의 물리 구성·Epoch가 일치하면 이전 RF 위험 및 정책 정상 관측 개수를 함께 표시합니다. 미확인은 정상으로 처리하지 않습니다. 동일 후보의 각 Radio가 명시적으로 RESOLVED 된 마지막 시점 이후 5분 이내의 동일 문맥 자원·Radio 비교는 별도로 표시합니다. 비교는 5분 연속 정상이나 서비스 복구 증명이 아닙니다. Datapath 장애 임계치·인과관계·서비스 영향은 미확인입니다."),table(["WLC","검토 상태","CPU %","CPU 시각","DP 1초 / 4초 최대 %","DP 시각","위험 AP / Radio","Radio 시각","다른 AP / 정상 관측 Radio","이전 자원 관측 (CPU / DP 1초·4초 %)","동일 Radio 이전 RF 비교"],reviews.map(r=>{const v=r.load_review;return [r.controller,v.status==="review_candidate"?"CL01 · 낮음 · 미확정":v.status==="recovery_observation"?"복구 후 관측 · 원인 미확정":reasons[v.reason]||"미확인",v.cpu_percent,kst(v.cpu_at),v.status==="review_candidate"?v.datapath_max_1s_percent+" / "+v.datapath_max_4s_percent:null,kst(v.datapath_at),v.status==="review_candidate"?v.ap_count+" / "+v.radio_count:null,kst(v.radio_at),v.counter_evidence?.status==="observed"?v.counter_evidence.other_ap_count+" / "+v.counter_evidence.normal_radio_count:v.status==="review_candidate"?"미관측":null,v.baseline_observation?`${v.baseline_observation.cpu_percent} / ${v.baseline_observation.datapath_max_1s_percent}·${v.baseline_observation.datapath_max_4s_percent} · CPU ${kst(v.baseline_observation.cpu_at)} · DP ${kst(v.baseline_observation.datapath_at)} · 최초 RF 위험 ${kst(v.baseline_observation.risk_first_at)}`:v.status==="review_candidate"?"이전 비교 제한":null,v.rf_baseline_observation?`${kst(v.rf_baseline_observation.radio_at)} · 동일 Radio ${v.rf_baseline_observation.radio_count} · 이전 위험 ${v.rf_baseline_observation.prior_positive_risk_radio_count} / 정책 정상 ${v.rf_baseline_observation.prior_policy_normal_radio_count} · 현재 위험 ${v.rf_baseline_observation.current_positive_risk_radio_count}`:v.status==="review_candidate"?"동일 Radio 이전 RF 비교 제한":null];})));
    const common=reviews.filter(r=>r.load_review.status==="review_candidate"&&r.load_review.common_incident_review);
    if(common.length){
      c.append(el("h3","공통 Incident 쌍 검토"),el("p","CL01 자원 관측과 양방향 직접 RF 관계·채널 중첩·동시 관측이 모두 정합한 기존 Incident 쌍만 표시합니다. 낮은 신뢰도 참고이며 상위 Incident 생성·병합·서비스 영향 확정은 하지 않습니다."));
      for(const r of common){
        const v=r.load_review.common_incident_review;
        if(v.status==="review_pairs"){
          c.append(el("p",r.controller+" · 검토 쌍 "+v.pairs.length+"개"),table(
            ["기존 Incident 1","기존 Incident 2","RF 후보","중첩 MHz","공통 관측 구간"],
            v.pairs.map(p=>[...p.incident_ids,p.rf_candidate,p.overlap_mhz,kst(p.window_start)+" ~ "+kst(p.window_end)])));
          const preview=v.capture_preview;
          if(preview?.status==="checked"){
            c.append(el("p",`상위 Incident 저장 사전검토 (${kst(preview.evaluated_at)}) · 신규 근거 충족 ${preview.eligible_new_groups} / 기존 집단 일치 ${preview.existing_groups} / 보류 ${preview.withheld_groups} (검토 집단 ${preview.group_count}개). 해당 시각의 읽기 전용 검사이며 실제 생성·보존 승인 또는 현재 상태 확정이 아닙니다.`));
          }
          const g=v.group_review;
          if(g){
            c.append(el("p","상위 Incident 검토 집단 "+g.groups.length+"개 · 연결 근거 불완전 또는 공통 시간 불일치로 보류된 집단 "+g.withheld_components+"개. 모든 구성원 간 직접 근거 필요; 연쇄 연결만으로 그룹화하지 않습니다."));
            if(g.groups.length)c.append(table(["검토 대상 기존 Incident","직접 검증 쌍","공통 관측 구간"],
              g.groups.map(p=>[p.incident_ids.join(" / "),p.pair_count,kst(p.window_start)+" ~ "+kst(p.window_end)])));
          }
        }else c.append(el("p",r.controller+" · "+(v.reason==="pair_capacity_exceeded"?"검토 한도 초과":v.reason==="stale_or_paused"?"관측 만료/정지":"공통 근거 부족 · 그룹 미판정")));
      }
    }
    const recovery=reviews.filter(r=>r.load_review.status==="recovery_observation");
    if(recovery.length)c.append(el("h3","CL01 동일 Radio 복구 후 비교"),table(
      ["WLC","RF 위험 관측","첫 RF RESOLVED 관측","마지막 RF RESOLVED 관측","복구 후 Radio 관측","동일 AP / Radio","위험 CPU / DP 1초·4초 %","복구 후 CPU / DP 1초·4초 %","복구 후 자원 시각"],
      recovery.map(r=>{const v=r.load_review,b=v.risk_observation;return [r.controller,kst(b.radio_at),
        kst(v.first_resolved_at),kst(v.resolved_at),kst(v.radio_at),v.ap_count+" / "+v.radio_count,
        b.cpu_percent+" / "+b.datapath_max_1s_percent+"·"+b.datapath_max_4s_percent,
        v.cpu_percent+" / "+v.datapath_max_1s_percent+"·"+v.datapath_max_4s_percent,
        "CPU "+kst(v.cpu_at)+" · DP "+kst(v.datapath_at)];})));
  }
  for(const [key,title] of [["ap","AP"],["client","Client"]]){
    const l=d.load[key],status={unknown:"미확인",time_unaligned:"Load·멤버십 시각 불일치",single_source:"단일 출처",crosschecked:"교차 확인",conflicting_observations:"관측값 상충"}[l.status]||l.status;
    c.append(el("p",title+" 전체 Active "+(l.active_total??"미확인")+" / Standby "+(l.standby_total??"미확인")+" · "+status+" · "+(l.source||"—")+" · Load "+kst(l.observed_at)+" · 멤버십 "+kst(l.membership_at)));
  }
  if(d.links.length)c.append(table(["관측 WLC","대상 WLC","연결 상태","연결 유형","시각"],d.links.map(r=>[r.from,r.to,r.state,r.link,kst(r.observed_at)])));
  return c;
}

function associationPanel(query="",filters={}){
  const panel=el("section"),out=el("div"),input=el("input"),button=el("button","접속 이력 조회"),pager=el("div",null,"pager");
  const network=el("input"),start=el("input"),end=el("input");
  network.maxLength=32;network.autocomplete="off";network.setAttribute("aria-label","정확한 SSID");
  start.type=end.type="datetime-local";
  const field=(name,control)=>{const label=el("label",name);label.append(control);return label;};
  let p=1,serial=0;
  input.placeholder="보호된 단말 ID (전체 조회는 공란)";input.maxLength=32;input.setAttribute("aria-label","보호된 단말 ID");
  async function load(){
    const attempt=++serial;
    pager.replaceChildren();out.replaceChildren(el("p","조회 중"));button.disabled=true;
    try{
      const instant=control=>control.value?String(Date.parse(control.value+"+09:00")/1000):"";
      const csrf=document.querySelector("input[name=csrf]").value;
      const response=await hostFetch("/api/association-history/search",{method:"POST",
        headers:{"Content-Type":"application/x-www-form-urlencoded"},cache:"no-store",
        body:new URLSearchParams({csrf,id:input.value.trim(),page:String(p),q:query,ssid:network.value,
          controller:filters.controller||"",band:filters.band||"",start:instant(start),end:instant(end)})});
      if(response.status===401){invalidate();return;}
      if(!response.ok)throw Error(response.status===400?"invalid":"unavailable");
      const d=await response.json();
      if(expired||!panel.isConnected||serial!==attempt)return;
      out.replaceChildren(el("p",d.enabled?"최근 관측 시각 기준 "+d.total+"건 · 최근 30일의 접속 관측":"이력 수집 비활성 또는 현장 승인 만료"));
      const uacLabels={positive_table_observation:"사용자 테이블에서 관측",unknown:"관측 자료 없음",
        conflict:"역할 관측 충돌",not_applicable_or_unverified:"터널 모드 미확인 또는 비대상"};
      if(d.rows.length)out.append(table(
        ["보호 ID","AP","대역","AAC","A-UAC 관측","S-UAC 관측","UAC 판정 상태","관측 유형","첫 관측","최근 관측"],
        d.rows.map(r=>[r.id,r.ap_name,r.band,r.aac,r.auac,r.suac,uacLabels[r.uac_status]||"판정 상태 미확인",
          ({first_observation:"첫 관측",after_observation_gap:"관측 공백 후",attachment_changed:"접속 위치 변경 관측",anchor_context_changed:"앵커 컨텍스트 변경",user_anchor_observation_changed:"UAC 관측 변경",metadata_changed:"메타데이터 변경",physical_mapping_unverified:"물리 AP·Radio 연결 미검증"})[r.event]||r.event,kst(r.first_at),kst(r.last_at)])));
      const prev=el("button","이전"),next=el("button","다음");
      prev.disabled=p<=1;next.disabled=p*d.size>=d.total;
      prev.addEventListener("click",()=>{p--;load();});next.addEventListener("click",()=>{p++;load();});
      pager.replaceChildren(prev,el("span",p+" / "+Math.max(1,Math.ceil(d.total/d.size))+" · "+d.total+"건"),next);
    }catch(e){if(!expired&&panel.isConnected&&attempt===serial)out.textContent=e.message==="invalid"?"최근 30일 이내의 시각 범위, 보호 ID 또는 SSID를 확인하세요.":"관리자 권한 필요 또는 이력 조회 불가";}
    finally{if(attempt===serial)button.disabled=false;}
  }
  button.addEventListener("click",()=>{p=1;load();});
  panel.setAttribute("aria-label","보호된 단말 접속 이력");
  panel.append(el("h3","보호된 단말 접속 이력"),el("p","관리자 전용 · 승인된 WLC의 접속 관측을 조회합니다. 시각을 비우면 최근 30일을 조회합니다."),
    field("보호된 단말 ID",input),field("정확한 SSID",network),field("시작 시각 KST",start),field("종료 시각 KST",end),button,out,pager);
  return panel;
}

// Explicit, historical-only aggregate CL02 read. No live scoring or SSH.
function cl02HistoryPanel(){
  const panel=el("section",null,"history-panel"),form=el("form",null,"pager"),
    period=el("select"),offset=el("input"),submit=el("button","CL02 이력 조회"),
    status=el("p"),out=el("div"),prev=el("button","CL02 이전"),next=el("button","CL02 다음");
  panel.id="cl02-history";status.setAttribute("role","status");
  period.setAttribute("aria-label","CL02 조회 기간");
  for(const [days,label] of [[1,"24시간"],[7,"7일"],[30,"30일"]]){
    const o=el("option",label);o.value=String(days);period.append(o);
  }
  offset.type="number";offset.min="0";offset.max="365";offset.step="1";offset.value="0";
  offset.required=true;offset.setAttribute("aria-label","CL02 종료 기준 며칠 전");
  submit.type="submit";prev.type=next.type="button";prev.disabled=next.disabled=true;
  let query=null,current=0,following=null,loading=false;
  const coverageFields=[["prior_accepted_radio_count","이전 수락"],["current_accepted_radio_count","이후 수락"],
    ["prior_only_radio_count","이전만"],["current_only_radio_count","이후만"],
    ["incompatible_radio_count","비호환"],["ambiguous_radio_count","모호"],["comparable_radio_count","비교 가능"]];
  const outcomeFields=[["normal_to_normal","정상→정상"],["normal_to_risk","정상→위험"],
    ["risk_to_normal","위험→정상"],["risk_to_risk","위험→위험"]];
  const validCount=v=>Number.isSafeInteger(v)&&v>=0&&v<=1000000;
  function reset(){
    query=null;current=0;following=null;prev.disabled=next.disabled=true;
    out.replaceChildren();status.textContent="";
  }
  function rowCells(r,scope,floor){
    const times=[r.prior_start,r.prior_end,r.current_start,r.current_end,r.captured_at];
    if(r.code!=="CL02"||!["transition_observation","comparison_observation"].includes(r.status)||
       r.scope!=="historical_observation_only"||r.verified!==false||
       r.cause_assessment!=="withheld_epoch_change"||r.service_impact!=="unverified"||
       times.some(t=>!Number.isSafeInteger(t)||t<0||t>253402300799)||
       !(times[0]<=times[1]&&times[1]<times[2]&&times[2]<=times[3]&&times[3]<=times[4])||
       r.current_end<Math.max(scope.start,floor)||r.current_end>=scope.end||
       r.comparison_coverage?.scope!=="accepted_radio_records_only")throw Error("invalid CL02 receipt");
    const c=r.comparison_coverage;
    if(coverageFields.some(([k])=>!validCount(c[k])))throw Error("invalid CL02 coverage");
    const shared=c.incompatible_radio_count+c.ambiguous_radio_count+c.comparable_radio_count;
    if(c.prior_accepted_radio_count!==shared+c.prior_only_radio_count||
       c.current_accepted_radio_count!==shared+c.current_only_radio_count)throw Error("invalid CL02 partition");
    const groups=["aac_changed","aac_unchanged"].map(k=>r.comparison_outcomes?.[k]);
    if(groups.some(g=>!g||outcomeFields.some(([k])=>!validCount(g[k])))||
       groups.reduce((sum,g)=>sum+outcomeFields.reduce((n,[k])=>n+g[k],0),0)!==c.comparable_radio_count)
      throw Error("invalid CL02 outcomes");
    const details=el("div");
    coverageFields.forEach(([k,label])=>details.append(el("div",label+": "+c[k])));
    const outcomes=groups.map(g=>{const cell=el("div");outcomeFields.forEach(([k,label])=>cell.append(el("div",label+": "+g[k])));return cell;});
    return [kst(r.captured_at),kst(r.prior_start)+" ~ "+kst(r.prior_end),
      kst(r.current_start)+" ~ "+kst(r.current_end),details,...outcomes,
      "과거 정책 관측 · 원인/서비스 영향 미검증"];
  }
  async function load(p){
    if(loading||expired||!query||!panel.isConnected)return;
    const scope=query;loading=true;current=0;following=null;out.replaceChildren();
    status.textContent="CL02 이력 조회 중";
    for(const x of [period,offset,submit,prev,next])x.disabled=true;
    try{
      const d=await request("/api/admin/cl02-history?"+new URLSearchParams({...scope,page:p,size:20}));
      if(expired||!panel.isConnected||query!==scope)return;
      if(typeof d.available!=="boolean"||d.scope!=="historical_observation_only"||
         d.time_basis!=="current_end"||d.snapshot!==false||d.page!==p||d.size!==20||
         d.disclosure_days!==365||!Number.isSafeInteger(d.disclosure_floor)||d.disclosure_floor<0||
         d.disclosure_limited!==(scope.start<d.disclosure_floor)||!Array.isArray(d.rows)||d.rows.length>20||
         !(d.next_page===null||(d.next_page===p+1&&d.rows.length===20))||
         (!d.available&&(d.rows.length||d.next_page!==null)))throw Error("invalid CL02 page");
      const rows=d.rows.map(r=>rowCells(r,scope,d.disclosure_floor));
      status.textContent="이후 관측 종료 시각 KST: "+kst(scope.start)+" ~ "+kst(scope.end)+
        " (종료 미포함) · 서버 기준 최근 365일 · 조회 허용 하한: "+kst(d.disclosure_floor)+
        " · 페이지 간 스냅샷 아님 (신규 기록으로 이동 가능) · "+p+" 페이지"+
        (d.disclosure_limited?" · 요청 기간이 조회 제한됨":"");
      if(!d.available){out.append(el("p","CL02 저장소 미확인 · 이력 없음으로 판단할 수 없습니다."));return;}
      if(rows.length)out.append(table(["기록 시각 KST","이전 관측 구간","이후 관측 구간","수락 Radio 비교 범위","AAC 변경","AAC 유지","검증 상태"],rows));
      else out.append(el("p","허용된 조회 범위에 표시 가능한 기록 없음 · 수집 누락 또는 장애 여부는 판단할 수 없습니다."));
      const exports=el("div",null,"pager");
      for(const fmt of ["csv","html"]){
        const a=el("a","CL02 "+fmt.toUpperCase()+" 페이지 다운로드");
        a.href="/api/admin/cl02-history."+fmt+"?"+new URLSearchParams({...scope,page:p,size:20});
        a.download="awqm-cl02-history-page."+fmt;queueReportDownload(a);exports.append(a);
      }
      out.append(el("p","다운로드는 같은 조회 조건과 페이지를 서버에서 다시 읽습니다. 신규 기록에 따라 화면과 다를 수 있으며 전체 이력 내보내기가 아닙니다."),exports);
      current=p;following=d.next_page;
    }catch(e){
      if(!expired&&panel.isConnected&&query===scope){out.replaceChildren();status.textContent="CL02 이력 조회 실패 · 관리자 권한 또는 저장 상태 확인 필요";}
    }finally{
      loading=false;
      if(!expired&&panel.isConnected&&query===scope){for(const x of [period,offset,submit])x.disabled=false;prev.disabled=current<=1;next.disabled=following===null;}
    }
  }
  for(const x of [period,offset])x.addEventListener("change",reset);
  offset.addEventListener("input",reset);
  form.addEventListener("submit",event=>{
    event.preventDefault();if(loading||expired)return;reset();
    const days=Number(period.value),ago=Number(offset.value);
    if(!offset.value||![1,7,30].includes(days)||!Number.isSafeInteger(ago)||ago<0||ago>365){status.textContent="조회 기간과 종료 기준을 확인하세요.";return;}
    const end=Math.floor(Date.now()/60000)*60-ago*86400;
    query={start:end-days*86400,end};load(1);
  });
  prev.addEventListener("click",()=>{if(current>1)load(current-1);});
  next.addEventListener("click",()=>{if(following!==null)load(following);});
  const offsetLabel=el("label","종료 기준 (며칠 전, 0=최근 완료 분) ");offsetLabel.append(offset);
  const periodLabel=el("label","조회 기간 ");periodLabel.append(period);
  form.append(periodLabel,offsetLabel,submit);
  const pager=el("div",null,"pager");pager.append(prev,next);
  panel.append(el("h3","CL02 클러스터 전환 비교 이력"),
    el("p","관리자 전용 · 수락된 Radio 집계의 과거 비교 근거입니다. 실제 서비스 장애/정상화, 현재 상태, 원인 확정 또는 전체 수집 완전성을 보장하지 않습니다. 조회 허용 기간은 보존 보장을 뜻하지 않습니다."),
    form,status,out,pager);
  return panel;
}

function selectedHistoryPanel(){
  const panel=el("section",null,"history-panel"),form=el("form",null,"pager"),
    out=el("div"),status=el("p"),controller=el("input"),command=el("select"),
    period=el("select"),submit=el("button","정밀 이력 조회"),next=el("button","다음 이력");
  panel.id="selected-history";status.setAttribute("role","status");
  controller.required=true;controller.maxLength=128;controller.autocomplete="off";
  controller.placeholder="등록된 WLC ID";controller.setAttribute("aria-label","이력 WLC ID");
  command.setAttribute("aria-label","정밀 이력 수집 항목");
  const labels={D03:"Radio 상세 통계",D04:"주변 채널 RF",D07:"AP 유선 포트",D08:"ARM 변경 이력"};
  const counts={D03:[["requested_radio","요청 Radio"],["observed_field_count","관측 필드"],["ignored_row_count","제외 행"]],
    D04:[["retained_channel_rows","저장 채널 행"],["reported_channel_rows","보고 채널 행"]],
    D07:[["retained_port_rows","저장 포트 행"]],
    D08:[["retained_event_rows","저장 이벤트 행"],["reported_event_rows","보고 이벤트 행"],["retained_interfaces","저장 인터페이스"]]};
  const radioFields=[
    ["reported_counters","radio_resets","Radio reset"],
    ["reported_counters","tx_timeouts","TX timeout"],
    ["reported_counters","rx_crc_errors","RX CRC error"],
    ["reported_busy_windows","channel_busy_1s_percent","채널 Busy 1초 %"],
    ["reported_busy_windows","channel_busy_4s_percent","채널 Busy 4초 %"],
    ["reported_busy_windows","channel_busy_64s_percent","채널 Busy 64초 %"]];
  function radioDetail(row){
    const detail=row.radio_detail;
    if(!detail)throw Error("missing Radio history detail");
    const cell=el("div");
    for(const [group,key,label] of radioFields){
      if(!detail[group]||!Object.hasOwn(detail[group],key))throw Error("invalid Radio history detail");
      const value=detail[group][key];
      if(value!==null&&(group==="reported_counters"?
          typeof value!=="string"||!/^[0-9]{1,20}$/.test(value):
          typeof value!=="number"||!Number.isFinite(value)||value<0||value>100))
        throw Error("invalid Radio history value");
      cell.append(el("div",label+": "+(value===null?"미확인":String(value))));
    }
    cell.append(el("p",radioBoundaryLabel(row.counter_boundary_hint)));
    return cell;
  }
  function rfDetail(row){
    const rows=row.rf_detail;
    if(!Array.isArray(rows)||!rows.length||rows.length>64||rows.length!==row.summary?.retained_channel_rows)
      throw Error("invalid RF history rows");
    const cell=el("details");
    cell.append(el("summary","채널 보고값 "+rows.length+"행"));
    const show=v=>v===null?"미확인":String(v);
    const counters=[["retry_raw","Retry"],["phy_error_raw","PHY error"],["mac_error_raw","MAC error"]];
    const utilFields=[["channel_utilization","채널"],["rx","RX"],["tx","TX"],["extension_channel_utilization","확장 채널"],["quality","Quality"]];
    function reportedIndex(value,count){
      if(value===null)return "미확인";
      const uint=v=>typeof v==="string"&&/^[0-9]{1,20}$/.test(v)&&BigInt(v)<=18446744073709551615n;
      if(!value||!Array.isArray(value.components)||value.components.length!==count||
         !value.components.every(uint)||!uint(value.reported_total)||
         value.total_consistent!==(value.components.reduce((sum,v)=>sum+BigInt(v),0n)===BigInt(value.reported_total)))
        throw Error("invalid RF history index");
      return value.components.join("/")+" ("+value.reported_total+")"+(value.total_consistent?" · 합계 일치":" · 합계 불일치");
    }
    for(const r of rows){
      if(!Number.isInteger(r.channel)||r.channel<1||r.channel>233||
         ![null,"2.4GHz","5GHz","6GHz"].includes(r.reported_band)||
         (r.noise_raw!==null&&(typeof r.noise_raw!=="string"||! /^-?[0-9]{1,3}\*?$/.test(r.noise_raw)))||
         r.split_scan_reported!==(r.noise_raw===null?null:r.noise_raw.endsWith("*")))
        throw Error("invalid RF history channel");
      const values=[];
      for(const [key,label] of counters){
        const v=r[key];
        if(v!==null&&(typeof v!=="string"||!/^[0-9]{1,20}$/.test(v)))throw Error("invalid RF history counter");
        values.push(label+": "+show(v));
      }
      let utilText="미확인";
      if(r.utilization!==null){
        utilText=utilFields.map(([key,label])=>{
          const v=r.utilization?.[key];
          if(!Number.isInteger(v)||v<0||v>100)throw Error("invalid RF history utilization");
          return label+" "+v;
        }).join(" / ");
      }
      cell.append(el("p","채널 "+r.channel+" · 대역 "+show(r.reported_band)),
        el("div",values.join(" · ")),el("div","Noise 원문: "+show(r.noise_raw)),
        el("div","Util/Quality 보고값: "+utilText),
        el("div","Coverage 보고값: "+reportedIndex(r.coverage_index,2)),
        el("div","Interference 보고값: "+reportedIndex(r.interference_index,4)));
    }
    return cell;
  }
  function portDetail(row){
    const rows=row.port_detail;
    if(!Array.isArray(rows)||!rows.length||rows.length>32||rows.length!==row.summary?.retained_port_rows)
      throw Error("invalid port history rows");
    const cell=el("details"),seen=new Set();
    cell.append(el("summary","포트 보고값 "+rows.length+"행"));
    const show=v=>v===null?"미확인":String(v);
    const counters=[["tx_packets","TX packets"],["tx_bytes","TX bytes"],["rx_packets","RX packets"],["rx_bytes","RX bytes"]];
    for(const r of rows){
      if(!Number.isInteger(r.port)||r.port<0||r.port>999||seen.has(r.port)||
         !["enabled","disabled"].includes(r.admin)||!["up","down"].includes(r.oper)||
         (r.speed_mbps!==null&&(!Number.isInteger(r.speed_mbps)||r.speed_mbps<1||r.speed_mbps>100000))||
         ![null,"full","half"].includes(r.duplex))throw Error("invalid port history field");
      seen.add(r.port);
      const values=counters.map(([key,label])=>{
        const v=r[key];
        if(v!==null&&(typeof v!=="string"||!/^[0-9]{1,20}$/.test(v)))throw Error("invalid port history counter");
        return label+": "+show(v);
      });
      cell.append(el("p","포트 "+r.port+" · Admin "+r.admin+" / Oper "+r.oper),
        el("div","속도: "+(r.speed_mbps===null?"미확인":r.speed_mbps+" Mbps")+" · Duplex: "+show(r.duplex)),
        el("div",values.join(" · ")),el("div",portBoundaryLabel(r.counter_boundary_hint)));
    }
    return cell;
  }
  function armDetail(row){
    const rows=row.arm_detail;
    if(!Array.isArray(rows)||!rows.length||rows.length>3||rows.length!==row.summary?.retained_interfaces)
      throw Error("invalid ARM history rows");
    const cell=el("details"),seen=new Set();
    let remaining=64,reported=0;
    const show=v=>v===null?"미확인":String(v);
    const reasons=new Set(["I","R","N","Q","E","INV","G","M","P+","P-","40INT","NO40INT","OFF",
      "OFF(R)","OFF(MA)","ON","D","AIRMATCH","I*","C","NC","Random","RMC","RCP","OFF(C)"]);
    cell.append(el("summary","ARM 보고값 "+row.summary.retained_event_rows+"행"));
    const layouts=new Set();
    for(const r of rows){
      if(!["wifi0","wifi1","wifi2"].includes(r.interface)||seen.has(r.interface)||
         ![null,"2.4GHz","5GHz","6GHz"].includes(r.phy_type)||typeof r.table_present!=="boolean"||
         (!r.table_present&&(r.phy_type===null||r.reported_event_rows!==0))||
         !Number.isInteger(r.reported_event_rows)||r.reported_event_rows<0||r.reported_event_rows>4096||
         !Array.isArray(r.events)||r.events.length!==Math.min(r.reported_event_rows,remaining))
        throw Error("invalid ARM history interface");
      seen.add(r.interface);layouts.add(r.phy_type===null);remaining-=r.events.length;reported+=r.reported_event_rows;
      cell.append(el("p",r.interface+" · PHY "+show(r.phy_type)),
        el("div",r.table_present?"저장 "+r.events.length+" / 보고 "+r.reported_event_rows+"행":"이벤트 표 미보고 · 변경 없음으로 판단 불가"));
      for(const e of r.events){
        const channel=v=>v===null||(typeof v==="string"&&/^[0-9]{1,3}[+\-ES]?$/.test(v)&&parseInt(v,10)<=233);
        const power=v=>v===null||(typeof v==="string"&&/^-?[0-9]{1,3}(?:\.[0-9]{1,3})?$/.test(v));
        if(!reasons.has(e.reason_code)||!Number.isSafeInteger(e.reported_age_seconds)||
           e.reported_age_seconds<0||e.reported_age_seconds>8639999999||
           !channel(e.old_channel)||!channel(e.new_channel)||!power(e.old_power)||!power(e.new_power))
          throw Error("invalid ARM history event");
        cell.append(el("div","Reason: "+e.reason_code+" · 채널: "+show(e.old_channel)+" → "+show(e.new_channel)+
          " · Power 원문: "+show(e.old_power)+" → "+show(e.new_power)+" · 보고된 상대 경과: "+e.reported_age_seconds+"초"));
      }
    }
    if(layouts.size!==1||64-remaining!==row.summary.retained_event_rows||
       reported!==row.summary.reported_event_rows||reported>4096)throw Error("invalid ARM history counts");
    return cell;
  }
  for(const [id,label] of Object.entries(labels)){const o=el("option",id+" · "+label);o.value=id;command.append(o);}
  period.setAttribute("aria-label","정밀 이력 조회 기간");
  for(const [seconds,label] of [[3600,"최근 1시간"],[86400,"최근 24시간"],[604800,"최근 7일"],[2592000,"최근 30일"]]){
    const o=el("option",label);o.value=String(seconds);period.append(o);
  }
  period.value="86400";submit.type="submit";next.type="button";next.disabled=true;
  let query=null,cursor=null,loading=false;
  function reset(){
    query=null;cursor=null;next.disabled=true;out.replaceChildren();status.textContent="";
  }
  for(const input of [controller,command,period])input.addEventListener(input===controller?"input":"change",reset);
  async function load(after){
    if(loading||expired||!query||!panel.isConnected)return;
    loading=true;cursor=null;out.replaceChildren();status.textContent="이력 조회 중";
    for(const input of [controller,command,period,submit,next])input.disabled=true;
    const scope=query;
    try{
      const params=new URLSearchParams(scope);
      if(after){params.set("after_time",String(after.received_at));params.set("after_id",after.receipt_id);}
      const d=await request("/api/admin/selected-history?"+params);
      if(expired||!panel.isConnected||query!==scope)return;
      if(d.enabled===false){status.textContent="정밀 이력 보존 비활성 · 이력 없음으로 판단할 수 없습니다.";return;}
      if(d.enabled!==true||d.controller!==scope.controller||d.command_id!==scope.command||
          d.time_basis!=="receipt_time"||d.snapshot!==false||!Array.isArray(d.rows)||d.rows.length>20||
          !Number.isSafeInteger(d.disclosure_days)||d.disclosure_days<1||d.disclosure_days>30||
          !Number.isSafeInteger(d.disclosure_floor)||d.disclosure_floor<0||
          d.disclosure_limited!==(Number(scope.start)<d.disclosure_floor)||
          d.rows.some(r=>!Number.isSafeInteger(r.received_at)||r.received_at<Math.max(Number(scope.start),d.disclosure_floor)||r.received_at>=Number(scope.end)))
        throw Error("invalid history response");
      status.textContent="수신 시각 기준 KST: "+kst(Number(scope.start))+" ~ "+kst(Number(scope.end))+
        " (종료 미포함) · 페이지 간 스냅샷 아님 · 조회 허용 하한: "+kst(d.disclosure_floor)+
        " (서버 기준 최근 "+d.disclosure_days+"일)"+(d.disclosure_limited?" · 일부 또는 전체 요청 기간이 조회 제한됨":"");
      if(!d.rows.length){out.append(el("p",d.disclosure_limited?"허용된 조회 범위에 표시 가능한 기록 없음 · 제한된 기간의 보존 여부는 판단할 수 없습니다.":"조회 범위에 저장 기록 없음 · 수집 누락 또는 장애 여부는 판단할 수 없습니다."));return;}
      const fields=counts[scope.command];
      const radio=scope.command==="D03",rf=scope.command==="D04",port=scope.command==="D07",arm=scope.command==="D08";
      out.append(table(["수신 시각 KST","임시 AP 토큰",...fields.map(x=>x[1]),
        ...(radio?["보고된 Radio 값 (미검증)"]:rf?["주변 채널 보고값 (미검증)"]:port?["유선 포트 보고값 (미검증)"]:arm?["ARM 변경 보고값 (미검증)"]:[]),"측정·검증 상태"],
        d.rows.map(r=>[kst(r.received_at),r.ap_token,...fields.map(x=>r.summary?.[x[0]]??"미확인"),
          ...(radio?[radioDetail(r)]:rf?[rfDetail(r)]:port?[portDetail(r)]:arm?[armDetail(r)]:[]),"미검증 · 측정 시각/Counter Epoch/완전성 미확인"])));
      if(radio)out.append(el("p","Radio 카운터는 수신된 누적값이며 구간 변화량이나 단말 Airtime이 아닙니다. Busy 1/4/64초는 별도 보고 구간이며 측정 시각은 미확인입니다."));
      if(rf)out.append(el("p","채널·대역은 CLI 보고값이며 실제 물리 Radio, Noise 단위, Util 측정 구간 및 완전성은 미확인입니다. Retry/Error 원시값은 비율이나 구간 변화량이 아니며 단말 Airtime 또는 원인을 확정하지 않습니다."));
      if(port)out.append(el("p","Admin/Oper 및 속도는 과거 CLI 보고값입니다. 실제 업링크, AP Down, 장애 원인이나 현재 상태를 판단하지 않습니다. 카운터는 보고된 누적값이며 구간 변화량·전송률이 아닙니다."));
      if(arm)out.append(el("p","Reason, 채널, Power 및 상대 경과는 CLI 보고값입니다. 실제 이벤트 시각·물리 Radio·단위·완전성은 미확인입니다. 이벤트 표 미보고 또는 0행은 변경 없음의 증거가 아니며 장애 원인을 확정하지 않습니다."));
      if(d.next_cursor&&Number.isSafeInteger(d.next_cursor.received_at)&&
          /^[0-9a-f]{32}$/.test(d.next_cursor.receipt_id))cursor=d.next_cursor;
    }catch(e){
      if(!expired&&panel.isConnected&&query===scope){
        out.replaceChildren();status.textContent="관리자 권한 또는 WLC 범위·저장 상태 확인 필요 · 이력 조회 실패";
      }
    }finally{
      loading=false;
      if(!expired&&panel.isConnected){
        for(const input of [controller,command,period,submit])input.disabled=false;
        next.disabled=!cursor;
      }
    }
  }
  form.addEventListener("submit",event=>{
    event.preventDefault();if(loading||expired)return;
    reset();
    const id=controller.value.trim(),seconds=Number(period.value);
    if(!id||!Object.hasOwn(labels,command.value)||![3600,86400,604800,2592000].includes(seconds)){
      status.textContent="등록된 WLC ID와 조회 조건을 확인하세요.";return;
    }
    const end=Math.floor(Date.now()/1000)+1;
    query={controller:id,command:command.value,start:String(end-seconds),end:String(end),limit:"20"};
    load(null);
  });
  next.addEventListener("click",()=>{if(cursor)load(cursor);});
  form.append(controller,command,period,submit);
  panel.append(el("h3","정밀 수집 이력"),
    el("p","관리자 전용 · DB 수락 기록의 메타데이터와 D03/D04/D07/D08의 제한된 보고값을 조회합니다. AP 토큰은 서비스 실행 중에만 유효하며 실측값·상태·원인·완전성을 보장하지 않습니다."),
    form,status,out,next);
  return panel;
}

function operationsPanel(){
  const panel=el("section"),out=el("div"),msg=el("p"),confirm=el("div"),refresh=el("button","수집 보호·점검 상태 조회");
  let state=null,loading=false;
  const phase={enabled:"수집 허용",paused:"일시정지 적용",draining:"실행 중 조회 종료 대기",applying:"변경 적용 중"};
  const protection={normal:"정상",limited:"제한",critical:"긴급 보호",unknown:"미확인"};
  async function load(){
    if(loading||expired)return;
    loading=true;refresh.disabled=true;
    try{
      const d=await request("/api/admin/collection");
      if(expired||!panel.isConnected)return;
      state=d.enabled?d.desired:null;
      if(!state){out.replaceChildren(el("p","수집 제어 비활성"));return;}
      const applied=d.applied.current?d.applied.state:null;
      const rows=new Map((applied?.controllers||[]).map(x=>[x.controller,x]));
      const controls=el("div",null,"pager");
      for(const [action,label] of [["pause","전체 수집 일시정지"],["resume","전체 수집 재개"]]){
        const b=el("button",label);b.addEventListener("click",()=>confirmChange("all",action));controls.append(b);
      }
      out.replaceChildren(el("p","요청 상태와 적용 상태는 별개입니다. 설정 변경이나 장비 재부팅을 수행하지 않습니다."),controls,
        table(["WLC","요청","적용","CPU %","보호","CLI 5분 사용 초","상세 1분 사용 초","예약 대기/실행","제어"],Object.entries(state.controllers).map(([id,w])=>{
          const a=rows.get(id),b=el("button",w.requested_paused?"재개":"일시정지");
          b.addEventListener("click",()=>confirmChange(id,w.requested_paused?"resume":"pause"));
          const phaseLabel=a&&a.revision===w.revision?phase[a.phase]||a.phase:"적용 미확인";
          return [id,w.requested_paused?"정지 요청":"수집 허용 요청",phaseLabel,a?.cpu,protection[a?.protection]||"미확인",
            a?.cli_seconds_300,a?.detail_seconds_60,a?.jobs?(a.jobs.queued+a.jobs.deferred)+" / "+a.jobs.running:"미확인",b];
        })));
      const capability=el("details");
      const jobHistory=el("details");jobHistory.append(el("summary","WLC별 최근 정밀 작업 이력"));
      for(const id of Object.keys(state.controllers)){
        const jobs=rows.get(id)?.recent_jobs;
        jobHistory.append(el("h4",id));
        if(!Array.isArray(jobs)){jobHistory.append(el("p","작업 이력 미확인"));continue;}
        if(!jobs.length){jobHistory.append(el("p","저장된 작업 이력 없음"));continue;}
        jobHistory.append(table(["작업 ID","유형","조회 명령","상태","사유","접수","시작","종료"],
          jobs.map(j=>[j.job_id,({manual:"수동",automatic:"자동"})[j.kind],j.command,
            jobLabels[j.status]||j.status,jobReasons[j.reason]||j.reason||"—",kst(j.created),kst(j.started),kst(j.finished)])));
      }
      out.append(jobHistory);
      capability.append(el("summary","WLC별 CLI 지원·관측 매트릭스"),
        el("p","구현·설정 상태와 현재 연결의 최근 파싱 결과를 구분합니다. 성공한 파싱도 실제 장비 지원·권한·지표 의미 검증을 보장하지 않습니다. 조회 시 SSH 명령을 추가 실행하지 않습니다."));
      const implementations={base:"기본 수집",detail:"정밀 수집",detail_variant:"정밀 수집 (BSSID 변형)",protected_detail:"승인 대상 정밀 수집",offline:"오프라인 파서",pending:"미구현"};
      const observations={parsed_response:"응답 파싱 성공",permission_denied:"권한 거부",unsupported:"명령 미지원 응답",parse_error:"파싱 실패",transport_error:"전송 오류",withheld:"수집 보류",detail_unavailable:"정밀 조회 불가",unobserved:"미관측"};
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
      const diagAllowlist=[
        "parser_contract","command_key","reason_code","warning_codes","title_count","title_line_numbers",
        "header_count","header_column_count","page_transition_count","repeated_headers_accepted",
        "received_row_count","primary_footer_count","declared_row_count","secondary_totals_present",
        "secondary_consistency","prompt_status","echo_status","no_paging_status","received_bytes",
        "elapsed_ms","attempt_at","last_success_at","source_kind","field_validated","structure"
      ];
      function safeDiag(d){
        const copy={};
        for(const k of diagAllowlist)copy[k]=d[k]??null;
        copy.warning_codes=Array.isArray(d.warning_codes)?d.warning_codes.filter(w=>w in warningLabels):[];
        copy.title_line_numbers=Array.isArray(d.title_line_numbers)?d.title_line_numbers.slice(0,20):[];
        copy.field_validated=false;
        return copy;
      }
      function diagSummaryNode(entry){
        const d=entry.diagnostics;
        if(!d||typeof d!=="object")return "—";
        const safe=safeDiag(d);
        const box=el("details");
        box.append(el("summary","진단 상세"));
        const m=v=>v==null?"미확인":String(v);
        const parts=[
          "오류 코드: "+(safe.reason_code||"없음"),
          "페이지 경계: "+m(safe.page_transition_count)+"회 · 반복 머리글: "+m(safe.repeated_headers_accepted)+"회",
          "제목/머리글: "+m(safe.title_count)+"회 / "+m(safe.header_count)+"회 · 열 "+m(safe.header_column_count)+"개",
          "행수/합계: "+m(safe.received_row_count)+" / "+m(safe.declared_row_count)+" · 부가: "+(safe.secondary_consistency||"미확인")
        ];
        if(safe.warning_codes.length)parts.push("경고: "+safe.warning_codes.map(w=>warningLabels[w]||w).join(", "));
        for(const line of parts.concat(cliStructureLines(safe.structure)))box.append(el("div",line));
        const btn=el("button","진단 정보 복사");
        btn.type="button";
        btn.addEventListener("click",()=>{
          const text=JSON.stringify(safe,null,2);
          window.__awqmLastCopiedDiagnostics=text;
          if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(text).catch(()=>{});
        });
        box.append(btn);
        return box;
      }
      for(const id of Object.keys(state.controllers)){
        capability.append(el("h4",id));
        const entries=rows.get(id)?.cli_capabilities;
        const version=Array.isArray(entries)?entries.find(x=>x.id==="C01"):null;
        const observed=version?.firmware;
        capability.append(el("p","기준 ArubaOS 8.10.0.24 · 현재 연결에서 관측한 버전 "+
          (observed?observed+" · 수신 "+kst(version.observed_at):"미확인")));
        if(!Array.isArray(entries)){capability.append(el("p","현재 CLI 상태 미확인"));continue;}
        capability.append(table(["ID","CLI (템플릿)","구현","설정","차단 유지","최근 관측","관측 시각 KST","구조 진단"],
          entries.map(x=>{
            let obs=observations[x.observation]||"미관측";
            const cause=x.diagnostics?.structure?.reason_code;
            if(x.observation==="partial_response")obs="부분 조회";
            if(cause&&structureReasons[cause])obs+=" · "+cause+" · "+structureReasons[cause];
            else if(x.reason_code&&parseReasons[x.reason_code])obs+=" · "+parseReasons[x.reason_code];
            else if(x.observation==="parsed_response"&&x.diagnostics?.repeated_headers_accepted>0)obs+=" · 반복 머리글 처리 "+x.diagnostics.repeated_headers_accepted+"회";
            return [x.id,x.command,implementations[x.implementation]||"미확인",
              x.configured?"설정됨":"미설정",x.disabled_latched?"차단":"—",
              obs,x.observed_at==null?"—":kst(x.observed_at),diagSummaryNode(x)];
          })));
      }
      out.append(capability);
      const ports=el("details");
      ports.append(el("summary","승인 AP 유선 포트 관측 (D07)"),
        el("p","보호된 설정에서 지정한 AP만 조회합니다. 표시 시각은 CLI 수신 시각이며 실제 포트 측정 시각, 업링크 여부, 장애 원인은 미검증입니다. 이 화면은 SSH를 추가 실행하지 않습니다."));
      for(const id of Object.keys(state.controllers)){
        const evidence=rows.get(id)?.ap_port_evidence;
        if(!evidence?.configured)continue;
        ports.append(el("h4",id),el("p","선택 AP "+evidence.selected_count+"대 · 현재 관측 "+evidence.rows.length+"대"));
        if(!evidence.rows.length)ports.append(el("p","현재 관측 없음 또는 대상 검증·수집 보호로 보류"));
        for(const item of evidence.rows){
          ports.append(el("h4",item.ap_name+" · 수신 "+kst(item.received_at)));
          if(item.hardware_model==="AP-535"){
            ports.append(el("p","AP-535 제조사 사양 · E0와 E1은 각각 100, 1000, 2500, 5000 Mbps를 지원합니다. 전원 공급과 IPM 설정에 따라 한 포트의 사용이 제한될 수 있습니다."));
          }
          ports.append(table(["보고 포트 번호","Admin","Oper","보고 속도 (Mbps)","Duplex","STP","TX 패킷","TX Bytes","RX 패킷","RX Bytes","카운터 경계 참고"],
              item.ports.map(p=>[p.port,p.admin,p.oper,p.speed_mbps,p.duplex,p.stp,p.tx_packets,p.tx_bytes,p.rx_packets,p.rx_bytes,portBoundaryLabel(p.counter_boundary_hint)])));
        }
      }
      out.append(ports);
      const rf=el("details");
      rf.append(el("summary","승인 AP 주변 채널 RF 관측 (D04)"),
        el("p","‘조회 조건과 일치’는 이 AP에서 조회를 유발한 Radio와 보고 대역·채널이 같다는 뜻입니다. 채널별 CLI 보고값의 측정 시각, Noise 단위, Utilization 측정 구간과 물리 Radio는 미검증입니다. Airtime과 장애 원인 판정은 보류합니다."));
      const triggerStatus={shown:"아래 표에 표시",outside_display_limit:"표시 한도 밖에 일치 행 있음",
        band_unreported:"같은 채널 번호의 보고 대역 미확인",not_reported:"응답에 일치 행 없음"};
      for(const id of Object.keys(state.controllers)){
        const evidence=rows.get(id)?.rf_summary_evidence;
        if(!evidence?.configured)continue;
        rf.append(el("h4",id),el("p","선택 AP "+evidence.selected_count+"대 · 현재 관측 "+evidence.rows.length+"대"));
        if(!evidence.rows.length)rf.append(el("p","현재 관측 없음 또는 수집 조건 미충족"));
        const index=x=>x==null?"—":x.components.join("/")+" ("+x.reported_total+")"+(x.total_consistent?"":" · 불일치");
        const util=x=>x==null?"—":[x.channel_utilization,x.rx,x.tx,x.extension_channel_utilization,x.quality].join("/");
        for(const item of evidence.rows){
          rf.append(el("h4",item.ap_name+" · 수신 "+kst(item.received_at)),
            el("p","조회 조건 대역·채널 · "+(item.trigger_channels?.map(t=>t.band+" 채널 "+t.channel+
              " ("+(triggerStatus[t.row_status]||"대조 미확인")+")").join(", ")||"미확인")),
            el("p","채널 "+item.channels.length+" / "+item.row_count+"행"+(item.truncated?" · 표시 제한":"")+" · 미해석 후속 행 "+item.unparsed_tail_lines),
            table(["보고 대역","채널","조회 조건 대조","Retry","PHY Err","MAC Err","Noise 원시","Util/RX/TX/Ext/Qual","Coverage (합계)","Interference (합계)"],
              item.channels.map(c=>[c.reported_band,c.channel,c.matches_trigger===true?el("strong","조회 조건과 일치"):
                c.matches_trigger===false?"다른 대역·채널":"대조 미확인",c.retry_raw,c.phy_error_raw,c.mac_error_raw,
                c.noise_raw,util(c.utilization),index(c.coverage_index),index(c.interference_index)])));
        }
      }
      out.append(rf);
      const arm=el("details");
      arm.append(el("summary","승인 AP ARM 변경 이력 관측 (D08)"),
        el("p","최근 Radio 이상 지표 또는 연속된 일관된 채널 관측의 변경이 조회 조건입니다. CLI 보고 경과 초와 수신 시각을 구분합니다. 실제 이벤트 시각·물리 Radio·전체 이력·원인은 미검증입니다."));
      for(const id of Object.keys(state.controllers)){
        const evidence=rows.get(id)?.arm_history_evidence;
        if(!evidence?.configured)continue;
        arm.append(el("h4",id),el("p","선택 AP "+evidence.selected_count+"대 · 현재 관측 "+evidence.rows.length+"대"));
        if(!evidence.rows.length)arm.append(el("p","현재 관측 없음 또는 수집 조건 미충족"));
        for(const item of evidence.rows){
          arm.append(el("h4",item.ap_name+" · 수신 "+kst(item.received_at)),
            el("p","CLI 파싱 행 "+item.event_count+"개"+(item.truncated?" · 표시 제한":"")+" · 전체 이력 미검증"));
          for(const iface of item.interfaces){
            arm.append(el("h4",iface.interface+" · "+(iface.phy_type||"보고 PHY 없음")),
              el("p",!iface.table_present?"테이블 없음 · 변경 없음으로 판정하지 않음":"표시 "+iface.events.length+" / "+iface.event_count+"행"));
            if(iface.events.length)arm.append(table(["보고 Reason","이전 채널","신규 채널","이전 출력 원시","신규 출력 원시","보고 경과 초"],
              iface.events.map(e=>[e.reason_code,e.old_channel,e.new_channel,e.old_power,e.new_power,e.reported_age_seconds])));
          }
        }
      }
      out.append(arm);
      const stats=el("details");
      stats.append(el("summary","승인 AP Radio 상세 통계 관측 (D03)"),
        el("p","이상 Radio의 요청 ID와 CLI 수신 시각입니다. 실제 응답 대상·측정 시각·카운터 초기화·전체 advanced 레이아웃은 미검증입니다. Busy 구간은 별도 표시하며 단말 Airtime이나 장애 원인으로 계산하지 않습니다."));
      for(const id of Object.keys(state.controllers)){
        const evidence=rows.get(id)?.radio_stats_evidence;
        if(!evidence?.configured)continue;
        stats.append(el("h4",id),el("p","선택 AP "+evidence.selected_count+"대 · 현재 Radio 관측 "+evidence.rows.length+"개"));
        if(!evidence.rows.length)stats.append(el("p","현재 관측 없음 또는 수집 조건 미충족"));
        for(const item of evidence.rows){
          stats.append(el("h4",item.ap_name+" · 요청 Radio "+item.requested_radio+" · 수신 "+kst(item.received_at)),
            el("p","파싱 필드 "+item.observed_field_count+"개 · 미해석 행 "+item.ignored_row_count+"개"),
            el("p",radioBoundaryLabel(item.counter_boundary_hint)),
            table(["보고 카운터","원시 값"],Object.entries(item.counters)),
            table(["보고 구간","원시 %"],Object.entries(item.radio_percentages)));
        }
      }
      out.append(stats);
      const mon=el("details");
      mon.append(el("summary","승인 AP 주변 관측 요약 (D06)"),
        el("p","승인된 AP의 주변 AP 집계 요약입니다. 원문 BSSID·ESSID는 저장·표시하지 않으며 실제 간섭 원인이나 RF 커버리지로 해석하지 않습니다."));
      for(const id of Object.keys(state.controllers)){
        const evidence=rows.get(id)?.monitor_ap_list_evidence;
        if(!evidence?.configured)continue;
        mon.append(el("h4",id),el("p","선택 AP "+evidence.selected_count+"대 · 현재 관측 "+evidence.rows.length+"건"));
        if(!evidence.rows.length)mon.append(el("p","현재 관측 없음 또는 수집 조건 미충족"));
        else mon.append(table(["AP","수신 시각 KST","행 수","대역별","유형별","비전송 BSSID","최대 Curr SNR","최대 Avg SNR"],evidence.rows.map(item=>[
          item.ap_name,kst(item.received_at),item.row_count,
          Object.entries(item.by_band||{}).map(([k,v])=>k+":"+v).join(", ")||"-",
          Object.entries(item.by_ap_type||{}).map(([k,v])=>k+":"+v).join(", ")||"-",
          item.non_transmitted_count,item.max_curr_snr_raw??"-",item.max_avg_snr_raw??"-"
        ])));
      }
      out.append(mon);
      const cpeer=el("details");
      cpeer.append(el("summary","승인 클러스터 Peer 관측 요약 (C08/C09/C11)"),
        el("p","승인된 컨트롤러의 클러스터 이력·하트비트·VLAN Probe 집계 요약입니다. 원문 Peer IP와 타임스탬프는 노출하지 않으며 현재 상태·장애 확정으로 해석하지 않습니다."));
      for(const id of Object.keys(state.controllers)){
        const evidence=rows.get(id)?.cluster_peer_evidence;
        if(!evidence?.configured)continue;
        const obs=evidence.observations||{};
        const entries=Object.entries(obs);
        cpeer.append(el("h4",id),el("p","승인 명령어: "+(evidence.approved_commands||[]).join(", ")+" · 현재 관측 "+entries.length+"건"));
        if(!entries.length)cpeer.append(el("p","현재 관측 없음 또는 수집 조건 미충족"));
        else cpeer.append(table(["명령어","수신 시각 KST","행 수","요약 (현장 미검증)"],entries.map(([cid,item])=>{
          let desc="-";
          if(cid==="C08")desc=Object.entries(item.status_counts||{}).map(([k,v])=>k+":"+v).join(", ")||"-";
          else if(cid==="C09")desc="PeerDead>0: "+item.nonzero_peer_dead_rows+" · Missed>0: "+item.nonzero_missed_rows;
          else if(cid==="C11")desc=Object.entries(item.connection_label_counts||{}).map(([k,v])=>k+":"+v).join(", ")+" · Fail>0: "+item.nonzero_fail_rows;
          return [cid,kst(item.received_at),item.row_count,desc];
        })));
      }
      out.append(cpeer);
      const trail=el("details");
      trail.append(el("summary","승인 단말 Trail 관측 요약 (D09)"),
        el("p","승인된 단말의 Deauth·Alert·Mobility 집계 요약입니다. 원문 단말 MAC·BSSID·ESSID·AP·타임스탬프는 노출하지 않으며 현재 연결 상태나 장애 원인으로 해석하지 않습니다."));
      for(const id of Object.keys(state.controllers)){
        const evidence=rows.get(id)?.client_trail_evidence;
        if(!evidence?.configured)continue;
        trail.append(el("h4",id),table(["선택 단말","관측 단말","최신 수신 KST","Deauth 합계","Alert 합계","Mobility 합계"],[[
          evidence.selected_count,evidence.observed_targets,
          evidence.latest_received_at==null?"-":kst(evidence.latest_received_at),
          evidence.total_deauth_events,evidence.total_alert_events,evidence.total_mobility_events
        ]]));
      }
      out.append(trail);
      if(applied?.error)out.append(el("p","운영 상태 저장소 오류 · 신규 수집 차단","warn"));
      if(d.recent.length)out.append(el("h3","최근 요청 이력"),table(["시각","대상","요청"],d.recent.slice(0,20).map(x=>[kst(x.at),x.target,x.requested_paused?"일시정지":"재개"])));
    }catch(e){state=null;if(!expired)out.textContent="관리자 권한 필요 또는 상태 조회 실패";}
    finally{loading=false;refresh.disabled=false;}
  }
  function confirmChange(target,action){
    if(!state||loading||expired)return;
    const form=el("form"),label=el("label","Aruba 개인 계정 비밀번호"),password=el("input");
    const revision=String(state.revision),submit=el("button","재인증 후 적용"),cancel=el("button","취소");
    password.type="password";password.autocomplete="current-password";password.required=true;password.maxLength=1024;
    label.append(password);submit.type="submit";cancel.type="button";
    cancel.addEventListener("click",()=>{password.value="";confirm.replaceChildren();});
    form.append(el("p",(target==="all"?"전체 WLC":target)+" 수집 "+(action==="pause"?"일시정지":"재개")+" 확인"),label,submit,cancel);
    form.addEventListener("submit",event=>{
      event.preventDefault();
      if(loading||expired)return;
      const secret=password.value;password.value="";confirm.replaceChildren();
      change(target,action,revision,secret);
    });
    confirm.replaceChildren(form);password.focus();
  }
  async function change(target,action,revision,password){
    loading=true;
    try{
      const csrf=document.querySelector("input[name=csrf]").value;
      const send=(path,extra)=>hostFetch("/api/admin/collection"+path,{method:"POST",headers:{"Content-Type":"application/x-www-form-urlencoded"},
        body:new URLSearchParams({csrf,target,action,revision,...extra}),cache:"no-store"});
      const pending=send("/reauth",{password});password="";
      const verified=await pending;
      if(verified.status===401){invalidate();return;}
      if(verified.status===403){msg.textContent="재인증이 거부됐습니다. 계정과 권한을 확인하세요.";return;}
      if(verified.status===429){msg.textContent="인증 WLC 상태 또는 인증 횟수 제한으로 재인증할 수 없습니다. 인증 WLC가 정지된 경우 서비스 호스트의 로컬 관리자 복구를 사용하세요.";return;}
      if(verified.status===409){msg.textContent="수집 상태가 변경됐습니다. 최신 상태에서 다시 선택하세요.";return;}
      if(!verified.ok)throw Error("unconfirmed");
      const {proof}=await verified.json();
      if(expired||!panel.isConnected)return;
      const r=await send("",{proof});
      if(r.status===401){invalidate();return;}
      if(r.status===403){msg.textContent="재인증 유효시간 또는 권한을 확인하고 다시 시도하세요.";return;}
      if(r.status===409){msg.textContent="상태가 변경됐거나 요청을 적용할 수 없습니다. 최신 상태를 확인하세요.";return;}
      if(!r.ok)throw Error("unconfirmed");
      const d=await r.json();msg.textContent=d.accepted?"요청 저장 완료 · 실행 중 조회 종료 및 적용 상태를 확인하세요.":"접수 여부 미확인";
    }catch(e){if(!expired)msg.textContent="요청 결과 미확인 · 상태를 다시 조회합니다.";}
    finally{loading=false;if(!expired&&panel.isConnected)await load();}
  }
  refresh.addEventListener("click",load);
  panel.append(el("h3","수집 보호 및 점검 제어"),el("p","관리자 전용 · 인증 WLC 정지 시 서비스 호스트의 로컬 관리자로 수집 재개"),refresh,msg,confirm,out);
  return panel;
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
function selectedHistoryCapacityPanel(value){
  const root=el("div");root.id="selected-history-capacity";
  root.append(el("h3","정밀 이력 저장 용량"));
  if(value?.enabled===false){
    root.append(el("p","정밀 이력 보존 비활성 · 기존 저장량은 미확인"));return root;
  }
  const keys=["archive_rows","archive_row_limit","archive_payload_bytes","archive_payload_byte_limit",
    "restricted_archive_rows","durable_pending_rows","durable_pending_limit","disclosure_days"];
  const states={full:"저장 한도 도달",limited:"저장 한도 임박",within_limits:"논리 저장 한도 내"};
  if(value?.available!==true||keys.some(k=>!Number.isSafeInteger(value[k])||value[k]<0)||
    value.archive_row_limit<1||value.archive_payload_byte_limit<1||value.durable_pending_limit<1||
    value.disclosure_days<1||value.disclosure_days>30||
    value.restricted_archive_rows>value.archive_rows||value.durable_pending_rows>value.durable_pending_limit||
    !Object.hasOwn(states,value.archive_capacity)){
    root.append(el("p","정밀 이력 저장 용량 미확인"));return root;
  }
  root.append(el("p",states[value.archive_capacity]),
    el("p","저장 이력 "+value.archive_rows+" / "+value.archive_row_limit+"건"),
    el("p","논리 Payload "+value.archive_payload_bytes+" / "+value.archive_payload_byte_limit+" bytes"),
    el("p","최근 "+value.disclosure_days+"일 조회 범위 밖에 보존된 이력 "+value.restricted_archive_rows+"건"),
    el("p","디스크 저장 대기 "+value.durable_pending_rows+" / "+value.durable_pending_limit+"건"),
    el("p","DB 파일의 실제 크기, 디스크 여유 공간, 메모리 대기 건수 및 수집 정상 여부를 의미하지 않습니다. 조회 제한 이력도 저장 용량에 포함되며 자동 삭제되지 않습니다."));
  return root;
}
function maintenancePanel(value){
  const root=el("div");
  root.append(el("h3","DB 백업 및 데이터 보존"));
  if(!value?.available){root.append(el("p","유지보수 상태를 확인할 수 없습니다."));return root;}
  const statuses={ok:"정상",running:"처리 중",failed:"실패",pending_writes:"저장 대기 중",
    disk_protection:"디스크 보호",backup_deferred_disk:"디스크 부족으로 백업 보류",
    revision_changed:"다음 주기에 재시도",cancelled:"중단",unknown:"미확인"};
  const levels={normal:"정상",warning:"주의",limited:"제한",critical:"위험",unknown:"미확인"};
  const days=value.retention_days||{};
  const mib=n=>Number.isSafeInteger(n)&&n>=0?(n/1048576).toFixed(1)+" MiB":"미확인";
  root.append(el("p","유지보수 상태: "+(statuses[value.status]||"미확인")+" · 최근 시도 "+kst(value.last_attempt)),
    el("p","핵심 DB 백업: "+kst(value.last_core_backup)+" · 매일 / 집계 DB 백업: "+kst(value.last_aggregate_backup)+" · 매주"),
    el("p","데이터 디스크: "+(levels[value.disk_level]||"미확인")+" · 백업 디스크: "+(levels[value.backup_disk_level]||"미확인")),
    el("p","최근 점검 시점 SQLite 파일 합계 "+mib(value.database_bytes)+" · 데이터 여유 "+mib(value.data_free_bytes)+" · 백업 여유 "+mib(value.backup_free_bytes)),
    el("p","데이터 보존: "+(value.retention_enabled?"보호된 정책 승인됨":"자동 삭제 비활성")+" · 최근 시도 "+kst(value.last_retention_attempt)),
    el("p","정책 기준: 원본 "+(days.raw??"—")+"일 · 5분 "+(days.five_minute??"—")+"일 · 1시간 "+(days.hourly??"—")+"일 · 단말 접속 "+(days.association??"—")+"일 · 종료된 장애 "+(days.closed_incident??"—")+"일 · 감사 "+(days.audit??"—")+"일"),
    el("p","백업 보관 만료: "+(value.archive_expiration_days==null?"자동 삭제 비활성":value.archive_expiration_days+"일")+" · 최근 시도 "+kst(value.last_archive_retention_attempt)),
    el("p","위 값은 서비스에서 승인된 적용 상태입니다. 삭제 기준을 충족하지 못한 데이터는 더 오래 남을 수 있습니다. 경로 및 자격 증명은 표시하지 않습니다. 보존 정책 변경은 보호된 로컬 관리자 절차로만 수행합니다."));
  return root;
}
async function drawTrend(target,hours,out) {
  const end=Math.ceil(Date.now()/60000)*60+1;
  const q=new URLSearchParams({id:target.id,resolution:"raw",start:String(end-hours*3600),end:String(end)});
  const key=String(q)+"@"+overviewData.published_at;
  if(trendCache?.key!==key) {
    const pending=request("/api/history?"+q);
    trendCache={key,pending};
  }
  try {
    const report=await trendCache.pending;
    if(!out.isConnected||expired)return;
    if(report.rows?.length)out.replaceChildren(historyChart(report));
    else out.replaceChildren(el("p","이 기간에 저장된 RF 지표가 없습니다."));
  } catch {
    if(trendCache?.key===key)trendCache=null;
    if(out.isConnected&&!expired)out.replaceChildren(el("p","저장 이력 조회 실패 · 새로 고침으로 다시 확인하세요."));
  }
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
  const incoming=normalizeWlcEntries(entries);
  let removedSelected="";
  if(source==="devices"){
    const prevIds=new Set(deviceWlcCatalog.map(item=>item.id));
    const nextIds=new Set(incoming.map(item=>item.id));
    const cur=boardFilters.controller||$("global-wlc")?.value||"";
    if(cur&&prevIds.has(cur)&&!nextIds.has(cur))removedSelected=cur;
    deviceWlcCatalog=incoming;
  }else if(incoming.length){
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
    boardFilters={};
    if(obsHubState.controller===removedSelected)obsHubState.controller="";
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
    summary.textContent=selectedWlc
      ? "적용 범위: 선택 WLC "+selectedWlc+" (전체 "+totalText+" 기준 선택값 · 등록 WLC 카드는 고정 표시)"
      : "적용 범위: 전체 등록 WLC ("+totalText+" 전체 집계)";
  }else{
    summary.textContent=selectedWlc
      ? "적용 범위: 선택 WLC "+selectedWlc+" (장애 관리 내부 필터와 함께 적용)"
      : "적용 범위: 전체 WLC (장애 관리 내부 필터와 함께 적용)";
  }
  if(clearBtn)clearBtn.hidden=!selectedWlc;
  if(note&&!note.textContent&&listView(view)){
    note.textContent="현재 이상 관측·장애 이력은 WLC 선택 및 탭 내부 조건으로 조회합니다.";
  }
}
function applyScope(fields) {
  const controller=(fields&&fields.controller)||"";
  boardFilters=controller?{controller}:{};
  if($("global-wlc")&&$("global-wlc").value!==controller){
    if(controller&&!Array.from($("global-wlc").options||[]).some(o=>o.value===controller)){
      $("global-wlc").append(new Option(controller,controller));
    }
    $("global-wlc").value=controller;
  }
  if($("scope-note"))$("scope-note").textContent="";
  updateScopeBar();
  overviewData=null;
  overviewError="";
  clearDetail();
  page=1;
  viewContext.clear();$("restore-target").hidden=true;
  if(boardView(view)){render();refresh(true);}
  else if(listView(view)){
    incidentPage=1;incidentCutoff=null;
    if(incidentsHubState.targetKind==="wlc"&&controller)incidentsHubState.targetId=controller;
    renderIncidentsHub($("content"));
  }
  else navigate("overview");
}
const obsHubState={tab:"wlc",apSubView:"physical",page:1,q:"",tabQueries:{wlc:"",ap:"",client:""},controller:"",band:"",freshness:"",risk_status:"",ssidKind:"all",ssidValue:"",ssidOptions:[],wlcOptions:[],serial:0,debounceTimer:null,lastWlcRows:[],reload:null,returnToAp:null};

function openWlcDetail(row){
  if(!row||expired)return;
  selected={kind:"wlc",id:row.id};incidentPanel=null;$("detail").hidden=false;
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
  goAp.addEventListener("click",()=>{
    obsHubState.tabQueries[obsHubState.tab]=obsHubState.q;
    obsHubState.tab="ap";obsHubState.apSubView="physical";obsHubState.controller=row.id;obsHubState.page=1;
    obsHubState.q="";obsHubState.tabQueries.ap="";
    clearDetail();if(view!=="observations")navigate("observations");else renderObservationsHub($("content"));
  });
  const goClient=el("button","이 WLC의 단말 보기");
  goClient.addEventListener("click",()=>{
    obsHubState.tabQueries[obsHubState.tab]=obsHubState.q;
    obsHubState.tab="client";obsHubState.controller=row.id;obsHubState.page=1;
    obsHubState.q="";obsHubState.tabQueries.client="";
    clearDetail();if(view!=="observations")navigate("observations");else renderObservationsHub($("content"));
  });
  const goDiag=el("button","이 WLC 수집 진단 열기");
  goDiag.addEventListener("click",()=>openDiagnostics(row.id));
  const goManual=el("button","이 WLC 수동 조사");
  goManual.addEventListener("click",()=>openManualInvestigation({kind:"wlc",id:row.id,label:row.id}));
  actions.append(goAp,goClient,goManual,goDiag);

  const basicSec=el("section",null,"obs-detail-section");
  basicSec.append(el("h4","등록 · 연결 · 자원"),table(["항목","관측값"],[
    ["WLC ID",row.id],
    ["호스트네임",row.hostname||"미확인"],
    ["관리 IP",row.management_ip||"권한 범위 외 / 미표시"],
    ["SSH 연결",row.ssh_connection?.label||"미확인"],
    ["CPU",row.cpu==null?"미측정":row.cpu+"%"],
    ["메모리",row.resource_collection?.memory_status==="not_collected"?"미수집 (로컬)":(row.memory==null?"미측정":row.memory+"%")],
    ["최근 수집 오류",row.recent_error||"보고 없음"],
    ["마지막 성공",kst(row.last_success_at)],
    ["다음 예정",kst(row.next_due_at)],
  ]));

  const clusterSec=el("section",null,"obs-detail-section");
  const m=row.membership||{};
  clusterSec.append(el("h4","클러스터 멤버십 · 부하"),table(["항목","관측값"],[
    ["멤버십 상태",(unified?.stateLabel?unified.stateLabel(m.state||"unknown"):m.state||"미확인")+(m.role?" ("+m.role+")":"")],
    ["교차 확인",crossLabels[row.cross_check?.status]||"미관측"],
    ["동시 Peer / 전체",(m.aligned_peer_observations??"미확인")+" / "+(m.peer_observations??0)],
    ["멤버십 시각 KST",kst(m.observed_at)],
    ["AP 부하",loadText(row.ap_load)],
    ["단말 부하",loadText(row.client_load)],
  ]));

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
}

async function openApDetail(apToken){
  if(!apToken||expired)return;
  obsHubState.returnToAp=null;
  const ticket={kind:"ap",id:apToken};
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  const out=$("detailBody");
  out.replaceChildren(el("p","물리 AP 상세 조회 중"));
  try{
    const d=await request("/api/observations/ap?"+new URLSearchParams({id:apToken}));
    if(expired||selected!==ticket)return;
    const actions=el("div",null,"obs-detail-actions");
    const reload=el("button","상세 다시 조회");
    reload.addEventListener("click",()=>openApDetail(apToken));
    const goDiag=el("button","소속 WLC 수집 진단");
    goDiag.addEventListener("click",()=>openDiagnostics(d.controller||""));
    const goHistory=el("button","대표 Radio 이력·추세 열기");
    goHistory.disabled=!d.anchor_radio_id;
    goHistory.addEventListener("click",()=>{if(d.anchor_radio_id){obsHubState.returnToAp=apToken;openRadio(d.anchor_radio_id);}});
    const goManual=el("button","이 물리 AP 수동 조사");
    goManual.addEventListener("click",()=>openManualInvestigation({kind:"ap",id:apToken,label:d.ap_name}));
    actions.append(reload,goHistory,goManual,goDiag);
    if(d.interest_group_id&&d.anchor_radio_id){
      actions.append(interestButton("aps",{id:d.interest_group_id,anchor:d.anchor_radio_id,ap_name:d.ap_name}));
    }

    const inv=d.inventory||{};
    const invSec=el("section",null,"obs-detail-section");
    invSec.append(el("h4","1. 인벤토리 및 물리 식별"),table(["항목","관측값"],[
      ["AP 이름",d.ap_name+(d.observed_names?.length>1?" (이명: "+d.observed_names.join(", ")+")":"")],
      ["소속 WLC",(d.controllers||[]).join(", ")||d.controller||"미확인"],
      ["물리 식별","Wired MAC·AAC 검증됨 (원시 MAC 비노출)"],
      ["모델",inv.model||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
      ["AP 그룹",inv.ap_group||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
      ["인벤토리 상태",inv.inventory_status||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
      ["활성 AP 목록",inv.active_listed||(d.source==="service"?"미수집 (서비스 공개 범위)":"미확인")],
    ]));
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
          const attText=unified?.radioAttestationText?unified.radioAttestationText(r):"현장 미승인";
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
        d.ssids.rows.map(b=>[b.ssid===""?"(빈 SSID)":b.ssid,b.bssid,b.band||"미확인",b.channel??"미확인",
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
      clSec.append(el("p","승인된 임시 단말 상세 ("+attCl.rows.length+"건 · Airtime 미수집 · DB 미저장)"),
        table(["임시 단말 ID","대역","Health %","ACK SNR dB","PHY Mbps","부분 점수","재시도 %","관측 시각 KST"],
          attCl.rows.map(c=>[clientButton(c),c.band,c.health??"미확인",c.snr??"미확인",c.last_phy_rate??"미확인",
            c.quality_score==null?"미확인":c.quality_score+" (부분)",c.station_retry==null?"미확인":c.station_retry.toFixed(1),kst(c.observed_at)])));
    }else{
      clSec.append(el("p",attCl.enabled?"이 AP에 해당하는 현재 승인 단말 상세 관측이 없습니다.":"단말 상세 수집 비활성 · 별도 현장 검증 필요"));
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
      histSec.append(el("p","현재 이 물리 AP에 연결된 승인 장애 이력이 없습니다."));
    }

    out.replaceChildren(
      el("h3",d.ap_name+" · 물리 AP 상세"),
      el("p","물리 식별된 AP 관측입니다. AP Up/Down이나 실제 서비스 장애 확정이 아니며 추가 SSH를 실행하지 않습니다."),
      actions, invSec, radioSec, ssidSec, clSec, histSec
    );
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","물리 AP 상세 정보를 찾을 수 없습니다. 목록에서 다시 선택하세요."));
  }
}

async function openDiagnostics(controllerFilter=""){
  if(expired)return;
  const ticket={kind:"diagnostics",id:controllerFilter||"all"};
  selected=ticket;incidentPanel=null;$("detail").hidden=false;
  const out=$("detailBody");
  out.replaceChildren(el("p","공통 수집 진단 조회 중"));
  try{
    const params=new URLSearchParams();
    if(controllerFilter)params.set("controller",controllerFilter);
    const d=await request("/api/observations/diagnostics"+(params.toString()?"?"+params:""));
    if(expired||selected!==ticket)return;
    const pub=d.publication||{};
    const headerNote="게시 상태: "+(pub.status==="ok"?"정상":(unified?.radioObsLabels?.[pub.status]||pub.status||"미확인"))+
      " · 마지막 게시 "+kst(d.published_at)+" · 추가 SSH 실행 없음";
    const rows=d.controllers||[];

    const controls=el("div",null,"diag-drawer-controls");
    const wlcLabel=el("label","진단 대상 WLC ");
    const wlcPick=el("select");
    wlcPick.id="diag-wlc-filter";
    wlcPick.append(new Option("전체 등록 WLC",""));
    const wlcIds=Array.from(new Set([
      ...registeredWlcCatalog.map(item=>item.id),
      ...rows.map(c=>c.controller),
      ...(controllerFilter?[controllerFilter]:[]),
    ].filter(Boolean)));
    for(const cid of wlcIds)wlcPick.append(new Option(cid,cid));
    wlcPick.value=controllerFilter||"";
    wlcPick.addEventListener("change",()=>openDiagnostics(wlcPick.value));
    wlcLabel.append(wlcPick);
    const refreshDiag=el("button","진단 새로 고침");
    refreshDiag.type="button";
    refreshDiag.addEventListener("click",()=>openDiagnostics(wlcPick.value));
    controls.append(wlcLabel,refreshDiag);

    const summaryTable=rows.length?table(
      ["WLC","SSH 연결","Radio 상태 / 사유","단말 Association / 사유","클러스터 AP Load","클러스터 단말 Load","다음 예정"],
      rows.map(c=>{
        const r=c.radio, a=c.association, cap=c.cluster_load?.ap, ccl=c.cluster_load?.client;
        const fmtReason=code=>unified?.radioReasonLabel?unified.radioReasonLabel(code):(code||"—");
        return [
          c.controller+(c.hostname?" ("+c.hostname+")":""),
          c.ssh_connection?.label||"미확인",
          r?(unified?.radioObsLabels?.[r.observation_status]||r.observation_status)+" · "+fmtReason(r.reason):"미확인",
          a?(unified?.radioObsLabels?.[a.status]||a.status)+" · "+fmtReason(a.reason):"미확인",
          cap?(cap.status+" · "+fmtReason(cap.reason)):"미확인",
          ccl?(ccl.status+" · "+fmtReason(ccl.reason)):"미확인",
          kst(c.next_due_at),
        ];
      })
    ):el("p","진단 대상 등록 WLC가 없습니다.");

    const children=[
      el("h3","공통 수집 진단"+(controllerFilter?" · "+controllerFilter:"")),
      el("p",headerNote),
      el("p","화면 표시·수집·파싱 지연은 실제 장비 또는 무선 장애 판정이 아닙니다."),
      controls,
      summaryTable,
    ];
    if(d.raw_capture_supported && desktopHost){
      const helpers=window.awqmDiagnosticsHelpers;
      const liveSlots=helpers?.getSnapshot?.()?.slots||[];
      const liveById=new Map(liveSlots.map(s=>[s.id,s]));
      const capSec=el("section",null,"obs-detail-section");
      capSec.id="diag-command-section";
      capSec.append(
        el("h4","WLC · 명령별 수집 상태 · 구조 진단 · 최근 원문 (추가 SSH 0회)"),
        el("p","기본 관제 목록에서 분리된 세부 수집 진단입니다. 실제 CLI 원문은 아래 ‘수집 원문 보기’를 명시적으로 클릭할 때만 권한 확인 후 표시합니다.","obs-legacy-note")
      );
      const wrap=el("div",null,"table-wrap"), tbl=el("table"), thead=el("thead"), htr=el("tr");
      for(const title of ["WLC","항목 / 명령","상태 · 파싱 이유","마지막 성공","최근 캡처","다음 예정","구조 진단 / 원문"])htr.append(el("th",title));
      thead.append(htr);tbl.append(thead);
      const tbody=el("tbody");
      tbody.id="diag-source-results";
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
          const capText=helpers?.captureSummaryText?helpers.captureSummaryText(src):(src.capture?.captured_at?kst(src.capture.captured_at):"—");
          const nextDue=slotCtx.running&&!slotCtx.retry_at?src.next_due_at:null;
          tr.append(
            el("td",c.controller+(c.hostname?" ("+c.hostname+")":"")),
            el("td",(src.label||src.command)+(src.command?" · "+src.command:"")),
            el("td",stateText),
            el("td",kst(src.last_success_at)),
            el("td",capText),
            el("td",kst(nextDue)),
          );
          const diagCell=helpers?.diagnosticsCell?helpers.diagnosticsCell(c.controller,src):el("td","—");
          const rawBtn=el("button","수집 원문 보기");
          rawBtn.type="button";
          rawBtn.className="raw-open diag-raw-open";
          rawBtn.addEventListener("click",()=>{
            window.localCapture?.openDiagnosticCapture(c.controller,src.command,src);
          });
          diagCell.append(rawBtn);
          tr.append(diagCell);
          tbody.append(tr);
        }
        for(const [lbl,entry] of [["클러스터 AP 부하",c.cluster_load?.ap],["클러스터 단말 부하",c.cluster_load?.client]]){
          if(!entry||!entry.command)continue;
          rowCount++;
          const tr=el("tr");
          tr.dataset.slot=c.controller;
          tr.dataset.command=entry.command;
          const cap=entry.capture;
          const fmtReason=code=>unified?.radioReasonLabel?unified.radioReasonLabel(code):(code||"—");
          tr.append(
            el("td",c.controller+(c.hostname?" ("+c.hostname+")":"")),
            el("td",lbl+" · "+entry.command),
            el("td",(entry.status||"미확인")+" · "+fmtReason(entry.reason)),
            el("td",kst(entry.last_success_at)),
            el("td",helpers?.captureSummaryText?helpers.captureSummaryText({capture:cap}):(cap?.captured_at?kst(cap.captured_at):"—")),
            el("td",kst(entry.next_due_at)),
          );
          const cell=el("td");
          if(cap&&cap.availability==="available"&&cap.snapshot_id&&cap.run_id&&Number.isSafeInteger(cap.captured_at)){
            const b=el("button","수집 원문 보기");
            b.type="button";
            b.className="raw-open diag-raw-open";
            b.addEventListener("click",()=>{
              window.localCapture?.openRecentCapture({
                owner:c.controller,command:entry.command,label:lbl,
                snapshot_id:cap.snapshot_id,run_id:cap.run_id,captured_at:cap.captured_at,
              });
            });
            cell.append(b);
          }else{
            cell.textContent=cap?.availability==="revoked"?"폐기됨":cap?.availability==="evicted"?"보관 한도":"미보관";
          }
          tr.append(cell);
          tbody.append(tr);
        }
      }
      if(rowCount){
        tbl.append(tbody);wrap.append(tbl);capSec.append(wrap);
      }else{
        capSec.append(el("p","보관 중인 로컬 명령별 진단·캡처 원문이 아직 없습니다."));
      }
      children.push(capSec);
    }else{
      children.push(el("p","서비스 호스트의 공개 화면에서는 원시 CLI 원문을 보관·표시하지 않습니다."));
    }
    out.replaceChildren(...children);
  }catch(e){
    if(!expired&&selected===ticket)out.replaceChildren(el("p","공통 수집 진단 정보를 조회할 수 없습니다."));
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

async function renderObservationsHub(parent){
  if(expired||!parent)return;
  const hub=el("section",null,"obs-hub");
  hub.id="obs-hub";
  const top=el("div",null,"obs-hub-top");
  top.append(el("h3","실시간 관측 (WLC · AP · 단말)"));
  const topTools=el("div",null,"panel-tools");
  const diagBtn=el("button","수집 진단");
  diagBtn.id="obs-open-diagnostics";
  diagBtn.addEventListener("click",()=>openDiagnostics(obsHubState.controller||""));
  const reloadBtn=el("button","관측 갱신");
  reloadBtn.addEventListener("click",()=>loadObsTab());
  topTools.append(diagBtn,reloadBtn);
  top.append(topTools);

  const statusLine=el("p","실시간 관측 자료를 불러오는 중…","obs-hub-status");
  statusLine.setAttribute("role","status");

  const tabBar=el("div",null,"obs-tabs");
  tabBar.setAttribute("role","tablist");
  tabBar.setAttribute("aria-label","실시간 관측 대상");
  for(const [key,label] of [["wlc","WLC"],["ap","AP"],["client","단말"]]){
    const b=el("button",label);
    b.type="button";b.dataset.obsTab=key;b.setAttribute("role","tab");
    b.setAttribute("aria-selected",String(obsHubState.tab===key));
    b.addEventListener("click",()=>{
      if(obsHubState.tab===key)return;
      if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
      obsHubState.tabQueries[obsHubState.tab]=qInput.value.trim();
      obsHubState.tab=key;obsHubState.q=obsHubState.tabQueries[key]||"";obsHubState.page=1;obsHubState.ssidKind="all";obsHubState.ssidValue="";
      clearDetail();renderObservationsHub(parent);
    });
    tabBar.append(b);
  }

  const subBar=el("div",null,"obs-subtabs");
  if(obsHubState.tab==="ap"){
    for(const [sub,label] of [["physical","물리 AP"],["radios","전체 Radio 비교"],["ssids","SSID / BSSID"]]){
      const b=el("button",label);
      b.type="button";b.dataset.apSubview=sub;
      b.setAttribute("aria-pressed",String(obsHubState.apSubView===sub));
      b.addEventListener("click",()=>{
        if(obsHubState.apSubView===sub)return;
        if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
        obsHubState.apSubView=sub;obsHubState.page=1;obsHubState.ssidKind="all";obsHubState.ssidValue="";
        clearDetail();renderObservationsHub(parent);
      });
      subBar.append(b);
    }
  }

  const filterForm=el("form",null,"obs-hub-filters");
  const qWrap=el("label","검색");
  const qInput=el("input");
  qInput.id="obs-hub-query";qInput.type="search";qInput.maxLength=128;qInput.autocomplete="off";
  qInput.value=obsHubState.q;
  qInput.placeholder=obsHubState.tab==="wlc"?"WLC ID · 호스트네임":obsHubState.tab==="client"?"임시 ID · AP · WLC":obsHubState.apSubView==="ssids"?"SSID · BSSID · AP명 · WLC":"AP명 · 모델 · SSID · BSSID";
  qWrap.append(qInput);
  const wlcWrap=el("label","WLC");
  const wlcSel=el("select");wlcSel.id="obs-hub-wlc";
  wlcSel.append(new Option("전체 WLC",""));
  for(const cid of obsHubState.wlcOptions)wlcSel.append(new Option(cid,cid));
  if(obsHubState.controller&&!obsHubState.wlcOptions.includes(obsHubState.controller))wlcSel.append(new Option(obsHubState.controller,obsHubState.controller));
  wlcSel.value=obsHubState.controller;
  wlcWrap.append(wlcSel);
  filterForm.append(qWrap,wlcWrap);

  let bandSel=null,freshSel=null,riskSel=null,ssidSel=null,ssidStatus=null;
  if(obsHubState.tab!=="wlc"){
    const bandWrap=el("label","대역");
    bandSel=el("select");bandSel.id="obs-hub-band";
    for(const [val,lbl] of [["","전체"],["2.4GHz","2.4 GHz"],["5GHz","5 GHz"],["6GHz","6 GHz"],["unknown","미확인"]])bandSel.append(new Option(lbl,val));
    bandSel.value=obsHubState.band;
    bandWrap.append(bandSel);filterForm.append(bandWrap);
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
    filterForm.append(fWrap,rWrap);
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
  const applyBtn=el("button","조회");applyBtn.type="submit";
  const clearBtn=el("button","초기화");clearBtn.type="button";clearBtn.id="obs-hub-reset";
  function readHubControls(){
    obsHubState.q=qInput.value.trim();
    obsHubState.tabQueries[obsHubState.tab]=obsHubState.q;
    obsHubState.controller=wlcSel.value;
    if(bandSel)obsHubState.band=bandSel.value;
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
    obsHubState.q="";obsHubState.tabQueries[obsHubState.tab]="";obsHubState.controller="";
    if(bandSel)obsHubState.band="";
    if(freshSel)obsHubState.freshness="";
    if(riskSel)obsHubState.risk_status="";
    if(ssidSel){obsHubState.ssidKind="all";obsHubState.ssidValue="";}
    obsHubState.page=1;
    renderObservationsHub(parent);
  });
  filterForm.append(applyBtn,clearBtn);
  filterForm.addEventListener("submit",e=>{
    e.preventDefault();
    if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
    readHubControls();
    loadObsTab();
  });
  qInput.addEventListener("input",()=>{
    if(obsHubState.debounceTimer)clearTimeout(obsHubState.debounceTimer);
    obsHubState.debounceTimer=setTimeout(()=>{
      obsHubState.debounceTimer=null;
      if(expired||!hub.isConnected)return;
      readHubControls();
      loadObsTab();
    },250);
  });
  for(const sel of [wlcSel,bandSel,freshSel,riskSel,ssidSel].filter(Boolean)){
    sel.addEventListener("change",()=>{
      if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
      readHubControls();
      loadObsTab();
    });
  }

  const body=el("div",null,"obs-hub-body");
  body.append(el("p","관측 자료를 불러오는 중…"));
  hub.append(top,statusLine,tabBar,...(subBar.childElementCount?[subBar]:[]),filterForm,body);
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

  async function loadObsTab(){
    if(expired||!hub.isConnected)return;
    const reqId=++obsHubState.serial;
    const params=new URLSearchParams({page:String(obsHubState.page),size:"50"});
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
      if(endpoint==="/api/radios"&&!params.has("q"))params.set("q","");
    }else if(obsHubState.tab==="client"){
      endpoint="/api/observations/clients";
    }
    body.setAttribute("aria-busy","true");
    try{
      const data=await request(endpoint+"?"+params);
      if(expired||!hub.isConnected||reqId!==obsHubState.serial)return;
      if(Array.isArray(data.registered_controllers)&&data.registered_controllers.length){
        syncWlcOptions(data.registered_controllers);
      }
      if(obsHubState.tab==="wlc"){
        syncWlcOptions((data.topology?.nodes||data.rows||[]).map(n=>n.id||n.controller));
        obsHubState.lastWlcRows=data.rows||[];
        statusLine.textContent="WLC 탭 · 등록 "+data.registered_total+"대 · 조회 "+data.total+"건 · 게시 "+kst(data.published_at)+" (추가 SSH 없음)";
        renderObsWlcBody(body,data);
      }else if(obsHubState.tab==="ap"){
        if(obsHubState.apSubView==="physical"){
          statusLine.textContent="AP 탭 (물리 AP) · 확인 물리 AP "+data.total+"대 · 게시 "+kst(data.published_at)+" (미식별 출처 관측 별도 분리)";
          renderObsApPhysicalBody(body,data);
        }else if(obsHubState.apSubView==="radios"){
          statusLine.textContent="AP 탭 (전체 Radio 비교) · 총 "+data.total+"개 Radio · 게시 "+kst(data.published_at);
          renderObsApRadiosBody(body,data);
        }else{
          statusLine.textContent="AP 탭 (SSID / BSSID) · SSID "+data.ssid_total+"개 · BSSID "+data.bssid_total+"건";
          renderObsApSsidsBody(body,data);
        }
      }else{
        const attTotal=data.attested_detail?.total??0;
        statusLine.textContent="단말 탭 · 승인 단말 상세 "+attTotal+"건 · 게시 "+kst(data.published_at)+" (일반 Association·승인 상세 분리)";
        renderObsClientsBody(body,data);
        const refreshAfter=data.attested_detail?.refresh_after;
        if(refreshAfter>0)setTimeout(()=>{
          if(!expired&&hub.isConnected&&reqId===obsHubState.serial&&obsHubState.tab==="client")loadObsTab();
        },refreshAfter*1000);
      }
    }catch(e){
      if(expired||!hub.isConnected||reqId!==obsHubState.serial)return;
      statusLine.textContent="관측 자료를 불러오지 못했습니다. 새로 고침으로 다시 확인하세요.";
      body.replaceChildren(el("p","현재 관측 조회 실패"));
    }finally{
      if(reqId===obsHubState.serial)body.setAttribute("aria-busy","false");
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
      out.push(table(
        ["WLC","호스트네임 / IP","SSH 연결","CPU / 메모리","멤버십 / 교차 확인","AP 부하 (Active/Standby)","단말 부하 (Active/Standby)","Radio 상태","마지막 성공 / 다음 예정"],
        rows.map(r=>{
          const b=el("button",r.id);
          b.dataset.focusKey="obs-wlc-"+r.id;
          b.addEventListener("click",()=>openWlcDetail(r));
          const idLine=[r.hostname||"이름 미확인",r.management_ip||null].filter(Boolean).join(" · ");
          const memTxt=r.resource_collection?.memory_status==="not_collected"?"미수집(로컬)":(r.memory==null?"미측정":r.memory+"%");
          const mState=(unified?.stateLabel?unified.stateLabel(r.membership?.state||"unknown"):r.membership?.state||"미확인")+
            " · "+(cross[r.cross_check?.status]||"미관측");
          const apL=r.ap_load?.data_source==="unavailable"?"미확인":(fmtC(r.ap_load?.active)+" / "+(r.ap_load?.standby==null?"미확인":fmtC(r.ap_load?.standby))+(r.ap_load?.official?"":" (보조)"));
          const clL=r.client_load?.data_source==="unavailable"?"미확인":(fmtC(r.client_load?.active)+" / "+fmtC(r.client_load?.standby));
          const rObs=r.radio_observation?(unified?.radioObsLabels?.[r.radio_observation.observation_status]||r.radio_observation.observation_status):"미확인";
          return [b,idLine,r.ssh_connection?.label||"미확인",(r.cpu==null?"미측정":r.cpu+"%")+" / "+memTxt,mState,apL,clL,rObs,kst(r.last_success_at)+" / "+kst(r.next_due_at)];
        })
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

  function renderObsApPhysicalBody(target,data){
    const out=[];
    out.push(el("p","Wired MAC·AAC 기반으로 물리 식별이 확인된 AP 목록입니다. 이름·IP만으로 임의 병합하지 않습니다.","obs-legacy-note"));
    const rows=data.rows||[];
    if(!rows.length){
      out.push(el("p","조건에 일치하는 확인된 물리 AP가 없습니다. 물리 식별 전 출처별 관측은 아래 별도 구획을 확인하세요."));
    }else{
      out.push(table(
        ["물리 AP","WLC","대역","Radio","최대 사용률 / 간섭률 / NF","관측 상태","기준선 참고 / 품질 검증","모델 / 그룹","관측 시각 KST"],
        rows.map(ap=>{
          const b=el("button",ap.ap_name);
          b.dataset.focusKey="obs-ap-"+ap.id;
          b.addEventListener("click",()=>openApDetail(ap.id));
          const metrics=(ap.max_utilization==null?"미측정":ap.max_utilization+"%")+" / "+
            (ap.max_interference==null?"미측정":ap.max_interference+"%")+" / "+
            (ap.worst_noise==null?"미측정":ap.worst_noise+" dBm");
          const obsLbl=unified?.radioObsLabels?.[ap.observation_status]||ap.observation_status||"미확인";
          const attLbl=(ap.attention_count>0?"참고 후보 "+ap.attention_count+"건":"참고 기준선 이내/미측정")+" · "+
            (ap.attestation_status==="attested"?"현장 승인 ("+(radioPolicyLabels[ap.risk_status]||ap.risk_status)+")":"현장 미승인");
          const metaTxt=(ap.model||"—")+" / "+(ap.ap_group||"—");
          return [b,(ap.controllers||[]).join(", ")||ap.controller,(ap.bands||[]).join(", ")||"미확인",
            ap.fresh_radio_count+" / "+ap.radio_count,metrics,obsLbl,attLbl,metaTxt,kst(ap.observed_at)];
        })
      ));
      out.push(renderObsPager(data.total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    }

    const unid=data.unidentified||{};
    const rawRef=unid.raw_radio_reference||{count:0,rows:[]};
    const storedUnid=unid.stored_without_physical_id||{count:0,rows:[]};
    const deskUnid=unid.desktop_source_aps||{count:0,rows:[]};
    if(rawRef.count>0||storedUnid.count>0||deskUnid.count>0){
      const box=el("section",null,"obs-unidentified-box");
      box.append(
        el("h4","물리 식별 미확정 · 출처별 원본 관측 (물리 AP 목록과 분리)"),
        el("p",unid.note||"물리 AP 식별이 불명확한 관측은 별도 표시합니다.")
      );
      if(rawRef.count>0){
        box.append(el("p","원본 Radio 미식별 참고 ("+rawRef.count+"건)"),
          table(["출처 WLC","보고 AP명","대역","채널","사용률 %","간섭률 %","NF dBm","관측 시각 KST","사유"],
            (rawRef.rows||[]).map(r=>[r.controller,r.ap_name,r.band,r.channel??"미측정",r.utilization??"미측정",r.interference??"미측정",r.noise??"미측정",kst(r.observed_at),unified?.radioReasonLabel?unified.radioReasonLabel(r.identification_reason):r.identification_reason])));
      }
      if(storedUnid.count>0){
        box.append(el("p","물리 AP ID 미보유 저장 Radio ("+storedUnid.count+"건 · 이력 조회만 가능, 물리 AP 미병합)"),
          table(["출처 WLC","보고 AP명","대역","채널","사용률 %","관측 시각 KST","Radio 상세"],
            (storedUnid.rows||[]).map(r=>{
              const b=el("button","Radio 상세");b.addEventListener("click",()=>openRadio(r.id));
              return [r.controller,r.ap_name,r.band,r.channel??"미측정",r.utilization??"미측정",kst(r.observed_at),b];
            })));
      }
      if(deskUnid.count>0){
        box.append(el("p","로컬 캐시 출처별 AP 관측 ("+deskUnid.count+"건 · 물리 AP 매핑 미확정)"),
          table(["출처 WLC","보고 AP명","그룹","모델","상태","활성 목록"],
            (deskUnid.rows||[]).map(r=>[r.controller,r.ap_name,r.ap_group||"미확인",r.model||"미확인",r.status||"미확인",r.active_listed||"미확인"])));
      }
      out.push(box);
    }
    target.replaceChildren(...out);
  }

  function renderObsApRadiosBody(target,data){
    const out=[];
    out.push(el("p","AP 보조 보기 · 전체 Radio 비교입니다. 각 Radio를 선택하면 시계열 이력(원본·5분·1시간·CSV/HTML)·동일 물리 AP·RF Neighbor·수동 정밀 예약으로 이동합니다.","obs-legacy-note"));
    const rows=data.rows||[];
    if(!rows.length){
      out.push(el("p","조건에 일치하는 Radio 관측이 없습니다."));
    }else{
      out.push(table(
        ["AP","WLC","대역","채널","사용률 %","간섭률 %","NF dBm","관측 상태","기준선 참고","품질 검증 / 점수","위험 관측","관측 시각 KST"],
        rows.map(r=>{
          const b=el("button",r.ap_name);
          b.dataset.focusKey="radio-"+r.id;
          b.addEventListener("click",()=>openRadio(r.id));
          const cell=el("div");cell.append(b);
          if(r.incident_id){
            const incBtn=el("button","위험 이력");
            incBtn.addEventListener("click",()=>openIncident(r.incident_id));
            cell.append(incBtn);
          }
          const obsText=unified?.radioObservationText?unified.radioObservationText(r):(r.freshness==="observed"?"최근 관측":"오래됨");
          const attText=unified?.radioAttestationText?unified.radioAttestationText(r):"현장 미승인";
          const refText=r.observation_attention?(unified?.observationAttentionText?unified.observationAttentionText(r.observation_attention):r.observation_attention.status):"미확인";
          const riskText=r.risk_status==="UNKNOWN"?"미확인":(radioPolicyLabels[r.risk_status]||r.risk_status);
          return [cell,r.controller,r.band,r.channel??"미측정",r.utilization??"미측정",r.interference??"미측정",r.noise??"미측정",
            obsText,refText,attText+(r.quality_score!=null?" ("+r.quality_score+")":""),riskText,kst(r.observed_at)];
        })
      ));
      out.push(renderObsPager(data.total,data.page,data.size,p=>{obsHubState.page=p;loadObsTab();}));
    }
    target.replaceChildren(...out);
  }

  function renderObsApSsidsBody(target,data){
    const out=[];
    syncSsidSelect(data.ssid_options,data.available);
    if(!data.available){
      out.push(el("p",data.note||(unified?.radioReasonLabel?unified.radioReasonLabel(data.reason):"SSID/BSSID 자료가 없습니다.")));
      target.replaceChildren(...out);
      return;
    }
    out.push(el("p",data.note||"","obs-legacy-note"));
    if(obsHubState.ssidKind==="exact"){
      const clearSsid=el("button","선택 SSID 해제 ("+formatExactSsid(obsHubState.ssidValue)+")");
      clearSsid.type="button";
      clearSsid.addEventListener("click",()=>{obsHubState.ssidKind="all";obsHubState.ssidValue="";obsHubState.page=1;loadObsTab();});
      out.push(clearSsid);
    }
    if(data.ssids?.length){
      out.push(el("h4","SSID 전체 집계 ("+data.ssid_total+"개)"),
        table(["SSID","BSSID 수","AP 수","WLC","대역","BSS 연결 수 합계","연관 단말 집계 합계"],
          data.ssids.map(s=>{
            const label=s.is_empty?"(빈 SSID)":s.ssid;
            const b=el("button",label);
            b.type="button";
            b.addEventListener("click",()=>{obsHubState.ssidKind="exact";obsHubState.ssidValue=s.ssid;obsHubState.page=1;loadObsTab();});
            return [b,s.bssid_count,s.ap_count,(s.wlcs||[]).join(", "),(s.bands||[]).join(", "),
              s.bss_clients_sum==null?"미측정":String(s.bss_clients_sum),s.assoc_clients_sum==null?"미측정":String(s.assoc_clients_sum)];
          })));
    }
    out.push(el("h4","BSSID 목록 ("+data.bssid_total+"건)"));
    if(data.bssids?.length){
      out.push(table(["SSID","BSSID","AP","WLC","대역","채널","BSS 연결 수","연관 단말","관측 시각"],
        data.bssids.map(b=>[b.ssid===""?"(빈 SSID)":b.ssid,b.bssid,b.ap_name,b.controller,b.band||"미확인",b.channel??"미확인",
          b.bss_clients==null?"미측정":String(b.bss_clients),b.assoc_clients==null?"미측정":String(b.assoc_clients),b.bss_at||"—"])));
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
    addCap("승인된 Health / SNR / PHY",(cap.attested_health_snr?.enabled?"활성 · ":"비활성 · ")+(cap.attested_health_snr?.scope||"별도 승인 필요"),Boolean(cap.attested_health_snr?.enabled));
    addCap("Station Stats 재시도율",cap.station_retry_stats?.scope||"별도 Station 승인 필요",Boolean(cap.attested_health_snr?.enabled));
    addCap("단말별 Airtime","미지원 · 미수집 · "+(cap.client_airtime?.note||"단말별 Airtime은 제공·추정하지 않습니다."),false);
    addCap("보호된 단말 접속 이력 (30일)",cap.association_history?.note||"서비스 관리자 승인 범위 전용",Boolean(cap.association_history?.permitted&&cap.association_history?.enabled));
    capCard.append(grid);
    if(cap.association_history?.permitted&&!desktopHost){
      const adminBtn=el("button","운영 관리에서 보호된 단말 접속 이력 조회");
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
      el("h4","승인된 단말 상세 관측 ("+(att.enabled?"활성":"비활성")+" · "+att.total+"건)"),
      el("p",att.enabled?"현장 승인된 AP 정밀 조회의 임시 단말 관측입니다. MAC·SSID 원문 미표시, DB 미저장. 품질은 Health·ACK SNR 기반 부분 점수이며 별도 검증된 Station Stats는 성공 프레임 중 재시도 비율만 표시합니다. Airtime은 미확인이며 RF03은 별도 승인된 동시간대 재시도·비교 단말 저하 후보로 원인 확정이 아닙니다.":"단말 상세 수집 비활성 · 별도 현장 검증 필요","obs-legacy-note")
    );
    if(!att.rows?.length){
      out.push(el("p",att.enabled?"현재 조건에 일치하는 승인 단말 상세 관측이 없습니다. 단말이 없거나 정상이라는 의미는 아닙니다.":"승인된 단말 상세 수집을 활성화하면 이곳에 표시됩니다."));
    }else{
      const txActivity={successful_tx_observed:"증가 관측",no_successful_tx_increase:"성공 Tx 증가 없음"};
      out.push(table(
        ["임시 단말 ID","AP","WLC","대역","Health %","ACK SNR dB","최근 PHY Mbps","부분 품질 점수","성공 Tx 관측","성공 프레임 재시도 %","통계 구간","Airtime","간접 후보","비교 단말 저하","관측 시각 KST"],
        att.rows.map(r=>[clientButton(r),r.ap_name,r.controller,r.band,r.health??"미확인",r.snr??"미확인",r.last_phy_rate??"미확인",
          r.quality_score==null?"미확인":r.quality_score+" (부분)",txActivity[r.station_tx_activity]||"미확인",
          r.station_retry==null?"미확인":r.station_retry.toFixed(1),
          r.station_start==null?"미확인":kst(r.station_start)+" ~ "+kst(r.station_end),
          "미확인 (미수집)",r.candidate==="RF03"?"RF03 · 낮은 신뢰도":"미확인",
          r.peer_comparable==null?"미확인":r.peer_degraded+" / "+r.peer_comparable,kst(r.observed_at)])
      ));
      out.push(renderObsPager(att.total,att.page,att.size,p=>{obsHubState.page=p;loadObsTab();}));
    }
    target.replaceChildren(...out);
  }

  return loadObsTab();
}

const incidentsHubState={tab:"current",targetKind:"wlc",targetId:"",targetLabel:"",resolution:"raw",hours:"24",endValue:"",autoRun:false,serial:0,reload:null};
const manualFindingLabels={danger:"기준선 위험 참고",watch:"기준선 주의 참고",incomplete:"일부 지표 누락 (정상 아님)",normal_reference:"기준선 이내 (참고)",unmeasured:"저장 표본 없음"};

function openManualInvestigation(spec={}){
  if(expired)return;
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

async function renderIncidentsHub(parent){
  if(expired||!parent)return;
  const hub=el("section",null,"inc-hub");
  hub.id="incidents-hub";
  const top=el("div",null,"obs-hub-top");
  top.append(el("h3","장애 관리 (현재 이상 관측 · 장애 이력 · 수동 조사)"));
  const topTools=el("div",null,"panel-tools");
  const diagBtn=el("button","수집 진단");
  diagBtn.type="button";diagBtn.id="inc-open-diagnostics";
  diagBtn.addEventListener("click",()=>openDiagnostics(boardFilters.controller||""));
  const reloadBtn=el("button","갱신");
  reloadBtn.type="button";
  reloadBtn.addEventListener("click",()=>incidentsHubState.reload?.());
  topTools.append(diagBtn,reloadBtn);
  top.append(topTools);

  const tabBar=el("div",null,"obs-tabs inc-tabs");
  tabBar.setAttribute("role","tablist");
  tabBar.setAttribute("aria-label","장애 관리 분류");
  for(const [key,label] of [["current","현재 이상 관측"],["history","장애 이력"],["manual","수동 조사"]]){
    const b=el("button",label);
    b.type="button";b.dataset.incTab=key;b.setAttribute("role","tab");
    b.setAttribute("aria-selected",String(incidentsHubState.tab===key));
    b.addEventListener("click",()=>{
      if(incidentsHubState.tab===key)return;
      incidentsHubState.tab=key;
      incidentsHubState.autoRun=false;
      clearDetail();
      renderIncidentsHub(parent);
    });
    tabBar.append(b);
  }

  const body=el("div",null,"obs-hub-body");
  hub.append(top,tabBar,body);
  parent.replaceChildren(hub);

  if(incidentsHubState.tab==="history"){
    const host=el("div");host.id="incidents-history-host";
    body.replaceChildren(host);
    incidentsHubState.reload=()=>loadIncidents(host);
    return loadIncidents(host);
  }

  if(incidentsHubState.tab==="current"){
    async function loadCurrent(){
      if(expired||!hub.isConnected)return;
      const reqId=++incidentsHubState.serial;
      body.setAttribute("aria-busy","true");
      body.replaceChildren(el("p","현재 이상 관측과 미종료 정식 위험 이력을 불러오는 중…"));
      try{
        const end=Math.floor(Date.now()/1000)+1,start=Math.max(0,end-365*86400);
        const ovParams=scopeParams(boardFilters);
        const incParams=new URLSearchParams({page:"1",size:"50",status:"open",start:String(start),end:String(end)});
        if(boardFilters.controller)incParams.set("controller",boardFilters.controller);
        const [ov,inc]=await Promise.all([
          request("/api/operations/overview"+(ovParams.toString()?"?"+ovParams:"")),
          request("/api/incidents?"+incParams),
        ]);
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        syncGlobalWlcOptions(ov.controllers||[]);
        if($("last-published"))$("last-published").textContent="마지막 게시 "+kst(ov.published_at)+" KST";

        const out=[];
        out.push(el("p","관측 기반 확인 후보(현장 미검증 기준선 참고)와 현장 승인 정식 위험 이력을 분리 표시합니다. 실제 서비스 영향 및 원인은 미확인입니다.","obs-legacy-note"));

        const att=ov.radio_attention?.observation_candidates||{};
        const candSec=el("section",null,"inc-section");
        candSec.id="inc-current-candidates";
        candSec.append(
          el("h4","1. 관측 기반 Radio 확인 후보 (현장 미검증 기준선 참고)"),
          el("p","기준선(사용률 50/75% · 간섭률 10/30% · NF >-90/>-80 dBm) 초과 관측 참고입니다. 정식 장애(Incident)를 자동 생성하거나 현장 승인을 대체하지 않습니다.","obs-legacy-note")
        );
        const obsReady=Boolean(ov.available && att.status && att.status!=="unavailable");
        const summaryParts=[];
        if(obsReady){
          summaryParts.push("위험 참고 "+(att.danger_count??0)+"건");
          summaryParts.push("주의 참고 "+(att.watch_count??0)+"건");
          summaryParts.push("평가 "+(att.evaluated_rows??0)+" / "+(att.scope_rows??0)+" Radio");
          summaryParts.push("미측정 "+(att.unmeasured_rows??0)+"건");
          if(att.truncated)summaryParts.push("상위 "+(att.displayed_count??att.items?.length??0)+"건 표시");
        }else{
          summaryParts.push("현재 관측 확인 불가 (실제 정상 상태 확정 아님)");
        }
        candSec.append(el("p",summaryParts.join(" · "),"attention-summary"));
        const cands=Array.isArray(att.items)?att.items:[];
        if(cands.length){
          candSec.append(table(
            ["AP","WLC","대역","채널","수준","사용률 %","간섭률 %","NF dBm","기준 초과 사유","관측 시각 KST","조회"],
            cands.map(item=>{
              const badge=el("span",item.status==="danger"?"위험 참고":"주의 참고","attention-badge");
              badge.dataset.level=item.status||"watch";
              const act=el("div",null,"obs-detail-actions");
              const bRadio=el("button","Radio 상세");
              bRadio.type="button";
              bRadio.addEventListener("click",()=>openRadio(item.id));
              const bManual=el("button","수동 조사");
              bManual.type="button";
              bManual.addEventListener("click",()=>openManualInvestigation({kind:"radio",id:item.id,label:item.ap_name+" · "+item.band}));
              act.append(bRadio,bManual);
              const reasons=(item.triggers||[]).map(r=>r.summary||r.metric).join(" · ")||"기준선 참고";
              return [item.ap_name,item.controller,item.band,item.channel??"미측정",badge,
                item.utilization??"미측정",item.interference??"미측정",item.noise??"미측정",
                reasons,kst(item.observed_at),act];
            })
          ));
        }else{
          candSec.append(el("p",obsReady?"현재 기준선 초과 확인 후보가 없습니다. 미측정 구간이 있거나 실제 서비스 문제는 별도 확인이 필요합니다.":"최근 게시 관측이 유효하지 않아 확인 후보를 표시할 수 없습니다."));
        }
        out.push(candSec);

        const openSec=el("section",null,"inc-section");
        openSec.id="inc-current-formal";
        openSec.append(
          el("h4","2. 현장 승인 정식 위험 관측 (미종료 · 확인 불가)"),
          el("p","현장 품질 승인된 Radio의 정책 위험 이력입니다. 관측 기반 확인 후보와 별개이며 실제 서비스 장애를 확정하지 않습니다.","obs-legacy-note")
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
                return [b,r.controller,r.band,kst(r.first_at),kst(r.last_at),
                  incidentLabels[r.display_state]||r.display_state,
                  (r.evidence?.candidates||[]).map(x=>candidateLabels[x.code]||x.code).join(" / ")||"원인 미확인",
                  r.review?(verdictLabels[r.review.verdict]||r.review.verdict)+(r.review_current?"":" · 이전 근거"):"미검증",act];
              })));
        }else{
          const goManual=el("button","수동 조사 탭에서 보유 이력 분석");
          goManual.type="button";
          goManual.addEventListener("click",()=>{incidentsHubState.tab="manual";renderIncidentsHub(parent);});
          openSec.append(el("p","현재 미종료 정식 위험 이력이 없습니다. 자동 감지 기록이 없어도 수동 조사 탭에서 보유 저장 이력으로 VOC를 분석할 수 있습니다."),goManual);
        }
        out.push(openSec);
        body.replaceChildren(...out);
      }catch(e){
        if(!expired&&hub.isConnected&&reqId===incidentsHubState.serial){
          body.replaceChildren(el("p","현재 이상 관측 정보를 불러오지 못했습니다. 새로 고침으로 다시 시도하세요."));
        }
      }finally{
        if(reqId===incidentsHubState.serial)body.setAttribute("aria-busy","false");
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
  for(const [val,lbl] of [["wlc","WLC"],["ap","물리 AP"],["radio","Radio"],["client","현재 승인 임시 단말"]]){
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

  async function populateTargets(){
    if(expired||!hub.isConnected)return;
    const kind=kindSel.value;
    const reqId=++incidentsHubState.serial;
    targetSel.disabled=true;
    targetSel.replaceChildren(new Option("목록 불러오는 중…",""));
    try{
      const opts=[];
      if(kind==="wlc"){
        const d=await request("/api/observations/wlcs?page=1&size=50");
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.rows||[]){
          opts.push([r.id,r.id+(r.hostname?" ("+r.hostname+")":"")]);
        }
      }else if(kind==="ap"){
        const d=await request("/api/observations/aps?page=1&size=50");
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.rows||[]){
          opts.push([r.id,r.ap_name+" · "+(r.controller||"WLC 미확인")]);
        }
      }else if(kind==="radio"){
        const d=await request("/api/radios?page=1&size=50&q=");
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.rows||[]){
          opts.push([r.id,r.ap_name+" · "+r.band+" ("+r.controller+")"]);
        }
      }else{
        const d=await request("/api/observations/clients?page=1&size=50");
        if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
        for(const r of d.attested_detail?.rows||[]){
          opts.push([r.id,"임시 단말 "+r.id.slice(0,16)+" · "+r.ap_name+" ("+r.controller+")"]);
        }
      }
      targetSel.replaceChildren();
      if(incidentsHubState.targetKind===kind&&incidentsHubState.targetId&&!opts.some(([id])=>id===incidentsHubState.targetId)){
        opts.unshift([incidentsHubState.targetId,(incidentsHubState.targetLabel||incidentsHubState.targetId)+" (선택 대상)"]);
      }
      if(!opts.length){
        targetSel.append(new Option(kind==="client"?"현재 승인된 임시 단말 없음 (직접 ID 입력 가능)":"선택 가능한 대상 없음",""));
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
    if(expired||!hub.isConnected)return;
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

    const reqId=++incidentsHubState.serial;
    runBtn.disabled=true;
    resultBox.replaceChildren(el("p","저장된 과거 이력과 기존 장애 연결을 분석 중… (추가 SSH 0회)"));
    const q=new URLSearchParams({
      target_kind:kind,target_id:targetId,
      start:String(startSec),end:String(endSec),resolution:resSel.value,
    });
    try{
      const report=await request("/api/incidents/manual-investigation?"+q);
      if(expired||!hub.isConnected||reqId!==incidentsHubState.serial)return;
      renderManualReport(report,q);
    }catch(e){
      if(!expired&&hub.isConnected&&reqId===incidentsHubState.serial){
        const msg=e.status===400?"입력 대상 ID 형식 또는 보존 기간(원본 7일·5분 30일·1시간 365일)을 확인하세요."
          :e.status===403?"수동 조사 열람 권한이 부족합니다."
          :"수동 조사 분석을 수행하지 못했습니다. 저장소 상태를 확인하고 다시 시도하세요.";
        resultBox.replaceChildren(el("p",msg));
      }
    }finally{
      if(reqId===incidentsHubState.serial)runBtn.disabled=false;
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
      metric("현장 품질 검증",report.validation_state?.field_quality==="attested_present"?"일부 승인 포함":"미승인/만료"),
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

    if(t.kind==="client"||(report.current_attested_clients&&report.current_attested_clients.length)){
      const clSec=el("section",null,"inc-section");
      clSec.id="manual-inv-clients";
      clSec.append(el("h4","3. 현재 승인된 임시 단말 관측 (과거 시계열 미저장)"));
      const clRows=report.current_attested_clients||[];
      if(clRows.length){
        clSec.append(
          el("p","현재 메모리 내 승인 임시 단말 관측만 참고 표시합니다. 과거 단말 시계열·Airtime은 DB에 저장하거나 복원하지 않습니다.","obs-legacy-note"),
          table(["임시 단말 ID","AP","WLC","대역","Health %","ACK SNR dB","부분 점수","관측 시각 KST"],
            clRows.map(c=>[clientButton(c),c.ap_name,c.controller,c.band,c.health??"미확인",c.snr??"미확인",c.quality_score??"미확인",kst(c.observed_at)]))
        );
      }else{
        clSec.append(el("p","선택한 임시 단말이 만료되었거나 현재 승인 목록에 없습니다. 미저장 과거 단말 데이터는 복원할 수 없습니다."));
      }
      out.push(clSec);
    }

    resultBox.replaceChildren(...out);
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

function renderBoard(c) {
  if(!overviewData){c.append(el("p",overviewError || "저장된 관측 조회 중"));return;}
  unified.renderView(c,view,overviewData,{
    navigate,radio:openRadio,incident:openIncident,diagnostics:()=>openDiagnostics(boardFilters.controller||""),
    notify:notice,limited:Object.values(boardFilters).some(Boolean),
    hours:()=>trendHours,setHours:value=>{trendHours=value;render();},trend:drawTrend,
    paused:()=>refreshPaused,togglePause:()=>{refreshPaused=!refreshPaused;render();if(!refreshPaused)refresh(true);},
    controller:id=>{
      syncGlobalWlcOptions([id]);
      $("global-wlc").value=id;boardFilters={controller:id};
      obsHubState.tabQueries[obsHubState.tab]=obsHubState.q;
      obsHubState.tab="ap";obsHubState.apSubView="physical";obsHubState.controller=id;obsHubState.page=1;
      obsHubState.q="";obsHubState.tabQueries.ap="";
      navigate("observations");
    }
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
  if(view==="observations"){return renderObservationsHub(c);}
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
    c.append(el("p","검색어 “"+(submittedSearch||"전체")+"” · WLC "+(submittedFilters.controller||"전체")+" · 대역 "+(submittedFilters.band==="unknown"?"미확인":(submittedFilters.band||"전체"))+" · 장애 이력은 최근 365일 기준"));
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
          el("p","단말 접속 이력 구성 "+(a.pseudonymous_association_history?"사용":"미구성")+" · 조회 시점에 WLC별 승인 유효기간을 확인합니다."),
          el("p","역할은 보호된 로컬 web.json에서, 분석 근거는 서비스의 로컬 승인 설정에서 관리합니다."),
          maintenancePanel(a.maintenance),selectedHistoryCapacityPanel(a.selected_history_capacity));
      }catch(e){if(!expired)out.textContent="관리자 상태 조회 불가";}
    });
    c.append(b,out,operationsPanel(),jobsPanel(),associationPanel(),selectedHistoryPanel(),cl02HistoryPanel());return;
  }
  if(!snapshot){c.append(el("p","자료 확인 중"));return;}
  if(view==="overview"){const k=el("div",null,"kpis");k.append(metric("관측 WLC",snapshot.coherent_controllers==null?null:snapshot.coherent_controllers+" / "+snapshot.expected_controllers),metric("저장된 Radio",snapshot.inventory_radios),metric("현재 매핑 Radio",snapshot.mapped_radios),metric("활성 단말 관측",snapshot.active_clients));c.append(k,el("p","최근 게시: "+kst(snapshot.published_at)+" · "+(snapshot.available?"관측 자료 제공":"현재 관측 확인 불가")),clusterPanel(snapshot.cluster));}
}
async function refresh(force=false){
  if(expired||busy&&!force)return;
  if(view==="observations"){
    if(desktopHost && force)window.awqmRefreshDevices?.();
    if($("obs-hub")?.isConnected && obsHubState.reload)return obsHubState.reload();
    return renderObservationsHub($("content"));
  }
  if(listView(view)){
    if($("incidents-hub")?.isConnected && incidentsHubState.reload)return incidentsHubState.reload();
    return renderIncidentsHub($("content"));
  }
  if(deviceSection(view)){if(force)window.awqmRefreshDevices?.();return;}
  const board=Boolean(unified && boardView(view));
  if(!board && view!=="overview"){if(force)render();return;}
  const serial=++revision;
  busy=true;
  const c=$("content");
  c.setAttribute("aria-busy","true");
  try {
    const params=scopeParams(boardFilters);
    if(!board){params.set("page",String(page));params.set("q",$("search").value || boardFilters.q || "");}
    const data=await request((board?"/api/operations/overview?":"/api/radios?")+params);
    if(serial!==revision||expired)return;
    if(board){overviewData=data;overviewError="";syncGlobalWlcOptions(data.controllers||[]);updateScopeBar();}else snapshot=data;
    if($("last-published"))$("last-published").textContent="마지막 게시 "+kst(data.published_at)+" KST";
    const pubState=data.radio_observation?.publication;
    const unavailableDetail=pubState?.status==="storage_failed"?"저장 실패":"게시 지연";
    const unavailableReason=pubState?.reason && unified?.radioReasonLabel ? " ("+unified.radioReasonLabel(pubState.reason)+")" : "";
    notice(data.available?(data.paused?"수집 일시 중지 · 마지막 저장 관측":"저장된 관측 · 관측 성공과 현장 승인 품질 평가는 별도로 표시됩니다."):"최근 관측 확인 불가 · "+unavailableDetail+unavailableReason+" · 마지막 관측 시각을 확인하세요 (실제 장비 장애 판정 아님).");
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
  selected=null;incidentPanel=null;obsHubState.returnToAp=null;$("detail").hidden=true;$("detailBody").replaceChildren();
}
function setLocation(v){
  if(unified){document.body.dataset.screen=v;$("current-location").textContent=names[v];}
  for(const b of $("nav").querySelectorAll("button")){
    if(b.dataset.view===v)b.setAttribute("aria-current","page");
    else b.removeAttribute("aria-current");
  }
  $("search").disabled=unified || v!=="overview";
  $("list-filter").hidden=$("search").disabled;
  if(unified){
    if($("scope-note"))$("scope-note").textContent="";
    updateScopeBar();
    $("restore-target").hidden=!viewContext.get(v)?.target;
    window.awqmDevicePanel?.(v);
  }
}
function navigate(v){
  if(expired||!Object.hasOwn(names,v)||view===v)return;
  const c=$("content");
  viewContext.set(view,{page,incidentPage,query:$("search").value,
    scroll:window.scrollY,tableScroll:Array.from(c.querySelectorAll(".table-wrap"),n=>[n.scrollLeft,n.scrollTop]),
    target:incidentPanel?{kind:"incident",id:incidentPanel.id}:selected?.id&&["radio","client","ap","diagnostics"].includes(selected.kind)?{kind:selected.kind,id:selected.id}:selected?.id&&!selected.kind?{kind:"radio",id:selected.id}:null});
  revision++;incidentVersion++;obsHubState.serial++;incidentsHubState.serial++;busy=false;clearDetail();
  refreshSearchClients=null;view=v;
  const previous=viewContext.get(v);
  page=previous?.page||1;incidentPage=previous?.incidentPage||1;
  $("search").value=previous?.query||"";
  if(!deviceSection(v))notice("");
  if($("last-published"))$("last-published").textContent="";
  setLocation(v);
  snapshot=null;overviewData=null;overviewError="";
  let action=render();
  if(boardView(v)){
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
if(unified)window.awqmSyncRegisteredWlcs=slots=>syncGlobalWlcOptions(slots,{source:"devices"});
if(desktopHost)window.awqmDeviceScopeChanged=closed=>{
  if(expired)return;
  if(obsHubState.debounceTimer){clearTimeout(obsHubState.debounceTimer);obsHubState.debounceTimer=null;}
  revision++;incidentVersion++;busy=false;
  overviewData=null;trendCache=null;overviewError="";snapshot=null;
  viewContext.clear();clearDetail();$("restore-target").hidden=true;
  if(closed){invalidate();return;}
  sessionGeneration++;interestSyncSeq++;interestTargets.clear();knownServerUnloaded=0;
  boardFilters={};page=incidentPage=1;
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
  clearDetail();page=1;
  if(view==="overview"){snapshot=null;render();refresh(true);}
});
function closeAndFocus(){
  clearDetail();
  if(lastFocus?.isConnected)lastFocus.focus();
  else $("nav").querySelector('[aria-current="page"]')?.focus();
}
$("close").addEventListener("click",closeAndFocus);
if(unified){
  $("refresh").addEventListener("click",()=>refresh(true));
  if($("topbar-diagnostics"))$("topbar-diagnostics").addEventListener("click",()=>{
    if(expired)return;
    openDiagnostics(view==="observations"?(obsHubState.controller||""):(boardFilters.controller||""));
  });
  $("global-wlc").addEventListener("change",()=>{
    if(expired)return;
    const controller=$("global-wlc").value;
    if(view==="observations"){
      obsHubState.controller=controller;obsHubState.page=1;
      boardFilters=controller?{controller}:{};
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
    if(previous)({radio:openRadio,client:openClient,incident:openIncident,ap:openApDetail,diagnostics:id=>openDiagnostics(id==="all"?"":id)})[previous.kind]?.(previous.id);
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
  }else if(view==="results"){if(refreshSearchClients)refreshSearchClients();}
  else if(!deviceSection(view) && (!unified || (!refreshPaused || view!=="noc") && (boardView(view)||view==="observations")))refresh();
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
        if(boardView(view)||view==="observations")schedulePublicationRefresh();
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

