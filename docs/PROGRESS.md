# AWQM development progress

The [current FUP-01–05 report](FOLLOWUP_DEVELOPMENT_REPORT_KO.md) traces the follow-up to the qualified 0.51.0 source, its tests and the gates that remain open. The [RD-01–08 report](REMAINING_DEVELOPMENT_REPORT_KO.md) preserves the 0.51.0 results. Baseline `4769d97` was qualified for v0.50.7 in [Windows CI 46676454352](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46676454352).

For 0.51.0, the developer cadence trial committed 12,000 of 12,000 valid slots across three staggered fleet passes. Ten Windows 11 Chromium sessions observed both subsequent fleet commits (20/20, commit-to-screen P95 1.248 s). The exact downloaded installer, dependency inventory and SBOM are bound to the source SHA in the run's `AWQM-candidate-evidence` artifact. The Korean report maps these results and outstanding field and full-retention gates to individual requirements.

RD-06 follow-up (2a8750c) added incident revisions and reviews as of a selected KST time, bounded asynchronous exports for all three dashboard report families, and a distinct seven-day certificate alert. Local coverage includes 17 incident tests, five queue tests, four HTTPS tests and twelve Chromium scenarios, including native downloads.

Final implementation `d206020` passed local Windows discovery (745 run, 744 passed, one non-Windows skip, 0 failures/errors, 107.346 s). `73d93af` verifies exact 30/7-day certificate thresholds. `d206020` fixes the intermittent reset when returning HTTP 403 for invalid local settings requests. [Intermediate six-job run](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46687574150) qualifies `32f956d`; the final candidate has its own full qualification, run link and artifact hashes.

## Historical v0.42.1-dev portable integration

The [v0.41 folder package](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/45536314896) and [single executable](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/45536519893) passed full candidate CI. On Windows 11, 10 synthetic operators completed 50 browser searches and dashboard reads with a render P95 of 0.482 seconds. The v0.42 candidate extends search across authorized diagnostic views, validates the comparison group used for client quality, and checks the SCM recovery policy before enabling startup. The 109,920,000-row trial remains deferred by the owner.

The previous 78.9% estimate below is historical. The v0.40 CSV blocker closed in Chromium run 45532402678. The v0.41 candidate adds separate Radio and incident pages, correct measurement and event timestamps, controller CPU recovery guards, bounded per-Radio aggregation, backup review checks and Windows service readiness/shutdown handling. The full retained-history trial was deferred by the owner pending local storage. Real Windows 11 service lifecycle, field attestation and the 72-hour run still require their own evidence.

The portable full qualification runs the single EXE checks and measures ten concurrent Chromium sessions against the synthetic inventory. The portable menu and service/manager restrictions remain in effect.

Planning is approved and complete. This is a provisional engineering estimate,
not a measured test-pass percentage or field readiness claim. Each of the ten
approved work packages is assigned equal weight (10% of the development scope).
Each package estimate reflects implementation, integration, test evidence and
remaining work. The estimate excludes the user's separately owned real-device
field validation and, per the owner's scope update on 2026-11-25, execution of
and assessment of the actual 72-hour continuous-operation trial. The trial is
user-owned and pending, not waived as a production-readiness claim. Windows
service lifecycle checks, shorter automated tests, capacity, security, and
remaining developer-side release gates stay in the development scope.

| WP | Area | Estimated completion | Main outstanding requirement |
|---|---|---:|---|
| 01 | Foundation | 100% | Maintain contracts and fixtures |
| 02 | Collector and scheduling | 95% | Complete CLI catalog and validated adaptive detail workflow |
| 03 | CLI and cluster integration | 88% | Peer/load, UAC/BSSID/session/roaming coverage and provenance |
| 04 | Database lifecycle | 88% | Privacy/evidence retention, full backup and operational scale |
| 05 | Analysis | 85% | Full cause catalog, validated input gates and incident review |
| 06 | Dashboard | 97% | Full client/incident views, WebSocket and end-to-end operation |
| 07 | Security | 85% | Full audit lifecycle, hardening, production authorization tests |
| 08 | Windows operation | 83% | Actual SCM lifecycle, installer/update/rollback and offline verification |
| 09 | Validation | 50% | Full regression, load, security and Windows/browser validation (72-hour trial: user-owned) |
| 10 | Distribution | 18% | Qualified release candidate and complete guides |

