"use strict";
const $ = id => document.getElementById(id);
const token = new URLSearchParams(location.hash.slice(1)).get("settings");
const unifiedShell = document.body.dataset.host === "desktop";
let settingsDefaultChosen=false;
let snapshot = null, selected = null, page = 0, view = "settings", currentTab = "devices", busy = false, loading = false, sequence = 0, alertsEdited = false, searchQuery = "";
const observationFilters = createObservationFilters(() => { page = 0; refresh(); });
let scopeKey = null, displayedRequest = null, observationMessage = "", bssOwner = null;
const searchSources = {
  AP: ["show ap database long", "show ap active details"],
  Radio: ["show ap radio-summary", "show ap active details"],
  "SSID / BSSID": ["show ap bss-table", "show ap association"]
};
const searchable = Object.keys(searchSources);
const headings = {overview:"현황",settings:"장비 설정",observations:"실시간 관측",operations:"운영 설정"};
let edited = false, displayedConfig = "", displayedRevision = null, pollTimer, auditIncomplete=false;
let desktopStopping = false;
let alertReadRevision = 0, pendingAlertValue = null;
const alertUnconfirmed = "저장 확인 불가 · 현재 알림 상태를 다시 확인하고 있습니다.";
let initialOperatorLocal = null;
function publishOperatorLocal(value) {
  if (!unifiedShell) return;
  if (window.awqmOperatorLocalCollection) window.awqmOperatorLocalCollection(value);
  else initialOperatorLocal = value;
}
if (unifiedShell) window.awqmTakeInitialLocalCollection = () => {
  const current = initialOperatorLocal;
  initialOperatorLocal = null;
  return current;
};
let firstSetup = false, wizardStep = 1, checkingAddresses = false;
let wizardReview = null, wizardGeneration = 0, wizardCancel = null;
let appendReview = null, appendGeneration = 0, appendVisible = false;
let registrationReceipt = null, attentionOnly = false;
function wizardVisible() {
  return firstSetup && view === "settings" && currentTab === "devices";
}
const testLabels = {
  untested: "미연결", pending: "연결 대기", testing: "연결 확인 중", success: "연결 성공",
  unreachable: "응답 없음", auth_failed: "인증 실패", key_changed: "SSH 키 변경",
  role_held: "장비 역할 확인 필요",
  ssh_algorithm_incompatible: "SSH 알고리즘 불일치", close_failed: "세션 격리 (종료 실패)",
  failed: "연결 실패", skipped: "연결 보류", auth_blocked: "공통 계정 확인 대기"
};
function renderLocalPeriods(){
  const list=$("local-period-rows");
  if(!snapshot||!list)return;
  $("local-period-preview").textContent="저장된 기본 간격 "+snapshot.interval+"초 · 시간대별 적용 간격은 수집 주기에서 확인하세요.";
  const labels={scheduled:"예정",waiting:"연결 대기",cpu_protection:"CPU 보호",budget_deferred:"시간 한도",
    paused:"일시중지",disabled:"미수집",representative_only:"대표 WLC 아님"};
  const focus=snapshot.focus_periods||{active:0,seconds:null};
  const detailRows=snapshot.core_only ? [] : [
    {label:"단말 상세",command:"show ap debug client-table",seconds:focus.seconds,condition:"focus"},
    {label:"인접 외부 AP",command:"show ap arm neighbors",seconds:null,condition:"neighbor"}
  ];
  const rows=[...(snapshot.command_periods||[]),...(snapshot.supplemental_periods||[]),...detailRows];
  list.replaceChildren(...rows.map(row=>{
    const tr=el("tr"), factor=Number.isInteger(row.factor)?row.factor:null;
    const seconds=row.seconds==null?"주기 미확인":row.seconds+"초";
    let basis=factor===null?"독립 주기 · WLC별 끄면 미수집":"기본 × "+factor;
    if(row.condition==="cluster_member")basis="등록 WLC · 안정화/보호 조건";
    if(row.condition==="representative")basis="대표 WLC · CPU·시간 예산";
    if(row.condition==="focus")basis=focus.seconds==null?"비활성 · 로컬 수집 상태와 설정 확인":
      (focus.active?("집중 관측 "+focus.active+" AP · CPU·시간 한도 적용"):"대기 · 지정 AP 0대");
    if(row.condition==="neighbor")basis="RF 수집 조건 충족 시 자동 조회 · AP 집중 관측과 별도";
    const state=el("td",basis);
    if(row.controllers?.length){
      const d=el("details");d.append(el("summary","WLC별 유효 주기·상태"));
      for(const w of row.controllers)d.append(el("div",w.id+" · "+w.effective_seconds+"초 · "+(labels[w.status]||w.status)));
      state.append(d);
    }
    tr.append(el("th",row.label),el("td",row.command),el("td",seconds),
      state);
    tr.firstElementChild.scope="row";return tr;
  }));
}
function status(message) { if(!desktopStopping)$("notice").textContent = message; }
function el(tag, value) {const node=document.createElement(tag);if(value!==undefined)node.textContent=String(value??"—");return node;}
function deviceName(slot) {
  const name = slot.hostname_status === "key_changed" ? null : slot.hostname;
  return (name || "이름 미확인") + " (" + slot.profile.host + ")";
}
function identityStatus(slot) {
  if (slot.hostname_status === "key_changed") return "SSH 키 변경 · 비밀번호 전송 전 연결 중단";
  const states = {
    confirmed: "이름 확인됨", cached: "저장된 이름",
    permission_denied: "호스트네임 조회 실패 · 권한 부족",
    unsupported: "호스트네임 조회 실패 · 명령 미지원",
    parse_error: "호스트네임 조회 실패 · 응답 형식 미확인",
    transport_error: "호스트네임 조회 실패 · CLI 응답 미수신",
    stream_error: "호스트네임 조회 실패 · 응답 크기 또는 인코딩 확인",
    save_failed: "호스트네임 저장 실패"
  };
  const status = states[slot.hostname_status] || "이름 미확인";
  return slot.hostname && slot.hostname_checked_at
    ? status + " · 마지막 확인 " + new Date(slot.hostname_checked_at * 1000).toLocaleString("ko-KR")
    : status;
}
function syncDeviceMenus() {
  const names = snapshot.slots.map(deviceName);
  for (const select of [$("slot"), $("observed-slot"), $("collection-slot"), $("wlc-exception-slot")].filter(Boolean)) {
    const devices=select.id==="collection-slot"?collectionSlots():snapshot.slots;
    const labels = select.id === "collection-slot" ? devices.map(targetCaption) : names;
    if (!devices.length) {
      if (select.value !== "" || select.options.length !== 1 || select.options[0].text !== "등록된 장비 없음") {
        select.replaceChildren(new Option("등록된 장비 없음", ""));
      }
    } else if (select.options.length !== devices.length || devices.some((s, i) =>
      select.options[i].value !== s.id || select.options[i].text !== labels[i])) {
      const options = document.createDocumentFragment();
      devices.forEach((s, i) => options.append(new Option(labels[i], s.id)));
      select.replaceChildren(options);
    }
    select.value = selected || "";
    select.disabled = busy || !devices.length;
  }
}
// Start and polling share a URL, but an ordinary successful read does not
// mean the failed start succeeded. Keep only the server's safe display fields.
const collectionStarts = new Set(["header_start", "start_with_session_password", "start_all", "start_selected"]);
const desktopFailureCodes = new Set([
  "storage_locked", "storage_permission_denied", "storage_sqlite_error", "storage_io_error",
  "storage_path_rejected", "storage_config_invalid", "storage_open_failed", "storage_check_timeout",
  "storage_recovery_conflict", "storage_cluster_aliases_invalid", "maintenance_state_invalid", "maintenance_state_unwritable",
  "database_integrity_failed", "future_database_schema", "disk_protection",
  "profile_db_unavailable", "dpapi_unavailable", "observation_integrity_failed", "desktop_operation_unavailable"
]);
let startFailure = "", readFailure = "";
function desktopFailureText(value) {
  if (value?.error === "too_many_connections")
    return "로컬 연결이 많습니다. 사용하지 않는 AWQM 탭을 닫고 다시 시도하세요. (too_many_connections)";
  if (value?.reason === "session_closed") return "로컬 세션이 종료되었습니다. Windows AWQM에서 다시 여세요.";
  if (!desktopFailureCodes.has(value?.reason)) return "로컬 AWQM에서 요청을 처리할 수 없습니다. (HTTP 503)";
  const message = typeof value.error === "string" && value.error.length <= 240 && /[가-힣]/.test(value.error)
    ? value.error : "로컬 AWQM 상태를 확인하세요.";
  return value.reason==="disk_protection"?message:message + " (" + value.reason + ")";
}
function renderStorageWarning(overviewStorage) {
  const storage = snapshot?.history_storage ?? overviewStorage;
  const suspended = storage?.suspended === true;
  let text = "";
  if (suspended) {
    const cause = storage.failure?.reason==="storage_locked" ? "마지막 시도 당시 진단 DB 잠금" :
      storage.failure ? desktopFailureText(storage.failure) : startFailure ||
      (storage.reason === "disk_low" ? "마지막 시도 당시 디스크 여유 공간 부족" : "저장소 쓰기·접근 확인 필요");
    text = (startFailure ? "정기 수집 시작 실패 · " : "") + "이력 저장 일시 중단 · " + cause + " · 마지막 관측은 참고용입니다.";
  } else if (startFailure) text = "정기 수집 시작 실패 · " + startFailure;
  else if (readFailure) text = "장비 상태 조회 실패 · " + readFailure;
  else if (["maintenance_state_invalid", "maintenance_state_unwritable"].includes(storage?.warning?.reason))
    text = "이력 저장 보호 · " + desktopFailureText(storage.warning);
  if (desktopStopping || view === "expired" || view === "noc" || snapshot?.handoff_pending) text = "";
  const observation = view === "observations";
  for (const [id, visible] of [["operator-history-storage-warning", !observation], ["observation-storage-warning", observation]]) {
    const warning = $(id);
    if (!warning) continue;
    const message = visible ? text : "";
    if (warning.textContent !== message) warning.textContent = message;
    warning.hidden = !message;
  }
}
async function api(data, client=false, signal) {
  window.AwqmUnified.assertDesktopRunning();
  if(!token) throw Object.assign(Error("Windows AWQM에서 웹 화면을 다시 여세요."), {sessionClosed:true});
  if((collectionStarts.has(data.action)||["stop_all","header_stop_one","pause_wlc","resume_wlc"].includes(data.action))&&
     collectionScope()?.primary==="unresolved")throw Error("저장된 조회 범위를 확인한 뒤 다시 시도하세요.");
  if(view==="overview"&&["test_one","retry_collection","collection_focus","pause_wlc","resume_wlc","header_stop_one"].includes(data.action)){
    const scope=collectionScope();
    if(scope&&!collectionSlots().some(slot=>slot.id===data.id))throw Error("선택 범위의 장비를 다시 확인하세요.");
    if(scope)data={...data,collection_scope:scope};
  }
  let type = "application/json", body = JSON.stringify(data);
  if (data.action === "configure" && new TextEncoder().encode(body).length > 32768) {
    const {hosts, ...header} = data;
    type = "application/x-ndjson";
    body = [JSON.stringify(header), ...hosts.map(host => JSON.stringify(host))].join("\n");
  }
  const send=async signal=>{
    let response, value;
    try {
      response=await fetch(client?"/api/desktop/clients":"/api/desktop/devices",{method:"POST",cache:"no-store",signal,
        headers:{"Content-Type":type,"X-AWQM-Settings":token},body}).then(window.AwqmUnified.inspectDesktopResponse);
      value=await response.json();
    }catch(error){
      if(data.action==="commit_device_registration"&&!error.desktopShutdown&&!error.sessionClosed)
        throw Error("저장 확정 여부를 확인할 수 없습니다. 다시 저장하기 전에 최신 장비 목록을 확인하세요.");
      if(data.action==="start_selected"&&!error.desktopShutdown&&!error.sessionClosed)
        throw Object.assign(Error("정기 수집 접수 여부를 확인하고 있습니다."),{unconfirmed:true});
      throw error;
    }
    const starting = !client && collectionStarts.has(data.action);
    if(data.action==="start_selected"&&![401,403].includes(response.status)&&
        (!value||typeof value!=="object"||(response.status>=500&&!value.reason)))
      throw Object.assign(Error("정기 수집 접수 여부를 확인하고 있습니다."),{unconfirmed:true});
    if(!response.ok) {
      value=value||{};
      const sessionClosed = response.status === 401 || response.status === 403 || value.reason === "session_closed";
      // A table integrity warning belongs to the selected filter, not the collector.
      const statusRead = !client && ["read", "search"].includes(data.action) && value.reason !== "observation_integrity_failed";
      const unavailable = response.status === 503 && (starting || statusRead);
      let message = unavailable ? desktopFailureText(value) : value.error || "조회 실패";
      const startRejected = starting && unavailable && !sessionClosed;
      if (startRejected) {
        startFailure = message;
        status("");
        renderStorageWarning();
        const banner = $(view === "observations" ? "observation-storage-warning" : "operator-history-storage-warning");
        if (banner && !banner.hidden) banner.scrollIntoView({block:"nearest"});
      }
      throw Object.assign(Error(message), {sessionClosed, unavailable,
        alertRejected: data.action === "alerts" && typeof value.error === "string" && !!value.error.trim(),
        startReported: startRejected});
    }
    if (starting && value?.ok && value.start_state !== "all_paused") startFailure = "";
    if(value?.audit_recorded===false)auditIncomplete=true;
    return value;
  };
  // These are read actions carried in POST envelopes. Mutation handling is unchanged.
  // A read started before an alert write cannot confirm that write.
  if(["read","search"].includes(data.action))return window.AwqmUnified.guardRead("devices:"+alertReadRevision+":"+body,send);
  const writes=data.action.startsWith("set_")||["configure","remove","raw_history_days",
    "restore_observation_columns","commit_device_registration"].includes(data.action);
  return writes?window.AwqmUnified.trackDesktopWrite(data.action,send):send(signal);
}
function active() {return snapshot?.slots.find(s=>s.id===selected);}
function show(name) {
  if (unifiedShell && window.awqmNavigate) { window.awqmNavigate(name); return; }
  showDevicePanel(name);
}
function syncSettingsVisibility(tab = currentTab) {
  const hasSlots = Boolean(snapshot?.slots?.length);
  if(!hasSlots)settingsDefaultChosen=appendVisible=false;
  if(unifiedShell&&view==="settings"&&tab==="devices"&&hasSlots&&!settingsDefaultChosen){
    settingsDefaultChosen=true;
    const target=snapshot.slots.find(needsRegistrationAttention)||snapshot.slots[0];
    if(target)selected=target.id;
  }
  // In the unified Desktop settings, registered devices precede the forms.
  // Move the existing node (including its current focus and handlers) once.
  if (unifiedShell && !$("device-configuration").dataset.listFirst) {
    $("first-controller-wizard").after($("device-health"));
    const health=$("device-health"),layout=el("div");layout.className="settings-device-layout";
    const list=health.querySelector(".table-wrap"),detail=el("section");detail.className="settings-device-detail";
    const back=el("button","장비 목록으로");back.type="button";back.className="settings-device-back";
    let previousScroll=0;
    layout.addEventListener("awqm-detail",()=>{previousScroll=window.scrollY;layout.dataset.narrowDetail="true";});
    back.onclick=()=>{
      delete layout.dataset.narrowDetail;
      const current=[...list.querySelectorAll(".settings-device-choice")].find(node=>node.dataset.settingDeviceId===selected);
      current?.focus({preventScroll:true});requestAnimationFrame(()=>window.scrollTo(0,previousScroll));
    };
    detail.setAttribute("aria-label","선택 장비 상세");
    const heading=el("h4","선택 장비 상세");heading.id="settings-device-selected-title";heading.tabIndex=-1;
    const reason=el("p");reason.id="settings-device-selected-reason";reason.setAttribute("aria-live","polite");
    const next=el("p");next.id="settings-device-selected-next";
    // Existing control nodes stay intact: no duplicate handlers, ACLs or commands.
    detail.append(back,heading,reason,next,$("review-account-options"),health.querySelector(":scope > .actions"),$("wlc-connection-checks"));
    layout.append(list,detail);health.append(layout);
    $("device-configuration").dataset.listFirst = "true";
  }
  if($("settings-device-extras"))$("settings-device-extras").hidden=!hasSlots;
  $("account-inputs").hidden = appendVisible;
  $("host-inputs").hidden = appendVisible;
  $("device-health").hidden = !hasSlots;
  $("append-device-inputs").hidden = !hasSlots || wizardVisible() || !appendVisible;
  $("registration-complete").hidden = !hasSlots || !registrationReceipt || appendVisible ||
    registrationReceipt.revision!==snapshot.observation_scope_revision;
  $("shared-account-scope").hidden = !hasSlots;
  $("show-append").setAttribute("aria-expanded",String(appendVisible));
  $("show-append").textContent=appendVisible?"장비 추가 닫기":"장비 추가";
  if ($("wlc-exception-panel")) $("wlc-exception-panel").hidden = !hasSlots || (unifiedShell && tab !== "devices" && tab !== "account");
  renderFirstSetup();
}
function setCommandBrowser(open) {
  $("command-browser").setAttribute("aria-expanded",String(open));
  $("observations").hidden=!open;
  if(open)render();
  else {
    $("readings").replaceChildren();
    $("source-results").replaceChildren();
    $("source-diagnostics-panel").open=false;
  }
}
$("command-browser").addEventListener("click",()=>setCommandBrowser($("observations").hidden));
function showDevicePanel(name, tab = "devices") {
  if(view === "observations" && name !== view) window.localCapture?.clear();
  if(unifiedShell && (name !== "settings" || tab !== "devices")){
    if(wizardVisible())clearWizardReview(true);
    if(view==="settings"&&currentTab==="devices"){clearAppendReview(true);$("append-device-password").value="";}
  }
  if(name!=="overview"){
    $("overview-device-control").open=false;
    delete $("overview-device-control").dataset.autoOpened;
    closeSelectedRetry();
    selectionInitialized=false;
    closeStartPrompt();
    selectedStarts.clear();
  }
  if(name==="expired"&&snapshot)discardSession();
  view=name;
  currentTab=tab;
  for(const key of Object.keys(headings)) $(key).hidden=key!==name;
  $("command-browser").hidden=!unifiedShell||name!=="observations";
  if(unifiedShell) {
    if(name!=="observations")setCommandBrowser(false);
    else $("observations").hidden=$("command-browser").getAttribute("aria-expanded")!=="true";
  }
  renderStorageWarning();
  const settings = name === "settings";
  const legacy = name === "operations";
  $("settings").hidden = !settings || !["devices", "account"].includes(tab);
  $("device-configuration").hidden = false;
  $("group-panel").hidden = !(settings && tab === "devices" && snapshot?.slots.length);
  syncSettingsVisibility(tab);
  if(unifiedShell&&snapshot&&(name==="overview"||(settings&&tab==="devices"))){
    syncDeviceMenus();renderControls();renderTestResults();
  }
  $("operations").hidden = !legacy && !(settings && ["devices", "collection", "quality", "advanced", "data"].includes(tab));
  $("collection-settings").hidden = !legacy && tab !== "collection";
  $("alerts-settings").hidden = !legacy && tab !== "quality";
  $("data-settings").hidden = !legacy && tab !== "data";
  if(unifiedShell){
    const id="data-settings", wrapperId="settings-storage-details", label="저장 공간·보존 기간·날짜별 이력 삭제";
      const panel=$(id);let wrapper=$(wrapperId);
      if(!wrapper){wrapper=el("details");wrapper.id=wrapperId;wrapper.className="settings-secondary-disclosure";
        wrapper.append(el("summary",label));panel.before(wrapper);wrapper.append(panel);}
      wrapper.hidden=panel.hidden;
    if(wrapper.hidden)wrapper.open=false;
  }
  if(unifiedShell&&(name!=="settings"||tab!=="devices")){
    const layout=document.querySelector(".settings-device-layout");if(layout)delete layout.dataset.narrowDetail;
  }
  if (settings && tab === "devices") groupEditor.sync();
  siteEditor.sync();
  if (!unifiedShell) $("heading").textContent=headings[name];
  if (!unifiedShell) for(const b of $("device-nav").querySelectorAll("[data-view]")) {
    if(b.dataset.view===name)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
  }
  if(name==="settings" && snapshot && !snapshot.slots.length)status("");
  renderSettingsDraft();
  if(name==="observations" && !busy)refresh();
}
function hostLines() {
  return $("hosts").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
}
function fill() {
  displayedRevision = snapshot.observation_scope_revision;
  const account = snapshot.account;
  $("username").value = account.username || "";
  $("password").value = "";
  $("remember").checked = account.remember;
  $("credential-note").textContent = account.has_password
    ? (account.remember ? "이 Windows 계정에 공통 비밀번호를 암호화해 저장했습니다." : "AWQM을 종료하면 입력한 비밀번호를 지웁니다.")
    : "모든 WLC에 사용할 비밀번호를 입력하세요. 저장을 선택하지 않으면 AWQM을 종료할 때 지웁니다.";
  $("hosts").value = snapshot.slots.filter(s => s.profile).map(s => s.profile.host).join("\n");
  edited = false;
}
function resetSearch() {searchQuery="";$("observation-query").value="";page=0;}
function select(id) {
  if(unifiedShell&&view==="settings"&&currentTab==="devices")settingsDefaultChosen=true;
  bssOwner=null;
  if(id !== selected) window.localCapture?.clear();
  resetSearch();selected=id;render();refresh();
}
function focusDeviceDetail(){
  const title=$("settings-device-selected-title")||$("slot");
  const layout=title.closest(".settings-device-layout");
  if(layout&&!layout.dataset.narrowDetail&&matchMedia("(max-width:850px)").matches)
    layout.dispatchEvent(new Event("awqm-detail"));
  title.focus({preventScroll:true});
  (title.closest(".settings-device-detail")||title).scrollIntoView({block:"start"});
}
function selectDeviceDetail(id){
  select(id);
  focusDeviceDetail();
}
function collectConfiguration() {
  const username = $("username").value.trim(), password = $("password").value, hosts = hostLines();
  if (!username || (!password && !(snapshot.account.has_password && username === snapshot.account.username)))
    throw Error("공통 조회 계정명과 비밀번호를 입력하세요.");
  if (new Set(hosts).size !== hosts.length) throw Error("중복된 관리 IP가 있습니다.");
  return {action:"configure", username, password, remember:$("remember").checked, hosts, revision:displayedRevision};
}
function renderFirstSetup() {
  const wizard = $("first-controller-wizard");
  const visible = wizardVisible();
  wizard.hidden = !visible;
  $("wizard-actions").hidden = !visible;
  $("manual-device-actions").hidden = visible||appendVisible;
  $("device-configuration-heading").hidden = !snapshot || visible;
  $("device-configuration").classList.toggle("first-controller-active",visible);
  $("host-description").textContent=visible?"신규 주소를 20대까지 입력할 수 있습니다.":"등록된 전체 관리 IP · 한 줄에 하나씩 입력하세요.";
  const saved=visible&&Boolean(snapshot?.account.username);
  $("username").readOnly=saved;
  $("remember").disabled=saved;
  $("password").readOnly=saved&&snapshot.account.has_password;
  if(visible)renderRegistrationWizard(wizard);
}
const registrationLabels = Object.freeze({
  verified_mm:"MM · 조회 확인", verified_wlc:"WLC · 조회 확인",
  identified_mm:"MM 유형 확인 · 조회 권한 확인 필요",
  identified_wlc:"WLC 유형 확인 · 조회 권한 확인 필요",
  role_unknown:"유형 확인 필요", auth_failed:"로그인 거부 · 공통 계정 확인 필요",
  not_attempted:"아직 연결을 확인하지 않음", trust_required:"SSH 신뢰 확인 필요", role_blocked:"권한 확인 필요", role_conflict:"선택한 유형과 확인된 유형이 다름 · 수집 보류",
  unreachable:"응답 없음", close_failed:"연결 종료 확인 필요", connection_failed:"연결 확인 실패",
  start_failed:"수집 시작 실패 · 다시 확인"
});
function clearWizardReview(revoke=false) {
  ++wizardGeneration;
  const previous=wizardReview;
  wizardReview=null;
  if(revoke&&previous)cancelRegistrationReview();
  if(wizardStep===3)wizardStep=2;
  $("wizard-review-rows").replaceChildren();
  $("wizard-review").hidden=true;
  $("wizard-review-summary").textContent="";
}
function cancelRegistrationReview(){
  if(wizardCancel||desktopStopping)return;
  wizardCancel=api({action:"cancel_device_registration_review"}).catch(()=>{}).finally(()=>{wizardCancel=null;});
}
function clearAppendReview(revoke=false){
  ++appendGeneration;
  const previous=appendReview;
  appendReview=null;
  if(revoke&&previous)cancelRegistrationReview();
  $("append-review-rows").replaceChildren();
  $("append-review-rows").hidden=true;
  $("append-confirm-review").hidden=true;
  $("append-confirm-review").disabled=true;
}
function syncAppendRegistration(blocked){
  if(!unifiedShell)return;
  if(appendReview&&appendReview.revision!==snapshot?.observation_scope_revision){
    clearAppendReview(true);
    $("append-device-result").textContent="장비 목록이 바뀌었습니다. 연결을 다시 확인하세요.";
  }
  $("show-append").disabled=blocked||edited||!snapshot?.slots.length;
  $("append-devices").hidden=Boolean(appendReview);
  $("preview-device-batch").hidden=Boolean(appendReview);
  $("append-cancel-review").hidden=!appendReview;
  const needs=Boolean(snapshot?.slots.length&&snapshot.account.username&&!snapshot.account.has_password);
  $("append-credential").hidden=!needs;
  $("append-devices").disabled=blocked||edited||!snapshot?.slots.length||!$("append-device-hosts").value.trim()||
    (needs&&!$("append-device-password").value);
  $("append-confirm-review").hidden=!appendReview;
  $("append-confirm-review").disabled=blocked||edited||!appendReview;
  $("append-confirm-review").textContent=registrationActionLabel(appendReview);
}
function renderRegistrationWizard(wizard) {
  if(wizardReview && wizardReview.revision!==snapshot?.observation_scope_revision){
    clearWizardReview(true);
    $("wizard-address-result").textContent="장비 목록이 바뀌었습니다. 연결을 다시 확인하세요.";
  }
  const step=wizardReview?3:wizardStep, reviewing=Boolean(wizardReview);
  const blocked=busy||!snapshot||snapshot.handoff_pending||snapshot.testing;
  const existing=Boolean(snapshot?.account.username);
  wizard.dataset.step=String(step);
  for(let n=1;n<=3;n++){
    const indicator=$("wizard-step-"+n);
    if(n===step)indicator.setAttribute("aria-current","step");else indicator.removeAttribute("aria-current");
  }
  $("host-inputs").hidden=step!==1;
  $("account-inputs").hidden=step===1;
  $("device-health").hidden=true;
  $("wizard-next").hidden=step!==1;
  $("wizard-next").disabled=blocked||checkingAddresses||!$("hosts").value.trim();
  $("wizard-back").hidden=step===1;
  $("wizard-back").disabled=blocked;
  $("wizard-test").hidden=step!==2;
  $("wizard-test").disabled=blocked||!$("hosts").value.trim()||
    (existing ? $("username").value.trim()!==snapshot.account.username :
      !$("username").value.trim())||!($("password").value||snapshot?.account.has_password);
  $("wizard-start").hidden=!reviewing;
  $("wizard-start").disabled=blocked||!reviewing;
  $("wizard-start").textContent=registrationActionLabel(wizardReview);
  $("wizard-review").hidden=!reviewing;
  $("wizard-status").textContent=step===1?"줄바꿈, 쉼표, 탭으로 구분한 관리 IP를 붙여넣으세요.":
    step===3?"목록에 저장해도 정기 수집은 시작되지 않습니다.":
    busy?"신규 장비의 연결 응답을 확인 중입니다.":
    "공통 조회 계정으로 연결을 확인합니다. 아직 장비를 등록하지 않습니다.";
}
function wizardRegistrationPayload(action){
  const result={action,raw:$("hosts").value,revision:snapshot.observation_scope_revision};
  if(!snapshot.account.username){
    result.username=$("username").value.trim();
    result.password=$("password").value;
    result.remember=$("remember").checked;
  }else if(!snapshot.account.has_password){
    result.password=$("password").value;
  }
  return result;
}
function registrationRows(result, list){
  if(!Array.isArray(result.targets)||!Array.isArray(result.statuses)||result.targets.length!==result.statuses.length||
     result.targets.length<1||result.targets.length>20||!/^[0-9a-f]{48}$/.test(result.receipt||"")||
     result.statuses.some(code=>!Object.hasOwn(registrationLabels,code))||
     result.targets.some(value=>typeof value!=="string"||value.length>45))
    throw Error("연결 확인 결과를 다시 확인하세요.");
  const outcomes=result.targets.map((address,i)=>{
    const code=result.statuses[i];
    return {address,code,verified:code==="verified_mm"||code==="verified_wlc"};
  });
  const need=outcomes.filter(row=>!row.verified);
  list.replaceChildren(...[...need,...outcomes.filter(row=>row.verified)].map(row=>
    el("li",row.address+" · "+registrationLabels[row.code])));
  const closeFailed=result.statuses.includes("close_failed"), authFailed=result.statuses.includes("auth_failed");
  const count=outcomes.length, verified=count-need.length;
  let message="연결 확인 완료 "+verified+"대 · 확인 필요 "+need.length+"대";
  if(closeFailed)message+=" · 연결 종료 미확인으로 추가 접속 보류";
  else if(authFailed)message+=" · 계정 보호로 추가 로그인 보류";
  if(need.length)message+=" · 연결 확인이 필요한 "+need.length+"대도 포함됩니다.";
  else message+=".";
  if(result.statuses.includes("not_attempted")){
    message+=closeFailed?" 앞 장비의 연결 종료를 확인한 뒤 다시 시도하세요.":
      authFailed?" 앞 장비의 계정 문제를 해결한 뒤 다시 확인하세요.":
      " 아직 확인하지 않은 장비의 연결을 다시 확인하세요.";
  }
  return {count,message:message+" 정기 수집은 현황에서 시작하세요."};
}
function registrationActionLabel(review){
  return review?review.count+"대 목록에 저장":"목록에 저장";
}
function showWizardReview(result, revision){
  const {count,message}=registrationRows(result,$("wizard-review-rows"));
  $("wizard-review-summary").textContent=message;
  wizardReview={receipt:result.receipt,revision,count};
  wizardStep=3;
  renderFirstSetup();
}
function registrationComplete(saved, count){
  if(saved.registered!==count)throw Error("저장 확정 여부를 확인할 수 없습니다. 다시 저장하기 전에 최신 장비 목록을 확인하세요.");
  const receipt=registrationReceipt={revision:saved.revision,added:saved.added,backup:"확인 중"};
  const verified=saved.added.filter(r=>["verified_wlc","verified_mm"].includes(r.state)).length;
  const denied=saved.added.filter(r=>r.state==="auth_failed").length;
  const skipped=saved.added.filter(r=>r.state==="not_attempted").length;
  const other=count-verified-denied-skipped;
  const counts=["등록 시 연결 확인 "+verified+"대"];
  if(denied)counts.push("로그인 거부 "+denied+"대");
  if(skipped)counts.push("미시도 "+skipped+"대");
  if(other)counts.push("추가 확인 필요 "+other+"대");
  $("registration-breakdown").textContent=counts.join(" · ");
  $("registration-message").textContent="장비 "+count+"대를 등록했습니다. 장비 상태를 확인하고 있습니다.";
  $("registration-counts").textContent="";
  for(const key of ["overview","account","attention"])$("registration-"+key).hidden=true;
  window.AwqmUnified.localResponse("/api/operations/backup-schedule").then(response=>{
    if(!response.ok)throw Error("unavailable");
    return response.json();
  }).then(data=>{
    receipt.backup=data.enabled===true?"켜짐":data.enabled===false?"꺼짐":"확인 필요";
  }).catch(()=>{receipt.backup="확인 필요";}).finally(()=>{
    if(receipt===registrationReceipt)renderRegistrationDefaults();
  });
}
// Keep the confirmation order separate from the sorted device table. Only the
// latest roster can tell us which of those devices can actually start now.
function registrationTargets(){
  if(!registrationReceipt||registrationReceipt.revision!==snapshot?.observation_scope_revision)return null;
  const {added}=registrationReceipt;
  const slots=new Map(snapshot.slots.map(s=>[s.id,s]));
  const recent=added.map(row=>slots.get(row.id));
  if(recent.some((s,i)=>s?.profile?.host!==added[i].host))return null;
  const ready=recent.filter(eligibleForStart);
  const others=snapshot.login_blocked?snapshot.slots.filter(s=>
    s.account_exception&&!recent.includes(s)&&eligibleForStart(s)):[];
  const refused=recent.find(s=>s.registration_review?.state==="auth_failed");
  return {recent,ready,others,refused};
}
function renderRegistrationDefaults(){
  const targets=registrationTargets();
  if(!targets){$("registration-complete").hidden=true;return;}
  const {recent,ready,others,refused}=targets;
  const available=!snapshot.testing&&!snapshot.handoff_pending;
  const possible=available?ready.length:0,attention=recent.filter(needsRegistrationAttention).length;
  const summary=snapshot.login_blocked?"계정 보호를 위해 추가 로그인을 보류했습니다.":
    !available?"장비 상태를 확인하고 있습니다.":possible?"수집할 장비를 현황에서 선택하세요.":"장비별 시작 조건을 확인하세요.";
  const title="장비 "+recent.length+"대를 등록했습니다. "+summary;
  if($("registration-message").textContent!==title)$("registration-message").textContent=title;
  const counts=available?
    "연결 확인 완료 "+recent.filter(s=>verifiedConnection(s)&&!needsRegistrationAttention(s)).length+"대 · 수집 시작 가능 "+possible+
    "대 · 연결 확인 필요 "+attention+"대 · 수집 중 "+recent.filter(s=>s.running&&!s.collection_paused).length+"대":"";
  if($("registration-counts").textContent!==counts)$("registration-counts").textContent=counts;
  const guide=$("registration-guidance"),existing=$("registration-existing");
  guide.hidden=!refused;
  guide.textContent=refused?refused.profile.host+"에서 로그인이 거부됐습니다. 이 장비의 조회 계정을 확인하세요.":"";
  existing.hidden=!available||!others.length;
  existing.textContent=others.length?"기존 장비 중 개별 계정 "+others.length+"대 수집 시작 가능":"";
  const account=$("registration-account"),overview=$("registration-overview"),issues=$("registration-attention");
  account.hidden=!refused&&!snapshot.login_blocked;
  account.textContent=refused?(recent.length!==snapshot.slots.length?"신규 ":"")+(recent.indexOf(refused)+1)+"번 장비 계정 확인":"공통 계정 확인";
  account.disabled=issues.disabled=busy||!available;
  overview.hidden=!available||(!possible&&!others.length);
  overview.disabled=busy||edited;
  overview.classList.toggle("primary",account.hidden);
  overview.textContent=possible?"현황에서 수집 대상 선택":"기존 장비 현황 보기";
  issues.hidden=!available||!attention;
  issues.textContent=snapshot.login_blocked?"문제 장비 보기":"확인 필요 장비 보기";
  const seconds=snapshot.quiet_collection?.effective_seconds||snapshot.interval;
  $("registration-defaults").textContent="현재 수집 간격 "+seconds+"초 · AWQM 전체 알림 "+
    (snapshot.alerts_enabled?"켜짐":"꺼짐")+" · 예약 백업 "+registrationReceipt.backup+" · 정기 수집은 자동으로 시작되지 않습니다.";
}
function noteEdit() {
  if(wizardVisible()){
    clearWizardReview(true);
    if(wizardStep===1)$("wizard-address-result").textContent="";
  }else if(appendReview){
    clearAppendReview(true);
    $("append-device-result").textContent="계정 또는 목록을 변경했습니다. 저장 후 연결을 다시 확인하세요.";
  }
  if (!snapshot) return;
  const stored = snapshot.slots.filter(s => s.profile).map(s => s.profile.host);
  const hosts = hostLines();
  edited = $("username").value.trim() !== (snapshot.account.username || "") ||
    Boolean($("password").value) || $("remember").checked !== Boolean(snapshot.account.remember) ||
    hosts.length !== stored.length || hosts.some((host, i) => host !== stored[i]);
  renderControls();
}
function renderSettingsDraft() {
  const config = view === "settings" && ["devices", "account"].includes(currentTab) && edited;
  const collection = (view === "operations" || (view === "settings" && currentTab === "quality")) && alertsEdited;
  $("settings-draft-actions").hidden = !snapshot || wizardVisible() || !(config || collection);
  $("settings-draft-revert").disabled = busy;
  // A draft needs the saved value to compare against. Keep the initial
  // checkbox locked until the first successful read, including retries.
  $("alerts-enabled").disabled = busy || !snapshot;
  $("save-alerts").disabled = $("cancel-alerts").disabled = busy || !snapshot || !alertsEdited;
  $("settings-draft-save").disabled = busy || !snapshot || (config && snapshot.handoff_pending);
}
function discardSettingsDraft() {
  edited = alertsEdited = false;
  pendingAlertValue = null;
  $("alerts-save-state").textContent = "";
  if (snapshot) {
    fill();
    render();
  } else $("password").value = "";
}
function confirmDiscardSettings() {
  if (siteEditor.isSaving()) return false;
  const appendVisible = unifiedShell && view==="settings" && currentTab==="devices";
  const appendPending = appendVisible && Boolean(appendReview || $("append-device-password").value);
  if (busy || checkingAddresses || (appendVisible && appendChecking)) return false;
  if (!appendPending && !edited && !groupEditor.isDirty() && !siteEditor.isDirty() && !alertsEdited &&
      !$("recheck-password").value && !$("wlc-exception-password").value) return true;
  if (!confirm(appendPending
      ? "연결 확인을 취소하고 저장하지 않은 상태로 이동할까요? 입력한 관리 IP는 남고 확인 결과와 비밀번호는 지워집니다."
      : "저장하지 않고 이동할까요?")) return false;
  if (appendPending) {
    clearAppendReview(true);
    $("append-device-password").value="";
    $("append-device-result").textContent="연결 확인을 취소했습니다. 입력한 관리 IP는 남아 있습니다.";
  }
  $("recheck-password").value="";
  $("wlc-exception-password").value="";
  if(wizardVisible()){
    clearWizardReview(true);
    wizardStep=1;
    $("wizard-address-result").textContent="";
  }
  groupEditor.reset();
  siteEditor.reset();
  discardSettingsDraft();
  return true;
}
// Keep the batch selection separate from the device open in the detail pane.
// A changed roster invalidates both the selection and any password prompt.
const selectedStarts=new Set();
let startRevision=null, startPrompt=null, lastControlKey="", pendingStart=false;
let unconfirmedStart=null, retryPreview=null;
let selectionInitialized=false, openTargetsOnLoad=false;
function collectionScope(){return window.awqmCollectionScope?.()||null;}
function collectionSlots(){
  const scope=collectionScope();
  if(!scope)return snapshot?.slots||[];
  const members=new Set(scope.members);
  return (snapshot?.slots||[]).filter(row=>members.has(row.id)&&(!scope.controller||scope.controller===row.id));
}
let lastCollectionScope=null;
function selectionKey(){return snapshot?.selection_token||snapshot?.observation_scope_revision;}
function syncCollectionScope(){
  const scope=collectionScope(), previous=lastCollectionScope;
  if(JSON.stringify(previous)===JSON.stringify(scope)||!snapshot)return;
  // A membership refresh or a return to the whole fleet must not silently
  // check devices that were outside the previously reviewed selection.
  const reselect=Boolean(previous&&(!scope||previous.members.length&&
    scope.primary===previous.primary&&scope.controller===previous.controller));
  lastCollectionScope=scope;
  if(!pendingStart&&!unconfirmedStart)$("device-control-result").textContent=reselect?
    "수집 범위가 변경되었습니다. 수집할 장비를 다시 선택하세요.":"";
  selectedStarts.clear();
  selectionInitialized=reselect;
  closeStartPrompt();
  closeSelectedRetry();
  if(view==="overview"){
    renderControls();
    syncDeviceMenus();
  }
  publishCollection(snapshot);
}
if(unifiedShell)window.awqmSyncCollectionScope=syncCollectionScope;
function selectionMode(){
  if(snapshot.header_control?.tray_paused)return "resume";
  const defaults=collectionSlots().filter(s=>eligibleForStart(s)&&!s.registration_review);
  return defaults.length===selectedStarts.size&&defaults.every(s=>selectedStarts.has(s.id))?"existing":"selected";
}
function closeStartPrompt(){
  startPrompt=null;
  $("selected-password").value="";
  $("start-selected-credential").close();
}
function eligibleForStart(slot){
  return Boolean(slot?.profile&&slot.can_start_selected&&!slot.running&&!slot.collection_paused&&
    (!snapshot.login_blocked||slot.account_exception)&&!snapshot.handoff_pending);
}
function verifiedConnection(slot){
  return ["verified_mm","verified_wlc"].includes(slot.registration_review?.state)||
    slot.test_status==="success"||slot.connection==="SSH 인증 성공";
}
function deviceControlState(slot){
  if(slot.collection_paused)return "이 장비만 일시정지";
  if(slot.tray_paused)return "일시정지 · 재개 대상";
  if(slot.collection_pending)return "수집 요청 대기";
  if(slot.running){
    if(slot.observed_at&&!slot.stale&&slot.observation==="정상 관측")return "첫 수집 완료 · "+observationText(slot);
    if(verifiedConnection(slot)&&!slot.observed_at)return "인증 성공 · 첫 수집 대기";
    return "정기 수집 중 · "+connectionText(slot)+" · "+observationText(slot);
  }
  if(needsRegistrationAttention(slot))return attentionLabel(deviceAttentionState(slot));
  if(snapshot.login_blocked&&!slot.account_exception)return "계정 보호 · 장비 및 계정에서 확인";
  if(snapshot.header_control?.tray_paused)return "재개 대상 아님";
  if(slot.previously_started)return "정기 수집 중지";
  if(verifiedConnection(slot))return "연결 확인 완료 · 정기 수집 시작 전";
  return "정기 수집 시작 전";
}
function targetCaption(slot){
  const name=slot.hostname&&slot.hostname_status!=="key_changed"?slot.hostname:"";
  const role=slot.device_role||slot.registration_review?.state?.replace(/^verified_/,"");
  return (name?name+" · ":"")+slot.profile.host+(["wlc","mm"].includes(role)?" · "+role.toUpperCase():"");
}
let storageStartBlocked=false;
if(unifiedShell)window.awqmStorageStartBlocked=blocked=>{
  if(storageStartBlocked===blocked)return;
  storageStartBlocked=blocked;
  if(blocked&&retryPreview){
    // Discard any in-flight preview. Recovery must check the original targets afresh.
    retryPreview=null;
    $("selected-recovery-confirm").disabled=true;
    $("selected-recovery-note").textContent="저장소 상태가 바뀌어 수집을 시작할 수 없습니다. 취소한 후 여유 공간과 저장 상태를 확인하세요.";
  }
  if(snapshot&&view==="overview")renderControls();
};
function renderDeviceControl(slot,blocked){
  const panel=$("overview-device-control");
  panel.hidden=!slot;
  $("settings-device-overview").disabled=busy||!slot;
  if(!slot){
    $("start-selected").disabled=true;
    $("overview-start-options").replaceChildren();
    lastControlKey="";
    return;
  }
  const draining=["draining","close_unconfirmed"].includes(snapshot.local_ownership);
  const recheck=Boolean(slot.registration_review&&needsRegistrationAttention(slot)&&!slot.running&&!slot.collection_paused);
  $("recheck-device").hidden=!recheck;
  const passwordNeeded=recheck&&!slot.account_exception&&!snapshot.account.has_password;
  $("recheck-credential").hidden=!passwordNeeded;
  $("recheck-device").disabled=blocked||draining||!recheck||(passwordNeeded&&!$("recheck-password").value);
  const revision=selectionKey();
  const changed=startRevision!==null&&startRevision!==revision;
  if(changed||snapshot.handoff_pending){
    // A different tab can change the roster after this tab received its
    // receipt. Only replace the message when a selection was invalidated.
    if(!unconfirmedStart&&!pendingStart&&(startPrompt||selectedStarts.size)){
      $("device-control-result").textContent="장비나 수집 상태가 바뀌었습니다. 대상을 다시 확인하세요.";
    }
    closeStartPrompt();
    selectedStarts.clear();
  }
  startRevision=revision;
  if(view!=="overview")return;
  const visible=collectionSlots();
  const eligible=visible.filter(eligibleForStart);
  const valid=new Set(eligible.map(s=>s.id));
  const resume=Boolean(snapshot.header_control?.tray_paused);
  const individuallyPaused=!resume&&visible.every(s=>s.collection_paused);
  if(!selectionInitialized&&!snapshot.testing&&!snapshot.handoff_pending&&!unconfirmedStart){
    selectionInitialized=true;
    if(!resume&&!changed)for(const row of eligible)if(!row.registration_review)selectedStarts.add(row.id);
    if(!visible.some(s=>s.running)&&!panel.open){
      panel.dataset.autoOpened="true";
      panel.open=true;
    }
  }
  // Only close a panel we opened for preselection. Never interrupt an
  // operator checking an individual WLC, a start failure or a pending retry.
  if(panel.dataset.autoOpened&&!busy&&!pendingStart&&!unconfirmedStart&&!startPrompt&&
     !panel.contains(document.activeElement)&&!snapshot.testing&&!snapshot.login_blocked&&
     visible.every(s=>s.running&&!s.collection_paused&&!s.stale&&s.observed_at)){
    panel.open=false;
    delete panel.dataset.autoOpened;
  }
  if(openTargetsOnLoad){
    openTargetsOnLoad=false;
    queueMicrotask(()=>window.awqmOpenCollectionTargets());
  }
  for(const id of selectedStarts)if(!valid.has(id))selectedStarts.delete(id);
  if(startPrompt&&startPrompt.ids.some(id=>!valid.has(id)))closeStartPrompt();
  const hold=$("overview-start-hold");
  const reasons=[];
  if(snapshot.handoff_pending)reasons.push("연결 종료 중에는 로컬 접속을 시작할 수 없습니다.");
  if(resume)reasons.push(visible.some(s=>s.tray_paused)?
    "이전에 수집하던 장비 중 재개할 대상만 선택하세요. 선택하지 않은 장비는 일시정지를 유지합니다.":
    "다른 범위에 일시정지한 장비가 있습니다. 전체 요약에서 재개 대상을 확인하세요.");
  else if(individuallyPaused)reasons.push("모든 장비가 개별 일시정지 상태입니다. 장비별 작업에서 재개할 장비를 한 대씩 선택하세요.");
  else if(visible.some(s=>s.collection_paused))reasons.push("개별 일시정지한 장비는 장비별 작업에서 한 대씩 재개하세요.");
  if(draining)reasons.push("기존 SSH 연결 종료를 확인한 후 다시 시도하세요.");
  if(snapshot.login_blocked)reasons.push("공통 계정 보호로 추가 로그인을 보류했습니다. 장비 및 계정에서 계정을 점검하고 문제가 있는 장비만 다시 확인하세요.");
  hold.hidden=!reasons.length;
  hold.textContent=reasons.join(" ");
  $("device-control-state").textContent=deviceControlState(slot);
  blocked=blocked||Boolean(unconfirmedStart);
  $("stop").hidden=!slot.running;
  $("manual-wlc-refresh").hidden=!slot.running||slot.collection_paused;
  $("retry").hidden=slot.running||slot.collection_paused||resume;
  $("open-device-account").disabled=busy||!window.awqmSelectWlcAccount;
  $("open-device-diagnostics").disabled=busy||!window.awqmOpenDiagnostics;
  const options=$("overview-start-options");
  const rows=visible.map(s=>[s.id,targetCaption(s),deviceControlState(s),valid.has(s.id)]);
  const key=JSON.stringify(rows);
  if(key!==lastControlKey){
    const focus=options.contains(document.activeElement)&&document.activeElement.value;
    lastControlKey=key;
    options.replaceChildren(...rows.map(([id,title,state,available])=>{
      const label=el("label"), box=el("input"),copy=el("span");
      box.type="checkbox"; box.value=id;box.disabled=!available;
      copy.append(el("strong",title),el("small",state));
      label.append(box,copy);return label;
    }));
    if(focus)[...options.querySelectorAll("input")].find(n=>n.value===focus)?.focus({preventScroll:true});
  }
  for(const node of options.querySelectorAll("input")){
    node.checked=selectedStarts.has(node.value);
    node.disabled=blocked||pendingStart||!valid.has(node.value);
  }
  const count=selectedStarts.size;
  const action=resume?"재개":"시작";
  const allPaused=resume&&snapshot.slots.filter(s=>s.tray_paused).length===count;
  const limited=count>20&&selectionMode()!=="existing"&&!allPaused;
  $("collection-targets").hidden=individuallyPaused&&!unconfirmedStart;
  $("collection-target-title").textContent="정기 수집 "+(resume?"재개 ":"")+"대상 선택";
  const mode=resume?"resume":"start";
  if($("collection-target-title").dataset.mode!==mode)$("collection-target-title").dataset.mode=mode;
  $("overview-start-options").setAttribute("aria-label",$("collection-target-title").textContent);
  $("overview-start-count").dataset.limited=String(limited);
  $("overview-start-count").textContent=individuallyPaused?visible.length+"대 일시정지 중":
    (action+(storageStartBlocked?" 대상 ":" 가능 ")+eligible.length+"대 · 선택 "+count+"대")+
    (limited?" · 직접 선택은 한 번에 20대까지 가능합니다. 대상을 줄여 주세요.":count>20?" · 기존 대상 전체":
      storageStartBlocked?" · 화면 위에서 저장 상태를 다시 확인하세요.":
      !resume&&eligible.some(s=>s.registration_review)?" · 새 장비는 직접 선택하세요.":
      !resume&&count&&count===eligible.length?" · 시작 가능한 기존 장비가 모두 선택됐습니다.":"");
  $("start-clear").disabled=blocked||pendingStart||!count;
  $("start-selected").disabled=blocked||pendingStart||!count||limited||storageStartBlocked;
  $("start-selected").textContent="선택한 "+count+"대 수집 "+action;
}
function requestSelectedStart(ids,retry=null){
  if(busy||pendingStart||unconfirmedStart||!snapshot||view!=="overview"||!ids.length||$("start-selected").disabled)return;
  const visible=collectionSlots();
  const rows=ids.map(id=>visible.find(s=>s.id===id));
  if(rows.some(s=>!eligibleForStart(s)))return;
  const request={action:"start_selected",ids,revision:snapshot.observation_scope_revision,
    mode:retry?.mode||selectionMode(),selection_token:snapshot.selection_token,
    request_id:crypto.randomUUID().replaceAll("-","")};
  if(collectionScope())request.collection_scope=collectionScope();
  if(retry)request.retry_of=retry.previous;
  if(!snapshot.account.has_password&&rows.some(row=>!row.account_exception)){
    startPrompt=request;
    $("start-selected-summary").textContent="선택한 "+ids.length+"대의 정기 수집에 사용할 공통 조회 계정 비밀번호를 입력하세요. 이 PC에 저장하지 않습니다.";
    $("start-selected-form").querySelector("[type=submit]").textContent="선택한 "+ids.length+"대 수집 "+(request.mode==="resume"?"재개":"시작");
    $("start-selected-credential").showModal();
    return;
  }
  beginSelectedStart(request);
}
async function beginSelectedStart(request){
  if(!request||busy||pendingStart||unconfirmedStart||view!=="overview"||!snapshot||request.revision!==snapshot.observation_scope_revision||
    JSON.stringify(request.collection_scope||null)!==JSON.stringify(collectionScope())||
    request.selection_token!==snapshot.selection_token||request.ids.length!==selectedStarts.size||
    request.ids.some(id=>!selectedStarts.has(id))||$("start-selected").disabled){
    if(request)delete request.password;
    return;
  }
  pendingStart=true;
  const feedback=$("device-control-result");
  const action=request.mode==="resume"?"재개":"시작";
  feedback.textContent="선택한 "+request.ids.length+"대 정기 수집 "+action+" 요청 중";
  try{
    await act(async()=>{
      try{
        const reply=await api(request,false,AbortSignal.timeout(10000));
        if(reply?.start_state==="already_starting")throw Error("다른 정기 수집 시작 요청을 처리하고 있습니다. 진행 상태를 확인하세요.");
        const attempt=reply?.startup?.id||reply?.attempt_id;
        if(!reply?.ok||!attempt||!["starting","accepted"].includes(reply.start_state))
          throw Object.assign(Error("정기 수집 접수 여부를 확인하고 있습니다."),{unconfirmed:true});
        selectedStarts.clear();
        if(reply.startup?.id)window.awqmShowStartReceipt?.(reply.startup);
        else window.awqmSelectedAttempt?.(attempt);
        feedback.textContent="선택한 "+request.ids.length+"대 수집 "+(request.mode==="resume"?"재개":"시작")+" 요청 · 인증과 첫 수집 결과를 장비별로 확인하세요.";
      }catch(error){
        if(error.unconfirmed){
          delete request.password;
          unconfirmedStart={key:request.request_id,count:request.ids.length,action};
          return checkSelectedReceipt(unconfirmedStart,true);
        }
        if(!error.sessionClosed)feedback.textContent=error.message;
        throw error;
      }finally{delete request.password;}
    },()=>feedback.textContent);
  }finally{
    pendingStart=false;
    renderControls();
  }
}
async function checkSelectedReceipt(item,automatic){
  const feedback=$("device-control-result");
  const controls=$("selected-start-check");
  controls.hidden=true;
  feedback.textContent="접수 여부 확인 중 · 장비에 다시 접속하지 않습니다.";
  for(const delay of (automatic?[0,500,1500]:[0])){
    if(delay)await new Promise(resolve=>setTimeout(resolve,delay));
    if(item!==unconfirmedStart||desktopStopping)return;
    try{
      const reply=await api({action:"selected_start_status",request_id:item.key},false,AbortSignal.timeout(2500));
      if(item!==unconfirmedStart||desktopStopping)return;
      if(reply?.start_state==="accepted"&&reply.attempt_id){
        window.awqmSelectedAttempt?.(reply.attempt_id);
        unconfirmedStart=null;
        selectedStarts.clear();
        feedback.textContent="선택한 "+item.count+"대 수집 "+item.action+" 요청 접수 확인 · 첫 수집 결과는 장비별로 확인하세요.";
        return;
      }
    }catch(error){
      if(error.sessionClosed||error.desktopShutdown)throw error;
    }
  }
  if(item!==unconfirmedStart||desktopStopping)return;
  feedback.textContent="접수 여부 미확인 · 장비 상태를 확인한 뒤 다시 선택하세요.";
  controls.hidden=false;
}
$("selected-check-status").onclick=()=>{
  if(unconfirmedStart&&!busy)void act(()=>checkSelectedReceipt(unconfirmedStart,false),()=>$("device-control-result").textContent);
};
$("selected-check-reset").onclick=()=>{
  if(busy)return;
  unconfirmedStart=null;
  selectionInitialized=true;
  selectedStarts.clear();
  $("selected-start-check").hidden=true;
  $("device-control-result").textContent="이전 요청의 접수 여부는 미확인입니다. 수집할 장비를 다시 선택하세요.";
  renderControls();
};
function closeSelectedRetry(){
  retryPreview=null;
  $("selected-recovery").close();
  $("selected-recovery-list").replaceChildren();
}
async function previewSelectedRetry(previous,confirm=false){
  if(busy||pendingStart||storageStartBlocked||!snapshot)return;
  if(view!=="overview")show("overview");
  if(view!=="overview")return;
  const dialog=$("selected-recovery"),note=$("selected-recovery-note"),button=$("selected-recovery-confirm");
  const old=retryPreview;
  const next=retryPreview={previous};
  button.disabled=true;
  $("selected-recovery-list").replaceChildren();
  note.textContent="처음 선택한 장비의 시작 조건을 확인하고 있습니다.";
  if(!dialog.open)dialog.showModal();
  try{
    if(unconfirmedStart)throw Error("접수 여부가 확인되지 않은 요청이 있습니다. 장비별 수집 관리에서 상태를 확인하세요.");
    await refresh();
    if(retryPreview!==next)return;
    const result=await api({action:"selected_start_preview",retry_of:previous},false,AbortSignal.timeout(5000));
    if(retryPreview!==next)return;
    if(!snapshot||loading||busy||edited||snapshot.observation_scope_revision!==result.revision||
       !result.selection_token||result.selection_token!==snapshot.selection_token||
       !["selected","existing","resume"].includes(result.mode))
      throw Error("장비 목록을 새로 확인한 후 다시 시도하세요.");
    const visible=collectionSlots();
    const rows=result.ids.map(id=>visible.find(row=>row.id===id));
    if(rows.some(row=>!eligibleForStart(row)))throw Error("장비 상태가 변경됐습니다. 대상을 다시 확인하세요.");
    if(!rows.length){
      note.textContent="처음 선택한 장비 중 지금 다시 시작할 수 있는 장비가 없습니다.";
      return;
    }
    next.mode=result.mode;
    next.scope=JSON.stringify([result.revision,result.mode,result.selection_token,rows.map(row=>[row.id,row.profile.host])]);
    if(confirm&&old?.scope===next.scope){
      // Restore only the checked retry subset. The normal default selection can
      // include unrelated devices when the user has reloaded this page.
      selectedStarts.clear();
      for(const id of result.ids)selectedStarts.add(id);
      selectionInitialized=true;
      renderControls();
      if($("start-selected").disabled)throw Error("장비 상태가 변경됐습니다. 대상을 다시 확인하세요.");
      closeSelectedRetry();
      $("overview-device-control").open=true;
      requestSelectedStart(result.ids,next);
      return;
    }
    $("selected-recovery-list").replaceChildren(...rows.map(row=>el("li",deviceName(row))));
    note.textContent=confirm?"상태가 바뀌었습니다. 대상을 다시 확인하세요.":"처음 선택한 장비 중 지금 시작할 수 있는 대상입니다.";
    button.textContent=rows.length+(result.mode==="resume"?"대 수집 재개":"대 수집 다시 시작");
    button.disabled=false;
  }catch(error){
    if(error.sessionClosed)return discardSession();
    if(retryPreview===next)note.textContent=error.name==="Error"?error.message:"현재 장비 상태를 확인할 수 없습니다. 잠시 후 다시 시도하세요.";
  }
}
window.awqmPreviewSelectedRetry=previewSelectedRetry;
$("selected-recovery-confirm").onclick=()=>{
  if(retryPreview?.scope)void previewSelectedRetry(retryPreview.previous,true);
};
$("selected-recovery-cancel").onclick=closeSelectedRetry;
$("selected-recovery").oncancel=closeSelectedRetry;
function openDeviceControl(id){
  if(!snapshot||!snapshot.slots.some(s=>s.id===id))return;
  if(view!=="overview")show("overview");
  if(view!=="overview")return; // Navigation was refused by an unsaved-input guard.
  select(id);
  const panel=$("overview-device-control");
  delete panel.dataset.autoOpened;
  panel.open=true;
  requestAnimationFrame(()=>{
    if(view==="overview"&&panel.open){
      $("collection-slot").focus({preventScroll:true});
      panel.scrollIntoView({block:"start"});
    }
  });
}
if(unifiedShell)$("content").before($("overview"));
window.awqmOpenDeviceControl=openDeviceControl;
window.awqmOpenPausedDevice=()=>{
  if(!snapshot||snapshot.header_control?.tray_paused)return;
  const target=collectionSlots().find(s=>s.id===selected&&s.collection_paused)||collectionSlots().find(s=>s.collection_paused);
  if(target)openDeviceControl(target.id);
};
window.awqmOpenAccountReview=id=>{
  if(view!=="settings"||currentTab!=="devices"||!snapshot)return;
  const device=snapshot.slots.find(s=>s.id===id&&refusedAccount(s));
  if(device){
    attentionOnly=false;
    selectDeviceDetail(id);
  }else if(snapshot.login_blocked)focusSharedAccount();
};
window.awqmOpenCollectionTargets=()=>{
  if(!snapshot){openTargetsOnLoad=true;return;}
  if(!snapshot.slots.length){show("settings");return;}
  if(!snapshot.header_control?.tray_paused&&collectionSlots().every(s=>s.collection_paused))
    return window.awqmOpenPausedDevice();
  if(view!=="overview")show("overview");
  if(view!=="overview")return;
  delete $("overview-device-control").dataset.autoOpened;
  $("overview-device-control").open=true;
  renderControls();
  requestAnimationFrame(()=>{
    if(view!=="overview")return;
    $("collection-target-title").focus({preventScroll:true});
    $("overview-device-control").scrollIntoView({block:"start"});
  });
};
for(const event of ["click","focusin","change"]){
  $("overview-device-control").addEventListener(event,()=>{delete $("overview-device-control").dataset.autoOpened;});
}
$("overview-start-options").addEventListener("change",event=>{
  const input=event.target;
  if(input.checked)selectedStarts.add(input.value);else selectedStarts.delete(input.value);
  renderControls();
});
$("start-clear").onclick=()=>{selectedStarts.clear();renderControls();};
$("start-selected").onclick=()=>requestSelectedStart([...selectedStarts]);
$("start-selected-form").onsubmit=event=>{
  event.preventDefault();
  const request=startPrompt;
  if(request)request.password=$("selected-password").value;
  closeStartPrompt();
  beginSelectedStart(request);
};
$("cancel-start-selected").onclick=closeStartPrompt;
$("start-selected-credential").oncancel=closeStartPrompt;
$("open-device-account").onclick=()=>{
  const id=selected;
  show("settings");
  if(view==="settings"&&currentTab==="devices")window.awqmSelectWlcAccount?.(id);
};
$("open-device-diagnostics").onclick=()=>window.awqmOpenDiagnostics?.(selected);
$("settings-device-overview").onclick=()=>openDeviceControl(selected);
function focusSharedAccount(){
  const account=$("username");
  for(let parent=account.parentElement;parent;parent=parent.parentElement)if(parent.tagName==="DETAILS")parent.open=true;
  account.focus({preventScroll:true});
  $("account-inputs").scrollIntoView({block:"start"});
}
$("registration-account").onclick=()=>{
  const targets=registrationTargets();
  if(!targets)return;
  if(targets.refused)selectDeviceDetail(targets.refused.id);
  else if(snapshot.login_blocked)focusSharedAccount();
};
$("registration-attention").onclick=()=>{
  const first=registrationTargets()?.recent.find(needsRegistrationAttention);
  if(!first)return;
  attentionOnly=true;
  delete $("device-health").querySelector(".settings-device-layout")?.dataset.narrowDetail;
  select(first.id);
  requestAnimationFrame(()=>{
    $("device-attention-only").focus({preventScroll:true});
    $("device-health").scrollIntoView({block:"start"});
  });
};
$("registration-overview").onclick=()=>{
  const targets=registrationTargets();
  if(!targets)return;
  if(targets.ready.length)window.awqmOpenCollectionTargets();
  else if(targets.others.length)openDeviceControl(targets.others[0].id);
};
$("review-shared-account").onclick=focusSharedAccount;
$("review-individual-account").onclick=()=>{
  $("wlc-exception-panel").open=true;
  $("wlc-exception-user").focus({preventScroll:true});
  $("wlc-exception-panel").scrollIntoView({block:"start"});
};
$("individual-account-back").onclick=$("shared-account-back").onclick=focusDeviceDetail;
$("recheck-password").oninput=renderControls;
$("recheck-device").onclick=()=>{
  if(!snapshot||busy||$("recheck-device").disabled)return;
  const payload={action:"verify_device_batch",ids:[selected],revision:snapshot.observation_scope_revision};
  if(!$("recheck-credential").hidden)payload.password=$("recheck-password").value;
  $("recheck-password").value="";
  act(payload,"선택한 장비만 다시 확인합니다. 정기 수집은 현황에서 시작하세요.");
};

