"use strict";

// SVG history chart, trend loader, and Radio detail sub-panels (Neighbors, Physical AP, Manual Jobs).
window.AwqmDiagnosticCharts = (() => {
  const jobLabels = {
    queued: "접수 완료 · 대기",
    deferred: "보호 정책 대기",
    running: "CLI 조회 중",
    completed: "CLI 조회 완료",
    failed: "조회 실패",
    cancelled: "예약 취소",
    expired: "예약 만료",
    skipped: "조회 불가",
    receipt_unavailable: "결과 확인 불가"
  };

  const jobReasons = {
    dispatch_context_changed: "실행 직전 대상·수집 설정·부하 상태 변경",
    restart_context_lost: "서비스 재시작 후 예약 문맥 만료",
    interrupted_outcome_unknown: "중단된 작업의 결과 미확인",
    approval_changed: "장비 또는 수집 설정 변경",
    collection_paused: "수집 일시정지",
    maintenance_context_changed: "점검 전 예약 종료",
    service_instance_changed: "서비스 인스턴스 변경 · 새로고침 필요",
    manual_detail_disabled: "수동 조사 비활성",
    current_attested_congestion_required: "최근 관측된 지속 혼잡 Radio 필요",
    observation_unavailable: "현재 관측 확인 불가",
    client_attestation_unavailable: "현재 단말 정밀 조회 조건 미충족",
    command_unavailable: "지원하지 않는 조회 명령",
    controller_ap_queue_full: "WLC 대기열 가득 참",
    ap_cooldown: "동일 AP 재조회 대기",
    queue_not_accepted: "예약 접수 불가",
    shared_job_not_cancellable: "공유 예약은 취소할 수 없음",
    receipt_capacity_reached: "접수 이력 상한 도달",
    service_stopping: "서비스 종료 중"
  };

  const quickPeriods = Object.freeze([1, 6, 24]);
  function quickRfHistory(target, hours, now=Math.floor(Date.now()/1000)) {
    if (!/^[a-f0-9]{32}$/.test(target?.id || "") || !quickPeriods.includes(hours) ||
        !Number.isSafeInteger(target.observed_at) || target.observed_at <= 0 || target.observed_at > now) return null;
    const end = target.observed_at + 1;
    const q = new URLSearchParams({id:target.id,start:String(Math.max(0,end-hours*3600)),
      end:String(end),resolution:"raw"});
    if (typeof target.controller === "string" && target.controller) q.set("controller",target.controller);
    return q;
  }

  function sparklineGeometry(report, maximumGap=360) {
    if (report?.resolution !== "raw" || !Number.isSafeInteger(report.start) ||
        !Number.isSafeInteger(report.end) || report.end <= report.start || !Array.isArray(report.rows) ||
        report.rows.length > 2000 || !Number.isFinite(maximumGap) || maximumGap < 0) return null;
    const result = {};
    for (const [key, threshold] of [["utilization",75],["interference",30]]) {
      const segments = [];
      let previous = null, segment = null;
      for (const row of report.rows) {
        const at = row?.observed_at, value = row?.[key];
        if (!Number.isSafeInteger(at) || at < report.start || at >= report.end ||
            !Number.isFinite(value) || value < 0 || value > 100) {
          previous=null;continue;
        }
        const context = typeof row.context_id === "string" && row.context_id || "";
        if (!previous || !context || context !== previous.context ||
            at <= previous.at || at-previous.at > maximumGap) {
          segment=[];segments.push(segment);
        }
        const point={at,value,context};
        segment.push(point);
        previous=point;
      }
      result[key]={threshold,segments};
    }
    return result;
  }

  function historyRangeStats(report,start,end){
    const step={raw:0,"5m":300,"1h":3600}[report?.resolution];
    if(!Number.isInteger(step)||!Array.isArray(report.rows)||report.rows.length>9000||
       ![start,end,report.start,report.end].every(Number.isSafeInteger)||
       start<report.start||end>report.end||end<=start)return null;
    const valid=v=>Number.isFinite(v)&&v>=0&&v<=100;
    const util={samples:0,sum:0,maximum:null},intr={samples:0,sum:0,maximum:null};
    let excludedBoundaryRows=0;
    function collect(m,count,value,max){
      if(!valid(value))return;
      m.samples+=count;m.sum+=count*value;
      if(valid(max))m.maximum=m.maximum===null?max:Math.max(m.maximum,max);
    }
    for(const row of report.rows){
      const at=step?row?.bucket:row?.observed_at;
      if(!Number.isSafeInteger(at)||at>=end||at+step<start||(step&&at+step===start))continue;
      if(step&&(at<start||at+step>end)){excludedBoundaryRows++;continue;}
      const weight=step?row.valid:1;
      if(!Number.isSafeInteger(weight)||weight<=0||weight>1e9)continue;
      collect(util,weight,step?row.utilization_avg:row.utilization,step?row.utilization_max:row.utilization);
      collect(intr,weight,step?row.interference_avg:row.interference,step?null:row.interference);
    }
    const shape=m=>({samples:m.samples,average:m.samples?m.sum/m.samples:null,maximum:m.maximum});
    return {utilization:shape(util),interference:shape(intr),excludedBoundaryRows};
  }

  function createCharts(deps) {
    const {
      el,
      table,
      kst,
      request,
      hostFetch,
      invalidate,
      isExpired,
      getSelected,
      getCandidateLabels,
      getOverviewData,
      getTrendCache,
      setTrendCache,
      detailRoute,
      unified,
      interestKey,
      interestButton,
      openRadio
    } = deps;

    const manualAttempts = new Map();

    function neighborPanel(r) {
      const panel = el("section");
      panel.append(el("h3", "RF Neighbor 관측"), el("p", "논리적 RF 관계 · 물리 위치 또는 실제 간섭 원인 확정 아님"));
      const b = el("button", "저장된 Neighbor 관측 조회"), out = el("div");
      b.addEventListener("click", async () => {
        const wanted = getSelected();
        if (!wanted || isExpired()) return;
        b.disabled = true;
        try {
          const d = await request("/api/neighbors?" + new URLSearchParams({id: r.id}));
          if (getSelected() !== wanted || isExpired()) return;
          out.replaceChildren(el("p", !d.enabled ? "RF Neighbor 수집 비활성" : !d.available ? "현재 유효한 Neighbor 관측 없음 · 수집 조건 충족 시 자동 조회" : "관측 " + kst(d.observed_at) + " · " + d.rows.length + "건" + (d.truncated ? " · 조회 상한 도달" : "")));
          if (d.rows.length) {
            const labels = {same_block: "동일 블록", overlapping_block: "중첩", disjoint: "비중첩", different_band: "다른 대역", unknown: "미확인"};
            const candidateLabels = getCandidateLabels();
            out.append(table(["이웃 AP", "대역", "채널", "폭 MHz", "SNR", "탐지 방식", "OTA 관측 시각", "채널 관계", "원인 후보"], d.rows.map(x => [
              x.ap_name || "미등록 관측 " + x.neighbor_id.slice(0, 8),
              x.band,
              x.channel,
              x.width,
              x.snr,
              x.discovery,
              kst(x.neighbor_at),
              labels[x.relation] || x.relation,
              candidateLabels[x.candidate] || "미확인"
            ])));
          }
        } catch (e) {
          if (!isExpired() && getSelected() === wanted) out.textContent = "현재 Neighbor 조회 불가";
        } finally {
          b.disabled = false;
        }
      });
      panel.append(b, out);
      return panel;
    }

    async function jobPost(action, data) {
      const csrf = document.querySelector("input[name=csrf]").value;
      const r = await hostFetch("/api/manual-jobs/" + action, {
        method: "POST",
        headers: {"Content-Type": "application/x-www-form-urlencoded"},
        body: new URLSearchParams({...data, csrf}),
        cache: "no-store"
      });
      if (r.status === 401) {
        invalidate();
        throw Error("expired");
      }
      if (r.status === 409) {
        const d = await r.json();
        return {rejected: true, error: d.error};
      }
      if (!r.ok) throw Error("unconfirmed");
      return r.json();
    }

    function jobsPanel(r = null) {
      const panel = el("section", null, "manual-jobs-panel"), out = el("div"), message = el("p"),
        refresh = el("button", "내 예약 현황 조회"), reserve = el("button", "Client Table 정밀 조회 예약");
      let epoch = null, busy = false;
      function show(result) {
        return (jobLabels[result.status] || result.status) +
          (result.joined ? " · 기존 작업 연결" : "") +
          (result.queue_position ? " · 상세 대기 순서 " + result.queue_position : "") +
          (result.reason ? " · " + (jobReasons[result.reason] || result.reason) : "");
      }
      async function load() {
        if (busy || isExpired()) return;
        busy = true;
        refresh.disabled = true;
        reserve.disabled = true;
        try {
          const d = await request("/api/manual-jobs");
          if (isExpired() || !panel.isConnected) return;
          epoch = d.epoch;
          out.replaceChildren(el("p", d.enabled ? "내 예약 이력 " + d.total + "건 · CLI 완료는 분석 성공과 별개" : "수동 예약 비활성"));
          if (d.enabled && d.rows.length) {
            out.append(table(["AP", "WLC", "예약 ID", "상태", "접수 시각", "취소"], d.rows.map(x => {
              const b = el("button", "예약 취소");
              b.disabled = !x.can_cancel;
              b.addEventListener("click", async () => {
                b.disabled = true;
                try {
                  const result = await jobPost("cancel", {epoch: d.epoch, receipt_id: x.receipt_id});
                  message.textContent = result.rejected ? (jobReasons[result.error] || result.error) : show(result);
                  await load();
                } catch (e) {
                  if (!isExpired()) message.textContent = "취소 결과 미확인 · 예약 현황 재조회";
                } finally {
                  b.disabled = !x.can_cancel;
                }
              });
              return [x.ap_name, x.controller, x.receipt_id, show(x), kst(x.accepted_at), b];
            })));
          }
          reserve.disabled = !d.enabled || !r;
        } catch (e) {
          if (!isExpired() && panel.isConnected) out.textContent = "예약 현황 확인 불가";
        } finally {
          busy = false;
          refresh.disabled = false;
        }
      }
      reserve.disabled = true;
      reserve.addEventListener("click", async () => {
        if (!r || !epoch || busy || isExpired()) return;
        let attempt = manualAttempts.get(r.id);
        if (attempt && attempt.epoch !== epoch) {
          message.textContent = "서비스가 재시작되었습니다. 이전 예약은 재실행하지 않습니다. 새로고침 후 새 예약을 선택하세요.";
          return;
        }
        if (!attempt) {
          if (manualAttempts.size >= 100) {
            message.textContent = "미확인 요청 상한 · 예약 현황 확인 필요";
            return;
          }
          attempt = {epoch, request_id: crypto.randomUUID()};
          manualAttempts.set(r.id, attempt);
        }
        reserve.disabled = true;
        refresh.disabled = true;
        busy = true;
        try {
          const d = await jobPost("reserve", {...attempt, id: r.id});
          if (isExpired() || !panel.isConnected) return;
          if (d.rejected) {
            message.textContent = jobReasons[d.error] || d.error;
            if (d.error !== "service_instance_changed") manualAttempts.delete(r.id);
          } else {
            message.textContent = show(d) + " · 접수 ID " + d.receipt_id;
            manualAttempts.delete(r.id);
          }
        } catch (e) {
          if (!isExpired()) message.textContent = "접수 여부 미확인 · 같은 버튼 재시도는 동일 요청 ID 사용. 현황을 확인하세요.";
        } finally {
          busy = false;
          refresh.disabled = false;
          if (!isExpired()) {
            reserve.disabled = false;
            await load();
          }
        }
      });
      refresh.addEventListener("click", load);
      panel.append(el("h3", "정밀 조사 예약"), el("p", "최근 관측에서 혼잡이 지속된 AP 대상 · 기존 수집과 동일한 보호 정책 적용 · 재시작 시 재실행하지 않음"));
      if (r) panel.append(reserve);
      panel.append(refresh, message, out);
      // The initial GET only reads receipts, never submits an investigation.
      panel._reload = load;
      queueMicrotask(load);
      return panel;
    }

    function compactRfChart(report, maximumGap) {
      const box = el("div",null,"operator-rf-sparkline");
      const geometry = sparklineGeometry(report,maximumGap);
      const metrics = [["utilization","사용률","util"],["interference","간섭률","interf"]];
      if (!geometry || metrics.every(([key])=>!geometry[key].segments.length)) {
        box.append(el("p","유효한 저장 RF 지표가 없습니다. 미측정은 0이나 정상으로 표시하지 않습니다."));
        return box;
      }
      const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
      svg.setAttribute("viewBox","0 0 168 34");
      svg.setAttribute("role","img");
      svg.setAttribute("aria-label","저장된 사용률·간섭률 관측. 끊긴 수집 구간은 연결하지 않습니다.");
      function shape(tag,attrs) {
        const part=document.createElementNS(ns,tag);
        for (const [key,value] of Object.entries(attrs)) part.setAttribute(key,String(value));
        svg.append(part);
      }
      const y=value=>31-value*.28;
      const display=[];
      for (const [key,label,css] of metrics) {
        const {segments,threshold}=geometry[key];
        const sampleCount=segments.reduce((sum,pts)=>sum+pts.length,0);
        const cls="chart-"+css;
        shape("line",{x1:2,x2:166,y1:y(threshold),y2:y(threshold),class:cls+" sparkline-threshold"});
        let line="", dots="";
        for (const points of segments) {
          points.forEach(({at,value},i)=>{
            const x=(2+164*(at-report.start)/(report.end-report.start)).toFixed(2);
            const xy=x+","+y(value).toFixed(2);
            line+=(i?"L":"M")+xy+" ";
            if (points.length===1) dots+="M"+xy+" h.1 ";
          });
        }
        if(line)shape("path",{d:line,class:cls});
        if(dots)shape("path",{d:dots,class:cls+" sparkline-single"});
        display.push(label+" "+(sampleCount?sampleCount+"건":"미측정")+" / 참고 "+threshold+"%");
      }
      box.append(svg,el("small",display.join(" · ")),
        el("small","조회 범위 "+kst(report.start)+" ~ "+kst(report.end)+" KST (종료 미포함)"+
          (report.truncated?" · 조회 상한에 도달해 일부 자료만 표시":"")));
      return box;
    }

    function operatorMiniTrend(target,{row=false, valid=()=>true, controller, initialHours=0, preserveOverviewFocus=false}={}) {
      if(controller)target={...target,controller};
      const box=el("details",null,"operator-mini-trend");
      const summary=el("summary",row?"미니 추세 보기":"미니 RF 추세"+(target?.band?" · "+target.band:""));
      const content=el("div"), bar=el("div",null,"panel-tools"), output=el("div");
      output.setAttribute("aria-live","polite");
      content.append(bar,output);box.append(summary,content);
      const controls=[];
      let nextTarget=target;
      let hours=quickPeriods.includes(initialHours)?initialHours:1, generation=0, pending=false, retry=false, loaded=null;
      box._updateTarget=value=>{
        nextTarget=value;
        if(!box.open)target=nextTarget;
      };
      const scoped=(active)=>!isExpired()&&box.isConnected&&box.open&&valid()&&active===generation;
      // Overview deliberately disables native scroll anchoring so its live
      // board restoration is authoritative. An independently delayed history
      // result above the viewport can still reflow that board. Preserve only
      // the *current*, visible, focused Overview control (not a stale scroll
      // position from when the request was issued). Leave visible chart
      // changes, other views and unrelated focus/scroll positions alone.
      const replaceOutput=node=>{
        const focused=document.activeElement;
        const content=box.closest("#content");
        const rect=focused?.getBoundingClientRect();
        const hold=preserveOverviewFocus&&document.body.dataset.screen==="overview"&&
          window.scrollY>0&&content&&focused!==document.body&&content.contains(focused)&&
          !box.contains(focused)&&Boolean(output.compareDocumentPosition(focused)&Node.DOCUMENT_POSITION_FOLLOWING)&&
          output.getBoundingClientRect().bottom<=0&&rect&&rect.height>0&&rect.width>0&&
          rect.top>=0&&rect.bottom<=window.innerHeight;
        output.replaceChildren(node);
        if(hold&&focused.isConnected&&document.activeElement===focused&&
            document.body.dataset.screen==="overview"){
          const delta=focused.getBoundingClientRect().top-rect.top;
          if(Math.abs(delta)>1)window.scrollBy({left:0,top:delta,behavior:"instant"});
        }
      };
      async function load() {
        if (!box.open || !valid() || isExpired())return;
        const attempt=++generation;
        for (const [period,b] of controls)b.setAttribute("aria-pressed",String(period===hours));
        if (pending){retry=true;return;}
        const q=quickRfHistory(target,hours);
        if (!q){output.replaceChildren(el("p","유효한 기준 Radio 관측 시각이 없습니다."));return;}
        if (loaded?.query===String(q)){output.replaceChildren(compactRfChart(loaded.report,loaded.gap));return;}
        output.replaceChildren(el("p","저장 RF 지표 조회 중"));
        pending=true;
        try {
          const report=await request("/api/history?"+q);
          if (!scoped(attempt))return;
          if (report.radio_id!==target.id || report.start!==Number(q.get("start")) ||
              report.end!==Number(q.get("end")) || report.resolution!=="raw")throw Error("history scope mismatch");
          const cadence=target.controller_radio_status?.sample_radio_interval;
          const gap=Number.isFinite(cadence)&&cadence>0?Math.min(360,cadence+Math.min(10,cadence/4)):0;
          loaded={query:String(q),report,gap};
          replaceOutput(compactRfChart(report,gap));
        } catch {
          if (scoped(attempt))replaceOutput(el("p","저장 RF 지표를 불러오지 못했습니다. 다시 선택해 주세요."));
        } finally {
          pending=false;
          if(retry){retry=false;if(box.open&&box.isConnected)void load();}
        }
      }
      for(const period of quickPeriods){
        const b=el("button",period+"시간");b.type="button";
        b.setAttribute("aria-pressed",String(period===hours));
        b.onclick=()=>{hours=period;void load();};
        controls.push([period,b]);bar.append(b);
      }
      box.addEventListener("toggle",()=>{
        if(box.open&&box.isConnected)void load();
        else{generation++;retry=false;target=nextTarget;}
      });
      if(initialHours)box.open=true;
      return box;
    }

    function historyChart(report, exportScope=null) {
      const box = el("section", null, "history-chart");
      box.append(el("h3", "채널 사용률·간섭률 추세"));
      const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
      svg.setAttribute("viewBox", "0 0 800 220");
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", "관측 시각별 사용률과 간섭률. 결측 구간은 선을 잇지 않습니다.");
      function shape(tag, attrs, label) {
        const n = document.createElementNS(ns, tag);
        for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
        if (label != null) n.textContent = label;
        svg.append(n);
        return n;
      }
      for (const p of [0, 25, 50, 75, 100]) {
        const y = 190 - p * 1.7;
        shape("line", {x1: 44, x2: 788, y1: y, y2: y, class: "chart-grid"});
        shape("text", {x: 34, y: y + 4, "text-anchor": "end", class: "chart-text"}, p + "%");
      }
      const raw = report.resolution === "raw", tf = raw ? "observed_at" : "bucket";
      const gap = raw ? 360 : report.resolution === "5m" ? 300 : 3600;
      const pngTracks=[];
      for (const [key, cls] of [[raw ? "utilization" : "utilization_avg", "chart-util"], [raw ? "interference" : "interference_avg", "chart-interf"]]) {
        let path = "", dots = "", prev = null, maximum=null;
        for (const row of report.rows) {
          const t = row[tf], value = row[key];
          if (!Number.isFinite(t) || !Number.isFinite(value) || value < 0 || value > 100) {
            prev = null;
            continue;
          }
          maximum=maximum===null?value:Math.max(maximum,value);
          const x = 44 + 744 * (t - report.start) / (report.end - report.start), y = 190 - 1.7 * value;
          const join = prev && t > prev.t && t - prev.t <= gap && prev.context === row.context_id;
          path += (join ? "L" : "M") + x.toFixed(2) + "," + y.toFixed(2) + " ";
          if (!join) dots += "M" + x.toFixed(2) + "," + y.toFixed(2) + " l0.6,0 ";
          prev = {t, context: row.context_id};
        }
        shape("path", {d: path, fill: "none", class: cls, "stroke-width": 1.6, "stroke-linejoin": "round"});
        // Render all isolated observations in a single SVG path.
        shape("path", {d: dots, fill: "none", class: cls, "stroke-width": 3, "stroke-linecap": "round"});
        pngTracks.push({cls,path,dots,maximum});
      }
      shape("text", {x: 44, y: 213, class: "chart-text"}, kst(report.start));
      shape("text", {x: 788, y: 213, "text-anchor": "end", class: "chart-text"}, kst(report.end));
      const legend = el("div", null, "history-legend");
      legend.append(el("span", "● 사용률", "legend-util"), el("span", "● 간섭률", "legend-interf"));
      box.append(svg, legend, el("p", "조회 범위의 실제 저장 관측만 표시합니다. 빈 구간은 미수집·미집계·보존기간 만료 등일 수 있으며 정상 상태로 해석하지 않습니다."));
      if(exportScope&&unified?.operatorPngButton&&report.rows.length<=9000&&
         pngTracks.some(row=>row.maximum!==null)){
        const {radio,active}=exportScope;
        box.append(unified.operatorPngButton("추세 PNG 저장",{
          kind:"trend",width:1100,height:410,active:()=>box.isConnected&&!isExpired()&&active(),
          paint:ctx=>{
            const first=unified.operatorAbsoluteKst(report.start),last=unified.operatorAbsoluteKst(report.end);
            if(!first||!last||report.end<=report.start)return false;
            const label=val=>unified.operatorPngLabel(val);
            const area=radio.location||radio.area_name||radio.location_label;
            ctx.fillStyle="#111827";ctx.font="bold 24px sans-serif";
            ctx.fillText("AWQM · 채널 사용률·간섭률 추세",24,32,1050);
            ctx.font="16px sans-serif";
            ctx.fillText("AP "+label(radio.ap_name)+" · WLC "+label(radio.controller)+" · "+label(radio.band)+
              (area?" · 구역 "+label(area):""),24,60,1050);
            ctx.fillText(first+" ~ "+last+" (종료 제외) · "+label(report.resolution),24,87,1050);
            ctx.save();ctx.translate(22,96);ctx.scale(1.33,1.18);
            ctx.font="13px sans-serif";
            for(const p of [0,25,50,75,100]){
              const y=190-p*1.7;
              ctx.strokeStyle="#d1d5db";ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(44,y);ctx.lineTo(788,y);ctx.stroke();
              ctx.fillStyle="#374151";ctx.fillText(p+"%",5,y+4,38);
            }
            const channels=[["#0f766e","사용률"],["#b45309","간섭률"]];
            pngTracks.forEach((track,index)=>{
              const [color,metric]=channels[index];
              ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=1.6;ctx.lineJoin="round";
              ctx.stroke(new Path2D(track.path));ctx.lineCap="round";ctx.lineWidth=3.5;
              ctx.stroke(new Path2D(track.dots));ctx.lineCap="butt";
              const value=track.maximum===null?"미측정":Math.round(track.maximum*100)/100+"%";
              ctx.fillText(metric+" 최고 "+value,44+index*250,215);
            });
            ctx.restore();
            ctx.fillStyle="#374151";ctx.font="14px sans-serif";
            ctx.fillText("실제 저장 관측만 표시 · 빈 구간은 미측정 · 장애 시간 아님"+
              (report.truncated?" · 조회 상한 도달: 일부만 표시":""),24,382,1050);
            return true;
          }
        }));
      }
      if(typeof unified?.operatorAbsoluteKst==="function"&&Number.isSafeInteger(report.start)&&
         Number.isSafeInteger(report.end)&&report.start>0&&
         report.end>report.start&&report.end<253402268400&&report.rows.length<=9000){
        const options=el("details"),result=el("p",null,"operator-range-stats obs-note");
        result.setAttribute("role","status");
        const first=el("input"),last=el("input");
        const stamp=t=>unified.operatorAbsoluteKst(t).slice(0,19).replace(" ","T");
        const bounds=[[first,"시작 시각 (KST)",report.start],[last,"종료 시각 (KST, 제외)",report.end]];
        options.append(el("summary","시각을 입력해 구간 분석"));
        for(const [input,label,at] of bounds){
          input.type="datetime-local";input.step="1";input.min=stamp(report.start);input.max=stamp(report.end);input.value=stamp(at);
          input.setAttribute("aria-label",label);
          const wrap=el("label",label+" ");wrap.append(input);options.append(wrap);
        }
        const check=el("button","이 구간의 평균·최대"),reset=el("button","구간 선택 해제");
        check.type=reset.type="button";options.append(check,reset);
        const prompt="차트의 가로 구간을 드래그하거나 시작·종료 시각을 입력하세요.";
        result.textContent=prompt;box.append(options,result);
        const shade=shape("rect",{x:44,y:20,width:0,height:170,fill:"#60a5fa","fill-opacity":0.20,
          "pointer-events":"none","aria-hidden":"true"});
        svg.prepend(shade);
        const x=at=>44+744*(at-report.start)/(report.end-report.start);
        const at=ax=>Math.round(report.start+(report.end-report.start)*(ax-44)/744);
        const active=()=>box.isConnected&&!isExpired()&&(!exportScope||exportScope.active());
        function mark(a,b){shade.setAttribute("x",Math.min(a,b));shade.setAttribute("width",Math.abs(b-a));}
        const number=n=>n===null?"미측정":Math.round(n*100)/100+"%";
        let saved=null;
        function show(start,end){
          if(!active())return;
          const stats=historyRangeStats(report,start,end);
          if(!stats){result.textContent="조회 안에서 종료 시각이 시작 시각보다 늦어야 합니다.";return;}
          saved=[x(start),x(end)];mark(...saved);result.dataset.rangeActive="true";
          first.value=stamp(start);last.value=stamp(end);
          const explain=(name,m)=>name+" 평균 "+number(m.average)+(raw||name==="사용률"?" / 최대 "+number(m.maximum):
            " (최대 원본 미제공)")+" · 유효 "+m.samples+"개";
          result.textContent=unified.operatorAbsoluteKst(start)+" ~ "+unified.operatorAbsoluteKst(end)+
            " (종료 제외) · "+explain("사용률",stats.utilization)+" · "+explain("간섭률",stats.interference)+
            (raw?"":" · 선택 범위에 완전히 포함된 집계만 사용"+(stats.excludedBoundaryRows?" (경계 "+stats.excludedBoundaryRows+"행 제외)":""))+
            (report.truncated?" · 조회 상한으로 일부 자료만 반영":"");
        }
        check.onclick=()=>show(Date.parse(first.value+"+09:00")/1000,Date.parse(last.value+"+09:00")/1000);
        reset.onclick=()=>{if(active()){
          saved=null;mark(44,44);delete result.dataset.rangeActive;first.value=stamp(report.start);last.value=stamp(report.end);result.textContent=prompt;
        }};
        let drag=null;
        const coords=e=>{
          const m=svg.getScreenCTM();
          if(!m)return null;
          const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(m.inverse());
          return Number.isFinite(p.x)&&Number.isFinite(p.y)?p:null;
        };
        const clamp=v=>Math.min(788,Math.max(44,v));
        const restore=()=>{if(saved)mark(...saved);else mark(44,44);};
        svg.addEventListener("pointerdown",e=>{
          if(!active()||e.button!==0||e.pointerType!=="mouse"||e.target.closest(".operator-history-event-track"))return;
          const p=coords(e);
          if(!p||p.x<44||p.x>788||p.y<20||p.y>190)return;
          drag={id:e.pointerId,start:p.x,screen:e.clientX};svg.setPointerCapture(e.pointerId);e.preventDefault();
        });
        svg.addEventListener("pointermove",e=>{
          if(drag?.id!==e.pointerId||!active()||Math.abs(e.clientX-drag.screen)<4)return;
          const p=coords(e);if(p)mark(drag.start,clamp(p.x));
        });
        svg.addEventListener("pointerup",e=>{
          if(drag?.id!==e.pointerId)return;
          const d=drag;drag=null;
          const p=coords(e);
          if(!active()||!p||Math.abs(e.clientX-d.screen)<4){restore();return;}
          const a=at(d.start),b=at(clamp(p.x));
          if(a===b){restore();return;}
          show(Math.min(a,b),Math.max(a,b));
        });
        svg.addEventListener("pointercancel",e=>{if(drag?.id===e.pointerId){drag=null;restore();}});
        svg.addEventListener("lostpointercapture",e=>{if(drag?.id===e.pointerId){drag=null;restore();}});
      }
      box.setEventMarkers=(events,onSelect)=>{
        svg.querySelector(".operator-history-event-track")?.remove();
        box.querySelector(".operator-history-event-inspect")?.remove();
        svg.setAttribute("role",events.length?"group":"img");
        svg.setAttribute("viewBox",events.length?"0 -24 800 244":"0 0 800 220");
        if(!events.length)return;
        const rail=shape("g",{class:"operator-history-event-track","aria-label":"관측 이벤트 시각"});
        const baseline=shape("line",{x1:44,x2:788,y1:-4,y2:-4,class:"chart-grid"});
        rail.append(baseline);
        const inspect=el("section",null,"operator-history-event-inspect");
        const selected=el("p","점을 누르면 관측 시각과 출처를 볼 수 있습니다.","operator-history-event-detail obs-note");
        selected.setAttribute("role","status");
        const choose=el("select");
        choose.setAttribute("aria-label","이벤트 시각 선택");
        const empty=el("option","이벤트 시각 선택");empty.value="";
        choose.append(empty);
        const points=new Map();
        for(const {at,label} of events){
          if(!points.has(at))points.set(at,[]);
          points.get(at).push(label);
        }
        const selectors=[];
        for(const [at,labels] of points){
          const time=kst(at)+" KST";
          const title=time+" · "+labels.join(" / ");
          const value=String(at);
          const x=(44+744*(at-report.start)/(report.end-report.start)).toFixed(2);
          const point=shape("circle",{cx:x,cy:-4,r:6,role:"button",tabindex:0,
            "aria-label":title,"aria-pressed":"false",class:"operator-history-event-point"});
          rail.append(point);
          const option=el("option",title);option.value=value;choose.append(option);
          const activate=()=>{
            choose.value=value;
            selected.textContent=title+" · 수집 근거이며 서비스 장애·원인 확정이 아닙니다.";
            selectors.forEach(p=>p.setAttribute("aria-pressed",String(p===point)));
            if(typeof onSelect==="function")onSelect(at,labels.join(" / "));
          };
          point.onclick=activate;
          point.onkeydown=e=>{
            if(e.key==="Enter"||e.key===" "){e.preventDefault();activate();}
          };
          selectors.push(point);
          option._activate=activate;
        }
        choose.onchange=()=>choose.selectedOptions[0]?._activate?.();
        inspect.append(choose,selected);
        svg.after(inspect);
      };
      return box;
    }

    function physicalApPanel(r, expectedGroup = null, controller = "") {
      const panel = el("section", null, "physical-ap-panel"), out = el("div"), button = el("button", "동일 물리 AP Radio 조회");
      panel.append(el("h3", "동일 물리 AP의 Radio"), el("p", "저장된 식별 관계 기준 · 이름/IP로 합치지 않음 · AP Up/Down 및 전체 Radio 수 확정 아님"), button, out);
      let serial = 0;
      async function load(page) {
        const wanted = getSelected(), attempt = ++serial;
        if (!wanted || wanted.id !== r.id || isExpired()) return;
        button.disabled = true;
        out.replaceChildren(el("p", "조회 중"));
        try {
          const params = new URLSearchParams({id: r.id, page: String(page)});
          if (controller) params.set("controller", controller);
          const value = await request("/api/ap-radios?" + params);
          if (isExpired() || getSelected() !== wanted || attempt !== serial) return;
          out.replaceChildren();
          if (!value.identity_available || !interestKey("aps", value.group_id) || (expectedGroup !== null && value.group_id !== expectedGroup)) {
            out.append(el("p", "물리 AP 식별 관계 미확인 · 다른 Radio와 통합하지 않습니다."));
            return;
          }
          out.append(el("p", value.total + "개 저장 Radio · 조회 시점 기준" + (value.available ? "" : " · 현재 수집 확인 불가")));
          if (expectedGroup === null) out.append(interestButton("aps", {id: value.group_id, anchor: r.id, ap_name: r.ap_name, controller: r.controller}));
          if (value.rows.length) {
            out.append(table(["AP 관측 이름", "WLC", "대역", "채널", "관측 시각 KST", "관측 상태", "품질 검증", "품질 점수", "Radio 상세"], value.rows.map(row => {
              let control;
              if (row.id === r.id) control = el("span", "선택한 Radio");
              else if (detailRoute) {
                control = el("a", "Radio 상세");
                control.href = "/#radio/" + row.id;
              } else {
                control = el("button", "Radio 상세");
                control.addEventListener("click", () => openRadio(row.id));
              }
              const obsLabel = unified?.radioObservationText ? unified.radioObservationText(row) : (row.freshness === "observed" ? "최근 관측" : "오래됨 / 확인 불가");
              const attLabel = unified?.radioAttestationText ? unified.radioAttestationText(row) : (row.quality === "local_operator_attested" ? "현장 검증 평가" : "현장 미검증");
              return [
                row.ap_name,
                row.controller,
                row.band,
                row.channel,
                kst(row.observed_at),
                obsLabel,
                attLabel,
                row.quality_score ?? "미검증",
                control
              ];
            })));
          }
          const pages = Math.max(1, Math.ceil(value.total / value.size));
          if (pages > 1 || page > 1) {
            const controls = el("div", null, "pager"), prev = el("button", "이전"), next = el("button", "다음");
            prev.disabled = page <= 1;
            next.disabled = page >= pages;
            prev.onclick = () => load(page - 1);
            next.onclick = () => load(page + 1);
            controls.append(prev, el("span", page + " / " + pages), next);
            out.append(controls);
          }
        } catch (e) {
          if (!isExpired() && getSelected() === wanted && attempt === serial) out.replaceChildren(el("p", "동일 AP 관측을 조회할 수 없습니다."));
        } finally {
          if (attempt === serial) button.disabled = false;
        }
      }
      button.addEventListener("click", () => load(1));
      return panel;
    }

    async function drawTrend(target, hours, out) {
      // Keep the trend on the same published sample as the overview. The raw
      // end is exclusive. A later poll can already be staged in the writer.
      const minute = Math.ceil(Date.now() / 60000) * 60;
      const last = Number.isSafeInteger(target.observed_at) ? Math.min(minute, target.observed_at) : minute;
      const end = last + 1;
      const q = new URLSearchParams({id: target.id, resolution: "raw", start: String(end - hours * 3600), end: String(end)});
      const overview = getOverviewData();
      // Never mix samples from a WLC outside the selected dashboard cluster.
      // The selected Radio's current source WLC is always a group member.
      if (overview.service_ap_monitoring?.selected_group && target.controller)
        q.set("controller", target.controller);
      // The overview heartbeat can advance without another Radio sample.
      // Reuse the identical time window/scope until the radio or minute changes.
      const key = String(q) + "@" + (target.observed_at ?? overview.published_at) + "/" + minute;
      let cache = getTrendCache();
      if (cache?.key !== key) {
        const pending = request("/api/history?" + q);
        cache = {key, pending};
        setTrendCache(cache);
      }
      try {
        const report = await cache.pending;
        if (!out.isConnected || isExpired() || getTrendCache() !== cache || out.awqmTrendCache === cache) return;
        if (report.rows?.length) out.replaceChildren(historyChart(report,{
          radio:target,active:()=>out.isConnected&&getTrendCache()===cache&&report.radio_id===target.id,
        }));
        else out.replaceChildren(el("p", "이 기간에 저장된 RF 지표가 없습니다."));
        out.awqmTrendCache = cache;
      } catch {
        if (getTrendCache() !== cache) return;
        setTrendCache(null);
        if (out.isConnected && !isExpired()) out.replaceChildren(el("p", "저장 이력 조회 실패 · 새로 고침으로 다시 확인하세요."));
      }
    }

    return {
      neighborPanel,
      jobsPanel,
      historyChart,
      operatorMiniTrend,
      physicalApPanel,
      drawTrend,
      manualAttempts,
      jobPost
    };
  }

  return {
    jobLabels,
    jobReasons,
    createCharts,
    sparklineGeometry,
    historyRangeStats,
    quickRfHistory
  };
})();
