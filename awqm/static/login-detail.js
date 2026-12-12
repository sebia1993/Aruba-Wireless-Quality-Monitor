"use strict";
// The native same-origin 303 inherits the submitted form URL fragment. No
// credential, arbitrary URL, or unvalidated filter is placed in the action.
function syncDetailDestination(){
  const hash=location.hash;
  const detail=/^#(radio|incident|client)\/[0-9a-f]{32}$/.test(hash);
  // Restrict pre-auth handling to the exact canonical safe vocabulary. The
  // authenticated screen validates which options are legal for each tab.
  const share=/^#share=1&view=(observations|incidents)&tab=(wlc|ap|radios|rf-cluster|ssids|client|current|history)(?:&band=(2\.4GHz|5GHz|6GHz|unknown))?(?:&quick=(attention|high_utilization|clients))?(?:&area=1)?(?:&sort=(utilization|interference|clients|name))?$/.test(hash);
  const native = /^#awqm_window=([a-f0-9]{12})$/.exec(hash);
  if (native && !document.title.endsWith(" [AWQM-" + native[1] + "]"))
    document.title += " [AWQM-" + native[1] + "]";
  document.querySelector("form").action="/auth/login"+(detail||share||native?hash:"");
}
syncDetailDestination();
window.addEventListener("hashchange",syncDetailDestination);