function renderControls() {
  if(view==="overview"&&snapshot&&(collectionScope()||!active())){
    const visible=collectionSlots();
    if(!visible.some(row=>row.id===selected))selected=visible[0]?.id||null;
    syncDeviceMenus();
  }
  window.localCapture?.update();
  const blocked = !snapshot || busy || snapshot.handoff_pending;
  // An unconfirmed receipt can arrive before act() finishes refreshing the
  // roster. Do not offer a button whose click is ignored during that gap.
  const checkingStart = blocked || pendingStart || !unconfirmedStart;
  $("selected-check-status").disabled = checkingStart;
  $("selected-check-reset").disabled = checkingStart;
  for (const id of ["account-inputs", "host-inputs"]) $(id).disabled = blocked;
  $("save").disabled = blocked || !edited;
  $("append-device-inputs").disabled=blocked||edited||!snapshot?.slots.length;
  syncAppendRegistration(blocked||snapshot?.testing);
  const savedCheckNote=$("saved-check-scope");
  const checkable=!blocked&&!edited&&!snapshot.testing&&snapshot.slots.some(slot=>slot.profile&&!slot.running&&!slot.collection_paused)
    &&(snapshot.account.has_password||snapshot.slots.some(slot=>slot.account_exception?.has_password));
  $("test-all-saved").disabled=$("preflight").disabled=!checkable;
  if(edited){
    savedCheckNote.textContent="저장하지 않은 변경이 있습니다. 저장한 뒤 전체 로그인 확인 또는 전체 수집 권한 사전 점검을 선택하세요.";
    savedCheckNote.dataset.draft="true";
  }else if(savedCheckNote.dataset.draft){
    savedCheckNote.textContent="";
    delete savedCheckNote.dataset.draft;
  }
  $("retry").disabled = blocked || edited || snapshot.testing || !active()?.profile || !active().can_start || active().collection_paused;
  renderExceptionControls(blocked);
  $("stop").disabled = !active()?.running || blocked;
  const slot=active(), pause=$("pause-wlc"), paused=slot?.collection_paused===true;
  if ($("device-role")) {
    const review=slot?.registration_review;
    const role=review?.requested_role||({verified_mm:"mm",verified_wlc:"wlc"})[review?.state]||slot?.device_role;
    $("device-role").closest("label").hidden=Boolean(review&&!role);
    $("device-role").value=role==="mm"?"mm":"wlc";
    $("device-role").disabled = blocked || edited || !slot?.profile || (unifiedShell && Boolean(slot?.registration_review));
    const check=slot?.role_check, evidence=$("device-role-proof"), change=$("device-role-switch");
    const at=check?.checked_at ? " · "+new Date(check.checked_at*1000).toLocaleString("ko-KR") : "";
    const reasons={mapping_unavailable:"현장 역할 설정 없음 · 기본 수집만 허용",trust_required:"SSH 키 승인 필요",
      key_changed:"SSH 키 불일치",permission_denied:"조회 권한 필요",unsupported:"역할 조회 미지원",
      incomplete:"불완전한 응답",unmapped:"미등록 응답",conflict:"역할 근거 충돌",context_unverified:"접속 환경 미확인",
      build_unverified:"버전 미확인",transport_error:"응답 수신 실패",probe_interrupted:"역할 확인 중단"};
    if(evidence) evidence.textContent=!slot?.profile ? "" : !check ? "연결 시 역할 확인" : check.observed
      ? "신뢰된 SSH 키 · 확인 역할 "+check.observed.toUpperCase()+at+(check.mismatch?" · 등록 불일치로 수집 보류":"")
      : "역할 미확인 · "+(reasons[check.reason]||"신뢰 정보와 역할 설정 확인")+at;
    if(evidence && slot?.device_role==="mm" && slot.mm_config){
      const mm={unconfigured:"선택 명령 설정 없음",unverified:"역할 근거 부족으로 선택 명령 보류",
        expired:"선택 명령 승인 만료",invalid:"선택 명령 설정 확인 필요",enabled:"승인된 선택 명령 사용"};
      evidence.textContent+=" · "+(mm[slot.mm_config]||"선택 명령 미확인");
    }
    if(change){
      change.hidden=!check?.mismatch;
      change.disabled=$("device-role").disabled || change.hidden;
      change.textContent=check?.mismatch ? check.observed.toUpperCase()+"로 전환" : "";
    }
  }
  pause.hidden=!paused&&!slot?.running;
  pause.classList.toggle("primary",paused);
  pause.textContent=paused?(slot.registration_review?"이 장비 일시정지 해제":"이 장비만 수집 재개"):"이 장비만 수집 일시정지";
  pause.disabled=pause.hidden||blocked||edited||!slot?.profile||snapshot.testing||Boolean(snapshot.header_control?.tray_paused&&!slot?.running)||
    Boolean(paused&&snapshot.login_blocked&&!slot.account_exception);
  const refreshButton=$("manual-wlc-refresh"), statusNode=$("manual-wlc-refresh-status");
  const refresh=slot?.manual_refresh;
  const phase=refresh?.state;
  const seconds=Number.isFinite(refresh?.cooldown_seconds)?Math.max(0,refresh.cooldown_seconds):0;
  const messages={
    queued:"수집 요청 대기 중",
    collecting:"현재 수집 진행 중",
    reconnecting:"기존 재연결 진행 중",
    cooldown:"다시 요청 가능까지 "+seconds+"초",
    quiet_schedule:"저빈도 수집 시간 · 다음 자동 수집 대기",
  };
  const caption=paused?"":(messages[phase]||"");
  if(statusNode.textContent!==caption)statusNode.textContent=caption;
  const spinning=phase==="queued"||phase==="collecting";
  statusNode.classList.toggle("device-refresh-pending",spinning&&!paused);
  refreshButton.disabled=blocked||edited||paused||!slot?.running||phase!=="ready"||snapshot.testing;
  const focusButton=$("collection-focus"), focusState=slot?.collection_focus;
  const focusing=focusState?.active===true;
  focusButton.hidden=!focusing&&(!slot?.running||paused);
  focusButton.textContent=focusing?"이 장비 집중 관찰 종료":"이 장비 15분 집중 관찰";
  focusButton.disabled=blocked||edited||paused||!focusState?.eligible||snapshot.testing;
  const focusStatus=$("collection-focus-status");
  focusStatus.hidden=focusButton.hidden&&!focusState?.reason;
  const focusMessages={expired:"15분 집중 관찰 종료 · 기본 주기 복귀",cpu_protection:"CPU 보호로 집중 관찰 종료",
    quiet_schedule:"저빈도 수집 시간 · 집중 관찰 종료",collection_stopped:"수집 중단으로 집중 관찰 종료"};
  const focusText=focusing?"CPU·Radio 집중 관찰 중 · 약 "+Math.ceil(focusState.remaining_seconds/60)+"분 남음":
    (focusMessages[focusState?.reason]||(snapshot?.quiet_collection?.active?"저빈도 수집 시간에는 집중 관찰을 시작할 수 없습니다.":
      "최근 CPU가 70% 미만인 활성 WLC 한 대만 가능"));
  if(focusStatus.textContent!==focusText)focusStatus.textContent=focusText;
  $("remove").disabled = !active()?.profile || busy || !!snapshot?.testing || edited;
  $("configuration-draft").hidden = !edited||wizardVisible();
  renderDeviceControl(slot,blocked||edited||snapshot?.testing);
  renderRegistrationDefaults();
  groupEditor.controls();
  siteEditor.controls();
  renderSettingsDraft();
  renderFirstSetup();
}
let exceptionContext="";
function renderExceptionControls(blocked){
  if(!$("wlc-exception-panel"))return;
  const slot=active(),target=slot?.profile;
  const key=target?target.id+"|"+target.host:"";
  if(key!==exceptionContext){
    exceptionContext=key;
    $("recheck-password").value="";
    $("wlc-exception-user").value="";
    $("wlc-exception-password").value="";
    $("wlc-exception-remember").checked=false;
  }
  const override=slot?.account_exception;
  const state=slot?.exception_status;
  const refused=slot?.registration_review?.state==="auth_failed";
  $("review-account-options").hidden=$("shared-account-back").hidden=$("individual-account-back").hidden=!refused;
  $("review-shared-account").disabled=blocked||appendVisible;
  $("review-individual-account").disabled=blocked||edited||!!snapshot?.testing||!slot?.can_set_exception||state==="testing";
  const labels={testing:"선택 WLC 인증 확인 중",collect_waiting:"인증 성공 · 현황에서 정기 수집 시작 가능",
    collect_starting:"인증 성공 · 수집 시작 중",collect_started:"수집 연결 확인 · 첫 관측 대기",
    collect_failed:"인증 성공 · 수집 시작 실패",
    auth_failed:"인증 실패 · 기존 설정 유지",key_changed:"SSH 키 변경 · 기존 설정 유지",
    close_failed:"SSH 세션 종료 미확인",role_held:"장비 유형·조회 권한 확인 필요",
    unsaved:"새 계정을 저장하지 못했습니다",cancelled:"인증 확인 취소"};
  $("wlc-exception-scope").textContent=target?(target.id+" ("+target.host+") · "+
    (slot.running&&slot.observed_at&&!slot.stale&&slot.observation==="정상 관측"?"정상 관측":
      labels[state]||(override?"개별 계정 "+override.username:"공통 계정"))):"등록된 장비를 선택하세요.";
  $("wlc-exception-fields").disabled=blocked||edited||!!snapshot?.testing||!slot?.can_set_exception||state==="testing";
  $("wlc-exception-revert").disabled=blocked||edited||!!snapshot?.testing||!override||state==="testing";
  $("wlc-exception-diag").disabled=!target||!window.awqmOpenWlcDiagnostics;
}
if($("wlc-exception-panel")){
  $("wlc-exception-apply").onclick=async()=>{
    const slot=active();
    if(!slot?.can_set_exception)return;
    const user=$("wlc-exception-user"),password=$("wlc-exception-password");
    if(!user.value.trim()||!password.value){status("개별 사용자 이름과 비밀번호를 입력하세요.");return;}
    const data={action:"test_wlc_exception",id:slot.id,username:user.value.trim(),
                password:password.value,remember:$("wlc-exception-remember").checked};
    if(unifiedShell){
      data.host=slot.profile.host;
      data.revision=snapshot.observation_scope_revision;
    }
    password.value="";
    busy=true;renderControls();
    try{await api(data);status("선택 WLC의 인증만 확인합니다. 수집 성공과는 별개입니다.");}
    catch{status("개별 계정 확인을 요청하지 못했습니다. 해당 WLC 상태를 다시 확인하세요.");}
    finally{data.password="";busy=false;await refresh();}
  };
  $("wlc-exception-revert").onclick=async()=>{
    const slot=active();if(!slot?.account_exception)return;
    busy=true;renderControls();
    const data={action:"revert_wlc_exception",id:slot.id};
    if(unifiedShell){data.host=slot.profile.host;data.revision=snapshot.observation_scope_revision;}
    try{await api(data);status("이 WLC만 공통 계정으로 복귀했습니다.");}
    catch{status("공통 계정 복귀를 완료하지 못했습니다.");}
    finally{busy=false;await refresh();}
  };
  $("wlc-exception-diag").onclick=()=>{const slot=active();if(slot)window.awqmOpenWlcDiagnostics?.(slot.id);};
  window.awqmSelectWlcAccount=id=>{
    if(!snapshot?.slots.some(s=>s.id===id))return;
    attentionOnly=false;
    $("wlc-exception-panel").open=true;
    select(id);
    requestAnimationFrame(()=>{
      if(view!=="settings"||currentTab!=="devices")return;
      $("wlc-exception-panel").querySelector("summary").focus({preventScroll:true});
      $("wlc-exception-panel").scrollIntoView({block:"nearest"});
    });
  };
}
function connectionStages(slot) {
  const waiting = ["waiting", "대기"];
  const pending = ["checking", "연결 확인 중"];
  const passed = ["passed", "성공 ✓"];
  const failed = hint => ["failed", "실패 ✕ · " + hint];
  const unverified = hint => ["unknown", "미확인 · " + hint];
  const outcome = slot?.test_status;
  if (outcome === "testing") return [pending, waiting, waiting];
  if (outcome === "unreachable") return [
    failed("IP·포트·방화벽을 확인하세요. SSH 응답 문제일 수도 있습니다."), waiting, waiting];
  if (outcome === "key_changed" || outcome === "ssh_algorithm_incompatible") return [
    passed, failed("호스트 키 또는 장비 SSH 설정을 확인하세요."), waiting];
  if (outcome === "auth_failed") return [
    passed, failed("조회 계정의 이름과 비밀번호를 확인하세요."), waiting];
  if (outcome === "auth_blocked") return [
    waiting, unverified("공통 계정 확인 전 로그인 보류"), waiting];
  // A current authenticated session is evidence of network/SSH access. A successful
  // probe only queried the hostname; it cannot attest to AP information permission.
  const authenticated = outcome === "success" || (
    ["failed", "close_failed"].includes(outcome) && slot.connection?.startsWith("SSH 인증 성공"));
  if (!authenticated) {
    if (outcome === "failed" || outcome === "close_failed") {
      return [unverified("연결 상태를 확인하세요."), unverified("로그인 확인을 완료하지 못했습니다."), waiting];
    }
    return [waiting, waiting, waiting];
  }
  const scope = slot.preflight ? "호스트 이름 응답" : "AP 정보는 이 시험에서 조회하지 않음";
  const lookup = slot.hostname_status === "confirmed" ? ["passed","성공 ✓ · " + scope] :
    slot.hostname_status === "permission_denied" ? failed("호스트 이름 조회 권한을 확인하세요. " + scope) :
    unverified("호스트 이름 응답을 확인하지 못했습니다. " + scope);
  return [passed, passed, lookup];
}
function preflightStages(result) {
  const paging={
    completed_no_error:["passed","오류 없이 완료"],
    denied:["failed","권한 거부 · 일시적으로 대용량 조회 간격을 늘립니다."],
    unsupported:["unknown","장비 미지원 · 일시적으로 대용량 조회 간격을 늘립니다."],
    not_attempted:["unknown","현재 CLI 모드에서 시도하지 않음"],
  };
  const command={
    parsed:["passed","조회 성공"],
    partial:["unknown","일부 응답 · 전체 성공 미확인"],
    parse_error:["unknown","응답 형식 미확인"],
    permission_denied:["failed","조회 권한 부족"],
    unsupported:["unknown","명령 미지원"],
    transport_error:["failed","CLI 통신 실패"],
    cpu_protection:["unknown","CPU 보호로 미실행"],
    budget_deferred:["unknown","시간 한도로 미실행"],
  };
  const label=(map,key)=>Object.hasOwn(map,key)?map[key]:["unknown","미확인"];
  return [label(paging,result.paging),...["cpu","radio","active"].map(key=>label(command,result[key]))];
}
function renderConnectionChecks(slot) {
  const panel = $("wlc-connection-checks");
  panel.hidden = !slot || slot.test_status === "untested";
  const stages = $("wlc-connection-stages");
  if (panel.hidden) {stages.replaceChildren();return;}
  const labels = ["네트워크 도달 (IP·포트)", "SSH 로그인", "조회 권한 (호스트 이름)"];
  const result = connectionStages(slot);
  if(slot.preflight){
    labels.push("세션 페이징","CPU 조회","Radio 조회","활성 AP 조회");
    result.push(...preflightStages(slot.preflight));
  }
  if (Array.from(stages.children).every((item, i) => item.dataset.state === result[i]?.[0] &&
      item.textContent === labels[i] + " · " + result[i][1]) && stages.children.length === labels.length) return;
  stages.replaceChildren(...result.map(([state, status], i) => {
    const item = el("li", labels[i] + " · " + status);
    item.dataset.state = state;
    return item;
  }));
}
function deviceAttentionState(slot){
  if(!slot?.profile||slot.collection_paused)return null;
  if(slot.registration_review?.state==="trust_required"||
    ["key_changed","trust_required"].includes(slot.role_check?.reason))return "trust_required";
  if(slot.registration_review?.state==="start_failed")return "start_failed";
  const live={auth_failed:"auth_failed",auth_blocked:"not_attempted",unreachable:"unreachable",
    key_changed:"trust_required",role_held:"role_unknown",ssh_algorithm_incompatible:"ssh_algorithm_incompatible",
    close_failed:"close_failed",failed:"connection_failed"};
  if(Object.hasOwn(live,slot.test_status))return live[slot.test_status];
  if(slot.status==="인증 실패"||slot.connection==="SSH 인증 실패")return "auth_failed";
  const review=slot.registration_review?.state;
  return review!=null&&review!=="verified_mm"&&review!=="verified_wlc"?review:null;
}
function needsRegistrationAttention(slot){return deviceAttentionState(slot)!==null;}
function attentionLabel(state){
  if(state==="ssh_algorithm_incompatible")return "SSH 알고리즘 불일치 · 연결 확인 필요";
  return registrationLabels[state]||"연결 확인 필요";
}
function attentionInstruction(state){
  if(state==="auth_failed")return "선택 장비의 개별 계정 또는 공통 계정을 확인하세요.";
  if(state==="not_attempted")return "앞 장비의 연결 문제를 해결한 뒤 이 장비의 연결을 다시 확인하세요.";
  if(state==="role_unknown"||state==="role_conflict")return "장비 유형을 확인한 다음 조회 권한을 재확인하세요.";
  if(state==="trust_required")return "장비 SSH 키를 직접 확인한 다음 연결을 재검증하세요.";
  if(state==="identified_mm"||state==="identified_wlc"||state==="role_blocked")return "장비의 읽기 전용 조회 권한을 확인하세요.";
  if(state==="close_failed")return "장비 연결 종료를 확인한 뒤 다시 조회하세요.";
  if(state==="ssh_algorithm_incompatible")return "장비의 SSH 알고리즘 호환성을 확인하세요.";
  if(state==="unreachable")return "장비 IP 및 네트워크 응답을 확인하세요.";
  return state?"선택 장비의 연결 상태를 재확인하세요.":"현황에서 이 장비의 정기 수집을 시작하거나 중지하세요.";
}
const deviceTableCollator=new Intl.Collator("ko",{numeric:true});
function renderTestResults() {
  const rows = $("test-results"), slots = snapshot.slots.filter(slot => slot.profile);
  const order=$("device-health-sort").value;
  if(order==="name-asc"||order==="name-desc"){
    const sign=order==="name-asc"?1:-1;
    slots.sort((a,b)=>sign*deviceTableCollator.compare(deviceName(a),deviceName(b)) ||
      deviceTableCollator.compare(a.id,b.id));
  }
  const checkNeeded=needsRegistrationAttention;
  // Stable partition: keep the user's secondary order within each section.
  if(unifiedShell)slots.sort((a,b)=>Number(checkNeeded(b))-Number(checkNeeded(a)));
  const attention=slots.filter(checkNeeded);
  const filter=$("device-attention-only");
  if(!attention.length)attentionOnly=false;
  filter.hidden=!attention.length;
  filter.setAttribute("aria-pressed",String(attentionOnly));
  filter.textContent=attentionOnly?"등록 장비 전체 보기":"확인 필요 "+attention.length+"대만 보기";
  const focusedControl=unifiedShell&&rows.contains(document.activeElement)?
    {id:document.activeElement?.dataset?.settingDeviceId,action:document.activeElement?.dataset?.settingDeviceAction}:null;
  rows.replaceChildren();
  if (!slots.length) {
    const row = el("tr"), cell = el("td", "등록된 WLC가 없습니다.");
    cell.colSpan = 4;
    row.append(cell); rows.append(row);
  }
  for (const slot of slots) {
    if(attentionOnly&&!checkNeeded(slot))continue;
    const row = el("tr");
    row.dataset.id = slot.id;
    row.dataset.testStatus = slot.test_status;
    if (slot.running && slot.connection === "SSH 인증 성공") row.dataset.connected = "true";
    if (!slot.stale && slot.running && slot.observation === "정상 관측") row.dataset.observation = "ok";
    if (slot.stale || slot.observation?.startsWith("부분 관측")) row.dataset.observation = "partial";
    const pending = ["pending","testing","skipped","auth_blocked"].includes(slot.test_status);
    const connection = slot.collection_paused?"사용자 일시정지":
      pending ? testLabels[slot.test_status] : connectionText(slot);
    const session=slot.ssh_session, close=session?.last_close;
    const occupancy=session?.limit===1&&[0,1].includes(session.active)?" · SSH "+session.active+"/1":"";
    const lastClose=close==="closed"?" · 직전 정상 종료":close==="unconfirmed"?" · 종료 미확인":"";
    const registration=unifiedShell?slot.registration_review?.state:null;
    const attention=unifiedShell?deviceAttentionState(slot):null;
    row.dataset.attention=attention?"true":"false";
    if(registration!=null) row.dataset.registrationReview=slot.collection_paused?"paused":attention?"needs-confirmation":"verified";
    // A generic attention grouping must not hide the verified live failure.
    // A successful SSH login followed by CLI open failure is distinct from
    // connection refusal, timeout, or an unattempted registration.
    const reviewLabel=slot.collection_paused?"사용자 일시정지":
      slot.status==="CLI 열기 실패"&&attention==="connection_failed"?connection:
      attention?attentionLabel(attention):null;
    const verifiedNotStarted=unifiedShell&&["verified_mm","verified_wlc"].includes(registration)&&!slot.running&&!attention;
    const observation=slot.collection_paused?"사용자 일시정지 · 미수집":attention?"확인 필요":
      verifiedNotStarted?"수집 시작 전":observationText(slot);
    for (const value of [deviceName(slot), identityStatus(slot), (reviewLabel??(verifiedNotStarted?"연결 확인 완료":connection))+occupancy+lastClose, observation])
      row.append(el("td",value));
    if(unifiedShell){
      const choose=el("button",deviceName(slot));choose.className="settings-device-choice";
      choose.type="button";choose.setAttribute("aria-pressed",String(selected===slot.id));
      choose.setAttribute("aria-label",deviceName(slot)+" 상세 보기");
      choose.dataset.settingDeviceId=slot.id;choose.dataset.settingDeviceAction="detail";
      choose.disabled=Boolean(busy||snapshot.handoff_pending);
      choose.onclick=()=>selectDeviceDetail(slot.id);
      row.firstElementChild.replaceChildren(choose);
      row.dataset.settingsSelected=String(selected===slot.id);
    }
    const editSite=el("button","지점·건물 표시명 편집");
    editSite.type="button";editSite.dataset.settingDeviceId=slot.id;editSite.dataset.settingDeviceAction="site-edit";
    editSite.setAttribute("aria-label",deviceName(slot)+" 지점·건물 표시명 편집");
    editSite.disabled=Boolean(busy||edited||snapshot.handoff_pending);
    editSite.addEventListener("click",()=>siteEditor.chooseRow(slot.id,slot.profile.host));
    row.firstElementChild.append(" ",editSite);
    const review=slot.registration_review;
    if(unifiedShell && review?.state==="role_unknown" && review.can_choose_role===true){
      const controls=el("div",null,"panel-tools");
      const guarded=busy||edited||snapshot.testing||snapshot.handoff_pending||slot.collection_paused;
      const target={id:slot.id,host:slot.profile.host,revision:snapshot.observation_scope_revision};
      if(review.requested_role)controls.append(el("span",review.requested_role.toUpperCase()+" 선택 · 조회 확인 전"));
      for(const role of ["mm","wlc"]){
        const button=el("button",role.toUpperCase()+"로 선택");
        button.type="button";button.dataset.settingDeviceId=slot.id;button.dataset.settingDeviceAction="role-"+role;button.disabled=Boolean(guarded);
        button.onclick=()=>act({action:"choose_device_batch_role",role,...target},"유형 선택을 저장했습니다. 조회 확인 전에는 수집하지 않습니다.");
        controls.append(button);
      }
      if(review.requested_role){
        const verify=el("button","선택 유형 재확인");
        verify.type="button";verify.dataset.settingDeviceId=slot.id;verify.dataset.settingDeviceAction="role-recheck";verify.disabled=Boolean(guarded);
        verify.onclick=()=>act({action:"recheck_device_batch_role",...target},"선택한 장비만 조회를 확인합니다.");
        controls.append(verify);
      }
      row.lastElementChild.append(controls);
    }
    rows.append(row);
  }
  if(focusedControl?.id&&document.activeElement===document.body){
    const controls=[...rows.querySelectorAll("[data-setting-device-id]")].filter(b=>b.dataset.settingDeviceId===focusedControl.id&&!b.disabled);
    (controls.find(b=>b.dataset.settingDeviceAction===focusedControl.action)||controls.find(b=>b.dataset.settingDeviceAction==="detail"))?.focus({preventScroll:true});
  }
  const verified=slots.filter(s=>!checkNeeded(s)&&!s.collection_paused&&verifiedConnection(s)).length;
  const paused=slots.filter(s=>s.collection_paused).length;
  const unchecked=slots.length-verified-attention.length-paused;
  const counts=["등록 "+slots.length+"대","연결 확인 완료 "+verified+"대","확인 필요 "+attention.length+"대"];
  if(unchecked)counts.push("연결 확인 전 "+unchecked+"대");
  if(paused)counts.push("사용자 일시정지 "+paused+"대");
  counts.push("수집 중 "+slots.filter(s=>s.running&&!s.collection_paused).length+"대");
  if(snapshot.testing)counts.push("연결 확인 중");
  if(snapshot.login_blocked)counts.push("공통 계정 인증 거부로 추가 로그인 보류");
  $("test-summary").textContent=counts.join(" · ");
  const slot=active(),heading=$("settings-device-selected-title");
  if(heading&&slot){
    const state=deviceAttentionState(slot);
    const label=deviceControlState(slot);
    const instruction=slot.collection_paused?"사용자 승인 후에만 선택 장비를 재개하세요.":attentionInstruction(state);
    const next=$("settings-device-selected-next"),reason=$("settings-device-selected-reason");
    if(heading.textContent!==deviceName(slot))heading.textContent=deviceName(slot);
    if(reason.textContent!==label)reason.textContent=label;
    if(next.textContent!==instruction)next.textContent=instruction;
  }
  renderConnectionChecks(slot);
  window.AwqmDiagnosticDom?.configureTable?.(rows.closest("table"), "devices-status");
}
const sourceLabels = {
  parsed:"조회 성공", parse_error:"응답 해석 실패", permission_denied:"권한 부족", unsupported:"명령 미지원",
  transport_error:"CLI 통신 실패", budget_deferred:"시간 한도로 보류", cpu_protection:"CPU 보호로 보류",
  not_run:"미실행", disabled:"수집 비활성화", configuration_unavailable:"설정 확인 불가"
};
const parseReasonLabels = {
  RESPONSE_EMPTY:"장비 응답이 비어 있음",
  RESPONSE_INVALID:"응답 크기 또는 자료형 오류",
  CLI_ERROR_RESPONSE:"CLI 오류 응답",
  PAGING_INCOMPLETE:"페이지 표시 또는 제어문자가 남음",
  TABLE_TITLE_MISSING:"예상 표 제목 없음",
  TABLE_TITLE_AMBIGUOUS:"반복 표의 연속성 미확인",
  TABLE_HEADER_UNRECOGNIZED:"필수 열 누락 또는 표 머리글 줄바꿈",
  TABLE_HEADER_MISMATCH:"반복 머리글의 열 구조 불일치",
  TABLE_ROW_LAYOUT:"데이터 행 줄바꿈 또는 예상 밖의 구분선",
  TABLE_FOOTER_MISSING:"표 끝의 합계 없음",
  TABLE_FOOTER_AMBIGUOUS:"표 끝의 합계가 여러 번 나타남",
  TABLE_SHADOW_MISMATCH:"두 파서의 표 해석이 다름", TABLE_ROW_COUNT_MISMATCH:"합계와 수신한 행 수가 다름",
  MULTIPLE_TABLE_BLOCKS:"여러 표 구획 감지",
  UNEXPECTED_TRAILING_DATA:"알려진 범례·부가 통계 외의 데이터 감지",
  TABLE_LEGEND_UNSUPPORTED:"미지원 범례 구조 감지",
  CLI_RESPONSE_MIXED:"다른 명령 응답 혼입 감지",
  CLI_BOUNDARY_UNCONFIRMED:"명령 응답 경계 미확인",
  FIELD_INVALID:"필드 값 또는 단위를 해석할 수 없음",
  CAPTURE_INCOMPLETE:"수집 완결성 미확인",
  AMBIGUOUS_TABLE_BLOCKS:"반복 표의 연결 근거 부족",
  AMBIGUOUS_COLUMN_BOUNDARY:"열 경계 불명확",
  SCHEMA_VALIDATION_FAILED:"유효한 레코드로 변환한 행 없음",
  PROMPT_TRUNCATION_SUSPECTED:"프롬프트 경계에서 응답이 끊긴 것으로 추정"
};
const warningLabels = {
  BSS_SECONDARY_TOTAL_MISMATCH:"단말 수 일부 불일치", CLI_DELAY_EARLY_WARNING:"응답 지연 2회 연속", PARSER_AFTER_FIRMWARE_CHANGE:"최근 ArubaOS 버전 변경 후 응답 해석 실패"
};
const secondaryLabels = {
  matched:"일치", mismatched:"불일치", not_comparable:"비교 불가", not_present:"부가 합계 미확인"
};
const diagAllowlist = [
  "parser_contract","command_key","reason_code","warning_codes","title_count","title_line_numbers",
  "header_count","header_column_count","page_transition_count","repeated_headers_accepted",
  "received_row_count","primary_footer_count","declared_row_count","secondary_totals_present",
  "secondary_consistency","prompt_status","echo_status","no_paging_status","received_bytes",
  "elapsed_ms","attempt_at","last_success_at","source_kind","field_validated","structure"
];
const expandedDiagnostics = new Set();
function deviceStructureLines(info) {
  // Preserve the collected rows if the optional structure formatter failed to load.
  return typeof cliStructureLines === "function" ? cliStructureLines(info)
    : ["구조 진단을 불러오지 못했습니다. 브라우저를 새로고침하세요."];
}
function safeDiagnosticsCopy(diag) {
  const out = {};
  for (const key of diagAllowlist) out[key] = diag[key] ?? null;
  out.warning_codes = Array.isArray(diag.warning_codes) ? diag.warning_codes.filter(w => w in warningLabels) : [];
  out.title_line_numbers = Array.isArray(diag.title_line_numbers) ? diag.title_line_numbers.slice(0, 20) : [];
  out.field_validated = false;
  return out;
}
async function copyDiagnostics(diag) {
  const payload = JSON.stringify(safeDiagnosticsCopy(diag), null, 2);
  window.__awqmLastCopiedDiagnostics = payload;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(payload);
    } else {
      const box = document.createElement("textarea");
      box.value = payload;
      box.setAttribute("readonly", "");
      box.style.position = "fixed";
      box.style.opacity = "0";
      document.body.append(box);
      box.select();
      document.execCommand("copy");
      box.remove();
    }
    status("구조 진단 정보를 복사했습니다. 원문과 식별정보는 포함되지 않습니다.");
  } catch (_) {
    status("클립보드 복사를 완료하지 못했습니다. 상세 항목을 확인하세요.");
  }
}
function metric(value, unit = "") {
  return value == null ? "미확인" : String(value) + unit;
}
function sourceStateText(slot, source) {
  const diag = source.diagnostics || null;
  if (slot.current_command === source.command) return "조회 중";
  const code = source.reason_code || diag?.reason_code || null;
  let state = sourceLabels[source.status] || "미측정";
  if (source.status === "partial") {
    const stage = diag?.structure?.stage2;
    state = stage ? "부분 조회 · 유효 " + stage.parsed_record_count + "건 · 제외 " + stage.dropped_row_count + "행" : "부분 조회";
  } else if (source.status === "parsed") {
    const repeated = diag?.repeated_headers_accepted;
    if (typeof repeated === "number" && repeated > 0) {
      state = source.rows != null
        ? "조회 성공 · " + source.rows + "건 확인 · 반복 머리글 처리 " + repeated + "회"
        : "조회 성공 · 반복 머리글 처리 " + repeated + "회";
      if (source.command === "show ap radio-summary" && diag.primary_footer_count === 1 &&
          Number.isInteger(source.rows) && source.rows === diag.received_row_count && source.rows === diag.declared_row_count) {
        state += " · Total Radios 일치";
      }
    } else if (source.rows === 0) {
      state = "조회 성공 · 0건 확인";
    } else if (source.rows != null) {
      state = "조회 성공 · " + source.rows + "건 확인";
    }
    const warnings = Array.isArray(diag?.warning_codes) ? diag.warning_codes : [];
    for (const w of warnings) {
      if (warningLabels[w]) state += " · " + warningLabels[w];
    }
  } else if (source.status === "parse_error") {
    const cause = diag?.structure?.reason_code;
    if (typeof structureReasons !== "undefined" && structureReasons[cause]) {
      state = "응답 해석 실패 · " + cause + " · " + structureReasons[cause];
    } else if (code === "TABLE_ROW_COUNT_MISMATCH" && diag?.received_row_count != null && diag?.declared_row_count != null) {
      state = "응답 해석 실패 · 수신 " + diag.received_row_count + "행 / 합계 " + diag.declared_row_count + "행";
    } else if (code && parseReasonLabels[code]) {
      state = "응답 해석 실패 · " + parseReasonLabels[code];
    }
  } else if (source.status === "transport_error") {
    if (diag?.structure?.reason_code === "PROMPT_TRUNCATION_SUSPECTED") {
      state = "CLI 수신 실패 · PROMPT_TRUNCATION_SUSPECTED";
    } else if ((code === "CLI_BOUNDARY_UNCONFIRMED" || code === "CLI_RESPONSE_MIXED") && parseReasonLabels[code]) {
      state = "CLI 수신 실패 · " + parseReasonLabels[code];
    }
  }
  if (source.last_success_at && (source.stale || slot.stale || !slot.running || !["parsed","partial"].includes(source.status))) {
    state += " · 이전 값";
  }
  if(source.status==="parse_error"&&diag?.warning_codes?.includes("PARSER_AFTER_FIRMWARE_CHANGE"))
    state+=" · "+warningLabels.PARSER_AFTER_FIRMWARE_CHANGE;
  return state;
}
function diagnosticsCell(slotId, source) {
  const cell = el("td");
  const diag = source.diagnostics;
  if (!diag || typeof diag !== "object") {
    cell.textContent = "—";
    return cell;
  }
  const key = slotId + ":" + source.command;
  const details = el("details");
  details.className = "diag-details";
  details.open = expandedDiagnostics.has(key);
  details.addEventListener("toggle", () => {
    if (details.open) expandedDiagnostics.add(key);
    else expandedDiagnostics.delete(key);
  });
  details.append(el("summary", "진단 상세"));
  const list = el("ul");
  list.className = "diag-list";
  const safe = safeDiagnosticsCopy(diag);
  const codeText = safe.reason_code
    ? safe.reason_code + (parseReasonLabels[safe.reason_code] ? " · " + parseReasonLabels[safe.reason_code] : "")
    : "없음";
  const warnText = safe.warning_codes.length
    ? safe.warning_codes.map(w => w + " (" + warningLabels[w] + ")").join(", ")
    : "없음";
  const linesText = safe.title_line_numbers.length ? " (줄: " + safe.title_line_numbers.join(", ") + ")" : "";
  const items = [
    "오류 코드: " + codeText,
    "경고: " + warnText,
    "페이지 경계 처리: " + metric(safe.page_transition_count, "회") + " · 반복 머리글: " + metric(safe.repeated_headers_accepted, "회"),
    "제목/머리글: 제목 " + metric(safe.title_count, "회") + linesText + " · 머리글 " + metric(safe.header_count, "회") + " · 열 " + metric(safe.header_column_count, "개"),
    "행수/합계: 수신 " + metric(safe.received_row_count, "행") + " / 합계 " + metric(safe.declared_row_count, "행") + " · 부가 합계: " + (secondaryLabels[safe.secondary_consistency] || "미확인"),
    "수신 상태: 프롬프트 " + (safe.prompt_status || "미확인") + " · 에코 " + (safe.echo_status || "미확인") + " · no paging " + (safe.no_paging_status || "미확인"),
    "출처: " + (safe.source_kind || "미확인") + " · 현장 검증을 거치지 않은 자료입니다."
  ];
  for (const text of items.concat(deviceStructureLines(safe.structure))) list.append(el("li", text));
  details.append(list);
  const copyBtn = el("button", "진단 정보 복사");
  copyBtn.type = "button";
  copyBtn.className = "copy-diag";
  copyBtn.dataset.command = source.command;
  copyBtn.addEventListener("click", () => copyDiagnostics(diag));
  details.append(copyBtn);
  cell.append(details);
  return cell;
}
function timestamp(value) {
  return value ? new Date(value * 1000).toLocaleString("ko-KR") : "—";
}
function connectionText(slot) {
  if (slot.isolated) return slot.connection || "세션 격리 · 재시도 또는 AWQM 종료로 정리";
  if (slot.error_code === "ssh_algorithm_incompatible") return slot.connection || "SSH 알고리즘 불일치";
  if (slot.retry_at) return "연결 끊김 · 재접속 예정 " + timestamp(slot.retry_at);
  if (slot.status === "CLI 열기 실패") return slot.connection + " · CLI 열기 실패";
  return slot.connection;
}
function observationText(slot) {
  if (slot.status === "중지됨") return slot.observed_at ? "정기 수집 중지 · 이전 값" : "정기 수집 중지 · 미측정";
  if (slot.stale && slot.observed_at) {
    if (!slot.running || slot.retry_at || slot.status === "재접속 중") return "관측 중단 · 이전 값";
    if (!slot.current_command) return "갱신 지연 · 이전 값";
  }
  const text = [slot.observation || "미측정"];
  if (slot.paging_status === "denied") text.push("페이지 끄기 거부 · 대용량 조회 간격 2배 · AAA 읽기 전용 권한 확인");
  if (slot.paging_status === "unsupported") text.push("페이지 끄기 미지원 · 대용량 조회 간격 2배");
  if (slot.current_command) text.push("조회 중 " + slot.current_command);
  if (slot.stale && slot.observed_at) text.push("이전 값");
  return text.join(" · ");
}
function captureSummaryText(source) {
  const cap = source.capture;
  if (!cap) return "—";
  if (cap.availability === "collecting") {
    return cap.captured_at ? "수집 중 · 이전 " + timestamp(cap.captured_at) : "수집 중";
  }
  if (cap.availability === "evicted") return "보관 한도로 제거";
  if (cap.availability === "revoked") return "폐기됨";
  if (cap.availability === "unattributable") {
    return cap.captured_at ? "귀속 불명확 · 이전 " + timestamp(cap.captured_at) : "귀속 불명확";
  }
  if (cap.availability === "capacity_limited") {
    return cap.captured_at ? "용량 한도 · 이전 " + timestamp(cap.captured_at) : "용량 한도로 미보관";
  }
  if (!cap.captured_at) return "—";
  const parts = [timestamp(cap.captured_at)];
  if (cap.relation === "previous_attempt") parts.push("이전 시도");
  if (cap.truncated) parts.push("보관 제한");
  return parts.join(" · ");
}
function appendSourceRows(body, slot, sources, searching) {
  for (const [index, source] of sources.entries()) {
    const row = el("tr");
    row.dataset.command = source.command || "";
    row.dataset.slot = slot.id;
    if (searching && index === 0) {
      const origin = el("td", (slot.hostname || slot.id) + " (" + (slot.observed_host || slot.profile.host) + ")");
      origin.rowSpan = sources.length;
      row.append(origin);
    }
    const state = sourceStateText(slot, source);
    const next = slot.running && !slot.retry_at ? source.next_due_at : null;
    for (const value of [source.label, state, timestamp(source.last_success_at), captureSummaryText(source), timestamp(next)])
      row.append(el("td", value));
    const diagnostic = diagnosticsCell(slot.id, source);
    const openCapture = el("button", "수집 원문 보기");
    openCapture.type = "button";
    openCapture.className = "raw-open";
    openCapture.addEventListener("click", () => window.localCapture?.open(slot, source));
    diagnostic.append(openCapture);
    row.append(diagnostic);
    body.append(row);
  }
}
function renderSources(slot, data) {
  const body = $("source-results");
  body.replaceChildren();
  const searching = data.scope === "all";
  $("search-source-header").hidden = !searching;
  let slots = slot ? [slot] : [];
  if (searching) {
    const slotsOnPage = new Set(data.source_slots);
    slots = snapshot.slots.filter(origin => !slotsOnPage.size || slotsOnPage.has(origin.id));
  }
  for (const origin of slots) {
    const sources = searching ? origin.sources.filter(s => searchSources[data.name].includes(s.command)) : origin.sources;
    appendSourceRows(body, origin, sources, searching);
  }
  const hasRows = Boolean(body.childElementCount);
  const panel = $("source-diagnostics-panel");
  if (panel) panel.hidden = !hasRows;
  $("source-summary").hidden = !hasRows;
}
function emptyMessage(slot, table) {
  const byTable = {"AP":["활성 AP","AP 목록"],"Radio":["Radio"],"SSID / BSSID":["단말","SSID / BSSID"]};
  const names = byTable[table];
  if (!slot || !names) return "미측정";
  const sources = (slot.sources || []).filter(s => names.includes(s.label));
  if (sources.length === names.length && sources.every(s => s.status === "parsed" && s.rows === 0))
    return slot.stale || !slot.running ? "이전 관측 0건" : "0건 확인";
  return "미측정 · 항목별 수집 상태를 확인하세요.";
}
function render() {
  if(!snapshot)return;
    const ownershipLabels={idle:"수집 대기",active:"로컬 수집 중",draining:"연결 종료 중",close_unconfirmed:"종료 미확인 · AWQM 종료 필요"};
  if (view === "settings") syncSettingsVisibility(currentTab);
  renderControls();
  $("collection-ownership").textContent = ownershipLabels[snapshot.local_ownership] || "수집 상태 미확인";
  groupEditor.sync();
  siteEditor.sync();
  renderTestResults();
  if (!unifiedShell) {
    const cards=$("cards");cards.replaceChildren();
    if (!snapshot.slots.length) cards.append(el("p", "등록된 WLC가 없습니다."));
    for(const s of snapshot.slots) {
      const card=el("div");card.className="kpi";
      card.append(el("strong",deviceName(s)),el("p",identityStatus(s)),el("p",connectionText(s)),el("p",observationText(s)));
      const b=el("button","관측 보기");b.type="button";b.addEventListener("click",()=>{select(s.id);show("observations");});card.append(b);
      cards.append(card);
    }
  }
  syncDeviceMenus();
  syncRawHistoryChoices();
  renderLocalPeriods();
  if(!alertsEdited)$("alerts-enabled").checked=!!snapshot.alerts_enabled;
  const history=$("alert-history");
  history.replaceChildren();
  if(!snapshot.alerts?.length)history.append(el("p","현재 실행 중 기록된 수집 오류 없음"));
  else {
    const list=el("ul");
    for(const alert of snapshot.alerts)list.append(el("li",new Date(alert.at*1000).toLocaleString("ko-KR")+" · "+alert.id+" · "+alert.status));
    history.append(list);
  }
  const s=active();
  renderStorageWarning();
  // Keep monitor, credentials, raw-view leases and storage status live even with no legacy rows.
  if(unifiedShell && $("observations").hidden)return;

  if (observationMessage) return;
  const data=snapshot.table;
  observationFilters.render(data.name, data);
  $("observed").textContent=data.scope==="all"?"전체 WLC 검색 · 출처별 관측 (통합/장애 확정 아님)":s
    ? [deviceName(s),connectionText(s),observationText(s),
      s.next_poll_at && s.running && !s.retry_at ? "다음 수집 " + timestamp(s.next_poll_at) : ""].filter(Boolean).join(" · ")
    : "등록된 WLC가 없습니다.";
  renderSources(s, data);
  const table=$("readings");table.replaceChildren();
  if (data.scope !== "all" && data.id !== selected) {
    $("page").textContent = "관측 결과 조회 중";
    $("previous").disabled = true; $("next").disabled = true;
    return;
  }
  const thead=el("thead"), h=el("tr");for(const title of data.headers)h.append(el("th",title));thead.append(h);table.append(thead);
  const tbody=el("tbody");for(const row of data.rows){const tr=el("tr");for(const value of row)tr.append(el("td",value));tbody.append(tr);}table.append(tbody);
  if (!data.rows.length) {
    const filtered = data.filters.band !== "all" || data.filters.ssid.kind === "exact";
    const empty = el("td", filtered ? "필터 조건에 맞는 관측이 없습니다." :
      data.scope === "all" ? "검색 결과가 없습니다." : emptyMessage(s, data.name));
    empty.colSpan = Math.max(1, data.headers.length);
    const tr = el("tr"); tr.append(empty); tbody.append(tr);
  }
  const key = {장비:"wlc", AP:"ap", Radio:"radio", "SSID / BSSID":"bss", "명령 결과":"commands"}[data.name];
  if (key && data.headers.length) {
    window.AwqmDiagnosticDom?.configureTable?.(table, "devices-" + key + (data.scope === "all" ? "-all" : "-slot"));
  }
  $("page").textContent=data.total+"행 · "+(page+1)+"/"+Math.max(1,Math.ceil(data.total/data.page_size));
  $("previous").disabled=page===0;$("next").disabled=(page+1)*data.page_size>=data.total;
}
function observationPending(message) {
  observationMessage = message;
  $("page").textContent = message;
  $("previous").disabled = true;
  $("next").disabled = true;
  $("readings").replaceChildren();
  $("source-results").replaceChildren();
  const diagPanel = $("source-diagnostics-panel");
  if (diagPanel) diagPanel.hidden = true;
  $("source-summary").hidden = true;
  $("observed").textContent = "";
  observationFilters.render($("table").value, null);
}
function resetObservationScope() {
  window.localCapture?.clear();
  const diagPanel = $("source-diagnostics-panel");
  if (diagPanel) diagPanel.open = false;
  ++sequence;
  displayedRequest = null;
  page = 0;
  observationFilters.reset();
  resetSearch();
  observationPending("관측 결과 조회 중");
}
function discardSession() {
  unconfirmedStart=null;
  selectionInitialized=openTargetsOnLoad=false;
  startRevision=null;
  $("selected-start-check").hidden=true;
  closeSelectedRetry();
  window.awqmDeviceScopeChanged?.(true);
  resetObservationScope();
  scopeKey = null;
  bssOwner = null;
  snapshot = null;
  startFailure = readFailure = "";
  renderStorageWarning();
  firstSetup = false;
  wizardStep = 1;
  clearWizardReview();
  closeStartPrompt();
  selectedStarts.clear();
  registrationReceipt=null;
  lastControlKey="";
  appendVisible=attentionOnly=false;
  $("registration-complete").hidden=true;
  $("device-health").hidden=true;
  for(const id of ["overview-start-options","settings-device-selected-title","settings-device-selected-reason","settings-device-selected-next",
      "device-control-state","device-control-result","registration-message","registration-defaults","registration-breakdown",
      "registration-guidance","registration-existing","registration-account","registration-counts","wizard-address-result"])$(id)?.replaceChildren();
  $("recheck-password").value="";
  renderConnectionChecks(null);
  groupEditor.reset();
  siteEditor.reset();
  selected = null;settingsDefaultChosen=false;
  displayedConfig = "";
  edited = alertsEdited = false;
  pendingAlertValue = null;
  $("alerts-save-state").textContent = "";
  for (const id of ["password", "username", "hosts","wlc-exception-user","wlc-exception-password"]) if($(id))$(id).value = "";
  $("remember").checked = false;
  $("append-device-hosts").value="";
  $("append-device-password").value="";
  clearAppendReview();
  $("device-health-sort").value="";
  $("append-device-result").textContent="";
  for (const id of ["cards","test-results","test-summary","alert-history","observed-slot","slot","collection-slot",
                    "credential-note","desktop-storage","group-page"]) $(id).replaceChildren();
  renderControls();
}
function readRequest(table) {
  const common = {table, page, filters:observationFilters.effective(table)};
  return searchQuery ? {action:"search", query:searchQuery, ...common} : {action:"read", id:selected, ...common};
}
function refusedAccount(slot) {
  return !slot.running && deviceAttentionState(slot)==="auth_failed";
}
function headerState(data) {
  const hc=data.header_control;
  if (!hc || !["no_devices","stopped","running","handoff"].includes(hc.state)
      || !Array.isArray(hc.controllers) || hc.device_count!==data.slots.length
      || hc.controllers.length!==data.slots.length
      || hc.controllers.some((c,i)=>c.id!==data.slots[i].id)
      || (hc.state!=="handoff" && (hc.state==="no_devices")!==(data.slots.length===0))
      || typeof hc.has_password!=="boolean" || !Number.isSafeInteger(data.observation_scope_revision)) return null;
  // The badge, notice and available action must describe the same roster.
  // Individually paused WLCs persist in profiles. A tray pause only covers
  // the active targets, and must never unpause a profile.
  const scope=collectionScope(), slots=collectionSlots();
  const trayCount=slots.filter(s=>s.tray_paused).length;
  const paused=slots.filter(s=>s.collection_paused||s.tray_paused).length;
  const running=slots.filter(s=>s.running&&!s.collection_paused&&!s.tray_paused).length;
  const refused=slots.find(refusedAccount);
  const accountRequired=Boolean(data.login_blocked||refused);
  const individuallyPaused=paused>0&&paused===slots.length&&!hc.tray_paused;
  const caption=accountRequired?"계정 확인 필요":trayCount&&!running?(scope?trayCount+"대 일시정지 중":"전체 수집 일시정지"):
    individuallyPaused?paused+"대 일시정지 중":
    running?running+"대 수집 중"+(paused?" · "+paused+"대 일시정지":""):
    paused?paused+"대 일시정지 · 나머지 수집 시작 전":"수집 시작 전";
  const state=!scope||hc.state==="handoff"?hc.state:!slots.length?"unavailable":
    running||slots.some(s=>s.collection_pending)?"running":"stopped";
  return {
    state, scope, revision:data.observation_scope_revision, has_password:hc.has_password,
    caption,paused,individuallyPaused,accountRequired,accountId:refused?.id,
    selectionToken:data.selection_token,
    remember:hc.remember, tray_paused:trayCount>0, resumeBlocked:hc.tray_paused&&!trayCount,
    reboot_observation_active:hc.reboot_observation_active,
    controllers:slots.map(s=>({
      id:s.id,hostname:s.hostname||s.id,running:s.running,paused:s.collection_paused,
      trayPaused:s.tray_paused,review:Boolean(s.registration_review),
      protected:Boolean(data.login_blocked&&!s.account_exception)
    })),
  };
}
let collectionSeenAt=0;
function publishCollection(data){
    publishOperatorLocal({
      seenAt:collectionSeenAt, interval:data.interval,
      header_control:headerState(data),
      handoff:data.handoff_pending === true,
      testing:data.testing === true,
      slots:collectionSlots().map(({id,running,stale,connection,observed_at,current_command,retry_at,next_poll_at,can_start,isolated,last_transport_failure_at,collection_paused,tray_paused})=>({
        id,running,stale,connection,observed_at,current_command:Boolean(current_command),retry_at,next_poll_at,can_start,isolated,last_transport_failure_at,collection_paused,tray_paused
      })),
    });
}
async function refresh() {
  if(desktopStopping)return;
  const table=$("table").value, order=++sequence;
  const request = readRequest(table);
  let errorStateClosed = false;
  if (JSON.stringify(request) !== displayedRequest) observationPending("관측 결과 조회 중");
  try {
    const [data] = await Promise.all([
      api(request),
      window.localCapture?.checkLease()
    ]);
    if(order!==sequence)return;
    if(bssOwner && table==="SSID / BSSID" && (data.table.scope!=="slot" || data.table.id!==bssOwner)) {
      bssOwner=null;
      selected=null;
      resetObservationScope();
      if(view==="observations"){
        show("overview");
        $("scope-note").textContent="선택한 WLC가 등록 범위에서 사라졌습니다. WLC를 다시 선택하세요.";
      }
      return refresh();
    }
    const nextScope = JSON.stringify([data.observation_scope_revision, data.handoff_pending, data.account,
      data.slots.map(slot => [slot.id, slot.profile.host])]);
    if (scopeKey !== null && scopeKey !== nextScope) {
      scopeKey = nextScope;
      window.awqmDeviceScopeChanged?.(false);
      resetObservationScope();
      return refresh();
    }
    scopeKey = nextScope;
    observationMessage = "";
    const initial = snapshot === null;
    readFailure = "";
    if (data.handoff_pending || (snapshot?.slots.length && !data.slots.length) ||
        (snapshot?.history_storage?.suspended === true && data.history_storage?.suspended === false) ||
        (!snapshot?.slots.some(slot => slot.running) && data.slots.some(slot => slot.running && slot.test_status === "success")))
      startFailure = "";
    snapshot = data;
    reconcileAlerts(data.alerts_enabled);
    if(!initial&&firstSetup&&data.slots.length){
      // A registration response may have been lost. Never offer another commit
      // over a changed roster or carry the initial password into account editing.
      clearWizardReview(true);
      edited=false;
      displayedConfig="";
    }
    firstSetup=!data.slots.length;
    if(firstSetup&&!initial&&!edited)wizardStep=1;
    if(registrationReceipt && registrationReceipt.revision!==data.observation_scope_revision)registrationReceipt=null;
    collectionSeenAt=Date.now()/1000;
    publishCollection(data);
    const priorSelected=data.slots.some(s=>s.id===selected);
    const firstReview=unifiedShell&&view==="settings"&&!priorSelected?
      data.slots.find(needsRegistrationAttention):null;
    selected = firstReview?.id || (data.table.scope === "slot" ? data.table.id :
      (priorSelected ? selected : data.slots[0]?.id || null));
    page = data.table.page;
    displayedRequest = JSON.stringify(readRequest(table));
    // Preserve the base revision throughout a draft. A background refresh
    // must not turn another tab's additions into removals on this screen.
    const configKey = JSON.stringify([data.observation_scope_revision, data.account, data.slots.map(s => s.profile.host)]);
    if (initial || (!edited && displayedConfig !== configKey)) {
      fill();
      displayedConfig = configKey;
    }
    window.awqmSyncRegisteredWlcs?.(data.slots || []);
    if (initial) {
      $("alerts-save-state").textContent = "";
      const first = data.slots.find(s => s.profile);
      if (!unifiedShell) show(location.pathname === "/devices" || !first || !data.account.has_password ? "settings" : "overview");
    }
    render();
    if ((initial || loading) && (!unifiedShell || ["settings","observations","operations"].includes(view))) {
      const registered = data.slots.filter(slot => slot.profile);
      if (!registered.length) status("");
      else if (!data.account.has_password) status("등록된 WLC에 사용할 공통 비밀번호를 입력하세요.");
      else if (data.testing) status("등록된 WLC에 차례로 연결하고 있습니다.");
      else if (registered.some(slot => slot.observed_at)) status("현재 PC에서 수집한 실제 장비 상태입니다.");
      else if (registered.some(slot => slot.running)) status("WLC의 첫 관측을 기다리고 있습니다.");
      else status("");
    }
    loading=false;
  } catch(error) {
    if(order===sequence) {
      readFailure = error.unavailable && !error.sessionClosed ? error.message : "";
      publishOperatorLocal(null);
      renderStorageWarning();
      loading=true;
      if (error.sessionClosed) {errorStateClosed = true; discardSession();}
      displayedRequest = null;
      observationPending("관측 결과를 조회할 수 없습니다.");
      status(readFailure && !startFailure ? "" : error.message);
    }
  }
  finally {
    if (order === sequence) {
      clearTimeout(pollTimer);
      if (!document.hidden && !errorStateClosed) pollTimer = setTimeout(() => {
        if (!document.hidden) refresh();
      }, snapshot?.testing || snapshot?.slots.some(s => s.current_command||["queued","collecting"].includes(s.manual_refresh?.state)) ? 800 : 3000);
    }
  }
}
async function act(data, message, after) {
  if(desktopStopping || busy || !snapshot) return;
  busy = true;
  syncRawHistoryChoices();
  auditIncomplete=false;
  ++sequence;
  clearTimeout(pollTimer);
  const controls = ["slot","observed-slot"];
  for(const id of controls) $(id).disabled = true;
  renderControls();
  try {
    if (typeof data === "function") await data();
    else await api(data);
    if (["configure", "remove"].includes(data.action)) {
      window.awqmDeviceScopeChanged?.(false);
      resetObservationScope();
      scopeKey = null;
    }
    if (data.action === "configure") {
      $("password").value = "";
      edited = false;
      displayedConfig = "";
    }
    if(after) await after();
    status((typeof message==="function"?message():message)+(auditIncomplete?" 변경 기록은 저장하지 못했습니다.":""));
  } catch(error) {
    if (error.sessionClosed) discardSession();
    if (!desktopStopping && !error.startReported) status(error.message);
  }
  finally {
    // Keep input locked until the saved snapshot replaces the pre-save state.
    try { await refresh(); }
    finally {
      busy = false;
      for(const id of controls) $(id).disabled = false;
      render();
    }
  }
}
let rosterPreviewPending = false;
async function configure() {
  if (busy || rosterPreviewPending || !snapshot || firstSetup) return;
  try {
    const data = collectConfiguration();
    if(data.revision!==snapshot.observation_scope_revision){
      status("다른 화면에서 장비 구성이 바뀌었습니다. 되돌리기로 최신 목록을 확인한 뒤 다시 입력하세요.");
      return;
    }
    const saved=snapshot.slots.filter(slot=>slot.profile).map(slot=>slot.profile.host);
    const previous=new Set(saved), hosts=new Set(data.hosts);
    const removed=saved.filter(host=>!hosts.has(host)).length;
    const added=data.hosts.filter(host=>!previous.has(host)).length;
    const reordered=!added&&!removed&&data.hosts.some((host,index)=>host!==saved[index]);
    const accountChanged=data.username!==(snapshot.account.username||"");
    const rememberChanged=data.remember!==Boolean(snapshot.account.remember);
    if(added||removed||reordered||accountChanged||data.password||rememberChanged){
      const diff=["WLC "+saved.length+"대 → "+data.hosts.length+"대"];
      if(added)diff.push("추가 "+added+"대");
      if(removed)diff.push("등록 삭제 "+removed+"대");
      if(reordered)diff.push("장비 순서 변경");
      if(saved.length && (added || removed || reordered)){
        const revision = snapshot.observation_scope_revision;
        if(data.hosts.length <= 256){
          rosterPreviewPending = true;
          let preview;
          try {
            preview = await api({action:"preview_roster_replacement", hosts:data.hosts,
              username:data.username, revision});
          } finally { rosterPreviewPending = false; }
          if(busy || !snapshot || snapshot.observation_scope_revision !== revision
              || JSON.stringify(collectConfiguration()) !== JSON.stringify(data)){
            status("장비 목록 또는 입력이 바뀌었습니다. 변경 영향을 다시 확인하세요.");
            return;
          }
          const c = preview.counts;
          diff.splice(0, diff.length, "WLC "+c.existing+"대 → "+(c.retained+c.added)+"대", "유지 "+c.retained+"대");
          if(c.added)diff.push("추가 "+c.added+"대");
          if(c.removed)diff.push("등록 삭제 "+c.removed+"대");
          if(reordered && !c.added && !c.removed)diff.push("장비 순서 변경");
          diff.push("해제될 표시 그룹 "+c.lost_groups+"개", "해제될 개별 계정 예외 "+c.lost_exceptions+"개");
          if(preview.removed_running) diff.push("삭제 대상 중 수집 실행 "+preview.removed_running+"대");
          if(preview.batch_cancelled_if_applied) diff.push("진행 중인 일괄 연결 확인 취소");
          if(preview.probe_cancelled_if_applied) diff.push("진행 중인 개별 계정 확인 취소");
        } else {
          diff.push("이 목록은 상세 영향 미리보기 범위를 초과했습니다.");
        }
        if(accountChanged || data.password) diff.push("공통 계정 변경으로 추가 수집이 중단될 수 있습니다.");
      }
      if(accountChanged)diff.push("공통 조회 계정 변경");
      if(data.password)diff.push(snapshot.account.has_password?"비밀번호: 교체":"비밀번호: 새로 등록");
      if(rememberChanged)diff.push("비밀번호 저장: "+(data.remember?"꺼짐 → 켜짐":"켜짐 → 꺼짐"));
      if(accountChanged||data.password){
        const affected=snapshot.slots.filter(slot=>slot.running&&(!slot.account_exception||
          slot.account_exception.username.toLowerCase()===data.username.toLowerCase())).length;
        if(affected)diff.push("기존 수집 최대 "+affected+"대가 중지됩니다. 저장 후 현황에서 다시 시작하세요.");
        if(snapshot.slots.some(slot=>slot.registration_review))diff.push("등록 확인 대기 장비의 연결을 다시 확인하세요.");
      }
      const action="저장할까요?";
      // This is the existing local confirmation surface, not a second request.
      // Summarize the edit without rendering addresses, account names or credentials.
      if(!confirm(diff.join(" · ")+"\n"+action))return;
    }
    await act(data,"공통 계정과 WLC 목록을 저장했습니다. 정기 수집은 현황에서 시작하세요.");
  } catch (error) { status(error.message); }
}
/* Display groups stay local to this Windows profile. Opening this editor never
   changes monitoring, starts SSH, or promotes configured roles to observations. */
