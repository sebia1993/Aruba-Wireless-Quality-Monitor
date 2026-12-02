# AWQM 후속 개발 결과

## 1.0.5 로컬 운영 대시보드 검증 후보

| 운영 흐름 | 변경 파일 | 개발자 검증 항목 |
|---|---|---|
| 장비 설정·실시간 관측에서 대시보드 열기 | `awqm/static/devices.html`, `devices.js`, `devices.css` | 같은 탭에서 한 번 클릭해 등록한 장비와 최근 수집 오류를 확인한다. 장비가 없는 화면에서는 장비 등록으로 이동한다. 서비스 전환 도구는 운영 설정에서 연다. |
| WLC별 CPU·활성 연결 수 확인 | `awqm/device_monitor.py`, `awqm/device_web.py`, `tests/test_shared_device_account.py` | 항목별 최신 성공 값과 시각을 보존한다. 실측 0, 미측정, 일부 명령 실패 후 이전 값을 구분한다. |
| 장비별 AP·Radio·SSID / BSSID·명령 결과 열기 | `tools/browser_device_validation.py`, `tools/device_settings_validation.py` | 브라우저에서 네 장비를 반복 선택하고 선택 장비와 관측표를 대조한다. 루프백 SSH에서 화면 전환 전후의 로그인·CLI 횟수와 다음 60초 수집을 검사한다. |
| 일반 Windows 계정에서 사용 | `tools/installed_app_validation.py`, `tools/hosted_standard_user_validation.ps1`, `.github/workflows/windows-build.yml` | 설치된 앱과 Edge로 대시보드를 열고 빈 상태를 확인한다. CI의 설치 파일 및 일반 사용자 검증 기록에서 동일 파일의 SHA-256을 대조할 수 있다. |

추가 회귀 조건은 수집기가 예외로 멈춘 직후의 마지막 값과 느린 조회 응답이 도착하는 동안의 장비 전환이다. 전자는 이전 값과 시각을 표시해야 하고, 후자는 마지막으로 선택한 WLC의 표를 표시해야 한다.

사내 인수 항목은 Aruba 7240XM 4대에서 표시값·성공 시각과 장비별 상세를 대조하고 AP-535 Radio의 다음 갱신을 확인하는 것이다. 구조 진단에 표시되는 명령별 실패는 해당 장비의 **명령 결과**에서 확인한다.

## 1.0.4 Windows 현장 시험 후보

SSH 수신기가 Aruba의 전체 페이지 메뉴와 청크 경계에서 뒤늦게 도착한 메뉴 뒷부분을 처리한다. 고정폭 데이터의 들여쓰기와 최종 본문 기준 페이지 위치를 보존한다. 명령별 표 구획, 합계, 화면에 표시되는 실패 위치와 회귀 결과는 [CLI 검증 기록](CLI_VALIDATION.md)에서 확인할 수 있다. 설치 제품 버전은 1.0.4다.

사내 장비에서 확인할 사항은 기본 관측 5종의 성공 여부와 마지막 성공 시각이다. 후보 파일의 SHA-256, 최종 커밋과 Windows 검증 실행은 이 빌드의 후보 식별 정보에 기록된다.

## 1.0.3 Windows 검증 후보

1.0.2 후보를 적용한 뒤에도 로컬 **실시간 관측 → 구조 진단**에서 `MULTIPLE_TABLE_BLOCKS`가 발생했다는 보고를 받고 해당 수집 경로를 확인했다. 사내 장비 자료 없이 재현한 조건과 현장 발생 조건의 일치 여부는 사내 인수 항목이다.

| 범위 | 변경 및 검증 |
|---|---|
| 기본 무선 관측 5개 | `awqm/cli_tables.py`에서 범례 도중이나 주 합계 뒤에 SSH가 확인한 페이지 경계, 원래와 동일한 머리글, 해당 단계에 맞는 다음 레코드가 모두 있을 때 이어 읽는다. RC1에서 실패한 5개 명령 × 2개 구간의 입력을 원본 행·값과 대조했다. |
| 독립된 표와 미완성 응답 | 다른 표, 추가 데이터 행, 두 번째 주 합계, 페이지 전환 증거가 없는 반복, 머리글만 남고 끝난 응답은 거부한다. SSH 수신기에서 진행 문자를 보낸 뒤 본문·경계가 파서로 전달되는 경로도 검사했다. |
| 운영자 확인 | `awqm/device_web.py`와 `awqm/static/devices.js`에서 진단 상세에 응답한 로컬 수집기 버전과 명령별 마지막 시도를 표시한다. 구획 감지 단계와 페이지 경계 유무에 따른 안내를 Chromium에서 확인했다. |