Arithmetic mean: 78.9% (provisional; no percentage awarded for transferring responsibility). These estimates will be updated from verified evidence;
a successful development build is not a passed production release gate.
v0.20 corrected Windows CI passed (135 tests, one platform skip); full synthetic capacity cycle and offline ZIP verification succeeded. v0.21 Windows CI and full capacity cycle passed. v0.22 Windows CI, full capacity cycle and history regression passed. v0.23 Windows CI and package build passed. v0.24 initial CI failed on SQLite fixture handle cleanup; corrected explicit closure; 157 tests (156 passed, one platform skip), full synthetic capacity and Windows ZIP build passed. v0.25 unit/integration and Windows package verification passed. v0.26 authenticated WSS and Windows package verification passed. v0.27 correlation regression and full synthetic capacity passed; package verification tracked in Actions. v0.28 aggregate RF03 evidence unit/integration and full synthetic capacity passed; Windows package tracked in Actions. v0.29 Windows CI, authenticated loopback HTTPS/WSS and ZIP verified. v0.30 representative retained-history benchmark (879,360 rows), Windows CI and ZIP passed; full-cardinality run pending. v0.31 Windows build and regression passed; dependency-audit job blocked on
reported advisories in Paramiko 4.0.0 and cryptography 49.0.0 (run 45520334108).
v0.32 pins Paramiko 5.1.0 and cryptography 50.0.2 and adds real loopback SSH/host-key regression plus frozen validation. v0.32 Windows CI and dependency audit passed (45525207273). v0.33 Windows CI and ZIP passed (191 tests, 190 passed, one platform skip), including AP anchor observations, synthetic capacity, HTTPS/WSS and representative retained history. v0.34 Windows CI and dependency advisory audit passed (45527318272). v0.35 adds stopped/disabled post-start data/log rollback, preserved newer trees and journaled resumption. Initial CI: two fault-injection fixture failures (Windows normalized path comparison); corrected in v0.36, repeat verification pending. v0.36 adds offline client-info TID layout/pair inspection and numeric contract hardening; no live Airtime. CI tracked in Actions. The user
will separately perform the 72-hour trial; keep the existing soak tool and
record its status as not executed by the developer, not passed. No production
release or real corporate equipment validation has been performed.


v0.36 Windows CI and exact dependency audit passed (45528221718). v0.37 fixes duplicate/retry aggregate invalidation and queue accounting, with four storage regression cases. CI pending; the provisional 78.9% estimate is unchanged until verified evidence warrants reassessment. Full retained cardinality and Windows service qualification remain open.


v0.38 adds representative actual Store lifecycle validation: 32 Radios / 120 minute cycles, durable stage interruption and restart, duplicate/revision safety, exact raw/aggregate verification, checksummed backup/restore and approved retirement on the restored synthetic copy. CI pending; 78.9% unchanged pending verified results and reassessment. Full-cardinality throughput and service qualification still open.


v0.39 fixes stale detail/search after menu navigation, isolates in-flight callbacks, and adds separate actual Chromium browser CI for operator/admin login, search/pagination, detail/history export, WSS and revocation at two viewports. CI pending; existing 78.9% estimate retained until verified evidence. Browser dependencies are excluded from build packaging.


v0.37.1 portable build and exact dependency audit passed (45530631175). v0.39.1 portable integration incorporates v0.39, including lifecycle and browser UI gates. Progress remains provisional 78.9%; no new production release or field qualification.


v0.40.0-dev: both v0.39 browser jobs failed at native login; fix HTML referrer policy while preserving strict Origin and CSRF; add observed POST status/Origin and negative HTTP regression. Repeat CI pending; estimate 78.9% unchanged.

v0.40.1-dev: include the complete v0.40.0-dev native browser form fix and strict Origin regression, preserving single EXE restrictions. Both v0.39 browser jobs failed at login. Repeat CI pending; 78.9% unchanged.

CI lane separation: change-aware source checks and independent browser checks for ordinary development; full frozen qualification only on explicit candidate requests. No gate removed, no progress credit before verification. CSV download browser regression remains open.

Quick CI test syntax corrected. Browser fixture now separates verified HTTPS export from native Chromium attachment download, with ephemeral key-scoped trust and exact byte checks. Repeat independent CI pending; no new feature-completion credit.