const groupEditor = (() => {
  let data = null, scope = null, current = "", dirty = false, pending = false, generation = 0;
  let members = new Set(), pageIndex = 0;
  const pageSize = 30;
  const notify = (message, success = false) => {
    $("group-status").dataset.success = String(success);
    $("group-status").textContent = message;
  };
  function controls() {
    const locked = !snapshot || pending || busy || !data || snapshot.handoff_pending || edited;
    $("group-fields").disabled = locked || snapshot.slots.length < 2;
    $("group-choice").disabled = locked;
    $("group-delete").disabled = !current;
    $("group-reload").disabled = pending || !snapshot || busy;
  }
  function renderMembers() {
    const query = $("group-search").value.trim().toLowerCase();
    const rows = snapshot.slots.filter(slot =>
      (slot.id + " " + deviceName(slot)).toLowerCase().includes(query));
    const pages = Math.max(1, Math.ceil(rows.length / pageSize));
    pageIndex = Math.min(pages - 1, Math.max(0, pageIndex));
    const list = $("group-members");
    list.replaceChildren();
    const count = () => {
      $("group-page").textContent = "선택 " + members.size + "대 · 검색 " + rows.length +
        "대 · " + (pageIndex + 1) + " / " + pages;
    };
    for (const slot of rows.slice(pageIndex * pageSize, (pageIndex + 1) * pageSize)) {
      const label = el("label"), box = el("input");
      box.type = "checkbox";
      box.value = slot.id;
      box.checked = members.has(slot.id);
      box.addEventListener("change", () => {
        if (box.checked) members.add(slot.id);
        else members.delete(slot.id);
        count();
      });
      label.className = "check";
      label.append(box, slot.id + " · " + deviceName(slot));
      list.append(label);
    }
    count();
    $("group-prev").disabled = !pageIndex;
    $("group-next").disabled = pageIndex + 1 >= pages;
  }
  function kindChanged() {
    const ha = $("group-type").value === "ha";
    $("group-pair").hidden = !ha;
    $("group-cluster").hidden = ha;
    if (!ha) renderMembers();
  }
  function edit(id) {
    const group = data.groups.find(item => item.id === id);
    current = group?.id || "";
    $("group-choice").value = current;
    $("group-id").value = current;
    $("group-name").value = group?.name || "";
    $("group-type").value = group?.type || "ha";
    for (const role of ["Active", "Standby"]) {
      const menu = $("group-" + role.toLowerCase());
      menu.replaceChildren(new Option("장비 선택", ""));
      for (const slot of snapshot.slots) menu.append(new Option(slot.id + " · " + deviceName(slot), slot.id));
      menu.value = group?.members.find(member => member.role === role)?.controller || "";
    }
    $("group-search").value = "";
    members = new Set(group?.members.map(member => member.controller) || []);
    pageIndex = 0;
    dirty = false;
    kindChanged();
    controls();
    notify("");
  }
  function reset() {
    generation++;
    data = scope = null;
    pending = dirty = false;
    current = "";
    members.clear();
    for (const id of ["group-members", "group-active", "group-standby", "group-choice"]) $(id).replaceChildren();
    for (const id of ["group-id", "group-name", "group-search"]) $(id).value = "";
    notify("");
    controls();
  }
  async function load(id = "", success = "") {
    if (pending || !snapshot) return;
    const order = ++generation;
    pending = true;
    controls();
    notify("등록된 그룹을 확인하는 중입니다.");
    try {
      const result = await api({action:"display_groups"});
      if (generation !== order) return;
      data = result;
      scope = scopeKey;
      const menu = $("group-choice");
      menu.replaceChildren(new Option("새 그룹", ""));
      for (const group of data.groups) {
        menu.append(new Option(group.name + " · " + group.id, group.id));
      }
      edit(id);
      notify(success, Boolean(success));
    } catch (error) {
      if (generation !== order) return;
      if (error.sessionClosed) discardSession();
      else notify(error.message);
    } finally {
      if (generation === order) {
        pending = false;
        controls();
      }
    }
  }
  function sync() {
    if (scope !== null && scope !== scopeKey) reset();
    if (!snapshot || $("settings").hidden) return;
    $("group-panel").hidden = currentTab !== "devices" || !snapshot.slots.length;
    if ($("group-panel").hidden || !$("group-panel").open) return;
    if (!data && !pending && !$("group-status").textContent) load();
    controls();
    if (snapshot.handoff_pending) notify("연결 종료 중에는 로컬 그룹을 편집할 수 없습니다.");
    else if (edited) notify("장비 관리에서 계정과 장비 변경을 먼저 저장하세요.");
    else if (snapshot.slots.length < 2) notify("장비 관리에서 WLC를 두 대 이상 등록하세요.");
  }
  async function save(remove) {
    if (pending || $("group-fields").disabled || !data) return;
    if (remove && (!current || !confirm("이 그룹 표시를 해제할까요? 장비와 수집은 유지됩니다."))) return;
    const groups = data.groups.filter(group => group.id !== current);
    const id = $("group-id").value.trim();
    if (!remove) {
      const type = $("group-type").value;
      const selections = type === "ha"
        ? [{controller:$("group-active").value,role:"Active"}, {controller:$("group-standby").value,role:"Standby"}]
        : [...members].map(controller => ({controller,role:""}));
      groups.push({id, type, name:$("group-name").value.trim(), members:selections});
    }
    const order = ++generation;
    pending = true;
    controls();
    notify("저장 중입니다.");
    try {
      await api({action:"set_display_groups", groups, revision:data.revision});
      if (generation !== order) return;
      pending = dirty = false;
      await load(remove ? "" : id, remove ? "그룹 표시를 해제했습니다." : "그룹을 저장했습니다.");
    } catch (error) {
      if (generation !== order) return;
      if (error.sessionClosed) discardSession();
      else notify(error.message);
    } finally {
      if (generation === order) {
        pending = false;
        controls();
      }
    }
  }
  const discard = () => !dirty || confirm("저장하지 않은 그룹 편집을 취소할까요?");
  $("group-fields").addEventListener("input", event => {
    if (event.target === $("group-search")) return;
    dirty = true;
    notify("저장하지 않은 그룹 변경이 있습니다.");
  });
  $("group-choice").addEventListener("change", event => {
    if (discard()) edit(event.target.value);
    else event.target.value = current;
  });
  $("group-search").addEventListener("input", () => { pageIndex = 0; renderMembers(); });
  $("group-type").addEventListener("change", kindChanged);
  $("group-prev").addEventListener("click", () => { pageIndex--; renderMembers(); });
  $("group-next").addEventListener("click", () => { pageIndex++; renderMembers(); });
  $("group-reload").addEventListener("click", () => { if (discard()) load(current); });
  $("group-save").addEventListener("click", () => save(false));
  $("group-delete").addEventListener("click", () => save(true));
  return {sync, reset, controls, isDirty: () => dirty};
})();

