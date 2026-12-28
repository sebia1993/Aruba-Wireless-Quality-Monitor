"use strict";

// Both hosts render this shell. Only the local adapter can use the desktop grant.
window.AwqmUnified = (() => {
  const desktop = document.body.dataset.host === "desktop";
  const fragment = new URLSearchParams(location.hash.slice(1));
  const credential = desktop && !fragment.has("share") ? fragment.get("settings") : null;
  const number = new Intl.NumberFormat("ko-KR");
  // Live tables format many cells on each refresh. Keep the locale setup
  // per page, with the same date/time fields as Date.toLocaleString defaults.
  const kstDateTime = new Intl.DateTimeFormat("ko-KR", {
    timeZone:"Asia/Seoul", hour12:false, year:"numeric", month:"numeric", day:"numeric",
    hour:"numeric", minute:"numeric", second:"numeric",
  });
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
    b.onclick = action;
    b.awqmRefreshAction = true;
    return b;
  }
  function measure(value, suffix="") {
    return typeof value === "number" && Number.isFinite(value) ? number.format(value) + suffix : "미측정";
  }
  function time(value) {
    return Number.isFinite(value) ? kstDateTime.format(value * 1000) + " KST" : "미확인";
  }
  const preferenceViews = ["overview", "observations", "incidents", "settings"];
  const observationTabs = ["ap", "wlc", "client", "radios", "ssids", "rf-cluster"];
  const operatorApToken=value=>typeof value==="string"&&/^[a-f0-9]{32}$/.test(value);
  function operatorApNote(value){
    return typeof value==="string"?value.replace(/[\u0000-\u001f\u007f-\u009f]+/g," ").trim().slice(0,120):"";
  }
  function operatorApNotes(value){
    const out={};
    if(!value||typeof value!=="object"||Array.isArray(value))return out;
    for(const [id,item] of Object.entries(value).slice(0,128)){
      if(!operatorApToken(id))continue;
      const note=operatorApNote(item);
      if(note)out[id]=note;
      if(Object.keys(out).length>=64)break;
    }
    return out;
  }
  function operatorRecentAps(value){
    return Array.isArray(value)?[...new Set(value.slice(0,32).filter(operatorApToken))].slice(0,5):[];
  }
  function operatorFieldValue(kind, value) {
    if(typeof value!=="string"||!value||value!==value.trim()||value.length>128||
       /[\u0000-\u001f\u007f-\u009f]/.test(value))return null;
    if(kind==="ap")return ["미확인","미측정","확인 중","이름 미확인","—","-"].includes(value)?null:value;
    if(kind==="bssid")return /^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(value)?value:null;
    // No lookup or derivation of intentionally hidden AP IP or wired MAC.
    return null;
  }
  function operatorSelectedApCsv(rows, data, now=Date.now()/1000) {
    if(!Array.isArray(rows)||!rows.length||rows.length>200||
      rows.some(row=>!operatorApToken(row?.id))||new Set(rows.map(row=>row.id)).size!==rows.length)return null;
    const tick=data?.published_at;
    const timestampKst=stamp=>Number.isSafeInteger(stamp)&&stamp>0&&stamp<=253402268399?
      new Date((stamp+32400)*1000).toISOString().slice(0,19)+"+09:00":"";
    const published=timestampKst(tick);
    const live=Boolean(published)&&data.available===true&&data.paused===false&&tick<=now&&now-tick<=20;
    const csvText=value=>{
      const safe=/^[=+\-@\uff1d\uff0b\uff0d\uff20]/.test(value.trimStart())?"'"+value:value;
      return '"'+safe.replaceAll('"','""')+'"';
    };
    const percent=value=>Number.isFinite(value)&&value>=0&&value<=100?Math.round(value*100)/100:null;
    const clients=value=>Number.isSafeInteger(value)&&value>=0?value:null;
    const lines=[["AP명","표본 최대 사용률 (%)","표본 최대 간섭률 (%)","Radio 최대 연결 단말 (참고)",
      "관측 기준 시각 (KST)","AP 전체 연결 단말","AP 합계 근거","부분 확인 단말",
      "AP 합계 관측 시각 (KST)","화면 게시 시각 (KST)"].map(csvText).join(",")];
    for(const row of rows){
      const name=operatorFieldValue("ap",row.ap_name);
      if(!name||/[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/.test(name))return null;
      const sample=live?row.statistics_sample:null, at=row.operator_reading?.oldest_observed_at;
      const metrics=[percent(sample?.utilization),percent(sample?.interference),clients(sample?.clients)];
      const observed=metrics.some(value=>value!==null)&&at<=tick?timestampKst(at):"";
      const reading=row.operator_reading, meta=reading?.client_total;
      let total=null, partial=null, totalAt="", basis="미측정";
      if(row.maintenance_active===true)basis="점검 중";
      else if(!live)basis="현재 미확인";
      else if(!meta)basis="이전 응답 · Radio 최대만 제공";
      else if(meta.state==="delayed")basis="갱신 지연";
      else if(meta.state==="withheld")basis="합계 보류";
      else if(["confirmed","radio_sum","partial"].includes(meta.state)){
        const count=clients(meta.state==="partial"?reading.partial_clients:reading.total_clients);
        if(count!==null){
          if(meta.observed_at<=tick)totalAt=timestampKst(meta.observed_at);
          if(!totalAt)basis="시각 미확인";
          else if(meta.state==="partial"){partial=count;basis="부분 관측";}
          else{total=count;basis=meta.state==="confirmed"?"접속 자료 대조":"Radio 합산";}
        }
      }
      lines.push([csvText(name),...metrics,csvText(observed),total,csvText(basis),partial,
                  csvText(totalAt),csvText(published)].join(","));
    }
    return "\ufeff"+lines.join("\r\n")+"\r\n";
  }
  function operatorApComparisonSnapshot(detail, radio){
    const name=operatorFieldValue("ap",detail?.ap_name);
    if(!detail?.identity_verified||!operatorApToken(detail.id)||!name)return null;
    const bounded=(value,min,max)=>typeof value==="number"&&Number.isFinite(value)&&value>=min&&value<=max?value:null;
    const at=Number.isSafeInteger(radio?.observed_at)&&radio.observed_at>0?radio.observed_at:null;
    const live=detail.available===true&&!detail.paused&&radio?.display_fresh===true&&radio.freshness==="observed"&&at!==null;
    const band=["2.4GHz","5GHz","6GHz"].includes(radio?.band)?radio.band:null;
    const channel=Number.isInteger(radio?.channel)?bounded(radio.channel,1,233):null;
    const controller=detail.controllers?.length===1&&detail.controller&&detail.controllers[0]===detail.controller&&
      radio?.controller===detail.controller?detail.controller:null;
    const status=radio?.observation_attention?.status;
    return {id:detail.id,name,band,channel,controller,at:live?at:null,
      utilization:live?bounded(radio.utilization,0,100):null,interference:live?bounded(radio.interference,0,100):null,
      noise:live?bounded(radio.noise,-150,-1):null,clients:live&&Number.isSafeInteger(radio.clients)&&radio.clients>=0?radio.clients:null,
      status:live&&["danger","watch","normal_reference","incomplete"].includes(status)?status:null};
  }
  function operatorApComparisonWorse(a,b){
    const measured=x=>["danger","watch","normal_reference"].includes(x?.status);
    if(!measured(a)||!measured(b)||!a.controller||!a.band||!a.channel||!a.at||
      a.controller!==b.controller||a.band!==b.band||a.channel!==b.channel||a.at!==b.at)return {};
    const worse={};
    for(const metric of ["utilization","interference","noise"]){
      if(Number.isFinite(a[metric])&&Number.isFinite(b[metric])&&a[metric]!==b[metric])
        worse[metric]=a[metric]>b[metric]?0:1;
    }
    return worse;
  }
  function operatorMarkRanges(value,query,channel=false){
    if(typeof value!=="string"||typeof query!=="string"||query.length>128||!query.trim())return [];
    const term=query.trim(), ranges=[];
    const namedChannel=channel&&/^ch\s*([1-9][0-9]{0,2})$/i.exec(term);
    if(namedChannel){
      const wanted=Number(namedChannel[1]);
      if(wanted>233)return [];
      // Highlight the numeric token in both the legacy and per-Radio labels.
      for(const match of value.matchAll(/(?:\/\s*|·\s*ch\s*)([1-9][0-9]{0,2})(?![\p{L}\p{N}_])/giu)){
        if(Number(match[1])===wanted){
          const index=match.index+match[0].length-match[1].length;
          ranges.push([index,index+match[1].length]);
          if(ranges.length>=64)break;
        }
      }
    }else{
      // Quote all regexp syntax before matching the exact, visible text.
      const literal=new RegExp(term.replace(/[.*+?^${}()|[\]\\]/g,"\\$&"),"giu");
      for(const match of value.matchAll(literal)){
        ranges.push([match.index,match.index+match[0].length]);
        if(ranges.length>=64)break;
      }
    }
    return ranges;
  }
  const apInitials="ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ";
  const apDashes="-‐‑‒–—−";
  function apLead(char,syllables=false){
    const code=char.codePointAt(0);
    if(code>=0x1100&&code<=0x1112)return apInitials[code-0x1100];
    if(syllables&&code>=0xac00&&code<=0xd7a3)return apInitials[Math.floor((code-0xac00)/588)];
    return char;
  }
  function operatorApMarkRanges(value,query){
    const literal=operatorMarkRanges(value,query);
    if(literal.length||typeof value!=="string"||typeof query!=="string"||query.length>128)return literal;
    const raw=query.normalize("NFC").trim().toLowerCase();
    const compact=[...raw].filter(x=>!apDashes.includes(x)).join("");
    const initials=[...compact].filter(x=>x.trim()).map(x=>apLead(x)).join("");
    const choseong=initials.length>=2&&[...initials].every(x=>apInitials.includes(x));
    const channel=/^ch\s*([1-9][0-9]{0,2})$/i.exec(raw);
    if(!choseong&&(!/^[a-z0-9가-힣]{2,128}$/.test(compact)||(channel&&+channel[1]<=233)))return [];
    const term=choseong?initials:compact, spans=[];
    let projected="",offset=0;
    for(const glyph of value){
      if(!apDashes.includes(glyph)&&(!choseong||glyph.trim())){
        const folded=choseong?apLead(glyph,true):glyph.toLowerCase();
        projected+=folded;
        for(let i=0;i<folded.length;i++)spans.push([offset,offset+glyph.length]);
      }
      offset+=glyph.length;
    }
    const first=projected.indexOf(term);
    return first<0?[]:[[spans[first][0],spans[first+term.length-1][1]]];
  }
  function operatorChangedRows(previous,next){
    if(!previous||!next||previous.scope!==next.scope||
       !Number.isSafeInteger(previous.at)||!Number.isSafeInteger(next.at)||next.at<=previous.at)return [];
    const allowed=["danger","watch","normal_reference"];
    const valid=row=>Number.isSafeInteger(row?.at)&&row.at>0&&allowed.includes(row.level)&&
      Number.isFinite(row.usage)&&row.usage>=0&&row.usage<=100;
    const before=new Map(previous.rows.map(row=>[row.id,row]));
    const changed=[];
    for(const row of next.rows){
      const old=before.get(row.id);
      if(valid(old)&&valid(row)&&row.at>old.at&&
        (row.level!==old.level||Math.abs(row.usage-old.usage)>=10)){
        changed.push(row.id);
        if(changed.length>=50)return [];
      }
    }
    return changed;
  }
  const shareTabs={
    observations:["wlc","ap","radios","rf-cluster","ssids","client"],
    incidents:["current","history"],
  };
  const apOnlySorts=["recent_change","total_clients","total_clients_asc"];
  const metricSorts=["utilization","utilization_asc","interference","interference_asc","clients","clients_asc"];
  function operatorShareFragment(state){
    const view=state?.view, tab=state?.tab;
    if(view==="overview")return "share=1&view=overview";
    if(!["observations","incidents"].includes(view)||!shareTabs[view].includes(tab))return null;
    const p=new URLSearchParams({share:"1",view,tab});
    const radio=view==="observations"&&["ap","radios"].includes(tab);
    const current=view==="incidents"&&tab==="current";
    const bands=current?["2.4GHz","5GHz"]:["2.4GHz","5GHz","6GHz","unknown"];
    if((current||view==="observations"&&["ap","radios","ssids","client"].includes(tab))&&bands.includes(state.band))p.set("band",state.band);
    if((radio||current)&&(["attention","high_utilization"].includes(state.quick)||current&&state.quick==="clients"||
        radio&&tab==="ap"&&state.quick==="factory_name"))p.set("quick",state.quick);
    if(view==="observations"&&tab==="ap"&&state.area===true)p.set("area","1");
    if(radio&&(["severity","name",...metricSorts].includes(state.sort)||tab==="ap"&&apOnlySorts.includes(state.sort)))p.set("sort",state.sort);
    if(view==="observations"&&tab==="ap"&&["all","confirmed","unknown"].includes(state.review))p.set("review",state.review);
    return p.toString();
  }
  function operatorReadShare(hash){
    if(typeof hash!=="string"||hash.length>160)return null;
    const p=new URLSearchParams(hash);
    if(p.get("share")!=="1")return null;
    const result={view:p.get("view"),tab:p.get("tab")};
    if(p.has("band"))result.band=p.get("band");
    if(p.has("quick"))result.quick=p.get("quick");
    if(p.has("area"))result.area=p.get("area")==="1";
    if(p.has("sort"))result.sort=p.get("sort");
    if(p.has("review"))result.review=p.get("review");
    const encoded=operatorShareFragment(result);
    if(!encoded)return null;
    const accepted=new URLSearchParams(encoded);
    if(accepted.size!==p.size||[...p].some(([k,v])=>accepted.get(k)!==v||p.getAll(k).length!==1))return null;
    return result;
  }
  const privateBookmarkRefPattern=/^[a-f0-9]{32}$/;
  const privateBookmarkStore=/^awqm_private_bookmark_v1-(desktop|[a-f0-9]{64}-(admin|operator))$/;
  const bookmarkProof=value=>typeof value==="string"&&value.length===32&&privateBookmarkRefPattern.test(value);
  function operatorPrivateBookmarkKey(scope,role){
    const prefs=operatorViewPrefsKey(scope,role);
    return prefs?prefs.replace("awqm_ui_prefs_v1-","awqm_private_bookmark_v1-"):null;
  }
  const bookmarkHex=bytes=>Array.from(bytes,n=>n.toString(16).padStart(2,"0")).join("");
  async function privateBookmarkCryptoKey(storageKey, create){
    if(typeof storageKey!=="string"||!privateBookmarkStore.test(storageKey)||!globalThis.crypto?.subtle)return null;
    try{
      let secret=localStorage.getItem(storageKey);
      if(secret==null&&create){
        secret=bookmarkHex(crypto.getRandomValues(new Uint8Array(32)));
        localStorage.setItem(storageKey,secret);
        if(localStorage.getItem(storageKey)!==secret)return null;
      }
      if(typeof secret!=="string"||secret.length!==64||!/^[a-f0-9]{64}$/.test(secret))return null;
      const bytes=Uint8Array.from(secret.match(/../g),part=>parseInt(part,16));
      return await crypto.subtle.importKey("raw",bytes,{name:"HMAC",hash:"SHA-256"},false,["sign"]);
    }catch{return null;}
  }
  // Only the authenticated browser derives a tag. A primary ID is never
  // serialized in a URL, and must be resolved against a fresh server list.
  function validBookmarkInput(kind, proof){
    if(kind==="primary")return typeof proof==="string"&&(["standalone","unconfirmed"].includes(proof)||
      (proof.startsWith("management:ma-")&&proof.length>14&&proof.length<=139)||
      (proof.startsWith("rf:")&&proof.length>3&&proof.length<=131)||
      (proof.startsWith("group:")&&proof.length>6&&proof.length<=134));
    return ["wlc","area"].includes(kind)&&bookmarkProof(proof);
  }
  async function privateBookmarkTag(key, storageKey, kind, proof){
    if(!key||!validBookmarkInput(kind,proof))return null;
    try{
      const bound=new TextEncoder().encode(JSON.stringify(["awqm-private-bookmark-v1",storageKey,kind,proof]));
      const signature=await crypto.subtle.sign("HMAC",key,bound);
      return bookmarkHex(new Uint8Array(signature).slice(0,16));
    }catch{return null;}
  }
  async function operatorPrivateBookmarkRef(storageKey, kind, proof){
    if(!validBookmarkInput(kind,proof))return null;
    const key=await privateBookmarkCryptoKey(storageKey,true);
    return privateBookmarkTag(key,storageKey,kind,proof);
  }
  async function operatorResolvePrivateBookmark(storageKey, kind, ref, admitted){
    if(!["wlc","area","primary"].includes(kind)||!bookmarkProof(ref)||!Array.isArray(admitted)||
       !admitted.length||admitted.length>200||admitted.some(row=>
       !row||typeof row.id!=="string"||!row.id||row.id.length>(kind==="primary"?134:128)||!validBookmarkInput(kind,row.proof))||
       new Set(admitted.map(row=>row.id)).size!==admitted.length)return null;
    const key=await privateBookmarkCryptoKey(storageKey,false);
    if(!key)return null;
    const candidates=await Promise.all(admitted.map(async row=>({
      id:row.id,tag:await privateBookmarkTag(key,storageKey,kind,row.proof),
    })));
    const matches=candidates.filter(row=>row.tag===ref);
    return matches.length===1?matches[0].id:null;
  }
  function operatorPrivateBookmarkFragment(state, refs){
    const wlc=refs?.wlc, area=refs?.area, primary=refs?.primary, screen=operatorShareFragment(state);
    if(!screen||(!wlc&&!area&&!primary)||(primary&&!bookmarkProof(primary))||(wlc&&!bookmarkProof(wlc))||
       (area&&(!bookmarkProof(area)||state.view!=="observations"||state.tab!=="ap")))return null;
    const p=new URLSearchParams({bookmark:"1",screen});
    if(primary)p.set("primary",primary);
    if(wlc)p.set("wlc",wlc);
    if(area)p.set("area",area);
    return p.toString();
  }
  function operatorReadPrivateBookmark(hash){
    if(typeof hash!=="string"||hash.length>320)return null;
    const p=new URLSearchParams(hash);
    if(p.get("bookmark")!=="1")return null;
    const screen=operatorReadShare(p.get("screen"));
    if(!screen)return null;
    const wlc=p.get("wlc"),area=p.get("area"),primary=p.get("primary");
    const fragment=operatorPrivateBookmarkFragment(screen,{wlc,area,primary});
    if(!fragment)return null;
    const canonical=new URLSearchParams(fragment);
    if(canonical.size!==p.size||[...p].some(([key,value])=>
       p.getAll(key).length!==1||canonical.get(key)!==value))return null;
    return {screen,wlc,area,primary};
  }
  function operatorFilterPresetName(value){
    if(typeof value!=="string"||value.length>96||/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/.test(value))return "";
    const name=value.normalize("NFC").trim();
    return name.length<=32?name:"";
  }
  function operatorFilterPresets(value){
    const out=[], names=new Set();
    if(!Array.isArray(value))return out;
    for(const item of value.slice(0,32)){
      const name=operatorFilterPresetName(item?.name), filter=item?.filter;
      const state=operatorReadShare(filter);
      if(!name||names.has(name.toLowerCase())||state?.view!=="observations"||
         !["ap","radios","ssids","client"].includes(state.tab))continue;
      names.add(name.toLowerCase());
      out.push({name,filter:operatorShareFragment(state)});
      if(out.length===8)break;
    }
    return out;
  }
  function operatorViewPrefsKey(scope, role) {
    if(scope==="desktop"&&role==="desktop")return "awqm_ui_prefs_v1-desktop";
    if(typeof scope!=="string"||!/^[a-f0-9]{64}$/.test(scope)||!["operator","admin"].includes(role))return null;
    return "awqm_ui_prefs_v1-"+scope+"-"+role;
  }
  const DEFAULT_REFERENCE_THRESHOLDS = Object.freeze({
    clientWatch:40, clientDanger:60, rfWatch:50, rfDanger:75
  });
  function validReferenceThresholds(value) {
    if (!value || typeof value!=="object" || Array.isArray(value) || Object.keys(value).length!==4) return false;
    return Object.entries({clientWatch:1000,clientDanger:1000,rfWatch:100,rfDanger:100})
      .every(([key,max])=>Object.hasOwn(value,key) && Number.isSafeInteger(value[key]) && value[key]>=1 && value[key]<=max) &&
      value.clientWatch<value.clientDanger && value.rfWatch<value.rfDanger;
  }
  function operatorReferenceThresholds(value) {
    return {...(validReferenceThresholds(value) ? value : DEFAULT_REFERENCE_THRESHOLDS)};
  }
  const overviewLayoutKeys=Object.freeze(["rf","history","radio","client"]);
  function operatorOverviewLayout(value){
    if(!value||typeof value!=="object"||Array.isArray(value)||
       !Object.hasOwn(value,"order")||!Object.hasOwn(value,"hidden")||
       !Array.isArray(value.order)||!Array.isArray(value.hidden)||
       value.order.length>12||value.hidden.length>12)return null;
    const order=[...new Set(value.order.filter(key=>overviewLayoutKeys.includes(key)))];
    for(const key of overviewLayoutKeys)if(!order.includes(key))order.push(key);
    return {order,hidden:order.filter(key=>value.hidden.includes(key))};
  }
  function operatorThresholdAudit(value){
    const records=[];
    if(!Array.isArray(value))return records;
    for(const row of value.slice(0,100)){
      if(!row||!["saved","reset"].includes(row.event)||!Number.isSafeInteger(row.at)||
         row.at<0||row.at>=8640000000000)continue;
      records.push({event:row.event,at:row.at});
      if(records.length===50)break;
    }
    return records;
  }
  function operatorViewPrefs(value) {
    if(value?.tab==="physical")value={...value,tab:"ap"};
    const prefs = {};
    if(!value||typeof value!=="object"||Array.isArray(value))return prefs;
    for(const [field, choices] of [
      ["view",preferenceViews],["tab",observationTabs],
      ["sort",["severity","name",...apOnlySorts,...metricSorts]],["areaGrouped",[true,false]],
      ["apPageSize",[25,50,100,200]],["hours",[1,6,24]],["theme",["system","dark","light"]],["font",["sm","md","lg"]],
      ["density",["roomy","compact"]],["shortcuts",[true,false]],["highContrast",[true,false]],
    ]){
      if(Object.hasOwn(value,field)&&choices.includes(value[field]))prefs[field]=value[field];
    }
    if(Object.hasOwn(value,"referenceThresholds") && validReferenceThresholds(value.referenceThresholds))
      prefs.referenceThresholds=operatorReferenceThresholds(value.referenceThresholds);
    if(Object.hasOwn(value,"drawerWidth")&&Number.isInteger(value.drawerWidth)&&
      value.drawerWidth>=340&&value.drawerWidth<=680)prefs.drawerWidth=value.drawerWidth;
    const layout=Object.hasOwn(value,"overviewLayout")&&operatorOverviewLayout(value.overviewLayout);
    if(layout)prefs.overviewLayout=layout;
    const dates=Object.hasOwn(value,"thresholdAudit")&&operatorThresholdAudit(value.thresholdAudit);
    if(dates?.length)prefs.thresholdAudit=dates;
    return prefs;
  }
  function operatorScreenResetPrefs(value){
    const safe=operatorViewPrefs(value);
    for(const key of ["view","tab","sort","areaGrouped","hours","drawerWidth","density","overviewLayout"])delete safe[key];
    return safe;
  }
  // Internal navigation can restore more destinations than public shared URLs.
  const incidentRoutes = {
    quality:"current", current:"current", focus:"current", availability:"current", hang:"current", "common-cause":"current",
    history:"history", ended:"history", manual:"history", hourly:"history",
  };
  function operatorRoute(view, requested) {
    const key=requested==="physical"?"ap":requested;
    if(view==="settings"&&["devices","collection","quality","data","display","groups","account","hang","advanced","program"].includes(key))return {view,tab:key};
    if(view==="observations" && observationTabs.includes(key))return {view,tab:key};
    if(view==="incidents" && typeof key==="string" && Object.hasOwn(incidentRoutes,key))
      return {view,tab:key,section:incidentRoutes[key]};
    return {view,tab:null};
  }
  function operatorViewStart(hash, prefs, devices) {
    const query=new URLSearchParams(hash), parts=hash.split("/");
    const explicit=query.get("view")||parts[0];
    const viewNames=[...preferenceViews,"noc","operations","admin","diagnostics","results","interest"];
    if(viewNames.includes(explicit) && !query.has("share") && !query.has("bookmark") &&
       query.getAll("view").length<=1 && query.getAll("tab").length<=1 && parts.length<=2)
      return operatorRoute(explicit, query.get("tab")||parts.at(-1));
    if(devices)return {view:"settings",tab:null};
    const saved=operatorViewPrefs(prefs);
    return operatorRoute(saved.view||"overview",saved.tab);
  }
  const readRequests = new Map();
  // Guard the body as well as the headers. Callers retain their own stale-view check.
  function guardRead(key, read) {
    const pending = readRequests.get(key);
    if (pending) return pending;
    if (readRequests.size >= 32) return Promise.reject(Error("조회가 많습니다. 잠시 후 다시 시도하세요."));
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    const result = Promise.resolve().then(() => read(controller.signal)).finally(() => {
      clearTimeout(timer);
      readRequests.delete(key);
    });
    readRequests.set(key, result);
    return result;
  }
  const desktopPendingWrites=new Map(), desktopLatestWrites=new Map(), desktopUnconfirmedWrites=new Set();
  async function trackDesktopWrite(key,send){
    if(!desktop)return send();
    const marker={};
    desktopPendingWrites.set(marker,key);desktopLatestWrites.set(key,marker);
    try{
      const result=await send();
      if(result?.ok===false)desktopUnconfirmedWrites.add(key);
      else if(desktopLatestWrites.get(key)===marker)desktopUnconfirmedWrites.delete(key);
      return result;
    }catch(error){
      desktopUnconfirmedWrites.add(key);
      throw error;
    }finally{desktopPendingWrites.delete(marker);}
  }
  function desktopSaveUncertain(){return desktopPendingWrites.size>0||desktopUnconfirmedWrites.size>0;}
  let desktopShutdownObserved = false;
  function assertDesktopRunning() {
    if (desktopShutdownObserved) throw Object.assign(Error("AWQM 종료 요청"), {desktopShutdown:true});
  }
  async function inspectDesktopResponse(response) {
    if (desktop && !desktopShutdownObserved && response.status === 503) {
      const value = await response.clone().json().catch(() => null);
      if (!desktopShutdownObserved && value?.reason === "desktop_shutdown") {
        desktopShutdownObserved = true;
        window.dispatchEvent(new Event("awqm:desktop-shutdown"));
      }
    }
    assertDesktopRunning();
    return response;
  }
  async function localResponse(path, options = {}) {
    if (!desktop) return fetch(path, options);
    if (!credential) return Promise.resolve(new Response(JSON.stringify({error:"Windows AWQM에서 웹 화면을 다시 여세요."}), {status:403}));
    assertDesktopRunning();
    const data = {source:path};
    if (options.method === "POST") {
      const fields = Object.fromEntries(new URLSearchParams(options.body));
      delete fields.csrf;
      data.fields = fields;
    }
    const send=()=>fetch("/api/desktop/analysis", {method:"POST", cache:"no-store", signal:options.signal,
      keepalive: options.keepalive===true,
      headers:{"Content-Type":"application/json","X-AWQM-Settings":credential}, body:JSON.stringify(data)}).then(inspectDesktopResponse);
    return options.method==="POST"?trackDesktopWrite(path.split("?")[0],send):send();
  }
  function offlineResponse(action, {view,file,password,selection} = {}) {
    if (!desktop || !credential || !["new","open","section","export","compare","compare-export","close"].includes(action))
      return Promise.reject(Error("Windows AWQM에서 웹 화면을 다시 여세요."));
    const headers={"X-AWQM-Settings":credential};
    let body="";
    if(view)headers["X-AWQM-Offline-View"]=view;
    if(action==="open"){
      headers["Content-Type"]="application/octet-stream";body=file;
      if(password)headers["X-AWQM-Offline-Password"]=encodeURIComponent(password);
    }else if(action==="section"||action==="export"||action==="compare"||action==="compare-export"){
      headers["Content-Type"]="application/json";body=JSON.stringify(selection);
    }
    return fetch("/api/desktop/offline-analysis/"+action,{method:"POST", cache:"no-store",
      headers,body,keepalive:action==="close",signal:AbortSignal.timeout(22000)});
  }
  function offlineCreateResponse(fields, signal, preview = false) {
    if (!desktop || !credential) return Promise.reject(Error("Windows AWQM에서 웹 화면을 다시 여세요."));
    return fetch("/api/desktop/offline-observations"+(preview?"/preview":""), {
      method:"POST", cache:"no-store", signal,
      headers:{"Content-Type":"application/json","X-AWQM-Settings":credential},
      body:JSON.stringify(fields)
    });
  }
  function wlcMetadataBackup(payload) {
    if (!desktop || !credential) return Promise.reject(Error("unavailable"));
    return fetch("/api/desktop/wlc-metadata-backup", {
      method:"POST", cache:"no-store", signal:AbortSignal.timeout(10000),
      headers:{"Content-Type":"application/json","X-AWQM-Settings":credential},
      body:JSON.stringify(payload)
    });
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
  function kpi(label, value, caption, tone, formatted=false) {
    const item = node("button",null,"ui-kpi");
    item.type = "button";
    item.dataset.tone = tone || "";
    item.append(node("small",label),node("strong",formatted ? value : measure(value)),node("div",caption,"basis"));
    return item;
  }
  const radioObsLabels = {
    observed: "최근 관측",
    delayed: "갱신 지연",
    failed: "수집 실패",
    protection_withheld: "보호 보류",
    permission_denied: "권한 부족",
    not_run: "미실행",
    unidentified: "식별 불가",
    storage_failed: "저장 실패",
    publication_delayed: "게시 지연",
  };
  const radioAttestLabels = {
    attested: "현장 검증 평가",
    aos8_observed: "자동 평가 · 현장 미검증",
    unattested: "현장 미검증",
    not_evaluated: "평가 보류",
  };
  const radioReasonLabels = {
    ok: "정상 수집·식별·저장",
    within_scheduled_interval: "예정 주기 이내 (엄격 분석 창 경과)",
    awaiting_first_collection: "첫 Radio 수집 대기",
    connecting: "장비 연결 대기",
    paused: "수집 일시 중지",
    disconnected: "장비 연결 종료",
    reconnecting: "장비 재접속 대기",
    session_reconnected: "재접속 후 새 Radio 관측 대기",
    refresh_delayed: "예정 수집 주기 초과",
    clock_skew: "시스템 시각 역전 또는 미래 시각 감지",
    not_in_latest_cycle: "최근 수집 회차 미관측",
    newer_unidentified_observation_pending: "최신 원본 Radio 식별 불가 (이전 저장값 유지)",
    parse_error: "응답 해석 실패",
    partial: "일부 행 제외로 미확정",
    transport_error: "CLI 통신 실패",
    worker_error: "수집 워커 처리 오류",
    auth_blocked: "인증 또는 호스트 키 확인 필요",
    cpu_protection: "CPU 보호 정책으로 보류",
    budget_deferred: "CLI 시간 예산으로 보류",
    withheld: "보호 정책 또는 권한 조건으로 보류",
    permission_denied: "Radio 명령 권한 부족",
    unsupported: "Radio 명령 미지원",
    active_ap_missing: "활성 AP 목록 미수집",
    active_ap_failed: "활성 AP 조회 실패",
    active_ap_stale: "활성 AP 기준 시각 만료",
    active_ap_permission_denied: "활성 AP 명령 권한 부족/미지원",
    inventory_missing: "AP DB(Wired MAC) 미수집",
    inventory_failed: "AP DB 조회 실패",
    inventory_stale: "AP DB 기준 시각 만료",
    inventory_permission_denied: "AP DB 명령 권한 부족/미지원",
    radio_strict_window_exceeded: "엄격 분석 시간창 초과",
    inventory_identity_ambiguous: "AP DB Wired MAC 누락 또는 중복",
    aac_unknown_or_conflicting: "활성 AAC 소유권 미확인 또는 충돌",
    local_ap_identity_missing: "로컬 AP 이름/IP 누락",
    local_ap_identity_ambiguous: "중복 AP 이름/IP 또는 로컬 식별 불일치",
    cross_controller_identity_conflict: "WLC 간 AP 물리 식별 충돌",
    physical_radio_identity_ambiguous: "물리 Radio 슬롯 식별 불가",
    duplicate_physical_radio: "동일 물리 Radio 중복 보고",
    partial_unidentified: "일부 Radio 물리 식별 불가",
    storage_error: "진단 DB 저장 실패",
    pending_writes: "진단 DB 쓰기 미완료",
    disk_protection: "디스크 공간 부족으로 저장 중지",
    database_integrity_failed: "진단 DB 무결성 검사 실패. 기존 DB를 보존하고 복구 절차를 확인하세요.",
    future_database_schema: "더 최신 버전의 AWQM으로 생성된 데이터베이스입니다. 최신 AWQM.exe로 실행하세요.",
    db_commit_failed: "진단 DB 커밋 실패",
    publication_expired: "대시보드 게시 주기(20초) 초과",
    never_published: "초기 게시 대기",
    candidate_period_unconfirmed: "해당 관측의 실효 수집 주기 미확인",
    candidate_period_elapsed: "해당 관측의 수집 주기 3회 경과",
    stale_or_unconfirmed: "이전 저장 관측 (현재 갱신 미확인)",
    field_approval_missing: "현재 품질 평가 근거 없음",
    field_approval_expired: "현장 검증 유효기간 만료",
    strict_window_elapsed: "엄격 분석 시간창 경과",
    approved: "현장 검증 유효",
    aos8_observed: "현재 AOS 8 관측값 기반 자동 평가 · 현장 미검증",
    TABLE_SHADOW_MISMATCH:"두 파서의 표 해석이 다름", TABLE_ROW_COUNT_MISMATCH: "합계와 수신 행 수 불일치",
    CLI_RESPONSE_MIXED: "다른 명령 응답 혼입",
    CAPTURE_INCOMPLETE: "수신 경계 미확인",
    AMBIGUOUS_TABLE_BLOCKS: "반복 표 연속성 미확인",
    TABLE_FOOTER_MISSING: "표 끝 합계 없음",
    TABLE_HEADER_UNRECOGNIZED: "필수 열 누락 또는 머리글 줄바꿈",
    partial_coverage: "일부 WLC만 최신 관측 (부분 집계 · 전체 합계 아님)",
    no_current_coverage: "현재 유효한 단말 관측 없음",
    single_controller_observed: "선택 WLC 단독 고유 활성 단말 집계",
    single_controller_unavailable: "선택 WLC의 최신 단말 관측 없음",
    filter_not_supported_for_unique_clients: "대역·검색·Radio 상태 필터에서는 WLC 고유 단말 합계를 분리 집계할 수 없음",
    threshold_exceeded: "기준선 참고 임계치 초과",
    threshold_exceeded_partial_metrics: "기준선 참고 임계치 초과 (일부 지표 누락)",
    within_reference_thresholds: "유효 3개 지표 모두 기준선 이내 (현장 미검증 참고)",
    missing_metrics_not_assumed_normal: "일부 지표 누락 · 정상으로 간주하지 않음",
    all_metrics_missing: "사용률·간섭률·NF 유효 측정값 없음",
    no_observations_in_scope: "선택 범위에 저장된 Radio 관측 없음",
    field_approval_missing_or_expired: "현재 평가 가능한 Radio 없음",
    reciprocal_connected_aligned: "상호 CONNECTED 및 30초 정합 확인",
    peer_disagreement: "Peer 관측 상충 (보류)",
    membership_issue_observed: "멤버십 비정상 상태 관측 (보류)",
    time_unaligned: "시각 불일치 (>30초 · 보류)",
    unidirectional_only: "단방향 관측만 확인 (상호 확인 대기)",
    membership_stale_or_unconfirmed: "멤버십 유효기간(120초) 경과 또는 미확인",
    multi_cluster_separated: "다중 클러스터 분리 표시 (강제 합산 안 함)",
    partial_cluster_registration: "미등록 Peer 포함 (등록 소계와 클러스터 표 합계 분리)",
    conflicting_observations: "클러스터 출처 간 부하 수치 상충 (30초 공통 창)",
    total_mismatch: "부하 표 Total 합계와 행 합계 불일치",
    footer_missing: "부하 표 끝 Total 행 누락",
    table_missing: "클러스터 표 제목 누락 또는 중복",
    header_invalid: "클러스터 표 머리글/열 형식 미지원",
    member_ambiguous: "클러스터 self/peer 구성 또는 중복 IP 모호",
    row_invalid: "클러스터 데이터 행 형식 오류",
    member_set_mismatch: "부하 표와 멤버십 표의 WLC 구성 불일치",
    membership_missing: "멤버십 관측 미수집 (30초 정합 기준 없음)",
    membership_not_connected: "대표 WLC 자체 멤버십 미연결(CONNECTED 아님)",
    not_representative: "비대표 WLC (대표 WLC만 클러스터 부하 수집)",
    stale_or_expired: "부하 관측 유효기간(150초) 경과",
    not_connected: "SSH 미연결",
    filter_not_supported_for_cluster_load: "대역·검색·Radio 상태 필터에서는 클러스터 전체 AP/단말 부하를 분리 집계할 수 없음",
    verified_active_ap_owner_only: "검증된 Active 소유 AP만 중복 없이 보조 집계",
    incomplete_coverage: "일부 WLC의 최신 활성 AP 관측 누락으로 합계 보류",
    time_unaligned_sources: "WLC 간 활성 AP 관측 시각차 30초 초과로 합계 보류",
    single_controller_filter: "선택 WLC 필터 적용 (전체 합계 아님)",
    no_fresh_active_ap_observations: "유효한 show ap active details 관측 없음",
    publication_unavailable: "게시 갱신 지연 또는 중단",
    service_raw_ssid_bssid_not_published: "서비스 공개 관측에는 원시 SSID/BSSID가 게시되지 않음",
    no_cached_bss_observations: "로컬 캐시된 SSID/BSSID 관측 없음",
    no_cached_bss_for_ap: "이 AP의 캐시된 SSID/BSSID 관측 없음",
    stored_radio_without_verified_physical_ap_id: "저장된 Radio에 검증된 물리 AP 식별자(Wired MAC) 없음",
    desktop_cached_ap_without_verified_physical_mapping: "로컬 캐시 출처 AP 관측 (물리 AP 매핑 미확정)",
    membership_stale: "멤버십 유효기간 만료 (기존 확인 이력만 읽기 전용 유지)",
    unregistered_cluster_peers: "미등록 클러스터 Peer 존재 (등록 WLC만 집계)",
    self_address_mismatch: "클러스터 자체 IP와 등록 IP 불일치 (alias 미구성)",
    duplicate_address_alias: "중복 관리 IP 또는 alias 충돌",
    peer_address_conflict: "Peer 주소 매핑 충돌",
    one_way_peer: "단방향 Peer 보고 (상호 확인 보류)",
    single_report_only: "단독 WLC 보고 (2대 이상 클러스터 미확인)",
    peer_unresponsive: "동료 WLC 응답 미수신 (상호 확인 대기)",
    peer_unconfirmed: "동료 WLC 멤버십 미확정",
    self_not_connected: "자체 클러스터 상태 CONNECTED 아님",
    membership_unconfirmed: "클러스터 멤버십 미확정",
    raw_retired_hourly_boundary_required: "원본 7일 만료 구간 포함 (1시간/1일 집계 경계 기준 조회 권장)",
    RESPONSE_EMPTY: "장비 응답이 비어 있음",
    RESPONSE_INVALID: "응답 크기 또는 자료형 오류",
    CLI_ERROR_RESPONSE: "CLI 오류 응답",
    PAGING_INCOMPLETE: "페이지 표시 또는 제어문자가 남음",
    TABLE_TITLE_MISSING: "예상 표 제목 없음",
    TABLE_TITLE_AMBIGUOUS: "반복 표의 연속성 미확인",
    TABLE_HEADER_MISMATCH: "반복 머리글의 열 구조 불일치",
    TABLE_ROW_LAYOUT: "데이터 행 줄바꿈 또는 예상 밖의 구분선",
    TABLE_FOOTER_AMBIGUOUS: "표 끝의 합계가 여러 번 나타남",
    MULTIPLE_TABLE_BLOCKS: "여러 표 구획 감지",
    UNEXPECTED_TRAILING_DATA: "알려진 범례·부가 통계 외의 데이터 감지",
    TABLE_LEGEND_UNSUPPORTED: "미지원 범례 구조 감지",
    CLI_BOUNDARY_UNCONFIRMED: "명령 응답 경계 미확인",
    FIELD_INVALID: "필드 값 또는 단위를 해석할 수 없음",
    AMBIGUOUS_COLUMN_BOUNDARY: "열 경계 불명확",
    SCHEMA_VALIDATION_FAILED: "표에서 유효한 레코드를 변환할 수 없음",
    PROMPT_TRUNCATION_SUSPECTED: "명령 응답이 프롬프트 경계에서 끊긴 것으로 추정",
    observed: "관측 성공",
    delayed: "갱신 지연",
    failed: "수집 실패",
    protection_withheld: "보호 보류",
    not_run: "미실행",
    unidentified: "식별 불가",
    storage_failed: "저장 실패",
    publication_delayed: "게시 지연",
    parsed: "조회 성공",
    success: "조회 성공",
    disabled: "수집 비활성화",
    configuration_unavailable: "설정 확인 불가",
  };
  const crossCheckLabels = {
    confirmed: "상호 확인",
    peer_disagreement: "Peer 관측 상충",
    time_unaligned: "시각 불일치 (>30초)",
    self_only: "자체 관측만",
    peer_only: "Peer 관측만",
    issue_observed: "상태 이상 관측",
    not_observed: "미관측",
  };
  const obsAttentionLabels = {
    danger: "기준선 위험 참고",
    watch: "기준선 주의 참고",
    normal_reference: "기준선 이내 (참고)",
    incomplete: "일부 지표 누락 (정상 간주 안 함)",
    unmeasured: "지표 미측정",
    unavailable: "현재 관측 불가",
  };
  const metricFieldLabels = {utilization: "사용률", interference: "간섭률", noise: "NF"};
  function formatMissingMetrics(fields) {
    return (fields || []).map(f => metricFieldLabels[f] || f).join(", ");
  }
  function observationAttentionText(obsAtt) {
    if (!obsAtt || typeof obsAtt !== "object") return "관측 참고 미확인";
    const base = obsAttentionLabels[obsAtt.status] || "확인 불가";
    const triggers = (obsAtt.triggers || []).map(t => t.summary).join(" · ");
    const missing = formatMissingMetrics(obsAtt.missing_fields);
    const parts = [base];
    if (triggers) parts.push(triggers);
    if (missing) parts.push("누락: " + missing + " (정상 간주 안 함)");
    if (!triggers && !missing && obsAtt.reason && obsAtt.status !== "normal_reference") {
      parts.push(radioReasonLabel(obsAtt.reason));
    }
    return parts.join(" · ");
  }
  const radioObsOrder = ["observed","delayed","failed","protection_withheld","permission_denied","not_run","unidentified","storage_failed","publication_delayed"];
  function radioReasonLabel(code) {
    if (typeof code !== "string" || !code) return "세부 사유 미확인";
    if (Object.hasOwn(radioReasonLabels,code)) return radioReasonLabels[code];
    return /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(code) ? "세부 사유 미확인 ("+code+")" : "세부 사유 미확인";
  }
  function radioObservationText(row) {
    const status = row?.observation_status || (row?.freshness === "observed" ? "observed" : "delayed");
    const base = radioObsLabels[status] || "확인 불가";
    const reason = row?.observation_reason;
    if (status === "observed" && reason === "within_scheduled_interval") return base + " · 예정 주기 이내";
    if (status !== "observed" && reason && reason !== status && reason !== "stale_or_unconfirmed") {
      return base + " · " + radioReasonLabel(reason);
    }
    return base;
  }
  function clientQualityText(row) {
    if (row?.scope === "aos8_observed_client_table") return "자동 관측 · 현장 미검증";
    if (row?.scope === "locally_attested_client_table") return "현장 검증 관측";
    return "검증 상태 미확인";
  }
  function radioAttestationText(row) {
    const status = row?.attestation_status || (row?.quality === "local_operator_attested" ? "attested" : row?.quality === "aos8_observed" ? "aos8_observed" : "unattested");
    const base = radioAttestLabels[status] || "현장 미검증";
    const reason = row?.attestation_reason;
    if (status === "unattested" && reason === "field_approval_expired") return base + " · 검증 기간 만료";
    if (status === "unattested" && reason === "strict_window_elapsed") return base + " · 엄격 창 경과";
    return base;
  }
  function radioObservationPanel(obs) {
    if (!obs || typeof obs !== "object") return null;
    const box = panel("Radio 관측 및 검증 상태");
    box.classList.add("radio-obs-panel");
    const pub = obs.publication || {};
    const pubText = pub.status === "ok"
      ? "화면 데이터 갱신 정상 · 화면 데이터 갱신 시각 " + time(pub.published_at)
      : (radioObsLabels[pub.status] || "게시 지연") + " · " + radioReasonLabel(pub.reason) + " · 화면 데이터 갱신 시각 " + time(pub.published_at);
    box.append(node("p", pubText, "obs-pub-line"));
    box.append(node("p", "관측 성공과 품질 평가는 별도 집계입니다. 자동 평가는 현장 미검증 상태입니다. 화면 표시·수집·게시 지연은 실제 무선 또는 장비 장애 판정이 아닙니다.", "obs-note"));

    const breakdown = node("dl", null, "obs-breakdown");
    const ctrls = obs.controllers || {};
    const cCounts = ctrls.by_observation_status || {};
    const cBasis = ctrls.basis === "filtered_controllers" ? "필터 WLC" : "등록 WLC";
    const cParts = radioObsOrder
      .filter(k => k === "observed" || (cCounts[k] || 0) > 0)
      .map(k => (radioObsLabels[k] || k) + " " + measure(cCounts[k] || 0));
    definition(
      breakdown,
      "WLC Radio 수집 (분모: " + cBasis + " " + measure(ctrls.denominator) + "대)",
      (cParts.length ? cParts.join(" · ") : "집계 없음") + " | 마지막 성공 " + time(obs.last_success_at) + " · DB 커밋 " + time(obs.last_db_commit_at)
    );

    const rObs = obs.radios?.observation || {};
    const rObsCounts = rObs.by_status || {};
    const rObsParts = radioObsOrder
      .filter(k => k === "observed" || (rObsCounts[k] || 0) > 0)
      .map(k => (radioObsLabels[k] || k) + " " + measure(rObsCounts[k] || 0));
    const freshNote = Number.isFinite(rObs.display_fresh) && Number.isFinite(rObs.strict_fresh) && rObs.display_fresh !== rObs.strict_fresh
      ? " (표시 신선 " + measure(rObs.display_fresh) + " / 엄격 분석 " + measure(rObs.strict_fresh) + ")"
      : "";
    definition(
      breakdown,
      "물리 Radio 관측 상태 (분모: 저장 확인 물리 Radio " + measure(rObs.denominator) + "개)",
      (rObsParts.length ? rObsParts.join(" · ") : "저장 Radio 없음") + freshNote
    );

    const rAtt = obs.radios?.attestation || {};
    const rAttCounts = rAtt.by_status || {};
    definition(
      breakdown,
      "현장 품질 검증 상태 (별도 집계 · 동일 분모 " + measure(rAtt.denominator) + "개)",
      "자동 평가 " + measure(rAttCounts.aos8_observed || 0) + " · 현장 검증 평가 " + measure(rAttCounts.attested || 0) + " · 평가 근거 없음 " + measure(rAttCounts.unattested || 0) + " · 평가 보류 " + measure(rAttCounts.not_evaluated || 0)
    );
    box.append(breakdown);

    const items = ctrls.items || [];
    if (items.length) {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["WLC", "Radio 관측 상태", "사유", "식별/미식별", "마지막 성공", "DB 커밋", "다음 예정"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const c of items) {
        const tr = body.insertRow();
        tr.insertCell().textContent = c.controller || "미확인";
        tr.insertCell().append(stateMark(c.observation_status));
        tr.insertCell().textContent = radioReasonLabel(c.reason);
        tr.insertCell().textContent = measure(c.identified_radios || 0) + " / " + measure(c.unidentified_radios || 0);
        tr.insertCell().textContent = time(c.last_radio_success_at);
        tr.insertCell().textContent = c.db_status === "commit_failed" ? "저장 실패" : time(c.last_db_commit_at);
        tr.insertCell().textContent = time(c.next_radio_due_at);
      }
      wrap.append(t);
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-radio");
      box.append(wrap);
    }

    const unid = obs.radios?.unidentified_reference;
    if (unid && unid.count > 0) {
      const refBox = node("div", null, "obs-ref-panel");
      refBox.append(
        node("h4", "미식별 원본 Radio 참고 관측 (" + measure(unid.count) + "건" + (unid.truncated ? " · 일부 표시" : "") + ")"),
        node("p", "원본 show ap radio-summary 관측 참고값입니다. 확인된 물리 AP/Radio 집계·정식 이력·위험 판정에는 포함되지 않습니다.", "obs-note")
      );
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["출처 WLC", "보고 AP명", "대역", "채널", "사용률 %", "간섭률 %", "NF dBm", "관측 시각 KST", "식별 불가 사유"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const r of unid.rows || []) {
        const tr = body.insertRow();
        for (const v of [
          r.controller || "미확인", r.ap_name || "미확인", r.band || "미확인", r.channel ?? "미측정",
          measure(r.utilization), measure(r.interference), measure(r.noise),
          time(r.observed_at), radioReasonLabel(r.identification_reason),
        ]) {
          tr.insertCell().textContent = v;
        }
      }
      wrap.append(t);
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-unidentified");
      refBox.append(wrap);
      box.append(refBox);
    }
    return box;
  }
  function serviceKpi(label, value, basis, coverage) {
    if (coverage?.status === "partial") {
      const scope = measure(coverage.observed) + "/" + measure(coverage.expected);
      return kpi(label, value, "부분 집계 " + scope + " WLC · 전체 합계 아님", "warn");
    }
    if (value == null && coverage) {
      if (coverage.status === "waiting") return kpi(label, "첫 수집 대기", "수집 완료 후 표시", "", true);
      if (coverage.status === "failed") return kpi(label, "수집 실패", "WLC 수집 상태 확인", "warn", true);
      if (coverage.status === "delayed") return kpi(label, "수집 지연", "최신 관측 미확인", "warn", true);
    }
    return kpi(label, value, basis);
  }
  function unconfirmedClientNote(n) {
    return Number.isFinite(n) && n > 0 ? " · 소속 미확인 " + measure(n) + "대 (합계 제외)" : "";
  }
  function clientCountKpi(k, cc) {
    if (!cc || typeof cc !== "object" || !cc.mode) {
      return kpi("활성 단말", k.clients, "확인한 수집 범위");
    }
    const lastFull = cc.last_full_success;
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      const caption = "전체 " + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC 고유 단말" + unconfirmedClientNote(cc.full.conflicting_clients);
      return kpi("활성 단말", cc.full.active_clients, caption);
    }
    if (cc.mode === "partial" && cc.scope?.kind === "single_controller" && cc.scope.active_clients != null) {
      const caption = (cc.scope.controller || "선택 WLC") + " 단독 고유 단말 · 전체 합계 아님" + unconfirmedClientNote(cc.scope.conflicting_clients);
      return kpi("활성 단말 (선택 WLC)", measure(cc.scope.active_clients), caption, "", true);
    }
    if (cc.mode === "partial" && cc.partial?.active_clients != null) {
      const missing = (cc.partial.missing_controllers || []).map(m => m.controller).join(", ");
      let caption = "부분 집계 " + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC" + (missing ? " (누락: " + missing + ")" : "") + " · 전체 합계 아님" + unconfirmedClientNote(cc.partial.conflicting_clients);
      if (lastFull) caption += " · 마지막 전체 " + measure(lastFull.active_clients) + "대 (갱신 지연)";
      return kpi("활성 단말 (부분)", "부분 " + measure(cc.partial.active_clients), caption, "warn", true);
    }
    if (cc.mode === "stale_last_full" && lastFull) {
      const caption = "갱신 지연 · 마지막 전체(" + measure(lastFull.coverage) + "/" + measure(lastFull.expected_controllers) + "): " + measure(lastFull.active_clients) + "대 (" + time(lastFull.observed_at) + ")";
      return kpi("활성 단말", null, caption, "warn");
    }
    if (cc.mode === "scope_unsupported") {
      return kpi("활성 단말", null, "선택 필터에서는 고유 단말 합계를 분리 집계할 수 없음");
    }
    const clientReasons = {
      awaiting_first_collection: "첫 단말 수집 대기",
      session_reconnected: "재접속 후 새 단말 관측 대기",
      permission_denied: "단말 명령 권한 부족",
      unsupported: "단말 명령 미지원",
    };
    return kpi("활성 단말", null, Object.hasOwn(clientReasons, cc.reason) ? clientReasons[cc.reason] : radioReasonLabel(cc.reason));
  }
  function clientCountPanel(cc) {
    if (!cc || typeof cc !== "object" || (!cc.controllers?.length && !cc.last_full_success && cc.mode === "unavailable")) {
      return null;
    }
    const box = panel("단말 집계 상태 (show ap association)");
    box.classList.add("client-count-panel");
    box.append(node("p", "고유 활성 단말 수이며 BSS 연결 수나 접속 세션 수와 다릅니다. 여러 WLC에서 같은 위치에 보고된 동일 단말은 한 번만 셉니다. 서로 다른 위치에 동시에 보고되어 소속이 확인되지 않은 단말은 합계에서 제외합니다.", "obs-note"));
    const dl = node("dl", null, "obs-breakdown");
    if (cc.mode === "full" && cc.full?.active_clients != null) {
      definition(dl, "전체 집계 (등록 전체 coverage)", measure(cc.full.active_clients) + "대 (" + measure(cc.full.coverage) + "/" + measure(cc.full.expected_controllers) + " WLC · 관측 " + time(cc.full.observed_at) + ")" + unconfirmedClientNote(cc.full.conflicting_clients));
    } else {
      definition(dl, "전체 집계 (등록 전체 coverage)", "미확인 · " + radioReasonLabel(cc.reason));
    }
    if (cc.partial?.active_clients != null) {
      const obsList = (cc.partial.observed_controllers || []).join(", ") || "없음";
      const missList = (cc.partial.missing_controllers || []).map(m => m.controller + "(" + radioReasonLabel(m.reason) + ")").join(", ");
      definition(dl, "부분 집계 (전체 합계 아님)", measure(cc.partial.active_clients) + "대 (" + measure(cc.partial.coverage) + "/" + measure(cc.partial.expected_controllers) + " WLC · 관측: " + obsList + (missList ? " · 누락: " + missList : "") + " · 관측 " + time(cc.partial.observed_at) + ")" + unconfirmedClientNote(cc.partial.conflicting_clients));
    }
    if (cc.last_full_success) {
      const lf = cc.last_full_success;
      definition(dl, "마지막 전체 성공값", measure(lf.active_clients) + "대 (" + measure(lf.coverage) + "/" + measure(lf.expected_controllers) + " WLC · 관측 " + time(lf.observed_at) + ")" + (lf.stale ? " · 갱신 지연 (이전 값)" : " · 최신") + unconfirmedClientNote(lf.conflicting_clients));
    }
    if (cc.scope && cc.scope.kind !== "all_registered") {
      const scopeMsg = cc.scope.kind === "single_controller"
        ? (cc.scope.active_clients != null
            ? (cc.scope.controller + " 단독 고유 활성 단말 " + measure(cc.scope.active_clients) + "대 (관측 " + time(cc.scope.observed_at) + ")" + unconfirmedClientNote(cc.scope.conflicting_clients))
            : (cc.scope.controller + " 단독 단말 집계 불가 · " + radioReasonLabel(cc.scope.reason)))
        : ("선택 범위 집계 불가 · " + radioReasonLabel(cc.scope.reason) + " (" + (cc.scope.unsupported_filters || []).join(", ") + ")");
      definition(dl, "선택 범위 집계", scopeMsg);
    }
    box.append(dl);
    if (cc.controllers?.length) {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const h of ["WLC", "단말 수집 상태", "사유", "단독 고유 단말", "소속 미확인", "마지막 성공", "다음 예정"]) {
        const th = node("th", h); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const c of cc.controllers) {
        const tr = body.insertRow();
        tr.insertCell().textContent = c.controller || "미확인";
        tr.insertCell().append(stateMark(c.status));
        tr.insertCell().textContent = radioReasonLabel(c.reason);
        tr.insertCell().textContent = measure(c.active_clients);
        tr.insertCell().textContent = c.conflicting_clients == null ? "미측정" : measure(c.conflicting_clients);
        tr.insertCell().textContent = time(c.last_success_at);
        tr.insertCell().textContent = time(c.next_due_at);
      }
      wrap.append(t);
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-clients");
      box.append(wrap);
    }
    return box;
  }
  function stateLabel(state) {
    const local=["수집 대기","연결 중","조회 중","연결 성공","정상 관측","정기 수집 중지","미연결","조회 실패","SSH 연결 실패","SSH 알고리즘 불일치","SSH 종료 확인 실패","부분 관측"];
    if(local.includes(state))return state;
    if(radioObsLabels[state])return radioObsLabels[state];
    return ({self_only:"자체 관측",peer_only:"Peer 관측",peer_disagreement:"Peer 관측 상충",time_unaligned:"시각 불일치",peer_issue_observed:"Peer 상태 확인 필요",self_issue_observed:"자체 상태 확인 필요",connected_observed:"멤버십 관측",running:"점검 중",observed:"최근 관측",fresh:"최근 관측",stale:"갱신 지연",partial:"부분 관측",error:"수집 오류",offline:"연결 중단",
      unavailable:"미관측",unknown:"미확인",pending:"첫 수집 대기",stopped:"정기 수집 중지",collecting:"갱신 중",
      unobserved:"미관측",unverified:"미검증",stale_or_unconfirmed:"오래됨 / 확인 불가"})[state] || "확인 불가";
  }
  function stateMark(state) {
    const span=node("span",stateLabel(state),"observation-state");
    span.dataset.tone=["observed","fresh","connected_observed","연결 성공","정상 관측"].includes(state) ? "good" : ["partial","error","stale","offline","delayed","failed","protection_withheld","permission_denied","unidentified","storage_failed","publication_delayed","조회 실패","SSH 연결 실패","SSH 알고리즘 불일치","SSH 종료 확인 실패","부분 관측"].includes(state) ? "warn":"";
    return span;
  }
  function panel(title) {
    const box=node("section",null,"ui-panel"); box.append(node("h3",title)); return box;
  }
  function definition(parent,label,value) {parent.append(node("dt",label),node("dd",value));}
  // A peer is current only after the server's reciprocal, 30-second check.
  // Keep historical and withheld evidence disjoint from confirmed components.
  function topologyIndex(data) {
    const topo = data.topology || {}, rows = new Map(), pairs = new Map();
    for (const row of data.controllers || topo.nodes || []) {
      if (typeof row?.id === "string" && row.id.trim() && !rows.has(row.id)) rows.set(row.id, row);
    }
    const add = (edges, kind) => {
      for (const edge of edges || []) {
        if (!rows.has(edge?.from) || !rows.has(edge?.to) || edge.from === edge.to) continue;
        if (kind === "current" && (data.available !== true || data.paused || edge.current_confirmed === false ||
            edge.state !== "connected_observed" || !Number.isFinite(edge.observed_at))) continue;
        const key = JSON.stringify([edge.from, edge.to].sort());
        if (!pairs.has(key)) pairs.set(key, {...edge, kind});
      }
    };
    add(topo.links, "current");
    add(topo.withheld_links, "held");
    add(topo.last_confirmed_links, "previous");
    return {rows, edges: [...pairs.values()]};
  }
  const byId = (a,b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  function observedRole(row, fallback="역할 미확인") {
    return row.membership?.role_conflicts?.length ? "역할 상충" : roleOf(row) || fallback;
  }
  function roleOf(row) {
    return roleLabel(row.membership?.role);
  }
  function roleLabel(value) {
    const role = String(value || "").toLowerCase();
    return role === "leader" ? "Leader" : role === "member" ? "Member" : "";
  }
  function controllerGroups(data, index=topologyIndex(data)) {
    const {rows, edges} = index, groups = [], assigned = new Map(), configs = new Map();
    // Configuration order is stable across refreshes. Keep the lexical group
    // identifier for links, independent of the placement of its first card.
    const position = new Map([...rows.keys()].map((id, i) => [id, i]));
    const graph = new Map([...rows.keys()].map(id => [id, []]));
    for (const row of rows.values()) {
      const cfg = row.display_group;
      if (!cfg?.id) continue;
      const key = cfg.type + "/" + cfg.id;
      if (!configs.has(key)) configs.set(key, []);
      configs.get(key).push(row);
    }
    function group(type, members) {
      members.sort(byId);
      const g = {type, rows:members, id:members[0].id, confirmed:0, held:0, conflicts:0, internalHeld:0};
      groups.push(g);
      for (const row of members) assigned.set(row.id,g);
    }
    function components(kind, type) {
      for (const adjacent of graph.values()) adjacent.length = 0;
      for (const edge of edges) {
        if (edge.kind !== kind || assigned.has(edge.from) || assigned.has(edge.to)) continue;
        graph.get(edge.from).push(edge.to);
        graph.get(edge.to).push(edge.from);
      }
      for (const [id, adjacent] of graph) {
        if (!adjacent.length || assigned.has(id)) continue;
        const ids = new Set([id]);
        for (const member of ids) for (const peer of graph.get(member)) ids.add(peer);
        group(type, [...ids].map(key => rows.get(key)));
      }
    }
    components("current", "cluster");
    // Retained evidence is for card membership only, not connected-link counts.
    // Never bridge established groups on a historical edge or hide observed conflicts.
    if (data.available === true && !data.paused) {
      const choices = new Map(), bad = new Set();
      for (const edge of edges) {
        if (["peer_disagreement","membership_issue_observed"].includes(edge.reason)) {
          bad.add(edge.from); bad.add(edge.to);
        }
        if (edge.kind === "current" || !["time_unaligned","unidirectional_only","membership_stale_or_unconfirmed"].includes(edge.reason)) continue;
        for (const [id, peer] of [[edge.from,edge.to],[edge.to,edge.from]]) {
          const g = assigned.get(peer), row = rows.get(id), target = rows.get(peer);
          if (!g || assigned.has(id) || g.type !== "cluster") continue;
          const a = row.display_group, b = target.display_group;
          const configured = a?.type === "cluster" && b?.type === "cluster" && a.id === b.id;
          if ((a || b) && !configured) continue;
          if (!edge.retain_display_membership) continue;
          if (["peer_disagreement","self_issue_observed","peer_issue_observed"].includes(row.membership?.state)) continue;
          const entries = choices.get(id) || new Map();
          const label = edge.reason === "time_unaligned" ? "시각 재정렬 중" : "교차 확인 대기";
          if (label === "시각 재정렬 중" || !entries.has(g)) entries.set(g,label);
          choices.set(id,entries);
        }
      }
      for (const [id, candidates] of choices) {
        if (candidates.size !== 1 || bad.has(id)) continue;
        const [[g, label]] = candidates;
        g.rows.push(rows.get(id)); g.rows.sort(byId);
        (g.retained ||= new Map()).set(id,label);
        assigned.set(id,g);
      }
      // Preserve 2+ node clusters when all members are temporarily held only by
      // collection timing skew (time_unaligned / unidirectional_only) with no conflict.
      for (const adjacent of graph.values()) adjacent.length = 0;
      for (const edge of edges) {
        if (edge.kind === "current" || assigned.has(edge.from) || assigned.has(edge.to)) continue;
        if (bad.has(edge.from) || bad.has(edge.to)) continue;
        if (!["time_unaligned","unidirectional_only","membership_stale_or_unconfirmed"].includes(edge.reason)) continue;
        if (!edge.retain_display_membership) continue;
        const rA = rows.get(edge.from), rB = rows.get(edge.to);
        if (["peer_disagreement","self_issue_observed","peer_issue_observed"].includes(rA?.membership?.state)) continue;
        if (["peer_disagreement","self_issue_observed","peer_issue_observed"].includes(rB?.membership?.state)) continue;
        graph.get(edge.from).push(edge.to);
        graph.get(edge.to).push(edge.from);
      }
      for (const [id, adjacent] of graph) {
        if (!adjacent.length || assigned.has(id)) continue;
        const ids = new Set([id]);
        for (const member of ids) for (const peer of graph.get(member)) ids.add(peer);
        if (ids.size >= 2) {
          group("cluster", [...ids].map(key => rows.get(key)));
          assigned.get(id).retained = new Map([...ids].map(key => [key, "교차 확인 대기"]));
        }
      }
    }
    for (const members of configs.values()) {
      if (members[0].display_group.type !== "ha") continue;
      const remaining = members.filter(r => !assigned.has(r.id));
      if (remaining.length) group("ha", remaining);
    }
    // A held edge may describe a candidate, never a bridge into either type above.
    components("held", "candidate");
    for (const row of rows.values()) if (!assigned.has(row.id)) group("single", [row]);
    for (const edge of edges) {
      const a = assigned.get(edge.from), b = assigned.get(edge.to);
      if (edge.kind === "current") a.confirmed++;
      if (edge.kind !== "held") continue;
      for (const g of new Set([a,b])) {
        if (edge.reason === "peer_disagreement") g.conflicts++;
        else g.held++;
        if (a === b) g.internalHeld++;
      }
    }
    for (const g of groups) {
      const members = g.rows, n = members.length, cfg = members[0].display_group;
      const cluster = g.type === "cluster", ha = g.type === "ha";
      const aligned = cfg && cfg.type === g.type && configs.get(cfg.type + "/" + cfg.id)?.length === n &&
        members.every(r => r.display_group?.id === cfg.id && r.display_group.type === cfg.type && r.display_group.name === cfg.name);
      g.name = aligned ? (cfg.name || cfg.id) : ({cluster:"클러스터", candidate:"구성 후보", single:"미소속", ha:"HA"})[g.type] + " · " + g.id;
      g.displayGroup = aligned ? cfg : null;
      g.configIssue = Boolean(members.some(r => r.display_group) && !aligned);
      g.possible = cluster || g.type === "candidate" ? n * (n-1) / 2 : 0;
      g.missing = Math.max(0, g.possible - g.confirmed - g.internalHeld);
      if (ha) {
        const roles = members.map(r => r.display_group.role);
        if (n !== 2 || !roles.includes("Active") || !roles.includes("Standby")) g.configIssue = true;
      }
      const conflicting = members.some(r => r.membership?.role_conflicts?.length);
      if (conflicting) g.roleIssue = "역할 상충";
      if (cluster) {
        const leaders = members.filter(r => roleOf(r) === "Leader");
        g.multipleLeaders = leaders.length > 1;
        if (g.multipleLeaders) g.roleIssue = "역할 상충";
        else if (!conflicting) g.roleIssue = leaders.length !== 1 || members.some(r => !roleOf(r)) ? "역할 미확인" : "";
      }
      g.review = Boolean(g.configIssue || g.roleIssue || g.missing || g.held || g.conflicts ||
        members.some(r => r.recent_error || r.membership?.unknown_peer_count || cardState(r,data).tone === "warn"));
      members.sort((a,b) => position.get(a.id) - position.get(b.id));
    }
    return groups.sort((a,b) => position.get(a.rows[0].id) - position.get(b.rows[0].id));
  }
  function cardState(row, data) {
    const ssh = row.ssh_connection?.status;
    if (data.paused || ssh === "paused") return {text:"일시 중지",tone:""};
    const summary = row.command_summary || {};
    if (summary.stopped) return {text:"수집 중지",tone:""};
    if (ssh === "auth_blocked") return {text:"인증 보류",tone:"warn"};
    if (ssh === "reconnecting") return {text:"재연결 중",tone:"warn"};
    if (ssh === "disconnected") return {text:"SSH 중단",tone:"warn"};
    if (row.radio_db_status === "commit_failed") return {text:"저장 실패",tone:"warn"};
    if (row.collection_role === "unknown") return {text:"역할 미확인",tone:"warn"};
    if (summary.failed) return {text:"일부 수집 실패",tone:"warn"};
    if (summary.clock) return {text:"시각 확인 필요",tone:"warn"};
    if (row.status?.startsWith("CPU 보호")) return {text:"CPU 보호",tone:"warn"};
    if (summary.held) return {text:"수집 보류",tone:"warn"};
    if (summary.delayed) return {text:"수집 지연",tone:"warn"};
    if (row.channel_usage?.status==="delayed") return {text:"Radio 지연",tone:"warn"};
    if (row.channel_usage?.status==="expired") return {text:"Radio 만료",tone:"warn"};
    if (data.available === false) return {text:data.published_at ? "게시 지연" : "수집 대기",tone:data.published_at ? "warn" : ""};
    if (row.resource_collection?.cpu_status === "stale" || row.resource_collection?.memory_status === "stale")
      return {text:"자원 지연",tone:"warn"};
    if (row.membership?.state === "peer_disagreement") return {text:"피어 상충",tone:"warn"};
    if (summary.unknown) return {text:"예정 미확인",tone:""};
    if (summary.scheduled) return {text:"수집 예정",tone:""};
    if (summary.active && summary.ok === summary.active) return {text:"정상 관측",tone:"good"};
    if (row.status === "조회 완료") return {text:"조회 완료",tone:"good"};
    if (row.status === "일부 조회 · 명령 결과 확인") return {text:"일부 조회",tone:"warn"};
    if (row.status === "조회 완료 · 관측 행 없음") return {text:"관측 없음",tone:""};
    if (row.recent_error) return {text:"오류 기록",tone:"warn"};
    if (["observed","fresh","정상 관측"].includes(row.status)) return {text:"관측",tone:"good"};
    if (row.status === "connected_observed") return {text:"멤버십",tone:"good"};
    if (ssh === "connected" && row.status === "unknown") return {text:"SSH 연결",tone:""};
    return {text:stateLabel(row.status), tone:["unknown","pending","수집 대기"].includes(row.status) ? "" : "warn"};
  }
  function wlcCardSummary(row, data, now=Date.now()/1000) {
    const ssh=row.ssh_connection?.status, radio=row.radio_observation_status, timing=row.card_timing||{};
    const live=data.available===true&&!data.paused&&ssh==="connected";
    const measured=live&&Number.isInteger(timing.cpu_reply_ms)&&timing.cpu_reply_ms>=0&&timing.cpu_reply_ms<=90000&&
      Number.isFinite(timing.cpu_reply_valid_until)&&now<=timing.cpu_reply_valid_until;
    const reply=measured ? "CPU CLI "+(timing.cpu_reply_ms===0?"<1":timing.cpu_reply_ms)+" ms" : "CPU CLI 미확인";
    const due=live&&Number.isFinite(timing.next_due_at)?timing.next_due_at:null;
    let hint="";
    if(data.paused||ssh==="paused") hint="수집 중지 · 재개 상태 확인";
    else if(ssh==="auth_blocked") hint="인증 보류 · 읽기 전용 계정과 장비 키 확인";
    else if(ssh==="disconnected"||ssh==="reconnecting") hint="SSH 미연결 · 수집 PC 경로와 연결 상태 확인";
    else if(row.radio_db_status==="commit_failed"||radio==="storage_failed") hint="저장 실패 · 수집 PC 저장소 확인";
    else if(data.available===false) hint="최신 게시 없음 · 수집 진단 확인";
    else if(radio==="protection_withheld"||row.status?.startsWith("CPU 보호"))
      hint=row.device_role==="mm" ? "보호 보류 · MM CPU 확인" : "보호 보류 · WLC CPU 확인";
    else if(radio==="permission_denied") hint="명령 권한 부족 · 읽기 전용 권한 확인";
    else if(radio==="failed"||row.recent_error||row.status==="일부 조회 · 명령 결과 확인") hint="일부 명령 미확인 · 수집 진단 확인";
    else if(["delayed","publication_delayed"].includes(radio)) hint="관측 지연 · 마지막 성공 시각 확인";
    const published=data.published_at, observation=data.radio_observation;
    let priorRadioAt=null, priorRadioUntil=null;
    if(data.available===true&&data.paused===false&&row.matches_filter!==false&&
       ["connected","disconnected","reconnecting"].includes(ssh)&&radio==="failed"&&
       row.radio_db_status!=="commit_failed"&&!row.status?.startsWith("CPU 보호")&&
       observation?.publication?.status==="ok"&&Number.isFinite(published)&&published>0&&
       published<=now&&now-published<=120&&Array.isArray(observation.controllers?.items)){
      const matching=observation.controllers.items.filter(item=>item?.controller===row.id);
      if(matching.length===1){
        const evidence=matching[0], last=evidence.last_radio_success_at, attempt=evidence.last_radio_attempt_at;
        if(evidence.observation_status==="failed"&&evidence.reason!=="auth_blocked"&&
           evidence.commands?.["show ap radio-summary"]?.status==="transport_error"&&
           Number.isFinite(last)&&last>0&&Number.isFinite(attempt)&&attempt>last&&attempt<=published){
          priorRadioAt=last;priorRadioUntil=published+120;
        }
      }
    }
    return {reply,due,hint,validUntil:measured?timing.cpu_reply_valid_until:null,priorRadioAt,priorRadioUntil};
  }
  function channelUsage(row,data,noc,now=Date.now()/1000){
    const sample=row?.channel_usage, at=sample?.observed_at, publication=data?.published_at;
    if(!sample||!data.available||data.paused||row.matches_filter===false||
       data.radio_observation?.publication?.status!=="ok"||!Number.isFinite(publication)||publication>now||
       ["auth_blocked","paused"].includes(row.ssh_connection?.status))return null;
    const label="채널 최대 사용률 ";
    if(sample.status==="unmeasured")return {status:"unmeasured",text:label+"미측정"};
    if(sample.status==="expired")return {status:"expired",text:label+"기록 만료"};
    if(!["current","delayed"].includes(sample.status)||!operatorAbsoluteKst(at)||at>publication||
       !Number.isFinite(sample.value)||sample.value<0||sample.value>100)return null;
    if(now-at>=180)return {status:"expired",text:label+"기록 만료"};
    const delay=sample.status==="delayed";
    const reading=delay?(noc?"":" · 이전 "+measure(sample.value,"%")):measure(sample.value,"%");
    return {status:sample.status,at,text:label+(delay?"갱신 지연":"")+reading};
  }
  function channelLine(row,usage,prefix=false){
    const line=node("span",(prefix?row.id+" · ":"")+usage.text,"wlc-channel-usage");
    line.dataset.usageWlc=row.id;
    line.dataset.usageState=usage.status;
    if(usage.at){
      line.dataset.channelAt=String(usage.at);
      const at=node("time",operatorAbsoluteKst(usage.at));
      at.dateTime=new Date(usage.at*1000).toISOString();
      line.append(" · ",at);
    }
    if(prefix)line.dataset.channelHeading="true";
    return line;
  }
  function wlcCountdownText(due, now=Date.now()/1000) {
    if(!Number.isFinite(due)||due-now>7200)return "다음 수집 미확인";
    return due>now ? "다음 수집 "+Math.ceil(due-now)+"초" : "다음 수집 시각 확인 중";
  }
  function tickWlcCards(root, now=Date.now()/1000) {
    for(const item of root?.querySelectorAll("[data-channel-at]")||[]){
      if(item.dataset.channelAt&&now-Number(item.dataset.channelAt)>=180){
        const label=item.dataset.channelHeading?item.dataset.usageWlc+" · ":"";
        item.textContent=label+"채널 최대 사용률 기록 만료";
        item.dataset.usageState="expired";
        delete item.dataset.channelAt;
      }
    }
    for(const item of root?.querySelectorAll("[data-wlc-due]")||[]){
      const text=wlcCountdownText(item.dataset.wlcDue ? Number(item.dataset.wlcDue) : null, now);
      if(item.textContent!==text)item.textContent=text;
    }
    for(const item of root?.querySelectorAll("[data-wlc-reply-until]")||[]){
      const until=Number(item.dataset.wlcReplyUntil);
      if(now>until&&item.textContent!=="CPU CLI 미확인")item.textContent="CPU CLI 미확인";
    }
    for(const item of root?.querySelectorAll("[data-wlc-prior-until]")||[]){
      if(item.dataset.wlcPriorUntil&&now>Number(item.dataset.wlcPriorUntil))item.remove();
    }
  }
  function groupSummary(g) {
    const parts = [];
    if (g.type === "cluster" || g.type === "candidate") parts.push("피어 확인 " + g.confirmed + "/" + g.possible);
    if (g.type === "ha") parts.push("실제 역할·전환 미확인");
    if (g.type === "single") parts.push("소속 미확인");
    if (g.held) parts.push("보류 " + g.held);
    if (g.conflicts) parts.push("상충 " + g.conflicts);
    if (g.missing) parts.push("미관측 " + g.missing);
    if (g.roleIssue) parts.push(g.roleIssue);
    if (g.configIssue) parts.push(g.type === "ha" ? "설정 검토" : "설정 상충");
    return parts.join(" · ");
  }
  function controllerSnapshot(row, data) {
    const find = items => items?.find(item => item.controller === row.id);
    function load(kind) {
      const block = data.load?.[kind];
      if (block?.data_source === "cluster_load") {
        for (const section of block.status === "multi_cluster" ? block.groups || [] : [block]) {
          const item = find(section.rows);
          if (item) return {...item, official:true, data_source:"cluster_load", observed_at:section.observed_at};
        }
      }
      const active = block?.fallback?.available && find(block.fallback.rows);
      if (active) return {...active, standby:null, official:false, data_source:"active_ap_fallback"};
      return {data_source:"unavailable",reason:block?.reason || "not_run"};
    }
    return {...row, radio_observation:find(data.radio_observation?.controllers?.items),
      client_count:find(data.client_count?.controllers), ap_load:load("ap"), client_load:load("client")};
  }
  function controllerDetail(row, data) {
    const box = node("div",null,"wlc-peer-detail");
    if (!data) return box;
    const index = topologyIndex(data), current = index.rows.get(row.id);
    if (!current) return box;
    const g = controllerGroups(data,index).find(group => group.rows.some(r => r.id === row.id));
    const cfg = current.display_group;
    box.append(node("h4","논리 멤버십 · " + g.name),node("p",groupSummary(g)));
    if (cfg) box.append(node("p","사용자 설정 · " + (cfg.name || cfg.id) + (cfg.type === "ha"
      ? " · 설정상 " + (cfg.role || "역할 미지정") + " · 실제 HA 역할 및 전환 미확인" : " · 클러스터 표시명")));
    box.append(node("p","게시 시각 " + time(data.published_at) + " · 멤버십 마지막 성공 " + time(current.membership?.last_success_at)));
    for (const target of index.rows.values()) {
      for (const evidence of target.membership?.role_conflicts || []) {
        if (target.id !== row.id && evidence.observer !== row.id) continue;
        box.append(node("p", "역할 상충 · " + target.id + " 자체 보고 " + roleOf(target) +
          " (" + time(target.membership.observed_at) + ") · " + evidence.observer + " 보고 " +
          roleLabel(evidence.role) + " (" + time(evidence.observed_at) + ") · 연결 상태와 별도", "warn"));
      }
    }
    const stale = ["cpu","memory"].filter(key => current.resource_collection?.[key + "_status"] === "stale");
    if (stale.length) box.append(node("p",stale.map(k => k === "cpu" ? "CPU" : "메모리").join(" · ") +
      " 갱신 지연 · 이전 관측은 현재값으로 사용할 수 없습니다.","warn"));
    const peers = new Map();
    if (["cluster","candidate"].includes(g.type)) {
      for (const peer of g.rows) if (peer.id !== row.id) peers.set(peer.id,null);
    }
    for (const edge of index.edges) {
      if (edge.from === row.id || edge.to === row.id) peers.set(edge.from === row.id ? edge.to : edge.from,edge);
    }
    if (!peers.size) { box.append(node("p","현재 확인할 수 있는 피어 근거가 없습니다.")); return box; }
    const wrap = node("div",null,"table-wrap"), t = node("table"), head = t.createTHead().insertRow();
    for (const label of ["상대 WLC","피어 상태","관측 / 마지막 확인 시각","사유"]) {
      const th = node("th",label); th.scope="col"; head.append(th);
    }
    const body = t.createTBody();
    for (const [id,edge] of peers) {
      const status = !edge ? "미관측" : edge.kind === "current" ? "상호 확인" : edge.kind === "previous" ? "과거 확인 · 현재 미확인" :
        edge.reason === "peer_disagreement" ? "상충" : "보류";
      const tr = body.insertRow();
      for (const value of [id,status,time(edge?.observed_at ?? edge?.last_confirmed_at),
          edge?.reason ? radioReasonLabel(edge.reason) : "—"]) tr.insertCell().textContent=value;
    }
    wrap.append(t);
    window.AwqmDiagnosticDom?.configureTable?.(t,"overview-peers");
    box.append(wrap);
    return box;
  }
  function groupLoadEvidence(load, slots, fallback = false) {
    const set = new Set(slots);
    if (!load || !set.size) return null;
    const exact = rows => rows?.length === set.size &&
      new Set(rows.map(r => r.controller)).size === set.size &&
      rows.every(r => set.has(r.controller));
    const options = load.groups?.length ? load.groups : [load];
    const block = load.data_source === "cluster_load" && options.find(g =>
      g.registration_scope === "complete" && !g.is_filtered_slice &&
      load.filter_scope !== "single_controller" && Number.isSafeInteger(g.observed_at) && exact(g.rows));
    if (block) return {rows:block.rows, at:block.observed_at, membership:block.membership_at,
      source:block.source, active:block.cluster_total_active ?? block.active_total,
      standby:block.cluster_total_standby ?? block.standby_total, fallback:false};
    const b=load.fallback;
    // An AP-only fallback is usable only when its peer coverage proves this exact group.
    if (fallback && b?.available && exact(b.rows) && b.coverage===set.size &&
        b.expected_controllers===set.size && Number.isSafeInteger(b.verified_active_total) &&
        b.rows.every(r=>Number.isSafeInteger(r.observed_at))){
      return {rows:b.rows,at:Math.max(...b.rows.map(r=>r.observed_at)),active:b.verified_active_total,
        standby:null,fallback:true};
    }
    return null;
  }
  function groupActiveValues(evidence){
    if (!evidence || !Number.isSafeInteger(evidence.active) || evidence.active<0) return null;
    const values=evidence.rows.map(r=>r.active);
    if (values.some(v=>!Number.isSafeInteger(v)||v<0) ||
        values.reduce((a,b)=>a+b,0)!==evidence.active) return null;
    return values;
  }
  function groupActiveShares(evidence){
    const values=groupActiveValues(evidence);
    if (!values || evidence.active===0 || values.length<2) return null;
    const denominator=BigInt(evidence.active);
    return values.map((active,i)=>({
      controller:evidence.rows[i].controller,
      percent:active/evidence.active*100,
      // Compare the integer ratio, not the rounded label or the collector CPU guard.
      concentrated:BigInt(active)*10n>=denominator*7n,
    }));
  }
  function groupLoadLeader(evidence){
    if (!evidence) return "미측정";
    const values=groupActiveValues(evidence);
    if (!values) return "합계 미확인";
    if (evidence.active===0) return "0대 · 비율 없음";
    const highest=Math.max(...values);
    const peers=evidence.rows.filter(r=>r.active===highest).map(r=>r.controller);
    return (peers.length>1?"공동 최다 ":"")+peers.join(", ")+" "+number.format(highest)+"대 ("+
      pct(Math.round(highest*1000/evidence.active)/10)+")";
  }
  function loadSummaryModel(data,slots){
    const ap=groupLoadEvidence(data.load?.ap,slots,true);
    const client=groupLoadEvidence(data.load?.client,slots);
    // Keep complete evidence for each metric, without implying a shared round.
    const sameRound=ap&&client&&!ap.fallback&&ap.source&&ap.source===client.source&&
      Number.isSafeInteger(ap.membership)&&ap.membership===client.membership&&Math.abs(ap.at-client.at)<=30;
    const last = (load) => {
      const saved=load?.last_valid;
      if(!saved)return null;
      return groupLoadEvidence({...saved,data_source:"cluster_load",filter_scope:load.filter_scope},slots)?.at??null;
    };
    return {ap,client,differentRounds:Boolean(ap&&client&&!sameRound),apLeader:groupLoadLeader(ap),clientLeader:groupLoadLeader(client),
      apLast:last(data.load?.ap),clientLast:last(data.load?.client),
      apShares:groupActiveShares(ap),clientShares:groupActiveShares(client)};
  }
  function renderGroupLoad(data,slots,noc,expanded,key){
    const model=loadSummaryModel(data,slots), box=node("section",null,"group-load-summary");
    const summary=node("p","Active AP 최다: "+model.apLeader+" · Active 단말 최다: "+model.clientLeader);
    if(model.ap?.fallback)summary.append(document.createTextNode(" · AP 인벤토리 근거 (Standby 미측정)"));
    if(model.differentRounds)summary.append(document.createTextNode(
      " · 단말 부하 시각 차이 있음 (AP "+time(model.ap.at)+" / 단말 "+time(model.client.at)+")"));
    const missing=[];
    if(!model.ap&&model.apLast!=null)missing.push("AP 마지막 완전 표본 "+time(model.apLast));
    if(!model.client&&model.clientLast!=null)missing.push("단말 마지막 완전 표본 "+time(model.clientLast));
    box.append(summary);
    if(missing.length&&!noc)box.append(node("small",missing.join(" · ")));
    if(noc)return box;
    const details=node("details",null,"group-load-details");
    const opener=node("summary","부하 상세");
    opener.dataset.focusKey="group-load-"+key;
    details.open=expanded?.has(key)??false;
    details.addEventListener("toggle",()=>{if(details.isConnected&&expanded){
      if(details.open)expanded.add(key);else expanded.delete(key);
    }});
    details.append(opener);
    const note=(a,kind)=>a?kind+" Active 분모 "+countOrUnknown(a.active)+"대 / Standby 분모 "+
      countOrUnknown(a.standby)+"대 · "+time(a.at):kind+" 동일 그룹·회차 표본 미측정";
    details.append(node("small",note(model.ap,"AP")+" · "+note(model.client,"단말")));
    const wrap=node("div",null,"table-wrap"), t=node("table"), head=t.createTHead().insertRow();
    wrap.tabIndex=0;
    wrap.setAttribute("role","region");
    wrap.setAttribute("aria-label","WLC별 Active 및 Standby 부하");
    for(const label of ["WLC","AP Active","AP Standby","단말 Active","단말 Standby"]){
      const th=node("th",label);th.scope="col";head.append(th);
    }
    const body=t.createTBody();
    const maps=[model.ap,model.client].map(e=>new Map((e?.rows||[]).map(r=>[r.controller,r])));
    const format=(r,k)=>Number.isSafeInteger(r?.[k])?number.format(r[k])+"대"+
      (Number.isFinite(r[k+"_share_percent"])?" ("+pct(r[k+"_share_percent"])+")":""):"미측정";
    const shareMaps=[model.apShares,model.clientShares].map(rows=>new Map((rows||[]).map(r=>[r.controller,r])));
    for(const slot of slots){
      const tr=body.insertRow(), th=node("th",slot);th.scope="row";tr.append(th);
      maps.forEach((map,i)=>{
        const row=map.get(slot), cell=tr.insertCell(), share=shareMaps[i].get(slot);
        cell.textContent=Number.isSafeInteger(row?.active)&&row.active>=0 ? number.format(row.active)+"대" : "미측정";
        if(share){
          const rounded=Math.round(share.percent*100)/100;
          const label=!share.concentrated&&rounded>=70 ? "70% 미만" : pct(rounded);
          cell.append(document.createTextNode(" ("+label+")"));
          if(share.concentrated)cell.append(node("strong"," 편중 주의","group-load-concentrated"));
          const meter=node("meter",null,"group-load-share");
          meter.max=100;
          meter.value=share.percent;
          meter.setAttribute("aria-hidden","true"); // The adjacent text carries the same information.
          cell.append(meter);
        }
        tr.insertCell().textContent=format(row,"standby");
      });
    }
    wrap.append(t);details.append(wrap);box.append(details);
    return box;
  }
  function controllers(data, onSelect, navigate, loadOptions=null) {
    const box = panel("WLC 구성 현황"), grid = node("div",null,"controller-grid");
    box.classList.add("wlc-cluster-panel");
    const topo = data.topology || {}, index = topologyIndex(data);
    if (!index.rows.size) {
      box.append(node("p","이 범위에서 관측한 WLC가 없습니다. 환경 설정에서 장비 등록을 확인하세요."));
      if (desktop) box.append(button("장비 등록 열기",()=>navigate("settings"),"register-wlc"));
      return box;
    }
    const allNodes = Array.from(index.rows.values());
    const mmNodes = allNodes.filter(r => r.device_role === "mm");
    const wlcOnlyCount = allNodes.filter(r => r.device_role !== "mm").length;
    const total = measure(mmNodes.length ? wlcOnlyCount : (data.controller_count ?? index.rows.size));
    const scope = topo.filter_active ? " · 집계 범위 " + measure(topo.matching_controllers?.length) + "대" : "";
    const mmSummaryNote = mmNodes.length ? " · MM " + measure(mmNodes.length) + "대 별도 표시" : "";
    box.append(node("p","등록 WLC " + total + "대 고정 표시" + mmSummaryNote + scope +
      " · 실선은 논리 멤버십, 점선은 보류 또는 HA 설정입니다. 물리 연결과 장비 장애는 판정하지 않습니다.","obs-note"));
    if (data.controllers_truncated) box.append(node("p","조회 상한으로 전체 " + total + "대 중 " + index.rows.size + "대를 표시합니다.","warn"));
    if (Array.from(index.rows.values()).some(r => r.display_group_error))
      box.append(node("p","설정 검토 · 서비스 그룹 파일을 읽을 수 없어 관측 정보만 표시합니다.","warn"));
    if (topo.unknown_member_observations > 0) box.append(node("p","미등록 Peer 관측 " + measure(topo.unknown_member_observations) + "건 · 자동 등록 안 함","warn"));
    if (Array.from(index.rows.values()).some(r=>r.group_name_error))
      box.append(node("p","지점·건물 표시 설정을 읽지 못했습니다. 기존 WLC 구성을 표시합니다.","warn"));
    if (Array.isArray(data.management_area_summaries) && data.management_area_summaries.length) {
      const details = node("details", null, "wlc-management-areas");
      details.append(node("summary", "MM 관리 영역별 현황"));
      details.append(node("p", "마지막 확인 소속 기준입니다. 지점·건물이나 LC 클러스터와는 별개입니다.", "obs-note"));
      for (const area of data.management_area_summaries) {
        const ap = area.ap == null ? "미측정" : measure(area.ap) + "대";
        const clients = area.clients == null ? "미측정" : measure(area.clients) + "대";
        details.append(node("p", area.name + " · WLC " + measure(area.wlc) + "대 · AP " + ap + " · 단말 " + clients));
      }
      box.append(details);
    }
    const sites = new Map(), collapsed = loadOptions?.collapsedGroups;
    const integrated = desktop && loadOptions?.managementOverview && collapsed;
    const areaData = integrated && Array.isArray(data.management_area_groups) ? data.management_area_groups : [];
    const areas = new Map(), mmArea = new Map(), wlcArea = new Map(), currentMmRoles = new Map();
    const roleNow=Date.now()/1000, roleHistory=loadOptions?.mmRoleHistory;
    function roleChanged(area, proofs) {
      if(!roleHistory||topo.filter_active||area.state!=="confirmed")return false;
      const pair=proofs.filter(p=>currentMmRoles.has(p.id)).map(p=>[p.id,p.role,p.observed_at])
        .sort((a,b)=>a[0].localeCompare(b[0]));
      if(pair.length!==2||pair[0][1]===pair[1][1])return false;
      const previous=roleHistory.get(area.id);
      const same=previous?.pair.every((p,i)=>p[0]===pair[i][0]);
      const newer=same&&pair.every((p,i)=>p[2]>previous.pair[i][2]);
      if(same&&!newer)return previous.changed&&pair.every((p,i)=>p[1]===previous.pair[i][1]);
      const changed=Boolean(newer&&pair.every((p,i)=>p[1]!==previous.pair[i][1]));
      if(roleHistory.size>=100&&!roleHistory.has(area.id))roleHistory.clear();
      roleHistory.set(area.id,{pair,changed});
      return changed;
    }
    for (const area of areaData) {
      if (!area || typeof area.id !== "string" || areas.has(area.id) ||
          !Array.isArray(area.manager_ids) || !Array.isArray(area.wlc_ids)) continue;
      const eligible=area.wlc_ids.filter(id=>index.rows.has(id) && index.rows.get(id).device_role!=="mm" && !wlcArea.has(id));
      if (!eligible.length) continue;
      areas.set(area.id,{area,body:null,managers:0,groups:0,members:0});
      for (const id of eligible) wlcArea.set(id,area.id);
      for (const id of area.manager_ids)
        if(index.rows.get(id)?.device_role==="mm" && !mmArea.has(id))mmArea.set(id,area.id);
    }
    if(data.available&&!data.paused)for(const {area} of areas.values()){
      for(const p of area.manager_proofs||[]){
        if(mmArea.get(p.id)===area.id&&p.current&&Number.isFinite(p.role_valid_until)&&roleNow<p.role_valid_until
          &&(p.role==="conductor"||p.role==="standby"))currentMmRoles.set(p.id,p.role);
      }
    }
    const wlcRows = new Map([...index.rows].filter(([,row]) => row.device_role !== "mm"));
    const wlcIndex = {rows:wlcRows,edges:index.edges.filter(edge => wlcRows.has(edge.from) && wlcRows.has(edge.to))};
    const wlcGroups = controllerGroups(data,wlcIndex);
    const clusterLabel = new Map();
    if (areas.size) for (const group of wlcGroups)
      if (group.type==="cluster") for(const row of group.rows)clusterLabel.set(row.id,group.name);
    function foldControl(key,panel,containerClass,label,focusKey,controlClass="") {
      function reflect(control,body) {
        const closed=collapsed.has(key), verb=closed?"펼치기":"접기";
        body.hidden=closed;
        control.textContent=verb;
        control.setAttribute("aria-label",label+" "+verb);
        control.setAttribute("aria-expanded",String(!closed));
      }
      const control=button("",event=>{
        // Refresh transfers handlers from a detached render sample to the live
        // control. Resolve the paired body from that live control on activation.
        const live=event.currentTarget;
        const group=live.closest(containerClass);
        const panelId=live.getAttribute("aria-controls");
        const body=group&&[...group.children].find(item=>item.id===panelId);
        if(!body)return;
        if(collapsed.has(key))collapsed.delete(key);else collapsed.add(key);
        reflect(live,body);
      },focusKey);
      control.className=controlClass;
      control.setAttribute("aria-controls",panel.id);
      reflect(control,panel);
      return control;
    }
    function areaBody(id) {
      const item=areas.get(id);
      if(!item)return grid;
      if(item.body)return item.body;
      const section=node("section",null,"wlc-management-area"), heading=node("div",null,"wlc-management-heading");
      const body=node("div",null,"wlc-management-body"), title="관리 영역 "+(Array.from(areas.keys()).indexOf(id)+1);
      body.id="wlc-management-body-"+id;
      const state={confirmed:"소속 확인",conflict:"목록 충돌 · 마지막 확인 유지"}[item.area.state]||"마지막 확인";
      const stamp=item.area.confirmed_at;
      item.summary=node("p",null,"wlc-management-summary");
      heading.append(node("h4",title),node("span",state+(Number.isFinite(stamp)?" · "+time(stamp):""),"wlc-management-state"));
      const key=JSON.stringify(["management-area",id]);
      const toggle=foldControl(key,body,".wlc-management-area",title,
        "wlc-management-collapse-"+id,"wlc-management-toggle");
      heading.append(toggle);
      const proofs=Array.isArray(item.area.manager_proofs)?item.area.manager_proofs.filter(p=>mmArea.get(p.id)===id):[];
      if(roleChanged(item.area,proofs))heading.insertBefore(node("span","역할 전환","wlc-management-role-change"),toggle);
      if(proofs.length>=2){
        const ha=node("span","이중화(HA) 미확인","wlc-management-ha-unverified");
        ha.title="장비별 역할과 승인 목록은 표시하되, 서로의 이중화 상대인지는 확인하지 못했습니다.";
        heading.insertBefore(ha,toggle);
      }
      if (proofs.length) {
        const evidence=node("details",null,"wlc-management-evidence"), summary=node("summary","show switches 소속 대조");
        const disclosure=JSON.stringify(["management-evidence",id]);
        evidence.open=collapsed.has(disclosure);
        evidence.addEventListener("toggle",()=>{if(evidence.open)collapsed.add(disclosure);else collapsed.delete(disclosure);});
        summary.dataset.focusKey="management-evidence-"+id;
        evidence.append(summary,node("p","승인 목록을 비교합니다. 목록 누락과 조회 실패는 다릅니다. 새 명령을 실행하지 않습니다.","obs-note"));
        const label=slot=>index.rows.get(slot)?.hostname||slot;
        const table=node("table"),head=table.createTHead().insertRow();
        for(const title of ["등록 WLC","LC 클러스터",...proofs.map(p=>label(p.id))]){
          const cell=node("th",title);cell.scope="col";head.append(cell);
        }
        const rows=table.createTBody();
        for(const slot of item.area.wlc_ids.filter(slot=>wlcArea.get(slot)===id)){
          const line=rows.insertRow(),name=node("th",label(slot));
          name.scope="row";line.append(name,node("td",clusterLabel.get(slot)||"미확인"));
          for(const proof of proofs){
            const state=proof.wlc_states?.[slot];
            const text={up:"목록에 있음 · Up",down:"목록에 있음 · Down",listed:"목록에 있음 · 상태 미확인",
                        omitted:"승인 범위의 완전한 목록에 없음"}[state]||"현재 자료 없음";
            const cell=node("td",text);
            if(Number.isFinite(proof.observed_at))cell.append(node("small"," · 관측 "+time(proof.observed_at)));
            if(Number.isFinite(proof.confirmed_at)&&proof.confirmed_at!==proof.observed_at)
              cell.append(node("small"," · 마지막 확정 "+time(proof.confirmed_at)));
            line.append(cell);
          }
        }
        const scroll=node("div",null,"table-wrap");
        scroll.append(table);evidence.append(scroll);body.append(evidence);
      }
      const clusters=node("div",null,"controller-grid wlc-management-clusters");
      body.append(clusters);section.append(heading,item.summary,body);
      item.body=body;item.clusters=clusters;grid.append(section);
      return body;
    }
    const siteTotals = new Map((data.wlc_site_summaries || []).map(t=>[t.name,t]));
    function siteGrid(label, areaId, destination) {
      const siteKey=JSON.stringify([areaId,label]);
      if(sites.has(siteKey))return sites.get(siteKey);
      const site = node("section",null,"wlc-site"), title = node("h4",label);
      const summary = node("p",null,"wlc-site-totals");
      const inner = node("div",null,"controller-grid wlc-site-grid");
      inner.id = "wlc-site-body-"+sites.size;
      const key = JSON.stringify(["site",areaId,label]);
      const control = foldControl(key,inner,".wlc-site",label+" 지점·건물","wlc-site-"+siteKey);
      const heading = node("div",null,"wlc-site-heading");
      heading.append(title,control);
      site.append(heading,summary,inner);
      destination.append(site);
      const entry = {label,inner,summary,slots:[]};
      sites.set(siteKey,entry);
      return entry;
    }
    function roleBadgeTone(roleText, isMm) {
      if (isMm) return "mm";
      const r = String(roleText || "").toLowerCase();
      if (r === "leader") return "leader";
      if (r === "standalone") return "standalone";
      if (r.includes("member") || r.includes("standby")) return "muted";
      return "muted";
    }
    function classifyCommandItem(src) {
      // Counts, card and modal use the same server projection. Do not infer
      // failures from a missing observation or a prior execution's result.
      const state = src.display_state || "unknown";
      const label = {ok:"정상", scheduled:"수집 예정", delayed:"수집 지연", held:"수집 보류",
        failed:"수집 실패", disabled:"비활성화", unknown:"예정 미확인", clock:"시각 확인 필요"}[state];
      const causes = {cpu_protection:"CPU 보호", budget_deferred:"시간 예산 소진", withheld:"수집 정책에 따른 보류",
        disabled:"설정에서 수집을 끔", parse_error:"출력 안 됨 · 응답 해석 실패",
        partial:"일부 응답만 수신 · 누락 "+(src.omitted_rows == null ? "범위 미확인" : src.omitted_rows+"행"),
        permission_denied:"권한 부족", unsupported:"명령 미지원", transport_error:"CLI 통신 실패", timeout:"시간 초과",
        configuration_unavailable:"설정 확인 불가", target_unverified:"대상 확인 필요"};
      const parts = [];
      if (src.blocked_by_transport) parts.push("입력 안 됨 · 앞선 명령의 통신 실패");
      else if (Object.hasOwn(causes, src.status)) parts.push(causes[src.status]);
      else if (state === "ok") parts.push(src.rows == null ? "조회 성공" : src.rows+"건 확인");
      else if (state === "delayed") parts.push("유효한 갱신 없이 기한 경과");
      else if (!src.attempted_in_run) parts.push("이번 실행에서 아직 시도하지 않음");
      if (src.reason_code) parts.push(src.reason_code);
      if (src.stale) parts.push("오래됨");
      if (src.clock_unverified) parts.push("시각 확인 필요");
      if (src.last_success_at != null && !src.success_in_run) parts.push("이전 실행의 성공 기록");
      if (Number.isFinite(src.scheduled_at) && src.scheduled_at !== src.next_due_at && state !== "disabled")
        parts.push("기준 기한 "+time(src.scheduled_at));
      const bucket = ({ok:"ok", failed:"output_missing", delayed:"input_missing", held:"input_missing", clock:"input_missing"})[state] || "neutral";
      return {bucket, label, detail:parts.join(" · ")};
    }
    function matchingSource(row, src) {
      // A newer snapshot of the same command cannot serve as evidence for this row.
      if (!desktop || src.status === "permission_denied" || !src.run_id ||
          !src.capture?.snapshot_id || !window.localCapture?.openDiagnosticCapture) return null;
      const snap = window.awqmDiagnosticsHelpers?.getSnapshot?.();
      if (!snap || snap.handoff_pending) return null;
      const slot = snap.slots.find(s => s.id === row.id);
      if (!slot || slot.hostname_status === "key_changed") return null;
      const current = slot.sources?.find(s => s.command === src.command && s.run_id === src.run_id);
      const cap = current?.capture;
      if (current?.status === "permission_denied") return null;
      return cap?.availability === "available" && cap.relation === "same_attempt" &&
        src.capture.availability === "available" && src.capture.relation === "same_attempt" &&
        src.capture.run_id === src.run_id &&
        cap.run_id === src.run_id && cap.snapshot_id === src.capture.snapshot_id ? {slot, current} : null;
    }
    function captureUnavailable(src) {
      if (!desktop) return "로컬에서만 열람";
      const capture = src.capture;
      if (src.status === "permission_denied") return "조회 권한 없음";
      if (capture?.availability === "revoked") return "원문 열람 불가 · 세션 또는 설정 변경";
      if (capture?.availability === "collecting") return "수집 중 · 원문 대기";
      if (capture?.availability === "evicted") return "원문 만료 · 보관 한도";
      if (capture?.availability === "capacity_limited") return "원문 미보관 · 용량 한도";
      if (capture?.availability === "unattributable") return "해당 명령의 원문인지 미확인";
      if (capture?.relation === "previous_attempt") return "다른 회차 · 열람 불가";
      if (capture?.availability === "available") return "해당 회차 원문 만료 또는 접근 불가";
      return "원문 미보관";
    }
    function openCommandDiagModal(row, opener) {
      let dlg = document.getElementById("awqm-cmd-diag-modal");
      if (!dlg) {
        dlg = document.createElement("dialog");
        dlg.id = "awqm-cmd-diag-modal";
        dlg.className = "cmd-diag-modal";
        document.body.append(dlg);
      }
      // This dialog alone can light-dismiss. Neither native confirmation
      // dialogs nor the raw evidence viewer inherit its gesture handling.
      dlg.setAttribute("closedby", "closerequest");
      let down = null, released = false, composingEscape = false;
      const onBackdrop = e => {
        if (e.target !== dlg) return false;
        const r = dlg.getBoundingClientRect();
        return e.clientX < r.left || e.clientX >= r.right ||
               e.clientY < r.top || e.clientY >= r.bottom;
      };
      const moved = e => Math.hypot(e.clientX - down.x, e.clientY - down.y) > 8;
      dlg.onpointerdown = e => {
        released = false;
        down = e.isPrimary && e.button === 0 && onBackdrop(e)
          ? {id:e.pointerId, x:e.clientX, y:e.clientY} : null;
      };
      dlg.onpointermove = e => {
        if (down && down.id === e.pointerId && moved(e)) down = null;
      };
      dlg.onpointercancel = () => { down = null; released = false; };
      dlg.onpointerup = e => {
        released = Boolean(down && down.id === e.pointerId && onBackdrop(e) && !moved(e));
        down = null;
      };
      dlg.onclick = e => {
        if (released && e.detail > 0 && onBackdrop(e) && dlg.open) closeFocused();
        released = false;
      };
      dlg.onkeydown = e => {
        if (e.key === "Escape" && (e.isComposing || e.keyCode === 229)) {
          composingEscape = true;
          // Do not cancel the keyboard event itself: the IME may need Esc.
          setTimeout(() => { composingEscape = false; }, 0);
        }
      };
      const closeFocused = () => {
        if (!dlg.open) return;
        dlg.close();
        if (document.querySelector("dialog[open]")) return;
        const target = opener?.isConnected ? opener :
          Array.from(document.querySelectorAll('.cmd-status-bar[data-focus-key]'))
            .find(el => el.dataset.focusKey === opener?.dataset.focusKey && el.getClientRects().length);
        target?.focus({preventScroll:true});
      };
      dlg.oncancel = e => {
        e.preventDefault();
        if (!composingEscape) closeFocused();
      };
      const host = row.hostname && (!row.hostname_status || row.hostname_status === "confirmed") ? row.hostname : row.id;
      const isMm = row.device_role === "mm";
      const items = row.sources || [];
      const head = node("div", null, "cmd-diag-head");
      const title = node("h3", host + (isMm ? " (MM)" : "") + " · 명령 수집 진단");
      title.id = "awqm-cmd-diag-title";
      dlg.setAttribute("aria-labelledby", title.id);
      head.append(title);
      const closeBtn = button("닫기", closeFocused);
      head.append(closeBtn);
      const sub = node("p", "표시된 수집 시점의 명령별 결과입니다. 원문은 해당 회차의 자료가 남아 있을 때만 열 수 있습니다.", "obs-note");
      const body = node("div", null, "cmd-diag-body");
      if (!items.length) {
        body.append(node("p", "아직 수집된 명령 이력이 없습니다. 점검을 시작하면 명령별 상태가 표시됩니다.", "obs-note"));
      } else {
        const tbl = document.createElement("table");
        // Explicit table roles also preserve navigation when narrow rows use CSS Grid.
        tbl.setAttribute("role", "table");
        const thead = document.createElement("thead"), hr = document.createElement("tr");
        thead.setAttribute("role", "rowgroup");
        hr.setAttribute("role", "row");
        const fields = ["항목", "명령", "분류", "상세 사유", "최근 시도", "마지막 성공", "다음 예정", "원문"];
        for (const label of fields) {
          const th = node("th", label);
          th.scope = "col";
          th.setAttribute("role", "columnheader");
          hr.append(th);
        }
        thead.append(hr);
        const tbody = document.createElement("tbody");
        tbody.setAttribute("role", "rowgroup");
        for (const src of items) {
          const cls = classifyCommandItem(src);
          const tr = document.createElement("tr");
          tr.dataset.command = src.command;
          const badge = node("span", cls.label, "cmd-diag-pill");
          badge.dataset.bucket = cls.bucket;
          const tdCls = document.createElement("td");
          tdCls.append(badge);
          const tdRaw = document.createElement("td");
          if (matchingSource(row, src)) {
            const rawBtn = button("원문 보기", () => {
              const match = matchingSource(row, src);
              if (!match) {
                rawBtn.disabled = true;
                state.textContent = "해당 회차 원문 만료 또는 접근 불가";
                return;
              }
              dlg.close();
              window.localCapture.openDiagnosticCapture(match.slot.id, src.command, src);
            });
            rawBtn.className = "cmd-diag-raw";
            const state = node("span", "", "obs-note");
            state.setAttribute("role", "status");
            tdRaw.append(rawBtn, state);
          } else {
            tdRaw.append(node("span", captureUnavailable(src), "obs-note"));
          }
          tr.append(
            node("td", src.label || src.command || "—"),
            node("td", src.command || "—"),
            tdCls,
            node("td", cls.detail),
            node("td", Number.isFinite(src.last_attempt_at) ? time(src.last_attempt_at) : "—"),
            node("td", Number.isFinite(src.last_success_at) ? time(src.last_success_at) : "—"),
            node("td", Number.isFinite(src.next_due_at) ? time(src.next_due_at) : "—"),
            tdRaw
          );
          tr.setAttribute("role", "row");
          Array.from(tr.cells).forEach((cell, index) => {
            cell.setAttribute("role", "cell");
            const label = node("span", fields[index], "cmd-diag-cell-caption");
            label.setAttribute("aria-hidden", "true");
            cell.prepend(label);
          });
          tbody.append(tr);
        }
        tbl.append(thead, tbody);
        body.append(tbl);
        if(isMm)for(const src of items){
          const detail=row.mm_details?.[src.command];
          if(!detail?.rows?.length || !Number.isFinite(detail.observed_at))continue;
          const vrrp=src.command==="show vrrp";
          const historical=src.display_state!=="ok"&&src.status!=="partial";
          body.append(node("h4",(vrrp?"VRRP":"관리 WLC")+(historical?" · 이전 관측":"")+" · "+time(detail.observed_at)));
          const list=node("ul",null,"mm-status-list");
          for(const info of detail.rows){
            const state=info.state==="UNKNOWN"?"미확인":info.state;
            list.append(node("li",(vrrp?"VRID ":"")+info.member+" · "+state+(info.admin?" · 관리 상태 "+info.admin:"")));
          }
          body.append(list);
        }
      }
      dlg.replaceChildren(head, sub, body);
      if (typeof dlg.showModal === "function") dlg.showModal();
      else dlg.setAttribute("open", "");
    }
    function buildCommandStatusBar(row, data, stopped) {
      const counts = row.command_summary || {};
      const bar = node("span", null, "cmd-status-bar");
      bar.setAttribute("role", "button");
      bar.setAttribute("aria-haspopup", "dialog");
      bar.dataset.focusKey = "wlc-commands-"+row.id;
      bar.tabIndex = 0;
      const labels = [];
      for (const [key,label] of [["failed","실패"],["held","보류"],["delayed","지연"],["clock","시각 확인 필요"],
                                  ["scheduled","예정"],["unknown","예정 미확인"]])
        if (counts[key]) labels.push(label+" "+counts[key]);
      const protectedCpu = row.status?.startsWith("CPU 보호");
      const progress = counts.active ? (protectedCpu ? "성공 " : "정상 ")+counts.ok+"/"+counts.active : "수집 대기";
      const text = stopped ? "수집 중지" : [progress,...labels].join(" · ");
      bar.dataset.tone = stopped ? "idle" : counts.failed ? "issue" :
        protectedCpu || counts.held || counts.delayed || counts.clock ? "warn" : labels.length || !counts.active ? "idle" : "ok";
      bar.title = text+" · 명령별 수집 진단 보기";
      bar.setAttribute("aria-label", bar.title);
      const track = node("span", null, "cmd-status-track");
      const fill = node("span", null, "cmd-status-fill");
      fill.style.width = (stopped || !counts.active ? 0 : 100*counts.ok/counts.active)+"%";
      track.append(fill);
      bar.append(track, node("span", text, "cmd-status-label"));
      const openDiag = e => {
        e.preventDefault();
        e.stopPropagation();
        openCommandDiagModal(row, e.currentTarget);
      };
      bar.onclick = openDiag;
      bar.awqmRefreshAction = true;
      bar.addEventListener("keydown", e => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          e.stopPropagation();
          e.currentTarget.click();
        }
      });
      return bar;
    }
    async function renameConfirmedCluster(g) {
      if (!window.awqmDeviceApi) return;
      const currentName = g.displayGroup?.name || g.name || "";
      const next = prompt("새 클러스터 표시명을 입력하세요 (최대 48자):", currentName);
      if (next === null) return;
      const trimmed = next.trim();
      if (!trimmed || trimmed.length > 48) {
        alert("클러스터 이름은 1~48자 사이로 입력하세요.");
        return;
      }
      try {
        const cur = await window.awqmDeviceApi({action:"display_groups"});
        const memberIds = g.rows.map(r => r.id);
        const memberSet = new Set(memberIds);
        const groups = cur.groups.slice();
        const matched = groups.findIndex(item =>
          item.type === "cluster" && item.members.length === memberSet.size &&
          item.members.every(m => memberSet.has(m.controller)));
        if (g.displayGroup && (groups[matched]?.id !== g.displayGroup.id ||
            groups[matched]?.name !== g.displayGroup.name)) {
          throw Error("그룹 구성이 변경되었습니다. 화면을 새로 고친 뒤 다시 시도하세요.");
        }
        if (matched >= 0) {
          groups[matched] = {...groups[matched], name:trimmed};
        } else {
          if (groups.some(item => item.members.some(m => memberSet.has(m.controller)))) {
            throw Error("다른 표시 그룹에 등록된 장비가 있습니다. 그룹 구성을 확인하세요.");
          }
          // IDs are case-insensitive in the display settings store.
          const used = new Set(groups.map(item => item.id.toLowerCase()));
          const stem = "cl-" + g.id.replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 24);
          let id = stem;
          for (let suffix = 1; used.has(id.toLowerCase()); suffix++) id = stem + "-" + suffix;
          groups.push({id, type:"cluster", name:trimmed,
            members:memberIds.map(controller => ({controller, role:""}))});
        }
        await window.awqmDeviceApi({action:"set_display_groups", groups, revision:cur.revision});
        window.awqmRefreshOverview?.();
      } catch (err) {
        alert(err?.message || "클러스터 이름을 변경하지 못했습니다.");
      }
    }
    function renderDeviceCard(row, g, summaryText, diagnostics) {
      const isMm = row.device_role === "mm";
      const card = button("",()=>onSelect(row.id,controllerSnapshot(row,data),data),"wlc-"+row.id);
      card.className = "controller-card" + (isMm ? " is-mm-card" : "");
      card.dataset.controller = row.id;
      card.dataset.deviceRole = isMm ? "mm" : "wlc";
      card.dataset.filterMatch = String(row.matches_filter !== false);
      card.setAttribute("aria-label",row.id + " 관측 조회");
      const host = row.hostname && (!row.hostname_status || row.hostname_status === "confirmed") ? row.hostname : row.id;
      let role;
      if (isMm) {
        const mmStatus = row.mm_details?.["show switches"]?.self_status;
        const linked=mmArea.has(row.id);
        const currentRole = linked ? currentMmRoles.get(row.id) : data.available && !data.paused && row.running && !row.stale
          && Number.isFinite(mmStatus?.valid_until) && Date.now() / 1000 < mmStatus.valid_until
          ? mmStatus.role : null;
        role = (currentRole === "conductor" ? "Conductor" : currentRole === "standby" ? "Standby" : null)
          || (linked ? "역할 미확인" : "MM");
      } else if (g.type === "ha") {
        role = row.display_group?.role || "Standalone";
      } else if (g.multipleLeaders && roleOf(row) === "Leader") {
        role = "역할 상충";
      } else if (g.type === "single") {
        role = observedRole(row, "Standalone");
      } else {
        role = observedRole(row, "Standalone");
      }
      const state = cardState(row,data), mark = node("span",state.text,"observation-state");
      mark.dataset.tone = state.tone;
      // #7: dedicated full-width hostname line without ellipsis
      const hostLine = node("span", null, "wlc-host-line");
      hostLine.append(node("strong", host));
      const metaLine = node("span", null, "wlc-line");
      const roleBadge = node("span", role, "wlc-role");
      roleBadge.dataset.roleBadge = roleBadgeTone(role, isMm);
      metaLine.append(roleBadge, mark);
      if (!isMm && row.management_area) {
        const managed = node("span", "MM 관리 영역: " + row.management_area, "card-scope-badge");
        managed.title = "마지막으로 확인한 관리 소속입니다. 지점·건물이나 LC 클러스터와는 별개입니다.";
        metaLine.append(managed);
      }
      if (isMm) {
        const groupName = String(row.display_group?.name || "").trim();
        const siteName = String(row.group_name || "").trim();
        if (groupName) {
          const groupBadge = node("span", "구성 그룹: " + groupName, "card-scope-badge mm-group-badge");
          metaLine.append(groupBadge);
        }
        if (siteName && siteName !== groupName) {
          metaLine.append(node("span", "지점·건물: " + siteName, "card-scope-badge mm-site-badge"));
        }
      }
      const showMaintenance=row.planned_maintenance_seconds>0||
        (row.maintenance_status?.state&&row.maintenance_status.state!=="normal")||
        !["delayed","expired","unmeasured"].includes(row.channel_usage?.status);
      if(showMaintenance&&window.AwqmV15Panels?.maintenanceStatusBadge){
        metaLine.append(window.AwqmV15Panels.maintenanceStatusBadge(row.maintenance_status, row));
      }
      if(g.retained?.has(row.id))metaLine.append(node("span",g.retained.get(row.id),"card-scope-badge"));
      if (!isMm && (row.membership?.state === "stale" || g.retained?.has(row.id) ||
          (row.membership?.last_success_at && !row.membership.observed_at))) {
        const prior = node("span", "클러스터 상태 미확인", "card-scope-badge");
        prior.title = "최근 확인 "+time(row.membership?.last_success_at);
        metaLine.append(prior);
      }
      const resources = row.resource_collection || {};
      const staleCpu = resources.cpu_status === "stale" && Number.isFinite(row.cpu);
      const [cpuLabel,cpuHint] = wlcResourceAvailability(data.available && !data.paused || staleCpu ? row.cpu : null,resources.cpu_status);
      const [memoryLabel,memoryHint] = wlcResourceAvailability(
        data.available && !data.paused && resources.memory_status === "observed" ? row.memory : null, resources.memory_status);
      const compactMemory = {disabled:"OFF",cpu_protection:"보류",budget_deferred:"보류"};
      let memoryText = Object.hasOwn(compactMemory,resources.memory_status) ? compactMemory[resources.memory_status] : memoryLabel;
      if (resources.memory_status !== "disabled") {
        if (resources.memory_expired || resources.memory_status === "stale") memoryText = "오래됨";
        else if (["held", "delayed", "scheduled"].includes(resources.memory_display)) memoryText = "메모리 갱신 대기";
      }
      const mmUnavailable=isMm&&mmArea.has(row.id)&&(!data.available||data.paused||row.ssh_connection?.status!=="connected");
      const second = node("span",mmUnavailable?"CPU — · MEM —":
        "CPU " + cpuLabel + (staleCpu ? " · 오래됨" : "") + " · MEM " + memoryText,"wlc-values");
      const resourceHints = [];
      if (staleCpu && Number.isFinite(resources.cpu_observed_at))
        resourceHints.push("CPU 마지막 측정 "+time(resources.cpu_observed_at));
      else if (cpuHint && resources.cpu_status !== "unavailable") resourceHints.push("CPU: "+cpuHint);
      if (memoryHint && !["unavailable",undefined].includes(resources.memory_status))
        resourceHints.push(resources.memory_status === "disabled" ? "메모리: 수집 OFF" : "메모리: "+memoryHint);
      if (resources.memory_status !== "disabled" && resources.memory_observed_at != null)
        resourceHints.push("메모리 마지막 측정 "+time(resources.memory_observed_at));
      if (!mmUnavailable&&resourceHints.length) second.title = resourceHints.join(" · ");
      if (topo.filter_active) second.append(node("span",row.matches_filter === false ? "범위 외" : "선택 범위","card-scope-badge"));
      card.title = [host,role,state.text,second.textContent,...resourceHints,summaryText].filter(Boolean).join(" · ");
      const stopped = row.command_summary?.stopped || data.paused || row.ssh_connection?.status === "paused" || row.status === "중지됨";
      const timeline = !isMm && data.available === true && !stopped ? collectionTimeline(row.collection_timeline) : null;
      card.setAttribute("aria-description",timeline ? card.title + " · " + timeline.title : card.title);
      // #11 & #12: remove CPU CLI XX ms, 실행 성공률, 예정 이행률, duplicate bars -> keep countdown + hint + #10 unified bar
      const compact=wlcCardSummary(row,data), line=node("span",null,"wlc-card-summary");
      const countdown=node("span",wlcCountdownText(compact.due));
      if(compact.due!=null)countdown.dataset.wlcDue=String(compact.due);
      line.append(countdown);
      const usage=!isMm&&channelUsage(row,data,loadOptions?.noc);
      if(compact.hint&&!(usage&&row.radio_observation_status==="delayed"&&row.ssh_connection?.status==="connected"))
        line.append(node("span",compact.hint,"wlc-card-hint"));
      if(usage)line.append(channelLine(row,usage));
      else if(!isMm && compact.priorRadioAt!=null){
        const prior=node("span","직전 정상 Radio 수집 "+time(compact.priorRadioAt)+" (이전 관측)","wlc-card-hint");
        prior.dataset.wlcPriorUntil=String(compact.priorRadioUntil);
        line.append(prior);
      }
      const statusBar = buildCommandStatusBar(row, data, stopped);
      card.append(hostLine, metaLine, second, line, statusBar);
      if (timeline) card.append(timeline);
      const radio=row.radio_observation_status;
      const needsCheck=["auth_blocked","disconnected","reconnecting"].includes(row.ssh_connection?.status) ||
        (!isMm && ["delayed","failed","protection_withheld","permission_denied","unidentified","storage_failed","publication_delayed"].includes(radio));
      if(needsCheck&&loadOptions?.diagnostics&&diagnostics){
        diagnostics.append(button(host+(row.ssh_connection?.status==="reconnecting"?" · 재연결 상태 보기":" · 수집 확인 필요"),()=>loadOptions.diagnostics(row.id),"wlc-diag-"+row.id));
      }
      return card;
    }
    const managersByArea=new Map();
    for(const row of mmNodes){
      const areaId=mmArea.get(row.id)||null;
      if(!managersByArea.has(areaId))managersByArea.set(areaId,[]);
      managersByArea.get(areaId).push(row);
    }
    for(const [areaId,managers] of managersByArea){
      const target=areaBody(areaId);
      if(areaId)areas.get(areaId).managers=managers.length;
      const mmSec = node("div", null, "wlc-group mm-section");
      mmSec.dataset.type = "mm";
      mmSec.dataset.size = managers.length;
      const mmHeading = node("h4");
      mmHeading.append(node("span", "MM (상위 관리)"), node("small", managers.length + "대"));
      const mmSummary = node("p", "Mobility Master 상위 관리 장비 · 연결·호스트네임·CPU/메모리만 점검하며 WLC/AP/단말 집계에서 제외됩니다.", "wlc-summary");
      const mmNodesWrap = node("div", null, "wlc-nodes");
      const mmDiag = node("div", null, "panel-tools collection-links");
      const mmGroupStub = {type:"mm", retained:null};
      for (const row of managers) {
        mmNodesWrap.append(renderDeviceCard(row, mmGroupStub, mmSummary.textContent, mmDiag));
      }
      const mmBody = node("div", null, "wlc-group-body");
      mmBody.append(mmNodesWrap);
      if (mmDiag.children.length) mmBody.append(mmDiag);
      mmSec.append(mmHeading, mmSummary, mmBody);
      if(!areaId&&integrated&&!topo.filter_active)
        mmBody.prepend(node("p","관리 영역 확인 대기 · 명령 수집 진단에서 show switches를 확인하세요.","obs-note"));
      if(areaId)target.prepend(mmSec);else target.append(mmSec);
    }
    for(const g of wlcGroups){
      const mapped=new Set(g.rows.map(row=>wlcArea.get(row.id)||null));
      const areaId=mapped.size===1?mapped.values().next().value:null;
      areaBody(areaId);
      const parent=areaId?areas.get(areaId).clusters:grid;
      if(areaId){
        const item=areas.get(areaId);
        item.members+=g.rows.length;
        if(g.type==="cluster")item.groups++;
      }
      const group = node("div",null,"wlc-group"), nodes = node("div",null,"wlc-nodes");
      group.dataset.type = g.type;
      group.dataset.review = String(g.review);
      group.dataset.size = g.rows.length;
      const heading = node("h4"), name = node("span",g.name), summary = node("p",groupSummary(g),"wlc-summary");
      name.title = g.name;
      summary.title = summary.textContent;
      heading.append(name,node("small",g.rows.length + "대" + (g.type === "ha" ? " HA" : "")));
      // #4: Inline rename button on confirmed cluster cards only
      if (g.type === "cluster" && g.confirmed > 0 && !g.retained?.size && window.awqmDeviceApi) {
        const renameBtn = button("이름 변경", () => renameConfirmedCluster(g), "cluster-rename-" + g.id);
        renameBtn.className = "cluster-rename-btn";
        heading.append(renameBtn);
      }
      group.append(heading,summary);
      const body = node("div",null,"wlc-group-body");
      body.append(nodes);
      group.append(body);
      if (collapsed && (g.displayGroup||areaId&&g.type==="cluster")) {
        // This is only a display control; each topology group and its exact registered members stay intact.
        const key = JSON.stringify([g.displayGroup?.type||"management-cluster",g.displayGroup?.id||g.id,...g.rows.map(r=>r.id).sort()]);
        body.id = "wlc-group-body-"+g.id;
        const toggle = foldControl(key,body,".wlc-group",g.name+" 카드",
          "wlc-collapse-"+g.id,"wlc-group-toggle");
        heading.append(toggle);
      }
      if(mapped.size>1)group.insertBefore(node("p","관리 영역 확인 필요 · 기존 구성 유지","obs-note"),body);
      const diagnostics=node("div",null,"panel-tools collection-links");
      if(loadOptions&&g.rows.length){
        const slots=g.rows.map(r=>r.id);
        body.append(renderGroupLoad(data,slots,loadOptions.noc,loadOptions.expanded,JSON.stringify(slots.slice().sort())));
      }
      for (const row of g.rows) {
        nodes.append(renderDeviceCard(row, g, summary.textContent, diagnostics));
      }
      if(diagnostics.children.length)body.append(diagnostics);
      // A configured site wraps complete topology units, never merges or splits them.
      const labels = new Set(g.rows.map(row=>row.group_name || ""));
      const [label] = labels;
      if (collapsed && labels.size===1 && label) {
        const site=siteGrid(label,areaId,parent);
        site.inner.append(group);
        site.slots.push(...g.rows.map(row=>row.id));
      }
      else {
        if (labels.size>1) group.insertBefore(node("p","지점·건물 혼합 · 기존 구성 유지","obs-note"),body);
        parent.append(group);
      }
    }
    for(const info of areas.values()){
      if(!info.summary)continue;
      info.summary.textContent="MM "+info.managers+"대 · WLC "+info.members+"대 · LC "+info.groups+"개";
      // A shared roster proves management membership, not a peer link or HA.
      // Draw a neutral connector only over the complete directly placed LC units.
      const direct=[...info.clusters.children];
      if(info.managers&&direct.length===info.groups&&
          (direct.length===1||direct.length===2)&&direct.every(g=>g.dataset.type==="cluster")){
        const bridge=node("div",null,"wlc-management-bridge");
        bridge.setAttribute("aria-hidden","true");
        bridge.dataset.branches=direct.length===2?"two":"one";
        if(info.area.state!=="confirmed")bridge.classList.add("is-retained");
        for(const group of direct)group.dataset.managedClusterTone=group===direct[0]?"first":"second";
        info.body.insertBefore(bridge,info.clusters);
      }
    }
    for (const {label,summary,slots} of sites.values()) {
      const counted = siteTotals.get(label);
      const exact = Array.isArray(counted?.slots) && counted.slots.length===slots.length &&
        slots.slice().sort().every((id,i)=>counted.slots[i]===id);
      const values = exact ? counted : {};
      const totalLabel = (n,unit)=>Number.isSafeInteger(n) && n>=0 ? measure(n,unit) : "미확인";
      summary.textContent = [
        "WLC "+measure(slots.length,"대"), "AP "+totalLabel(values.ap,"대"),
        "단말 "+totalLabel(values.clients,"대"), "이상 Radio "+totalLabel(values.warnings,"건")
      ].join(" · ");
      summary.title = "등록 WLC와 현재 확인된 집계 · 일부 장비 또는 미확인 자료는 전체 합계로 표시하지 않습니다.";
    }
    box.append(grid);
    return box;
  }
  function pct(value) {
    return typeof value === "number" && Number.isFinite(value) ? number.format(value) + "%" : "미확인";
  }
  function countOrUnknown(value) {
    return typeof value === "number" && Number.isFinite(value) ? number.format(value) : "미확인";
  }
  function spreadText(spread, label) {
    if (!spread || !Number.isFinite(spread.spread)) return label + " 최대·최소 편차: 미확인";
    const hi = (spread.max_controllers || []).join(", ");
    const lo = (spread.min_controllers || []).join(", ");
    return label + " 편차 " + number.format(spread.spread) + " (최대 " + number.format(spread.max) +
      (hi ? " · " + hi : "") + " / 최소 " + number.format(spread.min) + (lo ? " · " + lo : "") + ")";
  }
  function loadTable(rows, {isFallback = false} = {}) {
    const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
    const cols = isFallback
      ? ["WLC", "Active 소유 AP", "비율", "Standby", "관측 시각 KST"]
      : ["WLC", "Active", "Active 비율", "Standby", "Standby 비율"];
    for (const h of cols) {
      const th = node("th", h); th.scope = "col"; head.append(th);
    }
    const body = t.createTBody();
    for (const row of rows || []) {
      const tr = body.insertRow();
      tr.insertCell().textContent = row.controller || "미확인";
      tr.insertCell().textContent = countOrUnknown(row.active);
      tr.insertCell().textContent = pct(row.active_share_percent);
      if (isFallback) {
        tr.insertCell().textContent = "미확인 (미추정)";
        tr.insertCell().textContent = time(row.observed_at);
      } else {
        tr.insertCell().textContent = countOrUnknown(row.standby);
        tr.insertCell().textContent = pct(row.standby_share_percent);
      }
    }
    wrap.append(t);
    window.AwqmDiagnosticDom?.configureTable?.(t,isFallback ? "overview-fallback" : "overview-load");
    return wrap;
  }
  function loadBlockMeta(entry, unitLabel) {
    const scopeLabels = {
      complete: "단일 클러스터 전체",
      partial_cluster_registration: "부분 등록 (미등록 Peer 포함)",
      multi_cluster: "다중 클러스터 분리",
      filtered_unsupported: "필터 범위 미지원",
      unknown: "범위 미확인",
    };
    const parts = [];
    if (entry.registration_scope) parts.push("범위: " + (scopeLabels[entry.registration_scope] || entry.registration_scope));
    if (entry.filter_scope === "single_controller" && entry.filter_controller) {
      parts.push("필터: " + entry.filter_controller + " (전체 클러스터 기준 비율)");
    }
    if (entry.source) parts.push("출처 WLC: " + entry.source);
    if (Number.isFinite(entry.observed_at)) parts.push("부하 관측: " + time(entry.observed_at));
    if (Number.isFinite(entry.membership_at)) parts.push("멤버십 정합: " + time(entry.membership_at));
    const totals = [];
    if (entry.registration_scope === "partial_cluster_registration") {
      totals.push("등록 WLC 소계 Active " + countOrUnknown(entry.registered_active_subtotal) + " / Standby " + countOrUnknown(entry.registered_standby_subtotal));
      totals.push("클러스터 표 전체 Total Active " + countOrUnknown(entry.cluster_total_active) + " / Standby " + countOrUnknown(entry.cluster_total_standby) +
        " (미등록 Peer " + number.format(entry.unregistered_member_count || 0) + "대 포함)");
    } else if (entry.filter_scope === "single_controller") {
      totals.push("선택 WLC Active " + countOrUnknown(entry.registered_active_subtotal) + " / Standby " + countOrUnknown(entry.registered_standby_subtotal));
      totals.push("클러스터 기준 합계 Active " + countOrUnknown(entry.cluster_total_active) + " / Standby " + countOrUnknown(entry.cluster_total_standby));
    } else if (entry.active_total != null || entry.standby_total != null) {
      totals.push("공식 Cluster Total (" + unitLabel + "): Active " + countOrUnknown(entry.active_total) + " / Standby " + countOrUnknown(entry.standby_total));
    }
    return {metaLine: parts.join(" · "), totalLine: totals.join(" | ")};
  }
  function loadDiagnosticsDetails(diags, unitLabel) {
    if (!Array.isArray(diags) || !diags.length) return null;
    const details = node("details", null, "load-diag-details");
    details.append(node("summary", unitLabel + " 클러스터 수집 진단 및 재시도 계획 (" + diags.length + "대)"));
    const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
    const cols = desktop ? ["WLC", "역할", "상태", "사유", "마지막 성공", "다음 예정", "원문"] : ["WLC", "역할", "상태", "사유", "마지막 성공", "다음 예정"];
    for (const h of cols) {
      const th = node("th", h); th.scope = "col"; head.append(th);
    }
    const body = t.createTBody();
    for (const d of diags) {
      const tr = body.insertRow();
      tr.insertCell().textContent = d.controller || "미확인";
      tr.insertCell().textContent = d.representative ? "대표" : "일반";
      tr.insertCell().append(stateMark(d.status === "success" ? "observed" : (d.status || "not_run")));
      tr.insertCell().textContent = radioReasonLabel(d.reason);
      tr.insertCell().textContent = time(d.last_success_at);
      tr.insertCell().textContent = time(d.next_due_at);
      if (desktop) {
        const cell = tr.insertCell();
        const cap = d.capture;
        if (cap && cap.availability === "available" && cap.snapshot_id && cap.run_id && Number.isSafeInteger(cap.captured_at)) {
          const btn = button("원문 보기", () => {
            window.localCapture?.openRecentCapture({
              owner: d.controller,
              command: d.command,
              label: unitLabel + " 클러스터 부하",
              snapshot_id: cap.snapshot_id,
              run_id: cap.run_id,
              captured_at: cap.captured_at,
            });
          });
          btn.className = "load-raw-open";
          cell.append(btn);
        } else {
          cell.textContent = cap?.availability === "revoked" ? "폐기됨" : cap?.availability === "evicted" ? "보관 한도" : "미보관";
        }
      }
    }
    wrap.append(t);
    window.AwqmDiagnosticDom?.configureTable?.(t,"overview-diagnostics");
    details.append(wrap);
    return details;
  }
  function loads(data) {
    const box = panel("WLC별 부하 분포");
    box.classList.add("load-panel");
    const states = {
      unknown: "미확인",
      paused: "수집 일시 중지",
      time_unaligned: "시각 불일치 (>30초)",
      single_source: "단일 출처 (공식)",
      crosschecked: "교차 확인 (공식)",
      multi_cluster: "다중 클러스터 분리 (공식)",
      conflicting_observations: "출처 간 상충 (보류)",
      scope_unsupported: "선택 필터 미지원",
    };
    const categories = [["ap", "AP"], ["client", "단말"]];
    for (const [key, label] of categories) {
      const sec = node("div", null, "load-section");
      sec.dataset.loadKind = key;
      const load = data.load?.[key];
      const statusText = states[load?.status] || "미관측";
      sec.append(node("h4", label + " 부하 분포 · " + statusText));
      if (!load) {
        sec.append(node("p", "이 범위에 연결된 " + label + " 부하 자료가 없습니다."));
        box.append(sec);
        continue;
      }
      if (load.data_source === "cluster_load" && load.status === "multi_cluster") {
        sec.append(node("p", "다중 클러스터는 각 그룹별로 분리 표시하며 하나의 클러스터 합계로 강제 합산하지 않습니다.", "obs-note"));
        for (const g of load.groups || []) {
          const gBox = node("div", null, "load-group");
          gBox.dataset.groupId = g.group_id || "";
          gBox.append(node("h5", "클러스터 그룹 " + (g.group_id || "") + " (" + (g.controllers || []).join(", ") + ") · " + (states[g.status] || "미확인")));
          if ((g.rows || []).length) {
            const {metaLine, totalLine} = loadBlockMeta({...g, filter_scope: load.filter_scope, filter_controller: load.filter_controller}, label);
            if (totalLine) gBox.append(node("p", totalLine, "load-total"));
            gBox.append(loadTable(g.rows));
            if (g.registration_scope === "complete" && !g.is_filtered_slice) {
              gBox.append(node("p", spreadText(g.active_spread, "Active") + " · " + spreadText(g.standby_spread, "Standby"), "load-spread"));
            }
            if (metaLine) gBox.append(node("small", metaLine, "load-meta"));
          } else {
            gBox.append(node("p", "그룹 부하 미확인 · " + radioReasonLabel(g.reason), "obs-note"));
          }
          sec.append(gBox);
        }
      } else if (load.data_source === "cluster_load" && (load.rows || []).length) {
        const {metaLine, totalLine} = loadBlockMeta(load, label);
        if (totalLine) sec.append(node("p", totalLine, "load-total"));
        sec.append(loadTable(load.rows));
        if (load.registration_scope === "complete" && load.filter_scope !== "single_controller") {
          sec.append(node("p", spreadText(load.active_spread, "Active") + " · " + spreadText(load.standby_spread, "Standby"), "load-spread"));
        }
        if (metaLine) sec.append(node("small", metaLine, "load-meta"));
      } else {
        sec.append(node("p", "공식 cluster load 미확인 · 사유: " + radioReasonLabel(load.reason), "obs-note"));
        if (key === "ap" && load.fallback?.available && (load.fallback.rows || []).length) {
          const fb = load.fallback;
          const fbBox = node("div", null, "load-fallback");
          fbBox.append(
            node("h5", "보조 집계 · 검증된 Active 소유 AP (show ap active details)"),
            node("p", "공식 Cluster Total이 아니며 Standby AP 및 단말 수는 추정하지 않습니다. 서로 다른 출처·시각(30초 초과)이나 일부 WLC 누락 시 합계를 임의 산출하지 않습니다.", "obs-note")
          );
          if (fb.verified_active_total != null) {
            fbBox.append(node("p", "검증 Active 소유 AP 보조 합계: " + number.format(fb.verified_active_total) + "대 (" +
              number.format(fb.coverage) + "/" + number.format(fb.expected_controllers) + " WLC · 시각차 " +
              number.format(fb.time_span_seconds || 0) + "초 · 공식 Cluster Total 아님)", "load-total"));
          } else {
            fbBox.append(node("p", "보조 합계 보류 · " + radioReasonLabel(fb.total_withheld_reason) +
              " (" + number.format(fb.coverage) + "/" + number.format(fb.expected_controllers) + " WLC)", "load-total"));
          }
          fbBox.append(loadTable(fb.rows, {isFallback: true}));
          if (fb.aligned && fb.active_spread?.spread != null) {
            fbBox.append(node("p", spreadText(fb.active_spread, "Active 소유 AP (보조)") + " · Standby 편차: 미확인", "load-spread"));
          }
          if (fb.excluded_ambiguous_or_conflicting > 0) {
            fbBox.append(node("small", "소유권 충돌·식별 불가로 보조 집계에서 제외된 AP: " + number.format(fb.excluded_ambiguous_or_conflicting) + "건", "load-meta"));
          }
          sec.append(fbBox);
        }
        if (load.last_valid?.stale) {
          const lv = load.last_valid;
          const lvBox = node("div", null, "load-last-valid");
          lvBox.append(
            node("h5", "마지막 유효 공식 집계 · 갱신 지연 (이전 값 · 현재 확인 아님)"),
            node("p", "이전 유효 시점의 cluster load 기록입니다. 현재 시점 확정값으로 표시하지 않습니다.", "obs-note")
          );
          if (lv.registration_scope === "multi_cluster" && (lv.groups || []).length) {
            for (const g of lv.groups) {
              if (!(g.rows || []).length) continue;
              const {metaLine, totalLine} = loadBlockMeta(g, label);
              lvBox.append(node("p", "그룹 " + (g.group_id || "") + ": " + (totalLine || ""), "load-total"));
              lvBox.append(loadTable(g.rows));
              if (metaLine) lvBox.append(node("small", metaLine, "load-meta"));
            }
          } else if ((lv.rows || []).length) {
            const {metaLine, totalLine} = loadBlockMeta(lv, label);
            if (totalLine) lvBox.append(node("p", totalLine, "load-total"));
            lvBox.append(loadTable(lv.rows));
            if (metaLine) lvBox.append(node("small", metaLine, "load-meta"));
          }
          sec.append(lvBox);
        }
      }
      const diagNode = loadDiagnosticsDetails(load.command_diagnostics, label);
      if (diagNode) sec.append(diagNode);
      box.append(sec);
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
  function attentionKpi(k, ra, current) {
    if (current) {
      const caption = current.candidate_total == null ? radioReasonLabel(current.reason)
        : "5 GHz·2.4 GHz 서비스 Radio · 현장 미검증" + (current.coverage_status === "partial" ? " · 부분 범위" : "");
      const count = current.suspected_aps?.total;
      const tile = kpi("이상 의심 AP",count == null ? "미측정" : measure(count)+"대",caption,count > 0 ? "warn" : "",true);
      tile.title = "무선 품질 이상 징후가 감지되어 추가 확인이 필요한 AP입니다. 실제 장애가 확정된 상태는 아닙니다.";
      tile.setAttribute("aria-label","이상 의심 AP "+(count == null ? "미측정" : measure(count)+"대")+" 상세 조회");
      return tile;
    }
    const obs = ra?.observation_candidates;
    const att = ra?.attested_policy;
    if (!obs && !att) {
      return kpi("확인 대상", k.attention, "정책 주의·위험", k.attention > 0 ? "warn" : "");
    }
    if (att && att.assessed_rows > 0) {
      let caption = "정책 평가 (" + measure(att.assessed_rows) + "/" + measure(att.scope_rows) + " 평가)";
      if (att.observed_rows) caption += " · 자동 평가 " + measure(att.observed_rows) + "개 (현장 미검증)";
      if (obs && obs.candidate_total != null) {
        caption += " · 관측 참고 후보 " + measure(obs.candidate_total) + "건";
      }
      if (!att.truncated && Array.isArray(att.items) && att.items.length === att.candidate_total)
        caption += " · 지속 위험 " + measure(att.items.filter(r => r.risk_status === "PERSISTENT").length);
      return kpi("확인 대상", att.candidate_total, caption, (att.candidate_total || 0) > 0 ? "warn" : "");
    }
    if (obs && obs.candidate_total != null) {
      let caption = "현장 미검증 · 기준선 참고 (" + measure(obs.evaluated_rows) + "/" + measure(obs.scope_rows) + " 평가";
      if (obs.candidate_total > 0) {
        caption += " · 위험 " + measure(obs.danger_count) + "/주의 " + measure(obs.watch_count);
      } else {
        caption += " · 임계치 초과 없음";
      }
      if (obs.coverage_status === "partial") caption += " · 부분 범위";
      caption += ") · 정책 평가 보류";
      return kpi("확인 대상 (관측 참고)", "참고 " + measure(obs.candidate_total), caption, obs.candidate_total > 0 ? "warn" : "", true);
    }
    const reasonText = obs?.reason ? radioReasonLabel(obs.reason) : "정책 주의·위험";
    return kpi("확인 대상", null, reasonText);
  }
  function riskTable(rows, actions, ra, current, controllers) {
    const late=new Set((controllers||[]).filter(row=>["delayed","expired"].includes(row.channel_usage?.status))
      .map(row=>row.id));
    const box = panel("우선 확인 대상");
    box.classList.add("radio-attention-panel");
    const obs = current || ra?.observation_candidates;
    const att = ra?.attested_policy;

    if (obs) {
      const obsSec = node("div", null, "attention-section attention-observation");
      obsSec.append(
        node("h4", "관측 기반 확인 후보 (현장 미검증 기준선 참고)"),
        node("p", "기준선 사용률 50/75% · 간섭률 10/30% 기준 참고 지표입니다. 정책 품질 점수·장애 이력(Incident)·원인 확정·자동 정밀 조회를 생성하지 않으며, 누락된 필드는 정상으로 간주하지 않습니다.", "obs-note")
      );
      let summaryText;
      if (obs.candidate_total == null) {
        summaryText = "확인 후보: 미측정 · " + radioReasonLabel(obs.reason) + " (범위 " + measure(obs.scope_rows) + "개 중 평가 " + measure(obs.evaluated_rows) + " · 완전 " + measure(obs.complete_metric_rows) + " · 부분 " + measure(obs.partial_metric_rows) + " · 미측정 " + measure(obs.unmeasured_rows) + " · 미확인 " + measure(obs.unavailable_rows) + ")";
      } else {
        summaryText = "확인 후보 합계: " + measure(obs.candidate_total) + "건" +
          (obs.truncated ? " (최대 " + measure(obs.display_limit) + "건 표시)" : "") +
          " · 위험 참고 " + measure(obs.danger_count) + " / 주의 참고 " + measure(obs.watch_count) +
          " · 평가 범위 " + measure(obs.evaluated_rows) + "/" + measure(obs.scope_rows) +
          " (완전 " + measure(obs.complete_metric_rows) + " · 부분 " + measure(obs.partial_metric_rows) +
          (obs.unmeasured_rows ? " · 미측정 " + measure(obs.unmeasured_rows) : "") +
          (obs.unavailable_rows ? " · 미확인 " + measure(obs.unavailable_rows) : "") + ")";
      }
      obsSec.append(node("p", summaryText, "attention-summary"));

      if ((obs.items || []).length) {
        const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
        for (const x of ["AP / Radio", "WLC", "대역", "참고 등급", "근거 지표", "관측 시각 KST", "정책 평가"]) {
          const th = node("th", x); th.scope = "col"; head.append(th);
        }
        const body = t.createTBody();
        for (const r of obs.items) {
          const tr = body.insertRow();
          const name=tr.insertCell();
          name.append(button(r.ap_name || "Radio", () => actions.radio(r.id), "obs-radio-" + r.id));
          const memo=actions.apNote?.(r.id);
          if(memo)name.append(memo);
          tr.insertCell().textContent = r.controller ?? "미확인";
          tr.insertCell().textContent = r.band ?? "미확인";
          const badge = node("span", obsAttentionLabels[r.status] || r.status, "attention-badge");
          badge.dataset.level = r.status;
          const level = tr.insertCell();
          level.append(badge);
          const ack=actions.rfAck?.(r,badge,"reference");
          if(ack)level.append(document.createTextNode(" "),ack);
          const delayed=late.has(r.controller)||r.observation_status==="delayed"||Date.now()/1000-r.observed_at>=180;
          const triggerText = delayed?"갱신 지연":(r.triggers || []).map(x => x.summary).join(" · ");
          const missingText = r.partial_metrics ? " · 누락(" + formatMissingMetrics(r.missing_fields) + ", 정상 간주 안 함)" : "";
          tr.insertCell().textContent = (triggerText || "미확인") + missingText;
          tr.insertCell().textContent = time(r.observed_at);
          tr.insertCell().textContent = radioAttestationText(r) +
            (r.risk_status && r.risk_status !== "UNKNOWN" ? " · " + (risks[r.risk_status] || r.risk_status) : "");
        }
        wrap.append(t);
        window.AwqmDiagnosticDom?.configureTable?.(t,"overview-reference");
        obsSec.append(wrap);
      } else if (obs.candidate_total === 0) {
        obsSec.append(node("p", "완전 평가된 " + measure(obs.complete_metric_rows) + "개 Radio 모두 기준선 임계치 이내입니다 (확인 후보 0건 · 현장 미검증 참고)." + (obs.coverage_status === "partial" ? " 일부 Radio는 미확인 또는 지표 누락 상태입니다." : "")));
      } else {
        obsSec.append(node("p", "현재 범위에서 기준선 참고 확인 후보를 산출할 수 없습니다 (" + radioReasonLabel(obs.reason) + ")."));
      }
      if (current) obsSec.append(button("이상 의심 AP 전체", () => actions.kpi("suspected-ap"), "open-rf-candidates"));
      box.append(obsSec);
    }

    const attSec = node("div", null, "attention-section attention-attested");
    if (att) {
      attSec.append(node("h4", "정책 평가 확인 대상"));
      const attSummary = att.assessed_rows > 0
        ? ("확인 대상 합계: " + measure(att.candidate_total) + "건" +
            (att.truncated ? " (최대 " + measure(att.display_limit) + "건 표시)" : "") +
            " · 평가 " + measure(att.assessed_rows) + "/" + measure(att.scope_rows) +
            (att.observed_rows ? " · 자동 평가 " + measure(att.observed_rows) + "개 (현장 미검증)" : "") +
            (att.unattested_rows ? " · 미평가 " + measure(att.unattested_rows) : ""))
        : ("정책 평가 대상 없음 · " + radioReasonLabel(att.reason) + " (범위 " + measure(att.scope_rows) + "개 · 평가 0개)");
      attSec.append(node("p", attSummary, "attention-summary"));
    }
    const attestedRows = (att?.items && att.items.length) ? att.items : (rows || []);
    if (!attestedRows.length) {
      attSec.append(node("p", "이 범위에서 우선 확인할 정책 관측이 없습니다."));
    } else {
      const wrap = node("div", null, "table-wrap"), t = node("table"), head = t.createTHead().insertRow();
      for (const x of ["AP / Radio", "WLC", "대역", "정책 관측", "관측 시각 KST", "이력"]) {
        const th = node("th", x); th.scope = "col"; head.append(th);
      }
      const body = t.createTBody();
      for (const r of attestedRows) {
        const tr = body.insertRow();
        tr.insertCell().append(button(r.ap_name || "Radio", () => actions.radio(r.id), "radio-" + r.id));
        for (const x of [r.controller, r.band, risks[r.risk_status] || "미확인", time(r.observed_at)]) tr.insertCell().textContent = x ?? "미확인";
        const last = tr.insertCell();
        if (r.incident_id) last.append(button("장애 근거", () => actions.incident(r.incident_id), "incident-" + r.incident_id));
        else last.textContent = "연결 이력 없음";
      }
      wrap.append(t);
      window.AwqmDiagnosticDom?.configureTable?.(t,"overview-policy");
      attSec.append(wrap);
    }
    box.append(attSec);
    return box;
  }
  function storage(info, dl=document.getElementById("desktop-storage")) {
    if(!dl) return;
    dl.replaceChildren();const bytes=v=>Number.isFinite(v)?number.format(Math.round(v/1048576))+" MiB":"미측정";
    definition(dl,"진단 이력 저장 위치",info?.path || info?.root || "확인 불가");
    definition(dl,"현재 파일 사용량",bytes(info?.used_bytes));
    definition(dl,"남은 디스크",bytes(info?.free_bytes));
    if(info?.volumes){
      const labels={critical:"용량 보호 기준 도달",limited:"재개 기준 미달",warning:"여유 공간 주의",normal:"용량 정상"};
      for(const [key,name] of [["collection","수집 볼륨"],["backup","백업 볼륨"]]){
        const volume=info.volumes[key];
        if(!volume||volume.state==="unavailable"){definition(dl,name,"측정할 수 없음");continue;}
        const gb=v=>Number.isFinite(v)?number.format(v/1e9)+" GB":"미측정";
        definition(dl,name,`전체 ${gb(volume.total_bytes)} · 사용 ${gb(volume.used_bytes)} · 여유 ${gb(volume.free_bytes)} (${number.format(volume.free_percent)}%) · ${labels[volume.state]||"미측정"}`);
        if(key==="collection"){
          const state=info.resume_state==="checking_storage"?"보호 중지 유지 · 저장소 복구 확인 대기":
            info.storage_error==="disk_protection"?"저장 보호 중지 중":
            info.storage_error?"저장 상태 확인 필요":info.writer_active===true?"저장소 열림":"저장소 미가동";
          definition(dl,"현재 수집 저장 상태",state);
          definition(dl,"보호 중지 기준",`여유 ${gb(volume.stop_below_bytes)} 이하`);
          definition(dl,"용량 재개 조건",`여유 ${gb(volume.resume_above_bytes)} 초과 · 저장소와 쓰기 상태 별도 확인`);
          const forecast=info.collection_forecast;
          if(forecast){
            const reasons={disk_unavailable:"수집 볼륨을 측정하지 못했습니다",measurement_unavailable:"용량 기록을 읽지 못했습니다",
              insufficient_samples:"현재 저장소의 유효한 일별 표본이 부족합니다",no_positive_growth:"평균 증가량이 0 이하입니다"};
            if(!forecast.reason&&Number.isFinite(forecast.stop_after_days)&&Number.isFinite(forecast.full_after_days)){
              const duration=value=>value<1?`${number.format(Math.max(0,Math.round(value*24)))}시간`:`${number.format(Math.round(value*10)/10)}일`;
              definition(dl,"수집 보호 중지 예상",`약 ${duration(forecast.stop_after_days)} 후${forecast.stop_on?" · "+forecast.stop_on:""}`);
              definition(dl,"디스크 소진 예상",`약 ${duration(forecast.full_after_days)} 후${forecast.full_on?" · "+forecast.full_on:""}`);
              definition(dl,"예상 근거",`최근 7일 중 유효 ${number.format(forecast.samples)}일 · 볼륨 사용량 하루 평균 ${gb(forecast.growth_bytes_per_day)} 증가`);
            }else definition(dl,"수집 중지·소진 예상",reasons[forecast.reason]||"추정 불가");
          }
        }
      }
    }
    definition(dl,"합성 기준 Radio 이력 크기",bytes(info?.estimated_bytes));
    definition(dl,"합성 크기 기준",info?.estimate_basis || "현재 범위에 적용할 용량 자료가 없습니다.");
  }
  function rfReasonText(code) {
    return radioReasonLabels[code] || code || "미확인";
  }
  function rfClusterSummaryPanel(rfClusters, v, actions) {
    if (!rfClusters || typeof rfClusters !== "object") return null;
    const groups = Array.isArray(rfClusters.groups) ? rfClusters.groups : [];
    const unconfirmed = Array.isArray(rfClusters.unconfirmed_controllers) ? rfClusters.unconfirmed_controllers : [];
    if (!groups.length && !unconfirmed.length) return null;
    const box = node("section", null, "rf-overview-panel");
    box.dataset.rfOverview = "true";
    const head = node("div", null, "rf-overview-head");
    head.append(node("h3", v === "noc" ? "NOC 클러스터별 RF 요약" : "클러스터별 RF 요약"));
    const headTools = node("div", null, "panel-tools");
    const pinnedId = typeof actions.nocRfGroup === "function" ? actions.nocRfGroup() : "";
    const band=actions.overviewBand||"5GHz";
    const bandLabel=band.replace("GHz"," GHz");
    const bandSelect=node("select");
    bandSelect.setAttribute("aria-label","클러스터 RF 요약 대역");
    bandSelect.dataset.focusKey="rf-overview-band";
    bandSelect.append(new Option("5 GHz","5GHz"),new Option("2.4 GHz","2.4GHz"));
    bandSelect.value=band;
    bandSelect.addEventListener("change",()=>actions.setOverviewBand?.(bandSelect.value));
    headTools.append(bandSelect);

    if (v === "noc" && groups.length > 0 && typeof actions.setNocRfGroup === "function") {
      const lbl = node("label", "고정 클러스터 ");
      const sel = node("select");
      sel.setAttribute("aria-label", "NOC 고정 RF 클러스터");
      sel.append(new Option("전체 카드 표시", ""));
      for (const g of groups) sel.append(new Option(g.label || g.confirmed_label, g.group));
      if (pinnedId && !groups.some(g => g.group === pinnedId)) {
        sel.append(new Option("고정 그룹 (현재 미확인 · " + pinnedId.slice(0, 8) + ")", pinnedId));
      }
      sel.value = pinnedId || "";
      sel.addEventListener("change", () => actions.setNocRfGroup(sel.value));
      lbl.append(sel);
      headTools.append(lbl);
    }
    headTools.append(node("small",  "최근 24시간 · " + bandLabel + " 기준 · 게시 " + time(rfClusters.published_at)));
    head.append(headTools);
    box.append(head);
    if (rfClusters.display_group_error) {
      box.append(node("p", "표시 그룹 설정 오류로 확인된 클러스터 기본 이름을 표시합니다.", "rf-note"));
    }
    if (v === "noc" && pinnedId && !groups.some(g => g.group === pinnedId)) {
      box.append(node("p", "고정된 클러스터(" + pinnedId.slice(0, 8) + ")를 현재 확인할 수 없습니다. 다른 클러스터로 자동 전환하지 않습니다.", "notice"));
    }
    if (groups.length) {
      const ordered = (v === "noc" && pinnedId)
        ? [...groups].sort((a, b) => (a.group === pinnedId ? -1 : b.group === pinnedId ? 1 : 0))
        : groups;
      const cards = node("div", null, "rf-cluster-cards");
      for (const g of ordered) {
        const isPinned = v === "noc" && pinnedId === g.group;
        const card = node("article", null, "rf-cluster-card");
        card.dataset.rfGroup = g.group;
        card.dataset.pinned = String(isPinned);
        card.dataset.stale = String(Boolean(g.stale));
        const titleRow = node("div", null, "rf-card-title");
        titleRow.append(node("strong", g.label || g.confirmed_label));
        const covBadge = node("span", "확인 " + g.confirmed_members + "대 · 수집 " + g.observed_members + "/" + g.confirmed_members + " (전체 등록 " + g.registered_controllers + "대)", "rf-badge");
        covBadge.dataset.tone = g.stale || g.observed_members < g.confirmed_members ? "warn" : "ok";
        titleRow.append(covBadge);
        if (isPinned) {
          const pb = node("span", "NOC 고정", "rf-badge");
          pb.dataset.tone = "ok";
          titleRow.append(pb);
        }
        if (g.stale) {
          const sb = node("span", "멤버십 갱신 지연", "rf-badge");
          sb.dataset.tone = "warn";
          titleRow.append(sb);
        }
        if (g.unregistered_peers > 0) {
          const ub = node("span", "미등록 Peer " + g.unregistered_peers + "대", "rf-badge");
          ub.dataset.tone = "warn";
          titleRow.append(ub);
        }
        card.append(titleRow);
        const metrics = node("div", null, "table-wrap rf-board-metrics");
        const t = node("table"), header = t.createTHead().insertRow();
        for (const label of ["측정 지표", "현재", "최근 24시간 최대"]) {
          const th=node("th",label);th.scope="col";header.append(th);
        }
        const rows = t.createTBody(), current=g.current||{}, peakGroup=g.group_client_peak||{};
        const legacyPeak = obj => obj ? {...obj,value:obj.max} : null;
        const completePeak = peakGroup.status==="complete" && peakGroup.max!=null
          ? {value:peakGroup.max,at:peakGroup.at,members:peakGroup.observed_members} : null;
        for (const [label,unit,cur,peak,key] of [
          [bandLabel+" 최대 사용률","%",current.utilization,legacyPeak(g.top_utilization),"util"],
          [bandLabel+" 최대 간섭률","%",current.interference,g.top_interference,"interference"],
          [bandLabel+" 최대 Radio 단말","대",current.clients,legacyPeak(g.top_clients),"clients"],
          ["그룹 동시 단말","대",current.group_clients,completePeak,"group-clients"],
        ]) {
          const tr=rows.insertRow(), th=node("th",label);th.scope="row";tr.append(th);
          for(const [phase,point] of [["current",cur],["peak",peak]]){
            const td=tr.insertCell();
            if(point?.value==null){td.append(node("span","미측정"));continue;}
            td.append(node("strong",measure(point.value)+unit));
            if(point.radio_token && actions.openRfRadio){
              td.append(button(point.display_name||"Radio",()=>actions.openRfRadio(g.group,point.radio_token,band),"rf-"+g.group+"-"+key+"-"+phase));
            }
            const extra=point.channel!=null?" · Ch "+point.channel:
              point.members!=null?" · "+point.members+" WLC":"";
            td.append(node("small",time(point.at)+extra));
          }
        }
        metrics.append(t);card.append(metrics);
        const metaLine = "멤버: " + (g.member_slots || []).join(", ") + " · 최근 확인 " + (g.last_confirmed_kst ? g.last_confirmed_kst + " KST" : "미확인");
        card.append(node("p", metaLine, "rf-note"));
        if (g.withhold_reasons?.length) {
          card.append(node("p", "보류·주의 사유: " + g.withhold_reasons.map(rfReasonText).join(" · "), "rf-note"));
        }
        const actRow = node("div", null, "rf-card-actions");
        if (typeof actions.openRfGroup === "function") {
          actRow.append(button("Radio 탭에서 분석 열기", () => actions.openRfGroup(g.group, "24h", band), "rf-open-" + g.group));
        }
        if (v === "noc" && typeof actions.setNocRfGroup === "function") {
          actRow.append(button(isPinned ? "NOC 고정 해제" : "이 클러스터 고정", () => actions.setNocRfGroup(isPinned ? "" : g.group), "rf-pin-" + g.group));
        }
        card.append(actRow);
        cards.append(card);
      }
      box.append(cards);
    } else {
      box.append(node("p", "확인된 RF 클러스터 그룹이 아직 없습니다. 2대 이상 WLC가 상호 CONNECTED 멤버십을 보고하면 자동으로 분리 생성됩니다.", "rf-note"));
    }
    if (unconfirmed.length) {
      const ubox = node("div", null, "rf-unconfirmed-box");
      ubox.append(node("strong", "미확정 / 단독 WLC (" + unconfirmed.length + "대 · 장비 장애 확정 아님): "));
      ubox.append(document.createTextNode(unconfirmed.map(u => u.slot + " (" + rfReasonText(u.reason) + ")").join(" · ")));
      box.append(ubox);
    }
    return box;
  }
  function operatorHelp(label, explanation) {
    const details = node("details", null, "operator-help");
    const summary = node("summary","?");
    summary.setAttribute("aria-label",label);
    details.append(summary, node("p", explanation));
    return details;
  }
  function operatorCollectionStatus(data, local, isDesktop, now=Date.now()/1000) {
    const unknown = {caption:isDesktop?"PC 수집기 상태 확인 필요":"수집기 상태 확인 필요", tone:"", issues:[]};
    const paused = {caption:"수집 일시 중지", tone:"", issues:[]};
    if (isDesktop && (!local || !Number.isFinite(local.seenAt) || now-local.seenAt > 10 || now < local.seenAt)) return unknown;
    if (isDesktop && local.handoff || !isDesktop && data?.paused) return paused;
    const publication = data?.radio_observation?.publication;
    if (!isDesktop && (!publication || !Number.isFinite(publication.published_at) ||
      !Number.isFinite(publication.ttl_seconds) || now < publication.published_at ||
      now-publication.published_at > publication.ttl_seconds)) return unknown;
    const sources = (isDesktop ? local.slots : data?.controllers) || [];
    const control=isDesktop?local.header_control:null;
    if (control?.tray_paused || control?.individuallyPaused)
      return {...paused,caption:control.caption||"전체 수집 일시정지",tone:control.accountRequired?"warn":""};
    if (isDesktop && local.header_control?.state==="no_devices"&&!sources.length)
      return {caption:"등록된 장비 없음",tone:"",issues:[]};
    if (!sources.length) return unknown;
    const active = isDesktop ? sources.filter(row=>row.running) : sources;
    const issues = [];
    for (const row of sources) {
      if (typeof row.id !== "string" || (isDesktop && (row.isolated||row.collection_paused))) continue;
      const reconnecting = isDesktop ? Boolean(row.retry_at) || row.connection === "재접속 중"
        : row.ssh_connection?.status === "reconnecting";
      const disconnected = isDesktop ? ["연결 끊김","SSH 인증 성공 · 연결 종료","SSH 연결 실패"].includes(row.connection)
        : row.ssh_connection?.status === "disconnected";
      if (reconnecting || disconnected) issues.push({
        id:row.id, reconnecting,
        last:isDesktop ? row.observed_at : row.last_success_at,
        canRetry:isDesktop && disconnected && !reconnecting && !local.testing && !control?.accountRequired &&
          !row.current_command && (row.running === true || row.can_start === true),
      });
    }
    if(control?.accountRequired)return {caption:"계정 확인 필요",tone:"warn",issues};
    if(isDesktop&&!local.testing&&sources.length>=2&&issues.length===sources.length&&
       sources.every(row=>row.running===true&&!row.isolated&&!row.current_command&&
         Number.isFinite(row.last_transport_failure_at)&&row.last_transport_failure_at<=now&&
         now-row.last_transport_failure_at<=120)){
      const stamps=sources.map(row=>row.last_transport_failure_at);
      if(Math.max(...stamps)-Math.min(...stamps)<=30)return{
        caption:"모니터링 PC 네트워크 확인 필요",tone:"warn",issues:[],sharedTransport:true};
    }
    if (issues.length) return {caption:"WLC 수집 연결 확인 필요",tone:"warn",issues};
    if (isDesktop && !active.length && !local.testing && local.header_control?.state==="stopped")
      return {caption:control.caption||"수집 시작 전",tone:"",issues};
    if (isDesktop && active.some(row=>row.current_command)) return {caption:control?.caption||"수집 중",tone:"",issues};
    const healthy = isDesktop ? active.length > 0 && (active.length === sources.length || local.header_control?.state==="running") &&
      active.every(row=>["연결 성공","SSH 인증 성공"].includes(row.connection) &&
        !row.stale && Number.isFinite(row.observed_at))
      : data?.available === true && publication.status === "ok" && !data.controllers_truncated &&
        active.every(row=>row.ssh_connection?.status === "connected" && row.radio_observation_status === "observed");
    if (!healthy) return unknown;
    const due = active.map(row=>isDesktop ? row.next_poll_at : row.radio_next_due_at ?? row.next_due_at)
      .filter(at=>Number.isFinite(at) && at > now);
    const next = due.length === active.length ? Math.ceil(Math.min(...due)-now) : null;
    if(control?.caption)return {caption:control.caption,next,tone:control.paused?"":"good",issues};
    const caption=isDesktop&&active.length<sources.length?"선택한 "+active.length+"대 수집 중":"최근 수집";
    return {caption:caption+(next == null ? "" : " · 다음 수집 "+next+"초"),tone:"good",issues};
  }
  function maintenanceDeadline(choice, now=Date.now()) {
    if(!Number.isFinite(now)||now<0)return null;
    if(choice==="hour")return now+3600000;
    if(choice==="today"){
      const offset=9*3600000, day=86400000;
      return (Math.floor((now+offset)/day)+1)*day-offset;
    }
    return null;
  }
  function activeMaintenance(items, now=Date.now()) {
    if(!Array.isArray(items)||!Number.isFinite(now))return new Map();
    return new Map(items.slice(0,20).filter(entry=>Array.isArray(entry)&&entry.length===2&&
      typeof entry[0]==="string"&&/^[a-f0-9]{32}$/.test(entry[0])&&
      Number.isSafeInteger(entry[1])&&entry[1]>now&&entry[1]<=now+86400000));
  }
  function operatorShareText(row, {recorded=false, includeClients=false}={}) {
    const current = row?.display_fresh === true;
    const bands = {"2.4GHz":"2.4 GHz","5GHz":"5 GHz","6GHz":"6 GHz"};
    const band = typeof row?.band==="string"&&Object.hasOwn(bands,row.band)?bands[row.band]:"";
    const channel = Number.isInteger(row?.channel) && 1 <= row.channel && row.channel <= 233 ? row.channel : null;
    const location = [band, channel===null?"":"ch"+channel].filter(Boolean).join(" ");
    const labels = {danger:"위험 참고",watch:"주의 참고",normal_reference:"기준선 이내",incomplete:"일부 측정 없음"};
    const state=row?.observation_attention?.status;
    const label=typeof state==="string"&&Object.hasOwn(labels,state)?labels[state]:"최근 관측";
    const category = recorded?"기록상 관측":current?label:"현재 확인 불가";
    const metrics = [];
    if(current||recorded){
      for(const [key,label] of [["utilization","사용률"],["interference","간섭률"]]){
        const value = row?.[key];
        if(Number.isFinite(value)&&value>=0&&value<=100)metrics.push(label+" "+measure(value,"%"));
      }
      if(includeClients&&Number.isSafeInteger(row?.clients)&&row.clients>=0)metrics.push("연결 단말 "+measure(row.clients,"대"));
    }
    const stamp = Number.isFinite(row?.observed_at)&&row.observed_at>0&&row.observed_at<=Date.now()/1000
      ? time(row.observed_at) : "미확인";
    return ["[AWQM] 무선 관측"+(location?" ("+location+")":"")+" · "+category,
      metrics.join(" / ")||"측정값 확인 불가",
      "관측 시각: "+stamp+" · 실제 서비스 영향 미확인"].join("\n");
  }
  function operatorPngLabel(value,fallback="미확인"){
    if(typeof value!=="string"||!value.trim()||value.length>128||
       /[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/.test(value)||
       /(?:\d{1,3}\.){3}\d{1,3}|(?:[0-9a-f]{1,4}:){2,}[0-9a-f:]|[0-9a-f]{24,}/i.test(value))return fallback;
    return value.trim();
  }
  function operatorPngButton(label,{kind,width,height,active,paint}){
    const wrap=node("span"), status=node("span",null,"obs-note");
    const start=button(label,async()=>{
      if(start.disabled||!start.isConnected||!active())return;
      start.disabled=true;
      let url=null;
      try{
        if(!Number.isInteger(width)||width<700||width>1600||!Number.isInteger(height)||height<180||height>900)
          throw Error("invalid chart export size");
        const canvas=node("canvas");
        canvas.width=width;canvas.height=height;
        const ctx=canvas.getContext("2d");
        if(!ctx)throw Error("canvas unavailable");
        ctx.fillStyle="#ffffff";ctx.fillRect(0,0,width,height);
        if(!paint(ctx))throw Error("unavailable chart");
        const blob=await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
        if(!start.isConnected||!active())return;
        if(!blob||blob.type!=="image/png")throw Error("PNG unavailable");
        url=URL.createObjectURL(blob);
        const link=node("a");link.href=url;link.download=kind==="heatmap"?"AWQM-RF-heatmap.png":"AWQM-Radio-trend.png";
        document.body.append(link);link.click();link.remove();
        status.textContent=" PNG 저장을 요청했습니다.";
      }catch{if(start.isConnected&&active())status.textContent=" PNG를 저장하지 못했습니다. 차트를 다시 열어 주세요.";}
      finally{if(url)setTimeout(()=>URL.revokeObjectURL(url),2000);start.disabled=false;}
    });
    status.setAttribute("role","status");wrap.append(start,status);return wrap;
  }
  function operatorAbsoluteKst(seconds){
    if(!Number.isSafeInteger(seconds)||seconds<=0||seconds>=253402268400)return null;
    return new Date((seconds+32400)*1000).toISOString().slice(0,19).replace("T"," ")+" KST";
  }
  function operatorIncidentLine(kind,row,now=Math.floor(Date.now()/1000)){
    const cases={
      ap:{label:"AP 대표 Radio",when:"관측",time:row?.display_fresh===true?row.observed_at:null,
        code:row?.observation_attention?.status,
        states:{danger:"위험 참고",watch:"주의 참고",normal_reference:"기준선 이내",incomplete:"일부 측정 없음"}},
      wlc:{label:"WLC SSH",when:"스냅샷",time:row?.available===true?row.published_at:null,
        code:row?.paused===true?"paused":row?.ssh_connection?.status,
        states:{connected:"연결됨",disconnected:"연결 끊김",auth_blocked:"인증 확인 필요",
          reconnecting:"재접속 중",connecting:"연결 중",waiting:"연결 대기",paused:"수집 일시 중지"}},
      incident:{label:"AP RF 이력",when:"마지막 기록",time:row?.last_at,
        code:row?.display_state,
        states:{DETECTED:"최초 위험",PERSISTENT:"지속 위험",RECOVERING:"회복 관측 중",
          RESOLVED:"RF 정책 정상화",TRANSIENT:"일시 위험",CONTEXT_LOST:"설정 변경됨 (정상화 아님)"}},
    };
    if(typeof kind!=="string"||!Object.hasOwn(cases,kind))return "";
    const item=cases[kind];
    const valid=Number.isFinite(now)&&Number.isSafeInteger(item.time)&&item.time>0&&
      item.time<=now&&item.time<253402268400; // Keep the UTC+9 result within four-digit years.
    const stamp=valid?operatorAbsoluteKst(item.time):null;
    const label=valid&&typeof item.code==="string"&&Object.hasOwn(item.states,item.code)
      ? item.states[item.code] : "현재 확인 불가";
    return "[AWQM] "+item.label+": "+label+" · "+item.when+
      (stamp?" "+stamp:" 시각 미확인")+" · 서비스 영향 미확인";
  }
  function operatorRadioBrief(row) {
    const ref=row?.observation_attention;
    if(row?.display_fresh!==true||!ref||["unavailable","unmeasured"].includes(ref.status))
      return "현재 근거 미확인 · 최근 수집 여부를 확인하세요.";
    if(ref.status==="normal_reference")return "Radio 관측 기준선 이내(참고) · 서비스 상태는 별도 확인";
    if(ref.status==="incomplete")return "일부 지표 미측정 · 정상 여부는 확인할 수 없습니다.";
    if(!["watch","danger"].includes(ref.status))return "현재 근거 미확인 · 최근 수집 값을 확인하세요.";
    const fields=[["utilization","채널 사용률",0,100,"%"],
                  ["interference","간섭률",0,100,"%"],["noise","전파 잡음",-130,0," dBm"]];
    const triggers=new Set(Array.isArray(ref.triggers)?ref.triggers.map(entry=>entry?.metric):[]);
    const text=fields.flatMap(([key,label,min,max,unit])=>{
      const value=row[key];
      return triggers.has(key)&&Number.isFinite(value)&&value>=min&&value<=max?[label+" "+measure(value,unit)]:[];
    });
    if(!text.length)return "현재 근거 미확인 · 최근 수집 값을 확인하세요.";
    if(triggers.has("utilization")&&Number.isSafeInteger(row.clients)&&row.clients>=40)
      text.push("동시 관측 단말 "+measure(row.clients,"대"));
    return "기준선 초과 참고: "+text.join(" · ")+" · 원인 미확정";
  }
  function incidentObservationDuration(row, now=Date.now()/1000) {
    if(!row||!["DETECTED","PERSISTENT","RECOVERING"].includes(row.display_state)||row.ended_at!=null||
       ![row.first_at,row.last_at,now].every(Number.isFinite)||row.first_at<=0||
       row.last_at<row.first_at||row.last_at>now)return null;
    const minutes=Math.floor((row.last_at-row.first_at)/60);
    const text=minutes<2?"방금 관측":minutes<60?minutes+"분 관측":
      Math.floor(minutes/60)+"시간 "+minutes%60+"분 관측";
    return {text, emphasized:minutes>=15&&row.display_state!=="RECOVERING"};
  }
  function operatorBrowserLink() {
    let epoch=0, failures=0, state="unknown", recoveryUntil=0;
    return {
      observe(number,outcome) {
        if(number<=epoch)return this.status();
        epoch=number;
        if(outcome==="transport") {
          failures++;
          state=failures>=2?"disconnected":"checking";
        } else if(outcome==="denied"){
          failures=0;state="unknown";recoveryUntil=0;
        } else if(outcome==="success") {
          if(state==="checking"||state==="disconnected")recoveryUntil=Date.now()+10000;
          failures=0;state="connected";
        } else if(outcome==="server"){
          // An HTTP response proves reachability, not successful data recovery.
          failures=0;state="connected";recoveryUntil=0;
        }
        return this.status();
      },
      status(){return state==="connected"&&Date.now()<recoveryUntil?"recovered":state;},
      reset(){epoch=0;failures=0;state="unknown";recoveryUntil=0;}
    };
  }
  function operatorDisplayFreshness(at, interval, now=Date.now()/1000) {
    if (!Number.isFinite(at) || at <= 0 || !Number.isFinite(now) || at > now) {
      return {stale:false, minutes:null};
    }
    const expected = Number.isFinite(interval) && interval > 0 && interval <= 3600 ? interval : 60;
    const age = now - at;
    return {stale:age >= Math.max(180, 2 * expected), minutes:Math.floor(age/60)};
  }
  function observationTimeState(at, current, now=Date.now()/1000) {
    if(!Number.isFinite(now)||!Number.isFinite(at)||at<=0||at>now||at>8640000000000)
      return {text:"시각 미확인",tone:"unknown"};
    const age=Math.floor(now-at);
    const text=age===0?"방금":age<60?age+"초 전":age<3600?Math.floor(age/60)+"분 전":
      age<86400?Math.floor(age/3600)+"시간 전":Math.floor(age/86400)+"일 전";
    return {text,tone:current!==true||age>=180?"prior":age>=60?"warn":"good"};
  }
  function updateObservationTime(mark, state) {
    const label={good:"최근",warn:"시간 경과",prior:"이전 기록",unknown:"시각 미확인"}[state.tone];
    if(mark.textContent!==state.text)mark.textContent=state.text;
    if(mark.dataset.tone!==state.tone){
      mark.dataset.tone=state.tone;
      const exact=mark.dataset.exact;
      mark.title=exact?label+" · "+exact:label;
      mark.setAttribute("aria-label",mark.title);
    }
  }
  function observationTime(at, current, now=Date.now()/1000){
    const state=observationTimeState(at,current,now);
    const mark=node(state.tone==="unknown"?"span":"time",null,"operator-observation-age");
    if(state.tone!=="unknown"){
      mark.dateTime=new Date(at*1000).toISOString();
      mark.dataset.operatorObservedAt=String(at);
      mark.dataset.operatorObservedCurrent=String(current===true);
      mark.dataset.exact=time(at);
    }
    updateObservationTime(mark,state);
    return mark;
  }
  function recentRfRecovery(data,result,actions){
    const now=Date.now()/1000,published=data?.published_at;
    if(data?.available!==true||data?.paused!==false||!Number.isSafeInteger(published)||
       published>now||now-published>20||!Array.isArray(result?.rows))return null;
    const list=node("ul",null,"operator-episodes");
    for(const item of result.rows.slice(0,20)){
      if(!operatorApToken(item?.ap_id)||typeof item.ap_name!=="string"||
         !Number.isSafeInteger(item.at)||item.at<=0||item.at>published||now>=item.at+1800)continue;
      const row=node("li");
      row.dataset.rfRecoveredUntil=String(item.at+1800);
      row.append(button(item.ap_name+" · "+time(item.at),()=>actions.rfEpisode(item.ap_id),
        "rf-recovery-"+item.ap_id));
      list.append(row);
    }
    if(!list.childElementCount)return null;
    const detail=node("details");
    detail.dataset.rfRecoveryUntil=String(published+20);
    const summary=node("summary","최근 해결됨(30분)");
    summary.dataset.focusKey="rf-recovery-summary";
    detail.open=actions.recoveryOpen===true;
    detail.ontoggle=()=>{if(detail.isConnected)actions.setRecoveryOpen?.(detail.open);};
    detail.append(summary,node("p","같은 AP에서 RF 관측값이 기준 이내로 돌아온 시각입니다. 실제 서비스 복구 판정은 아닙니다."),
      list);
    if(result.total>result.rows.length)detail.append(node("small","최근 항목 최대 20개 표시"));
    return detail;
  }

  function tickObservationTimes(root, now=Date.now()/1000, historical=false) {
    for(const note of root?.querySelectorAll("[data-ap-client-reference-until],[data-operator-prior-normal-until]")||[]){
      if(historical||now>Number(note.dataset.apClientReferenceUntil??note.dataset.operatorPriorNormalUntil))note.remove();
    }
    for(const badge of root?.querySelectorAll("[data-operator-rf-new-until]")||[]){
      if(historical||now>=Number(badge.dataset.operatorRfNewUntil))badge.remove();
    }
    for(const section of root?.querySelectorAll("[data-rf-recovery-until]")||[]){
      if(historical||now>Number(section.dataset.rfRecoveryUntil))section.remove();
      else{
        for(const item of section.querySelectorAll("[data-rf-recovered-until]"))
          if(now>=Number(item.dataset.rfRecoveredUntil))item.remove();
        if(!section.querySelector("[data-rf-recovered-until]"))section.remove();
      }
    }
    for(const value of root?.querySelectorAll("[data-overview-live-until]")||[]){
      if(historical||now>Number(value.dataset.overviewLiveUntil)){
        value.textContent="미확인";
        value.removeAttribute("data-tone");
        value.removeAttribute("data-overview-live-until");
      }
    }
    for(const mark of root?.querySelectorAll("[data-operator-observed-at]")||[]){
      if(historical)mark.dataset.operatorObservedCurrent="false";
      updateObservationTime(mark,observationTimeState(Number(mark.dataset.operatorObservedAt),
        mark.dataset.operatorObservedCurrent==="true",now));
    }
  }
  const CLIENT_REFERENCE_TTL=20;
  function currentClientReference(row, data, hidden, now) {
    const clients=row?.clients, observed=row?.observed_at, published=data?.published_at;
    if(hidden||data?.available!==true||data?.paused!==false||
       !Number.isFinite(now)||!Number.isFinite(published)||published<=0||published>now||now-published>CLIENT_REFERENCE_TTL||
       !Number.isFinite(observed)||observed<=0||observed>published||
       !Number.isSafeInteger(clients)||clients<0)return null;
    return clients;
  }
  function radioClientCrowding(row, data, hidden=false, now=Date.now()/1000, values) {
    if(row?.retained_radio||row?.display_fresh!==true||row.observation_status!=="observed")return null;
    const clients=currentClientReference(row,data,hidden,now);
    const {clientWatch,clientDanger}=operatorReferenceThresholds(values);
    if(clients===null||clients<clientWatch)return null;
    return clients>=clientDanger?{tone:"bad",text:"단말 과밀"}:{tone:"warn",text:"단말 주의"};
  }
  function areaTopClientReference(reference, data, now=Date.now()/1000) {
    const clients=currentClientReference(reference,data,false,now);
    if(clients===null||typeof reference.ap_name!=="string"||!reference.ap_name.trim())return null;
    return {text:"측정 AP 중 최다 · "+reference.ap_name+" · Radio 최대 "+clients+"대",
      expires:data.published_at+CLIENT_REFERENCE_TTL};
  }
  function apClientHeadroom(reference, data, hidden=false, now=Date.now()/1000, values) {
    const clients=currentClientReference(reference,data,hidden,now);
    if(clients===null)return null;
    const {clientWatch,clientDanger}=operatorReferenceThresholds(values);
    if(clients<clientWatch)return null;
    const danger=clients>=clientDanger;
    return {
      text: danger ? "과밀 참고" : "주의 참고",
      tone: danger ? "bad" : "warn",
      expires: data.published_at + CLIENT_REFERENCE_TTL,
    };
  }
  function radioMetricTone(value, kind, current, values) {
    if (!current || !Number.isFinite(value) || value < 0 || value > 100) return "";
    const {rfWatch,rfDanger}=operatorReferenceThresholds(values);
    const [watch, danger] = kind === "interference" ? [10, 30] : [rfWatch, rfDanger];
    return value >= danger ? "bad" : value >= watch ? "warn" : "good";
  }
  function metricAvailability(value, valid, source) {
    const status = source?.observation_status;
    const reason = source?.observation_reason;
    const prior = Number.isFinite(source?.observed_at) && source.observed_at > 0;
    const fresh = status === "observed" && source?.display_fresh === true && prior;
    if (source?.display_fresh === false && prior && !["not_run","unidentified"].includes(status) &&
        ["delayed","publication_delayed","failed","storage_failed","protection_withheld","permission_denied"].includes(status)) {
      return ["갱신 지연", valid ? "새 측정값을 확인하지 못했습니다. 표시된 숫자는 이전에 관측한 값입니다." : "이전 관측 기록은 있지만 현재 지표 값을 확인하지 못했습니다."];
    }
    if (valid) return ["",""];
    if (status === "not_run" || (!prior && reason === "awaiting_first_collection")) {
      return ["미수집","이 지표를 확인할 첫 수집 결과가 아직 없습니다."];
    }
    if (reason === "unsupported" || (fresh && value === null)) {
      return ["장비 미보고","확인 가능한 장비 응답에 이 지표의 값이 없습니다."];
    }
    return ["미측정","현재 근거만으로 값을 확인하거나 원인을 분류할 수 없습니다."];
  }
  function observedMetric(value, valid, suffix, source, cssClass, aggregate) {
    const [state, hint] = !valid && aggregate === "device_omission"
      ? ["장비 미보고", "선택 범위의 현재 장비 응답에 이 지표의 값이 없습니다."]
      : !valid && aggregate === "refresh_delayed"
        ? ["갱신 지연", "선택 범위의 이전 관측이 남아 있고 현재 지표 값은 확인되지 않았습니다."]
        : metricAvailability(value, valid, source);
    const cell = node("span", valid ? measure(value,suffix)+(state ? " ("+state+")" : "") : state, cssClass);
    if (hint) cell.title = hint;
    return cell;
  }
  function radioMetric(value, kind, current, source, aggregate, values) {
    const percentage = kind === "utilization" || kind === "interference";
    const valid = kind === "clients" ? Number.isSafeInteger(value) && value >= 0 :
      Number.isFinite(value) && (percentage ? value >= 0 && value <= 100 : value >= -130 && value <= 0);
    const cell = observedMetric(value, valid, percentage ? "%" : kind === "clients" ? "대" : " dBm", source, "radio-metric", aggregate);
    if (valid && percentage) {
      const bar = node("progress", null, "radio-metric-bar");
      bar.max = 100;
      bar.value = value;
      bar.dataset.tone = radioMetricTone(value, kind, current && source?.display_fresh !== false, values);
      bar.setAttribute("aria-hidden", "true");
      cell.append(bar);
    }
    return cell;
  }
  function collectionTimeline(states) {
    const labels={unknown:"미관측",success:"수집 성공",delayed:"응답 지연",failed:"수집 실패"};
    if(!Array.isArray(states)||states.length!==20||states.some(x=>typeof x!=="string"||!Object.hasOwn(labels,x))) return null;
    const strip=node("span",null,"wlc-collection-timeline");
    strip.setAttribute("aria-hidden","true");
    strip.title="최근 1시간 수집 상태 (3분 단위, 과거 → 현재): "+states.map(x=>labels[x]).join(", ");
    states.forEach((state,i)=>{
      const bin=node("span",null,"wlc-collection-bin");
      bin.dataset.state=state;
      bin.title=(i===19?"3분 전~현재":((20-i)*3)+"~"+((19-i)*3)+"분 전")+": "+labels[state];
      strip.append(bin);
    });
    return strip;
  }
  function collectionSuccessCell(rate) {
    const n=rate?.successes, d=rate?.attempts;
    const known=rate?.window_seconds===3600&&Number.isSafeInteger(n)&&Number.isSafeInteger(d)&&n>=0&&d>0&&n<=d&&d<=4096;
    const warn=known&&n*10<d*9;
    const text=known ? "1시간 수집 "+measure(n)+" / "+measure(d)+" ("+measure(Math.floor(n*1000/d)/10,"%")+")"+(warn?" · 주의":"")
      : "1시간 수집 집계 근거 없음";
    const cell=node("span",text,"wlc-collection-success");
    if (warn) cell.dataset.tone="warn";
    cell.title="현재 실행의 최근 1시간 수집 성공 / 결과가 확인된 실제 명령 시도. 보호 보류, 일시 중지, 점검은 제외합니다.";
    return cell;
  }
  function wlcResourceAvailability(value, status) {
    const valid = Number.isFinite(value) && value >= 0 && value <= 100;
    const known = {
      not_run:["미수집","이 지표를 확인할 첫 수집 결과가 아직 없습니다."],
      not_collected:["미수집","이 지표의 수집 결과가 아직 없습니다."],
      stale:["갱신 지연","현재 값이 아닙니다. 마지막 성공 시각을 확인하세요."],
      unsupported:["장비 미보고","장비에서 이 지표의 조회 명령을 지원하지 않습니다."],
      disabled:["수집 OFF","이 지표의 수집이 꺼져 있습니다."],
      permission_denied:["권한 부족","장비의 조회 권한을 확인하세요."],
      cpu_protection:["CPU 보호로 보류","장비 부하 보호 때문에 수집하지 않았습니다."],
      budget_deferred:["시간 한도로 보류","이번 수집 시간 한도에 도달했습니다."],
      parse_error:["형식 미지원","장비 응답의 값 형식을 확인하지 못했습니다."],
      transport_error:["CLI 통신 실패","장비 응답을 받지 못했습니다."],
    };
    const state = Object.hasOwn(known,status) ? known[status] : null;
    if (valid && status === "observed") return [measure(value,"%"),""];
    if (state && valid) return [measure(value,"%")+" ("+state[0]+")","이전 값입니다. "+state[1]];
    if (state) return state;
    return ["미측정","현재 근거만으로 값을 확인하거나 원인을 분류할 수 없습니다."];
  }
  function radioReferenceBadge(status, label) {
    const badge = node("span", label, "radio-reference-badge");
    badge.dataset.tone = {danger:"bad", watch:"warn", normal_reference:"good"}[status] || "";
    return badge;
  }
  function operatorOverview(data, limited=false) {
    const count = n => Number.isSafeInteger(n) && n >= 0 ? n : null;
    const live = data.available === true && !data.paused && Number.isFinite(data.published_at);
    const group = data.service_ap_monitoring;
    const grouped = limited && group?.selected_group;
    const expected = count(grouped ? group.group_expected_wlcs : data.expected_controllers);
    const observed = live ? count(grouped ? group.group_observed_wlcs : data.coherent_controllers) : null;
    const rf = data.rf_candidates;
    const total = live ? count(rf?.candidate_total) : null;
    const items = total > 0 && Array.isArray(rf.items)
      ? rf.items.filter(row => row?.id && ["danger", "watch"].includes(row.status)).slice(0, 10) : [];
    const clear = total === 0 && rf.coverage_status === "full" && count(rf.scope_rows) > 0 &&
      !limited && !rf.maintenance_excluded && expected > 0 && observed === expected;
    return {
      state: total == null ? "unknown" : total > 0 ? "candidates" : clear ? "clear" : "partial",
      total, observed, expected, items,
      danger: total == null ? null : count(rf.danger_count),
      watch: total == null ? null : count(rf.watch_count),
      coverage: live ? rf?.coverage_status : null,
    };
  }
  function formatNocLiveClock() {
    try {
      return new Intl.DateTimeFormat("ko-KR", {
        timeZone: "Asia/Seoul",
        hour12: false,
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit"
      }).format(new Date());
    } catch {
      const d = new Date();
      const pad = n => String(n).padStart(2, "0");
      return pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
    }
  }
  function operatorNocCounts(data, limited, now) {
    const empty={connected:null,monitored:null,disconnected:null,unavailable:null,checking:null,
      hang:null,observed:null,expected:null,rf:null,coverage:null};
    if(data?.available!==true||data.paused)return empty;
    const count=n=>Number.isSafeInteger(n)&&n>=0;
    const aggregate=operatorOverview(data,limited);
    const currentPublication=Number.isFinite(data.published_at)&&0<=now-data.published_at&&now-data.published_at<180;
    const result={...empty,observed:currentPublication?aggregate.observed:null,expected:aggregate.expected};
    const availability=data.ap_availability, connection=availability?.connection;
    const keys=["connected","disconnected","unavailable","checking"];
    if(availability?.enabled===true&&!availability.problem&&["observed","partial"].includes(connection?.coverage)
       &&keys.every(key=>count(connection.counts?.[key]))){
      const total=keys.reduce((n,key)=>n+connection.counts[key],0);
      if(Number.isSafeInteger(total)&&total>0){
        for(const key of keys)result[key]=connection.counts[key];
        result.monitored=total;
        result.coverage=connection.coverage;
      }
    }
    // The group view has no exact per-AP linkage. Never match by label, and
    // never use an all-groups total for a filtered scope.
    const groups=data.hang_groups;
    if(!limited&&!data.hang_summary_unavailable&&!data.hang_write_unavailable&&
       Array.isArray(groups)&&groups.length>0&&groups.length<=128&&
       groups.every(g=>count(g?.observed)&&count(g.suspected)&&g.suspected<=g.observed)){
      const fresh=groups.filter(g=>g.observed>0&&Number.isFinite(g.last_valid_utc)&&
        0<=now-g.last_valid_utc&&now-g.last_valid_utc<=660);
      const suspected=fresh.reduce((n,g)=>n+g.suspected,0);
      if(fresh.length===groups.length&&Number.isSafeInteger(suspected))result.hang=suspected;
    }
    return result;
  }
  function nocAttentionRows(rf, connection, hang){
    const rank={disconnected:0,checking:3,unavailable:4,connected:5};
    const valid=x=>typeof x==="string"&&/^[a-f0-9]{32}$/.test(x);
    const seen=new Set();
    const rows=(Array.isArray(connection?.rows)?connection.rows:[]).filter(row=>{
      if(!row||!Object.hasOwn(rank,row.state)||!valid(row.ref)||typeof row.controller!=="string"||!row.controller||
         seen.has(row.ref))return false;
      seen.add(row.ref);return true;
    });
    const counts=items=>{
      const map=new Map();
      for(const row of items)if(valid(row.noc_match))map.set(row.noc_match,(map.get(row.noc_match)||0)+1);
      return map;
    };
    const rfCounts=counts(rf), connectionCounts=counts(rows), linked=new Map();
    for(const row of rows){
      if(connectionCounts.get(row.noc_match)===1&&rfCounts.get(row.noc_match)===1)linked.set(row.noc_match,row);
    }
    const exact=new Set();
    const merged=rf.map(row=>{
      const match=linked.get(row.noc_match);
      if(!match)return row;
      exact.add(match.ref);return {...row,connection:match};
    });
    for(const row of rows)if(!exact.has(row.ref))merged.push({ap_name:row.name,connection:row});
    const proven=counts(hang);
    const mergedKeys=new Map();
    for(const item of merged){
      const key=item.connection?.noc_match||item.noc_match;
      if(valid(key)){
        const matches=mergedKeys.get(key)||[];
        matches.push(item);mergedKeys.set(key,matches);
      }
    }
    for(const row of hang){
      const key=row.noc_match, matches=mergedKeys.get(key)||[];
      if(proven.get(key)!==1||matches.length>1)continue;
      if(matches.length){
        const item=matches[0];
        // Avoid mutating the RF input snapshot used by another view.
        merged[merged.indexOf(item)]={...item,hang:row};
      }else merged.push({ap_name:row.name,hang:row});
    }
    const weight=row=>row.connection?.state==="disconnected"?0:row.hang?1:row.status==="danger"?2:
      row.status==="watch"?3:4+(rank[row.connection?.state]??9);
    return merged.sort((a,b)=>weight(a)-weight(b));
  }

  function operatorNocFrame(data, limited, page=0, now=Date.now()/1000, evidenceMode=false) {
    const PAGE_SIZE = 12;
    const source = data?.operator_noc, at = data?.published_at;
    const counts=operatorNocCounts(data,limited,now);
    const blank = (state, stamp=null) => ({state,page:0,pages:1,items:[],total:null,danger:null,watch:null,coverage:null,at:stamp,summary:counts});
    const review=data?.incident_review;
    if(review?.schema===1){
      // Keep the same verified operational summary when reviewing the
      // legacy source evidence. Show only one list at a time, not duplicates.
      const legacy=operatorNocFrame({...data,incident_review:null},limited,evidenceMode?page:0,now);
      const current=Number.isFinite(review.generated_at)&&review.generated_at<=now&&now-review.generated_at<180&&!data.paused;
      if(evidenceMode)return {...legacy,review,current,evidenceMode:true};
      if(review.state==="unavailable"||!review.summary||!Array.isArray(review.rows))
        return {...blank("partial",at??null),summary:legacy.summary,review,current,evidenceMode:false};
      const items=current?review.rows:[];
      const pages=Math.max(1,Math.ceil(items.length/PAGE_SIZE));
      page=Math.min(Math.max(Number.isSafeInteger(page)?page:0,0),pages-1);
      return {state:items.length?"candidates":current&&review.summary.complete&&review.summary.review===0&&review.summary.unknown===0?"clear":"partial",
        page,pages,items:items.slice(page*PAGE_SIZE,(page+1)*PAGE_SIZE),listed:items.length,
        at:review.at,total:review.summary.review,summary:legacy.summary,review,current,evidenceMode:false,
        danger:0,watch:0,coverage:review.summary.complete?"full":"partial"};
    }
    if (!data?.available || data.paused || !Number.isFinite(at) || at<=0 || at>now || !source) return blank("unknown");
    if (now-at>=180) return blank("stale",at);
    const total = source.candidate_total, summary = operatorOverview(data, limited);
    if (!Number.isSafeInteger(total) || total<0) return blank("unknown");
    const rfItems = (Array.isArray(source.items)?source.items:[])
      .filter(item=>item&&["danger","watch"].includes(item.status)&&
        Number.isFinite(item.observed_at)&&item.observed_at<=now&&now-item.observed_at<180);
    const connection=!limited&&counts.coverage?data.ap_availability?.connection:null;
    const hangState=limited?null:data.hang_noc;
    const currentHang=hangState?.state==="ready"&&Array.isArray(hangState.rows)&&hangState.rows.length<=128
      ?hangState.rows.filter(row=>row?.state==="hang_suspected"&&typeof row.noc_match==="string"
        &&/^[a-f0-9]{32}$/.test(row.noc_match)&&typeof row.name==="string"&&row.name.length<=128
        &&typeof row.controller==="string"&&row.controller.length>0&&row.controller.length<=128
        &&Number.isSafeInteger(row.observed_at)&&0<=now-row.observed_at&&now-row.observed_at<=660):[];
    const items=nocAttentionRows(rfItems,connection,currentHang);
    const outsideRows=Number.isSafeInteger(connection?.attention_total)&&Array.isArray(connection.rows)
      ?Math.max(0,connection.attention_total-connection.rows.length):0;
    const pages=Math.max(1,Math.ceil(items.length/PAGE_SIZE));
    page=Math.min(Math.max(Number.isSafeInteger(page)?page:0,0),pages-1);
    // An RF-only zero is not proof that the connection and Hang lanes are clear.
    const oldest=source.clear_observed_at;
    const rfClear=summary.state==="clear"&&!total&&Number.isFinite(oldest)&&oldest<=now&&now-oldest<180;
    const lastConnection=connection?.last_valid;
    const clear=rfClear&&!limited&&counts.coverage==="observed"&&Number.isFinite(lastConnection)
      &&0<=now-lastConnection&&now-lastConnection<=660&&counts.disconnected===0&&counts.checking===0
      &&counts.unavailable===0&&counts.hang===0&&connection.attention_total===0
      &&(!hangState||(hangState.state==="ready"&&currentHang.length===0));
    const state=items.length?"candidates":clear?"clear":"partial";
    return {state,page,pages,items:items.slice(page*PAGE_SIZE,(page+1)*PAGE_SIZE),total,danger:rfItems.filter(item=>item.status==="danger").length,
      watch:rfItems.filter(item=>item.status==="watch").length,coverage:summary.coverage,at,listed:items.length,outsideRows,
      observed:summary.observed,expected:summary.expected,summary:{...counts,rf:(rfItems.length||rfClear)?rfItems.length:null}};
  }
  function operatorNocPanel(data, actions) {
    const f=operatorNocFrame(data,actions.limited,actions.nocPage(),Date.now()/1000,actions.nocEvidenceMode?.()===true);
    const root=node("section",null,"operator-noc");
    root.dataset.frame=f.state;
    root.dataset.evidenceMode=String(f.evidenceMode===true);
    root.dataset.pages=f.pages;
    root.dataset.page=f.page;
    root.dataset.listed=f.listed||0;
    const [label,tone]=f.state==="candidates"
      ? (f.summary.disconnected>0?["연결 끊김 확인","bad"]:
         f.items.some(row=>row.hang)?["통신 정지 의심(Hang) 확인 필요","warn"]:
         f.danger>0?["위험 참고 후보","bad"]:f.watch>0?["주의 참고 후보","warn"]:["확인할 AP가 있습니다","muted"])
      : ({clear:["관측 기준 초과 없음","good"],partial:["일부 관측 또는 범위 제한","muted"],
          stale:["관측 자료 오래됨","muted"],unknown:["현재 관측 확인 불가","muted"]}[f.state]);
    const signal=node("div",null,"operator-noc-signal");signal.dataset.tone=tone;
    const headRow=node("div",null,"operator-noc-head-row");
    headRow.append(node("h3",label));
    const clockRow=node("div",null,"operator-noc-clock-row");
    const liveClock=node("span",formatNocLiveClock(),"operator-noc-live-clock");
    liveClock.dataset.nocLiveClock="1";
    const liveWrap=node("span",null,"operator-noc-clock-chip");
    liveWrap.append(node("small","현재 시각"),liveClock);
    const refreshWrap=node("span",null,"operator-noc-refresh-chip");
    refreshWrap.append(node("small","최근 갱신"),node("span",f.at===null?"미확인":time(f.at),"operator-noc-refresh-at"));
    clockRow.append(liveWrap,refreshWrap);
    headRow.append(clockRow);
    signal.append(headRow);
    const numbers=f.summary, stats=node("dl",null,"operator-noc-counts");
    stats.setAttribute("aria-label","관제 현황 집계");
    const pair=(value,total)=>value==null||total==null?"미확인":value+" / "+total+"대";
    const number=value=>value==null?"미확인":value+"대";
    for(const [name,value] of [
      ["수집 WLC",pair(numbers.observed,numbers.expected)],
      ["연결 / 감시 AP",pair(numbers.connected,numbers.monitored)],
      ["AP 끊김",number(numbers.disconnected)],["통신 정지 의심(Hang)",number(numbers.hang)],
      ["RF 후보",number(numbers.rf)],["연결 확인 불가",number(numbers.unavailable)]]){
      const metricGroup=node("div");metricGroup.append(node("dt",name),node("dd",value));stats.append(metricGroup);
    }
    const meta=[f.state==="stale"?"RF 자료 만료":f.at===null?"현재 유효한 RF 자료 없음":"",
      actions.limited?"선택 범위":"", numbers.coverage==="partial"||f.coverage==="partial"?"일부 관측":"",
      numbers.checking?"연결 확인 중 "+numbers.checking+"대":""].filter(Boolean).join(" · ");
    signal.append(stats);
    const samples=(data?.controllers||[]).map(row=>[row,channelUsage(row,data,true)]).filter(([,usage])=>usage);
    if(samples.length){
      const delays=node("div",null,"noc-channel-delay");
      delays.setAttribute("aria-label","장비별 채널 사용률");
      samples.sort((a,b)=>Number(a[1].status==="current")-Number(b[1].status==="current"));
      for(const [row,usage] of samples)delays.append(channelLine(row,usage,true));
      signal.append(delays);
    }
    if(meta)signal.append(node("p",meta));
    signal.append(node("small","출처별 AP 수는 중복될 수 있습니다. RF 후보는 실제 장애 판정이 아닙니다."));
    root.append(signal);
    if(f.review){
      const review=f.review, confirmed=node("section",null,"operator-noc-confirmed-summary");
      confirmed.setAttribute("aria-label","서비스 영향 확인 장애");
      const known=review.cases?.impact_confirmed;
      const caseComplete=f.current&&review.cases?.complete===true;
      const knownText=(Number.isSafeInteger(known)&&caseComplete)?known+"건":
        Number.isSafeInteger(known)&&known>0?"확인 "+known+"건 · 전체 미확인":"미확인";
      confirmed.append(node("h3","서비스 영향 확인 장애 · "+knownText));
      if(!caseComplete)confirmed.append(node("p","최근 확인 결과 · 일부 범위 또는 근거 미확인"));
      const allConfirmed=Array.isArray(review.confirmed_cases)?review.confirmed_cases:[];
      const stageName={action_needed:"조치 필요",working:"조치 중",recovery_pending:"복구 확인 대기",held:"보류·예외"};
      const caseElapsed=event=>Number.isFinite(event.started)&&Number.isSafeInteger(review.generated_at)&&
        0<=event.started&&event.started<=review.generated_at?
          " · 사건 경과 "+measure(Math.floor((review.generated_at-event.started)/60),"분")+" (조회 시점 기준)":" · 사건 경과 미확인";
      for(const event of allConfirmed.slice(0,5)){
        const line=node("div",null,"operator-noc-confirmed-case");
        line.append(node("strong",(event.name||"AP 식별 미확인")+" · "+(event.controller||"소속 미확인")),
          node("span",(event.id||"사건 번호 미확인")+" · "+(event.reason||"증상 미확인")),
          node("small","시작 "+time(event.started)+" · 영향 확인 "+time(event.impact_at)+" · 최근 확인 "+time(event.updated)+caseElapsed(event)),
          node("small",(stageName[event.workflow?.stage]||"상태 미확인")+" · "+
            (event.assignee||(event.workflow?.assignee_state==="unassigned"?"미배정":"담당 미확인"))));
        if(actions.openNocCase)line.append(button("사건 원본 보기",ev=>actions.openNocCase(event,ev.currentTarget),"noc-case:"+event.source+":"+event.id));
        confirmed.append(line);
      }
      if(allConfirmed.length>5)confirmed.append(node("p","추가 영향 확인 사건 "+(allConfirmed.length-5)+"건"));
      if(actions.openNocWorkflow)confirmed.append(button("영향 확인 사건 전체",ev=>actions.openNocWorkflow("impact",ev.currentTarget),"noc-cases-impact"));
      root.prepend(confirmed);
      const stages=node("dl",null,"operator-noc-counts");stages.setAttribute("aria-label","장애 처리 현황 집계");
      const caseValues=review.cases||{}, apValues=review.summary||{};
      const display=(n,unit,complete)=>Number.isSafeInteger(n)&&f.current&&complete?n+unit:
        Number.isSafeInteger(n)&&n>0?"확인 "+n+unit+" · 전체 미확인":"미확인";
      for(const [name,value,key,open] of [["확인 필요 AP",display(apValues.review,"대",apValues.complete===true),"review",actions.openNocReview],
        ["현재 사건",display(caseValues.total,"건",caseValues.complete===true),"all",actions.openNocWorkflow],
        ["조치 필요",display(caseValues.action_needed,"건",caseValues.complete===true),"action_needed",actions.openNocWorkflow],
        ["조치 중",display(caseValues.working,"건",caseValues.complete===true),"working",actions.openNocWorkflow],
        ["복구 확인 대기",display(caseValues.recovery_pending,"건",caseValues.complete===true),"recovery_pending",actions.openNocWorkflow],
        ["보류·예외",display(caseValues.held,"건",caseValues.complete===true),"held",actions.openNocWorkflow],
        ["수집 미확인",display(apValues.unknown,"대",apValues.complete===true),"unknown",actions.openNocReview]]){
        const item=node("div");item.append(node("dt",name),node("dd",value));
        if(open)item.append(button(name+" 보기",ev=>open(key,ev.currentTarget),"noc-view:"+key));
        stages.append(item);
      }
      root.insertBefore(stages,signal);
      if(actions.toggleNocEvidence){
        const switcher=button(f.evidenceMode?"확인 필요 AP 목록으로":"RF·연결 전체 근거 보기",
          ()=>actions.toggleNocEvidence(),"noc-evidence-mode");
        switcher.setAttribute("aria-pressed",String(f.evidenceMode===true));
        const secondary=node("div",null,"operator-noc-footer");
        secondary.append(switcher,node("small",f.evidenceMode?
          "원본 RF·연결·Hang 후보입니다. 실제 장애로 집계하지 않습니다.":
          "연결 확인 불가·단발 RF 주의 등 전체 관측 근거는 보조 화면에서 확인할 수 있습니다."));
        root.append(secondary);
      }
    }
    if(f.items.length){
      const list=node("ul",null,"operator-noc-cards");
      if(f.items.length<=4&&f.pages===1){
        root.dataset.compactList="true";
        list.classList.add("operator-noc-compact-list");
      }
      const metric=(value)=>Number.isFinite(value)&&value>=0&&value<=100?value+"%":"미측정";
      const clientsText=(value)=>Number.isInteger(value)&&value>=0?value+"대":"미측정";
      for(const row of f.items){
        const card=node("li",null,"operator-noc-card");card.dataset.tone=row.status==="danger"?"bad":"warn";
        const link=row.connection;
        card.append(node("strong",row.ap_name||"이름 미확인"));
        const compact=root.dataset.compactList==="true";
        const observed=compact?node("div",null,"operator-noc-row-observed"):card;
        const nextSteps=compact?node("div",null,"operator-noc-row-next"):card;
        if(compact)card.append(observed,nextSteps);
        if(row.review){
          const labels={impact:"서비스 영향 확인",down:"AP 끊김",hang:"통신 정지 의심(Hang)",repeat:"반복 연결",rf_danger:"RF 위험",rf_watch:"RF 연속 주의"};
          const next={impact:"현장 조치 확인",down:"AP 전원과 포트 확인",hang:"서비스 영향 확인",repeat:"최근 연결 이력 확인",rf_danger:"RF 근거 검토",rf_watch:"추가 관측 확인"};
          const kind=row.review.representative;
          if(["impact","down","rf_danger"].includes(kind))card.dataset.tone="bad";
          observed.append(node("span",(row.controller||"WLC 미확인")+" · "+row.review.reasons.map(reason=>labels[reason.kind]).filter(Boolean).join(" · ")));
          for(const reason of row.review.reasons){
            const name=labels[reason.kind]||"근거";
            if(reason.kind==="impact"){
              observed.append(node("small",name+" · 영향 확인 "+time(reason.impact_at)));
            }else if(Number.isSafeInteger(reason.first_at)||Number.isSafeInteger(reason.last_at)){
              const elapsed=Number.isSafeInteger(reason.observed_seconds)&&reason.observed_seconds>=0?
                (reason.onset_unconfirmed===true?" · 최소 관측 경과 ":" · 관측 경과 ")+measure(Math.floor(reason.observed_seconds/60),"분")+" "+measure(reason.observed_seconds%60,"초"):
                " · 관측 기간 미확인";
              observed.append(node("small",name+" · 최초 "+time(reason.first_at)+" · 최근 "+time(reason.last_at)+elapsed));
            }
          }
          const client=row.operator_reading;
          observed.append(node("span","연결 단말 수 "+(Number.isSafeInteger(client?.total_clients)?client.total_clients+"대":"미측정")));
          nextSteps.append(node("span","다음 점검: "+(next[kind]||"근거 확인")));
          for(const event of row.cases||[])nextSteps.append(node("small",(event.id||"사건 번호 미확인")+" · "+
            ({action_needed:"조치 필요",working:"조치 중",recovery_pending:"복구 확인 대기",held:"보류"}[event.workflow?.stage]||"상태 미확인")+
            " · "+(event.assignee||(event.workflow?.assignee_state==="unassigned"?"미배정":"담당 미확인"))));
          if(actions.openNocCase)for(const event of row.cases||[])
            nextSteps.append(button("사건 원본 보기",ev=>actions.openNocCase(event,ev.currentTarget),"noc-row-case:"+event.source+":"+event.id));
          if(!row.cases?.length)nextSteps.append(node("small","사건 미등록"));
          if(!row.ledger_only&&actions.openNocAp&&operatorApToken(row.id))
            nextSteps.append(button("AP 요약 보기",event=>actions.openNocAp({id:row.id,controller:row.controller},event.currentTarget),"noc-review:"+row.id));
          const connectionRef=row.ledger_ref||row.review_connection_ref;
          if(connectionRef&&actions.loadNocConnection){
            const detail=node("details"),pane=node("div");detail.append(node("summary","최근 24시간 연결 이력"),pane);
            detail.addEventListener("toggle",()=>{if(detail.open&&!pane.dataset.loaded)actions.loadNocConnection(pane,{ref:connectionRef,controller:row.controller});});
            card.append(detail);
          }
        }
        if(link){
          const labels={disconnected:"AP 끊김",checking:"연결 확인 중",unavailable:"연결 확인 불가",connected:"최근 반복 연결"};
          const next={disconnected:"AP 전원과 포트 확인",checking:"다음 수집 결과 확인",
            unavailable:"수집 상태 확인 (끊김 아님)",connected:"최근 연결 이력 확인"};
          if(link.state==="disconnected")card.dataset.tone="bad";
          observed.append(node("span",labels[link.state]+" · "+link.controller+
            (Number.isSafeInteger(link.down_since)?" · "+time(link.down_since):"")));
          nextSteps.append(node("span","다음 조치: "+next[link.state]));
          if(actions.loadNocConnection){
            const key=JSON.stringify([actions.nocHistoryScope,link.controller,link.ref]);
            card.awqmRowKey="noc-connection:"+key;
            const retained=actions.retainNocHistory?.(key);
            if(retained)card.append(retained);
            else{
              const history=node("details"), pane=node("div");
              history.dataset.nocConnectionHistory="";
              history.awqmRowKey=key;
              const heading=node("summary","최근 24시간 연결 이력");
              heading.dataset.focusKey="noc-history:"+key;
              history.append(heading,pane);
              history.addEventListener("toggle",()=>{
                if(history.open&&!pane.dataset.loaded)actions.loadNocConnection(pane,link);
              });
              card.append(history);
            }
          }
        }
        if(row.hang){
          observed.append(node("span","통신 정지 의심(Hang) · "+row.hang.controller+" · 최근 근거 "+time(row.hang.observed_at)));
          nextSteps.append(node("span","다음 조치: AP의 서비스 영향 확인"));
          if(actions.openNocHang&&operatorApToken(row.hang.incident_id)){
            const target=row.hang.incident_id;
            nextSteps.append(button("Hang 근거 보기",event=>actions.openNocHang(target,event.currentTarget),
              "noc-hang:"+target));
          }
        }
        if(row.status==="danger"||row.status==="watch"){
          observed.append(node("span",(row.status==="danger"?"위험":"주의")+" 참고 · "+(row.band||"대역 미확인")+" / CH "+measure(row.channel)),
            node("span","채널 사용 "+metric(row.utilization)+" · 간섭 "+metric(row.interference)),
            node("span","연결 단말 수 "+clientsText(row.clients)));
          nextSteps.append(node("span","RF 다음 조치: 서비스 영향 확인"));
          const ref=row.ap_summary_ref;
          if(actions.openNocAp&&operatorApToken(ref?.id)&&typeof ref.controller==="string"&&ref.controller.length>0&&ref.controller.length<=128){
            nextSteps.append(button("AP 요약 보기",event=>actions.openNocAp(ref,event.currentTarget),
              "noc-ap-summary:"+ref.id+":"+ref.controller));
          }
        }
        const current=Date.now()/1000;
        const evidence=Array.isArray(row.radio_evidence)?row.radio_evidence.filter(r=>
          r&&Number.isFinite(r.observed_at)&&0<=current-r.observed_at&&current-r.observed_at<180):[];
        if(evidence.length){
          const detail=node("details"), radios=node("ul");
          detail.append(node("summary","Radio 관측 근거 "+evidence.length+"건"));
          for(const item of evidence){
            radios.append(node("li",(item.status==="danger"?"위험":"주의")+" 참고 · "+
              (item.band||"대역 미확인")+" / CH "+measure(item.channel)+
              " · 사용 "+metric(item.utilization)+" · 간섭 "+metric(item.interference)+
              " · 관측 "+time(item.observed_at)));
          }
          detail.append(radios);
          if(row.radio_evidence_omitted>0)detail.append(node("small","추가 관측은 기존 RF 상세에서 확인하세요."));
          card.append(detail);
        }
        list.append(card);
      }
      root.append(list);
    }
    const footer=node("div",null,"operator-noc-footer");
    footer.append(node("span",f.listed?"표시한 확인 대상 "+measure(f.listed)+"건"+(f.pages>1?" · 페이지당 12건 표시":""):""));
    if(f.outsideRows>0)footer.append(node("span","연결 기록 "+f.outsideRows+"건은 관제 상세에서 확인하세요."));
    if (f.pages<=1){ root.append(footer); return root; }
    const controls=node("div",null,"operator-noc-controls");
    const prevBtn=button("이전",()=>actions.prevNocPage?.(),"noc-prev");
    prevBtn.disabled=f.pages<=1||f.page<=0;
    const nextBtn=button("다음",()=>actions.nextNocPage?.(),"noc-next");
    nextBtn.disabled=f.pages<=1||f.page>=f.pages-1;
    const pageLabel=node("span",(f.page+1)+" / "+f.pages+" 페이지","operator-noc-page");
    const autoOn=Boolean(actions.nocAutoTurn?.());
    const autoBtn=button(autoOn?"자동 넘김 끄기":"자동 넘김 켜기",()=>actions.toggleNocAutoTurn?.(),"noc-auto-turn");
    autoBtn.setAttribute("aria-pressed",String(autoOn));
    autoBtn.disabled=f.pages<=1;
    const intervalSel=node("select",null,"operator-noc-interval");
    intervalSel.setAttribute("aria-label","자동 넘김 간격");
    intervalSel.disabled=f.pages<=1;
    for(const [ms,text] of [[15000,"15초"],[30000,"30초"]]){
      const opt=document.createElement("option");
      opt.value=String(ms);opt.textContent=text;
      if(Number(actions.nocAutoIntervalMs?.()||15000)===ms)opt.selected=true;
      intervalSel.append(opt);
    }
    intervalSel.addEventListener("change",()=>actions.setNocAutoInterval?.(Number(intervalSel.value)));
    controls.append(prevBtn,pageLabel,nextBtn,autoBtn,intervalSel);
    footer.append(controls);
    root.append(footer);
    return root;
  }
  function renderKioskSummary(parent,screen,data){
    const heading=screen==="wlc"?"WLC 수집 현황":"클러스터 RF 요약";
    const panel=node("section",null,"operator-noc kiosk-summary"), signal=node("div",null,"operator-noc-signal");
    signal.append(node("h3",heading));
    panel.append(signal);parent.replaceChildren(panel);
    const f=operatorNocFrame(data,false,0);
    if(f.at===null||f.state==="stale"||f.state==="unknown"){
      signal.append(node("p","최신 관측을 확인할 수 없습니다."));
      return;
    }
    signal.append(node("p","화면 데이터 갱신 시각 "+time(f.at)+" · 실제 장애 판정 아님"));
    const list=node("ul",null,"operator-noc-cards");
    if(screen==="wlc"){
      for(const row of (data.controllers||[]).filter(row=>row.matches_filter!==false).slice(0,12)){
        const state=cardState(row,data);
        const card=node("li",null,"operator-noc-card");card.dataset.tone=state.tone;
        card.append(node("strong",row.hostname||row.id),node("span",state.text));
        list.append(card);
      }
    }else{
      for(const group of (data.rf_clusters?.groups||[]).slice(0,12)){
        const card=node("li",null,"operator-noc-card");
        card.append(node("strong",group.label||group.confirmed_label||"RF 클러스터"),
          node("span","관측 WLC "+measure(group.observed_members)+" / "+measure(group.confirmed_members)),
          node("span","최대 사용률 "+measure(group.current?.utilization?.value,"%")+" · 관측 "+time(group.current?.utilization?.at)));
        list.append(card);
      }
    }
    if(list.childElementCount)panel.append(list);
    else signal.append(node("small","선택 범위에서 확인된 자료가 없습니다."));
  }
  function operatorNotificationTracker() {
    const token=value=>typeof value==="string"&&/^[a-f0-9]{32}$/.test(value);
    let baseline=null, cooldown=new Map();
    return {
      reset(dropCooldown=false){baseline=null;if(dropCooldown)cooldown.clear();},
      read(frame,scope,now=Date.now()){
        const rows=frame?.samples,ids=frame?.danger;
        if(!Array.isArray(rows)||!rows.length||rows.length>64||!Array.isArray(ids)||ids.length>128||
          !ids.every(token)||!rows.every(row=>Array.isArray(row)&&row.length===2&&token(row[0])&&
            Number.isSafeInteger(row[1])&&row[1]>0)){
          baseline=null;return [];
        }
        const samples=new Map(rows), danger=new Set(ids), next={scope,samples,danger};
        if(samples.size!==rows.length){baseline=null;return [];}
        if(baseline?.scope!==scope||samples.size!==baseline.samples.size||
           [...samples.keys()].some(key=>!baseline.samples.has(key))){
          baseline=next;return [];
        }
        if([...samples].some(([key,stamp])=>stamp<baseline.samples.get(key))||
           ![...samples].some(([key,stamp])=>stamp>baseline.samples.get(key)))return [];
        for(const [id,until] of cooldown)if(until<=now)cooldown.delete(id);
        const added=[...danger].filter(id=>!baseline.danger.has(id)&&!cooldown.has(id));
        baseline=next;
        // Bounded process memory; drop the oldest cooldowns first.
        for(const id of added)cooldown.set(id,now+300000);
        while(cooldown.size>512)cooldown.delete(cooldown.keys().next().value);
        return added;
      },
    };
  }
  function operatorTabState(data, collection, now=Date.now()/1000) {
    if(collection?.issues?.some(issue=>issue.reconnecting===false))
      return {title:"[수집 연결 끊김] AWQM",tone:"bad"};
    const unknown={title:"AWQM · 관측 확인 중",tone:"unknown"};
    if(!data||!Number.isFinite(data.published_at)||!Number.isFinite(now)||
       now<data.published_at||now-data.published_at>20)return unknown;
    const summary=operatorOverview(data);
    if(summary.danger>0)return {title:"("+summary.danger+") 위험 참고 · AWQM",tone:"bad"};
    if(summary.watch>0)return {title:"("+summary.watch+") 주의 참고 · AWQM",tone:"warn"};
    if(summary.state==="clear")return {title:"AWQM",tone:"good"};
    return unknown;
  }
  function operatorDailyReport(data,now=Math.floor(Date.now()/1000)){
    const day=data?.day_start;
    if(!Number.isSafeInteger(day)||!Number.isFinite(now)||(day+32400)%86400!==0||
       now<day||now>=day+86400||!Array.isArray(data.hours)||data.hours.length!==24||
       !data.hours.every((row,h)=>row?.hour===h&&row.start===day+h*3600))return null;
    let known=0,flagged=0,missing=0,excluded=0,peak=null;
    const count=n=>Number.isSafeInteger(n)&&n>=0;
    const hours=data.hours.map(({hour,start,state,measured,danger,watch})=>{
      if(state==="excluded"){excluded++;return {hour,start,state,measured:null,danger:null,watch:null};}
      if(start>now)return {hour,start,state:"future",measured:null,danger:null,watch:null};
      if(state==="observed"&&count(measured)&&measured>0&&count(danger)&&count(watch)&&danger+watch<=measured){
        known++;
        if(danger||watch){
          flagged++;
          if(!peak||danger>peak.danger||(danger===peak.danger&&watch>peak.watch))peak={hour,start,danger,watch,measured};
        }
        return {hour,start,state,measured,danger,watch};
      }
      missing++;
      return {hour,start,state:state==="capacity"?"capacity":"unknown",measured:null,danger:null,watch:null};
    });
    return {day,known,flagged,missing,excluded,peak,hours};
  }
  function operatorDailyPeakBadge(data,now=Math.floor(Date.now()/1000),selectPeak,selectClientPeak){
    const day=data?.day_start;
    if(!Number.isSafeInteger(day)||(day+32400)%86400!==0||now<day||now>=day+86400)return null;
    const box=node("p",null,"operator-daily-peaks obs-note");
    const at=t=>Number.isSafeInteger(t)&&t>=day&&t<=now&&t<day+86400;
    const client=data.peak_clients, rf=data.peak_utilization;
    const observedClients=Number.isSafeInteger(client?.clients)&&client.clients>=0&&
      at(client.at)&&at(client.newest_at)&&client.newest_at>=client.at&&client.newest_at-client.at<=45;
    const observedRF=Number.isFinite(rf?.utilization)&&rf.utilization>=0&&rf.utilization<=100&&at(rf.at)&&
      ["2.4GHz","5GHz","6GHz"].includes(rf.band)&&typeof rf.ap_name==="string"&&rf.ap_name.trim().length>0;
    const clientText=observedClients?number.format(client.clients)+"대 · "+operatorAbsoluteKst(client.at)+
      (client.newest_at!==client.at?" ~ "+operatorAbsoluteKst(client.newest_at):""):
      data.peak_clients_scope_unsupported===true?"이 필터 범위에서는 집계 불가":"미측정";
    const rfText=observedRF?pct(rf.utilization)+" · "+rf.ap_name.slice(0,128)+" · "+rf.band+
      " · "+operatorAbsoluteKst(rf.at):"미측정";
    box.append(node("strong","오늘 고유 단말 최대 "),document.createTextNode(clientText+" / "),
      node("strong","오늘 최고 채널 사용률 "),document.createTextNode(rfText+" (원인 미확정)"));
    if(observedClients&&Number.isSafeInteger(client.controllers)&&client.controllers>0&&
       client.controllers<=64&&typeof selectClientPeak==="function"){
      box.append(document.createTextNode(" "),button("최다 단말 전후 30분",()=>selectClientPeak({
        day,at:client.at,clients:client.clients,controllers:client.controllers,
      })));
    }
    const focus=rf?.focus;
    if(observedRF&&typeof selectPeak==="function"&&operatorApToken(focus?.radio)&&focus.at===rf.at&&
       typeof focus.controller==="string"&&/^[A-Za-z0-9_.-]{1,64}$/.test(focus.controller)){
      box.append(document.createTextNode(" "),button("최고 사용률 전후 30분",()=>selectPeak({
        radio:focus.radio,controller:focus.controller,at:focus.at,band:rf.band,day,
      })));
    }
    return box;
  }
  function operatorHourlyStrip(data, selectHour, selectPeak, selectClientPeak) {
    const box = panel("오늘 시간대별 무선 혼잡도 (KST)");
    box.classList.add("operator-hourly");
    box.awqmRowKey="operator-hourly-panel";
    const basis = "프로그램 실행 이후의 관측입니다. 빈 칸은 미측정, 점선은 미래 시간입니다. 색은 기준선을 넘은 AP 수를 나타내며 실제 장애 건수는 아닙니다.";
    const hours = data?.hours;
    if (!Array.isArray(hours) || hours.length !== 24 || !Number.isSafeInteger(data.day_start) ||
        !hours.every((sample, h) => sample?.hour === h && sample.start === data.day_start + h*3600)) {
      box.append(node("p", data?.message || "시간대별 RF 참고 관측을 확인 중입니다."));
      return box;
    }
    const strip = node("div", null, "operator-hourly-strip");
    strip.awqmRowKey="operator-hourly-grid";
    strip.setAttribute("role","group");
    strip.setAttribute("aria-label","00시부터 23시 시간대 선택");
    const labels = node("div", null, "operator-hourly-labels");
    labels.awqmRowKey="operator-hourly-labels";
    for (const row of hours) {
      const label=String(row.hour).padStart(2,"0")+"시";
      const observed=row.state==="observed" && [row.watch,row.danger,row.measured].every(n=>Number.isSafeInteger(n)&&n>=0) &&
        row.watch+row.danger<=row.measured && row.measured>0;
      const text=observed
        ? label+": 위험 "+row.danger+"대 · 주의 "+row.watch+"대 (측정 "+row.measured+"대)"
        : label+": "+({future:"아직 지나지 않은 시간",capacity:"관측 한도 초과",excluded:"업무시간 집계 제외"}[row.state]||"관측 미확인");
      const tone=!observed?"unknown":row.danger>0?"danger":row.watch>=3?"watch":row.watch>0?"light":"clear";
      const cell=button("",()=>selectHour(row.start),"operator-hour-"+row.hour);
      cell.dataset.tone=tone;
      cell.title=text;
      cell.setAttribute("aria-label",text);
      cell.disabled=row.state==="future"||row.state==="excluded";
      // Vary fill intensity within a risk level without encoding data as HTML.
      if(tone==="danger"||tone==="watch") cell.style.setProperty("--hour-alpha",
        String(Math.min(1,tone==="danger"?.60+row.danger*.10:.55+row.watch*.06)));
      strip.append(cell);
      labels.append(node("span",[0,6,12,18,23].includes(row.hour)?label:""));
    }
    labels.setAttribute("aria-hidden","true");
    const dailyPeaks=operatorDailyPeakBadge(data,Math.floor(Date.now()/1000),selectPeak,selectClientPeak);
    if(dailyPeaks)box.append(dailyPeaks);
    box.append(strip,labels,node("p",basis,"obs-note"));
    return box;
  }
  function operatorQuietSummary(data, limited, suspended=false, now=Date.now()/1000){
    const evidence=data?.operator_quiet;
    if(!evidence||suspended||operatorOverview(data,limited).state!=="clear"||data.controllers_truncated||
      !Number.isFinite(now)||!Number.isSafeInteger(evidence.verified_at)||
      evidence.verified_at<=0||evidence.verified_at>data.published_at||data.published_at>now||
      now-data.published_at>20||now-evidence.verified_at>180||
      !Number.isSafeInteger(evidence.recoveries)||evidence.recoveries<0)return null;
    const expected=data.expected_controllers;
    const statement=evidence.recoveries
      ?"모든 WLC("+expected+"/"+expected+") 최신 관측 기준 이내 · 최근 1시간 내 기준선 복귀 "+evidence.recoveries+"건"
      :"모든 WLC("+expected+"/"+expected+") 수집 확인 · 최근 1시간 동안 관측된 위험 없음";
    return statement+" · 마지막 공통 확인 "+time(evidence.verified_at);
  }
  function integratedOverviewLine(data,summary,limited){
    const line=node("p",null,"obs-note");
    line.dataset.operatorIntegratedOverview="true";
    line.setAttribute("aria-label","통합 현황 요약");
    const source=data.operator_integrated_summary;
    const count=value=>Number.isSafeInteger(value)&&value>=0?number.format(value):"미확인";
    const published=data.published_at, now=Date.now()/1000;
    const live=data.available===true&&data.paused===false&&Number.isSafeInteger(published)&&
      published<=now&&now-published<=20;
    function add(label,text,observed=false,deadline=published+20){
      if(line.childElementCount)line.append(document.createTextNode(" · "));
      const part=node("span"), value=node("strong",observed&&!live?"미확인":text);
      if(observed&&live&&Number.isFinite(deadline))value.dataset.overviewLiveUntil=String(deadline);
      part.append(document.createTextNode(label+" "),value);
      line.append(part);
    }
    const ap=source?.ap;
    add(limited?"선택 WLC":"등록 WLC",count(source?.wlc));
    const verifiedAp=Number.isSafeInteger(ap?.observed_at)&&ap.observed_at>0
      &&ap.observed_at<=published&&now-ap.observed_at<=660;
    add("AP 인벤토리",verifiedAp?count(ap.total)+" (Up "+count(ap.up)+" / Down "+count(ap.down)+
      (ap.unknown>0?" / 미확인 "+count(ap.unknown):"")+")":"미확인",
      true, verifiedAp?Math.min(ap.observed_at+660,published+20):published+20);
    add("고유 단말",count(source?.clients),true);
    const partial=summary.coverage==="partial"?"(일부)":"";
    add("주의 Radio"+partial,count(summary.watch),true);
    add("혼잡·위험 Radio"+partial,count(summary.danger),true);
    line.title="AP는 확인된 WLC 인벤토리 기준이며 AP-505를 제외합니다. RF 건수와 단말 수의 집계 기준은 다릅니다.";
    return line;
  }

  function wlcCoverage(data, actions) {
    const summary=operatorOverview(data,actions.limited);
    const line=node("div",null,"wlc-coverage");
    line.setAttribute("aria-label","WLC 관측 범위");
    line.dataset.state=summary.state;
    const {observed,expected}=summary;
    const known=observed!=null&&expected!=null&&observed<=expected;
    const text=known?"관측 "+observed+"/"+expected+(observed<expected?" · "+(expected-observed)+"대 미확인":"")
                    :"관측 미확인"+(expected==null?"":" / 대상 "+expected+"대");
    const samples=(data.radio_observation?.controllers?.items||[])
      .map(row=>row.last_radio_success_at).filter(at=>Number.isFinite(at)&&at>0&&at<=Date.now()/1000);
    const excluded=data.rf_candidates?(data.rf_candidates.maintenance_excluded??0):null;
    line.append(node("strong",text),
      node("span","화면 데이터 갱신 시각 "+time(data.published_at)+" · 마지막 관측 "+(samples.length?time(Math.max(...samples)):"미확인")),
      node("span","점검 제외 "+(Number.isSafeInteger(excluded)?excluded+"대":"미확인")),
    );
    // Distinguish the published inventory from live RF measurements. Keep
    // the per-radio trend expandable without duplicating the candidate list.
    const source=node("details",null,"wlc-coverage-detail");
    source.append(node("summary","집계 기준과 Radio 추세"),integratedOverviewLine(data,summary,actions.limited));
    if(summary.state==="partial"||summary.state==="unknown")
      source.append(node("p","미관측 범위가 있어 전체 정상 여부를 판단할 수 없습니다.","obs-note"));
    const quiet=operatorQuietSummary(data,actions.limited);
    if(quiet)source.append(node("p",quiet,"operator-quiet-summary"));
    if(actions.miniTrend)for(const row of summary.items){
      const trend=node("div");
      trend.awqmRowKey=row.id;
      trend.append(node("span",[row.ap_name,row.controller,row.band].filter(Boolean).join(" · ")),actions.miniTrend(row));
      source.append(trend);
    }
    source.append(button("Radio 전체 목록 보기",()=>actions.kpi("radios"),"operator-radio-all"));
    line.append(source);
    return line;
  }
  const overviewHistoryDecks = new WeakMap();
  function boardTrendGrid(data,actions,explicit=false){
    const grid=node("div",null,"ui-panels");
    // UI-005: RF 품질 추세 removed from Overview; keep band & channel Radio distributions.
    grid.append(distribution("대역별 Radio 분포",data.rf?.bands,r=>r.band||"대역 미확인"));
    const channels=distribution("채널별 Radio 분포",data.rf?.channels,r=>(r.band||"대역 미확인")+" · "+(r.channel??"채널 미확인"));
    if(data.rf?.channels_truncated)channels.append(node("small","관측 수가 많은 채널부터 조회 상한까지 표시합니다."));
    grid.append(channels);
    return grid;
  }
  function rfDistribution(data,actions) {
    const host=node("section"), table=node("table"), wrap=node("div",null,"table-wrap");
    const head=table.createTHead().insertRow(), body=table.createTBody();
    const rows=data.rf?.distribution||[];
    const total=Math.max(1,...rows.map(row=>row.count));
    for(const label of ["대역 · 채널","Radio 수","식별된 AP 수","평균 채널 사용률","유효 표본","마지막 관측 (KST)"])
      head.append(node("th",label));
    for(const row of rows){
      const tr=body.insertRow();
      const label=(row.band||"미확인")+" · "+(row.channel??"전체");
      const name=node("th",label);name.scope="row";tr.append(name);
      const count=tr.insertCell();
      const ns="http://www.w3.org/2000/svg";
      const bar=document.createElementNS(ns,"svg"), value=document.createElementNS(ns,"rect");
      bar.setAttribute("width","72");bar.setAttribute("height","9");bar.setAttribute("aria-hidden","true");
      value.setAttribute("width",String(72*row.count/total));value.setAttribute("height","9");
      value.setAttribute("fill","currentColor");bar.append(value);count.append(bar," ",String(row.count));
      tr.append(node("td",row.identified_aps+"대"+(row.unidentified_radios?" · 식별 불가 Radio "+row.unidentified_radios+"개":"")),
        node("td",Number.isFinite(row.mean_utilization)?row.mean_utilization+"%":"미측정"),
        node("td",row.valid_utilization+"/"+row.count),node("td",operatorAbsoluteKst(row.observed_at)));
    }
    table.createCaption().textContent="최근 유효 관측 · 동일 AP의 여러 Radio는 대역·채널별로 한 대로 계산합니다.";
    wrap.tabIndex=0;wrap.append(table);
    host.append(boardTrendGrid(data,actions,true));
    if(rows.length)host.append(wrap);
    return host;
  }
  function overviewHistoryDeck(parent,data,actions){
    let state=overviewHistoryDecks.get(parent);
    if(!state||state.scope!==actions.historyScope){
      state?.dispose?.();
      const panel=node("details",null,"ui-collapsible-panel");
      panel.id="operator-overview-history";
      const body=node("div"), summary=node("summary","RF 이력·분포 보기");
      summary.dataset.focusKey="operator-overview-history";
      panel.append(summary,body);
      state={panel,body,scope:actions.historyScope,key:"hourly",populate:null,dispose:null};
      overviewHistoryDecks.set(parent,state);
      panel.addEventListener("toggle",()=>{
        if(!panel.isConnected||overviewHistoryDecks.get(parent)!==state)return;
        if(!panel.open){state.dispose?.();body.replaceChildren();return;}
        if(!body.hasChildNodes())state.populate();
      });
      panel.selectHistory=key=>{
        state.key=key;
        if(!panel.open)panel.open=true;
        else state.populate();
      };
    }
    // Retain the live deck across routine board updates, never prefetch hidden tabs.
    state.data=data;
    state.actions=actions;
    state.populate=()=>{
      const tabs=node("div",null,"panel-tools rf-history-tabs");
      tabs.setAttribute("role","tablist");tabs.setAttribute("aria-label","RF 이력과 분포");
      const output=node("div");output.id="rf-history-content";output.setAttribute("role","tabpanel");
      const options=[["hourly","시간대·구역 히트맵"],["distribution","대역·채널 분포"],["weekly","7일·반복 혼잡 Top 5"]];
      const activate=(key,focus)=>{
        const {data,actions}=state;
        state.dispose?.();
        state.key=key;
        for(const tab of tabs.children){
          const active=tab.id==="rf-tab-"+key;
          tab.setAttribute("aria-selected",String(active));tab.tabIndex=active?0:-1;
          if(active&&focus)tab.focus();
        }
        const scope=actions.controllerFilter||data.scope?.cluster_group||"현재 선택 범위";
        output.setAttribute("aria-labelledby","rf-tab-"+key);
        output.replaceChildren(node("p",scope+" · 조회 "+operatorAbsoluteKst(Math.floor(Date.now()/1000))+" · KST","obs-note"));
        if(key==="distribution"){output.append(rfDistribution(data,actions));return;}
        if(key==="weekly"){
          const section=node("section",null,"panel v15-cluster-rf-section");
          section.id="overview-rf-cluster-section";
          section.append(node("h4","클러스터 RF 분석"),node("p","주간 혼잡은 2.4 GHz와 5 GHz의 유효 관측을 비교합니다.","obs-note"));
          const host=node("div");section.append(host);output.append(section);
          actions.rfClusterPanel?.(host);
          return;
        }
        if(actions.hourly)output.append(actions.hourly());
        const opts={controller:actions.controllerFilter||"",band:actions.overviewBand||"5GHz",
          observationScope:data.observation_scope,onOpenComparison:actions.openComparison};
        for(const draw of [window.AwqmV15Panels?.hourlyRfPanel,window.AwqmV15Panels?.areaHeatmapPanel])
          if(draw)output.append(draw(opts));
      };
      state.dispose=()=>{
        if(state.key==="hourly")actions.clearHourly?.();
        if(state.key==="weekly")actions.clearWeekly?.();
        output.replaceChildren();
      };
      options.forEach(([key,label],index)=>{
        const tab=button(label,()=>{if(state.key!==key)activate(key,true);},"rf-tab-"+key);
        tab.id="rf-tab-"+key;tab.setAttribute("role","tab");tab.setAttribute("aria-controls",output.id);
        tab.onkeydown=ev=>{
          const to={ArrowLeft:(index+2)%3,ArrowRight:(index+1)%3,Home:0,End:2}[ev.key];
          if(Number.isInteger(to)){ev.preventDefault();activate(options[to][0],true);}
        };
        tabs.append(tab);
      });
      state.body.replaceChildren(tabs,output);
      activate(state.key,false);
    };
    return state.panel;
  }
  function renderView(parent,v,data,actions) {
    const stateRoot=actions.stateRoot||parent;
    parent.replaceChildren();
    if(v==="noc" && !actions.nocDetailed()){parent.append(operatorNocPanel(data,actions));return;}
    const overview=v==="overview";
    const region=(key,label)=>{
      const section=node("section",null,"overview-region");
      section.dataset.overviewRegion=key;
      section.setAttribute("aria-label",label);
      return section;
    };
    const summary=overview?region("summary","운영 요약"):parent;
    const wlcs=overview?region("wlc","WLC 상태"):parent;
    const historyRegion=overview?region("history","RF 이력 및 분포"):parent;
    if(overview){
      // UI-003~005 & UI-011: Fixed 3-region layout (관측 요약 / WLC 구성 현황 / RF 이력·분포 보기).
      parent.append(summary,wlcs,historyRegion);
    }
    const k=data.kpis || {};
    const header = node("div",null,"panel-heading"), right=node("div",null,"panel-tools");
    header.append(node("h3",v==="noc"?"수집 및 무선 관측":"관측 요약"),right);
    const coverage=overview?data.service_coverage:null;
    if(coverage){
      // Radio samples and dashboard publications have independent clocks.
      const observed=operatorAbsoluteKst(coverage.last_observed_at);
      const due=operatorAbsoluteKst(coverage.next_due_at);
      if(observed)right.append(node("small","AP·Radio 최근 수집 "+observed));
      if(due)right.append(node("small",(observed?"":"AP·Radio ")+"다음 수집 예정 "+due));
    }
    if(v==="noc") {
      const b=button(document.fullscreenElement?"전체 화면 종료":"전체 화면", async()=>{
        try {
          if(document.fullscreenElement) await document.exitFullscreen();
          else await document.querySelector(".workspace-body").requestFullscreen();
        } catch {actions.notify("이 창에서는 전체 화면을 사용할 수 없습니다.");}
      },"fullscreen");
      right.append(button(actions.paused()?"화면 갱신 재개":"화면 갱신 일시 중지",actions.togglePause,"pause"),b);
    }
    summary.append(header);
    const kpis=node("div",null,"kpis ui-kpis");
    const wlcCaption=actions.limited?"선택 범위의 출처":
      coverage?.expected>0?"Radio 관측 "+measure(coverage.observed)+"/"+measure(coverage.expected)+" WLC":
      "동시 관측 "+measure(data.coherent_controllers)+" / 등록 "+measure(data.expected_controllers);
    const pubStatus=data.radio_observation?.publication?.status;
    const radioCaption=k.radios==null && pubStatus && pubStatus!=="ok" ? (radioObsLabels[pubStatus] || "확인 불가") : "필터 범위";
    kpis.append(kpi(actions.limited?"조건 일치 WLC":"등록 WLC",k.wlcs,wlcCaption),
      serviceKpi("서비스 AP",k.aps,"확인된 서비스 물리 AP",coverage),serviceKpi("서비스 Radio",k.radios,radioCaption,coverage),
      clientCountKpi(k, data.client_count),attentionKpi(k, data.radio_attention, data.rf_candidates));
    const routes = ["wlc","ap","radios","client","incidents"];
    Array.from(kpis.children).forEach((item,i) => {
      item.dataset.focusKey = "kpi-" + routes[i];
      item.addEventListener("click",()=>actions.kpi(routes[i]==="incidents"&&data.rf_candidates?"suspected-ap":routes[i]));
    });
    if(overview){
      const {observed,expected}=operatorOverview(data,actions.limited);
      const known=expected>0&&observed!=null&&observed<=expected;
      const partial=known&&observed<expected;
      const coverageText=partial?(expected-observed)+"대 최신 자료 확인 필요":known?"최근 수집 내역 보기":
        expected===0?"WLC 등록하기":"마지막 수집 확인";
      const collection=kpi("WLC 수집 상태",known?observed+" / "+expected+"대":expected===0?"미등록":"미확인",
        coverageText,partial?"warn":known?"good":"",true);
      const review=kpi("확인 필요 AP","조회 중","AP 상태 보기","",true);
      review.title="연결 끊김, 통신 정지 의심, 반복 끊김 또는 무선 품질 이상 등으로 확인이 필요한 AP입니다.";
      const status=node("div",null,"status-cards");
      for(const [card,key,open] of [[collection,"collection",actions.collectionDetail],
        [review,"quality",actions.openReviewAps]]){
        card.dataset.focusKey="overview-"+key;
        card.addEventListener("click",open);
        status.append(card);
      }
      summary.append(status);
      const preview=node("section",null,"overview-review-preview");
      preview.id="overview-review-preview";
      preview.setAttribute("aria-label","먼저 확인할 AP");
      preview.hidden=true;
      summary.append(preview);
      actions.overviewApSummary?.(review,preview);
      kpis.lastElementChild.remove();
      kpis.classList.add("inventory-summary");
    }
    summary.append(kpis);
    if(!data.available) {
      const reason = data.radio_observation?.publication?.reason;
      const statusText = pubStatus === "storage_failed"
        ? "진단 DB 저장 실패로 최신 게시를 제공할 수 없습니다. 이전 저장 이력의 관측 시각을 확인하세요. (실제 무선·장비 장애 판정 아님)"
        : "최근 게시를 확인할 수 없습니다" + (reason ? " (" + radioReasonLabel(reason) + ")" : "") + ". 표시된 이력의 관측 시각을 확인하세요. (실제 무선·장비 장애 판정 아님)";
      summary.append(node("p",statusText,"notice"));
    }
    const cards=controllers(data,actions.controller,actions.navigate,{noc:v==="noc",expanded:actions.expandedLoad,collapsedGroups:actions.collapsedWlcGroups,diagnostics:actions.diagnosticsFor,managementOverview:v==="overview",mmRoleHistory:actions.mmRoleHistory});
    if(overview)cards.firstElementChild.after(wlcCoverage(data,actions));
    wlcs.append(cards);
    if(overview){
      const deck=overviewHistoryDeck(stateRoot,data,actions);
      deck.dataset.overviewSection="history";
      historyRegion.append(actions.retainSection?actions.retainSection(deck):deck);
    }else{
      const rfBox=rfClusterSummaryPanel(data.rf_clusters,v,actions);
      if(rfBox)parent.append(rfBox);
      parent.append(riskTable(data.attention,actions,data.radio_attention,data.rf_candidates,data.controllers));
      parent.append(boardTrendGrid(data,actions));
    }
    storage(data.storage);
  }
  function captureEvidence(info, callback) {
    const box=panel("근거 시점의 CLI 원문");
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
    return {
      controllerGroups, controllerDetail, controllerSnapshot, controllers, observedRole,
      desktop, localResponse, offlineResponse, offlineCreateResponse, inspectDesktopResponse, assertDesktopRunning, trackDesktopWrite, desktopSaveUncertain, wlcMetadataBackup, guardRead, detailHref, reportLink, renderView, operatorOverview, operatorQuietSummary, operatorNocFrame, renderKioskSummary, operatorViewPrefs, operatorViewPrefsKey, operatorScreenResetPrefs, operatorOverviewLayout, operatorDailyReport, operatorThresholdAudit, operatorReferenceThresholds, operatorApToken, operatorApNote, operatorApNotes, operatorRecentAps, operatorFieldValue, operatorApComparisonSnapshot, operatorApComparisonWorse, operatorSelectedApCsv, operatorMarkRanges, operatorApMarkRanges, operatorChangedRows, operatorShareFragment, operatorReadShare, operatorPrivateBookmarkKey, operatorPrivateBookmarkRef, operatorResolvePrivateBookmark, operatorPrivateBookmarkFragment, operatorReadPrivateBookmark, operatorFilterPresetName, operatorFilterPresets, operatorRoute, operatorViewStart, operatorHourlyStrip, operatorNotificationTracker, operatorTabState, operatorCollectionStatus, operatorBrowserLink, operatorDisplayFreshness, operatorShareText, operatorIncidentLine, operatorPngButton, operatorPngLabel, operatorAbsoluteKst, maintenanceDeadline, activeMaintenance, operatorRadioBrief, incidentObservationDuration, operatorHelp, collectionSuccessCell, wlcCardSummary, channelUsage, wlcCountdownText, tickWlcCards, wlcResourceAvailability, radioMetric, radioMetricTone, observationTimeState, observationTime, tickObservationTimes, radioClientCrowding, areaTopClientReference, apClientHeadroom, radioReferenceBadge, storage, captureEvidence, time,
      measure, countOrUnknown, pct, node, button, stateMark, stateLabel, loads, loadSummaryModel,
      radioObservationPanel, clientCountPanel, radioObservationText, radioAttestationText, clientQualityText,
      observationAttentionText, radioReasonLabel, radioObsLabels, crossCheckLabels,
    };
})();
