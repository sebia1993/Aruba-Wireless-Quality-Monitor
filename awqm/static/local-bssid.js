"use strict";
(() => {
  const dialog = document.getElementById("bssid-compare");
  if (!dialog) return;
  const form = document.getElementById("bssid-form"), field = form.elements;
  const context = document.getElementById("bssid-context"), status = document.getElementById("bssid-status");
  const result = document.getElementById("bssid-result");
  let radio = null, controller = null;

  function clearResults() {
    controller?.abort();
    controller = null;
    status.textContent = "";
    result.replaceChildren();
  }
  function clear() {
    clearResults();
    form.reset();
    field.secondary.disabled = false;
    radio = null;
    context.textContent = "";
  }
  function close() {
    if (dialog.open) dialog.close();
    clear();
  }
  function button(row) {
    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.textContent = "외부 AP 영향 후보 대조";
    trigger.addEventListener("click", () => {
      clear();
      radio = row || null;
      if (radio) {
        field.ap_name.value = radio.ap_name;
        field.band.value = radio.band;
        field.channel.value = radio.channel ?? "";
        context.textContent = [radio.controller, radio.ap_name, radio.band,
          "사용률 " + (radio.utilization == null ? "미측정" : radio.utilization + "%"),
          "간섭률 " + (radio.interference == null ? "미측정" : radio.interference + "%"),
          radio.observed_at ? new Date(radio.observed_at * 1000).toLocaleString("ko-KR",{timeZone:"Asia/Seoul"}) + " KST" : "관측 시각 미확인"
        ].join(" · ");
      } else {
        context.textContent = "점검할 Radio의 운용 채널을 입력하세요. Radio 상세에서 열면 사용률과 관측 시각도 함께 확인할 수 있습니다.";
      }
      for (const name of ["ap_name", "band", "channel"]) field[name].disabled = Boolean(radio && field[name].value);
      field.secondary.disabled = true;
      dialog.showModal();
    });
    return trigger;
  }
  field.width.addEventListener("change", () => {
    field.secondary.disabled = field.width.value !== "40";
    if (field.secondary.disabled) field.secondary.value = "";
  });
  form.addEventListener("input", clearResults);
  dialog.addEventListener("cancel", clear);
  dialog.addEventListener("close", () => { if (!dialog.open) clear(); });
  document.getElementById("bssid-close").addEventListener("click", close);
  window.addEventListener("pagehide", close);

  form.addEventListener("submit", async event => {
    event.preventDefault();
    clearResults();
    const token = new URLSearchParams(location.hash.slice(1)).get("settings");
    if (!token) { status.textContent = "현재 PC의 AWQM에서 화면을 다시 여세요."; return; }
    const request = new AbortController();
    controller = request;
    status.textContent = "관리 BSSID와 채널 중첩을 대조하는 중입니다.";
    const data = {
      ap_name:field.ap_name.value.trim(), band:field.band.value, channel:Number(field.channel.value),
      width:field.width.value ? Number(field.width.value) : null, secondary:field.secondary.value || null,
      capture:field.capture.value, managed:field.managed.value
    };
    try {
      const response = await fetch("/api/desktop/external-bssid", {method:"POST",cache:"no-store",signal:request.signal,
        headers:{"Content-Type":"application/json","X-AWQM-Settings":token},body:JSON.stringify(data)});
      const body = await response.json();
      if (controller !== request || !dialog.open) return;
      if (!response.ok) throw Error(body.error || "조회 결과를 확인하세요.");
      const scannedAt = field.seen_at.value ? Date.parse(field.seen_at.value + "+09:00") / 1000 : null;
      const delta = scannedAt && radio?.observed_at ? Math.abs(scannedAt - radio.observed_at) : null;
      const timing = delta === null ? "관측 시각 대조 전" :
        delta <= 90 ? "입력한 주변 AP 조회 시각과 Radio 관측 간격 " + Math.round(delta) + "초" :
        "조회 시각 차이 " + Math.round(delta) + "초 · 혼잡 시점과 분리해 채널 중첩만 참고하세요";
      status.textContent = timing + " · 후보 " + body.candidate_count + "개 중 " + body.candidates.length +
        "개 표시 · 관리 BSSID 대조 " + body.inventory_wlcs + "개 WLC / " + body.cached_bssids + "개 · 직접 입력 " + body.supplied_bssids + "개.";
      const note = document.createElement("p");
      note.textContent = "동일·중첩 채널에서 탐지한 BSSID입니다. 신호와 수신 이력만으로 개별 AP의 점유율이나 원인 여부는 판정할 수 없습니다.";
      result.append(note);
      const summary = body.summary;
      const exclusions = document.createElement("p");
      exclusions.textContent = "관리 대상 제외 " + summary.managed + "개 · 분류 미확인 " + summary.unknown_class +
        "개 · 채널 범위 미확인 " + summary.unknown_geometry + "개 · 현재 SNR 미측정 " + summary.no_current_snr + "개.";
      result.append(exclusions);
      if (!body.candidates.length) return;
      const table = document.createElement("table");
      const header = table.createTHead().insertRow();
      for (const title of ["BSSID","SSID","장비 분류","주 채널 / 폭","채널 관계","현재 / 평균 SNR (dB)","최근 수신 (tick)"]) {
        const th = document.createElement("th"); th.textContent = title; header.append(th);
      }
      const rows = table.createTBody();
      for (const item of body.candidates) {
        const lastFrame = item.idle_ticks == null ? "최근 수신 시점 미확인" :
          item.idle_ticks === "0" ? "현재 관측 틱에 수신" :
          "직전 프레임 " + item.idle_ticks + "틱 전 · 탐지시점 불확실";
        const cells = [item.bssid, item.essid || "(숨김)", item.ap_type, item.channel + " / " + item.width_mhz + " MHz",
          item.relationship === "same_primary" ? "동일 주 채널" : "점유 대역 중첩",
          (item.curr_snr ?? "—") + " / " + (item.avg_snr ?? "—"), lastFrame];
        const tr = rows.insertRow();
        for (const text of cells) tr.insertCell().textContent = String(text);
      }
      result.append(table);
    } catch (error) {
      if (controller === request && dialog.open) status.textContent = error.message || "후보를 조회할 수 없습니다.";
    }
  });
  window.awqmBssidCompare = {button, close};
})();