// Display-only site metadata has its own roster revision and cannot submit credentials.
const siteEditor = (() => {
  const panel=$("wlc-site-editor"), chooser=$("wlc-site-controller"), field=$("wlc-site-name");
  const note=$("wlc-site-status"), save=$("wlc-site-save"), clear=$("wlc-site-clear");
  const reload=$("wlc-site-reload");
  let state=null, roster=null, selected="", selectedHost="", working=false, saving=false, sequence=0;
  const hostFor=id=>snapshot?.slots.find(slot=>slot.id===id)?.profile?.host||"";
  const open=()=>panel.open && view==="settings" && currentTab==="devices" && $("group-panel").open && !$("settings").hidden;
  const committed=()=>state && Object.hasOwn(state.group_names,selected) ? state.group_names[selected] : "";
  const dirty=()=>Boolean(state && selected && field.value.trim()!==committed());
  const say=(message,success=false)=>{note.textContent=message;note.dataset.success=String(success);};
  function controls() {
    const active=Boolean(snapshot?.slots?.length) && open();
    const locked=!active || !state || working || busy || edited || snapshot.handoff_pending;
    $("wlc-site-fields").disabled=locked;
    reload.disabled=!active || working || busy;
    save.disabled=locked || !selected || !dirty() || !field.value.trim();
    clear.disabled=locked || !selected || !committed();
  }
  function reset() {
    sequence++;state=roster=null;selected=selectedHost="";working=saving=false;
    chooser.replaceChildren();field.value="";say("");controls();
  }
  function paint(id) {
    chooser.replaceChildren(...snapshot.slots.map(slot=>new Option(slot.id+" · "+deviceName(slot),slot.id)));
    selected=snapshot.slots.some(slot=>slot.id===id) ? id : (snapshot.slots[0]?.id || "");
    selectedHost=hostFor(selected);
    chooser.value=selected;
    field.value=committed();
  }
  async function load(message="", previous=selected, focus=false) {
    if (working || !open() || !snapshot?.slots?.length) return;
    const epoch=++sequence, key=scopeKey;
    roster=key;working=true;controls();
    say("지점·건물 표시명을 확인하는 중입니다.");
    try {
      const result=await api({action:"wlc_sites"});
      if (sequence!==epoch || key!==scopeKey || !open()) return;
      state=result;
      paint(previous);
      say(message,Boolean(message));

    } catch (error) {
      if (sequence!==epoch || key!==scopeKey || !open()) return;
      if (error.sessionClosed) discardSession();
      else {state=null;say(error.message);}
    } finally {
      if (sequence===epoch) {working=false;controls();if(focus&&state)field.focus({preventScroll:true});}
    }
  }
  function sync() {
    if (!open() || (roster!==null && roster!==scopeKey)) {
      if (state || roster!==null || working) reset();
    }
    if (open() && !state && !working && !note.textContent) {
      if (snapshot && !snapshot.slots.length) say("지점·건물 이름을 지정하려면 먼저 WLC를 등록하세요.");
      else load();
    }
    controls();
  }
  async function change(remove) {
    if ((remove ? clear : save).disabled || !state || !open()) return;
    if(!selectedHost||hostFor(selected)!==selectedHost||roster!==scopeKey){
      say("등록 장비가 바뀌었습니다. 새로 불러오세요.");return;
    }
    const name=remove?"":field.value.trim();
    const epoch=++sequence, key=scopeKey;
    working=saving=true;controls();say("저장 중입니다.");
    try {
      const result=await api({action:"set_wlc_site_row",id:selected,host:selectedHost,group_name:name,revision:state.revision});
      if (sequence!==epoch || key!==scopeKey || !open()) return;
      state={group_names:result.group_names,revision:result.revision};
      field.value=committed();
      say(remove?"지점·건물 표시명을 해제했습니다.":"지점·건물 표시명을 저장했습니다.",true);
    } catch(error) {
      if (sequence!==epoch || key!==scopeKey || !open()) return;
      if (error.sessionClosed) discardSession();
      else say(error.message);
    } finally {
      if (epoch===sequence) {working=saving=false;controls();}
    }
  }
  function chooseRow(id,host){
    const row=snapshot?.slots.find(slot=>slot.id===id&&slot.profile?.host===host);
    if(!row||busy||edited||snapshot.handoff_pending||working)return;
    if(dirty()&&selected!==id&&!confirm("저장하지 않은 지점·건물 편집을 취소할까요?"))return;
    $("group-panel").open=true;panel.open=true;
    if(state&&roster===scopeKey){
      if(selected!==id)paint(id);
      controls();field.focus({preventScroll:true});
    }else{
      void load("",id,true);
    }
    panel.scrollIntoView({block:"nearest"});
  }
  chooser.addEventListener("change",()=>{
    if (dirty() && !confirm("저장하지 않은 지점·건물 편집을 취소할까요?")) chooser.value=selected;
    else {selected=chooser.value;selectedHost=hostFor(selected);field.value=committed();say("");}
    controls();
  });
  panel.querySelector("summary").addEventListener("click",event=>{
    if (panel.open && (working || (dirty() && !confirm("저장하지 않은 지점·건물 편집을 취소할까요?"))))
      event.preventDefault();
  });
  panel.addEventListener("toggle",sync);
  field.addEventListener("input",()=>{say("");controls();});
  reload.addEventListener("click",()=>{if (!dirty() || confirm("저장하지 않은 지점·건물 편집을 취소할까요?")) load();});
  save.addEventListener("click",()=>change(false));
  clear.addEventListener("click",()=>change(true));
  return {sync,reset,controls,chooseRow,isDirty:dirty,isSaving:()=>saving};
})();


