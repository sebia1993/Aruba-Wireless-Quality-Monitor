"use strict";

// Browser-local settings validation. A successful preview does not authorize
// applying settings or transferring this content to another host.
window.AwqmPortableBackup = (() => {
  const maxBytes = 64 * 1024;
  const maxDepth = 32;
  const invalid = () => new Error("Invalid settings backup");

  function readSyntax(text) {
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
        if (!/^-?\d+$/.test(token) || !Number.isSafeInteger(Number(token))) throw invalid();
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

  async function readWlcMetadataFile(file, kind) {
    if (!Number.isSafeInteger(file?.size) || file.size < 1 || file.size > maxBytes) throw invalid();
    const key = {links:"wlc",groups:"displayGroups",sites:"siteNames"}[kind];
    if (!["links","groups","sites"].includes(kind)) throw invalid();
    const ref = value=>typeof value==="string"&&/^wlc-[a-f0-9]{64}$/.test(value);
    const label = text=>typeof text==="string"&&text===text.trim()&&
      /^[A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ][A-Za-z0-9가-힣ㄱ-ㅎㅏ-ㅣ _-]{0,47}$/.test(text)&&
      !privateWords.test(text.toLowerCase().replace(/[ _-]/g,""));
    try{
      const bytes=await file.arrayBuffer();
      if(bytes.byteLength!==file.size)throw invalid();
      const text=new TextDecoder("utf-8",{fatal:true,ignoreBOM:true}).decode(bytes);
      const doc=readSyntax(text);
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
      return text; // Only exact validated bytes may reach the Desktop host.
    }catch{throw invalid();}
  }

  async function readAliasFile(file) {
    const doc = await readFile(file);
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
    const doc=await readFile(file);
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

  return Object.freeze({readFile, readWlcMetadataFile, readAliasFile, readApPinBackup, readWlcPinBackup, exportWlcPins, previewWlcPins, readNoteBackup, exportNoteBackup, previewNoteBackup, preview, encode});
})();
