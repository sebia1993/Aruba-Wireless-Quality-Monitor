# CLI validation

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

The desktop collector and protected service use separate credentials and collection ownership. Offline probe commands read local files. In Windows PowerShell, run installed-program examples from the installed application directory using `.\AWQM.exe`. The public installer opens or installs the application.

## v0.3.0 additions

- `.\AWQM.exe --validate-cli client local-client-table.txt`
- `.\AWQM.exe --validate-cli stats local-station-stats.txt`
- `.\AWQM.exe --validate-cli bss local-bss-table.txt`

Client Table expects an aligned table and its documented closing legend; no documented count footer exists, so absence is never a disconnection signal. Health C/R is split into client and radio health. PHY Rate is the last packet rate; never use it as the average rate. Station Stats counters require unique values and comparable epochs; no measurement capability is implied. BSS mapping requires unique AP/channel/band and rejects ambiguous Radio mapping. No live Airtime is enabled. References:
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-dbg-clt-tab.htm
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-dbg-clt-st.htm
- https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm

## C09/C11 offline parser contract

The [official AOS 8 CLI reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-lc-cluster.htm) documents the legacy IPv4 heartbeat table (RES/RSR/MIS and peer-dead counters, optional raw LTOD), and VLAN probe counters (reported connection label and START/STOP fields). The guide notes that heartbeat behavior changed in 8.7; the legacy fixture is not confirmation of the 8.10 MD layout. Use `python -m awqm.probe cluster-heartbeat <local-file>` or `python -m awqm.probe cluster-vlan-probe <local-file>` with a local saved output. The default result is only categorical metadata and row count; `--detail` is sensitive and for local review only. No verified row count footer, source WLC, sample time, counter epoch, actual connection or service impact. Unsupported layouts, incomplete rows, duplicate peers, errors, paging and overflow fail closed; missing LTOD/connection label remains null, reported zero remains zero. No rates or loss estimates, live scheduling, CLI allowlist, or field validation change.

## C08 offline parser contract

The [AOS 8 history command reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-lc-cl-hist.htm) shows IPv4 and IPv6 layouts with device-reported timestamp, connection event and reason. Use `python -m awqm.probe cluster-history <local-file>` or the installed validator `.\AWQM.exe --validate-cli cluster-history <local-file>`. Default output includes only row count, address family and unverified metadata. `--detail` is sensitive and local-only. English calendar/date and weekday, address family, legend and supported status/reason pairs are checked; blank/partial/unknown/paged output fails closed. At most 4096 rows and 512000 input characters. Preserve the reported order and repeated rows; no stable event ID, source WLC, sample time, timezone or full-history count has been verified. Do not infer current peer state, outage, recovery, actual service impact or cause. The synthetic tests are not actual ArubaOS 8.10 MD validation. No SSH allowlist, scheduler, storage or release gate change.


## D09 offline parser contract

The [official AOS 8 client trail reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-clnt-trial.htm) documents a target row followed by Deauth Reason, Alert and Mobility Trail sections. Use `python -m awqm.probe client-trail <local-file> --client-mac <MAC>` (local sensitive input). Only the documented single-client layout with nonempty sections and unambiguous single-token fields is supported; no guessing of blank/multiword fields, unsupported formats or completeness. Validate target MAC against the row and optional echoed command, English calendar and bounded rows (4096 events, 512000 characters). Default output omits all identities, reasons and event timestamps; `--detail` is sensitive and local-only. Preserve raw timestamps and repetitions, no inferred timezone, event identity, current association, AP Down, roam completion, service impact or root cause. No SSH admission or field approval change. Unsupported device output remains unverified.


## D06 offline parser contract

The [AOS 8 CLI reference](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-mon-list.htm) documents the AOS 8.9+ Monitored AP Table and Start/Length/Total/capacity footer. Use `python -m awqm.probe monitor-ap-list local.txt --ap-name DEMO-AP`. Preserve the exact command echo in the local capture; this binds the expected textual target, not a verified physical observer. This bounded contract accepts a complete single page with unambiguous single-token or blank ESSID and known column layout. It refuses other versions, wrapped rows, duplicate BSSIDs and inconsistent pagination. Reported SNR/RSSI, timer ticks, classification and channel fields remain raw; no RF occupancy, current interferer, coverage or cause claim. Default output is identity-free; --detail is sensitive and for local review only. Empty data does not prove absence. No live CLI admission or scheduler integration.


### D06 protected conditional service collection

Optional default-off service collection is gated by `config/monitor-ap-validation.json` (`aos8-monitor-ap-list-v1`), reusing the selected physical AP preflight, unique RF anomaly trigger (`RFSummary`), shared 60-second WLC selected-detail cooldown, 180-second per-AP cooldown, and standard-profile-only protection. Raw neighbor BSSIDs and ESSIDs are never retained or exposed in the admin operations projection (`monitor_ap_list_evidence`); only bounded band/AP-type counts, non-transmitted count, raw SNR maxima, and unverified provenance flags are reported.


### C08/C09/C11 protected conditional cluster peer collection

Optional default-off service collection is gated by `config/cluster-peer-validation.json` (`aos8-cluster-peer-observation-v1`) with an explicit per-controller command subset (`C08`, `C09`, `C11`), requiring `enable_cluster=True`, standard profile, fresh `show lc-cluster group-membership` observation, and the explicit `cluster_approved` command builder token (`command(name)` without target remains rejected). Shares the existing 60-second WLC selected-detail cooldown, 180-second per-command cooldown, and denial/unsupported latch. Admin projection (`cluster_peer_evidence`) redacts peer IP addresses and raw timestamps, emitting only bounded status/reason/label/nonzero counts and explicit unverified provenance flags.


