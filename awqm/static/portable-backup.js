"use strict";

// Browser-local settings validation. A successful preview does not authorize
// applying settings or transferring this content to another host.
window.AwqmPortableBackup = (() => {
  const maxBytes = 64 * 1024;
  const maxDepth = 32;
  const invalid = () => new Error("Invalid settings backup");

  function readSyntax(text, realNumbers=false) {
    const document = JSON.parse(text);
    // JSON.parse accepts repeated object members. Check the already validated
    // syntax separately without losing escaped spellings of property names.
    const tokens = /"(?:[^"\\]|\\.)*"|[{}\[\]:]|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
    const containers = [];
    let previous = "";
    for (const [token] of text.matchAll(tokens)) {
      if (token === "{" || token === "[") {
        if (containers.length >= maxDepth) throw invalid();
        containers.push(token === "{" ? new Set() : null);
      } else if (token === "}" || token === "]") {
        containers.pop();
      } else if (token === ":") {
        const members = containers.at(-1);
        const key = JSON.parse(previous);
        if (!members || members.has(key)) throw invalid();
        members.add(key);
      } else if (token[0] !== '"') {
        if (realNumbers ? !Number.isFinite(Number(token)) || (Number.isInteger(Number(token))&&!Number.isSafeInteger(Number(token))) :
            !/^-?\d+$/.test(token) || !Number.isSafeInteger(Number(token))) throw invalid();
      }
      previous = token;
    }
    return document;
  }

  async function readFile(file) {
    if (!Number.isSafeInteger(file?.size) || file.size < 1 || file.size > maxBytes) throw invalid();
    try {
      const bytes = await file.arrayBuffer();
      if (bytes.byteLength !== file.size) throw invalid();
      return readSyntax(new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(bytes));
    } catch {
      // Do not report the file name, content, or parser's original exception.
      throw invalid();
    }
  }

  function typedWlcMetadata(doc,kind) {
    const key = {links:"wlc",groups:"displayGroups",sites:"siteNames"}[kind];
    if (!["links","groups","sites"].includes(kind)) throw invalid();
    const ref = value=>typeof value==="string"&&/^wlc-[a-f0-9]{64}$/.test(value);
    const label = text=>typeof text==="string"&&text===text.trim()&&
      /^[A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ][A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ _-]{0,47}$/.test(text)&&
      !privateWords.test(text.toLowerCase().replace(/[ _-]/g,""));
    if(!exact(doc,["version",key])||doc.version!==1)throw invalid();
    const rows=doc[key];
    if(kind==="groups"){
      const seen=new Set();
      if(!Array.isArray(rows)||rows.length>100)throw invalid();
      for(const row of rows){
        if(!exact(row,["name","type","members"])||!label(row.name)||
           !["ha","cluster"].includes(row.type)||!Array.isArray(row.members)||row.members.length<2||
           row.members.length>200)throw invalid();
        const roles=[];
        for(const member of row.members){
          if(!exact(member,["ref","role"])||!ref(member.ref)||seen.has(member.ref)
             ||typeof member.role!=="string")throw invalid();
          seen.add(member.ref);roles.push(member.role);
        }
        if(seen.size>200||(row.type==="ha"?roles.sort().join(",")!=="Active,Standby":
           roles.some(role=>role!=="")))throw invalid();
      }
    }else{
      if(!object(rows))throw invalid();
      const items=Object.entries(rows);
      if(items.length>200||items.some(([id,value])=>!ref(id)||(kind==="sites"?!label(value):
         !exact(value,["wanSlowLink"])||typeof value.wanSlowLink!=="boolean")))throw invalid();
    }
    return doc;
  }

  async function readWlcMetadataFile(file, kind) {
    if (!Number.isSafeInteger(file?.size) || file.size < 1 || file.size > maxBytes) throw invalid();
    try {
      const bytes=await file.arrayBuffer();
      if(bytes.byteLength!==file.size)throw invalid();
      const text=new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(bytes);
      typedWlcMetadata(readSyntax(text),kind);
      return text;
    } catch {throw invalid();}
  }

  async function readAliasFile(file) {return typedAliases(await readFile(file));}
  function typedAliases(doc) {
    if (!exact(doc, ["version", "aliases"]) || doc.version !== 1 || !object(doc.aliases)) throw invalid();
    const items = Object.entries(doc.aliases);
    const label = /^[A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ][A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ _-]{0,59}$/;
    const blocked = /password|passwd|passphrase|secret|credential|token|apikey|비밀번호|인증정보|인증키|토큰/;
    if (items.length > 300 || !items.every(([ref, value]) => /^[a-f0-9]{64}$/.test(ref) &&
        typeof value === "string" && value === value.trim() && label.test(value) &&
        !blocked.test(value.toLowerCase().replace(/[ _-]/g, "")))) throw invalid();
    return items;
  }

  async function readApPinBackup(file) {
    if(file?.size>4096)throw invalid();
    return typedApPins(await readFile(file));
  }
  function typedApPins(doc) {
    if(!exact(doc,["version","apPins"])||doc.version!==1||!Array.isArray(doc.apPins)||
       doc.apPins.length>20||new Set(doc.apPins).size!==doc.apPins.length||
       !doc.apPins.every(ref=>typeof ref==="string"&&/^[a-f0-9]{64}$/.test(ref)))throw invalid();
    return {version:1,apPins:[...doc.apPins].sort()};
  }

  const fields = new Set(["theme", "font", "density", "shortcuts", "highContrast", "drawerWidth"]);
  const sections = new Set(["display", "referenceThresholds", "overviewLayout", "columns", "presets"]);
  const object = value => !!value && Object.prototype.toString.call(value) === "[object Object]";
  const exact = (value, keys) => object(value) && Object.keys(value).length === keys.length &&
    keys.every(key => Object.hasOwn(value, key));

  const noteRef = /^[a-f0-9]{32}$/;
  const noteKinds = new Set(["ap","wlc"]);
  const privateWords = /password|passwd|passphrase|secret|credential|token|apikey|비밀번호|인증정보|인증키|토큰/;
  const noteText = /^[A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ][A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ _(),!?-]{0,119}$/;
  function portableNote(text) {
    return typeof text==="string"&&text===text.trim()&&noteText.test(text)&&
      !privateWords.test(text.toLowerCase().replace(/[^a-z0-9가-힣ㄱ-ㅎㅏ-ㅣ]/g,""));
  }
  function typedNotes(doc) {
    if(!exact(doc,["version","kind","notes"])||doc.version!==1||!noteKinds.has(doc.kind)||!object(doc.notes))throw invalid();
    const rows=Object.entries(doc.notes);
    if(rows.length>64||rows.some(([ref,text])=>!noteRef.test(ref)||!portableNote(text)))throw invalid();
    return rows;
  }
  function currentNoteStore(kind,current,proof) {
    if(!noteKinds.has(kind)||!object(current)||!Array.isArray(proof)||proof.length>12000||
        proof.some(ref=>typeof ref!=="string"||!noteRef.test(ref)))throw invalid();
    const rows=Object.entries(current);
    if(rows.length>64||rows.some(([ref,text])=>!noteRef.test(ref)||typeof text!=="string"||text.length>120))throw invalid();
    return {rows,visible:new Set(proof)};
  }
  async function readNoteBackup(file) {
    const doc=await readFile(file);
    typedNotes(doc);
    return doc;
  }
  function exportNoteBackup(kind,current,proof) {
    const {rows,visible}=currentNoteStore(kind,current,proof);
    const notes=Object.fromEntries(rows.filter(([ref,text])=>visible.has(ref)&&portableNote(text)));
    return JSON.stringify({version:1,kind,notes});
  }
  function previewNoteBackup(kind,current,doc,proof,mode) {
    if(!["merge","replace"].includes(mode))throw invalid();
    const {rows,visible}=currentNoteStore(kind,current,proof), incoming=typedNotes(doc);
    if(doc.kind!==kind)throw invalid();
    const settings=Object.fromEntries(rows), changed=[];
    let unavailable=0;
    for(const [ref,text] of incoming){
      const old=settings[ref];
      if(!visible.has(ref)||(Object.hasOwn(settings,ref)&&!portableNote(old))){unavailable++;continue;}
      if(old!==text&&(!Object.hasOwn(settings,ref)||mode==="replace")){
        settings[ref]=text;changed.push(ref);
      }
    }
    if(Object.keys(settings).length>64)throw invalid();
    return {settings,changed,unavailable};
  }

  const wlcSlot = /^[A-Za-z0-9_.-]{1,64}$/;
  function wlcPinBindings(proof) {
    if(!Array.isArray(proof)||proof.length>200)throw invalid();
    const slots=new Map(), refs=new Map();
    for(const row of proof){
      if(!exact(row,["slot","ref"])||typeof row.slot!=="string"||!wlcSlot.test(row.slot)||
         typeof row.ref!=="string"||!noteRef.test(row.ref)||slots.has(row.slot)||refs.has(row.ref))throw invalid();
      slots.set(row.slot,row.ref);refs.set(row.ref,row.slot);
    }
    return {slots,refs};
  }
  function typedWlcPins(doc) {
    if(!exact(doc,["version","wlcPins"])||doc.version!==1||!Array.isArray(doc.wlcPins)||
       doc.wlcPins.length>20||new Set(doc.wlcPins).size!==doc.wlcPins.length||
       !doc.wlcPins.every(ref=>typeof ref==="string"&&noteRef.test(ref)))throw invalid();
    return [...doc.wlcPins];
  }
  async function readWlcPinBackup(file) {
    if(file?.size>4096)throw invalid();
    const value=await readFile(file);
    return {version:1,wlcPins:typedWlcPins(value)};
  }
  function exportWlcPins(captured,proof) {
    if(!object(captured)||Object.keys(captured).length>20)throw invalid();
    const {slots}=wlcPinBindings(proof), wlcPins=[];
    for(const [slot,ref] of Object.entries(captured))
      if(typeof ref==="string"&&slots.get(slot)===ref)wlcPins.push(ref);
    return JSON.stringify({version:1,wlcPins});
  }
  function previewWlcPins(doc,current,proof) {
    const pins=typedWlcPins(doc), {refs}=wlcPinBindings(proof);
    if(!Array.isArray(current)||current.length>20||new Set(current).size!==current.length||
       !current.every(id=>typeof id==="string"&&wlcSlot.test(id)))throw invalid();
    const additions=[];let unavailable=0;
    for(const ref of pins){
      const slot=refs.get(ref);
      if(!slot)unavailable++;
      else if(!current.includes(slot))additions.push({slot,ref});
    }
    if(current.length+additions.length>20)throw invalid();
    return {additions,unavailable};
  }

  function equal(a, b) {
    if (a === b) return true;
    if (Array.isArray(a) && Array.isArray(b))
      return a.length === b.length && a.every((value, index) => equal(value, b[index]));
    if (!object(a) || !object(b) || Object.keys(a).length !== Object.keys(b).length) return false;
    return Object.keys(a).every(key => Object.hasOwn(b, key) && equal(a[key], b[key]));
  }

  function validatePresets(items) {
    if (!Array.isArray(items) || items.length > 8) throw invalid();
    for (const entry of items) {
      const name = entry?.name;
      if (!exact(entry, ["name", "filter"]) || typeof name !== "string" ||
          !/^[A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ][A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ _-]{0,31}$/.test(name) ||
          name.trim() !== name || /password|passwd|passphrase|credential|secret|token|apikey|비밀번호|인증정보|인증키|토큰/
            .test(name.toLowerCase().replace(/[ _-]/g, ""))) throw invalid();
    }
    const canonical = window.AwqmUnified.operatorFilterPresets(items);
    if (!equal(canonical, items)) throw invalid();
    return canonical;
  }

  function validate(value) {
    if (!object(value) || Object.keys(value).some(key => !sections.has(key))) throw invalid();
    const result = {};
    const ui = window.AwqmUnified;
    if (Object.hasOwn(value, "display")) {
      if (!object(value.display) || Object.keys(value.display).some(key => !fields.has(key))) throw invalid();
      const display = ui.operatorViewPrefs(value.display);
      if (!equal(display, value.display)) throw invalid();
      result.display = display;
    }
    if (Object.hasOwn(value, "referenceThresholds")) {
      const thresholds = ui.operatorViewPrefs({referenceThresholds: value.referenceThresholds});
      if (!Object.hasOwn(thresholds, "referenceThresholds")) throw invalid();
      result.referenceThresholds = thresholds.referenceThresholds;
    }
    if (Object.hasOwn(value, "overviewLayout")) {
      const layout = value.overviewLayout;
      if (!exact(layout, ["order", "hidden"])) throw invalid();
      const valid = ui.operatorOverviewLayout(layout);
      if (!valid || !equal(valid.order, layout.order) || valid.hidden.length !== layout.hidden.length ||
          !valid.hidden.every(key => layout.hidden.includes(key))) throw invalid();
      result.overviewLayout = {order: [...layout.order], hidden: [...layout.hidden]};
    }
    if (Object.hasOwn(value, "columns")) {
      const columns = window.AwqmDiagnosticDom.portableColumnSettings(value.columns);
      if (!columns) throw invalid();
      result.columns = columns;
    }
    if (Object.hasOwn(value, "presets")) result.presets = validatePresets(value.presets);
    return result;
  }

  function preview(current, document, mode) {
    if (!["merge", "replace"].includes(mode) || !exact(document, ["version", "settings"]) ||
        document.version !== 1) throw invalid();
    const settings = validate(current);
    const incoming = validate(document.settings);
    const changes = [];
    for (const section of Object.keys(incoming).sort()) {
      const next = incoming[section];
      if (section === "display" || section === "columns") {
        const before = settings[section] || {};
        const after = mode === "merge" ? {...next, ...before} : next;
        for (const field of [...new Set([...Object.keys(before), ...Object.keys(after)])].sort()) {
          if (!Object.hasOwn(before, field)) changes.push({section, field, action: "add"});
          else if (!Object.hasOwn(after, field)) changes.push({section, field, action: "remove"});
          else if (!equal(before[field], after[field])) changes.push({section, field, action: "update"});
        }
        settings[section] = after;
      } else if (section === "presets" && mode === "merge" && Object.hasOwn(settings, section)) {
        const before = settings[section], names = new Set(before.map(preset => preset.name.toLowerCase()));
        const additions = next.filter(preset => !names.has(preset.name.toLowerCase()));
        if (additions.length) {
          settings[section] = validatePresets([...before, ...additions]);
          changes.push({section, field: null, action: "update"});
        }
      } else if (!Object.hasOwn(settings, section)) {
        settings[section] = next;
        changes.push({section, field: null, action: "add"});
      } else if (mode === "replace" && !equal(settings[section], next)) {
        settings[section] = next;
        changes.push({section, field: null, action: "update"});
      }
    }
    return {settings, changes};
  }

  function encode(settings) {
    return JSON.stringify({version: 1, settings: validate(settings)});
  }

  const bundleKind = "awqm_settings_bundle", policyKind = "awqm_device_policy_bundle";
  const bundleBytes = 9 * 1024 * 1024, policyBytes = 8 * 1024 * 1024;
  const bundleScopes = Object.freeze({
    display:"browser", aliases:"local-or-account", notes:"browser", apPins:"account",
    wlcPins:"view-session", wlcMetadata:"verified-desktop", policy:"administrator",
  });
  const collectionFields = new Set(["version","business_start_hour","business_end_hour","business_interval",
    "offhours_interval","differentiated","holidays","cadence_profile"]);
  const rfFields = new Set(["version","util_watch","util_danger","interf_watch","interf_danger","noise_watch","noise_danger",
    "zone_watch_pct","zone_danger_pct","zone_combined_watch_pct","ap_min_valid_pct","zone_min_valid_pct","sustained_min_samples",
    "sustained_min_seconds","long_sustained_seconds","repeated_episodes_threshold"]);
  const areaFields = new Set(["physical_ap_id","site","building","floor","zone","ap_name","source"]);
  function projectPolicySections(value, legacy=false) {
    if(!object(value))throw invalid();
    const allowed=new Set(["collection_policy","rf_policy","areas"]);
    if(!legacy&&Object.keys(value).some(k=>!allowed.has(k)))throw invalid();
    const result={};
    for(const key of ["collection_policy","rf_policy"]){
      if(!Object.hasOwn(value,key))continue;
      const fields=key==="collection_policy"?collectionFields:rfFields, source=value[key];
      if(!object(source)||!legacy&&Object.keys(source).some(k=>!fields.has(k)))throw invalid();
      const patch={};
      for(const [name,data] of Object.entries(source)){
        if(!fields.has(name))continue; // Never admit history or previous actors to the unified file.
        if(name==="holidays"){
          if(!Array.isArray(data)||data.length>3660||data.some(day=>typeof day!=="string"||!/^\d{4}-\d{2}-\d{2}$/.test(day)))throw invalid();
          patch[name]=[...data];
        }else if(name==="differentiated"){
          if(typeof data!=="boolean")throw invalid();
          patch[name]=data;
        }else if(name==="cadence_profile"){
          if(!["safe","standard"].includes(data))throw invalid();
          patch[name]=data;
        }else{
          if(typeof data!=="number"||!Number.isFinite(data))throw invalid();
          patch[name]=data;
        }
      }
      if(Object.keys(patch).length)result[key]=patch;
    }
    if(Object.hasOwn(value,"areas")){
      if(!Array.isArray(value.areas)||value.areas.length>20000)throw invalid();
      const seen=new Set();
      result.areas=value.areas.map(row=>{
        if(!object(row)||Object.keys(row).some(key=>!areaFields.has(key))||
           !Object.hasOwn(row,"physical_ap_id")||typeof row.physical_ap_id!=="string"||
           !/^[A-Za-z0-9_.:-]{1,160}$/.test(row.physical_ap_id)||seen.has(row.physical_ap_id)||
           Object.entries(row).some(([key,value])=>typeof value!=="string"||value.length>160||
              /[\u0000-\u001f\u007f]/.test(value)||(key==="source"&&!["manual","excel_import"].includes(value))))throw invalid();
        seen.add(row.physical_ap_id);
        return Object.fromEntries(Object.entries(row));
      });
    }
    return result;
  }
  function policyBundleFromLegacy(value){
    if(value?.kind!==policyKind||value?.version!==1)throw invalid();
    return {sections:projectPolicySections(value.sections,true)};
  }
  function typeBundleSection(section,payload) {
    if(section==="display"){
      if(!exact(payload,["settings"]))throw invalid();
      const settings=validate(payload.settings);
      return {payload:{settings},count:Object.keys(settings).length};
    }
    if(section==="notes"){
      if(!object(payload)||Object.keys(payload).some(key=>!noteKinds.has(key)))throw invalid();
      const rows=Object.entries(payload).map(([key,value])=>{
        if(value?.kind!==key)throw invalid();
        return [key,{version:1,kind:key,notes:Object.fromEntries(typedNotes(value))}];
      });
      return {payload:Object.fromEntries(rows),count:rows.reduce((n,[,x])=>n+Object.keys(x.notes).length,0)};
    }
    if(section==="aliases"){
      const rows=typedAliases(payload);
      return {payload:{version:1,aliases:Object.fromEntries(rows)},count:rows.length};
    }
    if(section==="apPins"){
      const pins=typedApPins(payload);
      return {payload:pins,count:pins.apPins.length};
    }
    if(section==="wlcPins"){
      const pins=typedWlcPins(payload);
      return {payload:{version:1,wlcPins:pins},count:pins.length};
    }
    if(section==="wlcMetadata"){
      if(!object(payload)||Object.keys(payload).some(key=>!["sites","groups","links"].includes(key)))throw invalid();
      const copy={};
      let count=0;
      for(const [key,value] of Object.entries(payload)){
        copy[key]=typedWlcMetadata(value,key);
        const rows=value[{sites:"siteNames",groups:"displayGroups",links:"wlc"}[key]];
        count+=Object.keys(rows).length;
      }
      return {payload:copy,count};
    }
    if(section==="policy"){
      if(!exact(payload,["sections"]))throw invalid();
      const values=projectPolicySections(payload.sections);
      return {payload:{sections:values},count:Number(Boolean(values.collection_policy))+Number(Boolean(values.rf_policy))+(values.areas?.length||0)};
    }
    throw invalid();
  }
  function bundleHeader(createdAt,appVersion){
    if(!Number.isSafeInteger(createdAt)||createdAt<0||createdAt>=253402300800||
       typeof appVersion!=="string"||!/^(?:[0-9]+\.[0-9]+\.[0-9]+(?:[+-][A-Za-z0-9.-]{1,28})?|unknown)$/.test(appVersion))throw invalid();
    return {kind:bundleKind,version:1,createdAt,appVersion};
  }
  const exclusionReasons = new Set(["excluded","insufficient_permission","unsupported","unavailable"]);
  function encodeBundle(data,{createdAt,appVersion,exclusions={}}){
    if(!object(data)||!object(exclusions))throw invalid();
    const header=bundleHeader(createdAt,appVersion), entries={}, excluded={};
    for(const [key,value] of Object.entries(data)){
      if(!Object.hasOwn(bundleScopes,key))throw invalid();
      entries[key]={version:1,scope:bundleScopes[key],...typeBundleSection(key,value)};
    }
    for(const [key,value] of Object.entries(exclusions)){
      if(!Object.hasOwn(bundleScopes,key)||Object.hasOwn(entries,key)||!exclusionReasons.has(value))throw invalid();
      excluded[key]=value;
    }
    const out=JSON.stringify({...header,sections:entries,excluded});
    if(new TextEncoder().encode(out).byteLength>bundleBytes)throw invalid();
    return out;
  }
  async function fileCategoryHint(file){
    // For navigation advice only, never for trusting/decoding a file.
    // Read just the canonical opening fields; full validators stay unchanged.
    const head=new Uint8Array(await file.slice(0,192).arrayBuffer());
    const magic=[65,87,81,77,68,65,84,65,0]; // AWQMDATA followed by NUL.
    if(head.length>=magic.length&&magic.every((byte,index)=>head[index]===byte))return "analysis";
    const text=new TextDecoder().decode(head);
    if(/^\s*\{\s*"kind"\s*:\s*"(?:awqm_settings_bundle|awqm_device_policy_bundle)"\s*[,}]/.test(text)||
       /^\s*\{\s*"version"\s*:\s*1\s*,\s*"(?:settings|wlcPins)"\s*:/.test(text))return "settings";
    return "";
  }
  async function readBundle(file){
    if(!Number.isSafeInteger(file?.size)||file.size<1||file.size>bundleBytes)throw invalid();
    try{
      const bytes=await file.arrayBuffer();
      if(bytes.byteLength!==file.size)throw invalid();
      const doc=readSyntax(new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(bytes),true);
      if(!exact(doc,["kind","version","createdAt","appVersion","sections","excluded"])||doc.kind!==bundleKind||
         doc.version!==1||!object(doc.sections)||!object(doc.excluded))throw invalid();
      const payloads={};
      for(const [key,entry] of Object.entries(doc.sections)){
        if(!Object.hasOwn(bundleScopes,key)||!exact(entry,["version","scope","count","payload"])||
           entry.version!==1||entry.scope!==bundleScopes[key]||!Number.isSafeInteger(entry.count)||
           typeBundleSection(key,entry.payload).count!==entry.count)throw invalid();
        payloads[key]=entry.payload;
      }
      return JSON.parse(encodeBundle(payloads,{createdAt:doc.createdAt,appVersion:doc.appVersion,exclusions:doc.excluded}));
    }catch{throw invalid();}
  }
  function legacyPolicyImport(sections) {
    if(!object(sections)||Object.keys(sections).some(k=>!["collection_policy","rf_policy","areas","wlc_metadata"].includes(k)))throw invalid();
    const short=text=>typeof text==="string"&&text.length<=160&&!/[\u0000-\u001f\u007f]/.test(text);
    const stamp=value=>value===null||(Number.isSafeInteger(value)&&value>=0);
    const transferable={};
    for(const key of ["collection_policy","rf_policy"]){
      if(!Object.hasOwn(sections,key))continue;
      const source=sections[key], fields=key==="collection_policy"?collectionFields:rfFields;
      if(!object(source))throw invalid();
      const output={};
      for(const [field,value] of Object.entries(source)){
        if(fields.has(field))output[field]=value;
        else if(field==="updated_at"&&stamp(value))continue;
        else if(field==="policy_version"&&key==="collection_policy"&&typeof value==="string"&&/^cp-v1-[a-f0-9]{12}$/.test(value))continue;
        else if(field==="history"&&key==="rf_policy"&&Array.isArray(value)&&value.length<=64&&value.every(entry=>
          (exact(entry,["effective_until","policy_version","actor","thresholds"])||
           exact(entry,["effective_from","effective_until","policy_version","actor","thresholds"])&&
           stamp(entry.effective_from)&&entry.effective_from<=entry.effective_until)&&stamp(entry.effective_until)&&
          typeof entry.policy_version==="string"&&/^rfp-v1-[a-f0-9]{12}$/.test(entry.policy_version)&&short(entry.actor)&&
          exact(entry.thresholds,["utilization","interference","noise","zone"])&&
          ["utilization","interference","noise"].every(name=>{
            const t=entry.thresholds[name];
            return exact(t,["watch","danger","operator","unit"])&&[t.watch,t.danger].every(Number.isFinite)&&
              t.operator===(name==="noise"?">":">=")&&t.unit===(name==="noise"?"dBm":"%");
          })&&exact(entry.thresholds.zone,["watch_pct","danger_pct","combined_watch_pct","ap_min_valid_pct","zone_min_valid_pct"])&&
          Object.values(entry.thresholds.zone).every(Number.isFinite)))continue;
        else throw invalid();
      }
      if(Object.keys(output).length)transferable[key]=output;
    }
    if(Object.hasOwn(sections,"areas"))transferable.areas=sections.areas;
    const excluded={};
    if(Object.hasOwn(sections,"wlc_metadata")){
      const meta=sections.wlc_metadata;
      if(!object(meta)||Object.keys(meta).some(k=>!["sites","groups"].includes(k)))throw invalid();
      const groups=Object.hasOwn(meta,"groups")?meta.groups:[], sites=Object.hasOwn(meta,"sites")?meta.sites:{};
      if(!Array.isArray(groups)||groups.length>256||!object(sites)||Object.keys(sites).length>256||
         Object.entries(sites).some(([k,v])=>!/^WLC-\d{1,4}$/.test(k)||!short(v))||
         groups.some(g=>!exact(g,["id","type","name","members"])||![g.id,g.type,g.name].every(short)||
           !Array.isArray(g.members)||g.members.length>256||
           g.members.some(m=>!exact(m,["controller","role"])||!/^WLC-\d{1,4}$/.test(m.controller)||!short(m.role))))throw invalid();
      // This old envelope carries slot labels, not the verified device identity needed for restore.
      if(groups.length||Object.keys(sites).length)excluded.wlcMetadata="unsupported";
    }
    return {section:typeBundleSection("policy",{sections:transferable}),excluded};
  }
  async function readLegacyRestore(file){
    if(!Number.isSafeInteger(file?.size)||file.size<1||file.size>policyBytes)throw invalid();
    let legacy;
    try{
      const bytes=await file.arrayBuffer();
      if(bytes.byteLength!==file.size)throw invalid();
      const text=new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(bytes);
      const parsed=readSyntax(text,true);
      if(parsed?.kind===policyKind){
        const keys=["kind","version","exported_at","sections"];
        if(Object.hasOwn(parsed,"excluded_note"))keys.push("excluded_note");
        if(!exact(parsed,keys)||parsed.version!==1||!Number.isSafeInteger(parsed.exported_at)||
           parsed.exported_at<0||(Object.hasOwn(parsed,"excluded_note")&&
           (typeof parsed.excluded_note!=="string"||parsed.excluded_note.length>200)))throw invalid();
        const {section,excluded}=legacyPolicyImport(parsed.sections);
        if(!section.count)throw invalid();
        return {createdAt:parsed.exported_at,sections:{policy:section},excluded};
      }
      if(file.size>maxBytes)throw invalid();
      legacy=readSyntax(text);
    }catch{throw invalid();}
    if(legacy?.version!==1)throw invalid();
    for(const key of ["apPins","wlcPins"]){
      if(!exact(legacy,["version",key]))continue;
      if(file.size>4096)throw invalid();
      const section=typeBundleSection(key,legacy);
      if(!section.count)throw invalid();
      return {sections:{[key]:section},excluded:{}};
    }
    if(exact(legacy,["version","kind","notes"])&&noteKinds.has(legacy.kind)){
      const section=typeBundleSection("notes",{[legacy.kind]:legacy});
      if(!section.count)throw invalid();
      return {sections:{notes:section},excluded:{}};
    }
    for(const [kind,key] of Object.entries({sites:"siteNames",groups:"displayGroups",links:"wlc"})){
      if(!exact(legacy,["version",key]))continue;
      const section=typeBundleSection("wlcMetadata",{[kind]:legacy});
      if(!section.count)throw invalid();
      return {sections:{wlcMetadata:section},excluded:{}};
    }
    if(exact(legacy,["version","aliases"])){
      const section=typeBundleSection("aliases",legacy);
      if(!section.count)throw invalid();
      return {sections:{aliases:section},excluded:{}};
    }
    if(!exact(legacy,["version","settings"])||!exact(legacy.settings,["display"]))throw invalid();
    const section=typeBundleSection("display",{settings:legacy.settings});
    if(!Object.keys(section.payload.settings.display).length)throw invalid();
    // In-memory restore projection only; these legacy files have no producer metadata.
    return {sections:{display:section},excluded:{}};
  }
  function policyUpload(doc,selected){
    if(!Array.isArray(selected)||!selected.includes("policy")||!doc?.sections?.policy)return null;
    const {payload}=typeBundleSection("policy",doc.sections.policy.payload);
    const out=JSON.stringify({kind:policyKind,version:1,exported_at:doc.createdAt,sections:payload.sections});
    if(new TextEncoder().encode(out).byteLength>policyBytes)throw invalid();
    return out;
  }

  return Object.freeze({readFile, readWlcMetadataFile, readAliasFile, readApPinBackup, readWlcPinBackup, exportWlcPins, previewWlcPins, readNoteBackup, exportNoteBackup, previewNoteBackup, preview, encode, encodeBundle, readBundle, readLegacyRestore, fileCategoryHint, policyUpload, policyBundleFromLegacy});
})();
