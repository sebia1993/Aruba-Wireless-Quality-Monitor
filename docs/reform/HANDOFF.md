# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S08 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-05T00:25:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 승인 완료 단계**: `S07` (`APPROVED`, 제품 SHA `76af575d8182440850ce90c84164eb27fd8d904a`, 원격 HEAD `b11f2de3173e87fe24f1adc284843410e5775af2`)
- **현재 단계 / 상태**: `S08` (RE-007 관측 필터 및 CLI 원문 간소화 (B, RE-009 반영)) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S07-04`
- **현재 체크포인트**: `S08-01`

## 다음 정확한 작업 1개

- **`S08-01`~`S08-04`**: `diagnostic.html`, `diagnostic.js`, `devices.html`, `devices.js`, `local-capture.js`, `observations_view.py`, `unified.css`에서 종합 현황 전역 필터 버튼 제거 및 등록 WLC `<select>` 즉시 적용, 대상별 즉시 필터(debounce/Enter · `6GHz`/`미확인` 대역 · 정확한 SSID 선택), 일반 관측 목록에서 수집 출처 표·구조 진단·원문 버튼 분리 후 공통 `수집 진단` 통합을 구현한다.

## 주의사항 및 범위 제한

- 이번 세션은 **S08 (RE-007)만** 수행한다. S09(장애 관리 3탭 통합·수동 조사) 및 S10 변경은 섞지 않는다.
- 기존 장애 메뉴(`장애 분석`, `장애 및 이력`)는 S09까지 유지하고, 기존 원문 ①②③·수집 시점 고정·중지 후 재열기·계정/세션 변경 시 폐기·캡처 만료 사유·추가 SSH 0회 계약을 보존한다.
- 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
