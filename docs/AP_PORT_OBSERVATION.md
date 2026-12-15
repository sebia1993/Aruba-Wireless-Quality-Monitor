# D07 selected AP wired-port observation (protected service)

The approved v1 section 3.2 defines D07 as a 120-second targeted
uplink investigation. This implementation uses explicit local selection
as the investigation trigger. It does not establish a physical uplink,
device sample time, outage, causation, full table completeness or
native Windows/device acceptance.

Default: no configuration, no command. Only the protected service,
standard collection profile and exact current Radio attestation may use
it. Existing base polls and reserved detail jobs take priority; one
attempt per controller per 60 seconds and per AP per 120 seconds
(including failures), within existing CPU/CLI budgets. No new generic
reservation API or SSH session. Unsupported/denied responses latch
until worker restart.

After the owner verifies output, scope, permissions and identity, an
authorized local administrator may create
ProgramData/AWQM/config/ap-port-validation.json with the protected
configuration (service stopped). Example uses fictional values;
radio_tag must match the local Radio approval. Do not upload real
configuration, identifiers or CLI captures to GitHub.

    {
      "version": 1, "enabled": true, "site": "fixture",
      "contract": "aos8-ap-port-observation-v1",
      "controllers": [{
        "controller": "w1", "radio_tag": "LOCAL_APPROVAL_TAG",
        "approved_at": 1900000000, "valid_until": 1900003600,
        "reviewed_by": "local-approved-reviewer",
        "checks": {
          "documented_port_layout": true,
          "ap_name_target_scope": true,
          "wired_identity_and_active_anchor": true,
          "switch_ip_owner": true,
          "read_only_permission": true,
          "selected_uplink_investigation": true
        },
        "targets": [{"ap_name": "DEMO-AP-001", "wired_mac": "02:00:00:00:00:01"}]
      }]
    }

Absent or {"version":1,"enabled":false} disables D07 on startup.
Maximum five selected APs per controller; no
duplicate selected physical identity across controllers. The worker
reuses the shared current AP binding and checks the version/key,
approval lifetime, fresh local inventory and AAC identity, and
Switch IP against the approved controller before and after query.
No automatic transfer or topology inference on failover/rename.
A stale/failed/ambiguous binding, changed session or expired approval
withdraws the observation.

Admin collection status displays bounded port evidence with receive
time, reported admin/oper and speed, duplex/STP and counters.
Counters are exact decimal strings or null to avoid browser uint64
rounding. The authenticated selected-history view shows the retained receipt
time and sanitized port rows under the existing retention policy.

When the current inventory and Radio summary agree on AP-535 for the same
verified AP, the live admin view also shows its hardware rating. E0 and E1
each support 100/1000/2500/5000 Mbps and can participate in LACP. A single
802.3at supply with IPM disabled can disable the other Ethernet port. With
IPM enabled, the available power budget can impose restrictions dynamically.
The table reports each observed port number and speed. Actual uplink wiring,
LACP participation and the active power source require site evidence.
[HPE 530 Series QuickSpecs](https://www.hpe.com/us/en/collaterals/collateral.a00060238enw.html)
and [530 Series Installation Guide, Table 3](https://arubanetworking.hpe.com/techdocs/hardware/aps/ap530/ig/AP-530_Install_Guide_EN.pdf#page=8).

For AP02, the separate protected `cause-input-validation.json` manifest
identifies the approved physical uplink ports in `domains.ap02.uplink_ports`.
An entry may give a default expected speed and individual overrides:

```json
{"ap_name":"DEMO-AP-001","wired_mac":"02:00:00:00:00:01","ports":[0,1],
 "expected_speed_mbps":1000,
 "port_speed_targets":[{"port":0,"expected_speed_mbps":2500}]}
```

Here port 0 is expected to negotiate 2500 Mbps and port 1 inherits 1000 Mbps.
Omitting both speed settings leaves only comparisons of observed speeds. An
override must name a unique approved port and an integer speed in the range
1–100000 Mbps. Reloading can withdraw a target or expected speed. A changed
or newly added expected speed takes effect after a service restart.

AP02 compares two fresh enabled/up reports for the same bound physical port.
It can flag a lower observed speed or a speed below the approved port target.
An explicitly approved, administratively enabled port reporting down remains
separate evidence. A port replacement, administrative change or speed
increase is displayed as a comparison boundary. AP02 requires an observed
anomaly such as an eligible lower speed, active half duplex, an enabled
uplink reporting down or a comparable counter decrease. The default
expected speed comes only from the local
approval. Site validation covers the AP model, port numbering, physical
uplinks and power policy on the deployed firmware.
[HPE AOS-8 port-status command](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-port-stat.htm).

## AP 가용성 v2.1

AP 가용성 진단은 D07에서 허용된 기존 선택 대상의 최신 검증 결과만 재사용합니다. 대상 추가와 주기 변경은 수행하지 않습니다. [설정과 현장 인수](AP_AVAILABILITY.md)
