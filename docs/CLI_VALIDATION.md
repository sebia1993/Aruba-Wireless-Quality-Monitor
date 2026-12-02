# CLI validation

## 1.0.4 사내 점검

1. 이 PC의 AWQM을 트레이에서 종료한 뒤 후보 파일 `AWQM.exe`를 실행한다. **실시간 관측**에서 수집기 버전 **1.0.4**를 확인한다. 대상 WLC 점검을 시작한 뒤 CPU와 Radio, 활성 AP, AP 목록, 접속 단말, BSS의 마지막 성공 시각이 이번 점검 이후인지 확인한다. **SSID / BSSID**에서 이번 회차의 행 수를 장비 값과 대조한다.
2. 오류가 있는 행에서 **진단 상세**를 펼친다. 표 구조 오류에는 가능한 경우 정규화된 응답의 줄 번호, 처리 단계 및 줄의 유형이 표시된다. 합계 전후 어디에서 멈췄는지, 빈 첫 열이나 추가 구분선이 있었는지 사내 화면에서 확인할 수 있다. 합계를 확인하지 못하면 관측을 갱신하지 않으며 직전 값에는 이전 시각을 표시한다.
3. **점검 중지** 후 같은 장비 점검을 다시 시작한다. 정상 종료 시의 소켓 오류와 수집 도중 연결이 끊겨 재접속하는 경우를 구별하고, 재시작 후 성공 시각이 갱신되는지 확인한다. 장비 출력과 진단 정보는 사내에 보관한다.

**실시간 관측 → 구조 진단 → 진단 상세**에서 로컬 수집기 버전과 마지막 시도가 업데이트 이후인지 확인한다. `MULTIPLE_TABLE_BLOCKS`가 남으면 그 구획의 머리글이 첫 표와 일치하는지, 그 위치에 SSH가 확인한 페이지 경계가 있는지 살펴본다. **표 시작 전**이면 아직 비교할 첫 머리글이 없다. **페이지 경계 처리 0회**는 해당 응답에서 SSH가 페이지 전환을 기록하지 않았다는 뜻이다. **1회 이상**은 응답 전체 횟수다. 실패한 위치의 경계 여부는 해당 구획의 진단에서 별도로 확인한다.

### 1.0.4 개발 검증 기록

정식 `d4a64e70`, RC1 `a03f6106`와 후속 `f04be963`에서 같은 Radio fixture를 실행했다. 합계를 NF·TD 범례 앞으로 옮기고 마지막 구분선을 붙였을 때 정식 버전은 `MULTIPLE_TABLE_BLOCKS`로 실패했다. RC1과 후속 버전은 원본과 같은 3행을 반환했다. 완결된 표 두 개를 연결한 입력은 세 버전 모두 거부했고 CPU는 모두 14.6%였다. 작업 중 후속 브랜치의 테스트 시계 수정 `475c2d25`도 포함했다.

| 검증 범위 | Windows 개발 환경에서 실행한 내용과 결과 |
|---|---|
| T01–T04 | `python -m unittest tests.test_cli_response tests.test_scheduler tests.test_ssh_validation -v` 통과. 짧은 표시와 전체 메뉴, TCP 분할, 지연된 메뉴, UTF-8, 화면 지우기, 들여쓰기, 문자 위치, 명령 혼입과 수신 한도를 검사했다. SSH 연결 시험은 루프백에서 실행했다. |
| T05–T12 | `python -m unittest tests.test_cli_tables tests.test_aos8 tests.test_client -v` 통과. 다섯 파서에서 검증된 0건과 잘못된 합계를 구분했다. 독립된 표와 근거 없는 반복 머리글은 거부했다. 명령별 정상값·오류·버전 차이는 [파서 계약](CLI_PARSER_CONTRACTS.md)과 [fixture 목록](../tests/fixtures/aruba_cli/manifest.json)에 기록했다. |
| T13–T14 | 아래 표적 테스트와 기존 Chromium 검증 `python -m tools.browser_device_validation --output <결과.json>`, `python -m tools.browser_validation --output <결과 폴더>`가 통과했다. Radio 한 항목의 실패 후 이전 성공값·시각이 보존됐고 CPU와 나머지 네 표의 성공 시각은 갱신됐다. 두 화면에서 실패 위치, 주 합계 줄 수와 프롬프트를 확인했고 복사 결과에 합성 식별자와 원문이 없음을 확인했다. |

PowerShell에서 저장소의 기존 테스트 헬퍼를 찾도록 `$env:PYTHONPATH=(Resolve-Path tests).Path`를 설정하고 다음 명령을 실행했다.

```text
python -m unittest tests.test_cli_response tests.test_cli_tables tests.test_cli_parse_diagnostics tests.test_aos8 tests.test_client tests.test_worker tests.test_device_monitor tests.test_device_profiles -v
python -m unittest discover -s tests -v
```