이전 후보의 설치 제품 버전은 1.0.2다. 새 후보는 기존 설치를 업데이트하도록 제품 버전을 1.0.3으로 올렸다. [사내 확인 절차](CLI_VALIDATION.md)

## 1.0.2 Windows 검증 후보

| 현장 증상 | 수정 및 개발자 검증 |
|---|---|
| SSH 종료 시 소켓 오류 10038 | `awqm/device_profiles.py`와 `awqm/collector.py`에서 SSH 전송 계층과 소켓의 종료 순서를 수정했다. Windows의 실제 루프백 SSH에서 정상 종료와 중지를 각각 10회 반복했다. 수집 도중 상대가 끊었을 때는 단절을 감지하고 다시 연결해 CPU 응답을 읽었다. |
| 여러 표 구획 감지 | `awqm/cli_tables.py`에서 머리글·열 경계와 명령별 합계·범례를 구별한다. 문서 형식의 입력으로 합계 뒤 범례, 마지막 대시선, 독립된 두 번째 표와 행 수 불일치를 검사한다. |
| SSID / BSSID 행 줄바꿈 | 문서에 명시된 BSS 범례와 제한된 전달 모드 열의 줄바꿈을 처리한다. 개발용 수집 한 회차에서 여섯 명령이 모두 성공하고, Radio 3개와 BSS 2개의 식별자가 화면용 결과에 반영되는지 확인했다. |
| 사내 오류 확인 | `awqm/cli_response.py`와 장비·관리 화면에서 실패 단계·줄 번호·줄 유형을 확인할 수 있다. 두 화면의 표시와 복사 기능을 Chromium에서 검증했다. 사내 CLI 원문이나 장비 정보를 외부에 보낼 필요가 없다. |

사내 Aruba 7240XM·ArubaOS 8.10.0.24·AP-535에서 관측값과 재시작을 대조하는 절차는 [CLI 검증 안내](CLI_VALIDATION.md)에 있다. 기본 Radio 수집 주기는 60초다. 이 빌드의 소스 SHA, 설치 파일 SHA-256 및 CI 실행 링크는 CI가 생성하는 결과 보고서 끝에 기록된다.

## 1.0.0 배포 범위

설치 후 실제 WLC를 등록하거나 관리자가 지정한 운영 대시보드를 연다. 운영 수집 엔진·저장소·보고서에서 모의 실행과 데이터 생성 경로를 제거했다. 이전 설정과 실제 관측 데이터는 유지하며 기본 Radio 수집 주기는 60초다. 회귀 시험에 쓰는 가상 장비와 출력 예시는 개발 환경에서만 사용한다.

배포 전 Windows CI가 소스 회귀, 설치 파일 구성, 브라우저 화면, 일반 사용자 설치·업데이트, 서비스 복구 및 의존성을 검사한다. 이 빌드의 전체 소스 SHA와 설치 파일 SHA-256은 후보 아티팩트의 마지막 절에 기록된다. 실제 사내 장비·AAA, 현장 Windows 11 및 72시간 연속 동작은 사용자 인수 범위다. [정식 릴리즈와 검증 결과](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.0)

## 0.51.2 변경 및 검증

사내 7240XM 4대와 AP-535, ArubaOS 8.10.0.24를 대상으로 0.51.1에서 이어서 수정했다. Radio 기본 수집 주기는 60초다. 운영 상태와 원인 판정은 이미 수집한 자료를 사용한다.

| 대상 | 변경 사항 |
|---|---|
| WLC 버전 | `show version`에서 숫자 버전 뒤의 선택적 `LSR` 표기를 인식한다. 관리자 CLI 매트릭스에서 기준 버전과 현재 연결에서 최근 확인한 버전·수신 시각을 대조할 수 있다. |
| RF08 관리 프레임 | 같은 두 D03 표본 사이에서 Radio 리셋 횟수가 증가하면 그 구간의 관리 프레임 증가율 판정을 보류한다. AP01 리셋 근거를 보존하며 다음 연속 표본에서 RF08을 다시 평가한다. |
| AP02 유선 업링크 | 승인한 포트마다 기대 속도를 지정할 수 있다. 같은 물리 포트의 활성 링크끼리 속도를 비교한다. AP-535의 하드웨어 지원 속도와 D07에서 받은 실제 링크 상태를 구별한다. [설정과 판정 예시](AP_PORT_OBSERVATION.md) |
| 관리자 UAC·RF 화면 | 단말 접속 이력에는 사용자 앵커 역할의 관측·충돌·미확인 상태를 표시한다. D04 상세 화면에서는 조사를 유발한 Radio와 보고 대역·채널이 일치하는 행을 표시한다. |

