"use strict";

// Pre-authentication can carry only the bounded display-route syntax through
// the native same-origin 303. The authenticated page resolves scope separately.
function safeLoginShare(hash){
  if(/&sort=total_clients(?:_asc)?(?:&review=(?:all|confirmed|normal|unknown))?$/.test(hash)&&!hash.startsWith("#share=1&view=observations&tab=ap&"))return false;
  if(/&review=/.test(hash)&&!hash.startsWith("#share=1&view=observations&tab=ap&"))return false;
  return hash==="#share=1&view=overview" ||
    /^#share=1&view=(observations|incidents)&tab=(wlc|ap|radios|rf-cluster|ssids|client|current|history)(?:&band=(2\.4GHz|5GHz|6GHz|unknown))?(?:&quick=(attention|high_utilization|clients|factory_name))?(?:&area=1)?(?:&sort=(utilization(?:_asc)?|interference(?:_asc)?|clients(?:_asc)?|name|severity|recent_change|total_clients(?:_asc)?))?(?:&review=(all|confirmed|normal|unknown))?$/.test(hash);
}
function safeLoginBookmark(hash){
  if(!hash.startsWith("#bookmark=1&")||hash.length>321)return false;
  const p=new URLSearchParams(hash.slice(1));
  const screen=p.get("screen"), wlc=p.get("wlc"), area=p.get("area");
  const ref=value=>typeof value==="string"&&value.length===32&&/^[a-f0-9]{32}$/.test(value);
  if(p.get("bookmark")!=="1"||!screen||!safeLoginShare("#"+screen)||
     (!wlc&&!area)||(wlc!==null&&!ref(wlc))||(area!==null&&!ref(area)))return false;
  if(area){
    const inner=new URLSearchParams(screen);
    if(inner.get("view")!=="observations"||inner.get("tab")!=="ap"||inner.get("area")!=="1")return false;
  }
  const canonical=new URLSearchParams({bookmark:"1",screen});
  if(wlc)canonical.set("wlc",wlc);
  if(area)canonical.set("area",area);
  return hash==="#"+canonical.toString();
}
function syncDetailDestination(){
  const hash=location.hash;
  const detail=/^#(radio|incident|client)\/[0-9a-f]{32}$/.test(hash);
  const native = /^#awqm_window=([a-f0-9]{12})$/.exec(hash);
  if (native && !document.title.endsWith(" [AWQM-" + native[1] + "]"))
    document.title += " [AWQM-" + native[1] + "]";
  document.querySelector("form").action="/auth/login"+(detail||safeLoginShare(hash)||safeLoginBookmark(hash)||native?hash:"");
}
syncDetailDestination();
window.addEventListener("hashchange",syncDetailDestination);
