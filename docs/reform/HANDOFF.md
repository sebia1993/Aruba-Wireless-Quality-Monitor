# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: 없음 (`active_agent: none` · S05 완료, 사용자 승인 대기)
- **갱신 시각 (KST)**: `2026-12-04T22:05:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **S05 검증 완료 제품 SHA**: `d3c59149829eb5b71ef552f82a41b9e96d80c630`
- **현재 단계 / 상태**: `S05` (RE-005 Active/Standby AP 및 단말 부하 분포 (B+C)) / **`AWAITING_APPROVAL`**
- **마지막 완료 체크포인트**: `S05-05`
- **다음 단계 착수 허용 여부**: `false` (명시적 `S05 결과 승인, S06 시작 승인` 수신 전까지 S06 착수 금지)

## 다음 정확한 작업 1개

- **사용자 승인 대기**: 사용자가 `S05` 결과를 검토한 뒤 `S05 결과 승인, S06 시작 승인`을 명시하면, 다음 세션에서 `PROGRESS.md`/`HANDOFF.md`에 S05 승인과 S06(`RE-009 실시간 관측 하위 메뉴 재구성 (B)`) 착수를 기록하고 **`S06-01`부터** 진행한다.

## S05 완료 핵심 요약

- **클러스터 연계 수집 (`S05-02`)**: 대표 WLC에서 `AP_LOAD`/`CLIENT_LOAD` 실행 전 `MEMBERSHIP` 15초 선행 페어링(`awqm/worker.py`), 데스크톱 30초 라운드 한도·CPU<70%·CLI 예산(150s/300s) 내 최대 3회 직렬 연계 및 시간 부족 시 분할·`budget_deferred` 재시도 계획(`awqm/local_diagnostics.py`), 다중 클러스터 그룹별 독립 대표 선정·분리 표시(`awqm/cluster.py`, `awqm/engine.py`).
- **엄격 검증·마지막 유효값·프리앰블 제거 원문 캡처 (`S05-03`)**: 기존 30초 정합·self/peer·멤버 IP·Total/행 합계·30초 공통창 상충 판정 및 원시 IP 비노출 계약 불변 유지; 부분 등록(`partial_cluster_registration`) 소계/Total 분리; `last_valid` 보존; VRRP passphrase·프로필명 제거 후 기존 `CaptureStore` 보호·한도 내 추가 SSH 없는 원문 열람 지원(`awqm/local_capture.py`, `awqm/desktop_operations.py`, `awqm/static/local-capture.js`).
- **보조 Active AP 집계 및 UI (`S05-04`)**: 공식 `cluster load` 불가 시 `show ap active details`+`show ap database long` 기반 검증 Active 소유 AP만 중복·충돌 제외 보조 집계(`awqm/cluster_load.py`, `standby=None`, `client` 미추정, 공식 Total 혼동·이종 시각 합산 금지); WLC별 비율·최대/최소 편차·범위·지연·`0`/미확인 구분 UI(`awqm/static/unified.js`, `unified.css`) 및 `DashboardPublication` 시그니처 반영(`awqm/service_runtime.py`).
- **클린 SHA 7개 게이트 전체 통과 (`S05-05`)**: `d3c59149829eb5b71ef552f82a41b9e96d80c630` 기준 전체 `unittest` 1,090건(1,089 pass, 1 skip), `t04_evidence` PASS(`B: 28/28`, `M: 11/11`), `aos810_replay_validation` PASS, S05 전용 Chromium UI(원문 모달 포함) PASS, `ui2_browser_validation` 8/8, `browser_validation` 14/14, `browser_device_validation` 27/27.

## 주의사항 및 범위 제한

- `S06`~`S10`은 아직 미승인 상태다. 명시적 승인 전 코드 변경이나 다음 단계 착수를 금지한다.
- `main` 병합, 태그 생성, 릴리스 발행, 이메일 발송 금지 (`origin/main`은 `9c67b237fe1c018734a2edd3264ef305bcc067cf` 불변 유지).
- 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