## 2026-12-01 개발 진행 기록 (`feature/unified-launcher`, `v0.50.1`)

- 기존 기준선 `b8849fcc4c84984df34f3c901cf8612e98864641` ([full CI 46608401226](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46608401226) 6/6 성공, Windows 655 tests: 654 passed, 1 non-Windows skip)에 이어 `FINAL-01`, `FINAL-02`, `FINAL-03` 구현 및 개발자 검증을 완료했다.
- **완료 작업 ID 및 변경 파일**:
  - `FINAL-01` (수집 대상↔원인 입력 정합성): `awqm/live_ap_ports.py`, `awqm/live_radio_stats.py`, `awqm/worker.py`, `awqm/cause_candidates.py`, `awqm/engine.py`, `tests/test_cause_candidates.py` — `validated_observation()`·`validated_detail_frame()` 추가, 물리 AP binding + 정확한 물리 Radio 번호(`0|1|2`) + 세대/연결/승인/120s freshness 검증, 다른 Radio·이전 연결·만료 기록 제외, 미확인 업링크/미확인 포트 상태 Down 해석 차단.
  - `FINAL-02` (`RF07` Neighbor 근거 및 복합 원인 정합성): `awqm/cause_candidates.py`, `awqm/incidents.py`, `awqm/incident_reports.py`, `awqm/static/diagnostic.js`, `tests/test_cause_candidates.py` — 실제 `LiveNeighbors.publish()` 반환 구조 연결, 미수집/빈 스캔/절단/모호/문맥 불일치/만료 구분, `overlap_ratio=1.0` 임의 부여 제거, `wifi_neighbor_explained` 누락·불명확 보류, 동일 문맥 `RF05`/`RF06`↔`RF07` 양방향 순서 무관 재평가(독립 복합 원인 공존 및 과거 revision·검토 보존).
  - `FINAL-03` (승인된 정규화 입력 서비스 연계): `awqm/cause_candidates.py`, `awqm/service_runtime.py`, `awqm/engine.py`, `tests/test_cause_candidates.py` — `config/cause-input-validation.json` 기본 비활성 로더(`load_cause_input_approvals`), `AttestedCauseInputProvider`(`airtime_contract`·`counter_epoch` 재사용으로 `measured`/`estimated`/`indirect` Airtime 구분 및 Counter Reset/출처 변경/승인 만료·철회 재평가), `service_runtime.build_cause_input_provider` → `run_service()` 연결, `Engine` 임의 dict/callable 우회 차단.
- **로컬 실행 테스트** (Ubuntu 24.04, Python 3.12 `.venv-awqm`, Node.js 22):
  - `PYTHONPATH=tests /home/antigravity/.venv-awqm/bin/python -m unittest tests/test_cause_candidates.py -v` → 12 ran, 12 passed, 0 failed/errored.
  - `/home/antigravity/.venv-awqm/bin/python -m unittest discover -s tests -p "test_*.py" -v` → 657 ran, 621 passed, 36 skipped (Windows-only), 0 failed/errored.
  - `node --check awqm/static/diagnostic.js` → 통과.
  - 미실행(별도 CI/인수 대상): Hosted Windows Server 2025 6-job CI (`[awqm-full]` 푸시 후 검증), 실제 Windows 11 x64 최종 배포 검증(Codex), `C10`/`D10 mac`/`D12 verbose`/`V02` 및 `D11`/Airtime/`D03`/`D07` 현장 출력·필드 의미 확정, 현재 후보 `retained-full`(109.92M행) 시험, 사내 WLC·AAA 및 72시간 연속 운영 검증. 정식 릴리스는 `v0.47.0` 유지(v1.0.0 배포 보류).

## 2026-12-01 FINAL-02R / FINAL-03R 진행 기록 (`feature/unified-launcher`, `v0.50.1`)