구현 커밋은 [WLC 버전 인식](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/e727dcf), [RF08 리셋 구간](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/94d3aad), [AP-535 업링크](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/4890c2e), [UAC·RF 상세](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/720dd1e) 순서다. 통합 후보의 전체 커밋 SHA, Windows CI 주소 및 설치 EXE의 SHA-256은 CI 아티팩트 `AWQM-candidate-evidence`의 `candidate.json`과 보고서 마지막 절에서 확인할 수 있다. 실제 사내 장비, 대상 PC 및 72시간 인수는 기존 현장 검증 범위다.

## 이전 후보 0.51.1의 FUP-01~05 결과

이전 소스에서 쓰던 `python -m awqm.scale_validation`은 1.0.0부터 개발 환경에서 `python -m tools.scale_validation`으로 실행한다.

아래의 FUP 표와 시험 수치는 0.51.1의 기록이다. [0.51.1 소스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/54544134d8e79c9f88c9f9275432e972d9507003) · [0.51.1 Windows CI](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46737476586)

## 기준선과 후보 식별

후속 개발을 시작할 때 로컬과 원격 기능 브랜치는 모두 `256719950fc36ad7d97bd5bbdcd75659861cc2b5`(0.51.0)이었다. 원격 main은 `6528aa6823c7d5e1c5ad2dafab5ef4576d8e7151`, 정식 릴리즈는 v0.50.1, 최신 프리릴리즈는 v0.50.7이었다. 0.51.0의 Windows 회귀는 745건 중 744건 통과, 비Windows 전용 1건 건너뜀이었다. 기존 후보를 설치한 PC에서 후속 수정을 구별할 수 있도록 패치 버전을 올렸다. [기준선 CI](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/46691527235) · [기존 RD별 구현 근거](REMAINING_DEVELOPMENT_REPORT_KO.md) · [원본 명세](https://drive.google.com/file/d/10uncOf1nGIjtJ_baNNvrIhMd221yCsV_/view)

현재 후보의 소스 전체 SHA·해시·실행 주소는 동일한 Windows CI에서 생성한 `AWQM-candidate-evidence/REMAINING_DEVELOPMENT_REPORT_KO.md`의 마지막 절과 `candidate.json`에 들어간다. 받는 파일은 `AWQM-unified-installer/AWQM.exe` 하나다. 공급망 대조 범위는 설치 파일, Python 빌드 의존성 고정 목록, native runtime과 빌드 SBOM이다. [검증 절차](VALIDATION.md)

## FUP 및 FR 인수 상태

모든 행의 초기 소스는 위 0.51.0 커밋이다. 아래 상태는 개발자 시험과 사용자 인수를 구분한다.

| ID | 관련 FR·시험 | 결과와 근거 | 남은 조건 |
|---|---|---|---|
| FUP-01 | FR-11 · T07 | 관리자 수집 중지·재개에 기존 Aruba 계정으로 재인증한다. 서버가 같은 세션·대상·동작·revision에서만 60초간 한 번 쓸 수 있는 증거를 발급한다. 로그인과 인증 횟수·검증기·WLC 부하 제한을 공유한다. `awqm/auth.py`, `diagnostic_web.py`, `operations.py`, `static/diagnostic.js` 및 Chromium에서 승인·거부 경로를 검사한다. [운영 절차](OPERATIONS.md) | 인증용 WLC 자체가 중지된 경우 기존 로컬 관리자 재개 절차를 사용한다. 실제 AAA 부하와 사내 인증 정책은 사용자 인수다. |
| FUP-02 | FR-03/05/07 · T02/T04 | 승인된 공통 상위 사건은 같은 WLC의 시간대가 맞는 부하·상호 RF 관측과 하위 사건 revision으로 묶인다. `080daa0`이 물리 AP 교체, 다른 Radio의 수동 예약 및 수동·자동 동시 접수에서 대표 선정을 바로잡았다. 4 WLC 혼합 시험과 중단·재시작 회귀를 포함한 82건 통과. [선별 계약](MANUAL_JOBS.md) | WLC 간 동일 이름·채널을 근거로 사건을 합치지 않는다. 계정 관심 목록의 서비스 전체 사용은 정책 승인 대기다. |
| FUP-03 | FR-01~12 · T01~08 | T04의 판정 목록과 정답·오탐 수, T06의 Chrome·Edge 화면 시험, T07의 직접·비동기 보고서 권한·수명 검사를 추가했다. 수집 중 10개 세션과 100개 혼잡 AP 시험은 기존 경로를 그대로 실행한다. [정답 목록·테스트 매핑](FOLLOWUP_ACCEPTANCE.md) | 브라우저 DPI 에뮬레이션은 대상 Windows 디스플레이 드라이버 인수와 구분한다. 현장 RF 정확도는 미측정이다. |
| FUP-04 | FR-10 · T05 | **verification_pending**. 현 후보의 109,920,000행 시험은 미실행 1건이다. 아래에 실측 공간과 재현 조건을 기록했다. | 전용 로컬 SSD가 필요하다. 대표 시험과 과거 버전의 결과는 전체 규모의 현 후보 합격 근거에서 제외한다. |
| FUP-05 | 전체 FR | 추적표 첫머리에 현재 상태를 연결하고 12월 1일의 4단계 표·옛 EXE 명령을 역사 기록으로 표시했다. 소스 규모 시험과 실행 가능한 CLI probe를 구분했다. [공개 CLI 계약](CLI_VALIDATION.md) · [추적표](V1_REQUIREMENTS_TRACKER.md) | 제조사 출력이나 의미가 확정되지 않은 명령은 기존 보류 상태다. |
| FR-01 · 클러스터 | T01~03 | 독립 WLC 수집·보호 경로 재사용 | C10 및 실제 역할 확인 |
| FR-02 · 식별 | T01~03 | 승인 앵커·물리 AP·Radio 및 중복 보류 유지 | D10 MAC 및 V02 standby 전용 출력 |
| FR-03 · 적응형 수집 | T02/T04 | FUP-02 대표 재선정·수동 조사 보장, 기존 상한·60초 기본 수집 유지 | 개인 관심의 전체 선별 사용과 현장 부하 |
| FR-04 · 단말/Airtime | T04 | 정성 간접 후보, 유휴·혼잡 정상 단말·Airtime 출처 검증 | 실제 단위·방향·구간과 추정 모델 |
| FR-05 · RF/인프라 | T04 | 보호된 범위에서 근거 정합과 예약 대표 검증 | D03/D07/D11 및 D12 상세 의미 |
| FR-06 · 원인 분석 | T04/T06 | 정답 라벨·핵심 금지 오탐·복합 원인을 명명된 fixture로 검증 | RF01/RF02 정책 및 현장 정확도 |
| FR-07 · 장애·정상화 | T04/T06 | 기존 생애주기·공통 사건과 정밀 대표의 일치·복구 검증 | 실제 영향도와 조치 확인 |
| FR-08 · 관심·검색 | T02/T06 | 계정별 AP/Radio, 단말 탭 보관, 보호 수동 예약 유지 | 장기 단말 관심 정책 |
| FR-09 · 이력·보고서 | T05/T06/T07 | 기존 시점 조회·보고서·주간보고 유지, 직접/큐 권한 및 실제 다운로드 확인 | 보존 창 밖의 시점은 조회 불가 |
| FR-10 · 저장·복구 | T05 | 대표 보존·백업·복구와 정책 검증 | FUP-04 전체 규모 |
| FR-11 · 인증·권한 | T07 | 중요 작업 재인증과 역할 회수, TLS·세션·CSRF·감사 회귀 | 사내 AAA·CA 및 운영 정책 |
| FR-12 · Windows | T08 | 기존 설치·표준 사용자·SCM·롤백 시험을 후보별로 수행 | 대상 Win11 설치/업데이트·재부팅, 실제 72시간 |

## 합성 시험의 범위

Windows 개발 PC의 통합 회귀는 `python -m unittest discover -s tests -v`에서 755건 실행, 754건 통과, 비Windows 전용 DPAPI 1건 건너뜀, 실패·오류 0건이었다(109.793초). 재인증 `cd5b0d1`의 인증·운영 제어·HTTPS 표적 회귀는 17/17이다. [재인증 발급·소비](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/cd5b0d12931bb81f71103942380c3293042370b7/awqm/auth.py#L141) · [선별 시 동시 예약 재검사](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/080daa063d40e6af8819bced163482b2d00216eb/awqm/selection.py#L83)

T04 필수 정답은 **11/11**, 추가 혼합·경계 정답은 **28/28**이었다. 금지 라벨을 정의한 필수 7건과 추가 20건에서 금지된 오탐은 0건이었다. 13개 원인 유형의 현장 정확도를 이 숫자로 환산하지 않는다. `python tests/t04_evidence.py`로 재현하며 정확한 빌드의 각 기대·실제 판정은 `AWQM-candidate-evidence/t04-evidence.json`에 저장된다. [판정기와 테스트 ID](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/9ef8dd6a5634da0157bc020e59ed7f270c53060a/tests/t04_evidence.py)

T06은 설치된 Chrome과 Edge에서 각각 14개 화면 조합을 시험했다. 1280×720~3840×2160의 물리 뷰포트와 1.00/1.25/1.50/1.75/2.00배 DPI를 에뮬레이션하고, 격리한 실제 브라우저 프로필에 100%·200% 페이지 확대를 적용했다. 관측한 CSS 뷰포트·DPR, 시스템 테마, 다섯 메뉴, 버튼 잘림, 검색·상세·복귀를 확인한다. 별도 고정 Chromium 시나리오 13개에는 보고서 다운로드, 세션 철회와 재인증이 포함된다. T07은 관리자·운영자, 같은 계정의 다른 세션, 제3의 관리자, 권한 회수 전후, 직접 HTML/CSV와 큐의 일회 수령·기한 만료를 루프백 HTTPS에서 검사했다. [화면 시험](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/35b2632/tools/browser_display_validation.py#L16) · [보고서 권한 시험](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/35b2632/tests/test_report_session_scope.py#L23)

FUP-04 점검 시 C:의 전체 크기는 758,591,746,048바이트, 여유 공간은 184,242,556,928바이트였다. 20% 보호선 위에 생성 가능한 양은 32.52GB로, 같은 규모의 과거 시험 파일 크기 42.93GB에 미치지 못한다. D:는 113,566,216,192바이트로 150GB 시작 조건에 미달했다. 두 볼륨은 같은 로컬 NVMe SSD의 파티션이며 Y:·Z:는 네트워크 드라이브다. 전용 SSD에서 후보 SHA·환경 해시를 확인하고 새 경로로 `python -m awqm.scale_validation retained-full --output <새 경로>`를 실행한다. 4,000 Radio의 실제 109,920,000행과 조회 P95(원시 24시간 ≤3초, 5분 30일·1시간 365일 ≤5초)를 `retained-result.json`에서 판정한다. [검증 환경과 실행 명령](VALIDATION.md)

## 정책과 사용자 인수

FUP-05의 HPE 공식 자료 재검토는 `57f82d1`에 기록했다. D10의 A-UAC/S-UAC 조회 용도는 확인했지만 개별 MAC 응답의 완전한 행 계약은 확인되지 않았다. 0.51.1 소스와 기준선 0.51.0의 패키지 내부 런처에서 `--validate-cli`와 합성 CPU 14.6%·잘못된 입력(종료 코드 2)을 확인했다. [명령별 공개 자료와 검사 결과](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/57f82d172545c09906ba491ffc41ec024167fd59/docs/CLI_VALIDATION.md#L71)

- **POLICY-01** 기본은 본인 계정의 관심 AP/Radio에서 명시적 수동 조사를 예약하는 방식이다. 서비스 전체에 우선순위를 주려면 사용자별 관심을 공개하지 않는 방식, 계정별 상한, 운영자 철회가 먼저 승인되어야 한다.
- **POLICY-02** 단말 관심은 탭 수명까지다. 업무상 지속성이 필요하면 관리자 승인·계정 분리·최대 30일·삭제 및 감사가 가능한 가명 식별 방식을 검토할 수 있다. 원문 MAC·IP·사용자명 장기 저장은 도입하지 않았다.
- **POLICY-03** RF01의 ‘최다 송신 및 비교군 평균 2배’, RF02의 ‘시간 정렬 비교군 평균 이상’은 기존 간접 판정 수치다. 원본 정성 요구에 대한 정책 결정은 대기 상태다. [Airtime 및 간접 판정](AIRTIME_VALIDATION.md)
- **CLI-01~03** C10 행 구조, D10 개별 MAC, D12 verbose 이력, V02 standby 전용 표, D11 Airtime 단위·범위, D03 Counter Epoch, D07 실제 업링크 및 추정 오버헤드는 명령별 승인 조건을 유지한다. 사내 출력·로그·DB·인증 정보의 외부 제출은 요구하지 않는다.
- 대상 7240XM·AP-535 및 AAA, 사내 CA·ACL, 대상 Windows 11의 v0.50.7→후보 업데이트와 재부팅 후 서비스 복구, 실제 경과 72시간은 사용자가 사내에서 검증한다. main 병합·태그·릴리즈는 별도 승인 대상이다.
