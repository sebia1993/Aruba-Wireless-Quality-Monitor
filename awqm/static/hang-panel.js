"use strict";

window.AwqmHangPanel = function ({el, button, table, read, hostFetch, active}) {
  const labels = {
    WATCH:"관찰", INVESTIGATING:"조사 중", SUSPECTED:"Hang 의심", SUSTAINED:"지속",
    RECOVERING:"회복 관찰", RECOVERED:"관측상 회복", UNVERIFIED:"서비스 영향 미확인",
    IMPACT_CONFIRMED:"서비스 영향 확인", RECOVERY_CONFIRMED:"서비스 복구 확인",
    CONNECTION_FAILURE:"대상 AP 연결 불가", DATA_STALL:"연결 후 통신 불가",
    UNKNOWN:"관측 불가", UNSUPPORTED:"미지원", OBSERVED:"관측됨", SUPPRESSED:"유예",
    REPORT:"신고", CONFIRM_IMPACT:"영향 확인", MITIGATION:"현장 조치", RETEST:"재시험", CLOSE:"종료",
    ROLE_PENDING:"역할 확인 대기", MD_CONFIRMED:"MD 확인", MM_EXCLUDED:"MM 수집 제외",
    ROLE_UNKNOWN:"역할 미확인", HOSTKEY_UNTRUSTED:"호스트 키 승인 대기",
    H01_AP_MISSING:"AP 관측 소실", H02_RADIO_BSSID_MISSING:"Radio·BSSID 소실",
    H03_CLIENT_ANOMALY:"단말 활동 이상", H04_RADIO_ERROR:"Radio 오류", H05_TARGET_TIMEOUT:"대상 조회 시간 초과",
    WLC_ASSOC_FAILURE:"WLC 접속 실패 관측", OPERATOR_REPORT:"운영자 신고",
    COMMON_SERVICE:"공통 서비스 영향", CPU_UNKNOWN:"CPU 측정 대기", CPU_PROTECTED:"CPU 보호 중",
    BEFORE_REPORT:"신고 전 자동 발견", SAME_TIME:"신고와 동시", AFTER_REPORT:"신고 후 자동 발견",
    NO_REPORT:"자동 관측만 있음", REPORT_ONLY:"신고만 있음", REPORT_TIME_UNKNOWN:"실제 신고 시각 미확인",
    TIME_INCONSISTENT:"시각 불일치", SYMPTOM_UNMATCHED:"자동 관측과 신고 증상 일치 미확인",
    WLC_BUDGET:"WLC 조회 시간 예산 소진", SLOT_INTERVAL:"다음 조회 시각 대기", QUEUED:"조사 대기 중",
    INVESTIGATION_EXPIRED:"조사 시간 만료", INVESTIGATION_ATTEMPT_LIMIT:"조사 시도 한도 소진",
    INVESTIGATION_DISABLED:"관찰 기능 꺼짐", INVESTIGATION_STOPPED:"수집 중지",
    TARGET_AP_APPROVAL_REQUIRED:"해당 AP의 별도 조회 승인 없음", TARGET_COMMAND_UNSUPPORTED:"대상 명령 승인 또는 사용 설정 없음",
    TARGET_SCOPE_UNVERIFIED:"현재 AP 소속·조회 범위 미확인", TARGET_CONNECTION_HOLD:"연결 장애 확인 또는 연결 근거 확인 불가로 추가 조사 보류",
    INVESTIGATION_PERMISSION_DENIED:"조회 권한 거부", INVESTIGATION_SCOPE_CHANGED:"조회 승인 또는 대상 변경",
    targeted_failure:"대상 AP 접속 실패표", client_table:"단말별 송수신 표", radio_stats:"Radio 통계",
    port_status:"유선 포트 상태", crash_info:"Crash 상세",
    build_unverified:"장비 빌드 미확인", trust_required:"호스트 키 승인 필요", key_changed:"호스트 키 변경",
    awaiting_role:"역할 판정 대기", mapping_unavailable:"현장 역할 매핑 없음", verified:"현장 등록값 일치"
  };
  const messages = {
    hang_revision_conflict:"다른 근거가 추가됐습니다. 사건을 다시 열어 변경 내용을 확인하세요.",
    hang_write_unavailable:"저장하지 못했습니다. 저장 공간과 이력 DB 상태를 확인한 뒤 다시 시도하세요.",
    hang_detection_disabled:"새 신고를 등록하려면 AP Hang 관찰을 켜세요.",
    hang_ap_unverified:"물리 AP를 확인할 수 없습니다. AP 목록에서 대상을 다시 선택하세요.",
    service_owner_required:"서비스 대시보드에서 확인하세요. 현재 소유자의 연결을 확인할 수 없습니다.",
    hang_role_unavailable:"이 장비의 역할 확인을 사용할 수 없습니다. 수집 소유자와 관찰 설정을 확인하세요.",
    hang_scope_unverified:"선택 경로를 켜려면 MD 역할, 현장 지원 근거, 관리 정책을 먼저 확인하세요.",
    stop_collection_before_policy_change:"수집을 중지한 뒤 관찰 설정을 변경하세요.",
    credentials_required:"장비 관리에서 공통 조회 계정을 확인하세요."
  };
  const label = code => labels[code] || code || "미확인";
  const time = value => Number.isFinite(value)
    ? new Date(value * 1000).toLocaleString("ko-KR", {timeZone:"Asia/Seoul", hour12:false}) : "미기록";
  const usable = element => active() && element.isConnected;
  function field(text, input) {
    const box = el("label", text);
    box.append(input);
    return box;
  }
  function select(options) {
    const input = el("select");
    for (const [value, name] of options) input.append(new Option(name, value));
    return input;
  }
  async function write(route, data) {
    const body = new URLSearchParams(data);
    body.set("csrf", document.querySelector("input[name=csrf]")?.value || "");
    const response = await hostFetch("/api/hang/" + route, {method:"POST", body, cache:"no-store"});
    if (!response.ok) {
      const result = await response.json().catch(()=>({}));
      throw Error(messages[result?.error] || (response.status===503?messages.hang_write_unavailable:
        "저장하지 못했습니다. 입력값과 권한을 확인하세요."));
    }
    return response.json();
  }
  function form(anchor, item, saved) {
    const node = el("form", null, "obs-hub-filters");
    const types = item?.shared_service ? ["MITIGATION","CLOSE"] :
      item ? ["REPORT","CONFIRM_IMPACT","MITIGATION","RETEST","CLOSE"] : ["REPORT"];
    const type = select(types.map(value=>[value,label(value)]));
    const symptom = select(["CONNECTION_FAILURE","DATA_STALL"].map(value=>[value,label(value)]));
    const received = el("input"); received.type="datetime-local"; received.step="1";
    const receiptLabel = field("실제 접수 시각 (KST, 모르면 비움)", received);
    const note = el("input"); note.maxLength=500;
    const result = select([["UNKNOWN","미확인"],["SUCCESS","성공"],["FAILURE","실패"]]);
    const where = select([["true","원래 AP"],["false","인접 AP 또는 대상 미확인"]]);
    const retest = el("div"); retest.append(field("재시험 대상",where),field("재시험 결과",result));
    const bssid = el("input"); bssid.maxLength=17;
    const last = el("input"), first = el("input"), neighbor = el("input");
    for (const input of [last,first,neighbor]) input.maxLength=80;
    const steps = el("details");
    steps.append(el("summary","확인한 접속 단계와 인접 대조"),field("BSSID",bssid),
      field("마지막 성공 단계",last),field("첫 실패 단계",first),field("인접 AP 대조",neighbor));
    const submit = el("button","기록 저장"); submit.type="submit";
    const status = el("p"); status.setAttribute("role","status");
    function update() {
      receiptLabel.firstChild.textContent=type.value==="REPORT"?"실제 접수 시각 (KST, 모르면 비움)":"실제 확인·조치 시각 (KST, 모르면 비움)";
      retest.hidden = type.value !== "RETEST";
    }
    type.onchange = update; update();
    node.append(field("기록 종류",type),field("증상",symptom),receiptLabel,steps,retest,field("현장 메모",note),submit,status);
    let attempt = null;
    node.onsubmit = async event => {
      event.preventDefault();
      const data = {action_type:type.value, symptom_type:symptom.value};
      if (anchor) data.anchor=anchor;
      if (item) { data.incident_id=item.incident_id; data.base_revision=String(item.current_revision); }
      if (received.value) {
        data.action_utc=received.value + (received.value.length===16 ? ":00" : "") + "+09:00";
      }
      for (const [key,input] of [["note",note],["bssid",bssid],["last_ok_step",last],["first_fail_step",first],["neighbor_check",neighbor]]) {
        if (input.value.trim()) data[key]=input.value.trim();
      }
      if (type.value==="RETEST") { data.retest_result=result.value; data.original_ap=where.value; }
      const body = JSON.stringify(data);
      if (attempt?.body!==body) attempt={body,id:crypto.randomUUID()};
      submit.disabled=true;
      try {
        const row=await write("action",{...data,request_id:attempt.id});
        if (usable(node)) {status.textContent="기록했습니다."; saved(row.incident_id);}
      } catch (error) { if (usable(node)) status.textContent=error.message; }
      finally { submit.disabled=false; }
    };
    return node;
  }
  function recoveryTimeline(item){
    const region=el("section",null,"hang-case-summary");
    region.setAttribute("aria-label","사건 진행 이력");
    region.append(el("h5","사건 진행 이력"));
    const entries=[];
    const validTime=at=>Number.isFinite(at)&&at>0&&at<=8.64e12;
    function add(at,title,{rev=0,note=""}={}){
      if(validTime(at))entries.push({at,title,rev,note});
    }
    add(item.first_observed_utc,"최초 징후",{note:label(item.entry_reason)});
    add(item.first_auto_utc,"자동 감지 후보 저장");
    for(const event of item.events||[]){
      const kind=event.event_type;
      if(kind==="STAGE_INVESTIGATING"){
        add(event.observed_utc,"대상 조사",{rev:event.revision});
      }else if(kind==="STAGE_SUSPECTED"||kind==="STAGE_SUSTAINED"){
        add(event.observed_utc,"이상 의심 판정",{rev:event.revision});
      }else if(typeof kind==="string"&&kind.startsWith("INVESTIGATION_")&&Object.hasOwn(labels,kind)){
        add(event.observed_utc,"조사 보류",{rev:event.revision,note:labels[kind]});
      }
    }
    add(item.recovered_utc,"관측상 회복",{
      note:item.service_recovered_utc?"수집으로 확인한 회복":"현장 서비스 복구는 아직 확인하지 않음"});
    for(const action of item.actions||[]){
      if(!["REPORT","CONFIRM_IMPACT","MITIGATION","RETEST","CLOSE"].includes(action.action_type))continue;
      const performed=validTime(action.action_utc);
      const stamp=performed?action.action_utc:action.created_utc;
      let title=label(action.action_type);
      if(action.action_type==="RETEST"){
        const same=action.original_ap===true||action.original_ap===1;
        const outcome=({SUCCESS:"성공",FAILURE:"실패"})[action.retest_result]||"미확인";
        title=(same?"원래 AP":"인접 AP 또는 대상 미확인")+" 재시험 "+outcome;
      }
      add(stamp,title,{rev:action.revision,note:[label(action.symptom_type),
        performed?"":"실제 시각 미기록 · 등록 시각으로 표시"].filter(Boolean).join(" · ")});
    }
    add(item.service_recovered_utc,"서비스 복구 확인",{rev:Number.MAX_SAFE_INTEGER});
    if(!entries.length){
      region.append(el("p","시간을 확인할 수 있는 기록이 없습니다."));
      return region;
    }
    const list=el("ol");
    for(const event of entries.sort((a,b)=>a.at-b.at||a.rev-b.rev)){
      const row=el("li");
      row.append(el("strong",event.title),el("span"," · "+time(event.at)+" KST"+(event.note?" · "+event.note:"")));
      list.append(row);
    }
    region.append(list);
    return region;
  }
  function detail(parent,id,{readOnly=false}={}) {
    const panel=el("section",null,"obs-detail-section");
    parent.replaceChildren(panel);
    panel.append(el("p","사건 근거 조회 중"));
    read("/api/hang/detail?id="+encodeURIComponent(id)).then(item=>{
      if (!usable(panel)) return;
      const download=button("마스킹한 근거 내려받기",async()=>{
        try {
          const data=await read("/api/hang/export?id="+encodeURIComponent(id));
          if (!usable(panel)) return;
          const link=el("a"); const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
          link.href=url; link.download="AWQM-AP-incident.json"; link.click();
          setTimeout(()=>URL.revokeObjectURL(url),1000);
        } catch { if (usable(panel)) panel.append(el("p","근거를 내보낼 수 없습니다.")); }
      });
      const quick=el("section",null,"hang-case-summary");
      quick.setAttribute("aria-label","AP 상태 요약");
      const observed=item.observation_quality==="OBSERVED";
      const impact=label(item.service_impact);
      const source=item.entry_reason==="OPERATOR_REPORT"?"현장 신고":"자동 감지";
      const status=item.stage==="SUSPECTED"||item.stage==="SUSTAINED"?"이상 의심":label(item.stage);
      const optional=(field, title)=>{
        const quality=item[field+"_quality"];
        if (!quality || quality==="UNKNOWN") {
          return title+" · 판단할 자료 부족"+(item[field+"_reason"]==="EVIDENCE_EXPIRED"?" (이전 근거 만료)":"");
        }
        const description=field==="new_join"?"접속 실패 관측":
          ({WATCH:"정체 징후 관측",SUSPECTED:"정체 의심",RECOVERING:"회복 확인 중",RECOVERED:"관측상 회복"})[quality];
        return title+" · "+(description||"판단할 자료 부족")+
          (Number.isFinite(item[field+"_observed_utc"])?" ("+time(item[field+"_observed_utc"])+")":"");
      };
      quick.append(el("p",status+" · "+impact),el("p",source+" · "+label(item.entry_reason)),
        el("p","최근 관측 · "+time(item.last_valid_utc)),
        el("p",optional("new_join","새 단말 접속")),
        el("p",optional("packet_stall","단말 동시 정체")),
        el("p",observed?"다음 확인: 수집 상태와 현장 접속·통신 증상을 대조하세요.":
          "다음 확인: 수집 상태와 마지막 정상 관측 시각을 확인하세요."));
      const technical=el("details");
      technical.append(el("summary","기술 근거"));
      panel.replaceChildren(el("h4",item.ap_name || "AP 사건"),quick,recoveryTimeline(item),technical);
      technical.append(
        table(["항목","기록"],[
          ["진입 근거",label(item.entry_reason)],["서비스 영향",label(item.service_impact)],
          ["진단 분류",item.diag_class==="UNKNOWN"?"원인 미확인":label(item.diag_class)],
          ["관측 품질",label(item.observation_quality)],["최근 소유 WLC",item.owner_label||"미확인"],
          ["새 단말 접속 가능 여부",label(item.new_join_quality)],["단말 동시 정체",label(item.packet_stall_quality)],
          ["출처별 유효 표본",Object.entries(item.sample_counts||{}).map(([k,v])=>k+" "+v).join(" · ")||"미측정"],
          ["조사 대기 사유",item.wait_reason?label(item.wait_reason):"기록 없음"],
          ["최초 유효 관측",time(item.first_observed_utc)],["최초 자동 후보 저장",time(item.first_auto_utc)],
          ["실제 최초 신고 접수",time(item.first_report_utc)],["최초 신고 등록",time(item.first_registered_utc)],
          ["마지막 유효 관측",time(item.last_valid_utc)],["관측상 회복",time(item.recovered_utc)],
          ["서비스 복구 확인",time(item.service_recovered_utc)],
          ["신고 대비 자동 발견",label(item.lead_class)],
          ["실제 신고 접수 − 자동 후보 저장",Number.isFinite(item.lead_seconds)?item.lead_seconds+"초":"미측정"]
        ]),download);
      const measurements={client_count:"현재 단말 수",baseline:"기준선",baseline_samples:"기준 표본",observed_members:"관측 대상",
        missing_count:"누락",consecutive:"연속 표본",valid_duration_seconds:"유효 구간(초)",affected_count:"영향 대상",
        tx_packets:"송신 패킷",rx_packets:"수신 패킷",port:"포트",unchanged_intervals:"변화 없는 구간",
        distinct_clients:"실패 관측 고유 단말",failed_attempts:"중복 제거 실패 시도",observed_bssid_count:"실패 관측 BSSID 수"};
      function measure([k,v]){
        if(k==="attachment_counts_incomplete"&&v===true)return "BSSID별 근거 상한 초과 · 상세 일부 미제공";
        if(k==="attachment_counts"&&Array.isArray(v))return "이 관측의 BSSID별(익명): "+v.map((row,i)=>
          "#"+(i+1)+" 고유 단말 "+row.distinct_clients+"대 · 실패 시도 "+
            (Number.isFinite(row.failed_attempts)?row.failed_attempts+"회":"미측정")).join(" / ");
        if(k==="counter_changes")return Object.entries(v).map(([name,pair])=>name+" "+pair.join(" → ")).join(" · ");
        return (measurements[k]||k)+" "+(typeof v==="boolean"?(v?"예":"아니요"):v);
      }
      if (item.events?.length) technical.append(table(["revision","관측 시각 (KST)","근거","출처·측정값"],item.events.map(event=>[
        event.revision,time(event.observed_utc),label(event.event_type),[
          event.event_type.startsWith("INVESTIGATION_")?"미수집 · "+label(event.source_cmd):event.source_cmd,
          ...Object.entries(event.evidence||{}).map(measure),event.raw_expired?"원문 만료":""
        ].filter(Boolean).join(" · ")
      ])));
      if (item.actions?.length) panel.append(table(["기록","증상","발생 시각 (KST)","등록 시각 (KST)","확인 내용"],item.actions.map(action=>[
        label(action.action_type),label(action.symptom_type),time(action.action_utc),time(action.created_utc),
        [action.bssid,action.last_ok_step,action.first_fail_step,action.neighbor_check,action.retest_result,action.note].filter(Boolean).join(" · ")
      ])));
      if (!readOnly && !item.closed_utc) panel.append(form(null,item,saved=>detail(parent,saved)));
    }).catch(()=>{if(usable(panel))panel.replaceChildren(el("p","사건 근거를 조회할 수 없습니다."));});
  }
  function list(parent, {anchor=null, group=null, readOnly=false, scopeFiltered=false}={}) {
    const rows=el("div"), selected=el("div"), status=el("p");
    status.setAttribute("role","status"); parent.append(status,rows,selected);
    if (!anchor && !group && !scopeFiltered) {
      const counts=el("div");
      parent.append(button("전체 사건의 신고 대비 발견 집계", async()=>{
        try {
          const summary=await read("/api/hang/summary");
          if(!usable(counts))return;
          const items=Object.entries(summary.lead_counts||{}).map(([kind,n])=>[label(kind),String(n)]);
          counts.replaceChildren(items.length?table(["분류","사건 수"],items):el("p","집계할 사건이 없습니다."));
        } catch { if(usable(counts))counts.textContent="집계를 조회할 수 없습니다."; }
      }),counts);
    }
    let offset=0, serial=0;
    const load=async()=>{
      const ticket=++serial;
      const q = new URLSearchParams({offset:String(offset)});
      if (anchor) q.set("anchor",anchor);
      if (group) q.set("cluster_group",group);
      try {
        const page=await read((anchor?"/api/hang/ap?":"/api/hang/incidents?")+q);
        if (!usable(rows) || ticket!==serial) return;
        status.textContent=anchor?"관측 품질 · "+label(page.observation_quality):"";
        const records=page.rows.map(item=>[item.ap_name || "AP 사건 "+String(item.incident_id).slice(0,8),
          label(item.entry_reason),label(item.stage),label(item.service_impact),time(item.first_auto_utc),
          button("근거 보기",()=>detail(selected,item.incident_id,{readOnly}))]);
        rows.replaceChildren(records.length?table(["AP","근거","단계","서비스 영향","최초 자동 후보 (KST)","상세"],records):el("p","저장된 AP 행 사건이 없습니다."));
        if (offset) rows.append(button("이전",()=>{offset-=25;load();}));
        if (page.has_next) rows.append(button("다음",()=>{offset+=25;load();}));
      } catch {if(usable(rows)&&ticket===serial)status.textContent="사건 이력을 조회할 수 없습니다.";}
    };
    if (anchor && !readOnly) {
      const report=button("이 AP에 현장 신고 등록",()=>selected.replaceChildren(form(anchor,null,id=>{load();detail(selected,id);})));
      parent.insertBefore(report,rows);
    }
    load();return load;
  }
  function settings(parent, editable) {
    const section=el("section",null,"panel");parent.append(section);
    function trustForm(row, status) {
      const details=el("details");
      const key=el("input"), fingerprint=el("input");
      key.required=true; key.maxLength=8192; key.autocomplete="off";
      fingerprint.required=true; fingerprint.maxLength=80; fingerprint.autocomplete="off";
      const submit=el("button","확인한 키 저장"); submit.type="submit";
      const form=el("form");
      form.append(el("p","장비 담당자에게 별도로 확인한 공개 키와 SHA256 지문을 입력하세요. 저장하면 이 장비의 역할을 다시 확인합니다."),
        field("OpenSSH 공개 키",key),field("확인한 SHA256 지문",fingerprint),submit);
      form.onsubmit=async event=>{
        event.preventDefault(); submit.disabled=true;
        try {
          await write("trust",{id:row.id,public_key:key.value.trim(),fingerprint:fingerprint.value.trim()});
          if(usable(section))await load("공개 키를 저장했습니다. 장비 역할을 확인하세요.");
        } catch(error){if(usable(section))status.textContent=error.message;}
        finally{submit.disabled=false;}
      };
      details.append(el("summary","호스트 키 등록·교체"),form);
      return details;
    }
    function pathControls(row, status) {
      const node=el("div");
      if(row.demotion?.demoted){
        node.append(el("p","경로 A 자동 보류 · "+row.demotion.reason+" · "+time(row.demotion.at_utc)));
      }
      if(!row.bulk_supported && !row.targeted_supported && !row.bulk_opt_in && !row.targeted_opt_in){
        node.textContent=row.targeted_scope_required?"경로 C · 대상 AP별 승인 필요":"경로 C · A/B 현장 근거 없음";
        return node;
      }
      if(row.targeted_scope_required)node.append(el("p","경로 B 보류 · 대상 AP별 승인 필요"));
      const bulk=el("input"), targeted=el("input");
      for(const [input,name,checked,supported] of [
        [bulk,"A · 전체 실패표",row.bulk_opt_in,row.bulk_supported && row.bulk_allowed],
        [targeted,"B · 대상 조회",row.targeted_opt_in,row.targeted_supported && row.targeted_allowed]]){
        input.type="checkbox";input.checked=checked;
        input.disabled=!editable || !checked && (!supported || row.role!=="MD_CONFIRMED");
        node.append(field(name,input));
      }
      if(editable)node.append(button("경로 선택 저장",async()=>{
        try{
          await write("paths",{id:row.id,bulk:String(bulk.checked),targeted:String(targeted.checked)});
          if(usable(section))await load("장비의 경로 선택을 저장했습니다.");
        }catch(error){if(usable(section))status.textContent=error.message;}
      }));
      return node;
    }
    async function load(notice="") {
      try {
        const policy=await read("/api/hang/policy"); if(!usable(section))return;
        const status=el("p",notice);status.setAttribute("role","status");
        section.replaceChildren(el("h3","AP Hang 관찰"),el("p",policy.enabled?"경로 C · 기존 수집으로 후보 기록":"관찰 꺼짐"),
          el("p","개별 관리 IP와 SSH 호스트 키가 확인된 MD만 관찰합니다. VRRP 가상 IP는 등록 대상에서 제외됩니다."),status);
        const modes=el("div",null,"panel-tools settings-hang-choices");
        modes.setAttribute("role","group");
        modes.setAttribute("aria-label","AP Hang 관찰 설정");
        if(editable){
          let writing=false;
          const choices=[true,false].map(enabled=>{
            const control=button(enabled?"켜기":"끄기",async()=>{
              if(writing||enabled===policy.enabled||!usable(section))return;
              writing=true;
              for(const item of choices)item.disabled=true;
              status.textContent="관찰 설정을 저장 중입니다.";
              try {
                const value=await write("policy",{enabled:String(enabled)});
                if(usable(section)){
                  await load(value.restart_required?"서비스를 다시 시작해 장비 역할 정책을 적용하세요.":"설정을 저장했습니다.");
                  if(usable(section))section.querySelector(".settings-hang-choices [aria-pressed=true]")?.focus();
                }
              } catch(error){
                if(usable(section)){status.textContent=error.message;control.focus();}
              } finally {
                writing=false;
                for(const item of choices)item.disabled=false;
                if(control.isConnected&&usable(section))control.focus();
              }
            });
            control.setAttribute("aria-pressed",String(enabled===policy.enabled));
            return control;
          });
          modes.append(...choices);
          section.append(modes);
        }
        if(policy.roles?.length) section.append(table(["장비","역할","확인 시각 (KST)","사유","역할 확인","호스트 키","선택 경로"],policy.roles.map(r=>[
          r.id,label(r.role),time(r.checked_at),r.reason?label(r.reason):"—",editable?button("역할 다시 확인",async()=>{
            try {await write("role",{id:r.id});if(usable(section))await load("역할 확인을 요청했습니다.");}
            catch(error){if(usable(section))status.textContent=error.message;}
          }):"",editable?trustForm(r,status):"",pathControls(r,status)
        ])));
      } catch {if(usable(section))section.textContent="AP Hang 관찰 설정을 조회할 수 없습니다.";}
    }
    load();
  }
  function rowStatus(parent,state){
    if(state?.quality!=="OBSERVED"||!["SUSPECTED","SUSTAINED"].includes(state.badge))return;
    const sustained=state.badge==="SUSTAINED";
    const badge=el("span",sustained?"Hang 지속":"Hang 의심",
      "status-badge hang-observation-badge "+(sustained?"hang-observation-danger":"hang-observation-watch"));
    badge.title=[label(state.service_impact), "마지막 유효 관측 "+time(state.last_valid_utc)].join(" · ");
    parent.append(badge);
  }
  function coverageNotice(status){
    if(!status||status.state==="observed")return null;
    const labels={
      disabled:"AP Hang 관찰이 꺼져 있습니다.",
      paused:"수집 일시 중지로 AP Hang 관측이 제한됩니다.",
      storage_unavailable:"AP Hang 관측을 저장할 수 없습니다.",
      read_unavailable:"AP Hang 관측 상태를 불러올 수 없습니다.",
      limited:"일부 AP Hang 관측을 확인할 수 없습니다."
    };
    const caption=labels[status.state]||"AP Hang 관측 상태를 확인할 수 없습니다.";
    const counts=status.state==="limited"&&Number.isSafeInteger(status.observed_on_page)&&
      Number.isSafeInteger(status.rows_on_page)&&status.rows_on_page>0
      ? " 이 페이지에서 "+status.observed_on_page+"/"+status.rows_on_page+"행 관측 확인." : "";
    return el("p",caption+counts+" 배지가 없다고 정상인 것은 아닙니다.","obs-note hang-observation-coverage");
  }
  return {list,settings,time,rowStatus,coverageNotice,detail};
};