if (!unifiedShell) $("device-nav").addEventListener("click", e => {
  const next = e.target.dataset.view;
  if (next && next !== view && confirmDiscardSettings()) show(next);
});
if (unifiedShell) {
  window.awqmConfirmDiscardDeviceEdits = confirmDiscardSettings;
  window.awqmHasUnsavedDeviceDraft = () => Boolean(edited);
  window.awqmDeviceApi = async data => {
    try { return await api(data); }
    catch (error) {
      if (error.sessionClosed) discardSession();
      throw error;
    }
  };
  window.awqmRefreshDevices = typeof refresh === "function" ? (() => refresh()) : null;
  window.awqmDiagnosticsHelpers = {
    sourceStateText,
    diagnosticsCell,
    captureSummaryText,
    timestamp,
    deviceName,
    getSnapshot: () => snapshot,
    retryCollection: retryRunningCollection,
  };
  // The observation workspace follows a long dashboard. Keep its warning next to the header.
  $("operator-history-storage-warning").after($("observation-storage-warning"));
  window.awqmRenderStorageWarning = renderStorageWarning;
  window.awqmDevicePanel = showDevicePanel;
  window.awqmClientAction = data=>api(data,true);
  window.awqmDisplayPreferences = {
    read: () => api({action:"display_preferences"}),
    save: preferences => api({action:"set_display_preferences", preferences}),
    backupColumns: () => api({action:"backup_observation_columns"}),
    restoreColumns: (columns, revision) => api({action:"restore_observation_columns", columns, revision}),
    releaseNotice: () => api({action:"dashboard_release_notice"}),
  };
  window.awqmShowBss = ({controller,band,q,risk_status,freshness}) => {
    if(controller && !snapshot?.slots.some(slot=>slot.id===controller)){
      bssOwner=null;observationFilters.reset();
      return "선택한 WLC가 현재 장비 등록 범위에 없습니다. WLC를 다시 선택하세요.";
    }
    if(controller && q)return "SSID 검색어는 전체 WLC 검색에 적용됩니다. 선택한 WLC의 SSID 목록을 보려면 검색어를 지우세요.";
    if(risk_status || freshness)return "SSID 표에는 Radio 정책·관측 상태가 연결되지 않습니다. 해당 범위를 해제한 뒤 조회하세요.";
    if(!observationFilters.applyBand(band || "all"))return "SSID 표에는 선택한 대역의 관측 필터가 없습니다.";
    bssOwner=controller || null;
    if(bssOwner)selected=bssOwner;
    $("table").value="SSID / BSSID";
    resetSearch();
    if(q){searchQuery=q;$("observation-query").value=q;}
    show("observations");
    if(view==="observations"){setCommandBrowser(true);refresh();}
    return "";
  };
}

