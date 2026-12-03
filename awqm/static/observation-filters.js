"use strict";

// Keep the operator's selections while switching between tables with different capabilities.
function createObservationFilters(change) {
  const byId = id => document.getElementById(id);
  const picker = byId("ssid-picker"), choice = byId("ssid-choice"), panel = byId("ssid-panel");
  const input = byId("ssid-query"), list = byId("ssid-options");
  const bands = Array.from(byId("band-choices").querySelectorAll("button"));
  const all = {kind: "all"};
  let band = "all", ssid = all, options = [], visible = [], cursor = -1;

  function supported(table) {
    return {band: table === "Radio" || table === "SSID / BSSID", ssid: table === "SSID / BSSID"};
  }
  function effective(table) {
    const supports = supported(table);
    return {band: supports.band ? band : "all", ssid: supports.ssid ? ssid : all};
  }
  function equal(a, b) {
    return a?.kind === b?.kind && a?.value === b?.value;
  }
  function label(item) {
    if (item.kind === "all") return "전체 SSID";
    return item.value === "" ? "(빈 SSID)" : "“" + item.value + "”";
  }
  function close(focus = false) {
    panel.hidden = true;
    choice.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    list.replaceChildren();
    input.value = "";
    visible = [];
    cursor = -1;
    if (focus) choice.focus();
  }
  function markCursor(scroll = false) {
    input.removeAttribute("aria-activedescendant");
    for (const [i, node] of Array.from(list.children).entries()) node.dataset.active = String(i === cursor);
    const active = list.children[cursor];
    if (active) {
      input.setAttribute("aria-activedescendant", active.id);
      if (scroll) active.scrollIntoView({block:"nearest"});
    }
  }
  function showOptions() {
    const previous = visible[cursor];
    const needle = input.value.toLowerCase();
    visible = [all, ...options].filter(item => !needle ||
      (item.kind === "exact" && item.value ? item.value : label(item)).toLowerCase().includes(needle));
    cursor = visible.findIndex(item => equal(item, previous));
    const fragment = document.createDocumentFragment();
    visible.forEach((item, index) => {
      const node = document.createElement("li");
      node.id = "ssid-option-" + index;
      node.setAttribute("role", "option");
      node.setAttribute("aria-selected", String(equal(item, ssid)));
      node.textContent = label(item);
      node.addEventListener("click", () => choose(item));
      fragment.append(node);
    });
    list.replaceChildren(fragment);
    byId("ssid-no-match").hidden = visible.length !== 0;
    markCursor();
  }
  function choose(item) {
    ssid = item;
    close(true);
    change();
  }
  function open() {
    panel.hidden = false;
    choice.setAttribute("aria-expanded", "true");
    input.setAttribute("aria-expanded", "true");
    showOptions();
    input.focus();
  }
  choice.addEventListener("click", () => {
    if (choice.getAttribute("aria-disabled") === "true") return;
    if (panel.hidden) open();
    else close(true);
  });
  input.addEventListener("input", () => { cursor = -1; showOptions(); });
  input.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (visible.length) choose(visible[Math.max(0, cursor)]);
    } else if ((event.key === "ArrowDown" || event.key === "ArrowUp") && visible.length) {
      event.preventDefault();
      if (event.key === "ArrowDown") cursor = Math.min(cursor + 1, visible.length - 1);
      else cursor = cursor < 0 ? visible.length - 1 : Math.max(0, cursor - 1);
      markCursor(true);
    }
  });
  picker.addEventListener("focusout", event => {
    if (event.relatedTarget && !picker.contains(event.relatedTarget)) close();
  });
  document.addEventListener("pointerdown", event => {
    if (!panel.hidden && !picker.contains(event.target)) close();
  });
  for (const button of bands) button.addEventListener("click", () => {
    if (button.dataset.band === band) return;
    band = button.dataset.band;
    change();
  });
  function render(table, data) {
    const caps = data?.filter_capabilities || supported(table);
    const applying = effective(table);
    for (const button of bands) {
      button.disabled = !caps.band;
      button.setAttribute("aria-pressed", String(button.dataset.band === applying.band));
    }
    byId("band-reason").textContent = caps.band ? "" : "이 표에는 적용하지 않음";
    byId("ssid-reason").textContent = caps.ssid ? "" : "이 표에는 적용하지 않음";
    choice.disabled = !caps.ssid;
    choice.setAttribute("aria-disabled", String(!caps.ssid || !data));
    choice.textContent = label(applying.ssid);
    options = data?.ssid_options || [];
    const missing = data && caps.ssid && ssid.kind === "exact" && !options.some(item => equal(item, ssid));
    byId("ssid-availability").textContent = missing ? "현재 범위 0건" : "";
    if (!panel.hidden) {
      if (choice.disabled || !data) close();
      else showOptions();
    }
  }
  function reset() {
    band = "all";
    ssid = all;
    options = [];
    close();
  }
  function applyBand(value) {
    if(!bands.some(button=>button.dataset.band===value))return false;
    band=value;
    return true;
  }
  return {effective, render, reset, applyBand};
}
