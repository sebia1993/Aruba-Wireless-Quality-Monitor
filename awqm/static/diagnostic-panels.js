"use strict";

// Cluster, Association, CL02, Selected Detail History, Operations, Capacity, and Maintenance panels.
window.AwqmDiagnosticPanels = (() => {
  function createPanels(deps) {
    const {
      el,
      table,
      kst,
      request,
      hostFetch,
      invalidate,
      isExpired,
      queueReportDownload,
      copyTextButton,
      radioBoundaryLabel,
      portBoundaryLabel,
      jobLabels,
      jobReasons,
      parseReasons,
      warningLabels
    } = deps;

    function clusterPanel(d) {
      const c = el("section");
      c.append(el("h3", "WLC 클러스터 관측"));
      if (!d) {
        c.append(el("p", "클러스터 관측 자료 미확인"));
        return c;
      }
      c.append(el("p", "대표 조회 " + d.representative + " · 멤버십 수집 " + d.membership_sources + " / " + d.expected + " · 현장 검증 전 · 장비 Down/Hang 판단 아님"));
      const labels = {
        connected_observed: "연결 교차 관측",
        self_only: "자체 관측",
        time_unaligned: "시각 불일치 · 교차 확인 보류",
        peer_disagreement: "Peer 상태 상충",
        peer_issue_observed: "Peer 이상 관측",
        self_issue_observed: "자체 이상 관측",
        peer_only: "Peer 관측만 있음",
        unknown: "미확인"
      };
      const m = Object.fromEntries(["ap", "client"].map(k => [k, new Map(d.load[k].rows.map(r => [r.controller, r]))]));
      c.append(el("p", "자체 관측과 30초 이내 Peer 관측만 교차 비교합니다. 시각 차이가 큰 개별 Peer 관측은 아래 링크에 유지됩니다."));
      c.append(table(["WLC", "CPU %", "멤버십", "동시 Peer / 전체", "Role", "Active AP", "Standby AP", "Active Client", "Standby Client"], d.nodes.map(r => [
        r.controller,
        r.cpu,
        labels[r.state] || r.state,
        (r.aligned_peer_observations ?? "미확인") + " / " + r.peer_observations,
        r.role,
        m.ap.get(r.controller)?.active,
        m.ap.get(r.controller)?.standby,
        m.client.get(r.controller)?.active,
        m.client.get(r.controller)?.standby
      ])));
      c.append(el("h3", "AP Standby / UAC DB 관측"), el("p", "현재 AP와 일치하는 양성 관측 수입니다. 미관측은 장애·Standby 미구성으로 확정하지 않습니다."), table(["WLC", "Standby 관측/일치", "UAC AP DB 관측/일치", "Standby 시각", "UAC DB 시각"], d.nodes.map(r => {
        const a = r.ap_anchors?.standby, u = r.ap_anchors?.uac_database;
        const count = x => x?.status === "observed" ? x.total + " / " + x.matched : "미확인";
        return [r.controller, count(a), count(u), kst(a?.observed_at), kst(u?.observed_at)];
      })));
      c.append(el("h3", "WLC 자원 관측"), el("p", "메모리 보고 사용률과 Datapath CPU별 1초·4초 값은 서로 다른 지표입니다. 장비 장애나 RF 원인으로 확정하지 않습니다."));
      const resourceLabels = {
        disabled: "비활성",
        unavailable: "미확인",
        withheld: "보호/검증 대기",
        stale: "오래된 관측",
        attestation_unavailable: "검증 만료/불일치",
        cpu_inventory_mismatch: "CPU 목록 불일치",
        parse_error: "출력 형식 불일치",
        permission_denied: "권한 없음",
        unsupported: "명령 미지원",
        transport_error: "통신 오류",
        observed: "최근 관측"
      };
      c.append(table(["WLC", "메모리 보고 사용률 %", "Free (Kb)", "메모리 관측 시각", "Datapath CPU 수", "1초 최대 %", "4초 최대 %", "Datapath 관측 시각", "수집 상태"], d.nodes.map(r => {
        const mem = r.resources?.memory, p = r.resources?.datapath;
        return [
          r.controller,
          mem?.data?.reported_used_percent,
          mem?.data?.free_kb,
          kst(mem?.observed_at),
          p?.data?.cpu_count,
          p?.data?.max_1s_percent,
          p?.data?.max_4s_percent,
          kst(p?.observed_at),
          "Mem " + (resourceLabels[mem?.status] || "미확인") + " / DP " + (resourceLabels[p?.status] || "미확인")
        ];
      })));
      const cores = d.nodes.flatMap(r => (r.resources?.datapath?.data?.rows || []).map(x => [r.controller, x.id, x.type, x.percent_1s, x.percent_4s]));
      if (cores.length) {
        const detail = el("details");
        detail.append(el("summary", "Datapath CPU별 상세 (64초 값 제외)"), table(["WLC", "CPU ID", "유형", "1초 %", "4초 %"], cores));
        c.append(detail);
      }
      const transition = d.transition_review;
      if (transition) {
        c.append(el("h3", "CL02 AAC 변경 및 RF 관측"), el("p", "동일 물리 Radio의 이전·이후 관측 비교입니다. AAC 변경으로 Epoch가 다르면 원인 판정은 보류합니다. Failover 발생·서비스 영향·Counter 연속성을 확정하지 않습니다."));
        if (transition.status === "transition_observation" || transition.status === "comparison_observation") {
          c.append(el("p", `이전 ${kst(transition.prior_start)} ~ ${kst(transition.prior_end)} / 이후 ${kst(transition.current_start)} ~ ${kst(transition.current_end)}`));
          if (transition.status === "transition_observation") c.append(table(["이전 WLC", "이후 WLC", "물리 AP", "Radio"], transition.rows.map(r => [r.from, r.to, r.ap_count, r.radio_count])));
          else c.append(el("p", "비교 기록 확보 · 해당 신규 위험 AAC 변경 집단 미관측. 전체 정상 또는 원인 배제 아님."));
          const coverage = transition.comparison_coverage;
          if (coverage?.scope === "accepted_radio_records_only") {
            c.append(el("p", "비교 범위: 두 구간의 유효 수집 기록만 집계합니다. 전체 AP/Radio 인벤토리 또는 수집 성공률이 아니며 한쪽에만 있는 기록은 Down/신규 접속을 뜻하지 않습니다. 구성 불일치·모호한 품질은 비교 대상에서 제외합니다."),
              table(["이전 기록", "이후 기록", "이전에만 기록", "이후에만 기록", "구성·시각 불일치", "품질 모호", "비교 가능"], [[
                coverage.prior_accepted_radio_count, coverage.current_accepted_radio_count,
                coverage.prior_only_radio_count, coverage.current_only_radio_count,
                coverage.incompatible_radio_count, coverage.ambiguous_radio_count,
                coverage.comparable_radio_count
              ]]));
          }
          const outcomes = transition.comparison_outcomes;
          if (outcomes?.aac_changed && outcomes?.aac_unchanged) {
            c.append(el("p", "비교 가능한 Radio의 관측 상태 조합입니다. AAC 변경/유지별 이전·이후 명시적 정상/위험 관측만 분리 집계하며 장애 발생·정상화·서비스 복구를 확정하지 않습니다."),
              table(["AAC 관측", "정상 → 정상", "정상 → 위험", "위험 → 정상", "위험 → 위험"], [["변경", outcomes.aac_changed], ["유지", outcomes.aac_unchanged]].map(([label, r]) => [label, r.normal_to_normal, r.normal_to_risk, r.risk_to_normal, r.risk_to_risk])));
          }
          if (Array.isArray(transition.directional_outcomes) && transition.directional_outcomes.length) {
            c.append(el("p", "WLC 방향별 비교 가능 Radio. 같은 WLC는 AAC 유지 관측이며 지속 연결을 증명하지 않습니다. 표에 없는 방향은 비교 가능한 관측 미확보이며 전체 이동 건수 또는 정상화 판정이 아닙니다."),
              table(["이전 WLC", "이후 WLC", "비교 Radio", "정상 → 정상", "정상 → 위험", "위험 → 정상", "위험 → 위험"], transition.directional_outcomes.map(r => [
                r.from, r.to, r.radio_count, r.normal_to_normal, r.normal_to_risk, r.risk_to_normal, r.risk_to_risk
              ])));
          }
          if (Array.isArray(transition.gauge_comparisons) && transition.gauge_comparisons.length) {
            const range = r => r && Number.isFinite(r.min) && Number.isFinite(r.max) ? (r.min === r.max ? String(r.min) : r.min + " ~ " + r.max) : "미확인";
            const comparisons = transition.gauge_comparisons;
            c.append(el("p", "동일 변경 Radio 집단의 단계별 측정 범위 (최소~최대). 전체 AP 평균 또는 Counter 증가량이 아니며 원인·서비스 영향을 확정하지 않습니다."),
              table(["이전 WLC", "이후 WLC", "Radio", "관측 단계", "사용률 %", "간섭률 %", "Noise dBm"], comparisons.flatMap(r => [
                [r.from, r.to, r.radio_count, "이전", range(r.prior?.utilization), range(r.prior?.interference), range(r.prior?.noise)],
                [r.from, r.to, r.radio_count, "이후", range(r.current?.utilization), range(r.current?.interference), range(r.current?.noise)]
              ])));
          }
          if (Array.isArray(transition.comparison_context) && transition.comparison_context.length) {
            c.append(el("p", "별도 비교 관측: 이전 정책 정상이고 물리 Radio·채널·모드가 일치한 대상만 집계합니다. 0은 해당 조건의 관측 건수이며 전체 장비 정상·원인 배제 또는 전체 모집단 비율을 뜻하지 않습니다."),
              table(["이전 WLC", "이후 WLC", "이동 후 정상 관측", "이전 WLC 잔류 정상 / 위험", "이후 WLC 잔류 정상 / 위험"], transition.comparison_context.map(r => [
                r.from, r.to, r.moved_normal_radio_count,
                r.source_unchanged_normal_radio_count + " / " + r.source_unchanged_risk_radio_count,
                r.destination_unchanged_normal_radio_count + " / " + r.destination_unchanged_risk_radio_count
              ])));
          }
          if (Array.isArray(transition.prior_risk_context) && transition.prior_risk_context.length) {
            c.append(el("p", "이전부터 위험이 관측된 동일 방향 이동 Radio (별도 반대 근거). 이후 정상 관측은 RF 장애 정상화 또는 서비스 복구 판정이 아닙니다. 0은 해당 조건의 관측 건수이며 전체 모집단이 아닙니다."),
              table(["이전 WLC", "이후 WLC", "이전 위험 → 이후 위험", "이전 위험 → 이후 정상"], transition.prior_risk_context.map(r => [
                r.from, r.to, r.moved_prior_risk_current_risk_radio_count, r.moved_prior_risk_current_normal_radio_count
              ])));
          }
          const membership = transition.membership_context;
          if (membership?.status === "observed") {
            c.append(el("p", `별도 C03 멤버십 참고 관측 (현장 미검증): 이전 ${kst(membership.prior_start)} ~ ${kst(membership.prior_end)} / 이후 ${kst(membership.current_start)} ~ ${kst(membership.current_end)}. 자체·방향별 Peer 상태 ${membership.directional_observations}개 중 변경 ${membership.changed_observations}개, 이전 / 이후 자체·Peer 불일치 ${membership.prior_peer_self_disagreements} / ${membership.current_peer_self_disagreements}개, 새 불일치 ${membership.new_peer_self_disagreements}개, 이후 불일치 미관측 ${membership.ceased_peer_self_disagreements}개, 지속 불일치 ${membership.persistent_peer_self_disagreements}개. 불일치가 사라져도 복구를 뜻하지 않으며 변경이 없어도 Failover 배제 불가.`));
          } else if (membership) {
            c.append(el("p", "C03 멤버십 비교 제한: " + (membership.reason === "membership_observation_changed" ? "같은 구간의 관측 변경" : "전체 WLC의 정합한 별도 관측 필요")));
          }
        } else {
          const tlabels = {
            complete_cluster_required: "전체 클러스터 관측 필요",
            matching_attestation_required: "동일 수집 기준·연결 필요",
            time_unaligned: "시각 불일치",
            radio_observation_unusable: "Radio 관측 상충 또는 한도 초과",
            window_replay_or_overlap: "이전·중첩 관측 또는 시계 역행 · 새 관측 구간 필요",
            new_window_required: "새 비교 관측 필요",
            no_matched_change_observed: "해당 변경 미관측",
            stale_or_paused: "관측 만료/정지"
          };
          c.append(el("p", tlabels[transition.reason] || "미확인"));
        }
      }
      const reviews = d.nodes.filter(r => r.load_review);
      if (reviews.length) {
        const reasons = {
          current_connection_required: "현재 연결 확인 필요",
          matching_attestation_required: "동일 수집 기준·연결 근거 필요",
          resource_evidence_required: "유효 자원 근거 필요",
          resource_observation_conflict: "자원 관측값 상충 · 새 관측 쌍 대기",
          radio_observation_unusable: "Radio 관측 상충·재사용 또는 비교 한도 초과 · 새 관측 대기",
          time_unaligned: "시각 불일치",
          cpu_screen_not_met: "CPU 검토 기준 미충족",
          distinct_persistent_aps_required: "서로 다른 지속 위험 AP 2대 이상 필요",
          stale_or_paused: "관측 만료/정지"
        };
        c.append(el("h3", "CL01 컨트롤러 부하 검토 후보"), el("p", "동일 30초 구간의 CPU 70% 이상, 같은 연결의 Datapath 관측 및 서로 다른 AP 2대 이상의 지속 RF 위험이 함께 관측된 경우입니다. 낮은 신뢰도 검토 후보입니다. 같은 시각에 다른 AP에서 관측한 정상 Radio는 제한적인 반대 근거이며 AP 전체 정상 또는 WLC 원인 배제를 뜻하지 않습니다. 미관측은 반대 근거 부재 확정이 아닙니다. 동일 수집 기준·연결에서 최초 기록된 RF 위험보다 5~15분 이전의 CPU/Datapath 관측 쌍이 있으면 표시합니다. 이전 자원 쌍과 동일 30초 범위의 관측에서 현재 위험 Radio 전체의 물리 구성·Epoch가 일치하면 이전 RF 위험 및 정책 정상 관측 개수를 함께 표시합니다. 미확인은 정상으로 처리하지 않습니다. 동일 후보의 각 Radio가 명시적으로 RESOLVED 된 마지막 시점 이후 5분 이내의 동일 문맥 자원·Radio 비교는 별도로 표시합니다. 비교는 5분 연속 정상이나 서비스 복구 증명이 아닙니다. Datapath 장애 임계치·인과관계·서비스 영향은 미확인입니다."), table(["WLC", "검토 상태", "CPU %", "CPU 시각", "DP 1초 / 4초 최대 %", "DP 시각", "위험 AP / Radio", "Radio 시각", "다른 AP / 정상 관측 Radio", "이전 자원 관측 (CPU / DP 1초·4초 %)", "동일 Radio 이전 RF 비교"], reviews.map(r => {
          const v = r.load_review;
          return [
            r.controller,
            v.status === "review_candidate" ? "CL01 · 낮음 · 미확정" : v.status === "recovery_observation" ? "복구 후 관측 · 원인 미확정" : reasons[v.reason] || "미확인",
            v.cpu_percent,
            kst(v.cpu_at),
            v.status === "review_candidate" ? v.datapath_max_1s_percent + " / " + v.datapath_max_4s_percent : null,
            kst(v.datapath_at),
            v.status === "review_candidate" ? v.ap_count + " / " + v.radio_count : null,
            kst(v.radio_at),
            v.counter_evidence?.status === "observed" ? v.counter_evidence.other_ap_count + " / " + v.counter_evidence.normal_radio_count : v.status === "review_candidate" ? "미관측" : null,
            v.baseline_observation ? `${v.baseline_observation.cpu_percent} / ${v.baseline_observation.datapath_max_1s_percent}·${v.baseline_observation.datapath_max_4s_percent} · CPU ${kst(v.baseline_observation.cpu_at)} · DP ${kst(v.baseline_observation.datapath_at)} · 최초 RF 위험 ${kst(v.baseline_observation.risk_first_at)}` : v.status === "review_candidate" ? "이전 비교 제한" : null,
            v.rf_baseline_observation ? `${kst(v.rf_baseline_observation.radio_at)} · 동일 Radio ${v.rf_baseline_observation.radio_count} · 이전 위험 ${v.rf_baseline_observation.prior_positive_risk_radio_count} / 정책 정상 ${v.rf_baseline_observation.prior_policy_normal_radio_count} · 현재 위험 ${v.rf_baseline_observation.current_positive_risk_radio_count}` : v.status === "review_candidate" ? "동일 Radio 이전 RF 비교 제한" : null
          ];
        })));
        const common = reviews.filter(r => r.load_review.status === "review_candidate" && r.load_review.common_incident_review);
        if (common.length) {
          c.append(el("h3", "공통 Incident 쌍 검토"), el("p", "CL01 자원 관측과 양방향 직접 RF 관계·채널 중첩·동시 관측이 모두 정합한 기존 Incident 쌍만 표시합니다. 낮은 신뢰도 참고이며 상위 Incident 생성·병합·서비스 영향 확정은 하지 않습니다."));
          for (const r of common) {
            const v = r.load_review.common_incident_review;
            if (v.status === "review_pairs") {
              c.append(el("p", r.controller + " · 검토 쌍 " + v.pairs.length + "개"), table(
                ["기존 Incident 1", "기존 Incident 2", "RF 후보", "중첩 MHz", "공통 관측 구간"],
                v.pairs.map(p => [...p.incident_ids, p.rf_candidate, p.overlap_mhz, kst(p.window_start) + " ~ " + kst(p.window_end)])));
              const preview = v.capture_preview;
              if (preview?.status === "checked") {
                c.append(el("p", `상위 Incident 저장 사전검토 (${kst(preview.evaluated_at)}) · 신규 근거 충족 ${preview.eligible_new_groups} / 기존 집단 일치 ${preview.existing_groups} / 보류 ${preview.withheld_groups} (검토 집단 ${preview.group_count}개). 해당 시각의 읽기 전용 검사이며 실제 생성·보존 승인 또는 현재 상태 확정이 아닙니다.`));
              }
              const g = v.group_review;
              if (g) {
                c.append(el("p", "상위 Incident 검토 집단 " + g.groups.length + "개 · 연결 근거 불완전 또는 공통 시간 불일치로 보류된 집단 " + g.withheld_components + "개. 모든 구성원 간 직접 근거 필요; 연쇄 연결만으로 그룹화하지 않습니다."));
                if (g.groups.length) c.append(table(["검토 대상 기존 Incident", "직접 검증 쌍", "공통 관측 구간"],
                  g.groups.map(p => [p.incident_ids.join(" / "), p.pair_count, kst(p.window_start) + " ~ " + kst(p.window_end)])));
              }
            } else {
              c.append(el("p", r.controller + " · " + (v.reason === "pair_capacity_exceeded" ? "검토 한도 초과" : v.reason === "stale_or_paused" ? "관측 만료/정지" : "공통 근거 부족 · 그룹 미판정")));
            }
          }
        }
        const recovery = reviews.filter(r => r.load_review.status === "recovery_observation");
        if (recovery.length) c.append(el("h3", "CL01 동일 Radio 복구 후 비교"), table(
          ["WLC", "RF 위험 관측", "첫 RF RESOLVED 관측", "마지막 RF RESOLVED 관측", "복구 후 Radio 관측", "동일 AP / Radio", "위험 CPU / DP 1초·4초 %", "복구 후 CPU / DP 1초·4초 %", "복구 후 자원 시각"],
          recovery.map(r => {
            const v = r.load_review, b = v.risk_observation;
            return [
              r.controller,
              kst(b.radio_at),
              kst(v.first_resolved_at),
              kst(v.resolved_at),
              kst(v.radio_at),
              v.ap_count + " / " + v.radio_count,
              b.cpu_percent + " / " + b.datapath_max_1s_percent + "·" + b.datapath_max_4s_percent,
              v.cpu_percent + " / " + v.datapath_max_1s_percent + "·" + v.datapath_max_4s_percent,
              "CPU " + kst(v.cpu_at) + " · DP " + kst(v.datapath_at)
            ];
          })));
      }
      for (const [key, title] of [["ap", "AP"], ["client", "Client"]]) {
        const l = d.load[key], status = {unknown: "미확인", time_unaligned: "Load·멤버십 시각 불일치", single_source: "단일 출처", crosschecked: "교차 확인", conflicting_observations: "관측값 상충"}[l.status] || l.status;
        c.append(el("p", title + " 전체 Active " + (l.active_total ?? "미확인") + " / Standby " + (l.standby_total ?? "미확인") + " · " + status + " · " + (l.source || "—") + " · Load " + kst(l.observed_at) + " · 멤버십 " + kst(l.membership_at)));
      }
      if (d.links.length) c.append(table(["관측 WLC", "대상 WLC", "연결 상태", "연결 유형", "시각"], d.links.map(r => [r.from, r.to, r.state, r.link, kst(r.observed_at)])));
      return c;
    }

    function associationPanel(query = "", filters = {}) {
      const panel = el("section"), out = el("div"), input = el("input"), button = el("button", "접속 이력 조회"), pager = el("div", null, "pager");
      const network = el("input"), start = el("input"), end = el("input");
      network.maxLength = 32;
      network.autocomplete = "off";
      network.setAttribute("aria-label", "정확한 SSID");
      start.type = end.type = "datetime-local";
      const field = (name, control) => {
        const label = el("label", name);
        label.append(control);
        return label;
      };
      let p = 1, serial = 0;
      input.placeholder = "단말 MAC 또는 보호 ID (전체 조회는 공란)";
      input.maxLength = 32;
      input.autocomplete = "off";
      input.spellcheck = false;
      input.setAttribute("aria-label", "단말 MAC 또는 보호된 단말 ID");
      async function load() {
        const attempt = ++serial;
        pager.replaceChildren();
        out.replaceChildren(el("p", "조회 중"));
        button.disabled = true;
        try {
          const instant = control => control.value ? String(Date.parse(control.value + "+09:00") / 1000) : "";
          const csrf = document.querySelector("input[name=csrf]").value;
          const response = await hostFetch("/api/association-history/search", {
            method: "POST",
            headers: {"Content-Type": "application/x-www-form-urlencoded"},
            cache: "no-store",
            body: new URLSearchParams({
              csrf, id: input.value.trim(), page: String(p), q: query, ssid: network.value,
              controller: filters.controller || "", band: filters.band || "", start: instant(start), end: instant(end)
            })
          });
          if (response.status === 401) {
            invalidate();
            return;
          }
          if (!response.ok) throw Error(response.status === 400 ? "invalid" : "unavailable");
          const d = await response.json();
          if (isExpired() || !panel.isConnected || serial !== attempt) return;
          out.replaceChildren(el("p", d.enabled ? "최근 관측 시각 기준 " + d.total + "건 · 최근 30일의 접속 관측" : "접속 이력 수집이 비활성 상태입니다."));
          const uacLabels = {
            positive_table_observation: "사용자 테이블에서 관측",
            unknown: "관측 자료 없음",
            conflict: "역할 관측 충돌",
            not_applicable_or_unverified: "터널 모드 미확인 또는 비대상"
          };
          if (d.timeline) {
            const labels = {observed:"접속 AP 관측",ap_changed:"접속 AP 변경",gap:"관측 공백 후",unverified:"AP 연결 미검증"};
            out.replaceChildren(el("p",d.total ? "저장된 단말 접속 이력 "+d.total+"건 (시간순)" : "선택한 범위에 저장된 단말 접속 이력이 없습니다."));
            if(d.rows.length)out.append(table(["첫 관측","최근 관측","접속 AP","관측 결과"],
              d.rows.map(row=>[kst(row.first_at),kst(row.last_at),row.ap_name,labels[row.ap_observation]])));
          } else if (d.rows.length) {
            out.append(table(
              ["보호 ID", "AP", "대역", "AAC", "A-UAC 관측", "S-UAC 관측", "UAC 판정 상태", "관측 유형", "첫 관측", "최근 관측"],
              d.rows.map(r => [
                r.id, r.ap_name, r.band, r.aac, r.auac, r.suac, uacLabels[r.uac_status] || "판정 상태 미확인",
                ({
                  first_observation: "첫 관측",
                  after_observation_gap: "관측 공백 후",
                  attachment_changed: "접속 위치 변경 관측",
                  anchor_context_changed: "앵커 컨텍스트 변경",
                  user_anchor_observation_changed: "UAC 관측 변경",
                  metadata_changed: "메타데이터 변경",
                  physical_mapping_unverified: "물리 AP·Radio 연결 미검증"
                })[r.event] || r.event,
                kst(r.first_at), kst(r.last_at)
              ])));
          }
          const prev = el("button", "이전"), next = el("button", "다음");
          prev.disabled = p <= 1;
          next.disabled = p * d.size >= d.total;
          prev.addEventListener("click", () => { p--; load(); });
          next.addEventListener("click", () => { p++; load(); });
          pager.replaceChildren(prev, el("span", p + " / " + Math.max(1, Math.ceil(d.total / d.size)) + " · " + d.total + "건"), next);
        } catch (e) {
          if (!isExpired() && panel.isConnected && attempt === serial) {
            out.textContent = e.message === "invalid" ? "최근 30일 이내의 시각 범위, 단말 MAC, 보호 ID 또는 SSID를 확인하세요." : "관리자 권한 필요 또는 이력 조회 불가";
          }
        } finally {
          if (attempt === serial) button.disabled = false;
        }
      }
      button.addEventListener("click", () => { p = 1; load(); });
      panel.setAttribute("aria-label", "보호된 단말 접속 이력");
      panel.append(el("h3", "보호된 단말 접속 이력"), el("p", "단말 MAC을 입력하면 승인된 로컬 이력에서 AP 이동을 시간순으로 조회합니다. 시각을 비우면 최근 30일을 조회합니다."),
        field("단말 MAC 또는 보호된 단말 ID", input), field("정확한 SSID", network), field("시작 시각 KST", start), field("종료 시각 KST", end), button, out, pager);
      return panel;
    }

    // Explicit, historical-only aggregate CL02 read. No live scoring or SSH.
    function cl02HistoryPanel() {
      const panel = el("section", null, "history-panel"), form = el("form", null, "pager"),
        period = el("select"), offset = el("input"), submit = el("button", "CL02 이력 조회"),
        status = el("p"), out = el("div"), prev = el("button", "CL02 이전"), next = el("button", "CL02 다음");
      panel.id = "cl02-history";
      status.setAttribute("role", "status");
      period.setAttribute("aria-label", "CL02 조회 기간");
      for (const [days, label] of [[1, "24시간"], [7, "7일"], [30, "30일"]]) {
        const o = el("option", label);
        o.value = String(days);
        period.append(o);
      }
      offset.type = "number";
      offset.min = "0";
      offset.max = "365";
      offset.step = "1";
      offset.value = "0";
      offset.required = true;
      offset.setAttribute("aria-label", "CL02 종료 기준 며칠 전");
      submit.type = "submit";
      prev.type = next.type = "button";
      prev.disabled = next.disabled = true;
      let query = null, current = 0, following = null, loading = false;
      const coverageFields = [["prior_accepted_radio_count", "이전 수락"], ["current_accepted_radio_count", "이후 수락"],
        ["prior_only_radio_count", "이전만"], ["current_only_radio_count", "이후만"],
        ["incompatible_radio_count", "비호환"], ["ambiguous_radio_count", "모호"], ["comparable_radio_count", "비교 가능"]];
      const outcomeFields = [["normal_to_normal", "정상→정상"], ["normal_to_risk", "정상→위험"],
        ["risk_to_normal", "위험→정상"], ["risk_to_risk", "위험→위험"]];
      const validCount = v => Number.isSafeInteger(v) && v >= 0 && v <= 1000000;
      function reset() {
        query = null;
        current = 0;
        following = null;
        prev.disabled = next.disabled = true;
        out.replaceChildren();
        status.textContent = "";
      }
      function rowCells(r, scope, floor) {
        const times = [r.prior_start, r.prior_end, r.current_start, r.current_end, r.captured_at];
        if (r.code !== "CL02" || !["transition_observation", "comparison_observation"].includes(r.status) ||
          r.scope !== "historical_observation_only" || r.verified !== false ||
          r.cause_assessment !== "withheld_epoch_change" || r.service_impact !== "unverified" ||
          times.some(t => !Number.isSafeInteger(t) || t < 0 || t > 253402300799) ||
          !(times[0] <= times[1] && times[1] < times[2] && times[2] <= times[3] && times[3] <= times[4]) ||
          r.current_end < Math.max(scope.start, floor) || r.current_end >= scope.end ||
          r.comparison_coverage?.scope !== "accepted_radio_records_only") throw Error("invalid CL02 receipt");
        const c = r.comparison_coverage;
        if (coverageFields.some(([k]) => !validCount(c[k]))) throw Error("invalid CL02 coverage");
        const shared = c.incompatible_radio_count + c.ambiguous_radio_count + c.comparable_radio_count;
        if (c.prior_accepted_radio_count !== shared + c.prior_only_radio_count ||
          c.current_accepted_radio_count !== shared + c.current_only_radio_count) throw Error("invalid CL02 partition");
        const groups = ["aac_changed", "aac_unchanged"].map(k => r.comparison_outcomes?.[k]);
        if (groups.some(g => !g || outcomeFields.some(([k]) => !validCount(g[k]))) ||
          groups.reduce((sum, g) => sum + outcomeFields.reduce((n, [k]) => n + g[k], 0), 0) !== c.comparable_radio_count)
          throw Error("invalid CL02 outcomes");
        const details = el("div");
        coverageFields.forEach(([k, label]) => details.append(el("div", label + ": " + c[k])));
        const outcomes = groups.map(g => {
          const cell = el("div");
          outcomeFields.forEach(([k, label]) => cell.append(el("div", label + ": " + g[k])));
          return cell;
        });
        return [
          kst(r.captured_at),
          kst(r.prior_start) + " ~ " + kst(r.prior_end),
          kst(r.current_start) + " ~ " + kst(r.current_end),
          details,
          ...outcomes,
          "과거 정책 관측 · 원인/서비스 영향 미검증"
        ];
      }
      async function load(p) {
        if (loading || isExpired() || !query || !panel.isConnected) return;
        const scope = query;
        loading = true;
        current = 0;
        following = null;
        out.replaceChildren();
        status.textContent = "CL02 이력 조회 중";
        for (const x of [period, offset, submit, prev, next]) x.disabled = true;
        try {
          const d = await request("/api/admin/cl02-history?" + new URLSearchParams({...scope, page: p, size: 20}));
          if (isExpired() || !panel.isConnected || query !== scope) return;
          if (typeof d.available !== "boolean" || d.scope !== "historical_observation_only" ||
            d.time_basis !== "current_end" || d.snapshot !== false || d.page !== p || d.size !== 20 ||
            d.disclosure_days !== 365 || !Number.isSafeInteger(d.disclosure_floor) || d.disclosure_floor < 0 ||
            d.disclosure_limited !== (scope.start < d.disclosure_floor) || !Array.isArray(d.rows) || d.rows.length > 20 ||
            !(d.next_page === null || (d.next_page === p + 1 && d.rows.length === 20)) ||
            (!d.available && (d.rows.length || d.next_page !== null))) throw Error("invalid CL02 page");
          const rows = d.rows.map(r => rowCells(r, scope, d.disclosure_floor));
          status.textContent = "이후 관측 종료 시각 KST: " + kst(scope.start) + " ~ " + kst(scope.end) +
            " (종료 미포함) · 서버 기준 최근 365일 · 조회 허용 하한: " + kst(d.disclosure_floor) +
            " · 페이지 간 스냅샷 아님 (신규 기록으로 이동 가능) · " + p + " 페이지" +
            (d.disclosure_limited ? " · 요청 기간이 조회 제한됨" : "");
          if (!d.available) {
            out.append(el("p", "CL02 저장소 미확인 · 이력 없음으로 판단할 수 없습니다."));
            return;
          }
          if (rows.length) out.append(table(["기록 시각 KST", "이전 관측 구간", "이후 관측 구간", "수락 Radio 비교 범위", "AAC 변경", "AAC 유지", "검증 상태"], rows));
          else out.append(el("p", "허용된 조회 범위에 표시 가능한 기록 없음 · 수집 누락 또는 장애 여부는 판단할 수 없습니다."));
          const exports = el("div", null, "pager");
          for (const fmt of ["csv", "html"]) {
            const a = el("a", "CL02 " + fmt.toUpperCase() + " 페이지 다운로드");
            a.href = "/api/admin/cl02-history." + fmt + "?" + new URLSearchParams({...scope, page: p, size: 20});
            a.download = "awqm-cl02-history-page." + fmt;
            queueReportDownload(a);
            exports.append(a);
          }
          out.append(el("p", "다운로드는 같은 조회 조건과 페이지를 서버에서 다시 읽습니다. 신규 기록에 따라 화면과 다를 수 있으며 전체 이력 내보내기가 아닙니다."), exports);
          current = p;
          following = d.next_page;
        } catch (e) {
          if (!isExpired() && panel.isConnected && query === scope) {
            out.replaceChildren();
            status.textContent = "CL02 이력 조회 실패 · 관리자 권한 또는 저장 상태 확인 필요";
          }
        } finally {
          loading = false;
          if (!isExpired() && panel.isConnected && query === scope) {
            for (const x of [period, offset, submit]) x.disabled = false;
            prev.disabled = current <= 1;
            next.disabled = following === null;
          }
        }
      }
      for (const x of [period, offset]) x.addEventListener("change", reset);
      offset.addEventListener("input", reset);
      form.addEventListener("submit", event => {
        event.preventDefault();
        if (loading || isExpired()) return;
        reset();
        const days = Number(period.value), ago = Number(offset.value);
        if (!offset.value || ![1, 7, 30].includes(days) || !Number.isSafeInteger(ago) || ago < 0 || ago > 365) {
          status.textContent = "조회 기간과 종료 기준을 확인하세요.";
          return;
        }
        const end = Math.floor(Date.now() / 60000) * 60 - ago * 86400;
        query = {start: end - days * 86400, end};
        load(1);
      });
      prev.addEventListener("click", () => { if (current > 1) load(current - 1); });
      next.addEventListener("click", () => { if (following !== null) load(following); });
      const offsetLabel = el("label", "종료 기준 (며칠 전, 0=최근 완료 분) ");
      offsetLabel.append(offset);
      const periodLabel = el("label", "조회 기간 ");
      periodLabel.append(period);
      form.append(periodLabel, offsetLabel, submit);
      const pager = el("div", null, "pager");
      pager.append(prev, next);
      panel.append(el("h3", "CL02 클러스터 전환 비교 이력"),
        el("p", "관리자 전용 · 수락된 Radio 집계의 과거 비교 근거입니다. 실제 서비스 장애/정상화, 현재 상태, 원인 확정 또는 전체 수집 완전성을 보장하지 않습니다. 조회 허용 기간은 보존 보장을 뜻하지 않습니다."),
        form, status, out, pager);
      return panel;
    }

    function selectedHistoryPanel() {
      const panel = el("section", null, "history-panel"), form = el("form", null, "pager"),
        out = el("div"), status = el("p"), controller = el("input"), command = el("select"),
        period = el("select"), submit = el("button", "정밀 이력 조회"), next = el("button", "다음 이력");
      panel.id = "selected-history";
      status.setAttribute("role", "status");
      controller.required = true;
      controller.maxLength = 128;
      controller.autocomplete = "off";
      controller.placeholder = "등록된 WLC ID";
      controller.setAttribute("aria-label", "이력 WLC ID");
      command.setAttribute("aria-label", "정밀 이력 수집 항목");
      const labels = {D03: "Radio 상세 통계", D04: "주변 채널 RF", D07: "AP 유선 포트", D08: "ARM 변경 이력"};
      const counts = {
        D03: [["requested_radio", "요청 Radio"], ["observed_field_count", "관측 필드"], ["ignored_row_count", "제외 행"]],
        D04: [["retained_channel_rows", "저장 채널 행"], ["reported_channel_rows", "보고 채널 행"]],
        D07: [["retained_port_rows", "저장 포트 행"]],
        D08: [["retained_event_rows", "저장 이벤트 행"], ["reported_event_rows", "보고 이벤트 행"], ["retained_interfaces", "저장 인터페이스"]]
      };
      const radioFields = [
        ["reported_counters", "radio_resets", "Radio reset"],
        ["reported_counters", "tx_timeouts", "TX timeout"],
        ["reported_counters", "rx_crc_errors", "RX CRC error"],
        ["reported_busy_windows", "channel_busy_1s_percent", "채널 Busy 1초 %"],
        ["reported_busy_windows", "channel_busy_4s_percent", "채널 Busy 4초 %"],
        ["reported_busy_windows", "channel_busy_64s_percent", "채널 Busy 64초 %"]
      ];
      function radioDetail(row) {
        const detail = row.radio_detail;
        if (!detail) throw Error("missing Radio history detail");
        const cell = el("div");
        for (const [group, key, label] of radioFields) {
          if (!detail[group] || !Object.hasOwn(detail[group], key)) throw Error("invalid Radio history detail");
          const value = detail[group][key];
          if (value !== null && (group === "reported_counters" ?
            typeof value !== "string" || !/^[0-9]{1,20}$/.test(value) :
            typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 100))
            throw Error("invalid Radio history value");
          cell.append(el("div", label + ": " + (value === null ? "미확인" : String(value))));
        }
        cell.append(el("p", radioBoundaryLabel(row.counter_boundary_hint)));
        return cell;
      }
      function rfDetail(row) {
        const rows = row.rf_detail;
        if (!Array.isArray(rows) || !rows.length || rows.length > 64 || rows.length !== row.summary?.retained_channel_rows)
          throw Error("invalid RF history rows");
        const cell = el("details");
        cell.append(el("summary", "채널 보고값 " + rows.length + "행"));
        const show = v => v === null ? "미확인" : String(v);
        const counters = [["retry_raw", "Retry"], ["phy_error_raw", "PHY error"], ["mac_error_raw", "MAC error"]];
        const utilFields = [["channel_utilization", "채널"], ["rx", "RX"], ["tx", "TX"], ["extension_channel_utilization", "확장 채널"], ["quality", "Quality"]];
        function reportedIndex(value, count) {
          if (value === null) return "미확인";
          const uint = v => typeof v === "string" && /^[0-9]{1,20}$/.test(v) && BigInt(v) <= 18446744073709551615n;
          if (!value || !Array.isArray(value.components) || value.components.length !== count ||
            !value.components.every(uint) || !uint(value.reported_total) ||
            value.total_consistent !== (value.components.reduce((sum, v) => sum + BigInt(v), 0n) === BigInt(value.reported_total)))
            throw Error("invalid RF history index");
          return value.components.join("/") + " (" + value.reported_total + ")" + (value.total_consistent ? " · 합계 일치" : " · 합계 불일치");
        }
        for (const r of rows) {
          if (!Number.isInteger(r.channel) || r.channel < 1 || r.channel > 233 ||
            ![null, "2.4GHz", "5GHz", "6GHz"].includes(r.reported_band) ||
            (r.noise_raw !== null && (typeof r.noise_raw !== "string" || !/^-?[0-9]{1,3}\*?$/.test(r.noise_raw))) ||
            r.split_scan_reported !== (r.noise_raw === null ? null : r.noise_raw.endsWith("*")))
            throw Error("invalid RF history channel");
          const values = [];
          for (const [key, label] of counters) {
            const v = r[key];
            if (v !== null && (typeof v !== "string" || !/^[0-9]{1,20}$/.test(v))) throw Error("invalid RF history counter");
            values.push(label + ": " + show(v));
          }
          let utilText = "미확인";
          if (r.utilization !== null) {
            utilText = utilFields.map(([key, label]) => {
              const v = r.utilization?.[key];
              if (!Number.isInteger(v) || v < 0 || v > 100) throw Error("invalid RF history utilization");
              return label + " " + v;
            }).join(" / ");
          }
          cell.append(el("p", "채널 " + r.channel + " · 대역 " + show(r.reported_band)),
            el("div", values.join(" · ")), el("div", "Noise 원문: " + show(r.noise_raw)),
            el("div", "Util/Quality 보고값: " + utilText),
            el("div", "Coverage 보고값: " + reportedIndex(r.coverage_index, 2)),
            el("div", "Interference 보고값: " + reportedIndex(r.interference_index, 4)));
        }
        return cell;
      }
      function portDetail(row) {
        const rows = row.port_detail;
        if (!Array.isArray(rows) || !rows.length || rows.length > 32 || rows.length !== row.summary?.retained_port_rows)
          throw Error("invalid port history rows");
        const cell = el("details"), seen = new Set();
        cell.append(el("summary", "포트 보고값 " + rows.length + "행"));
        const show = v => v === null ? "미확인" : String(v);
        const counters = [["tx_packets", "TX packets"], ["tx_bytes", "TX bytes"], ["rx_packets", "RX packets"], ["rx_bytes", "RX bytes"]];
        for (const r of rows) {
          if (!Number.isInteger(r.port) || r.port < 0 || r.port > 999 || seen.has(r.port) ||
            !["enabled", "disabled"].includes(r.admin) || !["up", "down"].includes(r.oper) ||
            (r.speed_mbps !== null && (!Number.isInteger(r.speed_mbps) || r.speed_mbps < 1 || r.speed_mbps > 100000)) ||
            ![null, "full", "half"].includes(r.duplex)) throw Error("invalid port history field");
          seen.add(r.port);
          const values = counters.map(([key, label]) => {
            const v = r[key];
            if (v !== null && (typeof v !== "string" || !/^[0-9]{1,20}$/.test(v))) throw Error("invalid port history counter");
            return label + ": " + show(v);
          });
          cell.append(el("p", "포트 " + r.port + " · Admin " + r.admin + " / Oper " + r.oper),
            el("div", "속도: " + (r.speed_mbps === null ? "미확인" : r.speed_mbps + " Mbps") + " · Duplex: " + show(r.duplex)),
            el("div", values.join(" · ")), el("div", portBoundaryLabel(r.counter_boundary_hint)));
        }
        return cell;
      }
      function armDetail(row) {
        const rows = row.arm_detail;
        if (!Array.isArray(rows) || !rows.length || rows.length > 3 || rows.length !== row.summary?.retained_interfaces)
          throw Error("invalid ARM history rows");
        const cell = el("details"), seen = new Set();
        let remaining = 64, reported = 0;
        const show = v => v === null ? "미확인" : String(v);
        const reasons = new Set(["I", "R", "N", "Q", "E", "INV", "G", "M", "P+", "P-", "40INT", "NO40INT", "OFF",
          "OFF(R)", "OFF(MA)", "ON", "D", "AIRMATCH", "I*", "C", "NC", "Random", "RMC", "RCP", "OFF(C)"]);
        cell.append(el("summary", "ARM 보고값 " + row.summary.retained_event_rows + "행"));
        const layouts = new Set();
        for (const r of rows) {
          if (!["wifi0", "wifi1", "wifi2"].includes(r.interface) || seen.has(r.interface) ||
            ![null, "2.4GHz", "5GHz", "6GHz"].includes(r.phy_type) || typeof r.table_present !== "boolean" ||
            (!r.table_present && (r.phy_type === null || r.reported_event_rows !== 0)) ||
            !Number.isInteger(r.reported_event_rows) || r.reported_event_rows < 0 || r.reported_event_rows > 4096 ||
            !Array.isArray(r.events) || r.events.length !== Math.min(r.reported_event_rows, remaining))
            throw Error("invalid ARM history interface");
          seen.add(r.interface);
          layouts.add(r.phy_type === null);
          remaining -= r.events.length;
          reported += r.reported_event_rows;
          cell.append(el("p", r.interface + " · PHY " + show(r.phy_type)),
            el("div", r.table_present ? "저장 " + r.events.length + " / 보고 " + r.reported_event_rows + "행" : "이벤트 표 미보고 · 변경 없음으로 판단 불가"));
          for (const e of r.events) {
            const channel = v => v === null || (typeof v === "string" && /^[0-9]{1,3}[+\-ES]?$/.test(v) && parseInt(v, 10) <= 233);
            const power = v => v === null || (typeof v === "string" && /^-?[0-9]{1,3}(?:\.[0-9]{1,3})?$/.test(v));
            if (!reasons.has(e.reason_code) || !Number.isSafeInteger(e.reported_age_seconds) ||
              e.reported_age_seconds < 0 || e.reported_age_seconds > 8639999999 ||
              !channel(e.old_channel) || !channel(e.new_channel) || !power(e.old_power) || !power(e.new_power))
              throw Error("invalid ARM history event");
            cell.append(el("div", "Reason: " + e.reason_code + " · 채널: " + show(e.old_channel) + " → " + show(e.new_channel) +
              " · Power 원문: " + show(e.old_power) + " → " + show(e.new_power) + " · 보고된 상대 경과: " + e.reported_age_seconds + "초"));
          }
        }
        if (layouts.size !== 1 || 64 - remaining !== row.summary.retained_event_rows ||
          reported !== row.summary.reported_event_rows || reported > 4096) throw Error("invalid ARM history counts");
        return cell;
      }
      for (const [id, label] of Object.entries(labels)) {
        const o = el("option", id + " · " + label);
        o.value = id;
        command.append(o);
      }
      period.setAttribute("aria-label", "정밀 이력 조회 기간");
      for (const [seconds, label] of [[3600, "최근 1시간"], [86400, "최근 24시간"], [604800, "최근 7일"], [2592000, "최근 30일"]]) {
        const o = el("option", label);
        o.value = String(seconds);
        period.append(o);
      }
      period.value = "86400";
      submit.type = "submit";
      next.type = "button";
      next.disabled = true;
      let query = null, cursor = null, loading = false;
      function reset() {
        query = null;
        cursor = null;
        next.disabled = true;
        out.replaceChildren();
        status.textContent = "";
      }
      for (const input of [controller, command, period]) input.addEventListener(input === controller ? "input" : "change", reset);
      async function load(after) {
        if (loading || isExpired() || !query || !panel.isConnected) return;
        loading = true;
        cursor = null;
        out.replaceChildren();
        status.textContent = "이력 조회 중";
        for (const input of [controller, command, period, submit, next]) input.disabled = true;
        const scope = query;
        try {
          const params = new URLSearchParams(scope);
          if (after) {
            params.set("after_time", String(after.received_at));
            params.set("after_id", after.receipt_id);
          }
          const d = await request("/api/admin/selected-history?" + params);
          if (isExpired() || !panel.isConnected || query !== scope) return;
          if (d.enabled === false) {
            status.textContent = "정밀 이력 보존 비활성 · 이력 없음으로 판단할 수 없습니다.";
            return;
          }
          if (d.enabled !== true || d.controller !== scope.controller || d.command_id !== scope.command ||
            d.time_basis !== "receipt_time" || d.snapshot !== false || !Array.isArray(d.rows) || d.rows.length > 20 ||
            !Number.isSafeInteger(d.disclosure_days) || d.disclosure_days < 1 || d.disclosure_days > 30 ||
            !Number.isSafeInteger(d.disclosure_floor) || d.disclosure_floor < 0 ||
            d.disclosure_limited !== (Number(scope.start) < d.disclosure_floor) ||
            d.rows.some(r => !Number.isSafeInteger(r.received_at) || r.received_at < Math.max(Number(scope.start), d.disclosure_floor) || r.received_at >= Number(scope.end)))
            throw Error("invalid history response");
          status.textContent = "수신 시각 기준 KST: " + kst(Number(scope.start)) + " ~ " + kst(Number(scope.end)) +
            " (종료 미포함) · 페이지 간 스냅샷 아님 · 조회 허용 하한: " + kst(d.disclosure_floor) +
            " (서버 기준 최근 " + d.disclosure_days + "일)" + (d.disclosure_limited ? " · 일부 또는 전체 요청 기간이 조회 제한됨" : "");
          if (!d.rows.length) {
            out.append(el("p", d.disclosure_limited ? "허용된 조회 범위에 표시 가능한 기록 없음 · 제한된 기간의 보존 여부는 판단할 수 없습니다." : "조회 범위에 저장 기록 없음 · 수집 누락 또는 장애 여부는 판단할 수 없습니다."));
            return;
          }
          const fields = counts[scope.command];
          const radio = scope.command === "D03", rf = scope.command === "D04", port = scope.command === "D07", arm = scope.command === "D08";
          out.append(table(["수신 시각 KST", "임시 AP 토큰", ...fields.map(x => x[1]),
            ...(radio ? ["보고된 Radio 값 (미검증)"] : rf ? ["주변 채널 보고값 (미검증)"] : port ? ["유선 포트 보고값 (미검증)"] : arm ? ["ARM 변경 보고값 (미검증)"] : []), "측정·검증 상태"],
            d.rows.map(r => [kst(r.received_at), r.ap_token, ...fields.map(x => r.summary?.[x[0]] ?? "미확인"),
              ...(radio ? [radioDetail(r)] : rf ? [rfDetail(r)] : port ? [portDetail(r)] : arm ? [armDetail(r)] : []), "미검증 · 측정 시각/Counter Epoch/완전성 미확인"])));
          if (radio) out.append(el("p", "Radio 카운터는 수신된 누적값이며 구간 변화량이나 단말 Airtime이 아닙니다. Busy 1/4/64초는 별도 보고 구간이며 측정 시각은 미확인입니다."));
          if (rf) out.append(el("p", "채널·대역은 CLI 보고값이며 실제 물리 Radio, Noise 단위, Util 측정 구간 및 완전성은 미확인입니다. Retry/Error 원시값은 비율이나 구간 변화량이 아니며 단말 Airtime 또는 원인을 확정하지 않습니다."));
          if (port) out.append(el("p", "Admin/Oper 및 속도는 과거 CLI 보고값입니다. 실제 업링크, AP Down, 장애 원인이나 현재 상태를 판단하지 않습니다. 카운터는 보고된 누적값이며 구간 변화량·전송률이 아닙니다."));
          if (arm) out.append(el("p", "Reason, 채널, Power 및 상대 경과는 CLI 보고값입니다. 실제 이벤트 시각·물리 Radio·단위·완전성은 미확인입니다. 이벤트 표 미보고 또는 0행은 변경 없음의 증거가 아니며 장애 원인을 확정하지 않습니다."));
          if (d.next_cursor && Number.isSafeInteger(d.next_cursor.received_at) &&
            /^[0-9a-f]{32}$/.test(d.next_cursor.receipt_id)) cursor = d.next_cursor;
        } catch (e) {
          if (!isExpired() && panel.isConnected && query === scope) {
            out.replaceChildren();
            status.textContent = "관리자 권한 또는 WLC 범위·저장 상태 확인 필요 · 이력 조회 실패";
          }
        } finally {
          loading = false;
          if (!isExpired() && panel.isConnected) {
            for (const input of [controller, command, period, submit]) input.disabled = false;
            next.disabled = !cursor;
          }
        }
      }
      form.addEventListener("submit", event => {
        event.preventDefault();
        if (loading || isExpired()) return;
        reset();
        const id = controller.value.trim(), seconds = Number(period.value);
        if (!id || !Object.hasOwn(labels, command.value) || ![3600, 86400, 604800, 2592000].includes(seconds)) {
          status.textContent = "등록된 WLC ID와 조회 조건을 확인하세요.";
          return;
        }
        const end = Math.floor(Date.now() / 1000) + 1;
        query = {controller: id, command: command.value, start: String(end - seconds), end: String(end), limit: "20"};
        load(null);
      });
      next.addEventListener("click", () => { if (cursor) load(cursor); });
      form.append(controller, command, period, submit);
      panel.append(el("h3", "정밀 수집 이력"),
        el("p", "관리자 전용 · DB 수락 기록의 메타데이터와 D03/D04/D07/D08의 제한된 보고값을 조회합니다. AP 토큰은 서비스 실행 중에만 유효하며 실측값·상태·원인·완전성을 보장하지 않습니다."),
        form, status, out, next);
      return panel;
    }

    function operationsPanel() {
      const panel = el("section"), out = el("div"), msg = el("p"), confirm = el("div"), refresh = el("button", "수집 보호·점검 상태 조회");
      let state = null, loading = false;
      const phase = {enabled: "수집 허용", paused: "일시정지 적용", draining: "실행 중 조회 종료 대기", applying: "변경 적용 중"};
      const protection = {normal: "정상", limited: "제한", critical: "긴급 보호", unknown: "미확인"};
      async function load() {
        if (loading || isExpired()) return;
        loading = true;
        refresh.disabled = true;
        try {
          const d = await request("/api/admin/collection");
          if (isExpired() || !panel.isConnected) return;
          state = d.enabled ? d.desired : null;
          if (!state) {
            out.replaceChildren(el("p", "수집 제어 비활성"));
            return;
          }
          const applied = d.applied.current ? d.applied.state : null;
          const rows = new Map((applied?.controllers || []).map(x => [x.controller, x]));
          const controls = el("div", null, "pager");
          for (const [action, label] of [["pause", "전체 수집 일시정지"], ["resume", "전체 수집 재개"]]) {
            const b = el("button", label);
            b.addEventListener("click", () => confirmChange("all", action));
            controls.append(b);
          }
          out.replaceChildren(el("p", "요청 상태와 적용 상태는 별개입니다. 설정 변경이나 장비 재부팅을 수행하지 않습니다."), controls,
            table(["WLC", "요청", "적용", "CPU %", "보호", "CLI 5분 사용 초", "상세 1분 사용 초", "예약 대기/실행", "제어"], Object.entries(state.controllers).map(([id, w]) => {
              const a = rows.get(id), b = el("button", w.requested_paused ? "재개" : "일시정지");
              b.addEventListener("click", () => confirmChange(id, w.requested_paused ? "resume" : "pause"));
              const phaseLabel = a && a.revision === w.revision ? phase[a.phase] || a.phase : "적용 미확인";
              return [id, w.requested_paused ? "정지 요청" : "수집 허용 요청", phaseLabel, a?.cpu, protection[a?.protection] || "미확인",
                a?.cli_seconds_300, a?.detail_seconds_60, a?.jobs ? (a.jobs.queued + a.jobs.deferred) + " / " + a.jobs.running : "미확인", b];
            })));
          const capability = el("details");
          const jobHistory = el("details");
          jobHistory.append(el("summary", "WLC별 최근 정밀 작업 이력"));
          for (const id of Object.keys(state.controllers)) {
            const jobs = rows.get(id)?.recent_jobs;
            jobHistory.append(el("h4", id));
            if (!Array.isArray(jobs)) {
              jobHistory.append(el("p", "작업 이력 미확인"));
              continue;
            }
            if (!jobs.length) {
              jobHistory.append(el("p", "저장된 작업 이력 없음"));
              continue;
            }
            jobHistory.append(table(["작업 ID", "유형", "조회 명령", "상태", "사유", "접수", "시작", "종료"],
              jobs.map(j => [j.job_id, ({manual: "수동", automatic: "자동"})[j.kind], j.command,
                jobLabels[j.status] || j.status, jobReasons[j.reason] || j.reason || "—", kst(j.created), kst(j.started), kst(j.finished)])));
          }
          out.append(jobHistory);
          capability.append(el("summary", "WLC별 CLI 지원·관측 매트릭스"),
            el("p", "구현·설정 상태와 현재 연결의 최근 파싱 결과를 구분합니다. 성공한 파싱도 실제 장비 지원·권한·지표 의미 검증을 보장하지 않습니다. 조회 시 SSH 명령을 추가 실행하지 않습니다."));
          const implementations = {base: "기본 수집", detail: "정밀 수집", detail_variant: "정밀 수집 (BSSID 변형)", protected_detail: "조건부 정밀 수집", offline: "오프라인 파서", pending: "미구현"};
          const observations = {parsed_response: "응답 파싱 성공", permission_denied: "권한 거부", unsupported: "명령 미지원 응답", parse_error: "파싱 실패", transport_error: "전송 오류", withheld: "수집 보류", detail_unavailable: "정밀 조회 불가", unobserved: "미관측"};
          const diagAllowlist = [
            "parser_contract", "command_key", "reason_code", "warning_codes", "title_count", "title_line_numbers",
            "header_count", "header_column_count", "page_transition_count", "repeated_headers_accepted",
            "received_row_count", "primary_footer_count", "declared_row_count", "secondary_totals_present",
            "secondary_consistency", "prompt_status", "echo_status", "no_paging_status", "received_bytes",
            "elapsed_ms", "attempt_at", "last_success_at", "source_kind", "field_validated", "structure"
          ];
          const structureMap = typeof structureReasons !== "undefined" ? structureReasons : {};
          const formatStructure = info => typeof cliStructureLines === "function" ? cliStructureLines(info) : [];
          function safeDiag(diag) {
            const copy = {};
            for (const k of diagAllowlist) copy[k] = diag[k] ?? null;
            copy.warning_codes = Array.isArray(diag.warning_codes) ? diag.warning_codes.filter(w => w in warningLabels) : [];
            copy.title_line_numbers = Array.isArray(diag.title_line_numbers) ? diag.title_line_numbers.slice(0, 20) : [];
            copy.field_validated = false;
            return copy;
          }
          function diagSummaryNode(entry) {
            const diag = entry.diagnostics;
            if (!diag || typeof diag !== "object") return "—";
            const safe = safeDiag(diag);
            const box = el("details");
            box.append(el("summary", "진단 상세"));
            const m = v => v == null ? "미확인" : String(v);
            const parts = [
              "오류 코드: " + (safe.reason_code || "없음"),
              "페이지 경계: " + m(safe.page_transition_count) + "회 · 반복 머리글: " + m(safe.repeated_headers_accepted) + "회",
              "제목/머리글: " + m(safe.title_count) + "회 / " + m(safe.header_count) + "회 · 열 " + m(safe.header_column_count) + "개",
              "행수/합계: " + m(safe.received_row_count) + " / " + m(safe.declared_row_count) + " · 부가: " + (safe.secondary_consistency || "미확인")
            ];
            if (safe.warning_codes.length) parts.push("경고: " + safe.warning_codes.map(w => warningLabels[w] || w).join(", "));
            for (const line of parts.concat(formatStructure(safe.structure))) box.append(el("div", line));
            const btn = el("button", "진단 정보 복사");
            btn.type = "button";
            btn.addEventListener("click", () => {
              const text = JSON.stringify(safe, null, 2);
              window.__awqmLastCopiedDiagnostics = text;
              if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).catch(() => {});
            });
            box.append(btn);
            return box;
          }
          for (const id of Object.keys(state.controllers)) {
            capability.append(el("h4", id));
            const entries = rows.get(id)?.cli_capabilities;
            const version = Array.isArray(entries) ? entries.find(x => x.id === "C01") : null;
            const observed = version?.firmware;
            capability.append(el("p", "기준 ArubaOS 8.10.0.24 · 현재 연결에서 관측한 버전 " +
              (observed ? observed + " · 수신 " + kst(version.observed_at) : "미확인")));
            if (!Array.isArray(entries)) {
              capability.append(el("p", "현재 CLI 상태 미확인"));
              continue;
            }
            capability.append(table(["ID", "CLI (템플릿)", "구현", "설정", "차단 유지", "최근 관측", "관측 시각 KST", "구조 진단"],
              entries.map(x => {
                let obs = observations[x.observation] || "미관측";
                const cause = x.diagnostics?.structure?.reason_code;
                if (x.observation === "partial_response") obs = "부분 조회";
                if (cause && structureMap[cause]) obs += " · " + cause + " · " + structureMap[cause];
                else if (x.reason_code && parseReasons[x.reason_code]) obs += " · " + parseReasons[x.reason_code];
                else if (x.observation === "parsed_response" && x.diagnostics?.repeated_headers_accepted > 0) obs += " · 반복 머리글 처리 " + x.diagnostics.repeated_headers_accepted + "회";
                return [x.id, x.command, implementations[x.implementation] || "미확인",
                  x.configured ? "설정됨" : "미설정", x.disabled_latched ? "차단" : "—",
                  obs, x.observed_at == null ? "—" : kst(x.observed_at), diagSummaryNode(x)];
              })));
          }
          out.append(capability);
          const ports = el("details");
          ports.append(el("summary", "AP 유선 포트 관측 (D07)"),
            el("p", "보호된 설정에서 지정한 AP만 조회합니다. 표시 시각은 CLI 수신 시각이며 실제 포트 측정 시각, 업링크 여부, 장애 원인은 미검증입니다. 이 화면은 SSH를 추가 실행하지 않습니다."));
          for (const id of Object.keys(state.controllers)) {
            const evidence = rows.get(id)?.ap_port_evidence;
            if (!evidence?.configured) continue;
            ports.append(el("h4", id), el("p", "선택 AP " + evidence.selected_count + "대 · 현재 관측 " + evidence.rows.length + "대"));
            if (!evidence.rows.length) ports.append(el("p", "현재 관측 없음 또는 대상 검증·수집 보호로 보류"));
            for (const item of evidence.rows) {
              ports.append(el("h4", item.ap_name + " · 수신 " + kst(item.received_at)));
              if (item.hardware_model === "AP-535") {
                ports.append(el("p", "AP-535 제조사 사양 · E0와 E1은 각각 100, 1000, 2500, 5000 Mbps를 지원합니다. 전원 공급과 IPM 설정에 따라 한 포트의 사용이 제한될 수 있습니다."));
              }
              ports.append(table(["보고 포트 번호", "Admin", "Oper", "보고 속도 (Mbps)", "Duplex", "STP", "TX 패킷", "TX Bytes", "RX 패킷", "RX Bytes", "카운터 경계 참고"],
                item.ports.map(p => [p.port, p.admin, p.oper, p.speed_mbps, p.duplex, p.stp, p.tx_packets, p.tx_bytes, p.rx_packets, p.rx_bytes, portBoundaryLabel(p.counter_boundary_hint)])));
            }
          }
          out.append(ports);
          const rf = el("details");
          rf.append(el("summary", "AP 주변 채널 RF 관측 (D04)"),
            el("p", "‘조회 조건과 일치’는 이 AP에서 조회를 유발한 Radio와 보고 대역·채널이 같다는 뜻입니다. 채널별 CLI 보고값의 측정 시각, Noise 단위, Utilization 측정 구간과 물리 Radio는 미검증입니다. Airtime과 장애 원인 판정은 보류합니다."));
          const triggerStatus = {
            shown: "아래 표에 표시",
            outside_display_limit: "표시 한도 밖에 일치 행 있음",
            band_unreported: "같은 채널 번호의 보고 대역 미확인",
            not_reported: "응답에 일치 행 없음"
          };
          for (const id of Object.keys(state.controllers)) {
            const evidence = rows.get(id)?.rf_summary_evidence;
            if (!evidence?.configured) continue;
            rf.append(el("h4", id), el("p", "선택 AP " + evidence.selected_count + "대 · 현재 관측 " + evidence.rows.length + "대"));
            if (!evidence.rows.length) rf.append(el("p", "현재 관측 없음 또는 수집 조건 미충족"));
            const index = x => x == null ? "—" : x.components.join("/") + " (" + x.reported_total + ")" + (x.total_consistent ? "" : " · 불일치");
            const util = x => x == null ? "—" : [x.channel_utilization, x.rx, x.tx, x.extension_channel_utilization, x.quality].join("/");
            for (const item of evidence.rows) {
              rf.append(el("h4", item.ap_name + " · 수신 " + kst(item.received_at)),
                el("p", "조회 조건 대역·채널 · " + (item.trigger_channels?.map(t => t.band + " 채널 " + t.channel +
                  " (" + (triggerStatus[t.row_status] || "대조 미확인") + ")").join(", ") || "미확인")),
                el("p", "채널 " + item.channels.length + " / " + item.row_count + "행" + (item.truncated ? " · 표시 제한" : "") + " · 미해석 후속 행 " + item.unparsed_tail_lines),
                table(["보고 대역", "채널", "조회 조건 대조", "Retry", "PHY Err", "MAC Err", "Noise 원시", "Util/RX/TX/Ext/Qual", "Coverage (합계)", "Interference (합계)"],
                  item.channels.map(c => [c.reported_band, c.channel, c.matches_trigger === true ? el("strong", "조회 조건과 일치") :
                    c.matches_trigger === false ? "다른 대역·채널" : "대조 미확인", c.retry_raw, c.phy_error_raw, c.mac_error_raw,
                    c.noise_raw, util(c.utilization), index(c.coverage_index), index(c.interference_index)])));
            }
          }
          out.append(rf);
          const arm = el("details");
          arm.append(el("summary", "AP ARM 변경 이력 관측 (D08)"),
            el("p", "최근 Radio 이상 지표 또는 연속된 일관된 채널 관측의 변경이 조회 조건입니다. CLI 보고 경과 초와 수신 시각을 구분합니다. 실제 이벤트 시각·물리 Radio·전체 이력·원인은 미검증입니다."));
          for (const id of Object.keys(state.controllers)) {
            const evidence = rows.get(id)?.arm_history_evidence;
            if (!evidence?.configured) continue;
            arm.append(el("h4", id), el("p", "선택 AP " + evidence.selected_count + "대 · 현재 관측 " + evidence.rows.length + "대"));
            if (!evidence.rows.length) arm.append(el("p", "현재 관측 없음 또는 수집 조건 미충족"));
            for (const item of evidence.rows) {
              arm.append(el("h4", item.ap_name + " · 수신 " + kst(item.received_at)),
                el("p", "CLI 파싱 행 " + item.event_count + "개" + (item.truncated ? " · 표시 제한" : "") + " · 전체 이력 미검증"));
              for (const iface of item.interfaces) {
                arm.append(el("h4", iface.interface + " · " + (iface.phy_type || "보고 PHY 없음")),
                  el("p", !iface.table_present ? "테이블 없음 · 변경 없음으로 판정하지 않음" : "표시 " + iface.events.length + " / " + iface.event_count + "행"));
                if (iface.events.length) arm.append(table(["보고 Reason", "이전 채널", "신규 채널", "이전 출력 원시", "신규 출력 원시", "보고 경과 초"],
                  iface.events.map(e => [e.reason_code, e.old_channel, e.new_channel, e.old_power, e.new_power, e.reported_age_seconds])));
              }
            }
          }
          out.append(arm);
          const stats = el("details");
          stats.append(el("summary", "AP Radio 상세 통계 관측 (D03)"),
            el("p", "이상 Radio의 요청 ID와 CLI 수신 시각입니다. 실제 응답 대상·측정 시각·카운터 초기화·전체 advanced 레이아웃은 미검증입니다. Busy 구간은 별도 표시하며 단말 Airtime이나 장애 원인으로 계산하지 않습니다."));
          for (const id of Object.keys(state.controllers)) {
            const evidence = rows.get(id)?.radio_stats_evidence;
            if (!evidence?.configured) continue;
            stats.append(el("h4", id), el("p", "선택 AP " + evidence.selected_count + "대 · 현재 Radio 관측 " + evidence.rows.length + "개"));
            if (!evidence.rows.length) stats.append(el("p", "현재 관측 없음 또는 수집 조건 미충족"));
            for (const item of evidence.rows) {
              stats.append(el("h4", item.ap_name + " · 요청 Radio " + item.requested_radio + " · 수신 " + kst(item.received_at)),
                el("p", "파싱 필드 " + item.observed_field_count + "개 · 미해석 행 " + item.ignored_row_count + "개"),
                el("p", radioBoundaryLabel(item.counter_boundary_hint)),
                table(["보고 카운터", "원시 값"], Object.entries(item.counters)),
                table(["보고 구간", "원시 %"], Object.entries(item.radio_percentages)));
            }
          }
          out.append(stats);
          const mon = el("details");
          mon.append(el("summary", "AP 주변 관측 요약 (D06)"),
            el("p", "대상 AP의 주변 AP 집계 요약입니다. 원문 BSSID·ESSID는 저장·표시하지 않으며 실제 간섭 원인이나 RF 커버리지로 해석하지 않습니다."));
          for (const id of Object.keys(state.controllers)) {
            const evidence = rows.get(id)?.monitor_ap_list_evidence;
            if (!evidence?.configured) continue;
            mon.append(el("h4", id), el("p", "선택 AP " + evidence.selected_count + "대 · 현재 관측 " + evidence.rows.length + "건"));
            if (!evidence.rows.length) mon.append(el("p", "현재 관측 없음 또는 수집 조건 미충족"));
            else mon.append(table(["AP", "수신 시각 KST", "행 수", "대역별", "유형별", "비전송 BSSID", "최대 Curr SNR", "최대 Avg SNR"], evidence.rows.map(item => [
              item.ap_name, kst(item.received_at), item.row_count,
              Object.entries(item.by_band || {}).map(([k, v]) => k + ":" + v).join(", ") || "-",
              Object.entries(item.by_ap_type || {}).map(([k, v]) => k + ":" + v).join(", ") || "-",
              item.non_transmitted_count, item.max_curr_snr_raw ?? "-", item.max_avg_snr_raw ?? "-"
            ])));
          }
          out.append(mon);
          const cpeer = el("details");
          cpeer.append(el("summary", "클러스터 Peer 관측 요약 (C08/C09/C11)"),
            el("p", "대상 컨트롤러의 클러스터 이력·하트비트·VLAN Probe 집계 요약입니다. 원문 Peer IP와 타임스탬프는 노출하지 않으며 현재 상태·장애 확정으로 해석하지 않습니다."));
          for (const id of Object.keys(state.controllers)) {
            const evidence = rows.get(id)?.cluster_peer_evidence;
            if (!evidence?.configured) continue;
            const obs = evidence.observations || {};
            const entries = Object.entries(obs);
            cpeer.append(el("h4", id), el("p", "수집 명령어: " + (evidence.approved_commands || []).join(", ") + " · 현재 관측 " + entries.length + "건"));
            if (!entries.length) cpeer.append(el("p", "현재 관측 없음 또는 수집 조건 미충족"));
            else cpeer.append(table(["명령어", "수신 시각 KST", "행 수", "요약 (현장 미검증)"], entries.map(([cid, item]) => {
              let desc = "-";
              if (cid === "C08") desc = Object.entries(item.status_counts || {}).map(([k, v]) => k + ":" + v).join(", ") || "-";
              else if (cid === "C09") desc = "PeerDead>0: " + item.nonzero_peer_dead_rows + " · Missed>0: " + item.nonzero_missed_rows;
              else if (cid === "C11") desc = Object.entries(item.connection_label_counts || {}).map(([k, v]) => k + ":" + v).join(", ") + " · Fail>0: " + item.nonzero_fail_rows;
              return [cid, kst(item.received_at), item.row_count, desc];
            })));
          }
          out.append(cpeer);
          const trail = el("details");
          trail.append(el("summary", "단말 Trail 관측 요약 (D09)"),
            el("p", "대상 단말의 Deauth·Alert·Mobility 집계 요약입니다. 원문 단말 MAC·BSSID·ESSID·AP·타임스탬프는 노출하지 않으며 현재 연결 상태나 장애 원인으로 해석하지 않습니다."));
          for (const id of Object.keys(state.controllers)) {
            const evidence = rows.get(id)?.client_trail_evidence;
            if (!evidence?.configured) continue;
            trail.append(el("h4", id), table(["선택 단말", "관측 단말", "최신 수신 KST", "Deauth 합계", "Alert 합계", "Mobility 합계"], [[
              evidence.selected_count, evidence.observed_targets,
              evidence.latest_received_at == null ? "-" : kst(evidence.latest_received_at),
              evidence.total_deauth_events, evidence.total_alert_events, evidence.total_mobility_events
            ]]));
          }
          out.append(trail);
          if (applied?.error) out.append(el("p", "운영 상태 저장소 오류 · 신규 수집 차단", "warn"));
          if (d.recent.length) out.append(el("h3", "최근 요청 이력"), table(["시각", "대상", "요청"], d.recent.slice(0, 20).map(x => [kst(x.at), x.target, x.requested_paused ? "일시정지" : "재개"])));
        } catch (e) {
          state = null;
          if (!isExpired()) out.textContent = "관리자 권한 필요 또는 상태 조회 실패";
        } finally {
          loading = false;
          refresh.disabled = false;
        }
      }
      function confirmChange(target, action) {
        if (!state || loading || isExpired()) return;
        const form = el("form"), label = el("label", "Aruba 개인 계정 비밀번호"), password = el("input");
        const revision = String(state.revision), submit = el("button", "재인증 후 적용"), cancel = el("button", "취소");
        password.type = "password";
        password.autocomplete = "current-password";
        password.required = true;
        password.maxLength = 1024;
        label.append(password);
        submit.type = "submit";
        cancel.type = "button";
        cancel.addEventListener("click", () => { password.value = ""; confirm.replaceChildren(); });
        form.append(el("p", (target === "all" ? "전체 WLC" : target) + " 수집 " + (action === "pause" ? "일시정지" : "재개") + " 확인"), label, submit, cancel);
        form.addEventListener("submit", event => {
          event.preventDefault();
          if (loading || isExpired()) return;
          const secret = password.value;
          password.value = "";
          confirm.replaceChildren();
          change(target, action, revision, secret);
        });
        confirm.replaceChildren(form);
        password.focus();
      }
      async function change(target, action, revision, password) {
        loading = true;
        try {
          const csrf = document.querySelector("input[name=csrf]").value;
          const send = (path, extra) => hostFetch("/api/admin/collection" + path, {
            method: "POST",
            headers: {"Content-Type": "application/x-www-form-urlencoded"},
            body: new URLSearchParams({csrf, target, action, revision, ...extra}),
            cache: "no-store"
          });
          const pending = send("/reauth", {password});
          password = "";
          const verified = await pending;
          if (verified.status === 401) { invalidate(); return; }
          if (verified.status === 403) { msg.textContent = "재인증이 거부됐습니다. 계정과 권한을 확인하세요."; return; }
          if (verified.status === 429) { msg.textContent = "인증 WLC 상태 또는 인증 횟수 제한으로 재인증할 수 없습니다. 인증 WLC가 정지된 경우 서비스 호스트의 로컬 관리자 복구를 사용하세요."; return; }
          if (verified.status === 409) { msg.textContent = "수집 상태가 변경됐습니다. 최신 상태에서 다시 선택하세요."; return; }
          if (!verified.ok) throw Error("unconfirmed");
          const {proof} = await verified.json();
          if (isExpired() || !panel.isConnected) return;
          const r = await send("", {proof});
          if (r.status === 401) { invalidate(); return; }
          if (r.status === 403) { msg.textContent = "재인증 유효시간 또는 권한을 확인하고 다시 시도하세요."; return; }
          if (r.status === 409) { msg.textContent = "상태가 변경됐거나 요청을 적용할 수 없습니다. 최신 상태를 확인하세요."; return; }
          if (!r.ok) throw Error("unconfirmed");
          const d = await r.json();
          msg.textContent = d.accepted ? "요청 저장 완료 · 실행 중 조회 종료 및 적용 상태를 확인하세요." : "접수 여부 미확인";
        } catch (e) {
          if (!isExpired()) msg.textContent = "요청 결과 미확인 · 상태를 다시 조회합니다.";
        } finally {
          loading = false;
          if (!isExpired() && panel.isConnected) await load();
        }
      }
      refresh.addEventListener("click", load);
      panel.append(el("h3", "수집 보호 및 점검 제어"), el("p", "관리자 전용 · 인증 WLC 정지 시 서비스 호스트의 로컬 관리자로 수집 재개"), refresh, msg, confirm, out);
      return panel;
    }

    function selectedHistoryCapacityPanel(value) {
      const root = el("div");
      root.id = "selected-history-capacity";
      root.append(el("h3", "정밀 이력 저장 용량"));
      if (value?.enabled === false) {
        root.append(el("p", "정밀 이력 보존 비활성 · 기존 저장량은 미확인"));
        return root;
      }
      const keys = ["archive_rows", "archive_row_limit", "archive_payload_bytes", "archive_payload_byte_limit",
        "restricted_archive_rows", "durable_pending_rows", "durable_pending_limit", "disclosure_days"];
      const states = {full: "저장 한도 도달", limited: "저장 한도 임박", within_limits: "논리 저장 한도 내"};
      if (value?.available !== true || keys.some(k => !Number.isSafeInteger(value[k]) || value[k] < 0) ||
        value.archive_row_limit < 1 || value.archive_payload_byte_limit < 1 || value.durable_pending_limit < 1 ||
        value.disclosure_days < 1 || value.disclosure_days > 30 ||
        value.restricted_archive_rows > value.archive_rows || value.durable_pending_rows > value.durable_pending_limit ||
        !Object.hasOwn(states, value.archive_capacity)) {
        root.append(el("p", "정밀 이력 저장 용량 미확인"));
        return root;
      }
      root.append(el("p", states[value.archive_capacity]),
        el("p", "저장 이력 " + value.archive_rows + " / " + value.archive_row_limit + "건"),
        el("p", "논리 Payload " + value.archive_payload_bytes + " / " + value.archive_payload_byte_limit + " bytes"),
        el("p", "최근 " + value.disclosure_days + "일 조회 범위 밖에 보존된 이력 " + value.restricted_archive_rows + "건"),
        el("p", "디스크 저장 대기 " + value.durable_pending_rows + " / " + value.durable_pending_limit + "건"),
        el("p", "DB 파일의 실제 크기, 디스크 여유 공간, 메모리 대기 건수 및 수집 정상 여부를 의미하지 않습니다. 조회 제한 이력도 저장 용량에 포함되며 자동 삭제되지 않습니다."));
      return root;
    }

    function maintenancePanel(value, local = false, showManualExport = false) {
      const root = el("div");
      root.append(el("h3", "DB 백업 및 데이터 보존"));
      function backupLine(kind,label,summary){
        const line=el("p",label+" · "+summary);
        line.dataset.backupStatus=kind;
        root.append(line);
      }
      const manual=()=>{if(showManualExport)backupLine("manual","설정 파일 내보내기",
        "사용자가 실행하는 별도 작업입니다. 이 화면은 파일이 실제로 저장됐는지 확인하지 않습니다.");};
      if (!value?.available) {
        root.append(el("p", "유지보수 상태를 확인할 수 없습니다."));
        backupLine("core","핵심 DB 정기 백업","확인 불가");
        backupLine("aggregate","집계 DB 정기 백업","확인 불가");
        backupLine("protection","Radio 정리 전 보호 백업","확인 불가");
        manual();
        return root;
      }
      const priorSuccess=t=>Number.isSafeInteger(t)&&t>0 ? "기록된 최근 성공 "+kst(t) : "성공 기록 없음";
      const scheduled=(time,days)=>Number.isSafeInteger(days)&&days>0 ? priorSuccess(time)+" · "+days+"일 목표" :
        (value.core_only===true?"현재 모드에서 정기 실행 안 함":"주기 확인 불가")+" · "+priorSuccess(time);
      backupLine("core","핵심 DB 정기 백업",scheduled(value.last_core_backup,value.core_backup_interval_days));
      backupLine("aggregate","집계 DB 정기 백업",scheduled(value.last_aggregate_backup,value.aggregate_backup_interval_days));
      const protection={
        conditional:"원시 이력 정리 조건을 충족할 때만 수행 · 핵심 DB와 집계 포함",
        disabled:"현재 원시 이력 선택 정리 사용 안 함",
        disk_hold:"디스크 보호로 처리 보류",
        unsupported:"현재 모드에서 별도 지원 안 함",
        unknown:"실행 조건 확인 불가",
      };
      backupLine("protection","Radio 정리 전 보호 백업",
        (Object.hasOwn(protection,value.protection_backup_status)?protection[value.protection_backup_status]:protection.unknown)+
        " · "+priorSuccess(value.last_protection_backup));
      manual();
      root.append(el("p","자동 DB 백업에는 일별 Radio 원시 이력과 메모리의 CLI 원문이 포함되지 않습니다.","obs-note"));
      const statuses = {
        ok: "정상",
        running: "처리 중",
        failed: "실패",
        pending_writes: "저장 대기 중",
        disk_protection: "디스크 보호",
        backup_deferred_disk: "디스크 부족으로 백업 보류",
        revision_changed: "다음 주기에 재시도",
        cancelled: "중단",
        unknown: "미확인"
      };
      const levels = {normal: "정상", warning: "주의", limited: "제한", critical: "위험", unknown: "미확인"};
      const days = value.retention_days || {};
      const mib = n => Number.isSafeInteger(n) && n >= 0 ? (n / 1048576).toFixed(1) + " MiB" : "미확인";
      root.append(el("p", "유지보수 상태: " + (statuses[value.status] || "미확인") + " · 최근 시도 " + kst(value.last_attempt)),
        el("p", "데이터 디스크: " + (levels[value.disk_level] || "미확인") + " · 백업 디스크: " + (levels[value.backup_disk_level] || "미확인")),
        el("p", "최근 점검 시점 SQLite 파일 합계 " + mib(value.database_bytes) + " · 데이터 여유 " + mib(value.data_free_bytes) + " · 백업 여유 " + mib(value.backup_free_bytes)),
        el("p", "데이터 보존: " + (value.retention_enabled ? "보호된 정책 승인됨" : "자동 삭제 비활성") + " · 최근 시도 " + kst(value.last_retention_attempt)),
        el("p", "정책 기준: 원본 " + (days.raw ?? "—") + "일 · 5분 " + (days.five_minute ?? "—") + "일 · 1시간 " + (days.hourly ?? "—") + "일 · 단말 접속 " + (days.association ?? "—") + "일 · 종료된 장애 " + (days.closed_incident ?? "—") + "일 · 감사 " + (days.audit ?? "—") + "일"),
        el("p", "백업 보관 만료: " + (value.archive_expiration_days == null ? "자동 삭제 비활성" : value.archive_expiration_days + "일") + " · 최근 시도 " + kst(value.last_archive_retention_attempt)),
        el("p", local ? "로컬 유지보수의 마지막 확인 상태입니다. 삭제 조건이 충족되지 않으면 데이터가 더 오래 남을 수 있습니다." : "위 값은 서비스에서 승인된 적용 상태입니다. 삭제 기준을 충족하지 못한 데이터는 더 오래 남을 수 있습니다. 경로 및 자격 증명은 표시하지 않습니다. 보존 정책 변경은 보호된 로컬 관리자 절차로만 수행합니다."));
      return root;
    }

    function fmtRfNum(value) {
      if (typeof value !== "number" || !Number.isFinite(value)) return "미측정";
      const r = Math.round(value * 100) / 100;
      return Object.is(r, -0) ? "0" : String(r);
    }

    function drawRfDualTrackChart(detail) {
      const NS = "http://www.w3.org/2000/svg";
      const s = (tag, attrs = {}, text = null) => {
        const n = document.createElementNS(NS, tag);
        for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
        if (text != null) n.textContent = text;
        return n;
      };
      const wrap = el("div", null, "rf-dual-chart");
      wrap.dataset.rfChart = "dual-track";
      const uPts = detail?.series?.utilization || [];
      const cPts = detail?.series?.clients || [];
      const start = detail.start, end = detail.end, span = Math.max(1, end - start);
      const W = 760, H = 324, L = 52, R = 18, plotW = W - L - R;
      const xOf = ts => L + ((Math.max(start, Math.min(end, ts)) - start) / span) * plotW;

      const svg = s("svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "채널 사용률(%) 및 동시 단말 수(대) 2-트랙 시계열"});
      const t1Top = 24, t1H = 108, t2Top = 176, t2H = 108;
      // Track 1: Channel Utilization (%)
      svg.append(s("text", {x: L, y: 15, fill: "currentColor", "font-size": 11, "font-weight": 600}, "트랙 1 · 채널 사용률 (%) — 단위 분리 (0~100%)"));
      svg.append(s("rect", {x: L, y: t1Top, width: plotW, height: t1H, fill: "none", stroke: "var(--line, #465a69)", "stroke-width": 1}));
      for (const pct of [0, 50, 75, 100]) {
        const y = t1Top + t1H - (pct / 100) * t1H;
        const isThresh = pct === detail.threshold;
        svg.append(s("line", {
          x1: L, y1: y, x2: L + plotW, y2: y,
          stroke: isThresh ? "var(--warn, #fbbf24)" : "var(--line, #465a69)",
          "stroke-dasharray": isThresh ? "4 3" : "2 3",
          "stroke-opacity": isThresh ? 0.9 : 0.45,
        }));
        svg.append(s("text", {x: L - 6, y: y + 4, "text-anchor": "end", fill: "var(--muted, #8ea3b5)", "font-size": 10}, pct + "%"));
      }
      // Shade explicit non-bridged gaps in Track 1
      for (const gap of detail.gaps || []) {
        const gx1 = xOf(gap.start), gx2 = xOf(gap.end);
        if (gx2 > gx1) {
          svg.append(s("rect", {
            x: gx1, y: t1Top, width: Math.max(2, gx2 - gx1), height: t1H,
            fill: "var(--warn, #fbbf24)", "fill-opacity": 0.14,
          }));
        }
      }
      // Vertical transition markers (WLC / channel / epoch)
      for (const tr of (detail.transitions || []).slice(0, 24)) {
        const tx = xOf(tr.at);
        svg.append(s("line", {
          x1: tx, y1: t1Top, x2: tx, y2: t2Top + t2H,
          stroke: "var(--warn, #fbbf24)", "stroke-dasharray": "3 3", "stroke-opacity": 0.7,
        }));
      }
      // Segment utilization line without bridging gaps or missing values
      let seg = [];
      const flushUtil = () => {
        if (seg.length >= 2) {
          svg.append(s("polyline", {
            fill: "none", stroke: "var(--accent, #13e5cf)", "stroke-width": 2,
            points: seg.map(p => `${xOf(p.at).toFixed(1)},${(t1Top + t1H - (p.value / 100) * t1H).toFixed(1)}`).join(" "),
          }));
        }
        for (const p of seg) {
          svg.append(s("circle", {
            cx: xOf(p.at).toFixed(1), cy: (t1Top + t1H - (p.value / 100) * t1H).toFixed(1),
            r: 2.5, fill: "var(--accent, #13e5cf)",
          }));
        }
        seg = [];
      };
      for (const pt of uPts) {
        if (typeof pt.value !== "number" || !Number.isFinite(pt.value)) {
          flushUtil();
          continue;
        }
        if (seg.length) {
          const prev = seg[seg.length - 1];
          const maxGap = Math.min(1800, 2 * (prev.expected_interval || 60));
          if (pt.at - prev.at > maxGap || pt.controller !== prev.controller || pt.channel !== prev.channel || pt.epoch !== prev.epoch) {
            flushUtil();
          }
        }
        seg.push(pt);
      }
      flushUtil();

      // Track 2: Concurrent Clients (대) — strictly separate Y-axis
      const validClients = cPts.filter(p => typeof p.value === "number" && Number.isFinite(p.value));
      const maxCli = Math.max(4, ...validClients.map(p => p.value));
      const yMaxCli = Math.ceil(maxCli / 4) * 4;
      svg.append(s("text", {x: L, y: t2Top - 9, fill: "currentColor", "font-size": 11, "font-weight": 600}, "트랙 2 · 동시 접속 단말 수 (대) — 별도 Y축 (0~" + yMaxCli + "대)"));
      svg.append(s("rect", {x: L, y: t2Top, width: plotW, height: t2H, fill: "none", stroke: "var(--line, #465a69)", "stroke-width": 1}));
      for (const frac of [0, 0.5, 1]) {
        const val = Math.round(yMaxCli * frac);
        const y = t2Top + t2H - frac * t2H;
        svg.append(s("line", {x1: L, y1: y, x2: L + plotW, y2: y, stroke: "var(--line, #465a69)", "stroke-dasharray": "2 3", "stroke-opacity": 0.45}));
        svg.append(s("text", {x: L - 6, y: y + 4, "text-anchor": "end", fill: "var(--muted, #8ea3b5)", "font-size": 10}, val + "대"));
      }
      let cseg = [];
      const flushCli = () => {
        if (cseg.length >= 2) {
          svg.append(s("polyline", {
            fill: "none", stroke: "#60a5fa", "stroke-width": 2,
            points: cseg.map(p => `${xOf(p.at).toFixed(1)},${(t2Top + t2H - (p.value / yMaxCli) * t2H).toFixed(1)}`).join(" "),
          }));
        }
        for (const p of cseg) {
          const isAnchor = p.source === "active_details";
          svg.append(s("circle", {
            cx: xOf(p.at).toFixed(1), cy: (t2Top + t2H - (p.value / yMaxCli) * t2H).toFixed(1),
            r: isAnchor ? 3.2 : 2.5,
            fill: isAnchor ? "var(--panel, #0b131c)" : "#60a5fa",
            stroke: "#60a5fa", "stroke-width": 1.6,
          }));
        }
        cseg = [];
      };
      for (const pt of cPts) {
        if (typeof pt.value !== "number" || !Number.isFinite(pt.value)) {
          flushCli();
          continue;
        }
        if (cseg.length) {
          const prev = cseg[cseg.length - 1];
          const maxGap = Math.min(1800, 2 * (prev.expected_interval || 60));
          if (pt.at - prev.at > maxGap || pt.controller !== prev.controller || pt.channel !== prev.channel || pt.epoch !== prev.epoch) {
            flushCli();
          }
        }
        cseg.push(pt);
      }
      flushCli();

      // Shared KST X-axis labels
      const mid = Math.floor((start + end) / 2);
      svg.append(s("text", {x: L, y: H - 10, fill: "var(--muted, #8ea3b5)", "font-size": 10}, detail.start_kst || kst(start)));
      svg.append(s("text", {x: L + plotW / 2, y: H - 10, "text-anchor": "middle", fill: "var(--muted, #8ea3b5)", "font-size": 10}, kst(mid)));
      svg.append(s("text", {x: L + plotW, y: H - 10, "text-anchor": "end", fill: "var(--muted, #8ea3b5)", "font-size": 10}, detail.end_kst || kst(end)));
      wrap.append(svg, el("p", "실선: 연속 관측 구간 · 음영 구간: 수집 공백/결측(선 미연결) · 수직 점선: WLC·채널·Epoch 전환 · 빈 원: active-details 앵커 표본", "rf-note"));
      return wrap;
    }

    function rfClusterWorkspace(state, callbacks) {
      const root = el("section", null, "rf-workspace");
      root.id = "rf-cluster-panel";
      root.dataset.rfLoading = "true";
      const head = el("div", null, "rf-workspace-head");
      head.append(el("h3", "클러스터별 RF 분석 (Radio 단위)"));
      const headStatus = el("small", "클러스터 목록 확인 중…");
      head.append(headStatus);
      const body = el("div");
      const weekly = el("section", null, "rf-weekly-section");
      weekly.id = "rf-weekly-heatmap";
      weekly.hidden = true;
      const weeklyButton=el("button","7일 혼잡 히트맵 보기");
      weeklyButton.type="button";
      const weeklyCompare=el("button","이번 주·지난주 비교");
      weeklyCompare.type="button";
      const recurrentButton=el("button","반복 혼잡 AP Top 5");
      recurrentButton.type="button";
      const weeklyButtons=[weeklyButton,weeklyCompare,recurrentButton];
      const weeklyBiz=el("input");
      weeklyBiz.type="checkbox";
      const businessOptions=new URLSearchParams(location.search).getAll("biz_hours");
      weeklyBiz.checked=businessOptions.length===1&&businessOptions[0]==="1";
      const weeklyBizLabel=el("label");
      weeklyBizLabel.append(weeklyBiz," 평일 업무시간만");
      const weeklyControls=el("div",null,"pager");
      weeklyControls.append(...weeklyButtons,weeklyBizLabel);
      const weeklyScope=el("p",null,"rf-note"),weeklyStatus=el("p",null,"rf-note"),weeklyOutput=el("div");
      weeklyStatus.setAttribute("role","status");
      weekly.append(el("h4","RF 혼잡 이력"),weeklyScope,weeklyControls,weeklyStatus,weeklyOutput);
      root.append(head,weekly,body);
      let weeklyKey="",weeklySerial=0,weeklyGroup=null;
      const weekdays=["월","화","수","목","금","토","일"];
      const dayLabel=new Intl.DateTimeFormat("ko-KR",{timeZone:"Asia/Seoul",month:"numeric",day:"numeric"});
      const int=(n,lo,hi)=>Number.isSafeInteger(n)&&n>=lo&&n<=hi;
      const scopeKey=g=>g?JSON.stringify([g.group,state.band,(g.member_slots||[]).slice().sort()]):"";
      function resetWeekly(note){
        weeklySerial++;
        weeklyButtons.forEach(button=>{button.disabled=false;});
        weeklyOutput.replaceChildren();
        weeklyStatus.textContent=note;
      }
      function syncWeekly(group){
        weeklyGroup=group||null;
        weekly.hidden=!group;
        if(group)weeklyScope.textContent=(group.label||group.confirmed_label||"선택 클러스터")+" · "+state.band+
          " · 그룹 전체 · 순위 화면의 WLC·채널·기간 필터와 별도";
        const key=scopeKey(group);
        if(key!==weeklyKey){
          weeklyKey=key;
          resetWeekly("버튼을 눌러 오늘을 제외한 최근 7일을 확인합니다.");
        }
      }
      function changeBusinessHours(enabled){
        if(isExpired()||!root.isConnected)return;
        weeklyBiz.checked=enabled;
        const url=new URL(location.href);
        if(enabled)url.searchParams.set("biz_hours","1");
        else url.searchParams.delete("biz_hours");
        history.replaceState(history.state,"",url.pathname+url.search+url.hash);
        resetWeekly("범위가 바뀌었습니다. 다시 조회해 주세요.");
        state.lastRanking=null;
        if(state.groupId)void loadRankings();
      }
      weeklyBiz.onchange=()=>changeBusinessHours(weeklyBiz.checked);
      function renderWeekly(data,business,{label,band,active}){
        const {start,end,threshold,days,coverage}=data||{};
        if(data?.tz!=="KST"||data.basis!=="observed_radio_seconds"||data.business_hours!==business||
          !int(start,0,253402268400)||!int(end,1,253402268400)||end-start!==7*86400||
          !int(threshold,0,100)||!Array.isArray(days)||days.length!==7||
          !int(coverage?.eligible_hours,0,168)||!int(coverage?.observed_hours,0,coverage.eligible_hours)||
          !int(coverage?.unknown_hours,0,168)||!int(coverage?.withheld_hours,0,168)||
          coverage.observed_hours+coverage.unknown_hours+coverage.withheld_hours!==coverage.eligible_hours){
          throw Error("invalid weekly RF grid");
        }
        const scroll=el("div",null,"table-wrap rf-weekly-scroll");
        scroll.setAttribute("role","region");
        scroll.setAttribute("aria-label","요일과 시간별 RF 혼잡 히트맵");
        scroll.tabIndex=0;
        const grid=el("table"), caption=el("caption","요일 × 시간 (KST) · 관측 시간 중 채널 사용률 "+threshold+"% 이상 비중");
        grid.append(caption);
        const header=grid.createTHead().insertRow();
        const hourText=hour=>String(hour).padStart(2,"0")+":00";
        ["요일 · 날짜",...Array.from({length:24},(_,h)=>hourText(h))].forEach(label=>{
          const th=el("th",label);th.scope="col";header.append(th);
        });
        const tbody=grid.createTBody(),dates=new Set(),pngCells=[];
        days.forEach((day,index)=>{
          const first=day?.day_start;
          if(day?.weekday!==index||!int(first,start,end-1)||(first-start)%86400||dates.has(first)||
             !Array.isArray(day.hours)||day.hours.length!==24)throw Error("invalid weekly RF day");
          dates.add(first);
          const tr=tbody.insertRow(), th=el("th",weekdays[index]+" · "+dayLabel.format(first*1000));
          th.scope="row";tr.append(th);
          const pngRow={label:th.textContent,cells:[]};pngCells.push(pngRow);
          day.hours.forEach((cell,h)=>{
            if(cell?.at!==first+h*3600)throw Error("invalid weekly RF hour");
            const td=tr.insertCell();
            const value=cell.congested_percent, hasValue=cell.state==="observed"&&Number.isFinite(value)&&value>=0&&value<=100;
            const status=hasValue ? value+"%" : ({unknown:"미측정",withheld:"보류",excluded:"제외"}[cell.state]||"미확인");
            td.textContent=status;
            td.dataset.rfHeat=hasValue?(value>=50?"high":value>0?"some":"zero"):"neutral";
            const measured=hasValue&&int(cell.observed_radio_seconds,1,2**31-1)&&int(cell.congested_radio_seconds,0,cell.observed_radio_seconds)
              ? " · 혼잡 "+cell.congested_radio_seconds+" / 관측 "+cell.observed_radio_seconds+" Radio·초":"";
            pngRow.cells.push({status,tone:td.dataset.rfHeat});
            td.title=kst(cell.at)+" KST · "+status+measured;
            td.setAttribute("aria-label",td.title);
          });
        });
        scroll.append(grid);
        const help=el("p","각 칸은 실제 관측된 여러 Radio의 시간을 합친 비중입니다. 0%는 관측했으나 기준을 넘지 않았다는 뜻이고, 미측정·보류·제외는 0%가 아닙니다. 실제 장애 시간은 아닙니다.","rf-note");
        const api=window.AwqmUnified;
        const png=api.operatorPngButton("히트맵 PNG 저장",{
          kind:"heatmap",width:1232,height:500,active:()=>scroll.isConnected&&active(),
          paint:ctx=>{
            const first=api.operatorAbsoluteKst(start),last=api.operatorAbsoluteKst(end);
            if(!first||!last)return false;
            ctx.fillStyle="#111827";ctx.font="bold 24px sans-serif";
            ctx.fillText("AWQM · 최근 7일 무선 혼잡 히트맵",24,34,1180);
            ctx.font="16px sans-serif";
            ctx.fillText("구역 "+api.operatorPngLabel(label)+" · "+api.operatorPngLabel(band)+" · "+first+" ~ "+last+" (종료 제외)",24,65,1180);
            ctx.fillText("혼잡 기준 "+threshold+"% · 관측 "+coverage.observed_hours+"/"+coverage.eligible_hours+
              "시간"+(business?" · 평일 08:00~17:00 KST":""),24,91,1180);
            ctx.font="12px sans-serif";ctx.textAlign="center";
            const dx=44,dy=42,x=135,y=139;
            for(let h=0;h<24;h++)ctx.fillText(hourText(h),x+h*dx+dx/2,126,dx-2);
            const colors={high:"#fecaca",some:"#fef3c7",zero:"#dcfce7",neutral:"#e5e7eb"};
            pngCells.forEach((row,day)=>{
              const top=y+day*dy;
              ctx.fillStyle="#111827";ctx.fillText(row.label,73,top+25,112);
              row.cells.forEach(({status,tone},h)=>{
                const left=x+h*dx;
                ctx.fillStyle=colors[tone];ctx.fillRect(left,top,dx-2,dy-2);
                ctx.fillStyle="#111827";ctx.fillText(status,left+(dx-2)/2,top+25,dx-5);
              });
            });
            ctx.textAlign="left";ctx.font="14px sans-serif";ctx.fillStyle="#374151";
            ctx.fillText("0%: 관측 후 기준 이내 · 미측정·보류·제외: 값 없음 · 혼잡 비중은 장애 시간이 아닙니다.",24,467,1180);
            return true;
          }
        });
        return {scroll,help,png,range:kst(start)+" ~ "+kst(end)+" KST (종료 시각 제외)",coverage};
      }
      function renderWeekComparison(data,business,active){
        const {current,previous,coverage,threshold,status}=data||{};
        const maxStamp=253402268400,maxDuration=168*(2**31-1);
        const period=p=>int(p?.start,0,maxStamp)&&int(p?.end,p.start,maxStamp)&&p.end-p.start<=7*86400&&
          ((p?.observed_radio_seconds===null&&p?.congested_radio_seconds===null)||
           (int(p?.observed_radio_seconds,1,maxDuration)&&int(p?.congested_radio_seconds,0,p.observed_radio_seconds)));
        const descriptions={
          no_elapsed_hours:"이번 주의 완료된 시간대가 아직 없습니다.",
          no_eligible_hours:"현재 범위에 완료된 업무시간이 없습니다.",
          partial_coverage:"두 주 모두 관측된 시간만 아래에 합산했습니다. 전체 증감률은 표시하지 않습니다.",
          unequal_coverage:"두 주의 시간대별 관측량이 달라 전체 증감률은 표시하지 않습니다.",
          zero_baseline:"지난주 기준이 0이라 증감률을 계산할 수 없습니다.",
          compared:"같은 시간대와 같은 관측량으로 비교했습니다."
        };
        if(data?.tz!=="KST"||data.basis!=="observed_radio_seconds"||data.business_hours!==business||
          !int(threshold,0,100)||!period(current)||!period(previous)||current.start-previous.start!==7*86400||
          current.end-previous.end!==7*86400||!int(coverage?.eligible_hours,0,168)||
          !int(coverage?.matched_hours,0,coverage.eligible_hours)||!int(coverage?.unequal_hours,0,coverage.matched_hours)||
          !int(coverage?.unknown_hours,0,168)||!int(coverage?.withheld_hours,0,168)||
          coverage.matched_hours+coverage.unknown_hours+coverage.withheld_hours!==coverage.eligible_hours||
          !Object.hasOwn(descriptions,status)||(status==="compared"&&!Number.isFinite(data.change_percent))){
          throw Error("invalid weekly RF comparison");
        }
        const content=el("div");
        content.id="rf-week-comparison";
        const signed=value=>(value>0?"+":"")+String(value);
        const duration=value=>value===null?"미확인":value.toLocaleString("ko-KR")+" Radio·초";
        const row=(label,p)=>[label,kst(p.start)+" ~ "+kst(p.end)+" KST",
          duration(p.observed_radio_seconds),duration(p.congested_radio_seconds)];
        content.append(el("p",descriptions[status],"rf-note"),
          el("p","같은 시간대 "+coverage.matched_hours+"/"+coverage.eligible_hours+
            "시간 · 미측정 "+coverage.unknown_hours+" · 보류 "+coverage.withheld_hours+
            " · 관측량이 다른 시간 "+coverage.unequal_hours,"rf-note"));
        if(coverage.matched_hours>0){
          content.append(table(["기간","시간 범위 (종료 시각 제외)","관측 시간","혼잡 시간"],
            [row("이번 주",current),row("지난주",previous)],false));
        }
        if(status==="compared")content.append(el("p","혼잡 시간 증감 "+signed(data.change_percent)+"%"));
        if((status==="compared"||status==="zero_baseline")&&Number.isSafeInteger(data.delta_radio_seconds))
          content.append(el("p","혼잡 시간 차이 "+signed(data.delta_radio_seconds)+" Radio·초"));
        content.append(el("p","사용률 "+threshold+"% 이상인 관측 시간의 합입니다. 여러 Radio의 시간을 합산하며, 서비스 장애 시간은 아닙니다.","rf-note"));
        const absolute=window.AwqmUnified?.operatorAbsoluteKst;
        const dates=[current.start,current.end,previous.start,previous.end].map(t=>absolute?.(t));
        if(copyTextButton&&dates.every(Boolean)){
          const scope=state.band==="2.4GHz"?"2.4 GHz":"5 GHz";
          const copyLines=[
            "[AWQM] 주간 RF 혼잡 · 선택 그룹 · "+scope+" · "+(business?"평일 08:00~17:00 KST":"전체 시간 KST")+
              " · 사용률 "+threshold+"% 이상 (종료 시각 제외)",
            "이번 주 "+dates[0]+" ~ "+dates[1]+" · 혼잡 "+duration(current.congested_radio_seconds)+
              " / 관측 "+duration(current.observed_radio_seconds),
            "지난주 "+dates[2]+" ~ "+dates[3]+" · 혼잡 "+duration(previous.congested_radio_seconds)+
              " / 관측 "+duration(previous.observed_radio_seconds),
            "같은 시간대 "+coverage.matched_hours+"/"+coverage.eligible_hours+"시간 · 미측정 "+coverage.unknown_hours+
              " · 보류 "+coverage.withheld_hours+" · 관측량 불일치 "+coverage.unequal_hours,
            (status==="compared"?"증감 "+signed(data.change_percent)+"%":
              "증감률 보류: "+descriptions[status])+" · 서비스 장애 시간 아님",
          ].join("\n");
          content.append(copyTextButton("주간 핵심 5줄 복사",()=>copyLines,{
            hint:"현재 비교 범위의 수치만 복사합니다. 장비명·주소·원문은 제외합니다.",
            active:()=>content.isConnected&&active(),
          }));
        }
        return content;
      }
      function renderRecurrentAps(data,business){
        const {start,end,threshold,coverage,status,rows,candidate_count:count}=data||{};
        if(data?.tz!=="KST"||data.basis!=="affected_hours_and_radio_seconds"||data.business_hours!==business||
           !int(start,0,253402268400)||!int(end,1,253402268400)||end-start!==7*86400||
           !int(threshold,0,100)||!["capacity","partial_coverage","observed_coverage"].includes(status)||
           !int(coverage?.eligible_hours,0,168)||!int(coverage?.observed_hours,0,168)||
           !int(coverage?.unknown_hours,0,168)||!int(coverage?.withheld_hours,0,168)||
           coverage.observed_hours+coverage.unknown_hours+coverage.withheld_hours!==coverage.eligible_hours||
           !Array.isArray(rows)||rows.length>5||
           (status==="capacity"?(count!==null||rows.length!==0):(!int(count,rows.length,8192)||rows.length!==Math.min(count,5)))){
          throw Error("invalid recurrent RF ranking");
        }
        const result=el("div");
        result.id="rf-recurrent-aps";
        result.append(el("p",kst(start)+" ~ "+kst(end)+" KST (종료 시각 제외) · 사용률 "+threshold+"% 이상","rf-note"),
          el("p",coverage.observed_hours+"/"+coverage.eligible_hours+"시간 관측 · 미측정 "+
            coverage.unknown_hours+" · 보류 "+coverage.withheld_hours,"rf-note"));
        if(status==="capacity"){
          result.append(el("p","분석 한도를 넘겨 순위를 표시하지 않습니다.","rf-note"));
        }else{
          if(status==="partial_coverage")
            result.append(el("p","일부 시간대만 확인됐습니다. 미측정·보류 시간은 정상으로 보지 않습니다.","rf-note"));
          if(!rows.length)result.append(el("p","확인된 자료에서 두 시간대 이상 혼잡이 반복된 AP가 없습니다.","rf-note"));
          else {
            const shown=rows.map((row,index)=>{
              const limit=168*16384*3600;
              if(typeof row?.ap_name!=="string"||!row.ap_name.trim()||row.ap_name.length>128||
                !int(row.observed_hours,2,coverage.observed_hours)||!int(row.congested_hours,2,row.observed_hours)||
                !int(row.observed_radio_seconds,1,limit)||!int(row.congested_radio_seconds,1,row.observed_radio_seconds)||
                !int(row.latest_congested_hour,start,end-1))throw Error("invalid recurrent RF row");
              return [index+1,row.ap_name,row.congested_hours+"시간대 / "+row.observed_hours+"시간대 관측",
                row.congested_radio_seconds.toLocaleString("ko-KR")+" Radio·초",kst(row.latest_congested_hour)+" KST"];
            });
            result.append(table(["순위","AP","혼잡 시간대","혼잡 시간 합계","마지막 혼잡 시간대"],shown,false));
          }
        }
        result.append(el("p","AP 하나의 여러 Radio가 같은 시간대에 혼잡해도 시간대는 한 번만 셉니다. 혼잡 시간 합계는 여러 Radio의 관측 시간을 더한 값이며 서비스 장애 시간이 아닙니다.","rf-note"));
        return result;
      }
      async function readWeekly(mode){
        if(isExpired()||!root.isConnected||!weeklyGroup||weeklyButtons.some(button=>button.disabled))return;
        const business=weeklyBiz.checked, kind=weeklyKey, serial=++weeklySerial;
        const query=new URLSearchParams({group:weeklyGroup.group,band:state.band});
        if(business)query.set("biz_hours","1");
        const active=()=>!isExpired()&&root.isConnected&&weeklySerial===serial&&scopeKey(weeklyGroup)===kind;
        weeklyButtons.forEach(button=>{button.disabled=true;});
        weeklyOutput.replaceChildren();
        const endpoints={
          comparison:["/api/rf/weekly-comparison?","이번 주·지난주 RF 혼잡 비교"],
          recurrent:["/api/rf/recurrent-aps?","반복 혼잡 AP Top 5"],
          heatmap:["/api/rf/weekly-heatmap?","시간별 RF 요약"]
        };
        const [path,label]=endpoints[mode];
        weeklyStatus.textContent=label+" 조회 중입니다.";
        try{
          const result=await request(path+query);
          if(!active())return;
          if(mode!=="heatmap"){
            weeklyOutput.append(mode==="comparison"?renderWeekComparison(result,business,active):renderRecurrentAps(result,business));
            weeklyStatus.textContent=label+(business?" · 평일 08:00~17:00":"");
          }else{
            const parts=renderWeekly(result,business,{
              label:weeklyGroup.label||weeklyGroup.confirmed_label,band:state.band,active,
            });
            weeklyOutput.append(parts.scroll,parts.help,parts.png);
            weeklyStatus.textContent=parts.range+" · "+parts.coverage.observed_hours+"/"+parts.coverage.eligible_hours+
              "시간 관측"+(business?" · 평일 08:00~17:00":"");
          }
        }catch{
          if(active())weeklyStatus.textContent="이 그룹·대역에서 주간 요약을 조회할 수 없습니다.";
        }finally{
          if(active())weeklyButtons.forEach(button=>{button.disabled=false;});
        }
      }
      weeklyButton.onclick=()=>readWeekly("heatmap");
      weeklyCompare.onclick=()=>readWeekly("comparison");
      recurrentButton.onclick=()=>readWeekly("recurrent");

      const reasonMap = window.AwqmUnified?.radioReasonLabel || (c => c || "미확인");
      const presetLabels = {
        live: "실시간 (15분)",
        "1h": "1시간",
        "24h": "24시간",
        "7d": "7일",
        "30d": "30일",
        custom: "사용자 지정 (KST)",
      };
      const orderLabels = {max: "최대", mean: "평균", p95: "P95", current: "종료 시점 최근값"};

      function buildParams(extra = {}) {
        const q = new URLSearchParams({
          group: state.groupId,
          band: state.band || "5GHz",
          preset: state.preset || "24h",
          top: String(state.top || 10),
          order: state.order || "max",
          threshold: String(state.threshold ?? 75),
        });
        if (state.preset === "custom" && state.customStart != null && state.customEnd != null) {
          q.set("start", String(state.customStart));
          q.set("end", String(state.customEnd));
        }
        if (weeklyBiz.checked) q.set("biz_hours","1");
        if (state.controller) q.set("controller", state.controller);
        if (state.channel) q.set("channel", String(state.channel));
        for (const [k, v] of Object.entries(extra)) {
          if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
        }
        return q;
      }

      function renderRankingTable(rows, metricKey, title, peerLabel, threshold) {
        const sec = el("div", null, "rf-table-section");
        sec.append(el("h4", title + " (" + rows.length + "개)"));
        if (!rows.length) {
          sec.append(el("p", "선택한 조건에서 집계된 Radio 표본이 없습니다.", "rf-note"));
          return sec;
        }
        const headers = [
          "순위", "Radio", "표본 수", "종료 시점 최근값", "평균", "최대",
          "피크 시각(KST)", "당시 채널", peerLabel, "상대 시각(KST)",
          "P95", "피크 관측 WLC", "피크 출처", "상대 출처", "혼잡 지속(초)", "관측 가능(초)",
        ];
        const wrap = el("div", null, "table-wrap");
        const tbl = el("table");
        tbl.dataset.rfTable = metricKey;
        tbl.id = "rf-ranking-" + metricKey;
        // Keep exports in their original schema order. Display the exact
        // operator preset first; the remaining fields retain their old order.
        const basic = [0, 1, 3, 5, 10, 6, 7, 8, 11];
        const order = [...basic, ...headers.map((_,i)=>i).filter(i=>!basic.includes(i))];
        const details = [];
        const expandedMetrics = state.expandedRankingMetrics ??= new Set();
        const toggle = el("button", null, "rf-ranking-toggle");
        toggle.type = "button";
        toggle.dataset.rfDetailToggle = metricKey;
        toggle.setAttribute("aria-controls", tbl.id);
        function setDetailVisibility(expanded) {
          for (const cell of details) cell.hidden = !expanded;
          toggle.textContent = expanded ? "상세 7열 접기" : "상세 7열 보기";
          toggle.setAttribute("aria-label", title + " · " + toggle.textContent);
          toggle.setAttribute("aria-expanded", String(expanded));
        }
        toggle.addEventListener("click", () => {
          if (expandedMetrics.has(metricKey)) expandedMetrics.delete(metricKey);
          else expandedMetrics.add(metricKey);
          setDetailVisibility(expandedMetrics.has(metricKey));
        });
        const showThreshold = metricKey === "utilization" && Number.isFinite(threshold) &&
          threshold >= 0 && threshold <= 100;
        const controls = el("div", null, "rf-ranking-tools");
        controls.append(toggle);
        if (showThreshold) controls.append(el("small", "최대 사용률 막대 · 기준 " +
          fmtRfNum(threshold) + "% 이상은 혼잡 참고"));
        const thead = tbl.createTHead().insertRow();
        order.forEach((i, position) => {
          const th = el("th", headers[i]);
          th.scope = "col";
          th.dataset.rfFieldIndex = String(i);
          if (position >= basic.length) details.push(th);
          thead.append(th);
        });
        const tbody = tbl.createTBody();
        for (const row of rows) {
          const tr = tbody.insertRow();
          const m = row[metricKey] || {};
          const pk = m.peak || null;
          const peer = pk?.peer || null;
          const radioBtn = el("button", row.display_name || "Radio");
          radioBtn.type = "button";
          radioBtn.dataset.focusKey = (metricKey === "utilization" ? "rf-util-" : metricKey === "clients" ? "rf-client-" : "rf-interference-") + row.radio_token;
          radioBtn.addEventListener("click", () => callbacks.openRfRadio(state.groupId, row.radio_token, {
            band: state.band, preset: state.preset, start: state.customStart, end: state.customEnd, threshold: state.threshold,
          }));
          const vals = [
            String(row.rank), null,
            fmtRfNum(m.count),
            fmtRfNum(m.current),
            fmtRfNum(m.mean),
            fmtRfNum(m.max),
            pk?.at_kst || "미측정",
            pk?.channel == null ? "미측정" : String(pk.channel),
            fmtRfNum(peer?.value),
            peer?.at_kst || "미측정",
            fmtRfNum(m.p95),
            pk?.controller || "미측정",
            pk?.source_label || "미측정",
            peer?.source_label || "미측정",
            fmtRfNum(row.congested_seconds),
            fmtRfNum(row.observed_seconds),
          ];
          order.forEach((index, position) => {
            const cell = tr.insertCell();
            const value = vals[index];
            if(index===1)cell.append(radioBtn);
            else cell.textContent = value;
            if (position >= basic.length) details.push(cell);
            if (index !== 5 || !showThreshold || !Number.isFinite(m.max) || m.max < 0 || m.max > 100) return;
            const reached = m.max >= threshold;
            cell.dataset.rfThresholdState = reached ? "reached" : "below";
            const explanation = "최대 사용률 " + value + "% · 기준 " + fmtRfNum(threshold) +
              "% " + (reached ? "이상" : "미만") + " (관측 참고)";
            cell.title = explanation;
            cell.setAttribute("aria-label", explanation);
            const track = el("span", null, "rf-threshold-track");
            track.setAttribute("aria-hidden", "true");
            track.style.setProperty("--rf-value", m.max + "%");
            track.style.setProperty("--rf-threshold", threshold + "%");
            cell.append(track);
          });
        }
        setDetailVisibility(expandedMetrics.has(metricKey));
        wrap.append(tbl);
        sec.append(controls, wrap);
        return sec;
      }

      async function loadRankings(background = false) {
        if (isExpired() || !root.isConnected || !state.groupId) return;
        const group = (state.groupsData?.groups || []).find(g=>g.group===state.groupId);
        syncWeekly(group);
        const reqSeq = ++state.seq;
        const wantedGroup = state.groupId;
        root.dataset.rfLoading = "true";
        const resultsHost = root.querySelector(".rf-results-host");
        if (resultsHost) {
          resultsHost.setAttribute("aria-busy", "true");
          if (!background) resultsHost.replaceChildren(el("p", "선택한 클러스터 RF 순위를 조회하는 중…"));
        }
        try {
          const q = buildParams();
          const data = await request("/api/rf/rankings?" + q);
          // U01: discard stale or mismatched group responses deterministically
          if (isExpired() || !root.isConnected || reqSeq !== state.seq || data.group !== state.groupId || wantedGroup !== state.groupId) {
            return;
          }
          if(data.business_hours!==weeklyBiz.checked) throw Error("RF business hours scope mismatch");
          if (background && root.contains(document.activeElement)) return false;
          state.lastRanking = data;
          headStatus.textContent = data.label + " · " + data.band + " · " + (presetLabels[data.preset] || data.preset) + " · 해상도 " + (data.resolution || "raw");
          if (background && resultsHost) {
            const scroll = [...resultsHost.querySelectorAll(".table-wrap")].map(n => n.scrollLeft);
            resultsHost.replaceChildren(...renderResults(state.groupsData, data).childNodes);
            [...resultsHost.querySelectorAll(".table-wrap")].forEach((n,i)=>{n.scrollLeft=scroll[i]||0;});
          } else renderControlsAndResults(state.groupsData, data);
          return true;
        } catch (err) {
          if (isExpired() || !root.isConnected || reqSeq !== state.seq) return;
          if (background && resultsHost) {
            headStatus.textContent = "RF 갱신 지연 · 이전 관측 유지";
          } else if (resultsHost) {
            resultsHost.replaceChildren(el("p", err?.status === 400
              ? "조회 조건을 확인하세요 (다른 클러스터 WLC 또는 허용 범위를 벗어난 기간은 조회할 수 없습니다)."
              : "클러스터 RF 순위를 불러오지 못했습니다.", "notice"));
          }
        } finally {
          const host = root.querySelector(".rf-results-host");
          if (host && reqSeq === state.seq) host.setAttribute("aria-busy", "false");
          if (reqSeq === state.seq) root.dataset.rfLoading = "false";
        }
      }

      function renderGroupPicker(groupsData) {
        syncWeekly(null);
        const groups = groupsData.groups || [];
        headStatus.textContent = "확인된 클러스터 " + groups.length + "개 · 분석할 그룹을 선택하세요";
        const out = [
          el("p", "여러 클러스터가 독립 확인되었습니다. 서로 다른 클러스터를 자동 합산하지 않으며, 먼저 분석할 클러스터를 선택해야 합니다.", "rf-note"),
        ];
        const cards = el("div", null, "rf-cluster-cards");
        for (const g of groups) {
          const card = el("article", null, "rf-cluster-card");
          card.dataset.rfPickerGroup = g.group;
          const title = el("div", null, "rf-card-title");
          title.append(el("strong", g.label || g.confirmed_label));
          const badge = el("span", "확인 " + g.confirmed_members + "대 · 수집 " + g.observed_members + "/" + g.confirmed_members, "rf-badge");
          badge.dataset.tone = g.stale || g.observed_members < g.confirmed_members ? "warn" : "ok";
          title.append(badge);
          card.append(title);
          card.append(el("p", "멤버 WLC: " + (g.member_slots || []).join(", ") + " · 5 GHz 최대 사용률: " + (g.top_utilization ? g.top_utilization.max + "%" : "미측정") + " · 최대 단말: " + (g.top_clients ? g.top_clients.max + "대" : "미측정"), "rf-note"));
          const pick = el("button", "이 클러스터 분석 열기");
          pick.type = "button";
          pick.dataset.focusKey = "rf-select-" + g.group;
          pick.addEventListener("click", () => {
            state.groupId = g.group;
            state.controller = "";
            state.channel = "";
            callbacks.onStateChange?.();
            renderControlsAndResults(groupsData, null);
            loadRankings();
          });
          card.append(pick);
          cards.append(card);
        }
        out.push(cards);
        if (groupsData.unconfirmed_controllers?.length) {
          const ubox = el("div", null, "rf-unconfirmed-box");
          ubox.append(el("strong", "미확정 / 단독 WLC (" + groupsData.unconfirmed_controllers.length + "대 · 장애 확정 아님): "));
          ubox.append(document.createTextNode(groupsData.unconfirmed_controllers.map(u => u.slot + " (" + reasonMap(u.reason) + ")").join(" · ")));
          out.push(ubox);
        }
        body.replaceChildren(...out);
      }

      function renderControlsAndResults(groupsData, ranking) {
        const groups = groupsData?.groups || [];
        const activeGroup = groups.find(g => g.group === state.groupId) || null;
        syncWeekly(activeGroup);
        const bar = el("div", null, "rf-filter-bar");
        const workHours=el("input"),workHoursLabel=el("label","업무시간만 (평일 08:00~17:00 KST)");
        workHours.type="checkbox";workHours.id="rf-filter-business-hours";workHours.checked=weeklyBiz.checked;
        workHours.onchange=()=>changeBusinessHours(workHours.checked);
        workHoursLabel.append(workHours);bar.append(workHoursLabel);
        if(weeklyBiz.checked){
          const recheck=el("button","업무시간 순위 새로 조회");recheck.type="button";
          recheck.onclick=()=>{if(root.dataset.rfLoading!=="true")void loadRankings();};
          bar.append(recheck);
        }


        // 1. 그룹
        const gLabel = el("label", "그룹");
        const gSel = el("select");
        gSel.id = "rf-filter-group";
        gSel.setAttribute("aria-label", "RF 클러스터 그룹");
        for (const g of groups) gSel.append(new Option(g.label || g.confirmed_label, g.group));
        gSel.value = state.groupId;
        gSel.addEventListener("change", () => {
          state.groupId = gSel.value;
          state.controller = "";
          state.channel = "";
          callbacks.onStateChange?.();
          loadRankings();
        });
        gLabel.append(gSel);
        bar.append(gLabel);

        // 2. 대역
        const bLabel = el("label", "대역");
        const bSel = el("select");
        bSel.id = "rf-filter-band";
        bSel.setAttribute("aria-label", "RF 대역");
        for (const [val, txt] of [["5GHz", "5 GHz"], ["2.4GHz", "2.4 GHz"]]) bSel.append(new Option(txt, val));
        bSel.value = state.band;
        bSel.addEventListener("change", () => {
          state.band = bSel.value;
          state.channel = "";
          callbacks.onStateChange?.();
          loadRankings();
        });
        bLabel.append(bSel);
        bar.append(bLabel);

        // 3. 기간
        const pLabel = el("label", "기간");
        const pSel = el("select");
        pSel.id = "rf-filter-preset";
        pSel.setAttribute("aria-label", "RF 조회 기간");
        for (const [val, txt] of Object.entries(presetLabels)) pSel.append(new Option(txt, val));
        pSel.value = state.preset;
        pLabel.append(pSel);
        bar.append(pLabel);

        // 사용자 지정 KST 입력
        const customBox = el("div", null, "rf-custom-range");
        customBox.hidden = state.preset !== "custom";
        const sLbl = el("label", "시작 (KST)");
        const sIn = el("input");
        sIn.id = "rf-custom-start";
        sIn.type = "datetime-local";
        sIn.step = "60";
        const eLbl = el("label", "종료 (KST, 미포함)");
        const eIn = el("input");
        eIn.id = "rf-custom-end";
        eIn.type = "datetime-local";
        eIn.step = "60";
        const toKstInput = ts => new Date((ts + 32400) * 1000).toISOString().slice(0, 16);
        const nowSec = Math.floor(Date.now() / 1000);
        sIn.value = state.startInput || toKstInput((ranking?.start ?? (nowSec - 86400)));
        eIn.value = state.endInput || toKstInput((ranking?.end ?? nowSec));
        const applyCustom = el("button", "구간 적용");
        applyCustom.type = "button";
        applyCustom.id = "rf-custom-apply";
        applyCustom.addEventListener("click", () => {
          const st = Math.floor(Date.parse(sIn.value + ":00+09:00") / 1000);
          const en = Math.floor(Date.parse(eIn.value + ":00+09:00") / 1000);
          if (!Number.isSafeInteger(st) || !Number.isSafeInteger(en) || en <= st) {
            headStatus.textContent = "시작·종료 KST 시각을 올바르게 입력하세요.";
            return;
          }
          state.startInput = sIn.value;
          state.endInput = eIn.value;
          state.customStart = st;
          state.customEnd = en;
          callbacks.onStateChange?.();
          loadRankings();
        });
        sLbl.append(sIn);
        eLbl.append(eIn);
        customBox.append(sLbl, eLbl, applyCustom);
        bar.append(customBox);

        pSel.addEventListener("change", () => {
          state.preset = pSel.value;
          customBox.hidden = state.preset !== "custom";
          callbacks.onStateChange?.();
          if (state.preset !== "custom") loadRankings();
        });

        // 4. 하위 필터: Top N, 정렬, 멤버 WLC, 관측 채널
        const tLabel = el("label", "Top N");
        const tSel = el("select");
        tSel.id = "rf-filter-top";
        tSel.setAttribute("aria-label", "RF Top N");
        for (const n of [10, 20, 50, 100]) tSel.append(new Option("Top " + n, String(n)));
        tSel.value = String(state.top);
        tSel.addEventListener("change", () => {
          state.top = Number(tSel.value);
          callbacks.onStateChange?.();
          loadRankings();
        });
        tLabel.append(tSel);
        bar.append(tLabel);

        const oLabel = el("label", "기간 순위 정렬");
        const oSel = el("select");
        oSel.id = "rf-filter-order";
        oSel.setAttribute("aria-label", "RF 정렬 기준");
        for (const [val, txt] of Object.entries(orderLabels)) oSel.append(new Option(txt, val));
        oSel.value = state.order;
        oSel.addEventListener("change", () => {
          state.order = oSel.value;
          callbacks.onStateChange?.();
          loadRankings();
        });
        oLabel.append(oSel);
        bar.append(oLabel);

        const cLabel = el("label", "그룹 멤버 WLC");
        const cSel = el("select");
        cSel.id = "rf-filter-controller";
        cSel.setAttribute("aria-label", "RF 멤버 WLC");
        cSel.append(new Option("전체 멤버", ""));
        const memberSlots = ranking?.member_slots || activeGroup?.member_slots || [];
        for (const slot of memberSlots) cSel.append(new Option(slot, slot));
        cSel.value = memberSlots.includes(state.controller) ? state.controller : "";
        cSel.addEventListener("change", () => {
          state.controller = cSel.value;
          callbacks.onStateChange?.();
          loadRankings();
        });
        cLabel.append(cSel);
        bar.append(cLabel);

        const chLabel = el("label", "관측 채널");
        const chSel = el("select");
        chSel.id = "rf-filter-channel";
        chSel.setAttribute("aria-label", "RF 관측 채널");
        chSel.append(new Option("전체 채널", ""));
        const channels = ranking?.channels || [];
        for (const ch of channels) chSel.append(new Option("Ch " + ch, String(ch)));
        if (state.channel && !channels.map(String).includes(String(state.channel))) {
          chSel.append(new Option("Ch " + state.channel, String(state.channel)));
        }
        chSel.value = state.channel ? String(state.channel) : "";
        chSel.addEventListener("change", () => {
          state.channel = chSel.value;
          callbacks.onStateChange?.();
          loadRankings();
        });
        chLabel.append(chSel);
        bar.append(chLabel);

        if (groups.length >= 2) {
          const backBtn = el("button", "클러스터 목록");
          backBtn.type = "button";
          backBtn.id = "rf-back-picker";
          backBtn.addEventListener("click", () => {
            state.groupId = "";
            state.controller = "";
            state.channel = "";
            state.seq++;
            callbacks.onStateChange?.();
            renderGroupPicker(groupsData);
          });
          bar.append(backBtn);
        }

        body.replaceChildren(bar, renderResults(groupsData, ranking));
      }

      function renderResults(groupsData, ranking) {
        const resultsHost = el("div", null, "rf-results-host");
        if (ranking) {
          const cov = ranking.coverage || {};
          const gcp = ranking.group_client_peak || {};
          const strip = el("div", null, "rf-summary-strip");
          const addItem = (k, v) => {
            const box = el("div", null, "rf-summary-item");
            box.append(el("small", k), el("strong", v));
            strip.append(box);
          };
          addItem("확인 / 수집 WLC", "확인 " + (cov.members ?? 0) + "대 · 수집 " + (cov.observed_members ?? 0) + "/" + (cov.members ?? 0) + " (등록 전체 " + (cov.registered_controllers ?? cov.members ?? 0) + "대)");
          addItem("조회 구간 (KST · 종료 미포함)", (ranking.start_kst || "미확인") + " ~ " + (ranking.end_kst || "미확인") + " · " + (ranking.resolution || "raw"));
          let gcpText = "미측정";
          if (gcp.status === "complete" && gcp.max != null) {
            gcpText = gcp.max + "대 (" + (gcp.at_kst || "미확인") + " · " + gcp.observed_members + "/" + gcp.expected_members + " WLC)";
          } else if (gcp.partial_max != null) {
            gcpText = "부분 최대 " + gcp.partial_max + "대 (전체 미확정 · " + gcp.observed_members + "/" + gcp.expected_members + " WLC)";
          }
          addItem("그룹 동시 접속 피크 (M05)", gcpText);
          addItem("분석 Radio / 최근 확인", fmtRfNum(ranking.analyzed_radios) + "개 · " + (cov.last_confirmed_kst || "미확인") + " KST");
          resultsHost.append(strip);
          if(ranking.business_hours)resultsHost.append(el("p",
            "평일 08:00~17:00 KST 관측만 순위와 파일에 반영합니다 (최대 30일, 17:00 제외). 순위는 요청할 때 갱신됩니다.","rf-note"));

          if (cov.withhold_reasons?.length) {
            resultsHost.append(el("p", "결측·보류·주의 안내: " + cov.withhold_reasons.map(reasonMap).join(" · "), "rf-note"));
          }
          if (ranking.display_group_error) {
            resultsHost.append(el("p", "표시 그룹 설정 오류로 확인 클러스터 기본 이름만 표시합니다.", "rf-note"));
          }

          const expBar = el("div", null, "rf-export-bar");
          const expScope = el("select"), scopeLabel = el("label", "내보내기 범위 ");
          expScope.id="rf-export-scope";
          expScope.append(new Option("현재 필터 결과만","filtered"),
            new Option("전체 데이터 (선택 그룹·대역·기간)","all"));
          scopeLabel.append(expScope);
          const description=el("small",null,"rf-note");
          function updateDownloadScope(){
            const all=expScope.value==="all";
            const query=buildParams({scope:all?"all":"filtered",
              preset:"custom",start:ranking.start,end:ranking.end});
            if(all){query.delete("controller");query.delete("channel");}
            const files=[
              ["xlsx","Excel(.xlsx) 다운로드"],["csv","CSV 다운로드"],["html","HTML 보고서 다운로드"],
            ].map(([extension, label])=>{
              const link=el("a",label);
              link.id="rf-export-"+extension;
              link.href="/api/rf/export."+extension+"?"+query;
              link.download="awqm-cluster-rf-report."+extension;
              queueReportDownload(link);
              return link;
            });
            description.textContent=all?
              "선택 그룹·대역·기간은 유지하고 WLC·채널 및 Top 제한을 해제해 최대값 순으로 정렬합니다. 지표당 1,000행을 넘거나 조회 경계가 불완전하면 내보내지 않습니다.":
              "현재 WLC·채널·순위 조건과 화면에 표시된 절대 조회 시각을 유지합니다. 추가 장비 접속은 없습니다.";
            expBar.replaceChildren(scopeLabel,...files,description);
          }
          expScope.addEventListener("change",updateDownloadScope);
          updateDownloadScope();
          resultsHost.append(expBar);
          const placement=el("section",null,"rf-table-section");
          placement.append(el("h4","그룹 현재 채널 분포"),el("p","선택한 그룹·대역의 최근 유효 서비스 Radio (기간 및 채널 필터와 별도).","rf-note"));
          if(ranking.current_channels?.length){
            const list=el("ul",null,"ui-bars");
            const max=Math.max(...ranking.current_channels.map(item=>item.count));
            for(const item of ranking.current_channels){
              const li=el("li"),m=el("meter");m.min=0;m.max=max;m.value=item.count;
              m.setAttribute("aria-label","채널 "+item.channel+" Radio 개수");
              li.append(el("span","Ch "+item.channel),m,el("strong",item.count+"개"));list.append(li);
            }
            placement.append(list);
          }else placement.append(el("p","최근 확인된 채널 배치가 없습니다.","rf-note"));
          resultsHost.append(placement,el("p","간섭률은 보존 중인 유효 원본 표본만 집계합니다. 이전 기록에는 간섭률이 없을 수 있습니다."+
            (ranking.order==="p95"?" 간섭률은 최대 기준 순위이며 P95는 미제공입니다.":""),"rf-note"));

          resultsHost.append(
            renderRankingTable(ranking.utilization || [], "utilization", "채널 사용률(%) Top " + ranking.top, "상대 지표(단말 수)", ranking.threshold),
            renderRankingTable(ranking.clients || [], "clients",
              (ranking.order==="mean"?"평균 동시 단말 수(대)":"최대 동시 단말 수(대)") + " Top " + ranking.top,"상대 지표(사용률 %)"),
            renderRankingTable(ranking.interference || [],"interference","채널 간섭률(%) Top "+ranking.top,"상대 지표(미제공)")
          );
        } else {
          resultsHost.append(el("p", "선택한 클러스터 RF 순위를 조회하는 중…"));
        }
        return resultsHost;
      }

      function applyGroupsData(groupsData, allowCachedRanking) {
        state.groupsData = groupsData;
        const groups = groupsData.groups || [];
        if (!groups.length) {
          syncWeekly(null);
          headStatus.textContent = "확인된 클러스터 없음";
          const items = [el("p", "확인된 클러스터별 RF 그룹이 아직 없습니다. 2대 이상 WLC가 상호 CONNECTED 멤버십을 보고하면 자동으로 분리 생성됩니다.", "rf-note")];
          if (groupsData.unconfirmed_controllers?.length) {
            const ubox = el("div", null, "rf-unconfirmed-box");
            ubox.append(el("strong", "미확정 / 단독 WLC (" + groupsData.unconfirmed_controllers.length + "대): "));
            ubox.append(document.createTextNode(groupsData.unconfirmed_controllers.map(u => u.slot + " (" + reasonMap(u.reason) + ")").join(" · ")));
            items.push(ubox);
          }
          body.replaceChildren(...items);
          root.dataset.rfLoading = "false";
          return;
        }
        if (state.controller && !state.groupId) {
          const match = groups.find(g => (g.member_slots || []).includes(state.controller));
          if (match) state.groupId = match.group;
        }
        if (groups.length === 1 && !state.groupId) {
          state.groupId = groups[0].group;
        }
        if (state.groupId && !groups.some(g => g.group === state.groupId)) {
          state.groupId = groups.length === 1 ? groups[0].group : "";
          state.controller = "";
          state.channel = "";
        }
        if (!state.groupId) {
          renderGroupPicker(groupsData);
          root.dataset.rfLoading = "false";
        } else {
          const cached = state.lastRanking?.group===state.groupId&&
            state.lastRanking.business_hours===weeklyBiz.checked ? state.lastRanking : null;
          renderControlsAndResults(groupsData, cached);
          if (allowCachedRanking && cached) {
            root.dataset.rfLoading = "false";
          } else {
            loadRankings();
          }
        }
      }

      // Recheck publication through the group endpoint itself: the overview
      // can be stale while observations stay open. Only data changes repaint.
      const groupShape = data => JSON.stringify((data?.groups || []).map(g => [
        g.group,g.label,g.confirmed_label,g.member_slots,g.display_group_applied
      ]));
      let lastChecked = -Infinity, refreshing = false;
      async function refreshData(initial = false) {
        if (isExpired() || !root.isConnected || refreshing ||
            (!initial && (weeklyBiz.checked || root.dataset.rfLoading === "true" ||
              root.contains(document.activeElement) || Date.now() - lastChecked < 15000))) return;
        lastChecked = Date.now();
        refreshing = true;
        const seq = state.seq;
        try {
          const data = await request("/api/rf/groups");
          if (isExpired() || !root.isConnected || seq !== state.seq ||
              (!initial && root.contains(document.activeElement))) return;
          const publication = data.published_at ?? null;
          const sameShape = groupShape(state.groupsData) === groupShape(data);
          if (!initial && state.groupsData && sameShape &&
              state.lastPublishedAt === publication) return;
          state.fetchedAt = Date.now();
          if (!initial && state.groupId && sameShape && body.querySelector(".rf-results-host")) {
            state.groupsData = data;
            if (await loadRankings(true)) state.lastPublishedAt = publication;
          } else {
            state.lastPublishedAt = publication;
            applyGroupsData(data,initial && state.lastRanking?.published_at === publication);
          }
        } catch (err) {
          if (isExpired() || !root.isConnected || seq !== state.seq) return;
          headStatus.textContent = initial ? "조회 실패" : "RF 갱신 지연 · 이전 관측 유지";
          if (initial) body.replaceChildren(el("p", "클러스터별 RF 그룹 목록을 불러오지 못했습니다.", "rf-note"));
        } finally {
          refreshing = false;
          if (initial && seq === state.seq) root.dataset.rfLoading = "false";
        }
      }
      root.refreshData = () => refreshData();
      queueMicrotask(() => refreshData(true));
      return root;
    }

    return {
      clusterPanel,
      associationPanel,
      cl02HistoryPanel,
      selectedHistoryPanel,
      operationsPanel,
      selectedHistoryCapacityPanel,
      maintenancePanel,
      rfClusterWorkspace,
      drawRfDualTrackChart
    };
  }

  return {createPanels};
})();
