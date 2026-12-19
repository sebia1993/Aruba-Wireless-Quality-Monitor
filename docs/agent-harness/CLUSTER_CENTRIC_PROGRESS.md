# AWQM 클러스터 중심 통합 조회 검증 원장

범위: `feature/cluster-centric-monitoring`. MM 수집 목록에 따른 관리 영역과 별개다. 클러스터 판정은 기존 승인·수집 주기의 `show lc-cluster group-membership` 근거를 재사용한다. 설정된 표시 그룹과 관측 클러스터는 동일 장비 집합이 확인될 때만 표시명을 연결한다.

## 반영 내용

- 관측 클러스터, 수동 표시 그룹, 단독 WLC, 미확인 WLC 선택을 공통 화면 상태로 연결했다. 브라우저는 실제 장비 정보를 저장하는 대신 계정 범위 참조를 사용한다. 일시적으로 소속 근거가 만료되면 확인된 마지막 후보 이름을 남기되 새 데이터를 제공하거나 조회 범위를 넓히지 않는다. 소속 종료가 원장에서 확인된 저장 클러스터만 이유를 표시하고 전체 서비스 WLC로 복귀한다.
- 서버에서 등록된 세대, 유일한 소속, 재생 가능한 시간 범위를 확인한다. WLC 목록·수집 진단·AP·Radio·SSID·단말과 사건 목록·근거·마스킹 내보내기는 필요한 경로에서 소속을 적용한다. 장비 등록과 배경 수집은 같은 상태로 둔다.
- Hang 현재 요약은 해당 소속 시간 내의 소유자 측정만 사용한다. 과거 Hang 사건은 발생 당시 소유 장비와 기록된 소속 구간이 일치할 때만 포함한다. Hang 레코드가 존재한다는 이유로 다른 시각 AP 현재 상태를 표시하지 않는다. Desktop이 별도 서비스에 위임할 때는 서비스가 자기 원장으로 해당 범위를 검증하며, 자동 범위가 검증되지 않으면 전체 결과로 대체하지 않는다.
- 단말 현재값은 동일한 클러스터 소속과 유효한 시각에 수집한 기존 Association 테이블에서 고유 단말을 중복 제거한다. 여러 WLC의 숫자나 24시간 최고 숫자를 합하지 않는다. 같은 MAC의 상충된 식별은 기존 로직에서 확정 숫자와 구분한다. 기존 Radio 합산은 별도 근거로 유지한다.
- 최근 24시간 고유 단말 최대는 공식 소속이 연속 확인되고 전체 구성원 관측 시각 차이가 45초 이내인 집계만 SQLite에 보관한다. 평균/최대 수치 옆에 측정 범위를 표시한다. 다른 그룹, 교체된 등록 세대, 부분 측정, 중복 재생 상충은 제외하며, 집계 수치와 시각만 보관한다. 테이블은 기존 데이터 삭제 없이 추가하고 최근 관측 보관은 48시간으로 정리한다.

## 검증 명령

```bash
PYTHONPATH=tests python -m unittest test_rf_store test_rf_live_integration test_rf_cluster_analysis test_cluster_scope_summary test_observation_scope test_hang_store test_hang_web test_hang_local_api test_hang_delegation_flow test_diagnostics_refresh test_cluster_scope_client
PYTHONPATH=tests python -m unittest discover -s tests
python -m tools.ui3_observation_scope
python -m tools.ui3_return_incidents
python -m tools.ui3_mobile_observations
```

### 시험 상태

| 구간 | 현재 근거 | 남은 인수 |
| --- | --- | --- |
| T01–T12 | 합성 상호 소속 4+2, 분리, 범위 검증, 인증 Service 브라우저에서 확정 2대 조회·브라우저 새로고침 복원·근거 만료 상태. 수동 표시 그룹 호환. | 원장 소속 종료·일시 만료의 브라우저 분리 검증 완료, 실장비 미실행 |
| T13–T19 | 현재 단말 정확 일치 집계, CPU·메모리 값과 측정 수, 누락/0/상충 구분, SQLite 재개방 후 24시간 시간 정렬 최고값. | 모든 AP/Radio·SSID/BSSID 집계의 실제 대규모 데이터 검증 |
| T20–T27 | 기존 합성 failover·소속 세대 회귀, 만료 시 다른 범위로 확장하지 않음, 오래된 등록 세대 배제. | 현장 failover 후 장기간 소속/통계 비교 |
| T28–T33·T44 | 과거 소속 구간 기반 Hang 조회, 다른 클러스터 사건 상세·내보내기 거부, 인증 Service 브라우저·수집 진단. | Windows Desktop 서비스 위임을 포함한 모든 경로, 실제 UI·파일 내보내기 인수 |
| T34–T39·T43·T45 | 수동명 무변경, 추가 SQLite 스키마, 같은 그룹 등록 세대 확인, API 교차 범위 차단, 합성 경로에서 추가 SSH 없음. | 최종 Windows 설치·업그레이드·롤백, 24시간 및 큰 환경 종합 성능 |
| T40–T42 | 정확 후보 전체 회귀를 별도 깨끗한 checkout에서 수행. | 최종 후보·병합 결과 각각 정확 SHA에서 Windows 6개 job, 분리 프로젝트 합류 충돌 확인 |

