# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: none (S07 완료, 사용자 승인 대기 중)
- **갱신 시각 (KST)**: `2026-12-04T23:20:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 승인 완료 단계**: `S06` (`APPROVED`, 제품 SHA `e8333be436b4b0a99e7998aef8360d16057382e2`)
- **현재 단계 / 상태**: `S07` (RE-006 실시간 관측 및 분석 메인 메뉴 통합 (B, RE-009 반영)) / **`AWAITING_APPROVAL`**
- **S07 검증 완료 제품·테스트 SHA**: `76af575d8182440850ce90c84164eb27fd8d904a`
- **마지막 완료 체크포인트**: `S07-04`
- **현재 체크포인트**: `S07-04` (모든 체크포인트 및 7개 clean-SHA 검증 게이트 통과)

## S07 완료 요약 (승인 대기)

- **3개 중복 메인 메뉴 제거 및 기능 무손실 통합**:
  - `awqm/static/diagnostic.html`, `awqm/static/diagnostic.js`, `awqm/static/unified.js`에서 **`AP 품질 관측`(`radios`), `사용자 분석`(`clients`), `RF 분석`(`rf`)** 3개 독립 메인 메뉴와 중복 렌더러를 제거함.
  - 기존 기능 전체를 `종합 현황`(RF 추세·대역별/채널별 분포·WLC 카드→실시간 관측 AP 드릴다운) 및 `실시간 관측` 3탭(`AP 상세` 직접 `RF Neighbor 관측`·대역/채널 요약·Radio 이력 왕복, `전체 Radio 비교` `위험 관측`·`위험 이력` 버튼, `단말` 탭 15개 컬럼 전체·`refresh_after` 자동 갱신·탭별 검색어 독립 기억)으로 완결 이관.
  - 기존 장애 메뉴(`장애 분석`, `장애 및 이력` — S09까지 유지), `NOC 상황판`, `장비 설정`, `운영 설정`, `운영 관리`, 통합 검색(`#global-search`), `관심 대상`, 직접 상세 URL(`/#radio/<id>`, `/#client/<id>`, `/#incident/<id>`), CSV/HTML 보고서, API·권한·감사·추가 SSH 0회 계약 100% 유지.
- **Clean-SHA 7개 검증 게이트 통과 (`76af575d8182440850ce90c84164eb27fd8d904a`)**: 전체 unittest `1,100 ran` (`1,099 passed`, `0 failed`, `1 skipped`), `t04_evidence` PASS (`B 28/28`, `M 11/11`), `aos810_replay_validation` PASS, S07 전용 Chromium UI 검증 PASS, `ui2_browser_validation` 8/8 PASS, `browser_validation` 14/14 PASS, `browser_device_validation` 27/27 PASS. 상세 증거는 [evidence/S07.md](evidence/S07.md) 참조.

## 다음 정확한 작업 1개

- **사용자 명시 승인 대기**: 사용자가 **`S07 결과 승인, S08 시작 승인`**을 지시하기 전까지 어떠한 제품 코드 변경이나 S08 착수도 수행하지 않는다.
- 승인 수신 시 **`S08-01` (RE-007 관측 필터 및 CLI 원문 간소화)** 착수: 종합 현황 전역 `관측 범위 적용`/`범위 초기화`/`SSID별 관측` 정리 및 WLC 선택기 개선, 대상별 즉시 필터 및 초기화 정리, 일반 관측 목록에서 수집 출처 표·구조 진단·원문 버튼 분리(공통 `수집 진단` 경로 유지 및 기존 원문 ①②③·보관·폐기 규칙 보존).

## 주의사항 및 범위 제한

- `main` 병합, 태그 생성, 정식 릴리스, 이메일 발송 금지.
- 사내 실제 WLC/AAA, 현장 승인 데이터, Windows 11 현장 트레이·브라우저, 72시간 연속 운영은 **`FIELD_UNVERIFIED`** 유지.
