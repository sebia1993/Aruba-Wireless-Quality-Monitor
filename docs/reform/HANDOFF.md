# AWQM 자동 순차 기능 개편 작업 인계 (HANDOFF)

## 최종 완료 지점

- **문서 버전 / 실행 모드**: `v1.2` / `AUTOMATIC_SEQUENTIAL`
- **최종 상태**: **`COMPLETED`** (`S00`~`S10` 전체 11/11 단계 **`VERIFIED`**)
- **완료 시각 (KST)**: `2026-12-06T22:20:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **최종 제품 코드 SHA**: `4474234db901decd36ead2271f6ea787f8d4a542` (RE-001~RE-009 전체 구현 완료)
- **Windows Full CI 통과 후보 SHA**: `582dee692847fd39b101406fa0ddd8b817b91f64`
- **Windows Full CI 실행**: https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47652828315 (attempt 1, 6/6 Job 성공: `windows`, `standard-user-launch`, `installed-app`, `service-lifecycle`, `dependency-audit`, `browser-ui`)
- **후보 단일 `AWQM.exe` CI 아티팩트**: `AWQM-unified-installer` (`AWQM.exe` SHA-256 `b5fbd1152fd7714d7da3aa7d9039d8eefc989973284c7c4d867bf8b4304438b4`, 공개 릴리스 아님)
- **소유자 승인 현장 테스트용 프리릴리스 (`v1.0.26-rc.1`)**:
  - 소스 SHA: `322f871aeecda379684569a5080035a24eec5d55` (`VERSION.txt=1.0.26`) · Windows Full CI: https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47655868688 (6/6 Job 성공)
  - 프리릴리스 페이지: https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.26-rc.1 (`isPrerelease: true`)
  - 직접 다운로드: https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/download/v1.0.26-rc.1/AWQM.exe (`AWQM.exe` 44,542,976 bytes, 공개 재다운로드 SHA-256 일치: `fe994f846d7896a6e9a46aa27033433646f81ae7180102c22bda7d9ab26200cc`)
- **현장 검증 상태**: **`FIELD_UNVERIFIED` / `WINDOWS_TRAY_UNVERIFIED`**

## 다음 소유자(사용자) 작업

1. **현장 인수 확인 ([S10.md 체크리스트](evidence/S10.md#3-사용자-현장-확인-체크리스트-및-알려진-한계-s10-05))**:
   - GitHub Actions `47652828315`의 `AWQM-unified-installer`에서 개발 후보 `AWQM.exe`를 내려받아 SHA-256 대조 후 실제 Windows 11 PC에서 설치/업데이트·트레이·사내 WLC 4대 연동·72시간 연속 운영을 확인한다.
2. **별도 승인 결정 (미실행 범위)**:
   - 현장 확인 후 `main` 병합, 버전 태그, GitHub 정식/프리릴리스 게시, 배포 메일 발송 여부를 별도로 지시한다.

## 보존·금지 경계 확인

- `main` 병합, 태그 생성, GitHub Release/Prerelease 게시, 배포 메일 발송은 일절 실행하지 않았다.
- 실제 사내 WLC/AAA/운영 DB에 접속하지 않았으며, 저장소·증거 문서에 민감정보·원시 CLI·비공개 BSS 합계를 포함하지 않았다.
- `FIELD_UNVERIFIED` 및 `WINDOWS_TRAY_UNVERIFIED` 상태는 실제 현장 확인 전까지 유지한다.