현장 SSH·장비 상태·실제 Windows 11의 화면/설치는 검증하지 않았다(`FIELD_UNVERIFIED`). 필수 검증이 모두 증명되기 전에는 main 병합·정식 배포·완료 통지하지 않는다.

합성 SQLite 조회 측정: 15초 간격 5,760개 전체 코호트에 대해 200회 순차 조회에서 최대값 500을 확인했다. 예시 실행 중앙값 1.71ms, P95 2.48ms였다. 이 측정은 대규모 실제 장비·동시 접속 또는 Windows 실행을 대신하지 않는다.

## T01–T45 항목별 근거

`로컬`은 합성 로컬 근거로, 현장 또는 전체 배포 통과를 뜻하지 않는다. 시험 이름은 `tests/`의 파일과 케이스 축약이다.

| 항목 | 인수 조건 | 근거 / 제외 범위 |
| --- | --- | --- |
| T01 | 4대 WLC 클러스터 자동 식별 | 로컬: test_rf_cluster_analysis.g01, Chromium RF 4+2 |
| T02 | 2대 WLC 클러스터 자동 식별 | 로컬: 같은 시험에서 독립 2대 셋 |
| T03 | 다중 클러스터 자동 분리 | 로컬: 같은 시험의 그룹별 순위·범위 |
| T04 | 단독 WLC 조회 | 로컬: test_observation_scope.standalone_mm_unknown |
| T05 | 미확인 WLC 조회 | 로컬: 같은 시험에서 미확인 조회의 비확장 |
| T06 | MM 집계 제외 | 로컬: 같은 시험에서 관리 장비를 서비스 대상에서 제외 |
| T07 | 클러스터 선택 및 전체 구성원 조회 | 로컬: Chromium 실제 선택·2개 WLC 카드 |
| T08 | 클러스터 하위 개별 WLC 조회 | 부분: 선택 상태/개별 WLC 회귀, 관측 그룹 하위 클릭의 종단 증거 보강 |
| T09 | 전체 서비스 WLC 조회 | 로컬: Chromium 전체 조회와 종료 복귀 |
| T10 | 화면 전환 시 조회 범위 유지 | 로컬: 관측 범위 Chromium에서 탭 전환, 진단·Hang 링크 |
| T11 | 프로그램 재시작 후 조회 범위 복원 | 부분: 브라우저 새로고침/북마크 확인, 네이티브 프로세스 재시작 미검증 |
| T12 | 삭제된 클러스터 선택 상태 복구 | 부분: 원장 종료 Chromium 복귀 통과, 네이티브 재시작 미검증 |
| T13 | AP 중복 집계 방지 | 로컬: test_observation_scope.4_plus_2_inventory, 물리 MAC 병합 |
| T14 | Radio 중복 집계 방지 | 로컬: test_rf_cluster_analysis.zero_missing_and_duplicate_anchor |
| T15 | 단말 중복 집계 방지 | 부분: 중복·상충 분리 통과. 실제 다중 세션 판별 불가(아래 계약) |
| T16 | SSID/BSSID 집계 정확성 | 부분: test_client_count_aggregation.filtered_scope_and_bss_count_separation; 모든 실제 SSID/BSSID 합산 미검증 |
| T17 | 클러스터 전체 부하 중복 합산 방지 | 로컬: test_cluster_load_distribution.multi_cluster, 대표값 하나만 사용 |
| T18 | CPU 및 메모리 집계 정확성 | 로컬: test_cluster_scope_summary.partial_samples, Chromium 카드 |
| T19 | 24시간 최대값 집계 정확성 | 부분: test_rf_store.durable_aligned_cluster_client_peak, SQLite 재열기·충돌·타 그룹 제외. 미관측 구간은 최고값 보장 안 함 |
| T20 | WLC Down 시 클러스터 유지 | 로컬: test_rf_cluster_analysis.outage_and_reopen |
| T21 | WLC Hang 시 클러스터 유지 | 부분: 연결 불능 합성 경로, 실제 WLC Hang 재생 없음 |
| T22 | AP Failover 및 Anchor 변경 | 부분: test_rf_cluster_analysis.same_name_in_independent_groups_and_anchor; 실제 failover 없음 |
| T23 | 단말 Anchor 변경 | 부분: test_client_count_aggregation.cross_wlc_duplicate_and_conflicting_roaming; 세션 단일 원천 없음 |
| T24 | 대표 수집 WLC 변경 | 로컬: test_cluster.representative_handover |
| T25 | 멤버십 부분 수집 및 파싱 실패 | 로컬: test_rf_cluster_analysis.one_way_and_alias 및 unaligned_or_stale |
| T26 | 멤버십 정보 불일치 | 로컬: test_rf_cluster_analysis.ambiguous_split_does_not_relabel_history |
| T27 | 실제 클러스터 구성 변경 | 부분: test_rf_live_integration.outage_unconfirmed_slot_reuse_key_change, 물리 교체 미검증 |
| T28 | 클러스터별 장애 현황 조회 | 로컬: test_observation_scope.incident_workspaces_receive_pre_filtered |
| T29 | 클러스터별 장애 이력 조회 | 로컬: test_observation_scope.incident_membership_window_and_detail_filter |
| T30 | 클러스터별 Hang 탐지 결과 조회 | 부분: test_observation_scope.cluster_hang_routes 및 Chromium 직접 HTTPS; 네이티브 위임 미검증 |
| T31 | AP 집중 모니터링 조회 범위 | 로컬: test_observation_scope.interests_keep_management_list |
| T32 | 클러스터별 수집 진단 | 로컬: test_observation_scope.observed_scope_limits_collection_diagnostics 및 Chromium |
| T33 | 클러스터별 엑셀 및 CSV 내보내기 | 부분: test_observation_scope.owner_at_sample_time_and_export_formats, Hang CSV/기존 RF XLSX Chromium; 완전한 파일 교차 인수 없음 |
| T34 | 기존 사용자 설정 보호 | 로컬: test_observation_scope.observed_cluster_catalog_is_independent_of_manual_groups |
| T35 | 기존 설정 백업 및 복원 | 부분: test_rf_store.upgrade_ingest_reopen_and_backup_restore 및 기존 로컬 회귀, 설치 백업 인수 없음 |
| T36 | 기존 데이터베이스 마이그레이션 | 부분: 같은 SQLite 업그레이드/재열기 시험, Windows 설치 전환 없음 |
| T37 | 대규모 AP 및 단말 조회 성능 | 부분: Chromium 624 AP와 SQLite 5,760 표본 측정, 공동 최대 단말/동시 사용 미검증 |
| T38 | SSH 및 CLI 수집 부하 회귀 검증 | 부분: Chromium 범위 변경과 RF fixture 추가 SSH 0, 실제 수집 부하 미측정 |
| T39 | 다른 클러스터 데이터 혼입 방지 | 로컬: test_observation_scope.alternating_registered_groups, Chromium 다른 Hang 직접 ID 거부 |
| T40 | 기존 전체 기능 회귀 테스트 | 이전 제품 SHA cf4faeb Linux 2,484 중 2,437 통과/47 건너뜀; 현재 문서·시험 추가 이후 정확 SHA 재검증 별도 |
| T41 | Windows EXE 빌드 및 실행 검증 | 미검증: 최종 SHA Windows 6/6, Windows EXE 빌드·실행 |
| T42 | 다른 개발 프로젝트와의 병합 충돌 검증 | 미검증: 별도 프로젝트·최신 main 통합 후보 교차 검증 |
| T43 | 클러스터 선택과 백그라운드 감시 독립성 | 부분: 합성 브라우저 선택 게시에 SSH 0; 장시간 백그라운드 비교 없음 |
| T44 | 과거 장애 발생 당시 클러스터 이력 보존 | 로컬: 사건 발생 당시 소유자·구간 유지, test_observation_scope.cluster_hang_routes; 원장에서 입증 불가하면 제외 |
| T45 | API 조회 범위 검증 및 잘못된 요청 처리 | 로컬: test_observation_scope.standalone_mm_unknown_expired_and_wrong_group, Chromium 404 제한 |

