# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: none (S06 완료, 사용자 승인 대기 중)
- **갱신 시각 (KST)**: `2026-12-04T22:43:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 승인 완료 단계**: `S05` (`APPROVED`, 제품 SHA `d3c59149829eb5b71ef552f82a41b9e96d80c630`)
- **현재 단계 / 상태**: `S06` (RE-009 실시간 관측 하위 메뉴 재구성 (B)) / **`AWAITING_APPROVAL`**
- **S06 검증 완료 제품·테스트 SHA**: `e8333be436b4b0a99e7998aef8360d16057382e2`
- **마지막 완료 체크포인트**: `S06-05`
- **현재 체크포인트**: `S06-05` (모든 체크포인트 및 7개 clean-SHA 검증 게이트 통과)

## S06 완료 요약 (승인 대기)

- **객체 중심 3탭 구조 (`WLC` | `AP` | `단말`)**: `awqm/observations_view.py`, `awqm/operations_queries.py`, `awqm/desktop_operations.py`, `awqm/diagnostic_web.py`, `awqm/static/diagnostic.js`, `awqm/static/unified.js`, `awqm/static/unified.css`에 WLC/AP/단말 3탭 및 상세 드로어, AP 보조 보기(`물리 AP` | `전체 Radio 비교` | `SSID / BSSID`), 공통 `수집 진단` 드로어를 구현함(CLI 기반 6탭 미생성).
- **엄격 분리·보안·비수집 경계**:
  - 물리 AP는 Wired MAC·AAC 검증 ID(`view.ap_index`) 기준만 집계하며 opaque HMAC `ap_token`만 노출(원시 Wired MAC 비노출). 미식별 원본 Radio/저장 Radio/Desktop 출처 AP는 `.obs-unidentified-box`로 엄격 분리.
  - 단말 탭은 일반 Association 집계와 승인된 Health/SNR/Retry 상세를 분리하며 단말별 `Airtime` 미지원·미수집을 명시. 보호된 단말 접속 이력은 Service `admin` 전용.
  - Service `operator`에게 WLC `management_ip`·원시 SSID/BSSID·원시 CLI 원문 비노출, 모든 관측 화면 전환/필터/원문 열람에서 추가 SSH 0회.
  - 기존 메인 메뉴(`AP 품질 관측`·`사용자 분석`·`RF 분석`) 및 기존 Desktop `#observations` 캐시/원문 경로는 S07/S08 전환 전까지 호환 유지.
- **Clean-SHA 7개 검증 게이트 통과 (`e8333be436b4b0a99e7998aef8360d16057382e2`)**: 전체 unittest `1,099 ran` (`1,098 passed`, `0 failed`, `1 skipped` — 4 WLC/2,000 AP/4,000 Radio 합성 규모 포함), `t04_evidence` PASS, `aos810_replay_validation` PASS, S06 전용 Chromium UI 검증 PASS, `ui2_browser_validation` 8/8 PASS, `browser_validation` 14/14 PASS, `browser_device_validation` 27/27 PASS. 상세 증거는 [evidence/S06.md](evidence/S06.md) 참조.

## 다음 정확한 작업 1개

- **사용자 명시 승인 대기**: 사용자가 **`S06 결과 승인, S07 시작 승인`**을 지시하기 전까지 어떠한 제품 코드 변경이나 S07 착수도 수행하지 않는다.
- 승인 수신 시 **`S07-01` (RE-006 실시간 관측 및 분석 메인 메뉴 통합)** 착수: S06 대응표를 바탕으로 `AP 품질 관측`·`사용자 분석`·`RF 분석`의 모든 이력·Neighbor·정밀 예약·장애 링크·관심 대상·검색·직접 상세 URL 경로가 S06 3탭/종합 현황에서 손실 없이 동작함을 확인한 뒤 해당 3개 중복 메인 메뉴를 제거한다.

## 주의사항 및 범위 제한

- `main` 병합, 태그 생성, 정식 릴리스, 이메일 발송 금지.
- 사내 실제 WLC/AAA, 현장 승인 데이터, Windows 11 현장 트레이·브라우저, 72시간 연속 운영은 **`FIELD_UNVERIFIED`** 유지.
