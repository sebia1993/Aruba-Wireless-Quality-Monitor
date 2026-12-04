"use strict";

// Both hosts render this shell. Only the local adapter can use the desktop grant.
window.AwqmUnified = (() => {
  const desktop = document.body.dataset.host === "desktop";
  const fragment = new URLSearchParams(location.hash.slice(1));
  const credential = desktop ? fragment.get("settings") : null;
  const number = new Intl.NumberFormat("ko-KR");
  const approvalLabels = {
    unconfigured:"현장 승인 전", verified:"승인 유효 · 장비 일치", expired:"승인 기간 만료",
    firmware_mismatch:"펌웨어 불일치 · 재확인 필요", model_mismatch:"장비 모델 불일치 · 재확인 필요",
    host_key_mismatch:"SSH 호스트 키 불일치 · 재확인 필요", identity_pending:"승인 기록 있음 · 장비 일치 확인 대기",
    unavailable:"승인 상태 확인 불가"
  };
  function approvalLabel(code) {
    return Object.hasOwn(approvalLabels, code) ? approvalLabels[code] : approvalLabels.unavailable;
  }
  function node(tag, value, className) {
    const result = document.createElement(tag);
    if (value !== undefined && value !== null) result.textContent = value;
    if (className) result.className = className;
    return result;
  }
  function button(label, action, focusKey) {
    const b = node("button", label);
    b.type = "button";
    if(focusKey)b.dataset.focusKey=focusKey;
    b.addEventListener("click", action);
    return b;
  }
  function measure(value, suffix="") {
    return typeof value === "number" && Number.isFinite(value) ? number.format(value) + suffix : "미측정";
  }
  function time(value) {
    return Number.isFinite(value) ? new Date(value * 1000).toLocaleString("ko-KR", {timeZone:"Asia/Seoul", hour12:false}) + " KST" : "미확인";
  }
  function localResponse(path, options = {}) {
    if (!desktop) return fetch(path, options);
    if (!credential) return Promise.resolve(new Response(JSON.stringify({error:"Windows AWQM에서 웹 화면을 다시 여세요."}), {status:403}));
    const data = {source:path};
    if (options.method === "POST") {
      const fields = Object.fromEntries(new URLSearchParams(options.body));
      delete fields.csrf;
      data.fields = fields;
    }
    return fetch("/api/desktop/analysis", {method:"POST", cache:"no-store", signal:options.signal,
      headers:{"Content-Type":"application/json","X-AWQM-Settings":credential}, body:JSON.stringify(data)});
  }
  function detailHref(kind,id) {
    if (!desktop) return "/#" + kind + "/" + id;
    const params = new URLSearchParams({settings:credential || "",detail:kind + "/" + id});
    return "/#" + params;
  }
  function reportLink(link, current, notify) {
    if (!desktop) return false;
    const source = new URL(link.href);
    link.removeAttribute("href");
    link.setAttribute("role","button");
    link.tabIndex = 0;
    link.addEventListener("keydown", e => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); link.click(); }
    });
    link.addEventListener("click", async e => {
      e.preventDefault();
      if (!current() || link.getAttribute("aria-disabled") === "true") return;
      link.setAttribute("aria-disabled","true");
      try {
        const reply = await localResponse(source.pathname + source.search);
        if (!reply.ok) throw Error(reply.status === 403 ? "보고서 열람 권한을 확인하세요." : "조회 범위에서 보고서를 준비할 수 없습니다.");
        const blob = await reply.blob();
        if (!current() || !link.isConnected) return;
        const url = URL.createObjectURL(blob);
        try {
          const download = node("a"); download.href = url; download.download = link.download;
          document.body.append(download); download.click(); download.remove();
        } finally { setTimeout(() => URL.revokeObjectURL(url),30000); }
      } catch(error) { if(current()) notify(error.message || "보고서 조회 실패"); }
      finally { link.removeAttribute("aria-disabled"); }
    });
    return true;
  }
  function svgNode(tag, attributes) {
    const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
    return element;
  }
  const boardIcons = {
    commands:"M3 3h18v7H3z M3 14h18v7H3z M6 6.5h2 M6 17.5h2",
    ap:"M3 16h18v4H3z M7 16V9 M17 16V9 M9 6a5 5 0 0 1 6 0 M7 3a8 8 0 0 1 10 0",
    radio:"M12 11v10 M9 21h6 M8 7a6 6 0 0 0 0 8 M16 7a6 6 0 0 1 0 8 M5 4a10 10 0 0 0 0 14 M19 4a10 10 0 0 1 0 14 M12 10v2",
    clients:"M8 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M1 21v-2a7 7 0 0 1 14 0v2 M16 4a4 4 0 0 1 0 7 M18 14a6 6 0 0 1 5 6",
    attention:"M12 3 2 21h20z M12 9v5 M12 17v1",
  };
  function boardIcon(key) {
    const icon=svgNode("svg",{viewBox:"0 0 24 24",class:"board-icon","aria-hidden":"true"});
    icon.append(svgNode("path",{d:boardIcons[key]}));
    return icon;
  }
  function bar(value, max, label) {
    if (!Number.isFinite(value) || !Number.isFinite(max) || max<=0 || value<0 || value>max) return null;
    const meter=node("meter",null,"board-meter");
    meter.min=0; meter.max=max; meter.value=value;
    meter.setAttribute("aria-label",label);
    return meter;
  }
  function kpi(label, value, caption, action, key, tone, progress) {
    const item = button("",action,"kpi-"+key);
    item.className="ui-kpi";
    item.dataset.tone = tone || "";
    const heading=node("span",null,"board-kpi-heading");
    heading.append(node("small",label),boardIcon(key));
    item.append(heading,node("strong",typeof value==="string"?value:measure(value)),node("div",caption,"basis"));
    if(progress) item.append(progress);
    return item;
  }
  function stateLabel(state) {
    const local=["수집 대기","연결 중","조회 중","연결 성공","정상 관측","점검 중지","미연결","조회 실패","SSH 연결 실패","SSH 종료 확인 실패","부분 관측"];
    if(local.includes(state))return state;
    return ({self_only:"자체 관측",peer_only:"Peer 관측",peer_disagreement:"Peer 관측 상충",time_unaligned:"시각 불일치",peer_issue_observed:"Peer 상태 확인 필요",self_issue_observed:"자체 상태 확인 필요",connected_observed:"멤버십 관측",running:"점검 중",observed:"최근 관측",fresh:"최근 관측",stale:"갱신 지연",partial:"부분 관측",error:"수집 오류",offline:"연결 중단",
      unavailable:"미관측",unknown:"미확인",pending:"첫 수집 대기",stopped:"점검 중지",collecting:"갱신 중",
      unobserved:"미관측",unverified:"미검증",stale_or_unconfirmed:"오래됨 / 확인 불가"})[state] || "확인 불가";
  }
  function stateMark(state) {
    const span=node("span",stateLabel(state),"observation-state");
    span.dataset.tone=["observed","fresh","connected_observed","연결 성공","정상 관측"].includes(state) ? "good" : ["partial","error","stale","offline","조회 실패","SSH 연결 실패","SSH 종료 확인 실패","부분 관측"].includes(state) ? "warn":"";
    return span;
  }
  function panel(title) {
    const box=node("section",null,"ui-panel"); box.append(node("h3",title)); return box;
  }
  function definition(parent,label,value) {parent.append(node("dt",label),node("dd",value));}
  function membershipDiagram(edges, actions) {
    const ids=[...new Set(edges.flatMap(edge=>[edge.from,edge.to]))].sort();
    const spacing=104, width=spacing*ids.length, base=48;
    const x=new Map(ids.map((id,index)=>[id,spacing*(index+.5)]));
    const frame=node("div",null,"membership-diagram");
    const graph=svgNode("svg",{viewBox:"0 0 "+width+" 82",width,height:82,role:"group","aria-label":"상호 확인된 WLC 논리 연결도"});
    for(const edge of edges){
      const start=x.get(edge.from), end=x.get(edge.to);
      const crest=base-Math.min(46,18+Math.abs(end-start)/spacing*7);
      const arc=svgNode("path",{class:"membership-line",d:`M ${start} ${base+3} C ${start} ${crest} ${end} ${crest} ${end} ${base+3}`});
      const title=svgNode("title",{});title.textContent=edge.from+" ↔ "+edge.to+" · "+time(edge.observed_at);
      arc.append(title);graph.append(arc);
    }
    for(const id of ids){
      const member=svgNode("g",{transform:"translate("+x.get(id)+" "+base+")",role:"button",tabindex:0,
        "aria-label":id+" 관측 범위 선택",class:"membership-node","data-focus-key":"member-"+id});
      const title=svgNode("title",{});title.textContent=id;
      const label=svgNode("text",{x:0,y:20});label.textContent=id.length>13?id.slice(0,12)+"…":id;
      member.append(title,svgNode("rect",{x:-48,y:3,width:96,height:26,rx:5}),svgNode("circle",{cx:0,cy:3,r:2.5}),label);
      member.addEventListener("click",()=>actions.controller(id));
      member.addEventListener("keydown",event=>{
        if(event.key==="Enter" || event.key===" "){event.preventDefault();actions.controller(id);}
      });
      graph.append(member);
    }
    frame.append(graph);return frame;
  }
  function controllers(data, actions, noc) {
    const box = panel(noc?"WLC 클러스터 논리 상황도":"WLC 클러스터 관측"), grid = node("div",null,"controller-grid");
    if(!noc) box.querySelector("h3").append(button("상세 보기",()=>actions.observe("commands"),"wlc-summary"));
    const activeBySlot=key=>new Map((data.load?.[key]?.rows || []).map(r=>[r.controller,r.active]));
    const apLoad=activeBySlot("ap"), clientLoad=activeBySlot("client");
    for (const row of data.controllers || []) {
      const card=node("article",null,"controller-card");
      const name=button(row.id,() => actions.controller(row.id),"wlc-"+row.id);
      name.setAttribute("aria-label",row.id + " 관측 조회");
      const heading=node("h4"); name.prepend(boardIcon("commands")); heading.append(name);
      const details=node("dl"); definition(details,"CPU",measure(row.cpu,"%"));
      const cpu=bar(row.cpu,100,row.id+" CPU 사용률");
      if(cpu) { cpu.classList.add("board-cpu"); details.lastElementChild.append(cpu); }
      definition(details,"Active AP",measure(apLoad.get(row.id)));
      definition(details,"활성 단말",measure(clientLoad.get(row.id))); definition(details,"마지막 성공",time(row.last_success_at));
      if(row.recent_error)definition(details,"최근 수집 오류",row.recent_error);
      const more=node("details"), timing=node("dl");
      definition(timing,"메모리",measure(row.memory,"%"));definition(timing,"다음 예정",time(row.next_due_at));
      if(!row.recent_error)definition(timing,"최근 수집 오류","보고 없음");
      more.append(node("summary","수집 상세"),timing);
      card.append(heading,stateMark(row.status),details,more); grid.append(card);
    }
    if (!grid.childElementCount) grid.append(node("p","이 범위에서 관측한 WLC가 없습니다."));
    const links = data.topology?.links || [];
    const visible=new Set((data.controllers || []).map(row=>row.id));
    const linked = node("ul",null,"logical-links");
    const confirmed=[];
    for (const edge of links) {
      if(edge.state!=="connected_observed" || !Number.isFinite(edge.observed_at) || edge.from===edge.to ||
         !visible.has(edge.from) || !visible.has(edge.to)) continue;
      confirmed.push(edge);
      const link=node("li"), ends=[edge.from,edge.to].map(id=>button(id,()=>actions.controller(id)));
      const join=node("span",null,"board-connection");
      join.setAttribute("role","img");
      join.setAttribute("aria-label","양방향 멤버십 확인");
      link.append(ends[0],join,ends[1],node("small",time(edge.observed_at)));linked.append(link);
    }
    if(data.controllers_truncated)grid.append(node("p","전체 "+data.controller_count+"대 중 "+data.controllers.length+"대를 표시합니다."));
    if(confirmed.length){
      box.append(node("p","상호 확인된 WLC 연결","board-cluster-label"));
      // Dense memberships remain individually readable in the observed-pair list.
      if(confirmed.length<=12){
        const more=node("details");
        more.append(node("summary","연결 "+measure(confirmed.length)+"개 · 관측 시각"),linked);
        box.append(membershipDiagram(confirmed,actions),more);
      } else box.append(linked);
    } else box.append(node("p","현재 범위와 시각에서 확인된 WLC 간 연결이 없습니다.","board-caption"));
    box.append(grid);
    return box;
  }
  function loads(data,actions) {
    const box=panel("WLC별 Active AP 분포"), load=data.load?.ap, rows=load?.rows || [];
    const states={unknown:"미확인",time_unaligned:"시각 불일치",single_source:"단일 출처",crosschecked:"교차 확인",conflicting_observations:"출처 간 상충"};
    box.append(node("p",states[load?.status] || "미관측","board-caption"));
    if(!rows.length)box.append(node("p","이 범위에 연결된 AP 부하 자료가 없습니다."));
    else {
      const total=load.active_total;
      for(const row of rows){
        const line=button("",()=>actions.controller(row.controller),"active-load-"+row.controller);
        line.className="board-load";
        line.append(node("strong",row.controller));
        if(Number.isFinite(row.active) && Number.isFinite(total) && total>0){
          const meter=bar(row.active,total,row.controller+" Active AP 점유 비율");
          if(meter)line.append(meter);
          line.append(node("span",measure(row.active)+"대 · "+measure(Math.round(row.active*100/total))+"%"));
        } else {
          line.append(node("span","활성 "+measure(row.active)));
        }
        line.append(node("small","대기 "+measure(row.standby)));box.append(line);
      }
      box.append(node("small","관측 "+time(load.observed_at)));
    }
    const clients=data.load?.client;
    if(clients?.rows?.length){
      const extra=node("details"), list=node("dl",null,"load-distribution");
      extra.append(node("summary","WLC별 단말 부하"));
      for(const row of clients.rows)definition(list,row.controller,"활성 "+measure(row.active)+" / 대기 "+measure(row.standby));
      extra.append(list);box.append(extra);
    }
    return box;
  }
  function distribution(title,rows,label) {
    const box=panel(title), list=node("ul",null,"ui-bars");
    const valid=(rows || []).filter(r => Number.isSafeInteger(r.count) && r.count>=0);
    const max=Math.max(1,...valid.map(r=>r.count));
    for (const r of valid) {
      const item=node("li"), meter=node("meter"); meter.min=0;meter.max=max;meter.value=r.count;
      meter.setAttribute("aria-label",label(r)+" 관측 수");
      item.append(node("span",label(r)),meter,node("strong",measure(r.count)));list.append(item);
    }
    if (!valid.length) box.append(node("p","저장된 분포 관측이 없습니다."));
    else box.append(list);
    return box;
  }
  const risks={WATCH:"주의 관측",DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",
    UNKNOWN:"미검증",NORMAL:"정책 정상 범위",RESOLVED:"RF 정책 정상화"};
  function riskTable(rows,actions,noc,openAttention) {
    const box=panel(noc?"이상 관측 · 우선 확인":"우선 확인 대상");
    box.querySelector("h3").append(button(noc?"장애 분석":"전체 Radio 확인",noc?()=>actions.navigate("workbench"):openAttention,"priority"));
    if(!rows?.length){box.append(node("p","이 범위에서 우선 확인할 정책 관측이 없습니다."));return box;}
    const list=node("ul",null,"board-priorities");
    for(const r of rows.slice(0,noc?3:4)){
      const item=node("li"), open=button("",()=>actions.radio(r.id),"radio-"+r.id);
      open.append(node("strong",r.ap_name || "Radio"),node("small",[r.controller,r.band,time(r.observed_at)].join(" · ")));
      item.dataset.state=r.risk_status;
      item.append(open,node("span",risks[r.risk_status] || "미확인","board-risk"));
      if(r.incident_id)item.append(button("장애 근거",()=>actions.incident(r.incident_id),"incident-"+r.incident_id));
      list.append(item);
    }
    box.append(list);return box;
  }
  function storage(info) {
    const dl=document.getElementById("desktop-storage");if(!dl) return;
    dl.replaceChildren();const bytes=v=>Number.isFinite(v)?number.format(Math.round(v/1048576))+" MiB":"미측정";
    definition(dl,"진단 이력 저장 위치",info?.path || info?.root || "확인 불가");
    definition(dl,"현재 파일 사용량",bytes(info?.used_bytes));
    definition(dl,"남은 디스크",bytes(info?.free_bytes));
    definition(dl,"예상 Radio 이력 용량",bytes(info?.estimated_bytes));
    definition(dl,"산정 기준",info?.estimate_basis || "현재 범위에 적용할 용량 자료가 없습니다.");
  }
  function radioStates(data,actions,noc) {
    const box=panel(noc?"Radio 상태 분포":"Radio 관측 상태");
    const states=data.rf?.states || {}, total=Object.values(states).reduce((sum,n)=>sum+n,0);
    if(!total){box.append(node("p","선택한 범위에 Radio 관측이 없습니다."));return box;}
    const wrap=node("div",null,"board-state-summary");
    const donut=svgNode("svg",{viewBox:"0 0 128 128",class:"radio-donut",role:"img","aria-label":"전체 Radio "+measure(total)+"개"});
    const circle={cx:64,cy:64,r:48,fill:"none","stroke-width":16};
    donut.append(svgNode("circle",{...circle,class:"donut-track"}));
    let offset=0;
    const list=node("ul",null,"board-states");
    for(const key of ["NORMAL","WATCH","DETECTED","PERSISTENT","RECOVERING","RESOLVED","UNKNOWN","stale_or_unconfirmed"]){
      const count=states[key];
      if(!count)continue;
      const stale=key==="stale_or_unconfirmed";
      const filters=stale?{freshness:key}:{freshness:"observed",risk_status:key};
      const name=stale?"갱신 지연·확인 불가":risks[key];
      const item=node("li"), control=button("",()=>actions.observe("radio",filters),"status-"+key);
      const percent=count/total*100;
      donut.append(svgNode("circle",{...circle,"data-state":key,pathLength:100,transform:"rotate(-90 64 64)",
        "stroke-dasharray":percent+" "+(100-percent),"stroke-dashoffset":-offset}));
      offset+=percent;
      item.dataset.state=key;
      const dot=node("span",null,"board-dot");dot.setAttribute("aria-hidden","true");
      control.append(dot,node("span",name),node("strong",measure(count)+"개"));
      item.append(control);list.append(item);
    }
    const value=svgNode("text",{x:64,y:61,class:"donut-value"}), unit=svgNode("text",{x:64,y:79,class:"donut-unit"});
    value.textContent=measure(total);unit.textContent="Radio";
    donut.append(value,unit);wrap.append(donut,list);box.append(wrap);return box;
  }
  function channelTiles(data,actions,noc) {
    const box=panel(noc?"채널별 사용률":"채널 사용률 분포");
    const rows=data.rf?.channel_utilization || [];
    box.append(node("p","최근 유효 Radio의 평균 · 사용률 65% 이상 강조 · 유효 표본 / 관측 수","board-caption"));
    if(!rows.length){box.append(node("p","선택한 범위에 최근 채널 관측이 없습니다."));return box;}
    for(const band of ["2.4GHz","5GHz","6GHz"]){
      const channels=rows.filter(r=>r.band===band).sort((a,b)=>a.channel-b.channel);
      if(!channels.length)continue;
      box.append(node("h4",band));const grid=node("div",null,"board-heat");
      for(const r of channels){
        const tile=button("",()=>actions.observe("radio",{band,channel:r.channel}),"channel-"+band+"-"+r.channel);
        tile.setAttribute("aria-label",band+" 채널 "+r.channel+" Radio 관측");
        tile.append(node("small","CH "+r.channel),node("strong",measure(r.percent,"%")),node("small",measure(r.samples)+"개 / "+measure(r.observed)+"개"));
        if(Number.isFinite(r.percent)){
          tile.dataset.heat=r.percent>=65?"high":"measured";
        }
        grid.append(tile);
      }
      box.append(grid);
    }
    if(data.rf.channels_truncated)box.append(node("small","관측 수가 많은 채널부터 조회 상한까지 표시합니다."));
    return box;
  }
  function renderView(parent,v,data,actions) {
    parent.replaceChildren();
    const k=data.kpis || {};
    const header = node("div",null,"panel-heading"), right=node("div",null,"panel-tools");
    header.append(node("h3",v==="noc"?"수집 및 무선 관측":v==="rf"?"RF 채널과 대역":"관측 요약"),right);
    if(v==="noc") {
      const b=button(document.fullscreenElement?"전체 화면 종료":"전체 화면", async()=>{
        try {
          if(document.fullscreenElement) await document.exitFullscreen();
          else await document.getElementById("workspace").requestFullscreen();
        } catch {actions.notify("이 창에서는 전체 화면을 사용할 수 없습니다.");}
      },"fullscreen");
      right.append(button(actions.paused()?"화면 갱신 재개":"화면 갱신 일시 중지",actions.togglePause,"pause"),b);
      right.append(button("종합 현황",()=>actions.navigate("overview"),"overview"));
    } else right.append(button("NOC 상황판 열기",()=>actions.navigate("noc"),"noc"));
    parent.append(header);
    const kpis=node("div",null,"kpis ui-kpis");
    const wlcCount=actions.limited?k.wlcs:(Number.isFinite(data.expected_controllers)?measure(data.coherent_controllers)+" / "+measure(data.expected_controllers):null);
    const wlcCaption=actions.limited?"선택 범위의 출처":"동시 관측 / 등록 장비";
    const openCurrent=tab=>{
      if(data.freshness_filter==="stale_or_unconfirmed")actions.notify("선택한 범위에는 최근 관측이 없습니다. 오래된 Radio는 아래 상태 분포에서 확인하세요.");
      else actions.observe(tab,{freshness:"observed"});
    };
    const openAttention=()=>{
      if(data.risk_filter && !["attention","WATCH","DETECTED","PERSISTENT","RECOVERING"].includes(data.risk_filter)){
        actions.notify("선택한 정책 상태에는 주의·위험·회복 관측 중인 Radio가 없습니다.");
      }else actions.observe("radio",{risk_status:data.risk_filter || "attention"});
    };
    const wlcCoverage=actions.limited?null:bar(data.coherent_controllers,data.expected_controllers,"등록 WLC 중 동시 관측 비율");
    const radioCoverage=bar(k.radios,data.total,"전체 Radio 중 최근 관측 비율");
    kpis.append(kpi(actions.limited?"조건 일치 WLC":"WLC 관측",wlcCount,wlcCaption,()=>actions.observe("commands"),"commands",
        wlcCoverage && wlcCoverage.value===wlcCoverage.max?"good":"",wlcCoverage),
      kpi("AP 인벤토리",k.aps,"최근 관측에서 확인된 물리 AP",()=>openCurrent("ap"),"ap"),
      kpi("최근 Radio 관측",k.radios,radioCoverage?"전체 "+measure(data.total)+"개 · 최근 관측 "+measure(Math.round(k.radios*100/data.total))+"%":"현재 수집에 포함된 Radio",()=>openCurrent("radio"),"radio","",radioCoverage),
      kpi("최근 단말 수 합계",k.clients,"전체 WLC 고유 단말 · 상세는 승인 범위",()=>actions.navigate("clients"),"clients","",
        actions.limited?null:bar(data.association_coverage,data.expected_controllers,"등록 WLC 중 단말 집계 출처 확보 비율")),
      kpi("Radio 확인 대상",k.attention,"정책 주의·위험·회복 관측 중",openAttention,"attention",k.attention>0?"warn":""));
    parent.append(kpis);
    if(!data.available) parent.append(node("p","최근 게시를 확인할 수 없습니다. 표시된 이력의 관측 시각을 확인하세요.","notice"));
    const noc=v==="noc", grid=node("div",null,"ui-panels board-panels "+(noc?"board-noc":"board-overview"));
    const trend=panel("RF 품질 추세");
    trend.classList.add("board-trend");
    const selector=node("div",null,"panel-tools"), display=node("div");
    const active=actions.hours(), choices=[[0.25,"15분"],[1,"1시간"],[3,"3시간"]];
    for(const [period,caption] of choices) {
      const b=button(caption,()=>actions.setHours(period),"period-"+period);
      b.setAttribute("aria-pressed",String(active===period));selector.append(b);
    }
    const controls=node("div",null,"board-trend-range");
    controls.append(node("p",actions.trendLabel),selector);
    display.append(node("p","저장 이력 조회 중"));trend.append(controls,display);
    actions.trend(active,display);
    const tiles=channelTiles(data,actions,noc);
    if(v==="rf"){
      grid.append(trend,tiles,distribution("대역별 Radio 분포",data.rf?.bands,r=>r.band || "대역 미확인"),
        distribution("채널별 Radio 분포",data.rf?.channels,r=>(r.band || "대역 미확인")+" · "+(r.channel??"채널 미확인")),riskTable(data.attention,actions,false,openAttention));
    } else {
      const topology=controllers(data,actions,noc), load=loads(data,actions), risk=riskTable(data.attention,actions,noc,openAttention), states=radioStates(data,actions,noc);
      if(noc)grid.append(topology,load,trend,risk,states,tiles);
      else grid.append(topology,trend,risk,states,load,tiles);
    }
    parent.append(grid);
    storage(data.storage);
  }
  function captureEvidence(info, callback) {
    const box=panel(info?.radioSource?"선택한 AP의 CLI 원문":"근거 시점의 CLI 원문");
    const reasons={capture_not_retained:"해당 시점의 원문을 보관하고 있지 않습니다.",identity_unconfirmed:"같은 장비·Radio·수집 시점의 근거를 확인할 수 없습니다.",
      capture_scope_changed:"장비나 계정의 범위가 바뀌어 해당 원문을 열 수 없습니다.", service_capture_not_available:"이 수집 시점의 원문은 서비스에 보관되지 않았습니다.",revision_unavailable:"선택한 근거 버전은 보존 범위를 벗어났습니다."};
    if(info?.available && desktop && typeof window.localCapture?.openEvidence==="function") {
      const message=node("p"); const open=button("이 시점의 원문 열기",()=>{
        if(!window.localCapture.openEvidence(info)) message.textContent=reasons.capture_scope_changed;
      });
      box.append(node("p",(info.command || "")+" · "+time(info.observed_at)),open,message);
    } else box.append(node("p",reasons[info?.reason] || "이 시점에 열람 가능한 원문을 확인하지 못했습니다."));
    callback(box);
  }
  return {desktop,localResponse,detailHref,reportLink,renderView,storage,captureEvidence,time,approvalLabel};
})();
