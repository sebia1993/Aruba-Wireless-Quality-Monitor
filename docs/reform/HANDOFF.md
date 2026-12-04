# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S06 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-04T22:14:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 완료 단계**: `S05` (`APPROVED`, 제품 SHA `d3c59149829eb5b71ef552f82a41b9e96d80c630`, 원격 HEAD `124240e91355504a847c5a5e2095d0c70f3b25e8`)
- **현재 단계 / 상태**: `S06` (RE-009 실시간 관측 하위 메뉴 재구성 (B)) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S06-01`
- **현재 체크포인트**: `S06-02`

## 다음 정확한 작업 1개

- **`S06-02`~`S06-04`**: `awqm/observations_view.py`, `awqm/operations_queries.py`, `awqm/desktop_operations.py`, `awqm/diagnostic_web.py`, `awqm/static/unified.js`, `awqm/static/unified.css`, `awqm/static/diagnostic.js`에 WLC/AP/단말 3탭 객체 중심 실시간 관측 API·UI, 물리 AP 상세(인벤토리·Radio/RF·SSID/BSSID·연결 단말·이력) 및 미식별 출처 관측 분리, 단말 권한·보유 범위 고지, AP 보조 보기(전체 Radio 비교·SSID 전체 집계·BSSID 검색), 공통 수집 진단 화면을 구현한다.

## 주의사항 및 범위 제한

- 이번 세션은 **S06 (RE-009)만** 수행한다. S07(메인 메뉴 3개 제거)·S08(전역 필터/원문 간소화)·S09~S10 변경은 섞지 않는다.
- 신규 `실시간 관측` UI에 CLI 기반 6개 탭을 만들지 않고 **WLC / AP / 단말 3탭**으로 구성한다. 기존 Desktop `#observations` 캐시 표·원문 접근 경로와 기존 메인 메뉴는 S07/S08 전환 전까지 호환 유지한다.
- 미승인 상세·원시 Wired MAC·원시 단말 MAC·Service 비관리자 관리 IP/원시 SSID·BSSID 노출 금지, 추가 SSH 0회, 수집/저장하지 않은 정보(예: 단말 Airtime) 제공 주장 금지.
- 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행하며 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