- 기준: `90782f07c245a75789829af56a6cc29600185bab` ([full CI 46615087771](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46615087771) 6/6 성공, Windows 657 tests: 656 passed, 1 non-Windows skip). 18:34 KST 검토에서 `FINAL-01` 완료 인정, 잔여 `FINAL-02R`/`FINAL-03R` 수행.
- **완료 작업 ID 및 변경 파일**:
  - `FINAL-02R` (저장된 Neighbor 반대 근거 만료·철회): `awqm/live_neighbors.py`, `awqm/incidents.py`, `awqm/engine.py`, `awqm/cause_candidates.py`, `tests/test_cause_candidates.py`, `tests/test_interest_ui_race.py` — 현재 게시된 유효 RF05/RF06만 RF07 반대 근거로 사용, 동일 Radio sample의 상대 문맥 변경·혼잡 종료·만료·빈/절단/모호 스캔·승인 철회 시 새 revision에서 철회 및 RF07 `UNKNOWN` 보류(확정 금지), 과거 revision·검토·peer 링크·독립 복합 원인 보존, UI/요약/HTML/CSV 동일 판단.
  - `FINAL-03R` (실제 서비스 공급 경로와 구체 문맥 결속): `awqm/cause_candidates.py`, `awqm/service_runtime.py`, `awqm/engine.py`, `awqm/live_radio_stats.py`, `awqm/live_ap_ports.py`, `awqm/live_clients.py`, `awqm/client_correlation.py`, `tests/test_cause_candidates.py` — `ServiceCauseInputAdapter`로 D03/D07/LiveNeighbors/LiveClients 보호 수집 결과를 `run_service()` 공급자에 연결(`measurement_source=None`), 모든 Counter 쌍의 AP/Radio/단말·source·generation·configuration·metric·unit·구간 결속, 시작 시 fail-closed + 자연 만료 + 실행 중 단방향 축소/철회(hot-enable 없음) + 재시작 안전, SQLite 기준 완전 스냅샷 철회로 캐시 축출·재시작 후 잔류 후보 제거.
- **로컬 실행 테스트** (Ubuntu 24.04, Python 3.12 `.venv-awqm`, Node.js 22):
  - `PYTHONPATH=tests /home/antigravity/.venv-awqm/bin/python -m unittest tests/test_cause_candidates.py -v` → 14 ran, 14 passed.
  - `/home/antigravity/.venv-awqm/bin/python -m unittest discover -s tests -p "test_*.py" -v` → 660 ran, 624 passed, 36 skipped (Windows-only), 0 failed/errored.
  - `node --check awqm/static/diagnostic.js` → 통과.
  - 미실행/별도 대상: Hosted Windows Server 2025 6-job CI(`[awqm-full]` 푸시 후 확인), 실제 Windows 11 x64 최종 EXE 검증, `C10`/`D10 mac`/`D12 verbose`/`V02`/`D11`·Airtime/`D03` Counter/`D07` 업링크 현장 자료, 현재 후보 `retained-full`(109.92M행), 사내 WLC·AAA, 72시간 운전. 양성 원인 경로는 합성 fixture 검증이며 실제 운영 결과가 아님. 정식 릴리스 `v0.47.0` 유지.

## 2026-12-01 FINAL-03R-INDIRECT-01 진행 기록 (`feature/unified-launcher`, `v0.50.1`)

- 기준: `1b57f886631aae86aed0ee32057737c0addc774f` ([full CI 46629111795](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46629111795) 6/6 성공, Windows 660 tests: 659 passed, 1 non-Windows skip). 19:50 KST 검토에서 `FINAL-02R` 및 `FINAL-03R` 서비스 연결/결속/철회/SQLite 재조정 완료 인정, 잔여 `FINAL-03R-INDIRECT-01` 수행.
- **완료 작업 ID 및 변경 파일**:
  - `FINAL-03R-INDIRECT-01` (간접 프레임 비중의 의미 분리 및 비교 구간 정합성): `awqm/live_clients.py`, `awqm/cause_candidates.py`, `awqm/incident_reports.py`, `awqm/static/diagnostic.js`, `tests/test_cause_candidates.py`, `tests/test_interest_ui_race.py` — `measured`/`estimated` Airtime 계약을 유지하면서 `indirect`에서는 수치 `airtime_percent`를 생성·전달·표시하지 않도록 분리, 정성 간접 후보(최대 `low`) 및 비-Airtime 보류 라벨(`indirect_frame_share=...pct_not_airtime`, `unaligned_indirect_comparison_cohort`, `insufficient_indirect_activity_evidence`) 적용, `LiveClients.validated_cause_cohorts`에서 전체 비정렬 사전 합산(`cohort_sent_total`)을 제거하고 §6.3 정렬 비교 집단(`target + valid_peers`, ≤30s, ≥80% 중첩, ≥2대 비교 가능 활성 단말, `_common_window`)만 분모로 사용, 과거 DB revision 비파괴 읽기 전용 레거시 표시 호환.