### 고유 단말과 실제 동시 세션은 다른 지표

`show ap association`의 현재 파서는 활성 여부와 MAC, AP, BSSID, SSID, 선택 필드 AID·접속 경과·Num Assoc만 읽는다. 서로 다른 WLC가 같은 위치의 같은 MAC을 보고하면 고유 단말 하나다. 다른 위치에서 같은 MAC을 보고하면 로밍 재관측, 스냅샷 시차, 실제 복수 연결 중 무엇인지는 이 필드만으로 확정할 수 없다. 행 단위 AID·경과·Num Assoc 차이도 WLC 간에 독립 세션을 증명하지 않는다.

따라서 현재 값과 24시간 최대값은 상충 없는 **확정 고유 활성 단말**이며 접속 세션 합계가 아니다. 상충한 MAC은 별도 수치에만 반영하며 확정 수·최고값에 넣지 않는다. 합성 시험은 같은 위치의 AID/경과 차이는 중복, 다른 위치에서의 동시 활성 표시는 미확정, 비활성 표시는 제외임을 증명한다. 사용자가 선택한 보수적 표시 기준에 따라 화면은 이 값을 ‘소속 미확인 N대 (합계 제외)’라고 분리한다. 이번 범위에는 실제 복수 세션 수가 없다. 나중에 실제 복수 접속 구분을 추가하려면 지원 버전이 제공하는 세션 식별 근거나, 중복·로밍·실제 복수 연결을 판별할 수 있는 장비 측 확인을 갖춘 비식별 표본이 필요하다. 새 주기/명령을 추가하거나 근거 없이 두 행을 두 세션으로 추정하지 않았다.
