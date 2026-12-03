# 로컬 운영 대시보드 복원 검증 기록

검증 대상은 `fix/local-dashboard-without-handoff`의 `1703434a30cc5ddc85c3ab734b931fe627807de7`다. 검증 후 보관한 화면과 결과는 문서 브랜치 `docs/local-dashboard-qualification`에 기록했다. [후보 소스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/1703434a30cc5ddc85c3ab734b931fe627807de7) · [Windows 전체 검증 실행 47064416339](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47064416339)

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
| 최신 정식판 대비 추가 보존 | `awqm/cli_tables.py`, `docs/CLI_PARSER_CONTRACTS.md`, `tests/test_counted_table_legends.py`, `tests/test_local_row_preview.py`, `tools/aos810_replay_validation.py`, `tools/collect_once_validation.py` | 앞선 AP 파서 후보의 반복 머리글·열 너비·합계 검사 |
| 최신 정식판 업데이트 시험 | `tools/installed_app_validation.py` | 공개 v1.0.16 설치 파일 해시를 추가해 일반 사용자 업데이트를 검증 |

참고 커밋 `664cc7a3c31675325605ab18f187de16a4176ba0` 중 카드·메뉴·검증 절차를 최신 화면 구조에 맞춰 적용했다. 기존 AP 표 수정은 이전 후보에서 가져왔다. 그 밖의 파서와 수집 스케줄, 서비스 수집권, HTTPS 인증, 설치 런처와 데이터베이스 스키마는 이번 화면 복원의 변경 대상에서 제외했다. 최신 캡처 정리, run_id 검사, 진단 필드 정제, 검색과 정식 v1.0.13과 v1.0.16 업그레이드 검증을 사용한다.

## 최종 후보의 로컬 합성 실행 결과

| 실행 | 기대값 | 관찰값 | 종료 코드 |
|---|---|---|---|
| 지시서 §10.1의 10개 unittest 모듈 | 전부 통과 | 120개 통과 | 0 |
| `tools.browser_device_validation` | 같은 탭·각 WLC/표 첫 행 일치, 포커스 유지 | 4대 × 4개 표 × 2개 화면 크기에서 32회 일치. 느린 조회·검색 및 초기 응답 도착 후에도 선택 유지 | 0 |
| `tools.device_settings_validation launcher.py ... --wait-for-refresh --browser-dashboard` | 기존 6개 SSH 세션으로 조회 유지 | CPU 20%, 연결 8개, 각 명령 성공 시각 일치. 카드 이동 전후 로그인 7→7, CLI 47→47, 시작·중지·전환 요청 0. 브라우저 종료 뒤 Radio 다음 주기 수집 | 0 |
| `tools.aos810_replay_validation`의 실제 Chromium 재생 | 정상 두 행 저장·표시, 불일치 비공개 | SQLite·API·화면 2행 일치, 독립 열 너비 5개 명령, 합계 불일치에서 새 Radio 행 0개 | 0 |

로컬 브라우저 시험은 설치된 Chromium을 사용했다. 화면 증거는 브라우저 결과 파일명 뒤 `-1280.png`, `-390.png`에 저장된다.

Windows CI의 합성 WLC 화면을 아래에 첨부한다. 첫 카드의 CPU와 활성 연결 수는 모두 정상 0이다. 데스크톱 화면에서는 세 번째 카드의 이전 연결 수와 네 번째 카드의 미측정 상태를 함께 확인할 수 있다.

![데스크톱에서 본 WLC별 현재값·이전 값·미측정](local-dashboard-qualification/browser-device-result-1280.png)

[모바일 390×844 화면 보기](local-dashboard-qualification/browser-device-result-390.png)

## 인수 항목별 근거

| 항목 | 판정 | 확인 결과 |
|---|---|---|
| A01 같은 로컬 탭 | PASS | 일반 진입과 메뉴 이동 후 주소 유지. 준비된 계정은 대시보드, 신규·비밀번호 필요·명시적 장비 설정은 설정 화면으로 진입 |
| A02 WLC별 숫자·시각 | PASS | 6대 루프백 장비 모두 CPU 20%, 활성 연결 8개. 두 지표의 시각을 각 명령의 원본 성공 시각과 개별 대조 |
| A03 0·미측정·이전 값 | PASS | 정상 0/0을 표시. 성공 이력 없음은 미측정. 합성 부분 응답과 실패 후 완전 성공값 17·4와 당시 시각 유지 |
| A04 네 가지 상세 이동 | PASS | 4대 × 4개 상세 × 데스크톱·모바일, 총 32번 해당 WLC·표·첫 행 확인. 이전 검색·페이지 해제 및 지연된 조회·검색 응답 경합 검증 |
| A05 탐색의 수집 영향 | PASS | 카드 탐색에서 새 SSH·CLI·수집 시작/중지·서비스 전환 모두 0. 캡처를 유지한 상태에서 대시보드 이동 시 캡처 해제 1회, 남은 캡처 0, 수집 중지 0 |
| A06 브라우저 종료 후 정기 수집 | PASS | 브라우저 프로세스를 닫은 뒤 API 폴링 없이 다음 Radio 명령을 실제 루프백 세션에서 확인 |
| A07 서비스 관리와 보호 조건 | PASS | 운영 설정에서만 전환 버튼 표시. 로컬 종료 대기 중 수집 차단, 승인한 HTTPS로 명시적 이동, 토큰·referrer 미전달 확인 |
| A08 진단·원문·검색 | PASS | 원문·정규화·파싱 표와 체크표, 실행별 캡처 격리·폐기·만료, 캐시 검색 및 지연 응답 검증 |
| A09 Radio 합계·기존 값 | PASS | 일치한 2행이 SQLite·API·브라우저에 도달. 불일치에서는 새 Radio 행 0, 직전 성공 상태 유지 |
| A10 반응형·키보드 | PASS | Chromium 1280×800과 390×844. 데이터 갱신 중 버튼 포커스 유지, Enter로 선택한 장비 상세 열기 |
| A11 설치·업데이트 보존 | PASS | Windows 일반 사용자 첫 설치, 같은 다운로드 EXE 재실행, 기존 창 복원, 시작 메뉴 재실행 통과. 정식 v1.0.13과 v1.0.16 각각에서 1.0.17로 업데이트한 뒤 장비 주소·DPAPI 계정·SSH 키·수집 주기와 알림 설정 일치 |
| A12 동일 후보 검증 | PASS | Windows 전체 검증 6개 작업 성공. 실행의 HEAD, 후보 영수증의 소스, 표준 사용자 설치 파일과 전달용 단일 EXE의 SHA-256 일치 |