- **로컬 실행 테스트** (Ubuntu 24.04, Python 3.12 `.venv-awqm`, Node.js 22):
  - `node --check awqm/static/diagnostic.js` → 통과.
  - `PYTHONPATH=tests /home/antigravity/.venv-awqm/bin/python -m unittest tests/test_cause_candidates.py tests/test_interest_ui_race.py -v` → 19 ran, 19 passed.
  - `/home/antigravity/.venv-awqm/bin/python -m unittest discover -s tests -p "test_*.py" -v` → 662 ran, 626 passed, 36 skipped (Windows-only), 0 failed/errored.
  - 미실행/별도 대상: Hosted Windows Server 2025 6-job CI(`[awqm-full]` 푸시 후 확인), 실제 Windows 11 x64 최종 EXE 검증, `C10`/`D10 mac`/`D12 verbose`/`V02`/`D11`·Airtime/`D03` Counter/`D07` 업링크 현장 자료, 현재 후보 `retained-full`(109.92M행), 사내 WLC·AAA, 72시간 운전. 양성 원인 경로는 합성 fixture 검증이며 실제 운영 결과가 아님. 정식 릴리스 `v0.47.0` 유지.

## 2026-12-01 FINAL-03R-INDIRECT-02 진행 기록 (`feature/unified-launcher`, `v0.50.1`)

- 기준: `bab571252d4bdedfcedf0a76d277684ebeba0dca` ([full CI 46640245620](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46640245620) 6/6 성공, Windows 662 tests: 661 passed, 1 non-Windows skip). 21:07 KST 검토에서 `FINAL-03R-INDIRECT-01` 신규 계산·정렬·현재 표시 완료 인정, 잔여 `FINAL-03R-INDIRECT-02` 수행.
- **완료 작업 ID 및 변경 파일**:
  - `FINAL-03R-INDIRECT-02` (실제 기존 SQLite 보류 레코드 읽기 호환 및 신규 provenance 보존): `awqm/incidents.py`, `awqm/incident_reports.py`, `awqm/static/diagnostic.js`, `tests/test_cause_candidates.py`, `tests/test_interest_ui_race.py` — 신규 보류 저장 시 확인된 `method`(`measured`/`estimated`/`indirect`)를 최소 provenance로 보존, `method` 없는 실제 구버전 SQLite `below_occupancy_candidate_floor` + `airtime_percent=...` 과거 이력은 DB 변경 없이 읽기 단계에서만 측정 방식 미확인(`legacy_unverified_method_ratio(측정 방식 미확인 과거 기록)` / `과거 기록 비중(측정 방식 미확인 · 수치 Airtime 미검증)`)으로 표시, 명시 `indirect`와 검증된 `measured`/`estimated` 구분, 손상/누락 입력 안전 처리.
- **로컬 실행 테스트** (Ubuntu 24.04, Python 3.12 `.venv-awqm`, Node.js 22):
  - `node --check awqm/static/diagnostic.js` → 통과.
  - `PYTHONPATH=tests /home/antigravity/.venv-awqm/bin/python -m unittest tests/test_cause_candidates.py tests/test_interest_ui_race.py tests/test_incidents.py tests/test_incident_reports.py -v` → 32 ran, 32 passed.
  - `/home/antigravity/.venv-awqm/bin/python -m unittest discover -s tests -p "test_*.py" -v` → 664 ran, 628 passed, 36 skipped (Windows-only), 0 failed/errored.
  - 미실행/별도 대상: Hosted Windows Server 2025 6-job CI(`[awqm-full]` 푸시 후 확인), 실제 Windows 11 x64 최종 EXE 검증, `C10`/`D10 mac`/`D12 verbose`/`V02`/`D11`·Airtime/`D03` Counter/`D07` 업링크 현장 자료 및 간접 정성 규칙 정책 승인 검토, 현재 후보 `retained-full`(109.92M행), 사내 WLC·AAA, 72시간 운전. 정식 릴리스 `v0.47.0` 유지.
