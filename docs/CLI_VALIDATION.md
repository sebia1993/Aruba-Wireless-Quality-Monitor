# CLI validation (developer preview)

Implemented documentation-shaped, aligned single-line table parsers for radio summary, AP database long, AP active details, association and CPU load. All fixtures are invented using TEST-NET addresses and locally administered MACs. Device-specific output support is not established.

Official documentation:
- https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-radio-summary.html
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-active-details.htm
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-database.htm
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-assoc.htm
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-cpuload.htm

Offline inspection:
```
python -m awqm.probe radio path/to/local-radio-output.txt
python -m awqm.probe active path/to/local-active-output.txt
python -m awqm.probe inventory path/to/local-inventory-output.txt
python -m awqm.probe association path/to/local-association-output.txt
python -m awqm.probe cpu path/to/local-cpu-output.txt
```
Default output is counts or CPU only. --detail prints parsed data locally; do not upload it to GitHub. A successful parse is not field validation. Wrapped tables, missing count footers, permission errors and unsupported formats fail closed. No assumptions about TD/TM/TC time windows or Airtime. For physical Radio matching, require unique wired MAC, AAC and band/channel correspondence to an actual Radio ID. Conflicts remain unresolved; missing data does not indicate Down.

Persistent shell and scheduler are isolated development primitives; no live credentials or live collection are exposed in the current launcher.

## v0.3.0 additions

- `AWQM.exe --validate-cli client local-client-table.txt`
- `AWQM.exe --validate-cli stats local-station-stats.txt`
- `AWQM.exe --validate-cli bss local-bss-table.txt`

Client Table expects an aligned table and its documented closing legend; no documented count footer exists, so absence is never a disconnection signal. Health C/R is split into client and radio health. PHY Rate is the last packet rate; never use it as the average rate. Station Stats counters require unique values and comparable epochs; no measurement capability is implied. BSS mapping requires unique AP/channel/band and rejects ambiguous Radio mapping. No live Airtime is enabled. References:
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-dbg-clt-tab.htm
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-dbg-clt-st.htm
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm

## C09/C11 cluster peer observations (offline only)

The [official AOS 8 CLI reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-lc-cluster.htm) documents the legacy IPv4 heartbeat table (RES/RSR/MIS and peer-dead counters, optional raw LTOD), and VLAN probe counters (reported connection label and START/STOP fields). The guide notes that heartbeat behavior changed in 8.7; the legacy fixture is not confirmation of the 8.10 MD layout. Use `python -m awqm.probe cluster-heartbeat <local-file>` or `python -m awqm.probe cluster-vlan-probe <local-file>` with a local saved output. The default result is only categorical metadata and row count; `--detail` is sensitive and for local review only. No verified row count footer, source WLC, sample time, counter epoch, actual connection or service impact. Unsupported layouts, incomplete rows, duplicate peers, errors, paging and overflow fail closed; missing LTOD/connection label remains null, reported zero remains zero. No rates or loss estimates, live scheduling, CLI allowlist, or field validation change.

## C08 cluster history (offline only)

The [AOS 8 history command reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-lc-cl-hist.htm) shows IPv4 and IPv6 layouts with device-reported timestamp, connection event and reason. Use `python -m awqm.probe cluster-history <local-file>` or the installed validator `AWQM.exe --validate-cli cluster-history <local-file>`. Default output includes only row count, address family and unverified metadata. `--detail` is sensitive and local-only. English calendar/date and weekday, address family, legend and supported status/reason pairs are checked; blank/partial/unknown/paged output fails closed. At most 4096 rows and 512000 input characters. Preserve the reported order and repeated rows; no stable event ID, source WLC, sample time, timezone or full-history count has been verified. Do not infer current peer state, outage, recovery, actual service impact or cause. The synthetic tests are not actual ArubaOS 8.10 MD validation. No SSH allowlist, scheduler, storage or release gate change.


## D09 targeted client trail (offline only)

The [official AOS 8 client trail reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-clnt-trial.htm) documents a target row followed by Deauth Reason, Alert and Mobility Trail sections. Use `python -m awqm.probe client-trail <local-file> --client-mac <MAC>` (local sensitive input). Only the documented single-client layout with nonempty sections and unambiguous single-token fields is supported; no guessing of blank/multiword fields, unsupported formats or completeness. Validate target MAC against the row and optional echoed command, English calendar and bounded rows (4096 events, 512000 characters). Default output omits all identities, reasons and event timestamps; `--detail` is sensitive and local-only. Preserve raw timestamps and repetitions, no inferred timezone, event identity, current association, AP Down, roam completion, service impact or root cause. No SSH admission or field approval change. Unsupported device output remains unverified.


## D06 monitored AP list (offline only)