표적 검증과 로컬 전체 회귀 시험을 통과했다. Windows에서는 비Windows DPAPI 시험 1개를 건너뛴다. 배포용 런타임과 설치 파일은 최종 커밋으로 실행한 Windows CI에서 따로 검증한다. CI가 생성하는 `candidate.json`은 설치 파일의 버전과 SHA-256을 소스 커밋에 연결한다. 현장 WLC 접속과 실제 관측값 대조는 사내 인수 항목이다.

첫 후보 `5a1a030`의 설치본 시험에서는 페이지가 있는 Radio 행에 표시되는 `조회 성공 · 반복 머리글 처리 1회`를 일반 성공 문구와 비교해 중단됐다. 시험의 기대값을 바로잡고 같은 빌드의 패키징된 프로그램으로 `python -m tools.device_settings_validation <AWQM.exe> <결과.json>`을 실행했다. 루프백 장비 여섯 대에서 전체 메뉴·짧은 표시와 반복 머리글, Radio 두 행, 후속 명령과 설정 보존을 확인했다. [첫 후보 CI](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46831888695)

The parsers support documented layouts for Radio summary, AP database, active APs, association, BSS and CPU load. All fixtures are invented using TEST-NET addresses and locally administered MACs. Device-specific output support is not established.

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
python -m awqm.probe bss path/to/local-bss-output.txt
python -m awqm.probe cpu path/to/local-cpu-output.txt
```
For the six base read-only commands (`cpu`, `radio`, `active`, `inventory`, `association`, `bss`), add `--diagnostics` to print raw-free structural parse diagnostics alongside the result (exit code `0` on parse success, `2` on parse or file read failure):
```
python -m awqm.probe radio path/to/local-radio-output.txt --diagnostics
.\AWQM.exe --validate-cli radio path\to\local-radio-output.txt --diagnostics
```
Default output is counts or CPU only. `--detail` prints parsed data locally; do not upload it to GitHub. By contrast, `--diagnostics` (and the local web UI `진단 정보 복사` button) emits only allowlisted structural metadata (`parser_contract`, `command_key`, `reason_code`, `warning_codes`, failure stage, line number and line shape where known, title/header/row/footer counts, capped title line positions up to 20, secondary total consistency, prompt/echo/`no paging` states, byte count, elapsed time, source kind, and `field_validated: false`) with zero raw CLI lines, AP names, SSIDs, IPs, MACs, usernames, or local file paths. Operators can review the diagnostics entirely within their organization. Use the collection time and controller-side values to validate the result on site. Unrecognized line wraps, missing count footers, permission errors and unsupported formats fail closed. No assumptions about TD/TM/TC time windows or Airtime. For physical Radio matching, require unique wired MAC, AAC and band/channel correspondence to an actual Radio ID. Conflicts remain unresolved; missing data does not indicate Down.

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

대상은 ArubaOS 8.10.0.24, 7240XM 관리 장비, AP-535이다. 2026-12-02 FUP-05에서 아래 일곱 명령의 HPE 공식 참조와 8.10 사용자 가이드를 다시 대조했다. 일부 명령 예시는 8.9/8.10 또는 이전 버전이다. 각 행에는 확인된 오프라인 파싱 범위, 실제 수집 진입점, 공개 근거에서 확인할 수 없었던 조건을 기록했다.

| ID 및 명령 | 오프라인 파서와 probe | 운영 수집 | 확인 근거와 남은 조건 |
| --- | --- | --- | --- |
| C10 `show lc-cluster global-events` | 출력 계약·파서·probe 보류 | 비활성 | 명령과 클러스터 이벤트 조회 용도는 명시돼 있다. 검토한 예시에 행 구조, 시간대, 잘림 판별 정보가 없어 사건 발생·종료를 판정할 수 없다. [HPE cluster](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-lc-cluster.htm) |
| D10 `show aaa cluster essid <SSID> mac <MAC>` | `aaa-cluster-essid --essid`로 기존 bucket/counters 하위 출력만 검사 | 비활성 | 8.10 사용자 가이드는 클러스터의 관리 장비에서 지정 단말의 A-UAC·S-UAC를 조회하는 용도를 설명한다. 명령 참조의 출력 예시는 `bucketmap`과 `counters`이며, 지원 문서의 단말별 예시는 `users`이다. `mac` 응답에서 대상·역할·완결성을 확인할 행 구조는 보류한다. [HPE 8.10 사용자 가이드](https://arubanetworking.hpe.com/techdocs/ArubaOS-8.x-Books/810/ArubaOS-8.10.0.0-User-Guide.pdf#page=406), [HPE 기본 조회 명령](https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Consolidated%20User%20Guide/cluster/using-basic-show-commands.html), [HPE ESSID](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-aaa-cl-essid.htm), [HPE 클러스터 지원 문서](https://support.hpe.com/hpesc/public/docDisplay?docId=sf000095864en_us&docLocale=en_US) |
| D11 `show ap debug client-info client-mac <MAC>` | `client-info-airtime`에서 TID 필드 구조·변화 수 검사. 선택 인수 `--client-mac`은 비교 파일에도 적용 | 비활성 | 출력에 명령 에코가 있으면 내부 드라이버 대상과 일치해야 한다. 802.11ax 예시에 Tx TID 필드가 있으나 단위·누적 범위·Rx·공유 전송시간·연속성이 확인되지 않았다. [HPE client-info](https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-debug-client-info.html) |
| D12 `show ap arm rf-summary ap-name <AP> verbose` | `rf-summary-verbose --ap-name`에서 명령 에코, 채널 표, 인터페이스 보고 필드 검사 | 비활성. 별도로 승인된 D04 유지 | 공개 예시는 채널·대역·ARM 배정·모드를 보여준다. `verbose` 채널 품질 이력의 개별 시점·단위·행 구조는 보류한다. 불완전하거나 상충하는 인터페이스 블록은 거부한다. [HPE RF summary](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-arm-rf-sum.htm) |
| V02 `show ap bss-table standby` | `bss-standby`에서 공통 BSS 표의 행 수와 연관 합계, AP 지정 시 해당 이름을 검사 | 비활성 | HPE의 8.9/8.10 표 예시는 active AP를 사용한다. 에코 없는 저장본은 공통 표의 구조만 확인한다. 같은 BSSID 중복, 다른 명령, 합계 불일치를 거부한다. 빈 표로 AP Down을 판정하지 않는다. [HPE BSS table](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-bss-table.htm) |
| D03 `show ap debug radio-stats ap-name <AP> radio <ID> advanced` | `radio-stats --ap-name ... --radio-id ...`에서 지정된 카운터와 보고 비율을 검사 | 기존 승인 Radio 한정, 기본 비활성 | 관리 프레임 수와 byte를 구분한다. 연결 세대와 수신 시각만으로 실제 counter epoch를 보증할 수 없다. 동일한 D03 표본 쌍에서 경계 카운터가 감소하거나 Radio 리셋 횟수가 증가하면 해당 구간의 RF08 관리 프레임 증가율 산출을 보류한다. [HPE radio-stats](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-dbg-rad-st.htm) |
| D07 `show ap port status ap-name <AP>` | `ap-port --ap-name`에서 유선 포트 상태·속도·duplex·패킷·byte 검사 | 기존 승인 AP 한정, 기본 비활성 | HPE 표 갱신 주기는 60초이다. AP 모델별 실제 업링크 번호·관측 구간은 별도 현장 승인 조건이며 스위치 반대편의 CRC는 추론하지 않는다. [HPE port status](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/sh-ap-port-stat.htm) |

모든 probe의 실행 형식은 `python -m awqm.probe <종류> <로컬 파일> [인수]`이다. 체크아웃에서 `python -m awqm.probe --help`로 현재 종류를 확인할 수 있다. 기본 응답은 건수와 범주를 제공한다. D11은 상세 출력에서도 MAC과 TID 원시값을 생략한다. 단위와 기간이 확인되지 않은 필드는 미확인 상태로 남긴다. 실제 장비 자료를 외부로 전달할 필요가 없다.

합성 회귀는 `tests/test_official_cli_parsers.py`, `tests/test_client_info_airtime.py`, `tests/test_live_radio_stats.py`, `tests/test_live_ap_ports.py`, `tests/test_cli_capabilities.py`, `tests/test_cause_candidates.py`에서 확인할 수 있다.

### Windows에서 공개 launcher 검증

체크아웃에서는 `py -3.13 launcher.py --validate-cli --help`, Windows 배포 ZIP의 `AWQM` 폴더에서는 `.\AWQM.exe --validate-cli --help`로 지원 종류와 인수를 조회한다. 두 실행 경로 모두 같은 오프라인 파서를 호출한다.

2026-12-02에 0.51.1 소스와 0.51.0 Windows ZIP의 실행 파일을 각각 임시 폴더에서 실행했다. 도움말은 종료 코드 0이었다. UTF-8 한글 경로의 합성 파일 `user 6.9%, system 7.7%, idle 85.4%`를 `--validate-cli cpu <파일>`에 입력했을 때 양쪽 모두 `cpu_percent=14.6`, `field_validated=false`, 종료 코드 0을 반환했다. 합계가 맞지 않는 `user 50%, system 50%, idle 85%`에는 양쪽 모두 오류와 종료 코드 2를 반환했다. 검증한 0.51.0 ZIP SHA-256은 `ea1effb0362fc8e719d0e0e31371abe1b3ed0fb90bbf195a16bc9447a098c6be`이며 소스 커밋은 `256719950fc36ad7d97bd5bbdcd75659861cc2b5`이다. [Windows 후보 빌드](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46691527235)
