"use strict";

// One committed view across both hosts. No connection or CLI surface here.
window.AwqmAvailability = ({el, table, kst, read, hostFetch, button, active, openAp, show, retentionReceipt}) => {
  const path="/api/ap-availability";
  const limits="폴링 사이의 짧은 단절은 놓칠 수 있습니다. WLC 관측만으로 실제 서비스 중단이나 원인을 확정할 수 없습니다.";
  const filters={all:"전체",DOWN:"현재 DOWN",urgent:"긴급",repeat:"반복 불안정",queue:"미완료 점검",UNKNOWN:"확인 불가",
    active:"진행 사건",common:"공통 사건·후보",stale:"장기 오프라인",UP:"현재 UP",maintenance:"작업 중",excluded:"제외",unclassified:"미분류"};
  const periods={"15m":"15분","30m":"30분","60m":"60분","24h":"24시간","7d":"7일","30d":"30일"};
  const states={open:"미확인",ack:"확인 완료",working:"점검 중",done:"조치 완료",exception:"예외 승인",held:"보류",
    pending:"대기",running:"실행 중",complete:"완료",partial:"일부 완료",failed:"실패",unsupported:"미지원",cancelled:"취소",
    watch:"관찰",warning:"경고",urgent:"긴급",stale:"장기 오프라인",R2:"우선 점검",R1:"주의",R0:"기본"};
  let entry=null, connectionSelection=null, connectionScope=null, connectionFocusEpoch=0;
  const valid=node=>active()&&node.isConnected;
  const stamp=t=>t?kst(t):"미확인";
  const help=s=>el("p",s,"obs-note");
  function error(e){
    return ({400:"입력값과 사유, 정리 미리보기를 확인하세요.",403:"현재 권한으로 실행할 수 없습니다.",
      409:"대상이나 설정이 변경되었습니다. 새로 고침 후 다시 확인하세요.",503:"저장소 또는 수집 소유권을 확인하세요. 서비스 실행 중에는 서비스 화면을 사용하세요."})[e.status]
      ||"저장된 AP 자료를 불러오지 못했습니다. 연결 상태를 확인하고 다시 시도하세요.";
  }
  function section(id,title){
    const s=el("section",null,"panel ap-availability");
    s.id="availability-"+id;
    s.append(el("h3",title));
    return s;
  }
  function tools(...items){
    const div=el("div",null,"availability-tools");
    div.append(...items);
    return div;
  }
  function field(title,node){
    const label=el("label",title);
    label.append(node);
    return label;
  }
  function input(type="text",value=""){
    const node=el("input");
    node.type=type;
    if(type==="checkbox")node.checked=!!value;
    else node.value=value;
    if(type==="number"){node.min="1";node.step="1";}
    if(type==="text")node.maxLength=256;
    return node;
  }
  function select(options,value){
    const node=el("select");
    for(const [key,label] of Object.entries(options))node.append(new Option(label,key));
    node.value=value;
    return node;
  }
  function query(params){return read(path+"?"+new URLSearchParams(params));}
  async function submit(payload){
    const csrf=document.querySelector("input[name=csrf]")?.value||"";
    const response=await hostFetch(path,{method:"POST",cache:"no-store",
      headers:{"Content-Type":"application/x-www-form-urlencoded"},
      body:new URLSearchParams({csrf,payload:JSON.stringify(payload)})});
    const data=await response.json().catch(()=>null);
    if(!response.ok||!data)throw Object.assign(Error(),{status:response.status});
    return data;
  }
  function policy(data){
    if(data.problem)return help("AP 가용성 자료 확인 불가 · "+data.problem);
    if(!data.enabled)return help("감시 OFF · 저장 이력만 표시합니다. 환경 설정 → 품질 판단 설정에서 켤 수 있습니다.");
    return help("자동 상세 진단 "+(data.auto?"ON":"OFF")+(data.deep?" · 신규 명령은 현장 승인 전까지 보류":" · 상세 조회 차단")+" · "+limits);
  }
  const connectionLabels={disconnected:"끊김", checking:"확인 중", unavailable:"확인 불가", connected:"연결됨"};
  const connectionActions={disconnected:"전원과 연결 포트 확인",checking:"자동 확인 결과 대기",
    unavailable:"수집 상태 확인",connected:"반복 이력 확인"};
  const connectionEvents={ACTIVE_MISSING:"활성 목록에서 처음 빠짐",ACTIVE_RETURN:"다시 감지됨",
    STATE_DOWN:"끊김 확인",BASELINE_DOWN:"처음 관측했을 때 이미 끊김",STATE_UP:"연결 확인",
    RECOVERED:"안정 복구",RECOVERY:"안정 복구",UPTIME_RESET:"가동시간 감소",RESET_CLUE:"재시작 단서",OWNER_MOVED:"담당 장비 변경",GAP:"수집 공백"};
  const connectionReasons={ACTIVE_CONFIRMATION_EXPIRED:"자동 확인 기한이 지났습니다.",
    STALE:"최근 수집 자료가 오래됐습니다.",PEER_MISSING:"일부 장비의 응답이 없습니다.",
    parse_error:"수집 결과를 해석하지 못했습니다.",IDENTITY_UNRESOLVED:"장비 정보가 일치하지 않습니다.",
    OWNER_CONFLICT:"담당 장비 정보가 충돌합니다."};
  function connectionEventLabel(event){
    const evidence=event.restart;
    if(evidence){
      const label=evidence.verified?"검증된 가동시간 감소 · 재시작 근거":"재시작 단서 · 미확인";
      const source={database_status:"인벤토리",active_uptime:"활성 목록"}[evidence.source];
      return label+(source&&Number.isFinite(evidence.before_seconds)&&Number.isFinite(evidence.after_seconds)?
        " ("+source+" "+evidence.before_seconds+"초 → "+evidence.after_seconds+"초)":"");
    }
    return connectionEvents[event.kind]||event.kind;
  }
  function connectionEvidenceText(summary){
    return (summary.partial?"표시된 최근 사건 기준 · ":"")+"끊김 확인 "+summary.observed_down+
      "회 · 재시작 근거 "+summary.restart_evidence+"회 · 미확인 단서 "+summary.restart_clue+
      "건 (수집 공백은 끊김에 포함하지 않음)";
  }
  function connectionBoard(box,data,scopeKey,liveRows,retain){
    const compact=data.connection;
    if(connectionScope!==scopeKey){
      connectionScope=scopeKey;
      connectionSelection=null;
      ++connectionFocusEpoch;
    }
    const selected=connectionSelection;
    const rowKey=row=>JSON.stringify([scopeKey,row.ref,row.controller,row.scope]);
    if(selected && !compact?.rows?.some(row=>rowKey(row)===selected))connectionSelection=null;
    if(!compact){
      box.append(help("AP 연결 상태를 확인할 수 없습니다. 수집 상태를 먼저 확인하세요."));
      return;
    }
    if(!compact.counts){
      const state={disabled:"AP 연결 감시가 꺼져 있습니다.",
        unconfigured:"감시 범위를 아직 지정하지 않았거나 현재 범위에 권한이 없습니다.",
        pending:"첫 상태를 확인하고 있습니다.",
        unavailable:"AP 연결 상태를 확인할 수 없습니다. 수집 상태를 먼저 확인하세요."};
      box.append(help(state[compact.coverage]||state.unavailable));
      return;
    }
    const counts=compact.counts;
    const headline=el("strong",counts.disconnected+"대 끊김");
    box.append(headline,help("연결됨 "+counts.connected+"대 · 확인 중 "+counts.checking+"대 · 확인 불가 "+counts.unavailable+"대"),
      help("최근 확인 "+stamp(compact.last_valid)+" · 감시 범위 "+compact.scope_count+"개"));
    if(compact.coverage==="partial")box.append(help("일부 상태를 확인할 수 없습니다. 표시된 수치는 관측된 범위 기준입니다."));
    if(!compact.rows.length && compact.coverage==="observed")box.append(help("현재 확인할 AP가 없습니다."));
    if(compact.rows.length)box.append(el("h4","확인할 AP "+compact.attention_total+"대"));
    const blocks=new Map();
    for(const row of compact.rows){
      // Only the same proven observation time and owner, never inferred cause.
      const id=row.state==="disconnected"&&Number.isSafeInteger(row.down_since)&&row.scope&&row.controller
        ?JSON.stringify([row.scope,row.controller,row.down_since]):rowKey(row);
      if(!blocks.has(id))blocks.set(id,[]);
      blocks.get(id).push(row);
    }
    for(const rows of blocks.values()) for(const [index,row] of rows.entries()){
      if(index===0&&rows.length>1)box.append(el("h5","같은 시각에 확인된 끊김 "+rows.length+"대 · "+
        row.controller+" · "+stamp(row.down_since)+" (원인은 각각 확인)"));
      const key=rowKey(row);
      const signature=JSON.stringify([data.snapshot,row]);
      const previous=liveRows?.find(node=>node.awqmRowKey===key&&node.awqmConnectionSignature===signature);
      if(previous){
        box.append(retain(previous));
        continue;
      }
      const line=el("details",null,"ap-connection-row"), summary=el("summary");
      line.awqmRowKey=key;
      line.awqmConnectionSignature=signature;
      line.awqmLiveHost=true;
      summary.dataset.focusKey="ap-connection-"+connectionFocusEpoch+":"+row.ref+":"+row.controller;
      summary.append(el("strong",connectionLabels[row.state]||connectionLabels.unavailable),
        document.createTextNode(" · "+row.name+" · "+(row.controller||"담당 장비 미확인")+" · "+
          (Number.isSafeInteger(row.down_since)?stamp(row.down_since)+" 확인 · ":"")+
          (Number.isInteger(row.occurrences)&&row.state==="connected"?"24시간 내 "+row.occurrences+"회 · ":"")+
          (connectionActions[row.state]||connectionActions.unavailable)));
      const pane=el("div");
      line.append(summary,pane);
      line.ontoggle=async()=>{
        if(!valid(line))return;
        if(!line.open){
          if(connectionSelection===key)connectionSelection=null;
          return;
        }
        connectionSelection=key;
        if(pane.dataset.loaded)return;
        pane.dataset.loaded="pending";
        pane.replaceChildren(help("연결 이력 확인 중"));
        try {
          const d=await query({view:"detail",ref:row.ref,expected_controller:row.controller,window:"24h"});
          if(!valid(line))return;
          const events=(d.timeline||[]).filter(e=>connectionEvents[e.kind]);
          pane.replaceChildren(help("최근 유효 확인 "+stamp(row.last_valid)),
            help(connectionReasons[row.reason]||connectionActions[row.state]||connectionActions.unavailable));
          if(d.history_basis==="membership_unconfirmed")pane.append(help("당시 담당 장비를 확인하지 못해 이력을 표시하지 않습니다."));
          else if(events.length){
            if(d.connection_evidence)pane.append(help(connectionEvidenceText(d.connection_evidence)));
            pane.append(table(["확인 시각","연결 이력"],
              events.slice(0,12).map(event=>[stamp(event.at),connectionEventLabel(event)])));
          }
          else pane.append(help("최근 24시간 안에 확인된 연결 이력이 없습니다."));
          pane.append(button("장애 관리에서 자세히 보기",()=>{entry={ref:row.ref,snapshot:data.snapshot};show();}));
          pane.dataset.loaded="complete";
        }catch(e){
          if(valid(line)){delete pane.dataset.loaded;pane.replaceChildren(help(error(e)));}
        }
      };
      if(connectionSelection===key)line.open=true;
      box.append(line);
    }
  }
  const quickReasons={
    administrator_required:"관리자만 변경할 수 있습니다.",
    storage_unavailable:"설정 자료를 확인할 수 없습니다.",
    scope_required:"승인한 WLC 범위가 없습니다. 환경 설정의 품질 판단 설정에서 확인하세요.",
    writer_required:"기존 점검 시작 버튼으로 수집을 시작한 뒤 설정을 바꿀 수 있습니다.",
    monitor_disabled:"AP 연결 감시를 먼저 켜세요.",
    silent_observation:"무알림 관찰 중입니다. 품질 판단 설정에서 정책을 확인하세요.",
    windows_disabled:"환경 설정에서 데스크톱 전체 알림을 먼저 켜세요."
  };
  let quickSaving=false;
  function quickControls(data,onChanged){
    const box=el("div",null,"availability-tools");
    box.id="ap-connection-controls";
    const status=help("");
    status.id="ap-connection-control-status";
    status.setAttribute("role","status");
    const make=(field,label,state)=>{
      const control=button(label,async event=>{
        const target=event.currentTarget;
        if(!valid(target)||quickSaving||state.blocked)return;
        const output=target.closest("#ap-connection-controls")?.querySelector("#ap-connection-control-status");
        quickSaving=true;
        target.setAttribute("aria-busy","true");
        if(output)output.textContent="설정을 반영하고 있습니다.";
        try{
          await submit({action:"quick_settings",version:data.version,
            request_id:crypto.randomUUID(),changes:{[field]:!state.on}});
          if(valid(target)&&onChanged)await onChanged();
        }catch(e){if(output?.isConnected)output.textContent=error(e);}
        finally{
          quickSaving=false;
          if(target.isConnected)target.removeAttribute("aria-busy");
        }
      },"ap-quick-"+field);
      control.setAttribute("aria-label",label);
      control.setAttribute("aria-pressed",String(state.on));
      control.setAttribute("aria-describedby",status.id);
      control.disabled=!!state.blocked;
      control.append(el("span",state.on?" · 켜짐":" · 꺼짐"));
      box.append(control);
    };
    make("enabled","AP 연결 감시",data.quick.watch);
    if(data.quick.popup)make("tray","장애·복구 팝업 받기",data.quick.popup);
    const reasons=[data.quick.watch.reason,data.quick.popup?.reason].filter(Boolean);
    status.textContent=[...new Set(reasons)].map(key=>quickReasons[key]).filter(Boolean).join(" ");
    box.append(status);
    return box;
  }
  function board(data,{scopeKey="",liveRows,retain,quick=false,onChanged}={}){
    const box=section("board","AP 연결 상태");
    connectionBoard(box,data,scopeKey,liveRows,retain);
    if(quick&&data.quick&&!data.problem)box.append(quickControls(data,onChanged));
    if(data.problem||!data.enabled||!data.counts)return box;
    const legacy=el("details");
    legacy.append(el("summary","기존 가용성 조회"));
    const cards=el("div",null,"availability-kpi");
    for(const key of ["DOWN","repeat","queue","UNKNOWN","common"]){
      const b=button(filters[key],()=>{entry={filter:key,snapshot:data.snapshot};show();},"availability-"+key);
      b.dataset.availability=key;
      b.append(el("strong",data.counts[key]+"대"));
      cards.append(b);
    }
    legacy.append(cards);
    const top=el("details");
    top.append(el("summary","클러스터별 상위 5대 · "+stamp(data.at)+" KST"));
    for(const [scope,items] of Object.entries(data.top)){
      top.append(tools(el("strong",scope),...items.map(r=>button(r.name+" · "+r.state+" · "+r.risk,
        ()=>{entry={ref:r.ref,snapshot:data.snapshot};show();}))));
    }
    legacy.append(top);
    if(data.alert)legacy.append(help("최근 알림 · "+stamp(data.alert.at)+" · "+(data.alert.text||data.alert.state)));
    box.append(legacy);
    return box;
  }
  function jobTable(items){
    const reasons={field_approval:"현장 승인 필요",cpu_protection:"WLC CPU 보호",down:"복구 후 재확인",
      wlc_rate_limit:"WLC 작업 한도",ap_cooldown:"AP 재시도 대기",correlation_wait:"공통 원인 확인 대기",
      binding_stale:"대상 근거 만료",common:"공통 사건",collection_priority:"기본 수집 우선"};
    return items.length?table(["시각 (KST)","요청","발동 근거","진단 상태","보류·결과","다음 시도 가능"],
      items.map(j=>[stamp(j.at),j.mode==="auto"?"자동":"수동",j.trigger,states[j.state]||j.state,
        j.evidence_expired?"보존 기간 만료":(reasons[j.reason]||j.reason||j.results.map(r=>r.command+" "+r.state).join(" · ")||"—"),stamp(j.next_at)]))
      :help("등록된 진단 요청이 없습니다.");
  }
  function diagnostics(controller){
    const box=section("diagnostics","AP 가용성 수집 및 상세 진단");
    const pane=el("div","진단 이력 확인 중");
    box.append(pane);
    query({view:"diagnostics",controller}).then(d=>{
      if(!valid(box))return;
      const seen=new Set(),latest=[],last=new Map();
      for(const r of d.coverage){
        if(controller&&r.controller!==controller)continue;
        const id=JSON.stringify([r.controller,r.command]);
        if(!seen.has(id)){latest.push([id,r]);seen.add(id);}
        if(r.state==="success"&&!last.has(id))last.set(id,r.at);
      }
      pane.replaceChildren(policy(d),latest.length?table(["WLC","역할","수집원","최근 시도","결과","사유","주기(초)","최근 성공","다음 예정"],
        latest.map(([id,r])=>[r.controller,r.role,r.command,stamp(r.at),r.state,r.reason||"—",r.interval,stamp(last.get(id)),stamp(r.next_due)]))
        :help("해당 범위의 관측 기록이 없습니다."),el("h4","최근 상세 진단 · 최대 40건"),jobTable(d.jobs));
    }).catch(e=>{if(valid(box))pane.textContent=error(e);});
    return box;
  }
  function observations(controller){
    const box=el("details",null,"panel ap-availability");
    box.id="availability-observations";
    const pane=el("div");
    box.append(el("summary","AP 가용성 · 단절 이력 및 점검 상태"),pane);
    box.ontoggle=()=>{if(box.open)list(pane,controller,false);else pane.replaceChildren();};
    return box;
  }
  function list(target,controller,incident=true,layoutReady=null){
    const initial=incident?entry:null;
    if(incident)entry=null;
    let serial=0, page=1, snapshot=initial?.snapshot||"", jump=!!initial;
    const box=section("list","AP 가용성"), status=el("p"), body=el("div"), detail=el("div");
    status.setAttribute("role","status");
    const choice=select(filters,initial?.filter||"all"), windowSize=select(periods,"24h");
    const first=()=>{page=1;snapshot="";load();};
    choice.onchange=first;
    windowSize.onchange=first;
    box.append(tools(field("목록",choice),field("조회 기간",windowSize),button("최신 자료",first)),status,body,detail);
    target.replaceChildren(box);
    async function load(){
      const ticket=++serial;
      const params={controller,filter:choice.value,page,window:windowSize.value,snapshot};
      const current=()=>ticket===serial&&valid(box);
      status.textContent="저장된 AP 목록 확인 중";
      detail.replaceChildren();body.replaceChildren();
      try{
        const d=await query(params);
        if(jump&&layoutReady)await layoutReady;
        if(!current())return;
        snapshot=d.snapshot;
        const pages=Math.max(1,Math.ceil(d.total/d.size));
        status.textContent=stamp(d.at)+" KST · "+d.total+"대 · "+page+" / "+pages+"쪽";
        body.append(policy(d));
        const open=(ref,owner)=>showDetail(detail,ref,first,windowSize.value,owner,controller);
        // Scroll only once the final table height is available on a compact screen.
        const reveal=()=>{if(jump){box.scrollIntoView({block:"start"});jump=false;}};
        if(!d.rows.length){body.append(help("해당 조건의 AP가 없습니다."));reveal();return;}
        const items=d.rows.map(r=>{
          const metric=r.metrics[params.window]||{};
          return [button(r.name,()=>open(r.ref,r.controller)),r.scope,r.controller,
            r.state+" "+(states[r.severity]||""),r.risk+(r.mandatory?" · 필수":r.watching?" · 관찰":""),
            states[r.task.state]||"—",metric.transitions,metric.cycles,metric.occurrences,
            r.metrics["60m"]?.occurrences,r.metrics["24h"]?.occurrences,stamp(r.at),stamp(r.last_down),stamp(r.first_up),
            r.common?"공통 "+r.common.slice(0,6):r.candidate?"후보 "+r.candidate.slice(0,6):r.reason||"—"];
        });
        const previous=button("이전",()=>{page--;load();}),next=button("다음",()=>{page++;load();});
        previous.disabled=page<=1;next.disabled=page>=pages;
        async function download(format){
          try{
            const result=await query({...params,snapshot,format});
            if(!current())return;
            const link=el("a");
            link.href=URL.createObjectURL(new Blob([result.content],{type:format==="csv"?"text/csv":"text/markdown"}));
            link.download="AWQM-AP-"+page+"."+(format==="csv"?"csv":"md");
            link.click();
            setTimeout(()=>URL.revokeObjectURL(link.href),10000);
          }catch(e){if(current())status.textContent=error(e);}
        }
        body.append(tools(previous,next,el("span","이 페이지 점검표"),button("CSV",()=>download("csv")),
          button("Markdown",()=>download("markdown"))),
          table(["AP","범위","WLC","현재","위험","점검","전이(회)","완료 주기(회)","발생(건)","60분(건)","24시간(건)",
            "관측 (KST)","마지막 DOWN","첫 UP","공통·보류"],items));
        reveal();
        if(initial?.ref){open(initial.ref);initial.ref="";}
      }catch(e){if(current())status.textContent=error(e);}
    }
    load();
    return first;
  }
  async function showDetail(host,ref,reload,windowSize,expected,controller){
    const box=section("detail","상세 근거"), status=el("p","근거 조회 중");
    host.replaceChildren(box);
    box.append(status);
    status.setAttribute("role","status");
    try{
      const d=await query({view:"detail",ref,window:windowSize,...(controller?{controller}:{}),
        ...(expected?{expected_controller:expected}:{})}),r=d.item;
      if(!valid(box))return;
      status.textContent="";
      if(d.history_basis==="membership_unconfirmed")status.textContent="당시 WLC 소속을 확인할 수 없어 이력을 표시하지 않습니다.";
      box.append(tools(el("strong",r.name+" · "+r.state+" · "+r.risk),button("닫기",()=>host.replaceChildren()),
        r.ap_token?button("AP 전체 분석·집중 관측",()=>openAp(r.ap_token,0,r.controller)):
          el("span","현재 RF 관측과 사이트·AP·담당 WLC가 일치할 때 전체 분석을 열 수 있습니다.")),
        help("관측 시작 "+stamp(r.started_at)+" · 최근 유효 확인 "+stamp(r.last_valid)+" · 담당 "+(r.controller||"미확인")+
          " · 복구 확정 "+stamp(r.recovered_at)+" · "+(r.exclusion||r.reason||r.kind||"일반 감시")),
        help("DB "+(r.db_flags||"—")+" · Active "+(r.active_flags||"—")+" · 가동시간 "+(r.uptime??"미측정")+
          " · "+(r.uptime_source||"출처 미확인")+" · 7일 발생일 "+(r.metrics.d7??"미확인")+" · "+(r.risk_reasons||[]).join(" / ")),
        table(["기간","전이(회)","주기(회)","발생(건)","제외 전(건)","누적 DOWN(초)","최장 DOWN(초)","공백(건)"],
          Object.keys(periods).filter(k=>r.metrics[k]).map(k=>{
            const m=r.metrics[k];
            return [periods[k],m.transitions,m.cycles,m.occurrences,m.raw_occurrences,m.down_total,m.longest_down,m.gaps];
          })),
        el("h4","원인 후보와 다음 점검"),
        table(["관측 사실","가능한 원인","신뢰도","부족한 근거","다음 확인"],d.causes.map(c=>[c.fact,c.category,c.confidence,c.missing||"—",c.next])));
      const observed=d.repeat_history;
      if(observed && d.history_basis!=="membership_unconfirmed"){
        const elapsed=t=>t===null?"미확인":Math.floor(t/60)+"분"+(t%60?" "+t%60+"초":"");
        const side=section("repeat-detail","24시간 반복 끊김");
        side.append(help("현재 "+(connectionLabels[{UP:"connected",DOWN:"disconnected"}[r.state]]||"확인 불가")
          +" · 반복 위험 "+(states[r.risk]||r.risk)),
          help((observed.partial?"최근 일부 자료 · ":"")+"유효 끊김 "+observed.valid_down_starts
            +"회 · 관측 누적 "+elapsed(observed.observed_seconds)),
          help("발생 시작 간격: "+(observed.intervals_seconds.map(elapsed).join(" · ")||"비교할 기록 없음")),
          help("판정 이유: "+((r.risk_reasons||[]).map(code=>({
            "E60>=2":"최근 60분에 유효 사건 2회 이상","E24>=3":"최근 24시간에 유효 사건 3회 이상",
            "E24>=2+EVIDENCE":"24시간에 유효 사건 2회 이상 및 추가 근거",
            "E24>=2":"최근 24시간에 유효 사건 2회 이상","D7>=3":"최근 7일 중 3일 이상 발생"
          })[code]||code).join(" · ")||"추가 판정 근거 없음")),
          help("처음·공백 뒤 이미 끊긴 상태는 새 발생에 포함하지 않습니다. 시간은 마지막 Down 관측까지만 계산합니다."));
        if(observed.segments.length)side.append(table(["첫 Down 관측 (KST)","마지막 Down 관측 (KST)","관측 시간"],
          observed.segments.map(s=>[stamp(s.from),stamp(s.through),elapsed(s.seconds)])));
        box.insertBefore(side,box.querySelector("h4"));
      }
      if(d.group)box.append(tools(el("strong","공통 사건 · "+d.group.state+" · "+d.group.causes.join(" / ")),...d.group.members.map(key=>
        button("AP-"+key.slice(0,8),()=>showDetail(host,key,reload,windowSize,null,controller)))));
      if(d.group?.topology){
        const topology=d.group.topology;
        const links=section("common-links","같은 시간대의 연결 근거");
        links.append(help("당시 연결 확인 "+topology.mapped_aps+"대 / "+topology.total_aps+"대"
          +(topology.partial?" · 일부만 표시":"")+" · 원인은 아직 확정할 수 없습니다."));
        if(!topology.switches.length)links.append(help("유효한 스위치·포트 근거가 없습니다. 확인된 AP와 담당 WLC만 표시합니다."));
        for(const sw of topology.switches){
          links.append(el("h5",(sw.shared?"공통 스위치 ":"스위치 ")+"SW-"+sw.ref.slice(0,8)+" · "+sw.ap_count+"대"),
            table(["AP","담당 WLC","확인된 포트"],sw.members.map(m=>[
              button("AP-"+m.ref.slice(0,8),()=>showDetail(host,m.ref,reload,windowSize,m.controller,controller)),
              m.controller,m.port])));
        }
        if(topology.switches.some(sw=>sw.shared))
          links.append(help("먼저 공통 스위치의 전원과 업링크를 확인한 뒤, 표시된 AP 포트를 확인하세요."));
        box.append(links);
      }
      box.append(el("h4","점검 기록 · "+(states[r.task.state]||"없음")),
        help([r.task.assignee,r.task.note,r.task.snooze_until?"알림 보류 만료 "+stamp(r.task.snooze_until):""].filter(Boolean).join(" · ")));
      if(d.tasks.length)box.append(table(["기록 (KST)","점검","담당","점검 결과"],
        d.tasks.map(t=>[stamp(t.at),states[t.state]||t.state,t.assignee||"—",t.result||"—"])));
      const actions=el("fieldset"), reason=input(), owner=input("text",r.task.assignee||"");
      actions.disabled=!d.writable;
      if(!d.writable)box.append(help("점검을 시작하면 기록을 변경할 수 있습니다."));
      owner.maxLength=64;
      actions.append(field("점검 메모·사유",reason),field("담당자",owner));
      const feedback=el("p");feedback.setAttribute("role","status");
      async function change(action,extra={}){
        if(!reason.value.trim()){feedback.textContent="사유를 입력하세요.";reason.focus();return;}
        actions.disabled=true;
        try{
          const saved=await submit({action,ref,revision:r.revision,request_id:crypto.randomUUID(),reason:reason.value,...extra});
          if(!valid(box))return;
          actions.disabled=false;
          feedback.textContent="저장 완료"+(saved.state?" · "+(states[saved.state]||saved.state):"");
          if(action==="inspection"||action==="snooze")feedback.textContent+=" · "+(states[extra.state]||"보류");
          actions.disabled=true;
          feedback.append(button("목록 갱신",reload));
        }catch(e){if(valid(box)){feedback.textContent=error(e);actions.disabled=false;}}
      }
      if(["open","ack","working"].includes(r.task.state)){
        const hours=select({2:"2시간",8:"8시간",24:"24시간",168:"7일"},2);
        const kind=select({all:"모든 유형",STATE_DOWN:"단절",UPTIME_RESET:"초기화 의심"},"all");
        actions.append(tools(...(d.admin?["ack","working","done","exception"]:["ack","working","done"]).map(state=>
          button(state==="ack"?"확인 기록":states[state],()=>change("inspection",{state,assignee:owner.value})))),
          tools(field("알림 보류",hours),field("대상 유형",kind),button("보류 적용",()=>change("snooze",{hours:Number(hours.value),snooze_kind:kind.value}))));
      }
      if(d.admin&&d.configured){
        if(d.deep&&d.enabled&&r.has_incident&&r.state==="UP"&&!r.common&&!r.candidate&&!r.exclusion)actions.append(button("상세 진단 재조회",()=>change("diagnose")));
        if(r.candidate)actions.append(button("공통 장애 확정",()=>change("confirm",{candidate:r.candidate})));
        const kind=select({MAINTENANCE_MODE:"계획 점검",PLANNED_UPGRADE:"계획 업그레이드",ADMIN_INITIATED_REBOOT:"관리자 재부팅 기록"},"MAINTENANCE_MODE");
        const start=input("datetime-local"),end=input("datetime-local");
        const epoch=node=>Date.parse(node.value+"+09:00")/1000;
        actions.append(tools(field("작업 분류",kind),field("시작 (KST)",start),field("종료 (KST)",end),
          button("이 AP 작업 승인",()=>change("maintenance",{kind:kind.value,start:epoch(start),end:epoch(end)}))));
      }
      box.append(actions,feedback);
      if(d.maintenance.length)box.append(table(["작업","시작 (KST)","종료 (KST)","사유"],d.maintenance.map(m=>[m.kind,stamp(m.start),stamp(m.end),m.reason||"—"])));
      box.append(el("h4","최근 진단 및 단서 · 최대 10건"),jobTable(d.jobs));
      if(d.evidence.length)box.append(table(["채취 시각","종류","재부팅","재접속","Hard","Soft","Crash","요청·공급 전력","포트","LLDP"],
        d.evidence.map(e=>[stamp(e.at),e.command||e.kind,e.reboots,e.bootstraps,e.hard,e.soft,e.crash,
          (e.requested??"—")+" / "+(e.supplied??"—"),e.port_status||e.port_change,e.lldp_present])));
      box.append(el("h4",periods[windowSize]+" 타임라인 · 관측 범위 (KST)"+(d.truncated?" · 최근 200건":"")),
        d.connection_evidence?help(connectionEvidenceText(d.connection_evidence)):help(""),
        d.timeline.length?table(["이전 확인","관측","담당","구분","상태","근거·제외"],
          d.timeline.map(e=>[stamp(e.previous_at),stamp(e.at),e.controller,connectionEventLabel(e),e.state,e.reason||e.exclusion||"—"])):help("기간 내 사건이 없습니다."));
      box.scrollIntoView({block:"start"});
    }catch(e){if(valid(box))status.textContent=error(e);}
  }
  function settings(){
    const box=section("settings","AP 가용성 · 반복 단절");
    const status=el("p","설정 확인 중");
    status.setAttribute("role","status");
    box.append(status);
    const availabilityReadiness=el("p","감시 대상 수 확인 중…","obs-note");
    availabilityReadiness.dataset.apWatchReadiness="true";
    availabilityReadiness.setAttribute("aria-live","polite");
    box.append(availabilityReadiness);
    query({view:"watch_readiness"}).then(summary=>{
      if(!valid(box))return;
      const count=n=>Number.isSafeInteger(n)&&n>=0?n+"대":"미확인";
      const labels={disabled:"감시 꺼짐",approval_required:"감시 준비 필요 · 현재 등록과 일치하는 승인 없음",
        unverified:"판단 보류 · 현재 수집 근거 미확인",pending:"관측 대기 · 확인한 새 자료 없음",
        partial:"일부 승인 범위 관측 확인",observed:"확인된 승인 범위 관측"};
      availabilityReadiness.textContent=(labels[summary.state]||labels.unverified)+
        " · 등록 "+count(summary.registered)+" / 저장 승인 "+count(summary.approved)+
        " / 검증된 현재 자료 "+count(summary.verified)+" / 저장 관측 확인 "+count(summary.observed)+
        (summary.shadow===true?" · 무알림 관찰 설정 켜짐":"")+
        " · 저장 승인은 등록 ID 기준이며 정상 또는 장애 확정이 아닙니다.";
    }).catch(()=>{if(valid(box))availabilityReadiness.textContent="감시 대상 확인 불가 · 정상 또는 장애로 판단하지 않습니다.";});
    query({view:"settings"}).then(d=>{
      if(!valid(box))return;
      const options=d.settings, form=el("fieldset"), controls={}, groups=el("div"), membership=[];
      form.disabled=!d.admin||!d.writable;
      status.textContent=!d.admin?"관리자만 설정을 변경할 수 있습니다.":!d.writable?
        "점검을 시작하면 설정을 변경할 수 있습니다.":"적용 시각 "+stamp(options.updated_at)+" KST";
      box.append(policy(d),help("DOWN 관찰 5분부터 경고, 15분부터 긴급 · 60분 내 유효 발생 2건이면 우선 점검합니다. 현재 UP이어도 점검은 유지됩니다."));
      const switches=el("div",null,"availability-switches");
      for(const [key,title] of Object.entries({enabled:"가용성 감시",shadow:"무알림 관찰",tray:"트레이 수신 동의",
          deep:"관리자 상세 조회 허용",auto:"의심 AP 자동 상세 진단"})){
        if(key==="tray"&&d.tray_consent===null)continue;
        controls[key]=input("checkbox",options[key]);
        switches.append(field(title,controls[key]));
      }
      const consent=d.tray_consent===null?"트레이 팝업은 데스크톱에서만 지원합니다.":
        "데스크톱 전체 알림 "+(d.tray_consent?"ON":"OFF")+" · 전체 알림과 트레이 수신에 동의하고 무알림 관찰을 끈 경우에만 팝업을 보냅니다.";
      form.append(switches,help(consent),help("신규 상세 명령은 현장 확인 전까지 보류하며 기존에 승인된 포트 자료만 재사용합니다."),
        help("장애 이력과 상세 근거 보관, 자동 정리는 데이터 관리에서 바꿀 수 있습니다."));
      if(!d.admin){box.append(form);return;}
      const reason=input(), save=button("AP 설정 저장",()=>apply());
      const reset=()=>{status.textContent="아직 저장하지 않은 변경입니다.";};
      function addScope(scope={}){
        const group={site:input("text",scope.site),scope:input("text",scope.scope),
          controllers:input("text",(scope.controllers||[]).join(",")),skew:input("number",scope.skew??""),
          verified:input("checkbox",scope.uptime_verified)};
        group.skew.min="0";
        const row=tools(field("사이트",group.site),field("소유 범위",group.scope),field("WLC ID (쉼표 구분)",group.controllers),
          field("허용 시차(초)",group.skew),field("가동시간 의미 검증",group.verified),
          button("범위 제거",()=>{membership.splice(membership.indexOf(group),1);row.remove();reset();}));
        membership.push(group);groups.append(row);
      }
      const normalizeScope=({site,scope,skew,controllers,uptime_verified})=>({site,scope,skew,controllers,uptime_verified});
      options.scopes.forEach(addScope);
      form.append(el("h4","승인한 WLC 범위"),help("등록된 WLC ID · "+(d.controllers.join(", ")||"없음")),
        help("동일 사이트의 실제 담당 가능 WLC만 묶으세요. 신뢰 키와 역할 확인이 필요합니다. 시차는 실제 수집 편차를 기준으로 입력하세요."),
        groups,button("범위 추가",()=>{addScope();reset();}),tools(field("변경 사유",reason),save));
      form.oninput=e=>{if(e.target!==reason)reset();};
      box.append(form);
      if(d.changes.length){
        const labels={history_days:"이력",evidence_days:"상세",enabled:"감시",auto:"자동 진단",deep:"상세 조회",
          tray:"트레이",shadow:"무알림",retention:"자동 정리",scopes:"승인 범위"};
        const text=v=>typeof v==="boolean"?(v?"ON":"OFF"):Array.isArray(v)?v.length+"개":String(v);
        box.append(table(["적용 (KST)","작업자","변경","사유"],d.changes.map(c=>[stamp(c.at),c.actor,
          c.values.map(v=>labels[v.field]+" "+text(v.before)+" → "+text(v.after)).join(" · ")||c.kind,c.reason])));
      }
      async function apply(){
        if(!d.admin||!d.writable||!valid(box)||form.disabled)return;
        const changes=Object.fromEntries(Object.entries(controls).filter(([k,n])=>options[k]!==n.checked)
          .map(([k,n])=>[k,n.checked]));
        const scopes=membership.map(g=>({site:g.site.value.trim(),scope:g.scope.value.trim(),skew:g.skew.valueAsNumber,
          controllers:g.controllers.value.split(",").map(id=>id.trim()),uptime_verified:g.verified.checked}));
        if(JSON.stringify(scopes)!==JSON.stringify(options.scopes.map(normalizeScope)))changes.scopes=scopes;
        if(!Object.keys(changes).length){status.textContent="저장할 변경 사항이 없습니다.";return;}
        // Auto-label a switch-only change within an existing registered,
        // saved scope. Scope/privilege/notification changes still require a reason.
        const savedScope=options.scopes.some(scope=>scope.uptime_verified===true&&scope.controllers.length>0
          &&scope.controllers.every(id=>d.controllers.includes(id)));
        const onlyWatch=Object.keys(changes).length===1&&Object.hasOwn(changes,"enabled");
        const reasonText=reason.value.trim()||(onlyWatch&&savedScope?
          "가용성 감시 "+(changes.enabled?"켜기":"끄기")+" (기존 승인 범위 유지)":"");
        if(!reasonText){status.textContent="변경 사유를 입력하세요.";reason.focus();return;}
        form.disabled=true;
        try{
          const reply=await submit({action:"settings",version:options.version,reason:reasonText,
            request_id:crypto.randomUUID(),changes});
          if(!valid(box))return;
          const next=settings();
          next.prepend(help("저장 완료 · "+stamp(reply.updated_at)+" KST"));
          box.replaceWith(next);
        }catch(e){if(valid(box))status.textContent=error(e);}
        finally{if(valid(box))form.disabled=false;}
      }
    }).catch(e=>{if(valid(box))status.textContent=error(e);});
    return box;
  }
  function retentionSettings(){
    const box=section("retention","AP 장애 데이터 보관 기간");
    const status=el("p","저장된 보관 기간 확인 중…");
    status.setAttribute("role","status");
    box.append(status,help("AP 장애 이력과 상세 진단 근거만 관리합니다. 로컬 Radio 원시 이력은 별도입니다. 상세 근거는 이력보다 먼저 정리될 수 있습니다."));
    query({view:"settings"}).then(d=>{
      if(!valid(box))return;
      let options=d.settings, receipt=null;
      const form=el("fieldset"), history=input("number",options.history_days), evidence=input("number",options.evidence_days);
      const auto=input("checkbox",options.retention), reason=input();
      history.min=evidence.min="1";
      const labels={history_days:"장애 이력",evidence_days:"상세 진단 근거",retention:"자동 정리"};
      const delta=el("p",null,"obs-note"), estimate=el("p",null,"obs-note");
      form.disabled=!d.admin||!d.writable;
      form.append(tools(field("장애 이력 보존일",history),field("상세 진단 보존일",evidence),field("장애 데이터 자동 정리",auto)),
        delta,help("감시와 자동 정리가 모두 켜지고 백업·보호 조건을 통과할 때만 정리합니다. 보관 정책 저장은 삭제 실행이 아닙니다."));
      status.textContent=!d.admin?"관리자만 보관 정책을 변경할 수 있습니다.":!d.writable?
        "점검을 시작하면 보관 정책을 변경할 수 있습니다.":"저장된 AP 보관 정책";
      box.append(form);
      if(!d.admin)return;
      const preview=button("정리 미리보기",()=>apply(true));
      const save=button("AP 보관 정책 저장",()=>apply(false));
      form.append(estimate,tools(field("변경 사유",reason),preview,save));
      function draft(){
        const current={history_days:history.valueAsNumber,evidence_days:evidence.valueAsNumber,retention:auto.checked};
        if(![current.history_days,current.evidence_days].every(n=>Number.isSafeInteger(n)&&n>0))return null;
        return Object.fromEntries(Object.entries(current).filter(([key,value])=>options[key]!==value));
      }
      const text=(value)=>typeof value==="boolean"?(value?"켜짐":"꺼짐"):value+"일";
      function compare(){
        const changes=draft();
        delta.textContent=changes?Object.entries(changes).map(([k,v])=>labels[k]+" "+text(options[k])+" → "+text(v)).join(" · "):
          "보관 기간은 1일 이상의 정수로 입력하세요.";
      }
      function review(p){
        estimate.textContent="정리 후보 "+p.candidates+"건 · 보호 "+p.protected+"건 · 가장 오래된 후보 "+stamp(p.oldest)+
          " · 미리보기이며 지금 삭제하지 않습니다.";
      }
      if(d.preview)review(d.preview);
      form.oninput=e=>{if(e.target!==reason){receipt=null;estimate.textContent="";compare();}};
      async function apply(onlyPreview){
        if(!d.admin||!d.writable||!valid(box)||form.disabled)return;
        const changes=draft();
        if(!changes||!Object.keys(changes).length){
          status.textContent=changes?"저장할 변경 사항이 없습니다.":"보관 기간은 1일 이상의 정수로 입력하세요.";
          return;
        }
        const fingerprint=JSON.stringify([options.version, changes]);
        const required=changes.retention===true||changes.history_days<options.history_days||changes.evidence_days<options.evidence_days;
        if(!onlyPreview&&required){
          if(!receipt||receipt.fingerprint!==fingerprint){
            status.textContent="자동 정리가 꺼져 있어도 기간 단축 또는 자동 정리 켜기 전에는 미리보기가 필요합니다.";
            return;
          }
          if(performance.now()>receipt.expires){
            receipt=null;status.textContent="미리보기 유효 시간이 지났습니다. 다시 미리보세요.";return;
          }
        }
        if(!onlyPreview&&!reason.value.trim()){status.textContent="변경 사유를 입력하세요.";reason.focus();return;}
        form.disabled=true;
        const outcome=onlyPreview?null:retentionReceipt?.("ap","pending");
        let needsReload=false;
        try{
          const reply=await submit({action:onlyPreview?"preview":"settings",version:options.version,
            request_id:crypto.randomUUID(),reason:reason.value,changes,preview_token:receipt?.token||""});
          if(onlyPreview){
            if(!valid(box))return;
            if(!/^[a-f0-9]{64}$/.test(reply.token||""))throw Error("invalid preview");
            review(reply);
            receipt={fingerprint,token:reply.token,expires:performance.now()+90000};
            status.textContent="미리보기 완료 · 90초 이내에 후보와 보호 건수를 확인하고 저장하세요.";
          }else{
            receipt=null;
            const check=await query({view:"settings"});
            if(check.settings?.version!==reply.version||
               !Object.entries(changes).every(([key,value])=>check.settings[key]===value))throw Error("readback");
            outcome?.("saved");
            if(!valid(box))return;
            options=check.settings;
            history.value=options.history_days;evidence.value=options.evidence_days;auto.checked=options.retention;
            compare();if(check.preview)review(check.preview);
            status.textContent="AP 보관 정책 저장 확인 · 삭제를 실행하지 않았습니다.";
          }
        }catch(e){
          receipt=null;
          if(!onlyPreview&&outcome){
            // Refuse a blind repeat when the previous write may actually have committed.
            try{needsReload=(await query({view:"settings"})).settings?.version!==options.version;}
            catch{needsReload=true;}
            outcome(needsReload?"recheck":"retry");
          }
          if(valid(box))status.textContent=onlyPreview?"미리보기를 확인하지 못했습니다.":
            needsReload?"저장을 확인하지 못했습니다. 새로고침하여 저장된 AP 정책을 확인하세요.":
            "저장을 확인하지 못했습니다. 저장 정책과 후보가 바뀌었는지 확인하고 다시 미리보세요.";
        }finally{if(valid(box))form.disabled=needsReload;}
      }
    }).catch(e=>{if(valid(box))status.textContent=error(e);});
    return box;
  }
  return {board,list,settings,retentionSettings,observations,diagnostics,showDetail};
};