## 후보 식별과 현장 인수

후보 `AWQM.exe`는 **43,414,016바이트**이며 SHA-256은 `0670a05608be278807cfe6b180f8970361c5ff310861e8089e495e1a61af3b7e`다. 공개 릴리스와 main 병합은 소유자의 별도 승인 대상으로 남겼다. 수신자에게는 압축 해제 없이 이 EXE를 내려받는 방법을 제공한다. CI에서 원본을 재대조할 때는 [후보 패키지](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47064416339/artifacts/15699558314)와 [동일 빌드의 영수증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47064416339/artifacts/15699507202)을 사용한다.

| Windows 전체 검증 작업 | 판정 | 실제 관찰 |
|---|---|---|
| windows | PASS | 전체 테스트 1,015개 중 1,014 통과·비Windows 전용 1개 제외. 오프라인 파서 및 단일 설치 파일 빌드 |
| standard-user-launch | PASS | 일반 사용자 신규 설치 및 재실행, v1.0.13→1.0.17과 v1.0.16→1.0.17 업데이트 성공 |
| installed-app | PASS | 설치한 앱의 실제 Edge 화면에서 6개 카드를 조회. 로그인 7→7, CLI 명령 47→47, 6개 SSH 세션 유지. 브라우저 종료 후 다음 Radio 주기 실행 |
| service-lifecycle | PASS | 격리 Windows 호스트에서 실제 서비스 등록·재시작·업데이트·롤백 성공 |
| dependency-audit | PASS | 동일 후보의 의존성 감사 통과 |
| browser-ui | PASS | 작은 화면·키보드·선택 경합·원문 열람·10개 브라우저 합성 부하 검증 성공 |

[설치된 앱의 화면과 루프백 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47064416339/artifacts/15699801466) · [일반 사용자 설치 및 업데이트 결과](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47064416339/artifacts/15697894149)

### 실행 방법과 결과 파일

| 실제 실행 | 확인 결과 | 종료 코드 |
|---|---|---|
| `python -m unittest discover -s tests -v` | 검증 의존성이 갖춰진 로컬 환경에서 1,015개 실행, 1,014개 통과. `test_non_windows`는 Windows에서 적용 대상이 아니어서 1개 제외 | 0 |
| `python -m tools.browser_device_validation --output browser-device-result.json` | Chromium에서 카드 32회, 읽기 41회·검색 3회, 상태 변경 0회. 카드에서 v1.0.16 일반 관측 원문을 다시 열 때 추가 수집 0회. 계정 변경 시 기존 열람 권한 회수 | 0 |
| `python -m tools.aos810_replay_validation` | 독립 열 너비 5종 및 Radio 정상 2행이 SQLite·API·화면에 도달. 합계 오류·진단용 표에서는 새 측정 0행 | 0 |
| `python -m tools.device_settings_validation launcher.py loopback-source.json --wait-for-refresh --browser-dashboard` | 별도 임시 사용자 프로필과 루프백 SSH 6대로 숫자·시각과 다음 주기 확인. 로컬에서 가상환경의 데스크톱 자식 프로세스 시작이 실패해 Windows 기본 Python으로 같은 소스를 재실행 | 0 |
| `python -m tools.device_settings_validation "$app" device-settings-result.json --wait-for-refresh --browser-dashboard` · `python -m tools.collect_once_validation "$app"` | 같은 빌드의 설치된 Windows 실행 파일에서 정상값, 원문 미리보기, 합계 오류 처리·SQLite 저장 검증. 일반 사용자·개별 시나리오의 결과 파일을 같은 실행에서 회수 | 0 |

작업 브랜치의 주요 커밋은 `c20bf56`(완전 성공값과 시각), `57d4eec`(대시보드·상세 이동), `3e16b6c`(초기 후보 검증), `1703434`(v1.0.16 통합 및 1.0.17 후보)다.

Windows 전체 검증 실행에서 브랜치와 `headSha`를 확인한다. 같은 실행의 `AWQM-candidate-evidence/candidate.json`에 들어 있는 `source_sha`와 `installer_sha256`을 단일 `AWQM.exe`와 대조한다. 설치·업데이트 증거는 `AWQM-standard-user-launch-evidence`, 설치된 앱의 관측·SSH 횟수는 `AWQM-installed-web-evidence`, 화면과 회귀 결과는 `AWQM-browser-evidence`에 남는다.

사용자가 보고한 정상 수집은 기존 정식 v1.0.13에서의 확인이다. 새 후보의 현장 인수 상태는 **FIELD_UNVERIFIED**다. 실제 WLC·AAA 연결, 장비별 숫자·성공 시각, 서비스 전환 없이 상세 이동, 브라우저 재실행 후 다음 주기 갱신, 사내 Windows 11과 72시간 운영을 현장에서 확인한다.