### D09 protected conditional client trail collection

Optional default-off service collection is gated by `config/client-trail-validation.json` (`aos8-client-trail-observation-v1`) with an explicit bounded target MAC list (max 5 per controller), requiring standard profile, valid Radio approval window, shared 60-second WLC cooldown, 180-second per-target cooldown, and denial/unsupported latch. Admin projection (`client_trail_evidence`) redacts all client MACs, BSSIDs, ESSIDs, AP names, reasons, and timestamps, emitting only aggregate event counts and explicit unverified flags.


## RD-03 명령별 검증 범위

대상은 ArubaOS 8.10.0.24, 7240XM 관리 장비, AP-535이다. 아래 HPE 문서는 AOS 8 명령 참조이며 일부 예시는 8.9/8.10 또는 이전 버전이다. 각 행은 오프라인 파싱 범위와 실제 수집 진입점을 구분한다. 문서 예시와 합성 시험만으로 대상 장비의 필드 의미를 승인할 수 없다.

| ID 및 명령 | 오프라인 파서와 probe | 운영 수집 | 확인 근거와 남은 조건 |
| --- | --- | --- | --- |
| C10 `show lc-cluster global-events` | 출력 계약·파서·probe 보류 | 비활성 | 명령과 클러스터 이벤트 조회 용도는 명시돼 있다. 검토한 예시에 행 구조, 시간대, 잘림 판별 정보가 없어 사건 발생·종료를 판정할 수 없다. [HPE cluster](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-lc-cluster.htm) |
| D10 `show aaa cluster essid <SSID> mac <MAC>` | `aaa-cluster-essid --essid`로 기존 bucket/counters 하위 출력만 검사 | 비활성 | Bucket 번호·플래그·UAC 주소를 확인한다. 하위 명령·SSID·지정 bucket이 충돌하면 거부한다. 별도 HPE 예시는 `users`로 단말별 UAC를 표시한다. `mac` 출력으로 대체할 수 없다. [HPE ESSID](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-aaa-cl-essid.htm), [HPE 클러스터 지원 문서](https://support.hpe.com/hpesc/public/docDisplay?docId=sf000095864en_us&docLocale=en_US) |
| D11 `show ap debug client-info client-mac <MAC>` | `client-info-airtime`에서 TID 필드 구조·변화 수 검사. 선택 인수 `--client-mac`은 비교 파일에도 적용 | 비활성 | 출력에 명령 에코가 있으면 내부 드라이버 대상과 일치해야 한다. 802.11ax 예시에 Tx TID 필드가 있으나 단위·누적 범위·Rx·공유 전송시간·연속성이 확인되지 않았다. [HPE client-info](https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-debug-client-info.html) |
| D12 `show ap arm rf-summary ap-name <AP> verbose` | `rf-summary-verbose --ap-name`에서 명령 에코, 채널 표, 인터페이스 보고 필드 검사 | 비활성. 별도로 승인된 D04 유지 | 공개 예시는 채널·대역·ARM 배정·모드를 보여준다. `verbose` 채널 품질 이력의 개별 시점·단위·행 구조는 보류한다. 불완전하거나 상충하는 인터페이스 블록은 거부한다. [HPE RF summary](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-arm-rf-sum.htm) |
| V02 `show ap bss-table standby` | `bss-standby`에서 공통 BSS 표의 행 수와 연관 합계, AP 지정 시 해당 이름을 검사 | 비활성 | HPE의 8.9/8.10 표 예시는 active AP를 사용한다. 에코 없는 저장본은 공통 표의 구조만 확인한다. 같은 BSSID 중복, 다른 명령, 합계 불일치를 거부한다. 빈 표로 AP Down을 판정하지 않는다. [HPE BSS table](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm) |
| D03 `show ap debug radio-stats ap-name <AP> radio <ID> advanced` | `radio-stats --ap-name ... --radio-id ...`에서 지정된 카운터와 보고 비율을 검사 | 기존 승인 Radio 한정, 기본 비활성 | 관리 프레임 수와 byte를 구분한다. 연결 세대와 수신 시각만으로 실제 counter epoch를 보증할 수 없다. RF08은 동일한 D03 관측 쌍에서 경계 카운터 감소가 나타나면 보류한다. [HPE radio-stats](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-dbg-rad-st.htm) |
| D07 `show ap port status ap-name <AP>` | `ap-port --ap-name`에서 유선 포트 상태·속도·duplex·패킷·byte 검사 | 기존 승인 AP 한정, 기본 비활성 | HPE 표 갱신 주기는 60초이다. AP 모델별 실제 업링크 번호·관측 구간은 별도 현장 승인 조건이며 스위치 반대편의 CRC는 추론하지 않는다. [HPE port status](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-port-stat.htm) |

모든 probe의 실행 형식은 `python -m awqm.probe <종류> <로컬 파일> [인수]`이다. 체크아웃에서 `python -m awqm.probe --help`로 현재 종류를 확인할 수 있다. 기본 응답은 건수와 범주를 제공한다. D11은 상세 출력에서도 MAC과 TID 원시값을 생략한다. 단위와 기간이 확인되지 않은 필드는 미확인 상태로 남긴다. 실제 장비 자료를 외부로 전달할 필요가 없다.

합성 회귀는 `tests/test_official_cli_parsers.py`, `tests/test_client_info_airtime.py`, `tests/test_live_radio_stats.py`, `tests/test_live_ap_ports.py`, `tests/test_cli_capabilities.py`, `tests/test_cause_candidates.py`에서 확인할 수 있다.
