# 로컬 운영 대시보드 복원 검증 기록

정식 v1.0.13에서 사용자가 확인한 수집·결과 표시를 기준으로 삼았다. 시작 당시 원격 main과 정식 태그의 소스는 `a86f4b81f23269e35cc1e5a076b9a0abfa0fb38b`였다. 작업 브랜치 `fix/local-dashboard-without-handoff`는 이후 AP 표 수정 후보 `f67041f0bf78d35e35dfb0863ae44431adce385e`에서 분기했다. 최초 후보를 검증하는 동안 v1.0.16이 정식 게시되어 새 main `85cf2f3feed573dcb3faa00686472d38b2c40daa`와 안정판 소스 `62ecaf1b1fd85e9ad5feaecb5043ac30eff33c43`를 통합했다. **최종 후보 버전은 1.0.17**이며 트레이 상태, 일반 수집 원문 보기, CLI 콘솔을 포함한다.

## 운영자 흐름

1. 로컬 최초 실행 또는 비밀번호 입력이 필요한 경우 장비 설정이 열린다. 기존 장비와 계정이 준비되면 일반 진입 시 운영 대시보드가 열린다. 명시적으로 로컬 장비 설정을 열면 기존 설정 화면으로 이동한다.
2. WLC 카드에 이름·관리 IP, 연결·관측 상태, 장비 마지막 성공 시각이 표시된다. CPU와 활성 연결 수에는 각 명령이 마지막으로 완전히 성공한 값·시각이 표시된다. 마지막 성공값을 유지한 경우 이전 값 표시를 붙인다. 최근 수집 오류는 기존 이력에서 다섯 건을 표시한다.
3. 카드에서 AP, Radio, SSID / BSSID, 명령 결과를 선택하면 해당 장비의 첫 페이지가 열린다. 원문 보기 이탈 시 기존 캡처를 해제한다. 로컬 점검을 서비스로 옮길 때는 운영 설정의 Windows 서비스 관리에서 전환을 명시적으로 요청한다.

## 변경 및 참고 범위

| 영역 | 변경 파일 | 적용 내용 |
|---|---|---|
| 수집 상태/API | `awqm/device_monitor.py`, `awqm/device_web.py` | 명령별 완전 성공값을 선별하고 시각·현재/이전/미측정 상태를 제공 |
| 화면 | `awqm/static/devices.html`, `devices.js`, `devices.css` | 대시보드, 오류, 선택 장비 상세, 포커스 유지 및 서비스 관리 위치 |
| 회귀 | `tests/test_device_monitor.py`, `tests/test_shared_device_account.py` | 마지막 완전 성공·재접속·입력 검증·읽기 부작용 |
| 실행 증거 | `tools/browser_device_validation.py`, `tools/device_settings_validation.py`, `.github/workflows/windows-build.yml` | 데스크톱·모바일 지연 응답, 설치된 EXE의 카드와 SSH 횟수, 브라우저 종료 후 수집 |
| 버전·사용 안내 | `VERSION.txt`, `awqm/__init__.py`, `README.md`, 본 보고서 | 후보 식별과 로컬/서비스 사용 절차 |

참고 커밋 `664cc7a3c31675325605ab18f187de16a4176ba0` 중 카드·메뉴·검증 절차를 최신 화면 구조에 맞춰 적용했다. 기존 파서, 수집 스케줄, 서비스 수집권, HTTPS 인증, 설치 런처와 데이터베이스 스키마는 이번 화면 복원의 변경 대상에서 제외했다. 최신 캡처 정리, run_id 검사, 진단 필드 정제, 검색과 정식 v1.0.13 업그레이드 검증을 사용한다.

## 초기 대시보드의 로컬 합성 실행 결과

| 실행 | 기대값 | 관찰값 | 종료 코드 |
|---|---|---|---|
| 지시서 §10.1의 10개 unittest 모듈 | 전부 통과 | 112개 통과 | 0 |
| `tools.browser_device_validation` | 같은 탭·각 WLC/표 첫 행 일치, 포커스 유지 | 4대 × 4개 표 × 2개 화면 크기에서 32회 일치. 느린 조회·검색 및 초기 응답 도착 후에도 선택 유지 | 0 |
| `tools.device_settings_validation launcher.py ... --wait-for-refresh --browser-dashboard` | 기존 6개 SSH 세션으로 조회 유지 | CPU 20%, 연결 8개, 각 명령 성공 시각 일치. 카드 이동 전후 로그인 7→7, CLI 47→47, 시작·중지·전환 요청 0. 브라우저 종료 뒤 Radio 다음 주기 수집 | 0 |
| `tools.aos810_replay_validation`의 실제 Chromium 재생 | 정상 두 행 저장·표시, 불일치 비공개 | SQLite·API·화면 2행 일치, 독립 열 너비 5개 명령, 합계 불일치에서 새 Radio 행 0개 | 0 |

로컬 브라우저 시험은 설치된 Chromium을 사용했다. 화면 증거는 브라우저 결과 파일명 뒤 `-1280.png`, `-390.png`에 저장된다.

## 후보 식별과 현장 인수

Windows 전체 검증 실행에서 브랜치와 `headSha`를 확인한다. 같은 실행의 `AWQM-candidate-evidence/candidate.json`에 들어 있는 `source_sha`와 `installer_sha256`을 단일 `AWQM.exe`와 대조한다. 설치·업데이트 증거는 `AWQM-standard-user-launch-evidence`, 설치된 앱의 관측·SSH 횟수는 `AWQM-installed-web-evidence`, 화면과 회귀 결과는 `AWQM-browser-evidence`에 남는다.

사용자가 보고한 정상 수집은 기존 정식 v1.0.13에서의 확인이다. 새 후보의 현장 인수 상태는 **FIELD_UNVERIFIED**다. 실제 WLC·AAA 연결, 장비별 숫자·성공 시각, 서비스 전환 없이 상세 이동, 브라우저 재실행 후 다음 주기 갱신, 사내 Windows 11과 72시간 운영을 현장에서 확인한다.
