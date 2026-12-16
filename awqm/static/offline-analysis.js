"use strict";
(()=>{
  const host=window.AwqmUnified;
  if(!host?.desktop)return;
  const labels={wlc:"WLC",ap_availability:"AP 가용성",radio:"Radio",hourly_quality:"시간별 품질",ap_incidents:"AP 장애",
    ap_hang:"AP Hang",area_quality:"구역 품질",client_totals:"단말 집계",hourly_client_peaks:"Radio별 시간대 단말 피크"};
  const observationLegend="0은 실제 관측값이고, —는 저장된 유효값이 없다는 뜻입니다. 저장 기록만으로는 미수집·미측정·보관 만료를 구분할 수 없습니다.";
  const states={not_collected:"수집하지 않은 항목",unavailable:"자료 없음",excluded:"내보내기에서 제외"};
  const reasons={"An analysis password is required":"암호화된 파일입니다. 파일 암호를 입력하세요.",
    "Wrong password or modified analysis package":"암호가 맞지 않거나 파일이 변경되었습니다.",
    "Comparison needs equal non-overlapping windows up to 24 hours":"서로 겹치지 않는 같은 길이의 기간을 입력하세요. 각 기간은 최대 24시간입니다.",
    "Comparison must stay inside the recorded request and cutoff":"두 기간 모두 파일의 요청 범위와 기준 시각 이내여야 합니다.",
    "Duplicate raw observation in comparison":"같은 시각에 중복된 원시 관측이 있어 비교하지 않았습니다.",
    "Narrow the comparison to 2500 matching records per window":"각 기간의 대상 관측이 2,500건 이내가 되도록 줄이세요.",
    "Unsupported analysis format version":"지원하지 않는 분석 파일 버전입니다.",
    "Password supplied for an unencrypted file":"암호화되지 않은 파일입니다. 암호 칸을 비우세요."};
  const make=(tag,text)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;return n;};
  const button=(caption,click)=>{const n=make("button",caption);n.type="button";n.addEventListener("click",click);return n;};
  const dialog=make("dialog");
  dialog.id="offline-analysis";
  dialog.setAttribute("aria-labelledby","offline-analysis-title");
  const title=make("h2","오프라인 분석 모드");title.id="offline-analysis-title";
  const note=make("p","파일 안의 기록만 읽습니다. 운영 데이터나 장비 제어는 이 화면에서 사용할 수 없습니다.");
  const file=make("input");file.type="file";file.accept=".awqmdata";
  const password=make("input");password.type="password";password.autocomplete="off";password.maxLength=256;
  const wrap=(label,control)=>{const n=make("label",label+" ");control.setAttribute("aria-label",label);n.append(control);return n;};
  const error=make("p");error.setAttribute("role","status");
  const summary=make("p");
  const picker=make("select");
  const term=make("input");term.type="search";term.maxLength=128;term.autocomplete="off";
  const rows=make("div");
  const start=make("input"), end=make("input"), zone=make("select");
  start.type=end.type="datetime-local";
  zone.append(new Option("한국 표준시 (UTC+09:00)","+09:00"),new Option("UTC (+00:00)","+00:00"));
  const facetPanel=make("fieldset");
  const facetLabels={wlc_id:"WLC",ap_id:"AP",group:"클러스터",site:"사이트",area:"구역",radio:"Radio",band:"대역"};
  let facetInputs={};
  function showFacets(){
    facetInputs={};
    facetPanel.replaceChildren(make("legend","장비·범위 필터"));
    for(const [key,value] of Object.entries(current?.facets?.[picker.value]||{})){
      const pick=make("select");
      pick.append(new Option("전체",""),...value.options.map(row=>new Option(
        row.label===row.id ? row.id : row.label+" ("+row.id+")",row.id)));
      facetInputs[key]=pick;
      facetPanel.append(wrap(facetLabels[key]||key,pick));
      if(value.truncated)facetPanel.append(make("p","최대 200개만 표시합니다. 목록에 없으면 식별자로 검색하세요."));
    }
    facetPanel.hidden=!Object.keys(facetInputs).length;
  }
  const controls=make("section");controls.hidden=true;
  const navigation=make("p");
  const comparePanel=make("details");comparePanel.hidden=true;
  const compareTarget=make("select"), compareOut=make("div"), compareLimit=make("p");
  compareOut.setAttribute("aria-live","polite");
  const compareFields={};
  let compareSerial=0, confirmedCompare=null, compareSaving=null;
  function clearComparison(){
    compareSerial++;confirmedCompare=null;compareOut.replaceChildren();
    compareHtml.disabled=compareXlsx.disabled=true;compareNotice.textContent="";
  }
  function loadComparison(){
    clearComparison();comparePanel.open=false;
    for(const control of Object.values(compareFields))control.value="";
    const targets=current?.comparison?.targets||[];
    comparePanel.hidden=!targets.length;
    compareTarget.replaceChildren(new Option("Radio·채널 선택",""),...targets.map((scope,i)=>
      new Option(scope.wlc_id+" · "+scope.ap_id+" · "+scope.radio+" · "+scope.band+" / "+scope.channel,String(i))));
    compareLimit.textContent=current?.comparison?.truncated?"처음 200개 대상만 표시합니다. 다른 대상이 필요하면 더 좁은 범위로 파일을 만들어 주세요.":"";
    compareLimit.hidden=!compareLimit.textContent;
  }
  let trigger=null, token=null, current=null, epoch=0, readSerial=0, offset=0, busy=false, last=null, lastSelection=null, exporting=false;
  const release=key=>{if(key)host.offlineResponse("close",{view:key}).catch(()=>{});};
  const reset=()=>{
    epoch++;readSerial++;release(token);trigger?.focus({preventScroll:true});trigger=null;
    token=null;current=null;busy=false;offset=0;last=null;lastSelection=null;exporting=false;
    file.value="";password.value="";term.value="";start.value=end.value="";zone.value="+09:00";facetInputs={};facetPanel.replaceChildren();error.textContent="";summary.textContent="";
    picker.replaceChildren();rows.replaceChildren();navigation.textContent="";controls.hidden=true;
    loadComparison();openFile.disabled=false;delete document.body.dataset.offlineAnalysis;
  };
  const close=()=>{if(dialog.open){dialog.close();reset();}};
  const message=(response,data)=>data.reason==="Narrow the report to 5000 matching records or fewer"?"5,000건 이하가 되도록 기간이나 장비를 좁혀 주세요.":data.error==="offline_file_too_large"?"파일 크기는 최대 16 MiB입니다.":
    data.error==="offline_view_changed"?"조회가 끝났습니다. 파일을 다시 여세요.":
    data.error==="offline_views_busy"?"열린 다른 분석 화면을 닫고 다시 시도하세요.":
    response.status===403?"Windows AWQM에서 웹 화면을 다시 여세요.":
    reasons[data.reason]||"분석 파일을 열거나 조회할 수 없습니다. 파일 형식과 크기를 확인하세요.";
  async function request(action, options, run) {
    const response=await host.offlineResponse(action,options), value=await response.json();
    if(action==="new"&&response.ok&&(!dialog.open||run!==epoch))release(value.view);
    if(!dialog.open||run!==epoch)return null;
    if(!response.ok)throw Error(message(response,value));
    return value;
  }
  async function openSelected(){
    if(busy)return;
    const selected=file.files[0];if(!selected){error.textContent="분석 파일을 선택하세요.";return;}
    if(selected.size>16*1024*1024){error.textContent="파일 크기는 최대 16 MiB입니다.";return;}
    const run=epoch, secret=password.value;password.value="";
    busy=true;openFile.disabled=true;error.textContent="파일을 검증하고 있습니다.";
    try{
      const type=await window.AwqmPortableBackup?.fileCategoryHint(selected);
      if(!dialog.open||run!==epoch||selected!==file.files[0])return;
      if(type==="settings"){
        error.textContent="설정 백업 파일입니다. 데이터 관리의 ‘통합 설정 백업·복원’ 또는 해당 개별 복원 메뉴를 사용하세요. 기존 분석은 유지됩니다.";
        return;
      }
      if(!token){
        const handle=await request("new",{},run);if(!handle)return;
        token=handle.view;
      }
      const found=await request("open",{view:token,file:selected,password:secret},run);if(!found)return;
      current=found;loadComparison();offset=0;term.value="";start.value=end.value="";zone.value="+09:00";file.value="";last=null;lastSelection=null;
      picker.replaceChildren(...Object.keys(found.manifest.items).map(key=>new Option(labels[key]||key,key)));
      if(Object.hasOwn(found.manifest.items,"wlc"))picker.value="wlc";
      showFacets();
      const meta=found.manifest;
      const clipped=Date.parse(meta.requested_end)>Date.parse(meta.cutoff);
      summary.textContent=(clipped?"요청 종료 "+meta.requested_end+" · 기준 시각까지만 포함 (종료 제외) · ":"")+
        "실제 관측 "+meta.actual_start+" ~ "+meta.actual_end+" · 기준 "+meta.cutoff+
        " · 파일 시간대 "+meta.timezone+" · WLC "+found.wlc_count+"대 · AP "+found.ap_count+"대 · "+(meta.masked?"주소 마스킹":"주소 마스킹 없음");
      controls.hidden=false;error.textContent="기록 파일을 열었습니다.";
      rows.replaceChildren();await query();
    }catch(e){if(dialog.open&&run===epoch)error.textContent=e.message;}
    finally{if(run===epoch){busy=false;openFile.disabled=false;}}
  }
  async function query(){
    if(!current)return;
    const run=epoch, serial=++readSerial, name=picker.value, generation=current.generation;
    lastSelection=null;
    try{
      const selection={generation,name,query:term.value,offset,limit:50,filters:Object.fromEntries(
        Object.entries(facetInputs).filter(([,pick])=>pick.value).map(([key,pick])=>[key,pick.value]))};
      if(start.value)selection.start=start.value+zone.value;
      if(end.value)selection.end=end.value+zone.value;
      if(start.value&&end.value&&start.value>=end.value){
        error.textContent="조회 종료 시각은 시작 시각보다 뒤여야 합니다.";
        return;
      }
      const result=await request("section",{view:token,selection},run);
      if(!result||serial!==readSerial||generation!==current?.generation)return;
      const {offset: unusedOffset,limit: unusedLimit,...confirmed}=selection;
      lastSelection=confirmed;
      error.textContent="";last=result;previous.disabled=result.offset===0;next.disabled=!result.has_next;
      navigation.textContent=result.available?(result.rows.length?String(result.offset+1)+"–"+(result.offset+result.rows.length)+" / ":"")+"총 "+result.total+"건"+(result.unit?" (단위: "+result.unit+")":""):"조회할 수 없음";
      if(name==="hourly_quality"&&["derived_raw","derived_raw_partial"].includes(result.status)){
        navigation.append(document.createTextNode(" · 포함된 Radio 원시 사용률에서 계산한 요약입니다. 추가 관측 건수가 아니며 품질 판정이나 수집률을 뜻하지 않습니다."+
          (result.status==="derived_raw_partial"?" 일부 범위만 포함되어 있습니다.":"")));
      }
      if(name==="hourly_client_peaks"&&result.available){
        navigation.append(document.createTextNode(" · Radio별 관측 최대값으로, 장비나 시간 사이의 합계가 아닙니다. 조회 기간에 완전히 포함된 기록 구간만 표시합니다."+
          " "+observationLegend));
      }
      if(name==="radio"&&result.available)
        navigation.append(document.createTextNode(" · "+observationLegend));
      if(!result.available)rows.replaceChildren(make("p",states[result.status]||"파일에 자료가 없습니다."));
      else if(!result.rows.length)rows.replaceChildren(make("p",name==="hourly_client_peaks"?
        "조회 기간에 완전히 포함된 피크 기록이 없습니다.":"측정 자료 0건"));
      else{
        const fields=Array.from(new Set(result.rows.flatMap(row=>Object.keys(row))));
        const table=make("table"), head=table.createTHead().insertRow();
        for(const key of fields)head.append(make("th",key));
        const body=table.createTBody();
        for(const item of result.rows){
          const row=body.insertRow();
          for(const key of fields)row.insertCell().textContent=item[key]??"—";
        }
        rows.replaceChildren(table);
      }
    }catch(e){if(dialog.open&&run===epoch&&serial===readSerial)error.textContent=e.message;}
  }
  async function download(fmt){
    if(!lastSelection||busy||exporting){error.textContent="조회 결과가 표시된 후에 내보내세요.";return;}
    const selected=lastSelection, run=epoch, serial=readSerial;
    if(!confirm("마지막으로 조회된 항목·기간·필터의 기록을 내보냅니다. 출력 파일에는 원본 분석 파일의 암호화가 적용되지 않습니다. 계속할까요?"))return;
    exporting=true;
    try{
      const response=await host.offlineResponse("export",{view:token,selection:{...selected,fmt}});
      if(!response.ok)throw Error(message(response,await response.json()));
      const data=await response.blob();
      if(run!==epoch||serial!==readSerial||selected!==lastSelection||!dialog.open)return;
      const url=URL.createObjectURL(data);
      const link=make("a");
      link.href=url;link.download="AWQM-offline-analysis."+fmt;link.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
      error.textContent="파일을 저장합니다.";
    }catch(e){if(run===epoch&&serial===readSerial)error.textContent=e.message;}
    finally{if(run===epoch)exporting=false;}
  }
  async function saveComparison(fmt){
    const confirmed=confirmedCompare;
    if(!confirmed||busy||compareSaving)return;
    if(!confirm("화면에 표시된 전후 비교만 저장합니다. 출력 파일에는 원본 분석 파일의 암호화가 적용되지 않습니다. 계속할까요?"))return;
    const ticket={};
    compareSaving=ticket;
    compareHtml.disabled=compareXlsx.disabled=true;
    const stillCurrent=()=>dialog.open&&!busy&&confirmedCompare===confirmed&&confirmed.run===epoch&&
      confirmed.serial===compareSerial&&confirmed.generation===current?.generation;
    try{
      const response=await host.offlineResponse("compare-export",{view:token,selection:{
        generation:confirmed.generation,receipt:confirmed.receipt,fmt}});
      if(!response.ok)throw Error(message(response,await response.json()));
      const data=await response.blob();
      if(!stillCurrent())return;
      const url=URL.createObjectURL(data), link=make("a");
      link.href=url;link.download="AWQM-offline-comparison."+fmt;
      comparePanel.append(link);link.click();link.remove();
      setTimeout(()=>URL.revokeObjectURL(url),30000);
      compareNotice.textContent="전후 비교 파일의 다운로드를 요청했습니다.";
    }catch(e){if(stillCurrent())compareNotice.textContent=e.message;}
    finally{
      if(compareSaving===ticket)compareSaving=null;
      if(confirmedCompare&&dialog.open)compareHtml.disabled=compareXlsx.disabled=false;
    }
  }
  const compareNotice=make("p");compareNotice.setAttribute("aria-live","polite");
  const compareHtml=button("전후 비교 HTML 저장",()=>void saveComparison("html"));
  const compareXlsx=button("전후 비교 XLSX 저장",()=>void saveComparison("xlsx"));
  compareHtml.disabled=compareXlsx.disabled=true;
  function comparisonChart(result){
    const chart=document.createElementNS("http://www.w3.org/2000/svg","svg");
    const makeElement=(tag,attributes={},text)=>{
      const node=document.createElementNS(chart.namespaceURI,tag);
      for(const [name,value] of Object.entries(attributes))node.setAttribute(name,String(value));
      if(text!==undefined)node.textContent=text;
      chart.append(node);
      return node;
    };
    const series=[["전",result.before.average,155],["후",result.after.average,290]];
    const known=value=>typeof value==="number"&&Number.isFinite(value)&&value>=0&&value<=100;
    const formatted=value=>known(value)?Math.round(value*100)/100+"%":"유효 기록 없음";
    chart.setAttribute("viewBox","0 0 380 195");
    chart.setAttribute("role","img");
    chart.setAttribute("class","offline-comparison-chart");
    chart.setAttribute("aria-label","파일 원시 사용률 평균 비교: "+series.map(([label,value])=>label+" "+formatted(value)).join(", "));
    makeElement("title",{},"파일 원시 사용률 평균 · 고정 0~100%");
    const top=20, base=145, y=value=>base-value*(base-top)/100;
    for(const level of [100,50,0]){
      makeElement("line",{x1:58,y1:y(level),x2:364,y2:y(level),stroke:"currentColor",
        "stroke-opacity":level===0?0.75:0.28,"stroke-dasharray":level===0?"none":"3 4"});
      makeElement("text",{x:50,y:y(level)+4,"text-anchor":"end",fill:"currentColor","font-size":12},level+"%");
    }
    for(const [label,value,x] of series){
      if(known(value)){
        const point=y(value);
        makeElement("line",{x1:x,y1:base,x2:x,y2:point,stroke:"currentColor","stroke-width":3,"stroke-opacity":0.45});
        makeElement("circle",{cx:x,cy:point,r:5,fill:"currentColor","data-comparison-mark":label});
      }
      makeElement("text",{x,y:169,"text-anchor":"middle",fill:"currentColor","font-size":13},label+" "+formatted(value));
    }
    return chart;
  }
  const compareButton=button("전후 비교",async()=>{
    clearComparison();
    const serial=compareSerial, run=epoch, generation=current?.generation;
    if(!generation||compareTarget.value===""){
      compareOut.textContent="비교할 Radio·채널을 선택하세요.";return;
    }
    if(Object.values(compareFields).some(input=>!input.value)){
      compareOut.textContent="전후 기간의 시작과 종료를 모두 입력하세요.";return;
    }
    const payload={generation,target:Number(compareTarget.value),...Object.fromEntries(
      Object.entries(compareFields).map(([key,input])=>[key,input.value+"+09:00"]))};
    compareOut.textContent="파일의 원시 관측을 비교하고 있습니다.";
    try{
      const value=await request("compare",{view:token,selection:payload},run);
      if(!value||compareSerial!==serial||generation!==current?.generation)return;
      const table=make("table"), header=table.createTHead().insertRow();
      for(const title of ["구간 (UTC, 종료 제외)","관측 / 유효","첫 · 마지막 관측 (UTC)","평균 %","최대 %"])
        header.append(make("th",title));
      const body=table.createTBody();
      const fmt=value=>value==null?"—":String(Math.round(value*100)/100);
      for(const [label,data] of [["전",value.before],["후",value.after]]){
        const row=body.insertRow();
        const fields=[label+" · "+data.start+" ~ "+data.end,data.observed+" / "+data.valid,
          (data.first_observed||"자료 없음")+" · "+(data.last_observed||"자료 없음"),
          fmt(data.average),fmt(data.maximum)];
        for(const field of fields)row.insertCell().textContent=field;
      }
      const scope=value.scope;
      compareOut.replaceChildren(make("p","파일 원시 사용률 (%) · "+scope.wlc_id+" / "+scope.ap_id+" / "+scope.radio+" · 채널 "+scope.channel),
        make("p","파일 기준 "+value.cutoff+" · 같은 길이 "+value.duration_seconds+"초씩"+(value.source_status==="partial_raw"?" · 일부 원시 자료":"")),
        comparisonChart(value),table,make("p","평균 변화 (후−전): "+(value.average_difference_pp==null?"비교 불가 (유효값 없음)":fmt(value.average_difference_pp)+" %p")),
        make("p","파일에 남은 관측의 비교입니다. 실시간 값이나 장애 원인 판단이 아니며, 0은 측정값이고 —는 확인할 값이 없다는 뜻입니다."));
      if(typeof value.receipt!=="string"||!/^[a-f0-9]{48}$/.test(value.receipt))return;
      confirmedCompare={receipt:value.receipt,serial,run,generation};
      compareHtml.disabled=compareXlsx.disabled=Boolean(compareSaving);
    }catch(e){if(dialog.open&&run===epoch&&serial===compareSerial)compareOut.textContent=e.message;}
  });
  comparePanel.append(make("summary","Radio 사용률 전후 비교"),wrap("비교할 Radio·채널",compareTarget),compareLimit,
    make("p","같은 Radio·채널의 원시 사용률을 비교합니다. 모든 입력은 KST(UTC+09:00), 시작 포함·종료 제외입니다."));
  compareTarget.addEventListener("change",clearComparison);
  for(const [key,label] of Object.entries({before_start:"전 기간 시작 (KST)",before_end:"전 기간 종료 (KST)",
    after_start:"후 기간 시작 (KST)",after_end:"후 기간 종료 (KST)"})){
    const input=make("input");input.type="datetime-local";input.step="1";
    compareFields[key]=input;input.addEventListener("input",clearComparison);
    comparePanel.append(wrap(label,input));
  }
  comparePanel.append(compareButton,compareOut,compareHtml,compareXlsx,compareNotice);
  const openFile=button("선택한 파일 열기",openSelected);
  const search=button("검색",()=>{offset=0;void query();});
  const previous=button("이전 페이지",()=>{if(last&&last.offset>0){offset=Math.max(0,last.offset-50);void query();}});
  const next=button("다음 페이지",()=>{if(last?.has_next){offset=last.offset+50;void query();}});
  picker.addEventListener("change",()=>{offset=0;showFacets();void query();});
  term.addEventListener("keydown",e=>{if(e.key==="Enter"){e.preventDefault();search.click();}});
  controls.append(wrap("파일 항목",picker),wrap("검색어",term),wrap("조회 시간대",zone),
    wrap("시작 시각 (포함)",start),wrap("종료 시각 (제외)",end),facetPanel,search,navigation,previous,next,rows,
    button("오프라인 XLSX 저장",()=>void download("xlsx")),
    button("오프라인 HTML 저장",()=>void download("html")),comparePanel);
  dialog.append(title,note,wrap("다른 데이터 열기",file),wrap("파일 암호 (선택)",password),openFile,
    button("분석 종료",close),error,summary,controls);
  dialog.addEventListener("cancel",e=>{e.preventDefault();close();});
  dialog.addEventListener("keydown",e=>e.stopPropagation());
  addEventListener("pagehide",()=>{epoch++;release(token);token=null;});
  document.body.append(dialog);
  function entry(){
    const entryButton=button("수집 데이터 불러오기",()=>{
      if(dialog.open)return;
      trigger=entryButton;document.body.dataset.offlineAnalysis="true";dialog.showModal();file.focus();
    });
    entryButton.dataset.openOfflineAnalysis="";
    return entryButton;
  }
  document.querySelector(".workspace-heading")?.append(entry());
  window.AwqmOfflineAnalysisEntry=entry;
  // A tab-local selection only. Never derive the selection from a full
  // inventory or save device identities in browser storage.
  const queue=new Map();
  const maxRadios=20;
  let activeCreate=null;
  window.AwqmResetOfflineCreate=()=>{
    queue.clear();
    activeCreate?.();
  };
  addEventListener("pagehide",window.AwqmResetOfflineCreate);
  function createDialog(launcher, radios,{fromQueue=false}={}){
      if(activeCreate)return;
      const selected=new Map(radios.map(r=>[r.id,r]));
      const modal=make("dialog");
      modal.id="offline-create";
      modal.setAttribute("aria-label","수집 데이터 내보내기");
      const begin=make("input"), until=make("input");
      begin.type=until.type="datetime-local";
      begin.step=until.step="1";
      const kst=seconds=>new Date(seconds*1000+9*3600000).toISOString().slice(0,19);
      const preset=make("select");
      const durations={recent24h:86400,recent7d:7*86400};
      preset.append(new Option("최근 24시간","recent24h"),new Option("최근 7일","recent7d"),
        new Option("사용자 지정 시각 (KST)","custom"),new Option("사용자 지정 날짜 (KST)","dates"),
        new Option("최근 30일 (미지원)","recent30d"),
        new Option("전체 보유 기간 (미지원)","all"));
      preset.options[4].disabled=preset.options[5].disabled=true;
      const beginLabel=make("span"),untilLabel=make("span"),beginField=make("label"),untilField=make("label");
      beginField.append(beginLabel," ",begin);untilField.append(untilLabel," ",until);
      function usePreset(){
        const dates=preset.value==="dates";
        const prior=[begin.value,until.value];
        begin.type=until.type=dates?"date":"datetime-local";
        beginLabel.textContent=dates?"내보내기 시작 날짜 (KST, 포함)":"내보내기 시작 시각 (KST, 포함)";
        untilLabel.textContent=dates?"내보내기 종료 날짜 (KST, 포함)":"내보내기 종료 시각 (KST, 제외)";
        if(!Object.hasOwn(durations,preset.value)){
          for(const [input,value] of [[begin,prior[0]],[until,prior[1]]])
            input.value=dates?value.slice(0,10):value.length===10?value+"T00:00":value;
          return;
        }
        const reference=Math.floor(Date.now()/1000);
        begin.value=kst(reference-durations[preset.value]);until.value=kst(reference);
      }
      usePreset();
      const secret=make("input");secret.type="password";secret.autocomplete="new-password";secret.maxLength=256;
      const status=make("p");status.setAttribute("role","status");
      const lifetime=new AbortController();
      const finish=()=>{
        if(activeCreate!==finish)return;
        activeCreate=null;
        delete document.body.dataset.offlineAnalysis;
        secret.value="";lifetime.abort();modal.remove();
        if(launcher.isConnected)launcher.focus({preventScroll:true});
      };
      activeCreate=finish;
      const cancel=()=>{modal.close();finish();};
      const selection=make("fieldset");
      selection.append(make("legend","선택한 Radio"));
      const selectionCount=make("p");
      const list=make("ul");
      selection.append(selectionCount,list);
      const refreshSelection=()=>{
        selectionCount.textContent=selected.size+"개 선택 (최대 "+maxRadios+"개)";
        list.replaceChildren();
        for(const radio of selected.values()){
          const item=make("li");
          const label=radio.ap_name+" · "+radio.band+" · 채널 "+(radio.channel??"미확인")+" · "+(radio.controller||"WLC 미확인");
          const remove=button("빼기",()=>{
            selected.delete(radio.id);
            if(fromQueue)queue.delete(radio.id);
            refreshSelection();invalidatePreview();
            (list.querySelector("button")||begin).focus();
          });
          remove.setAttribute("aria-label",label+" 선택에서 빼기");
          item.append(make("span",label+" "),remove);
          list.append(item);
        }
      };
      refreshSelection();
      let accepted=null;
      const coverage=make("section");coverage.setAttribute("aria-label","확인된 자료 범위");
      const failed=data=>data.error==="offline_scope_unverified"?
        "선택한 Radio 중 내보내기 범위를 다시 확인할 수 없는 대상이 있습니다. 해당 대상을 빼거나 최신 관측에서 다시 선택하세요.":
        data.error==="offline_preview_changed"?"미리 본 범위나 자료가 바뀌었습니다. 다시 미리 보세요.":
          "선택 범위에서 자료를 확인할 수 없습니다. 기간을 줄이거나 최근 관측을 확인하세요.";
      function lock(value){
        preview.disabled=selection.disabled=begin.disabled=until.disabled=preset.disabled=value;
        secret.disabled=save.disabled=value||!accepted;
      }
      function invalidatePreview(clear=true){
        accepted=null;secret.value="";secret.disabled=save.disabled=true;
        if(clear){coverage.replaceChildren();status.textContent="";}
      }
      const preview=button("자료 범위 미리보기",async()=>{
        invalidatePreview();
        const tokens=Array.from(selected.keys());
        if(!tokens.length){status.textContent="최근 관측 Radio 상세에서 대상을 추가하세요.";return;}
        const dates=preset.value==="dates",suffix=dates?"T00:00+09:00":"+09:00";
        const from=Date.parse(begin.value+suffix)/1000,to=Date.parse(until.value+suffix)/1000+(dates?86400:0);
        if((!dates&&preset.value!=="custom"&&!Object.hasOwn(durations,preset.value))||
            !Number.isSafeInteger(from)||!Number.isSafeInteger(to)||from>=to||to-from>7*86400){
          status.textContent="시작을 포함하고 종료를 제외하는 7일 이내의 기간을 선택하세요.";return;
        }
        lock(true);
        const fields={tokens,start:from,end:to,encrypt:true,mask_addresses:true};
        const signal=AbortSignal.any([lifetime.signal,AbortSignal.timeout(22000)]);
        try{
          const reply=await host.offlineCreateResponse(fields,signal,true), data=await reply.json();
          if(!modal.open||signal.aborted)return;
          if(!reply.ok)throw Error(failed(data));
          if(!Number.isSafeInteger(data.package_bytes)||data.package_bytes<=0||data.package_bytes>16*1024*1024)
            throw Error("파일 크기를 확인할 수 없습니다. 다시 미리 보세요.");
          accepted={fields,receipt:data.receipt,size:data.package_bytes};
          const groups=make("ul");
          for(const [key,item] of Object.entries(data.items)){
            const state={raw:"원시 자료",partial_raw:"일부 원시 자료",derived_raw:"원시 자료 요약",
              derived_raw_partial:"일부 원시 자료 요약",unavailable:"자료 없음 · 원인 미확인"}[item.status]||item.status;
            groups.append(make("li",(labels[key]||key)+": "+item.count+"건 · "+state+" · 단위: "+item.unit));
          }
          const showTime=value=>kst(Date.parse(value)/1000).replace("T"," ");
          const clamped=Date.parse(data.requested_end)>Date.parse(data.cutoff);
          coverage.replaceChildren(make("p","요청 기간 (KST) "+showTime(data.requested_start)+" ~ "+showTime(data.requested_end)+" (종료 제외)"),
            make("p","고정된 UTC 요청 기간: "+data.requested_start+" ~ "+data.requested_end+" (종료 제외)"),
            ...(clamped?[make("p","요청 종료가 미래이므로 서버 기준 시각 (KST) "+showTime(data.cutoff)+"까지만 포함합니다 (종료 제외).")]:[]),
            make("p","실제 자료 시각 (KST) "+showTime(data.actual_start)+" ~ "+showTime(data.actual_end)+" · 기준 "+showTime(data.cutoff)),
            make("p","포함 WLC "+data.wlc_count+"대 · 고유 AP "+data.ap_count+"대"),
            make("p","확인된 원시 자료만 포함합니다. "+observationLegend),
            make("p","암호화 및 주소 마스킹 적용 · 요약은 새 관측 건수가 아닙니다."),
            make("p","예상 파일 크기: "+data.package_bytes.toLocaleString("ko-KR")+" 바이트"),groups);
          status.textContent="미리보기 완료. 90초 이내에 암호를 입력하고 저장하세요.";
        }catch(e){
          if(modal.open&&!lifetime.signal.aborted)status.textContent=signal.aborted?"응답 시간이 지났습니다. 다시 시도하세요.":e.message;
        }finally{if(modal.open)lock(false);}
      });
      const save=button("암호화 파일 저장",async()=>{
        if(save.disabled||!accepted)return;
        if(!secret.value){status.textContent="분석 파일을 열 때 사용할 암호를 입력하세요.";return;}
        const confirmed=accepted;
        lock(true);
        status.textContent="미리 본 자료를 다시 검증하고 암호화하고 있습니다.";
        const signal=AbortSignal.any([lifetime.signal,AbortSignal.timeout(22000)]);
        let pending;
        try{
          try{
            pending=host.offlineCreateResponse({...confirmed.fields,receipt:confirmed.receipt,password:secret.value},signal);
          }finally{invalidatePreview(false);}
          const reply=await pending;
          if(!reply.ok)throw Error(failed(await reply.json()));
          const blob=await reply.blob();
          if(!modal.open||signal.aborted)return;
          if(blob.size!==confirmed.size)throw Error("미리 본 파일 크기와 달라 다운로드를 중단했습니다.");
          const url=URL.createObjectURL(blob);
          const link=make("a");link.href=url;link.download="AWQM-observations.awqmdata";
          modal.append(link);link.click();link.remove();
          setTimeout(()=>URL.revokeObjectURL(url),30000);
          status.textContent="암호화된 분석 파일의 다운로드를 요청했습니다.";
        }catch(e){
          if(modal.open&&!lifetime.signal.aborted)status.textContent=signal.aborted?"응답 시간이 지났습니다. 다시 미리 보세요.":e.message;
        }finally{if(modal.open)lock(false);}
      });
      preset.addEventListener("change",()=>{usePreset();invalidatePreview();});
      const editRange=()=>{if(preset.value!=="dates")preset.value="custom";invalidatePreview();};
      begin.addEventListener("input",editRange);until.addEventListener("input",editRange);
      lock(false);
      modal.append(make("h2","수집 데이터 내보내기"),
        selection,
        make("p","최대 7일의 확인된 Radio 측정, 단말 수와 원시 사용률의 시간별 요약을 포함합니다. 암호화와 주소 마스킹을 적용합니다."),
        wrap("내보내기 기간 선택",preset),
        make("p","프리셋은 선택 순간을 기준으로 고정합니다. 사용자 지정 날짜는 한국 표준시 기준으로 시작일 00시부터 종료일 다음 날 00시 전까지입니다. 사용자 지정 시각은 시작 포함, 종료 제외입니다. 미래는 서버 기준 시각에서 제한합니다. 최근 30일과 전체 기간은 지원하지 않습니다. 7일을 넘겨 입력해도 자동으로 잘라 내보내지 않습니다."),
        beginField,untilField,
        preview,coverage,wrap("새 분석 파일 암호",secret),save,button("닫기",cancel),status);
      modal.addEventListener("close",finish,{once:true});
      modal.addEventListener("cancel",e=>{e.preventDefault();cancel();});
      modal.addEventListener("keydown",e=>e.stopPropagation());
      document.body.append(modal);
      document.body.dataset.offlineAnalysis="true";
      modal.showModal();
  }
  window.AwqmOfflineCreateEntry=radio=>{
    if(!/^[0-9a-f]{32}$/.test(radio.id)||radio.freshness!=="observed")return null;
    const selected=Object.fromEntries(["id","ap_name","band","channel","controller"].map(k=>[k,radio[k]]));
    const box=make("div");
    const status=make("span");status.setAttribute("role","status");
    const toggle=button("",()=>{
      if(queue.has(radio.id))queue.delete(radio.id);
      else if(queue.size<maxRadios)queue.set(radio.id,selected);
      else{status.textContent="최대 "+maxRadios+"개까지 선택할 수 있습니다.";return;}
      update();
    });
    const update=()=>{
      toggle.textContent=queue.has(radio.id)?"내보내기 선택에서 빼기":"내보내기 대상에 추가";
      toggle.setAttribute("aria-pressed",String(queue.has(radio.id)));
      status.textContent="내보내기 대상 "+queue.size+"개";
    };
    const single=button("이 Radio 분석 파일 만들기",()=>createDialog(single,[selected]));
    box.append(single,toggle,status);update();
    return box;
  };
  window.AwqmOfflineCreateDataEntry=()=>{
    const launcher=button("수집 데이터 내보내기",()=>createDialog(launcher,Array.from(queue.values()),{fromQueue:true}));
    return launcher;
  };
})();