$("group-panel").addEventListener("toggle", () => {groupEditor.sync(); siteEditor.sync();});
$("collection-slot").addEventListener("change",()=>select($("collection-slot").value));
$("slot").addEventListener("change",()=>select($("slot").value));
function setDeviceRole(role){
  const slot=active();
  if(!slot?.profile || !["mm","wlc"].includes(role))return;
  if(!window.confirm(deviceName(slot)+"의 등록 유형을 "+role.toUpperCase()+"로 바꿀까요? 이 장비의 연결과 예약을 중지하고 임시 관측 자료를 지웁니다.")){
    renderControls();return;
  }
  act({action:"device_role",id:slot.id,host:slot.profile.host,role}, "장비 유형을 변경했습니다. 연결을 확인한 뒤 정기 수집을 시작하세요.");
}
$("device-role")?.addEventListener("change",()=>setDeviceRole($("device-role").value));
$("device-role-switch")?.addEventListener("click",()=>setDeviceRole(active()?.role_check?.observed));
if ($("wlc-exception-slot")) $("wlc-exception-slot").addEventListener("change",()=>select($("wlc-exception-slot").value));
$("device-attention-only").onclick=()=>{
  attentionOnly=!attentionOnly;
  const first=snapshot?.slots.find(needsRegistrationAttention);
  if(attentionOnly&&first&&!needsRegistrationAttention(active()))select(first.id);
  else renderTestResults();
};
$("device-health-sort").addEventListener("change",()=>{
  if(snapshot)renderTestResults();
});
$("observed-slot").addEventListener("change",()=>select($("observed-slot").value));
$("table").addEventListener("change",()=>{bssOwner=null;if(!searchable.includes($("table").value))resetSearch();page=0;refresh();});
$("observation-search").addEventListener("submit",e=>{
  e.preventDefault();
  const query=$("observation-query").value.trim();
  if(!query){status("검색어를 입력하세요.");return;}
  if(!searchable.includes($("table").value))$("table").value="AP";
  bssOwner=null;searchQuery=query;page=0;refresh();
});
$("clear-search").addEventListener("click",()=>{resetSearch();refresh();});
$("previous").addEventListener("click",()=>{page=Math.max(0,page-1);refresh();});
$("next").addEventListener("click",()=>{page++;refresh();});
if (!unifiedShell) $("refresh").addEventListener("click",refresh);
if (unifiedShell) window.awqmRefreshDevices = refresh;
$("save").addEventListener("click",configure);
$("retry").addEventListener("click", () => act({action:"test_one",id:selected,selection_token:snapshot.selection_token}, "선택한 WLC의 연결을 한 번 확인합니다."));
async function retryRunningCollection(id){
  const slot=snapshot?.slots.find(s=>s.id===id);
  if(!slot?.running||slot.collection_paused||snapshot.handoff_pending)
    throw Error("수집 중인 장비만 다시 조회할 수 있습니다.");
  return api({action:"retry_collection",id,running_only:true,header_revision:snapshot.observation_scope_revision});
}
$("manual-wlc-refresh").addEventListener("click",()=>{
  const slot=active();
  if(!slot?.profile||$("manual-wlc-refresh").disabled)return;
  act(()=>retryRunningCollection(slot.id),"이 장비의 수집 상태를 확인하고 있습니다.");
});
$("collection-focus").addEventListener("click",()=>{
  const slot=active();
  if(!slot?.profile||$("collection-focus").disabled)return;
  const enabled=slot.collection_focus?.active!==true;
  act({action:"collection_focus",id:slot.id,enabled},
      enabled?"15분 집중 관찰을 시작했습니다.":"기본 수집 주기로 돌아갑니다.");
});
function interruptCollection(slot,action){
  const request={action,id:slot.id,header_revision:snapshot.observation_scope_revision,confirm_reboot_observation:false};
  const pausing=action==="pause_wlc";
  if(pausing)request.selection_token=snapshot.selection_token;
  let message=pausing?"이 장비의 수집을 일시정지했습니다.":"조회 중지를 요청했습니다.";
  act(async()=>{
    let reply=await api(request);
    if(reply.requires_reboot_confirmation){
      const warning=reply.warning||"현재 재부팅한 AP의 복구를 관찰 중입니다. 수집을 중지하면 복구 결과를 확인하지 못하고 재부팅 잠금이 유지될 수 있습니다.";
      if(!confirm(warning+"\n"+deviceName(slot)+" 수집을 "+(pausing?"일시정지":"중지")+"할까요?")){
        message="수집을 계속합니다.";
        return;
      }
      reply=await api({...request,confirm_reboot_observation:true});
    }
    if(!reply.ok)throw Error("수집 상태를 다시 확인하세요.");
  },()=>message);
}
$("pause-wlc").addEventListener("click",()=>{
  const slot=active();
  if(!slot?.profile||$("pause-wlc").disabled)return;
  if(!slot.collection_paused)return interruptCollection(slot,"pause_wlc");
  act({action:"resume_wlc",id:slot.id,header_revision:snapshot.observation_scope_revision,selection_token:snapshot.selection_token},
      slot.registration_review?"일시정지를 해제했습니다. 연결 확인을 마친 후 정기 수집 시작을 누르세요.":
      "이 장비의 수집 재개를 요청했습니다.");
});
$("wizard-next").addEventListener("click", async () => {
  if (!wizardVisible() || $("wizard-next").disabled) return;
  const field=$("hosts"), raw=field.value, revision=snapshot.observation_scope_revision;
  checkingAddresses=true;
  $("wizard-next").disabled=true;
  try{
    const plan=await api({action:"preview_device_batch",raw,revision});
    if(!wizardVisible()||field.value!==raw||snapshot?.observation_scope_revision!==revision)return;
    $("wizard-address-result").textContent=addressSummary(plan);
    if(!plan.ready){field.focus();return;}
    wizardStep=2;
    renderFirstSetup();
    $("username").focus();
  }catch(error){
    if(error.sessionClosed)discardSession();
    else if(field.value===raw)$("wizard-address-result").textContent=error.message;
  }finally{checkingAddresses=false;renderFirstSetup();}
});
$("wizard-back").addEventListener("click", () => {
  if (!wizardVisible() || $("wizard-back").disabled) return;
  wizardStep=1;
  clearWizardReview(true);
  $("wizard-address-result").textContent="";
  $("password").value="";
  renderFirstSetup();
  $("hosts").focus();
});
function runSavedCheck(action){
  const login=action==="test_all", button=$(login?"test-all-saved":"preflight");
  if(button.disabled||edited||busy||!snapshot)return;
  act(async()=>{
    const result=await api({action});
    const scope=result?.check_scope;
    $("saved-check-scope").textContent=scope?
      "마지막 요청: "+scope.scheduled+"대 · 건너뜀: 수집 중 "+scope.running+"대 · 일시정지 "+scope.paused+"대":
      "저장된 장비에 대한 일회성 확인을 요청했습니다. 장비별 상태에서 결과를 확인하세요.";
  },login?"저장된 장비의 SSH 로그인 확인을 요청했습니다. 정기 수집은 시작하지 않습니다.":
          "저장된 장비의 기본 조회 권한을 확인합니다. 정기 수집은 시작하지 않습니다.");
}
$("test-all-saved").addEventListener("click",()=>runSavedCheck("test_all"));
$("preflight").addEventListener("click",()=>runSavedCheck("preflight_all"));
$("wizard-test").addEventListener("click", async () => {
  if (!wizardVisible() || $("wizard-test").disabled) return;
  clearWizardReview();
  const generation=wizardGeneration, payload=wizardRegistrationPayload("precheck_device_registration");
  await act(async()=>{
    try{
      if(wizardCancel)await wizardCancel;
      const result=await api(payload);
      if(wizardVisible()&&generation===wizardGeneration&&snapshot.observation_scope_revision===payload.revision)
        showWizardReview(result,payload.revision);
      else cancelRegistrationReview();
    }catch(error){
      if(!error.sessionClosed)$("wizard-address-result").textContent=error.message;
      throw error;
    }finally{delete payload.password;}
  },"장비별 연결 확인 결과를 표시했습니다. 장비는 아직 등록되지 않았습니다.");
  if(wizardReview)$("wizard-start").focus();
});
$("wizard-start").addEventListener("click", async () => {
  if (!wizardVisible() || $("wizard-start").disabled || !wizardReview) return;
  const {receipt,count}=wizardReview;
  const payload={...wizardRegistrationPayload("commit_device_registration"),receipt};
  clearWizardReview();
  await act(async()=>{
    try{
      registrationComplete(await api(payload),count);
      edited=false;
      displayedConfig="";
    }catch(error){
      if(!error.sessionClosed)$("wizard-address-result").textContent=error.message;
      throw error;
    }finally{
      $("password").value="";
      delete payload.password;
    }
  },()=>"장비 "+count+"대를 등록했습니다. 등록 결과에서 연결 상태와 다음 할 일을 확인하세요.");
  if(registrationReceipt&&!$("registration-complete").hidden)$("registration-message").focus();
});
$("stop").addEventListener("click",()=>{
  const slot=active();
  if(slot?.running&&!$("stop").disabled)interruptCollection(slot,"header_stop_one");
});
$("remove").addEventListener("click",()=>{
  const slot=active(), revision=snapshot?.observation_scope_revision;
  if(!slot?.profile || !Number.isSafeInteger(revision))return;
  const {id,host}=slot.profile;
  if(confirm(deviceName(slot)+" 장비 등록을 삭제할까요?"))
    act({action:"remove",id,host,revision},"장비 등록을 삭제했습니다.");
});
let appendChecking = false;
function cancelAppend(){
  clearAppendReview(true);
  $("append-device-password").value="";
  $("append-device-result").textContent="연결 확인을 취소했습니다. 입력한 관리 IP는 남아 있습니다.";
  renderControls();
}
$("show-append").onclick=()=>{
  if(busy||edited||!snapshot?.slots.length)return;
  if(appendVisible&&(appendReview||$("append-device-password").value))cancelAppend();
  appendVisible=!appendVisible;
  syncSettingsVisibility();
  renderControls();
  if(appendVisible)$("append-device-hosts").focus();
};
$("append-cancel-review").onclick=cancelAppend;
for(const id of ["append-device-hosts","append-device-password"])$(id).addEventListener("input",()=>{
  clearAppendReview(true);
  $("append-device-result").textContent="";
  syncAppendRegistration(!snapshot||busy||snapshot.handoff_pending||snapshot.testing);
});
function addressSummary(plan){
  const summary=["신규 "+plan.new_count+"대","이미 등록 "+plan.registered_count+"건","입력 중복 "+plan.duplicate_count+"건"];
  if(plan.invalid_count)summary.push("형식 오류 "+plan.invalid_count+"건: "+
    plan.entries.filter(entry=>entry.state==="invalid").slice(0,8).map(entry=>entry.row+"행 "+entry.column+"번째").join(", "));
  if(plan.over_limit)summary.push("신규 주소를 한 번에 20대씩 나눠 주세요.");
  if(!plan.new_count&&!plan.invalid_count)summary.push("신규 관리 IP를 입력하세요.");
  return summary.join(" · ");
}
$("preview-device-batch").addEventListener("click",async()=>{
  if(!snapshot||busy||edited||snapshot.handoff_pending||!snapshot.slots.length)return;
  const field=$("append-device-hosts"), result=$("append-device-result"), trigger=$("preview-device-batch");
  const raw=field.value, revision=snapshot.observation_scope_revision;
  if(!raw.trim()){ result.textContent="추가할 관리 IP를 입력하세요."; return; }
  trigger.disabled=true;
  try{
    const plan=await api({action:"preview_device_batch",raw,revision});
    if(field.value!==raw||snapshot?.observation_scope_revision!==revision||appendReview)return;
    result.textContent=addressSummary(plan);
  }catch(error){
    if(error.sessionClosed)discardSession();
    else if(field.value===raw)result.textContent=error.message;
  }finally{trigger.disabled=false;}
});
function appendRegistrationPayload(action){
  const payload={action,raw:$("append-device-hosts").value,revision:snapshot.observation_scope_revision};
  if(!snapshot.account.has_password)payload.password=$("append-device-password").value;
  return payload;
}
$("append-confirm-review").addEventListener("click",async()=>{
  if($("append-confirm-review").disabled||!snapshot||!appendReview)return;
  const {receipt,count}=appendReview;
  const payload={...appendRegistrationPayload("commit_device_registration"),receipt};
  clearAppendReview();
  await act(async()=>{
    const output=$("append-device-result");
    try{
      registrationComplete(await api(payload),count);
      $("append-device-hosts").value="";
      output.textContent=count+"대 등록 · 기존 장비와 계정 유지 · 등록 결과를 확인하세요.";
      appendVisible=false;
    }catch(error){
      if(!error.sessionClosed)output.textContent=error.message;
      throw error;
    }finally{
      $("append-device-password").value="";
      delete payload.password;
    }
  },"기존 목록에 확인한 장비를 등록했습니다.");
  if(!appendVisible)$("registration-message").focus();
});
$("append-devices").addEventListener("click",async()=>{
  if(!snapshot||busy||edited||snapshot.handoff_pending||!snapshot.slots.length||$("append-devices").disabled)return;
  const result=$("append-device-result"), revision=snapshot.observation_scope_revision;
  clearAppendReview();
  const serial=appendGeneration,payload=appendRegistrationPayload("precheck_device_registration");
  await act(async()=>{
    appendChecking=true;
    try{
      if(wizardCancel)await wizardCancel;
      const plan=await api({action:"preview_device_batch",raw:payload.raw,revision});
      if(!plan.ready)throw Error(addressSummary(plan));
      const response=await api(payload);
      if(serial!==appendGeneration||view!=="settings"||currentTab!=="devices"||
         snapshot?.observation_scope_revision!==revision){cancelRegistrationReview();return;}
      const list=$("append-review-rows"),{count,message}=registrationRows(response,list);
      list.hidden=false;
      result.textContent=addressSummary(plan)+" · "+message;
      appendReview={receipt:response.receipt,count,revision};
    }catch(error){
      if(!error.sessionClosed)result.textContent=error.message;
      throw error;
    }finally{appendChecking=false;delete payload.password;}
  },"신규 장비 연결 확인 결과를 표시했습니다.");
  if(appendReview)$("append-confirm-review").focus();
});
for (const id of ["username","password","remember","hosts"]) $(id).addEventListener("input", noteEdit);
$("alerts-enabled").addEventListener("change",()=>{
  if (!snapshot) return;
  pendingAlertValue = null;
  alertsEdited = $("alerts-enabled").checked !== Boolean(snapshot.alerts_enabled);
  $("alerts-save-state").textContent = alertsEdited ? "저장하지 않은 변경입니다." : "";
  renderSettingsDraft();
});
$("settings-draft-revert").addEventListener("click",discardSettingsDraft);
$("settings-draft-save").addEventListener("click",()=>{
  if(!snapshot||busy)return;
  if(edited)configure();
  else if(alertsEdited)$("save-alerts").click();
});
function reconcileAlerts(current) {
  if (pendingAlertValue === null || typeof current !== "boolean") return;
  const requested = pendingAlertValue;
  pendingAlertValue = null;
  if (alertsEdited && $("alerts-enabled").checked !== requested) return;
  const value = current ? "켜짐" : "꺼짐";
  if (current === requested) alertsEdited = false;
  $("alerts-save-state").textContent = !alertsEdited
    ? "현재 알림 상태를 확인했습니다 · "+value
    : "저장 확인 불가 · 현재 알림은 "+value+" 상태입니다. 다시 적용하거나 변경을 취소하세요.";
  if ($("notice").textContent === alertUnconfirmed) status("");
}
async function saveWindowsAlerts(enabled) {
  const outcome = $("alerts-save-state");
  pendingAlertValue = null;
  outcome.textContent = "알림 설정 저장 중입니다.";
  try {
    const result = await api({action:"alerts",enabled});
    if (!result?.ok) throw Error("알림 설정 저장 결과를 확인할 수 없습니다.");
  } catch(error) {
    if (error.sessionClosed || error.desktopShutdown || !snapshot || desktopStopping) throw error;
    if (error.alertRejected) {
      outcome.textContent = "저장 확인 불가 · "+error.message;
      throw error;
    }
    pendingAlertValue = enabled;
    outcome.textContent = alertUnconfirmed;
    throw Error(alertUnconfirmed);
  } finally {
    alertReadRevision++;
  }
  // A failed status read after a committed save must not restore the old preference.
  if (!snapshot || desktopStopping) return;
  snapshot.alerts_enabled = enabled;
  alertsEdited = false;
  outcome.textContent = "이 PC의 AWQM 알림 설정을 저장했습니다.";
}
$("cancel-alerts").addEventListener("click",()=>{
  if (busy||!snapshot||!alertsEdited) return;
  alertsEdited=false;
  $("alerts-enabled").checked=Boolean(snapshot.alerts_enabled);
  $("alerts-save-state").textContent=pendingAlertValue === null
    ? "알림 변경 취소 · 화면에 마지막 확인값을 표시합니다."
    : "입력 취소 · 저장 결과를 아직 확인하지 못했습니다. 마지막 확인값을 표시합니다.";
  renderSettingsDraft();
});
$("save-alerts").addEventListener("click",()=>{
  if (!alertsEdited) return;
  const enabled=$("alerts-enabled").checked;
  act(()=>saveWindowsAlerts(enabled),"이 PC의 AWQM 알림 설정을 저장했습니다.");
});
function syncRawHistoryChoices(){
  const reference=$("raw-history-policy-reference");
  const before=snapshot?.raw_history_days;
  if(reference)reference.textContent="이전 Radio 보관 기준: "+([7,14,30].includes(before)?before+"일":before==null?"별도 설정 없음":"확인 필요")+
    " (참고용). 자동 정리하지 않습니다.";
}
observationFilters.render($("table").value, null);
renderControls();
window.awqmDesktopDeviceDraft=()=>edited||alertsEdited||
  Boolean(unifiedShell&&$("append-device-hosts").value.trim())||
  siteEditor.isDirty()||siteEditor.isSaving()||groupEditor.isDirty()||
  Boolean(document.querySelector('[data-edited="1"]'));
window.addEventListener("awqm:desktop-shutdown",()=>{
  const unsaved=window.awqmDesktopDeviceDraft()||window.AwqmUnified.desktopSaveUncertain();
  desktopStopping=true;
  startFailure = readFailure = "";
  renderStorageWarning();
  initialOperatorLocal=null;
  ++sequence;clearTimeout(pollTimer);
  document.querySelectorAll('input[type="password"]').forEach(field=>{field.value="";});
  if(!unifiedShell)$("notice").textContent=unsaved?
    "저장되지 않은 내용이 있을 수 있습니다. 닫기 전에 입력 내용과 저장 결과를 확인하세요.":
    "AWQM 종료 요청을 받아 자동 조회를 중지했습니다. 이 탭을 닫아도 됩니다.";
});
document.addEventListener("visibilitychange", () => {
  clearTimeout(pollTimer);
  if (!document.hidden) refresh();
});
if (!document.hidden) refresh();