The [AOS 8 CLI reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-mon-list.htm) documents the AOS 8.9+ Monitored AP Table and Start/Length/Total/capacity footer. Use `python -m awqm.probe monitor-ap-list local.txt --ap-name DEMO-AP`. Preserve the exact command echo in the local capture; this binds the expected textual target, not a verified physical observer. This bounded contract accepts a complete single page with unambiguous single-token or blank ESSID and known column layout. It refuses other versions, wrapped rows, duplicate BSSIDs and inconsistent pagination. Reported SNR/RSSI, timer ticks, classification and channel fields remain raw; no RF occupancy, current interferer, coverage or cause claim. Default output is identity-free; --detail is sensitive and for local review only. Empty data does not prove absence. No live CLI admission or scheduler integration.


### D06 protected conditional service collection

Optional default-off service collection is gated by `config/monitor-ap-validation.json` (`aos8-monitor-ap-list-v1`), reusing the selected physical AP preflight, unique RF anomaly trigger (`RFSummary`), shared 60-second WLC selected-detail cooldown, 180-second per-AP cooldown, and standard-profile-only protection. Raw neighbor BSSIDs and ESSIDs are never retained or exposed in the admin operations projection (`monitor_ap_list_evidence`); only bounded band/AP-type counts, non-transmitted count, raw SNR maxima, and unverified provenance flags are reported.


### C08/C09/C11 protected conditional cluster peer collection

Optional default-off service collection is gated by `config/cluster-peer-validation.json` (`aos8-cluster-peer-observation-v1`) with an explicit per-controller command subset (`C08`, `C09`, `C11`), requiring `enable_cluster=True`, standard profile, fresh `show lc-cluster group-membership` observation, and the explicit `cluster_approved` command builder token (`command(name)` without target remains rejected). Shares the existing 60-second WLC selected-detail cooldown, 180-second per-command cooldown, and denial/unsupported latch. Admin projection (`cluster_peer_evidence`) redacts peer IP addresses and raw timestamps, emitting only bounded status/reason/label/nonzero counts and explicit unverified provenance flags.


### D09 protected conditional client trail collection

Optional default-off service collection is gated by `config/client-trail-validation.json` (`aos8-client-trail-observation-v1`) with an explicit bounded target MAC list (max 5 per controller), requiring standard profile, valid Radio approval window, shared 60-second WLC cooldown, 180-second per-target cooldown, and denial/unsupported latch. Admin projection (`client_trail_evidence`) redacts all client MACs, BSSIDs, ESSIDs, AP names, reasons, and timestamps, emitting only aggregate event counts and explicit unverified flags.


## V02 / D10 / D12 offline parsers (HPE ArubaOS 8 CLI docs; C10 remains pending)

- **V02 (`show ap bss-table standby`)**: `awqm/standby_bss.py` (`python -m awqm.probe bss-standby <local-file>`), based on [HPE AOS 8 `show ap bss-table`](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm). Reuses the strict AOS 8.9/8.10+ BSS table parser, redacts BSSID/ESSID/IP/AP names in default probe output, and keeps `field_validated=False` and `standby_layout_verified=False` until field attestation.
- **D10 (`show aaa cluster essid <SSID> [mac <MAC>]`)**: `awqm/aaa_cluster_essid.py` (`python -m awqm.probe aaa-cluster-essid <local-file> --essid <ESSID>`), based on [HPE AOS 8 `show aaa cluster essid`](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-aaa-cl-essid.htm). **Implemented subset**: officially documented `Active Bucket Values` table and `Counters for ESSID` block. **Remaining pending scope**: `mac <MAC>` per-client UAC verification layout is not published in HPE docs (`mac_layout_verified=False`) and requires masked field output before parser/live completion. Default probe output omits ESSID, UAC IPs, and timestamps.
- **D12 (`show ap arm rf-summary ap-name <AP_NAME> verbose`)**: `awqm/arm_rf_summary.py::rf_summary_verbose` (`python -m awqm.probe rf-summary-verbose <local-file> --ap-name <AP>`), based on [HPE AOS 8 `show ap arm rf-summary`](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-arm-rf-sum.htm). **Implemented subset**: requires explicit `verbose` echo matching target AP, reuses strict D04 `Channel Summary` parser, extracts documented `Interface Name` blocks (`phy-type`, `Current ARM Assignment`, `ARM Edge State`, `Assignment Mode`), and fails closed on duplicate/conflicting interface fields or invalid `phy-type`. **Remaining pending scope**: verbose channel quality history layout is not published in HPE docs (`verbose_history_verified=False`) and requires masked field output. Default probe output omits AP and interface names.
- **C10 (`show lc-cluster global-events`)**: Remains `pending` in `awqm/cli_capabilities.py`. The [HPE AOS 8 `show lc-cluster` reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-lc-cluster.htm) lists `global-events` without any published output format; no parser is fabricated without an attested output contract.
- None of `V02`, `D10`, `D12`, or `C10` are admitted to live SSH collection (`BASE_COMMANDS`, `AP_COMMANDS`, `PROTECTED_CLUSTER_COMMANDS`).

