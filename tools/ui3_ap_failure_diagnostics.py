"""Failure-only, bounded diagnostics for synthetic AP browser scenarios."""
from collections import deque
from contextlib import contextmanager, suppress
import json
from time import monotonic
from urllib.parse import parse_qs, urlsplit


@contextmanager
def ap_failure_diagnostics(page, scenario, service):
    """No request changes, waits, retries, credentials, raw URLs or row data."""
    start = monotonic()
    events = deque(maxlen=30)
    pending = {}

    def request_started(request):
        parsed = urlsplit(request.url)
        endpoint = parsed.path
        if endpoint not in ("/api/observations/aps", "/api/observations/ap",
                            "/api/ui-session", "/api/operations/overview", "/auth/login"):
            return
        query = parse_qs(parsed.query)
        review = query.get("review", [""])[0]
        event = {
            "endpoint": endpoint,
            "review": review if review in ("all", "review", "confirmed", "unknown") else None,
            "service_scope_all": query.get("service_scope")==["all"],
            "has_query": bool(query.get("q")),
            "has_controller": bool(query.get("controller")),
            "scope_present": {key: bool(query.get(key)) for key in
                              ("cluster_group", "rf_group", "management_area", "service_scope", "scope_controller")},
            "started_ms": round((monotonic() - start) * 1000),
            "state": "pending",
        }
        events.append(event)
        pending[request] = event

    def response_received(response):
        event = pending.get(response.request)
        if event is not None:
            event.update(status=response.status, state="headers",
                         headers_ms=round((monotonic() - start) * 1000))

    def request_finished(request):
        event = pending.pop(request, None)
        if event is not None:
            event.update(state="finished", ended_ms=round((monotonic() - start) * 1000))
            # Retain only a completed response handle; decode after failure, not
            # during the timed interaction. No response body is ever printed.
            if event["endpoint"] == "/api/observations/aps":
                event["_request"] = request

    def request_failed(request):
        event = pending.pop(request, None)
        if event is not None:
            event.update(state="failed", ended_ms=round((monotonic() - start) * 1000))

    callbacks = (("request", request_started), ("response", response_received),
                 ("requestfinished", request_finished), ("requestfailed", request_failed))
    for key, callback in callbacks:
        page.on(key, callback)
    try:
        yield
    except Exception:
        # Capture DOM before reading completed responses. Only booleans, counts
        # and enumerated application states are permitted in the CI output.
        diagnostic = {"scenario": scenario, "service": service,
                      "elapsed_ms": round((monotonic() - start) * 1000)}
        try:
            diagnostic["ui"] = page.evaluate("""() => {
              const node = s => document.querySelector(s);
              const count = s => document.querySelectorAll(s).length;
              const visible = s => { const n=node(s); return !!(n && n.getClientRects().length); };
              const allowed=(v, values)=>values.includes(v)?v:null;
              const s=typeof obsHubState==='undefined'?{}:obsHubState;
              const b=typeof boardFilters==='undefined'?{}:boardFilters;
              const primary=node('#global-cluster-scope')?.value;
              const primaryKind=!primary?null:primary==='all'||primary==='standalone'?primary:
                primary.startsWith('group:')?'group':primary.startsWith('rf:')?'rf':'other';
              return {
                primary_kind:primaryKind,
                primary_options:count('#global-cluster-scope option'),
                primary_group_present:!!b.cluster_group, rf_group_present:!!b.rf_group,
                management_present:!!b.management_area, board_controller_present:!!b.controller,
                bookmark_scope_blocked:visible('#bookmark-scope-check'),
                page_screen:allowed(document.body.dataset.screen,['overview','observations','settings','incidents','diagnostics','noc']),
                route: allowed(typeof view==='undefined'?null:view,
                  ['overview','observations','settings','incidents','diagnostics','noc']),
                tab:allowed(s.tab,['ap','wlc','client','rf-cluster']),
                subview:allowed(s.apSubView,['physical','radios','ssids']),
                review:allowed(s.reviewMode,['all','review','confirmed','unknown']),
                serial:Number.isInteger(s.serial)?s.serial:null,
                page:Number.isInteger(s.page)?s.page:null,
                expired:typeof expired==='boolean'?expired:null,
                query_present:!!s.q, controller_present:!!s.controller,
                band_present:!!s.band, quick_present:!!s.quickRadio,
                pins_only:!!s.pinsOnly, grouped:!!s.areaGrouped,
                area_present:!!s.areaId, model_present:!!s.apModelId,
                all_pressed:node('#obs-hub [data-ap-review-mode="all"]')?.getAttribute('aria-pressed')==='true',
                ap_mode_pressed:node('#ap-mode-ap')?.getAttribute('aria-pressed')==='true',
                busy:node('#obs-hub .obs-hub-body')?.getAttribute('aria-busy')==='true',
                hub_present:!!node('#obs-hub .obs-hub-body'),
                rows:count('table[data-column-schema="obs-ap"] tbody tr'),
                checkboxes:count('[data-ap-statistics-checkbox]'),
                checked:count('[data-ap-statistics-checkbox]:checked'),
                selection_visible:visible('[data-ap-selection]'),
                detail_visible:visible('#detail'),
                comparison_visible:visible('#operator-ap-comparison'),
                viewport:[innerWidth,innerHeight]
              };
            }""")
        except Exception as error:
            diagnostic["ui_error"] = type(error).__name__

        summaries = []
        for item in list(events):
            info = {key: value for key, value in item.items() if key != "_request"}
            if "_request" in item:
                try:
                    response = item["_request"].response()
                    data = response.json() if response is not None else None
                    if isinstance(data, dict):
                        info["total"] = data.get("total") if type(data.get("total")) is int else None
                        info["rows"] = len(data["rows"]) if isinstance(data.get("rows"), list) else None
                        info["available"] = data.get("available") if type(data.get("available")) is bool else None
                        summary = data.get("review_summary")
                        if isinstance(summary, dict):
                            info["review_complete"] = summary.get("complete") if type(summary.get("complete")) is bool else None
                            info["review_all"] = summary.get("all") if type(summary.get("all")) is int else None
                except Exception as error:
                    info["body_error"] = type(error).__name__
            summaries.append(info)
        diagnostic["requests"] = summaries
        print("UI3_AP_FAILURE_DIAGNOSTIC " + json.dumps(diagnostic, sort_keys=True), flush=True)
        raise
    finally:
        for key, callback in callbacks:
            with suppress(Exception):
                page.remove_listener(key, callback)
