"use strict";
const $ = id => document.getElementById(id);
const token = new URLSearchParams(location.hash.slice(1)).get("settings");
let snapshot = null, selected = null, page = 0, view = "settings", busy = false, loading = false, sequence = 0, intervalEdited = false, alertsEdited = false, searchQuery = "";
const searchable = ["AP","Radio","SSID / BSSID"];
const headings = {overview:"종합 현황",settings:"장비 설정",observations:"실시간 관측",operations:"운영 설정"};
const trustChanges = new Map();
let edited = false, displayedConfig = "", pollTimer;
const testLabels = {
  untested: "미검사", pending: "테스트 대기", testing: "연결 확인 중", success: "연결 성공",
  unreachable: "응답 없음", auth_failed: "인증 실패", key_changed: "SSH 키 변경", failed: "연결 실패",
  skipped: "테스트 보류"
};
function status(message) { $("notice").textContent = message; }
function el(tag, value) {const node=document.createElement(tag);if(value!==undefined)node.textContent=String(value??"—");return node;}
function deviceName(slot) {
  const name = slot.hostname_status === "key_changed" ? null : slot.hostname;
  return (name || "이름 미확인") + " (" + slot.profile.host + ")";
}
function identityStatus(slot) {
  if (slot.hostname_status === "key_changed") return "SSH 키 변경 · 장비 신원 확인 필요";
  const states = {
    confirmed: "이름 확인됨", cached: "저장된 이름",
    permission_denied: "호스트네임 조회 실패 · 권한 부족",
    unsupported: "호스트네임 조회 실패 · 명령 미지원",
    parse_error: "호스트네임 조회 실패 · 응답 형식 미확인",
    transport_error: "호스트네임 조회 실패 · CLI 응답 미수신",
    save_failed: "호스트네임 저장 실패"
  };
  const status = states[slot.hostname_status] || "이름 미확인";
  return slot.hostname && slot.hostname_checked_at
    ? status + " · 마지막 확인 " + new Date(slot.hostname_checked_at * 1000).toLocaleString("ko-KR")
    : status;
}
function syncDeviceMenus() {
  const devices = snapshot.slots;
  const labels = devices.map(deviceName);
  for (const select of [$("slot"), $("observed-slot")]) {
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
async function api(data) {
  if(!token) throw Error("Windows AWQM에서 웹 화면을 다시 여세요.");
  let type = "application/json", body = JSON.stringify(data);
  if (data.action === "configure" && new TextEncoder().encode(body).length > 32768) {
    const {hosts, ...header} = data;
    type = "application/x-ndjson";
    body = [JSON.stringify(header), ...hosts.map(host => JSON.stringify(host))].join("\n");
  }
  const response=await fetch("/api/desktop/devices",{method:"POST",cache:"no-store",
    headers:{"Content-Type":type,"X-AWQM-Settings":token},body});
  const value=await response.json();
  if(!response.ok) throw Error(value.error||"조회 실패");
  return value;
}
function active() {return snapshot?.slots.find(s=>s.id===selected);}
function show(name) {
  view=name;
  for(const key of Object.keys(headings)) $(key).hidden=key!==name;
  $("heading").textContent=headings[name];
  for(const b of $("device-nav").querySelectorAll("[data-view]")) {
    if(b.dataset.view===name)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
  }
  if(name==="observations" && !busy)refresh();
}
function hostLines() {
  return $("hosts").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
}
function storedProfile(host) {
  return snapshot?.slots.find(slot => slot.profile?.host === host)?.profile;
}
function fillTrust() {
  const host = $("trust-host").value;
  const trust = {...storedProfile(host), ...trustChanges.get(host)};
  for (const key of ["fingerprint", "known_hosts"]) {
    $(key).disabled = !host;
    $(key).value = trust[key] || "";
  }
}
function updateTrustChoices() {
  const select = $("trust-host"), old = select.value;
  const addresses = [...new Set(hostLines())];
  select.replaceChildren();
  for (const host of addresses) {
    const option = el("option", host);
    option.value = host;
    select.append(option);
  }
  if (addresses.includes(old)) select.value = old;
  select.disabled = !addresses.length;
  fillTrust();
}
function fill() {
  const account = snapshot.account;
  $("username").value = account.username || "";
  $("password").value = "";
  $("remember").checked = account.remember;
  $("credential-note").textContent = account.has_password
    ? (account.remember ? "이 Windows 계정에 공통 비밀번호를 암호화해 저장했습니다." : "AWQM을 종료하면 입력한 비밀번호를 지웁니다.")
    : "모든 WLC에 사용할 비밀번호를 입력하세요. 저장을 선택하지 않으면 AWQM을 종료할 때 지웁니다.";
  $("hosts").value = snapshot.slots.filter(s => s.profile).map(s => s.profile.host).join("\n");
  trustChanges.clear();
  updateTrustChoices();
  edited = false;
}
function resetSearch() {searchQuery="";$("observation-query").value="";page=0;}
function select(id) {
  resetSearch();selected=id;render();refresh();
}
function collectConfiguration() {
  const username = $("username").value.trim(), password = $("password").value, hosts = hostLines();
  if (!username || (!password && !(snapshot.account.has_password && username === snapshot.account.username)))
    throw Error("공통 조회 계정명과 비밀번호를 입력하세요.");
  if (new Set(hosts).size !== hosts.length) throw Error("중복된 관리 IP가 있습니다.");
  return {action:"configure", username, password, remember:$("remember").checked,
    hosts:hosts.map(host => trustChanges.has(host) ? {host,...trustChanges.get(host)} : host)};
}
function noteEdit() {
  edited = true;
  renderControls();
}
function renderControls() {
  const blocked = !snapshot || busy || snapshot.handoff_pending;
  for (const id of ["account-inputs", "host-inputs"]) $(id).disabled = blocked;
  $("save").disabled = blocked || !edited;
  $("test").disabled = blocked || snapshot.testing || !hostLines().length;
  $("start").disabled = blocked || edited || snapshot.testing || !snapshot.slots.some(s => s.can_start);
  $("retry").disabled = blocked || edited || snapshot.testing || !active()?.profile || active().running || !snapshot.account.has_password;
  $("stop").disabled = !active()?.running || busy;
  $("remove").disabled = !active()?.profile || busy || !!snapshot?.testing || edited;
}
function renderTestResults() {
  const rows = $("test-results"), slots = snapshot.slots.filter(slot => slot.profile);
  rows.replaceChildren();
  if (!slots.length) {
    const row = el("tr"), cell = el("td", "등록된 WLC가 없습니다.");
    cell.colSpan = 4;
    row.append(cell); rows.append(row);
  }
  for (const slot of slots) {
    const row = el("tr");
    row.dataset.id = slot.id;
    row.dataset.testStatus = slot.test_status;
    const detail = slot.test_status === "failed" ? " · " + slot.status : "";
    const status = slot.status === "대기" ? "수집 대기" : slot.status;
    for (const text of [deviceName(slot), identityStatus(slot), (testLabels[slot.test_status] || "미검사") + detail, status])
      row.append(el("td",text));
    rows.append(row);
  }
  let summary = "연결 테스트 후 성공한 장비의 모니터링을 시작하세요.";
  if (snapshot.testing) summary = "장비를 차례로 연결하고 있습니다.";
  else if (slots.some(slot => slot.test_status === "auth_failed"))
    summary = "인증 실패. 공통 계정과 비밀번호를 확인하세요.";
  else if (slots.some(slot => slot.test_status === "skipped"))
    summary = "확인을 마치지 않은 장비가 있습니다. 해당 장비를 선택해 다시 시도하세요.";
  else if (slots.some(slot => slot.can_start))
    summary = "연결이 확인된 WLC의 모니터링을 시작할 수 있습니다.";
  else if (slots.some(slot => slot.running))
    summary = "모니터링 중인 WLC는 실시간 관측에서 확인하세요.";
  $("test-summary").textContent = summary;
}
function render() {
  if(!snapshot)return;
  const ownershipLabels={idle:"로컬 SSH 종료 확인 · 운영 서비스 상태는 별도 확인",
    active:"로컬 수집 권한 사용 중",draining:"로컬 SSH 종료 처리 중 · 전환 대기",
    close_unconfirmed:"SSH/수집 권한 종료 미확인 · AWQM 종료 필요",unknown:"로컬 수집 권한 미확인"};
  $("local-ownership").textContent=ownershipLabels[snapshot.local_ownership]||ownershipLabels.unknown;
  $("handoff-status").textContent=snapshot.handoff_pending?
    (snapshot.local_ownership==="idle"?"전환 준비 완료 · 로컬 조회 차단 중 · 운영 서비스는 트레이에서 시작":
    "전환 준비 중 · 새 로컬 조회 차단 · SSH 종료 확인 필요"):"로컬 조회 요청 가능 · 실제 접속 전 수집 권한 확인";
  $("prepare-handoff").disabled=busy;
  $("enable-local").disabled=busy||!snapshot.handoff_pending||snapshot.local_ownership!=="idle";
  $("open-service-dashboard").disabled=busy||!snapshot.handoff_pending||snapshot.local_ownership!=="idle";
  renderControls();
  renderTestResults();
  const cards=$("cards");cards.replaceChildren();
  if (!snapshot.slots.length) cards.append(el("p", "등록된 WLC가 없습니다."));
  for(const s of snapshot.slots) {
    const card=el("div");card.className="kpi";
    card.append(el("strong",deviceName(s)),el("p",identityStatus(s)),el("p",s.status+(s.stale?" · 이전 관측":"")));
    const b=el("button","장비 설정");b.type="button";b.addEventListener("click",()=>{select(s.id);show("settings");});card.append(b);
    cards.append(card);
  }
  syncDeviceMenus();
  if(!intervalEdited)$("interval").value=snapshot.interval;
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

  const data=snapshot.table;
  $("observed").textContent=data.scope==="all"?"전체 WLC 검색 · 출처별 관측 (통합/장애 확정 아님)":s
    ? [deviceName(s),identityStatus(s),s.status,s.connection,s.cli,
      s.observed_at?"관측 "+new Date(s.observed_at*1000).toLocaleString("ko-KR"):"미측정",s.stale?"오래된 관측":""].filter(Boolean).join(" · ")
    : "등록된 WLC가 없습니다.";
  const table=$("readings");table.replaceChildren();
  if (data.scope !== "all" && data.id !== selected) {
    $("page").textContent = "관측 결과 조회 중";
    $("previous").disabled = true; $("next").disabled = true;
    return;
  }
  const thead=el("thead"), h=el("tr");for(const title of data.headers)h.append(el("th",title));thead.append(h);table.append(thead);
  const tbody=el("tbody");for(const row of data.rows){const tr=el("tr");for(const value of row)tr.append(el("td",value));tbody.append(tr);}table.append(tbody);
  if (!data.rows.length) {
    const empty = el("td", data.scope === "all" ? "검색 결과가 없습니다." : (s?.observed_at ? "표시할 관측 결과가 없습니다." : "미측정"));
    empty.colSpan = Math.max(1, data.headers.length);
    const tr = el("tr"); tr.append(empty); tbody.append(tr);
  }
  $("page").textContent=data.total+"행 · "+(page+1)+"/"+Math.max(1,Math.ceil(data.total/data.page_size));
  $("previous").disabled=page===0;$("next").disabled=(page+1)*data.page_size>=data.total;
}
async function refresh() {
  const id=selected, table=$("table").value, p=page, order=++sequence;
  try {
    const data=await api(searchQuery?{action:"search",table,query:searchQuery,page:p}:{action:"read",id,table,page:p});
    if(order!==sequence)return;
    const initial = snapshot === null;
    snapshot = data;
    selected = data.table.scope === "slot" ? data.table.id :
      (data.slots.some(s => s.id === selected) ? selected : data.slots[0]?.id || null);
    const configKey = JSON.stringify([data.account, data.slots.map(s => s.profile)]);
    if (initial || (!edited && displayedConfig !== configKey)) {
      fill();
      displayedConfig = configKey;
    }
    if (initial) {
      const first = data.slots.find(s => s.profile);
      show(location.pathname === "/devices" || !first || !data.account.has_password ? "settings" : "overview");
    }
    render();
    if (initial || loading) {
      const registered = data.slots.filter(slot => slot.profile);
      if (!registered.length) status("공통 조회 계정과 WLC 관리 IP를 입력하세요.");
      else if (!data.account.has_password) status("등록된 WLC에 사용할 공통 비밀번호를 입력하세요.");
      else if (data.testing) status("등록된 WLC에 차례로 연결하고 있습니다.");
      else if (registered.some(slot => slot.observed_at)) status("현재 PC에서 수집한 실제 장비 상태입니다.");
      else if (registered.some(slot => slot.running)) status("WLC의 첫 관측을 기다리고 있습니다.");
      else status("연결 테스트 후 모니터링을 시작하세요.");
    }
    loading=false;
  } catch(error) {if(order===sequence){loading=true;status(error.message);}}
  finally {
    if (order === sequence) {
      clearTimeout(pollTimer);
      pollTimer = setTimeout(refresh, snapshot?.testing ? 800 : 5000);
    }
  }
}
async function openServiceDashboard() {
  if(busy||!snapshot?.handoff_pending||snapshot.local_ownership!=="idle")return;
  busy=true;render();
  try {
    const result=await api({action:"service_dashboard"});
    if(!result.url){status("승인된 HTTPS 운영 주소를 확인할 수 없습니다. 서비스 상태 또는 사내 승인 주소 설정을 확인하세요.");return;}
    const url=new URL(result.url);
    if(url.protocol!=="https:"||url.username||url.password||url.pathname!=="/"||url.search||url.hash)
      throw Error("승인된 HTTPS 운영 주소가 아닙니다.");
    // A normal top-level navigation, not a fetch/proxy. No local settings
    // token, credentials or observation data is appended to the destination.
    // The local page's Referrer-Policy is no-referrer.
    location.assign(url.href);
  }catch(error){status(error.message);}
  finally{busy=false;render();}
}
async function act(data, message, after) {
  if(busy || !snapshot) return;
  busy = true;
  ++sequence;
  clearTimeout(pollTimer);
  const controls = ["save-interval","save-alerts","slot","observed-slot","prepare-handoff","enable-local","open-service-dashboard"];
  for(const id of controls) $(id).disabled = true;
  renderControls();
  try {
    await api(data);
    if (data.action === "configure") {
      $("password").value = "";
      edited = false;
      displayedConfig = "";
    }
    if(after) await after();
    status(message);
  } catch(error) { status(error.message); }
  finally {
    busy = false;
    for(const id of controls) $(id).disabled = false;
    await refresh();
    render();
  }
}
function configure(test) {
  if (busy || !snapshot) return;
  if (test && !edited) {
    if (!snapshot.account.has_password) { status("공통 비밀번호를 입력하세요."); return; }
    act({action:"test_all"}, "연결 테스트를 요청했습니다.");
    return;
  }
  try {
    const data = collectConfiguration();
    const hosts = new Set(hostLines());
    const missing = snapshot.slots.filter(s => s.profile && !hosts.has(s.profile.host));
    if (missing.length && !confirm("목록에서 빠진 WLC " + missing.length + "대의 등록을 삭제할까요?")) return;
    act(data, test ? "연결 테스트를 요청했습니다." : "공통 계정과 WLC 목록을 저장했습니다.",
      test ? () => api({action:"test_all"}) : null);
  } catch (error) { status(error.message); }
}
$("device-nav").addEventListener("click",e=>{if(e.target.dataset.view)show(e.target.dataset.view);});

$("slot").addEventListener("change",()=>select($("slot").value));
$("observed-slot").addEventListener("change",()=>select($("observed-slot").value));
$("table").addEventListener("change",()=>{if(!searchable.includes($("table").value))resetSearch();page=0;refresh();});
$("observation-search").addEventListener("submit",e=>{
  e.preventDefault();
  const query=$("observation-query").value.trim();
  if(!query){status("검색어를 입력하세요.");return;}
  if(!searchable.includes($("table").value))$("table").value="AP";
  searchQuery=query;page=0;refresh();
});
$("clear-search").addEventListener("click",()=>{resetSearch();refresh();});
$("previous").addEventListener("click",()=>{page=Math.max(0,page-1);refresh();});
$("next").addEventListener("click",()=>{page++;refresh();});
$("refresh").addEventListener("click",refresh);
$("prepare-handoff").addEventListener("click",()=>act({action:"prepare_handoff"},"서비스 전환 준비를 요청했습니다. SSH 종료 상태를 확인하세요."));
$("enable-local").addEventListener("click",()=>act({action:"enable_local"},"로컬 조회 요청을 허용했습니다. 자동 접속은 하지 않습니다."));
$("open-service-dashboard").addEventListener("click",openServiceDashboard);
$("test").addEventListener("click", () => configure(true));
$("save").addEventListener("click", () => configure(false));
$("start").addEventListener("click", () => act({action:"start_all"}, "연결이 확인된 WLC의 수집을 요청했습니다.", () => {
  const first = snapshot.slots.find(s => s.can_start);
  if (first) { selected = first.id; $("slot").value = selected; $("observed-slot").value = selected; }
  resetSearch();
  show("observations");
}));
$("retry").addEventListener("click", () => act({action:"test_one",id:selected}, "선택한 WLC의 연결 테스트를 요청했습니다."));
$("stop").addEventListener("click",()=>act({action:"stop",id:selected},"조회 중지를 요청했습니다."));
$("remove").addEventListener("click",()=>{
  if(active() && confirm(deviceName(active())+" 장비 등록을 삭제할까요?")) act({action:"remove",id:selected},"장비 등록을 삭제했습니다.");
});
$("trust-host").addEventListener("change",fillTrust);
for (const key of ["fingerprint", "known_hosts"]) $(key).addEventListener("input", () => {
  const host = $("trust-host").value;
  if (host) trustChanges.set(host, {...trustChanges.get(host), [key]:$(key).value.trim()});
  noteEdit();
});
$("hosts").addEventListener("input", () => { updateTrustChoices(); noteEdit(); });
for (const id of ["username","password","remember"]) $(id).addEventListener("input", noteEdit);
$("interval").addEventListener("input",()=>{intervalEdited=true;});
$("alerts-enabled").addEventListener("change",()=>{alertsEdited=true;});
$("save-alerts").addEventListener("click",()=>act({action:"alerts",enabled:$("alerts-enabled").checked},"수집 오류 알림 설정을 저장했습니다.",()=>{alertsEdited=false;}));
$("save-interval").addEventListener("click",()=>act({action:"interval",seconds:Number($("interval").value)},"수집 주기를 저장했습니다.",()=>{intervalEdited=false;}));
renderControls();
refresh();
