# AWQM 자동 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **문서 버전 / 실행 모드**: `v1.2` / `AUTOMATIC_SEQUENTIAL`
- **활성 도구**: Antigravity (S10 통합 회귀 검증 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-06T22:00:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 검증 완료 단계**: `S09` (`VERIFIED`, 제품 SHA `4474234db901decd36ead2271f6ea787f8d4a542`)
- **현재 단계 / 상태**: `S10` (통합 회귀 검증 및 자동 최종 인계) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S09-05`
- **현재 체크포인트**: `S10-01`

## 다음 정확한 작업 1개

- **`S10-01`~`S10-05`**: 9개 RE 매트릭스 및 기준선 diff/민감정보 감사, 전체 합성 회귀(SSH/CLI/DB/규모), 4 WLC/2,000 AP/4,000 Radio/20,000 단말 Chromium 규모 검증, 정확한 제품 SHA(`4474234d`) 기준 Windows full CI(`windows-build.yml`, 6개 Job 전체) 실행·확인 후 `COMPLETED` 자동 최종 인계를 완료한다.

## 주의사항 및 범위 제한

- `S10`에서는 신규 제품 기능을 추가하지 않는다(확정 범위 내 확인 결함 수정만 허용).
- `S10-04` Windows full CI는 개발 후보 검증 전용(`.github/workflows/windows-build.yml`)만 실행하며, `main` 병합·태그·공개 릴리스/프리릴리스·배포 메일은 절대 수행하지 않는다.
- `FIELD_UNVERIFIED` / `WINDOWS_TRAY_UNVERIFIED` 상태를 유지하며 실제 WLC/AAA/72시간 연속 운영 검증은 사용자가 담당한다.
