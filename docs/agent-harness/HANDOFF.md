# AWQM v1.0.45 변경 및 검증 안내

## Windows 재개 · 2026-12-16 KST

복구 브랜치 `fix/awqm-redesign-resume-v1045`는 [#29](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/29)의 `448b6b55d9ab39d205fcdd233f64bfd01a78370c`에서 분리했다. 시작 시 main은 `1c9152e10e1e135749f135f9eb0057c56bab6c08`, #24–29는 모두 열려 있었다. [기존 6/6](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49724223914)은 이전 후보의 기록이다. #25의 수집 기한·트레이, #27의 범위 전환, #29의 RF 기간·판정과 AP 담당 범위에 대한 회귀를 새 후보에서 검증한다.

### #26 분기 대조

`8a2aa4fe..9e9e9220`의 다섯 파일을 `448b6b5`와 대조했다. `git cherry`의 두 차이는 주변 코드와 함께 검토했다. 별도 패치 이식은 필요하지 않다.

| #26 | 통합 후보 | 보존한 검사 |
|---|---|---|
| d91e089 | be2e617 | ui3_performance의 HTTP·네트워크·CSP 등 오류 유형만 기록하고 원문은 저장하지 않는다. |
| 3ed993f | 4151df9 | diagnostic-dom.js의 blob이 같다. ui3_topology_validation에서 CSP 적용 후 50% 진행률과 초점을 검사한다. |
| 9526a5f | 8fdaea7 | browser_device_validation은 새 화면의 갱신 경로에서 설정 버전, 폐기된 캡처와 추가 읽기 0회를 대조한다. |
| 9e9e922 | 5ae033e | observation_stability_validation의 초기 15초 여유와 10초 단위 게시 전 브라우저 시계 검사를 유지한다. |

[기준선](REDESIGN_BASELINE.md)은 v1.0.44와 같은 소스 트리인 `1c9152e10e1e135749f135f9eb0057c56bab6c08`이다. 개발과 합성 검증, 단계별 PR, main 병합, 정식 릴리스, 게시 확인 후 1회 배포 안내까지 승인됐다. 운영 장비 연결과 실제 제어는 범위 밖이다.

### Windows 보완 및 재검증 · 2026-12-17 KST

[#30](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/30)에서 #24–29를 통합한다. 다음은 보완 중의 개별 재현 및 회귀 결과다. 최종 후보와 병합 후 main의 정확한 SHA, 실행 번호·시도, 설치 파일 및 공개 다운로드 SHA-256은 #30의 검증 기록에서 확인한다.

| 검토 | 최초 불일치와 변경 | 수정 후 합성 시험 |
|---|---|---|
| [R06](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/29#discussion_r4940837308) · 00d1eb7 | 담당 변경 후 이전 조사·점검·포트·기간·원인 혼입. 담당과 당시 소속이 입증된 기록만 표시하고 원본은 유지 | API 포함 126건, ap_availability_validation의 Desktop·운영자·관리자 |
| [R04](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/29#discussion_r4940837293) · [R05](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/29#discussion_r4940837298) · bbfa594 | 기간과 겹치는 RF 사건 누락 및 이전 판정 오표시. 두 표에서 종료 직전까지의 유효 근거를 복원한 뒤 상태·총계·페이지 계산 | 사건 관련 107건, ui3_incident_workspace. 2,000대 메모 조회 시 동일 경로 검사 2,000→1회 |
| [R01](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/25#discussion_r4940391197) · 9d0fa51, 322aa66 | 17시 순연 시 지연 3건 오표시. 명령별 실제 배정 가능 회차 및 비업무 배율 반영. 실패·보호·예산 보류는 기한 유지 | 158건, 60/90/120/180초와 CPU 소요 시간, 시작 분 조합 88건 |
| [R02](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/25#discussion_r4940391205) · 604a5da | 메모리를 끈 MM이 CPU 70·80%에도 녹색. 트레이·카드에서 CPU 보호 판정 우선 | test_mm_collection 7건, ui3_topology_validation 12조건 |
| [R03](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/27#discussion_r4940560580) · 4d6d9a9 | A의 5초 전 관측이 B의 600초 전 관측을 가림. WLC·그룹별 시각·주기 및 요청 수명 분리 | test_operator_display_freshness, test_noc_overview_refresh, test_observation_retention, ui3_observation_scope, ui3_operator_display, ui3_operator_refresh_cues |

Service 로그인 직후 메뉴는 보이지만 아직 이벤트 처리가 시작되지 않은 경우를 재현했다. a8a3ff6에서 두 사건 시험은 초기 화면이 설정된 뒤 클릭한다. 개인 북마크 시험도 비동기 저장된 범위 태그를 확인한 뒤 다음 변경을 수행한다. 기존 클릭·접근 거부·마스킹·읽기 전용 검사는 유지한다.

#### Windows 후보 교체

`df243d1`의 [첫 전체 실행](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49830065071)에서 WLC-2 합성 BSS 1,000행이 165초 안에 확인되지 않았다. 로컬에서는 4세션·명령 60→60으로 통과했다. 원격 실패 원인은 기존 로그만으로 확정할 수 없어 최초 확인 시각과 상태·행 수를 실패 메시지에 추가했다. 45·105·165초 제한은 경계값 시험으로 확인했다. 이 실행은 인수에서 제외한다.

동일 후보에서 R03·REQ-11/15의 WLC 개인 북마크를 반복 전환하자 현재 장비 식별 목록이 일시적으로 비었다. Windows에서 SQLite가 WAL·SHM을 닫는 동안 경로 조회가 NTFS 삭제 경로나 확장 경로 표기를 반환했다. 이 두 경우에 한해 원래 SQLite 보조 파일의 모든 구성 요소와 루트 포함 여부를 한 번 더 검증한다. 경로 이탈·정션·심볼릭 링크 및 연속 불일치는 거부한다. 수정 전 실패한 전용 회귀 3건과 설정 9건, 실제 NTFS에서 12회 범위 교대 및 재로드를 3세트 통과했다.

로컬 단위 시험과 합성 장비 브라우저 시험은 Windows 수집 소유권을 공유하므로 순차 실행한다. 일일 보고서는 별도 Poppler와 한국 시간대 표기(`TZ=KST-9`)를 검사 프로세스에서만 사용한다. 소스 변경 후 전체 시험·성능·안정성·Windows CI는 새 SHA에서 시작한다.

### 이번 배포의 단축 안정성 판정

소유자가 2026-12-16 23:45 KST에 승인한 대체 기준을 적용한다. 07:45 KST 보고 목표와 병합 후 Windows 재검증 시간을 고려해 **21,600초 연속**으로 사전 확정한다. 두 브라우저와 합성 수집만 사용한다. 원본 24시간 시험은 미완료이며 RF 24시간 이력 기능과 현장 72시간 인수는 그대로 유지한다.

1. 깨끗한 후보에서 저장소 밖 새 SHA별 경로를 선택한다. 120초 예행연습 뒤 `python -m tools.short_soak_acceptance --seconds 21600 --directory <새_경로>`를 실행한다. 계획, PID, 로그, 원본 JSON 및 JSONL을 같은 디렉터리에 기록한다.
2. 원본 `smoke_only=true`, `pass=false`를 유지한다. 정상 종료, 동일 소스, 실제 경과, 360회 이상, 연속성, 수집·요청·큐·자원 상한, 디스크 복구와 재시작 후 신규 관측을 확인한다. `short-soak-acceptance.json`의 별도 판정과 원본 해시를 대조한다. 중단·절전·소스 변경 시 기존 시간을 합산하지 않는다.
3. 후보의 모든 게이트가 통과한 경우에만 병합한다. 동일 트리인지 확인하고 main의 새 전체 실행에서 나온 영수증과 단일 EXE만 사용한다. 게시된 파일을 독립적으로 내려받아 대조한 다음 기존 발송 여부를 확인한다. 실장비와 현장 72시간은 `FIELD_UNVERIFIED`다.

## 변경 순서와 재현 경로

각 단계는 바로 앞 단계의 코드와 시험을 포함한다. 공유 API와 화면 자산은 함께 반영한다. 각 커밋 사이의 전체 파일 목록은 `git diff --name-status <이전> <대상>`으로 확인한다.

| 단계 및 최초 검토점 | REQ / T | 변경과 회귀 시험 |
|---|---|---|
| 0 · b834be8 | 전체 | 기존 동작과 합성 재현 결과, 추정 원인을 분리했다. 실장비 원문과 인증 자료는 사용하지 않았다. |
| 1 · 9b1723f | 01/01, 02/06, 05A/07, 07/08, 10/05 | devices.js에서 제어를 통합했다. command_status.py와 device_monitor.py에서 실행 구간과 주기를 적용한다. test_command_status, test_mm_collection, browser_device_validation의 7대 등록·표시명·실제 시작 횟수, ui3_navigation의 NOC 스크롤을 확인한다. |
| 2 · 9526a5f | 11/11, 15/14, §6 | observation_scope.py, operations_queries.py, diagnostic_exports.py가 집계 전에 소속을 확인한다. test_observation_scope와 ui3_observation_scope에서 4+2대, 단독·미확인·MM, 동명·이동·만료, Down 0·3,599·3,600초, 페이지와 파일을 대조한다. |
| 3 · 9999adc | 03/02, 04/03, 06/04, 08/09, 09/10, 12/12, 13·14/13, 15/14 | diagnostic.js, unified.css, RF 저장·조회 경로를 조정했다. ui3_redesign_navigation, ui3_settings_validation, ui3_columns_validation, ui3_session_validation, ui3_overview_history_lazy, ui3_daily_report, ui3_weekly_rf, ui3_read_actions에서 설정·선택·이전 링크·분포·이력·원문·추가 SSH를 확인한다. |
| 4 · 7873051 | 05B·C/07, 16A·B·C/15 | hang_roles.py와 mm_collection.py에서 등록 역할과 승인된 옵션을 분리했다. desktop_clients.py와 desktop_client_table.py는 검색과 예약 수명 및 권한을 분리한다. test_registered_roles, test_mm_optional, test_desktop_client*, test_station_validation, ui3_desktop_clients, ui3_registered_roles_validation에서 역할·다중 VRID·CPU·중복·취소·만료·전송량 경계를 확인한다. |
| 5 · 통합 후보 | 17/16, 전체/17 | incident_workspace.py와 두 호스트의 읽기 API 및 화면이 원본별 사건, 물리 대상, 권한과 시점을 대조한다. test_incident_workspace와 ui3_incident_workspace에서 51·2,000번째 대상, 과거 전용 대상, VOC·집중 관측·중복·부분 실패·재시도를 검증한다. ui3_hang_validation, ap_availability_validation, ui3_incident_diagnostics에서 원래의 사건별 업무를 확인한다. |

### 시험과 결과 해석

- 단위·통합은 `python -m unittest discover -s tests -v`로 실행한다. 브라우저 도구는 `python -m tools.<이름>`으로 실행한다. 결과 경로가 필요한 도구의 인자는 [.github/workflows/windows-build.yml](../../.github/workflows/windows-build.yml)을 따른다. browser_observation_filters는 browser_device_validation 내부에서 호출한다.
- macOS의 Chromium에서 Desktop과 인증된 HTTPS Service를 시험한다. 360·768·1280 CSS px, DPR 1·1.5, NOC 요약·상세의 상·중·하 72조건에서 겹침과 가로 넘침은 0건이었다. 자동 넘김 15·30초와 수동 복귀도 확인했다. 실제 Windows 11 디스플레이 시험은 별도로 남는다.
- `python -m tools.redesign_performance --samples 30 --output perf.json`은 AP 2,000대·Radio 4,000대에서 두 호스트별 중앙값, 95백분위, 최대값과 실패 수를 기록한다. 95백분위 기준은 종합 2초, WLC 0.5초, 검색 1초, 히트맵 3초다. 연속 새로고침 시 세션당 알림 스트림 1개 제한에 걸린 횟수는 별도 집계한다. 추가로 `--mode service --separate-loads`를 지정해 이전 연결이 닫힌 상태에서 30회 모두 새 스트림이 열리는지 확인한다.
- `python -m tools.redesign_soak --seconds 86400 --interval 60 --sessions 2 --output soak.json`은 두 브라우저의 화면 전환, 수집 연속성, 큐와 메모리, 디스크 보호와 재시작을 확인한다. 초기·예열·이후 표본은 soak.samples.jsonl에 쓴다. 하루 미만의 예행연습은 합격으로 처리하지 않는다.
- [색인 상한 실측](../DESKTOP_CLIENT_INDEX.md)과 [승인형 단말 표](../DESKTOP_CLIENT_TABLE.md)의 결과를 분리한다. 검색과 거부는 추가 명령 0회, 승인된 표 조회는 최대 1회다. Station Stats 표본 수집을 자동으로 요청하지 않는다. 원시 단말 검색값과 상세 결과는 일반 로그·DB·보고서·공유 링크에 보존하지 않는다.
- 실행 시점의 후보 SHA, 변경 상태, 환경, 명령, 종료 코드, 실제 결과와 실패·건너뜀은 로컬 시험 원장과 해당 Actions 실행에 보존한다. 정식 배포의 소스 SHA, 6개 작업의 동일 실행 근거와 단일 EXE 해시는 게시 절차가 [릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.45)에 추가한다. 이전 단계나 다른 커밋의 성공을 최종 판정에 합치지 않는다.

## 복구 및 제한

1. 문제가 있는 기능을 중단한다. [MM 선택 수집](../MM_COLLECTION.md)의 승인과 [검색·정밀 진단의 독립 중지 설정](../DESKTOP_CLIENT_INDEX.md)을 각각 확인한다. 종료 후 재시작해 임시 캐시와 예약을 지우고 기본 수집이 계속되는지 점검한다.
2. 데이터 해석, 권한, 백업, 화면 자산 의존성을 검토한다. 그룹을 판별할 근거가 없는 과거 통합 집계를 임의로 개별 WLC에 배분하지 않는다. 같은 AP 이름만으로 이동·동일성을 추정하지 않는다.
3. 합성 프로필에서만 복원하고 장비·그룹·주소·신뢰 키, 사용자와 서비스 권한, 복구 정책, 표시 열·북마크·필터 및 사건·메모·제어 원장을 대조한다. 서비스 복구 또는 더 높은 버전의 수정본을 사용한다. 설치된 최신 버전을 강제로 낮추거나 운영 자료를 시험 자료로 덮어쓰지 않는다.
4. 재현 시험과 관련 회귀 시험을 반복한다. Windows 자동 시험에서는 설치·재실행·업데이트 및 서비스 등록·복구·롤백을 확인한다. 현장 MM 명령 지원, 장비별 부하, 실제 WLC·AAA, 72시간 운영과 수동 트레이 동작은 현장 인수 항목이다.

## 후보 식별 및 검증 이력

작업 브랜치는 `feature/awqm-redesign-0`부터 `feature/awqm-redesign-5`까지다. 후보는 마지막 브랜치의 PR head에서, 병합본은 해당 변경을 통합한 main의 Windows 실행에서 확인한다. `git rev-parse HEAD`, `git status --short --branch`와 `gh run list --workflow windows-build.yml --commit "$(git rev-parse HEAD)"`를 대조한다. 브랜치가 바뀌면 그 커밋으로 시험을 새로 실행한다.

| 초기 실행 | 관측 결과와 후속 조치 |
|---|---|
| 1단계 [49709869329](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49709869329) | 브라우저가 NOC 버튼을 화면으로 가져오면서 스크롤 위치를 바꿨다. 키보드로 활성화해 원래 위치를 검사했다. [9b1723f](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49711071957)의 6개 작업이 통과했다. |
| 2단계 [49711897464](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49711897464), [49712973597](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49712973597) | Windows 임시 감사 DB를 닫기 전에 브라우저 요청이 남아 있었다. 합성 서버 종료 시 처리 중인 요청이 끝나기를 기다린다. 이후 10세션 시험의 응답 일치 조건에 새 조회 범위가 빠져 시간 초과가 재현됐다. service_scope까지 대조한 후 2·3단계 로컬 동시 수집 시험이 통과했다. |
| 3단계 [49713219294](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49713219294) | AP 목록 진입 후 이전 Radio 자동 요청을 기다렸다. 전체 Radio 비교로 이동한 뒤 SSE 중단 중 HTTP 대체 조회를 확인한다. |
| 3단계 [49714151683](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49714151683) | 순환 시험에서 HTTP 오류 없이 콘솔 오류 2건을 기록했다. 9999adc에 합성 오류 분류를 더한 로컬 120회·각 화면 130초 대조에서는 재현되지 않았다. 원문 저장 없이 분류를 세분화하고 오류 0건 기준을 유지한다. |
| 4단계 [49716463952](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49716463952) | 인증 직후 AP 목록 8행 대기 중 0행으로 실패했다. 대시보드와 현재 화면, 범위 선택기 준비를 단계별로 확인한 뒤 동일한 8행을 검증한다. |
| 5단계 [49718351552](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49718351552) | 1280×720, 배율과 확대 각각 200%에서 프리셋 입력칸이 벗어났다. 부모 너비에 맞춰 줄을 바꾸고 접힌 상태와 열린 상태를 모두 확인한다. Service 부하 시험에서 계정 관심 저장소 누락으로 503이 발생해 임시 저장소를 연결했다. |
| 2단계 [49718421252](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49718421252), [49719490836](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49719490836) | 장비 설정 시험의 응답 시간 초과는 동일 코드에서 재현되지 않았다. 별도로 두 번째 탭에서 계정을 바꾼 뒤 첫 탭의 원문 열기가 실패했다. 첫 탭의 응답을 300ms 지연해 재현하고, 저장한 설정 버전과 이전 원문의 폐기 여부를 대조한 뒤 다시 연다. 폐기된 자료를 읽지 않는지 확인한다. |
| 5단계 [49719707477](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49719707477) | 수집률 변경과 NOC 자동 갱신이 겹칠 때 두 WLC 막대의 폭이 갱신되지 않았다. 스타일 문자열 복사가 보안 정책에 의해 차단되는 점을 재현했다. 정책은 유지하고 개별 속성을 갱신한다. 실제 막대 폭과 콘솔 오류 0건을 대조한다. 이전 후보의 24시간 시험은 중단하고 수정본에서 처음부터 다시 실행한다. |
| 통합 회귀 | 과거 기준 시각에 실시간 사건이 섞이던 문제와 동명 AP의 담당·메모 및 조사 이력 혼입, 관심 대상과 새로고침 시 범위 유실, 단말 표본 만료, MM 선택 항목 실패 표시를 보완했다. 당시 담당 근거가 없는 구형 VOC는 허용된 단일 WLC의 현재 AP가 확인될 때만 현재 장애에 표시한다. |

최종 Windows 검증은 `gh workflow run windows-build.yml --ref <검증할-브랜치>`로 시작한다. windows, browser-ui, installed-app, standard-user-launch, service-lifecycle, dependency-audit의 동일 SHA·동일 시도 성공을 확인한다. main에 통합한 뒤에도 다시 판정한다. 정식 버전은 별도 게시 워크플로와 내려받은 EXE의 해시로 확인하며, 기존 발송 여부와 발송 후 보낸편지함도 별도로 확인한다. 작업 단계의 실행 내역은 게시 또는 통지 이행의 근거로 사용하지 않는다.

---

# AP 가용성·반복 단절 v2.1 · AWQM 1.0.43 · 2026-12-15

작업 브랜치는 `feature/ap-stability-v21`입니다. 승인 범위는 별도 PR, 후보 및 병합본의 검증, 정식 릴리스와 링크 통지입니다. [설계 차이와 회귀 기록](AP_STABILITY_V21_RECOVERY.md), [운영·복구와 현장 인수표](../AP_AVAILABILITY.md), [릴리스 노트](../releases/v1.0.43.md)를 함께 확인합니다.

| 체크포인트 | 재현할 내용 |
|---|---|
| 9bb9b1a1e6a2caf7b3eb3fc760b6427d28e2a73c → 4e6b7b504fa4c62c5c44b299aac99eee8bcd0a08 | T00–01 기준과 파서, Git tree 45ac0c5ff2d9fad504771fa7094c79832c39aa26 |
| 8460323222ba520bfcf7f7b16e47da00cd9d93df → 7fb5111b216e2a79db84875c356de9778dc2af6a | 별도 작업 트리에서 v1.0.42의 후속 수정까지 통합 |
| e515ea5e5cfa0c32a4cea05e1679054f889c1ebb → ca812fa953bf85e5ba66370747c3eb9c09a896ba | T02 보존·백업과 독립 검토 후 참조 보호 보강 |
| 68a137bcd3bcb62befa4bfe3ca3c514183bc94f8 | T03–07 동일 입력, 시계·소유권·공통 사건·단계 완화, 읽기 전용 진단 계약과 알림 |
| 9088d266bb7985f20bec527cf0ffb26a40db4067 | T08–09 권한과 출력, 브라우저, 대시보드 자산 검사 |

**T10 재현**. 버전 파일만 먼저 올린 시험에서 런처 버전 대조가 실패해 모듈 버전과 일치시켰습니다. 이후 런처 시험과 통합 시험 96건이 통과했습니다. 대시보드 통합 후 브라우저와 API·런타임 88건을 다시 확인했습니다. 최종 결과는 PR의 정확한 HEAD와 Windows 전체 실행으로 식별합니다. 각 실행의 여섯 작업과 두 스트레스 단계, 설치 파일, candidate.json의 SHA를 모두 대조합니다. 검증 전 문서만으로 통과 판정하지 않습니다.

| 인수 ID | 합성 검증 위치 |
|---|---|
| A01–13, C01 | test_ap_stability_detector에서 전이, 기간 경계, 초기화 의심과 재발·완화 |
| A14–17, B01–02, B08–09 | test_aos8, test_service_ap_scope, test_ap_stability_runtime, test_ap_stability_detector에서 4+2 WLC, 2,000 AP, 재생·상충과 양쪽 Engine 입구 |
| A18–20 | test_ap_stability_detector에서 LLDP 분모와 시각 정밀도, 공통 사건 정정, 계획 작업 |
| B03–05, C02–05 | test_ap_stability_actions, test_ap_stability_runtime에서 2,000개 중 독립 승격 3개, 예산·CPU·권한·중지, 7일 알림 재생과 캐시 |
| B06, B10, C06–10 | test_ap_stability_store, test_data_rollback, test_maintenance에서 만료 경계·참조·검증 실패·중단·재시작과 복원 |
| B07, B09, C09 | test_ap_availability_api, tools.ap_availability_validation에서 HTTPS와 로컬 UI, 권한, 지연 응답, 내보내기, 설정 저장 |

실행 명령은 `python -m unittest discover -s tests -v`, `python -m tools.ap_availability_validation` 및 [기존 Windows 전체 워크플로](../../.github/workflows/windows-build.yml)입니다. 첫 설치·업데이트와 서비스 검증은 Windows 러너에서만 판정합니다. 실장비·신규 상세 명령의 현장 지원·장기 관찰은 FIELD_UNVERIFIED, 실제 Windows 11 트레이·배율은 WINDOWS_TRAY_UNVERIFIED입니다. 본 문서 아래는 이전 작업의 역사적 기록입니다.

# AWQM UI·운영 기능 통합 v1.5 후보 · 2026-12-14 (`feature/ui-001-022-v1.5`)

- **기준(Base) SHA**: `befa7e75b5a345561d59ee961311bf2d9567b49f` (`v1.0.41`, `main` 무변경)
- **작업 브랜치**: `feature/ui-001-022-v1.5` (Stage 0~7 순차 커밋; `main` 병합·정식 태그/릴리스·배포 메일 발송·실장비 접속/재부팅 미실행)
- **승인 범위**: 소유자 요청(AWQM UI·운영 기능 통합 개발계획서 v1.5: UI-001~022, FIX-01~05, REV-01~12, V141-01~12, 소유자 확정 1~4)의 격리 개발 브랜치 단계별 구현, 합성·브라우저·성능 검증 및 완료 보고까지. 버전 상향, Windows Full CI 원격 실행, `main` 병합, 릴리스 게시 및 메일 발송은 소유자 별도 승인 대상.
- **소유자 확정 1~4 반영 요약**:
  1. **제어 계정 `#` 직접 진입 전용**: `awqm/control_credentials.py` + `awqm/ap_reboot_control.py`에서 `enable` 비밀번호 없이 로그인 즉시 `#`(Privileged EXEC) 프롬프트 진입 계정만 허용, `>` 진입 시 즉시 차단(`권한 부족(Privileged EXEC 필요)`), 조회 계정·세션과 완전 분리, `apboot ?` 자동 프로브 금지, 고정 명령 `apboot wired-mac <MAC>`, `control/` 격리 원장·교차 세션 잠금·WLC 슬롯 직렬화·FIX-04 동적 관찰 기한 및 3조건(`Up` + `uptime_seconds` 초기화 + Radio/BSSID 재관측) 조기 해제.
  2. **Desktop·Service 기본 주기 통일**: KST 평일 08:00~17:00 미만 **60초** / 비업무·주말·휴무일 **120초**(`standard` 기본, 장주기 명령 배율 연동, `show cpuload` 30초 보호 유지, `safe` 명시 opt-in). 비업무 120초/240초/600초/1,200초에서도 정상 관측·연속성(`PERSISTENT`)·단말 테이블이 유지되도록 `Scheduler.nominal_interval` 기반 cadence-aware 신선도·연속성 한도 연동.
  3. **Hang 경로 C 기본 활성화**: 신규 설치 및 기존 레거시 업그레이드 모두 신뢰 호스트 키·MD 확인 WLC에 추가 정기 CLI 0회인 경로 C 기본 활성화(운영자 명시적 중지 토글 제공, A/B 및 재부팅은 엄격 분리 유지).
  4. **공통 상단 헤더 점검 시작·중지(UI-022 A안)**: `.workspace-heading`의 `#operator-collection-status` 인접 위치에 `[▶ 점검 시작]` / `[■ 점검 중지 ▾]` 배치, 세션 비밀번호 즉시 입력 팝오버, 중지 확인 팝오버(전체/개별 WLC 중지, 계획 점검 모드 구분, 재부팅 관찰 중 경고), NOC 숨김, Desktop/Service 권한·트레이 동기화.
- **주요 단계 커밋**:
  - Stage 0: `f217792` (`AGENTS.md` v1.5 소유자 확정 범위 동기화 및 기준선 측정)
  - Stage 1: `4527689` (핵심 정책·`core_only` 경계·UI-001 클러스터·UI-013 60/120초·경로 C 기본·`control/` 격리 원장·FIX-02/05·UI-017/021)
  - Stage 2: `4c22025` (영구 증분 시간대/5분 RF·FIX-01/UI-015 등급용 NF 분리·UI-006/007/008/019·V141-04/05/06)
  - Stage 3: `4ed767a` (UI-018 전후 비교·XLSX/HTML 내보내기·실시간 `Store` 훅·UI-003~005 개요 간소화·UI-009 3단 내비게이션·UI-016 WLC 요약)
  - Stage 4: `7df48b1` (UI-010 5탭 설정·UI-011 상단 인라인 표시 팝오버·UI-012 3분류 백업·FIX-02 온라인 보호 복원 펜스·UI-021 자가 진단·UI-022 헤더 시작/중지)
  - Stage 5: `2a23b6f` (UI-014/FIX-03 수동 VOC 신고 0 SSH·승인형 단일 AP 조사 큐·30분 알림 중복 억제·트레이 풍선 읽기 전용 딥링크 V141-09·UI-020/V141-11 공통 원인 분석)
  - Stage 6: `385df64` (V141-10 `uptime_seconds` 양쪽 명령 파싱·확정 1 분리 제어 계정·단일 AP 수동 재부팅 컨트롤러 및 FIX-04 조기 해제)
  - Stage 7: 현재 커밋 (비업무 120초 cadence-aware 신선도/연속성 보강, P-04 2,000/10,000 AP 제로-할당 히트맵 및 일괄 구역 리졸버 최적화, 정책 백업 8 MiB 상한 상향, 브라우저 검증 v1.5 갱신, `tools/v15_perf_validation.py`, `HANDOFF.md`)
- **검증 실행 증거 (Linux 합성/브라우저 환경: Python 3.12.16, SQLite 3.45.1, Node v22.23.5, Chromium 159.0.8154.6, `paramiko 5.1.0`, `cryptography 50.0.2`)**:
  - `PYTHONPATH=tests python3 -m unittest discover -s tests`: **2,091건 실행, 0 실패, 0 오류** (Windows 전용 46건 skip; v1.5 신규 Stage 1~6 시험 42건 전원 통과).
  - `python3 tests/t04_evidence.py`: **PASS** (Group B 28/28, Group M 11/11, 오탐 0).
  - `python3 -m tools.ssh_validation`: **PASS** (루프백 SSH 5/5 통과).
  - `python3 -m tools.aos810_replay_validation`: **PASS** (전 항목 `matched`, `first_mismatch: null`).
  - `python3 -m tools.browser_device_validation`: **PASS** (28/28 항목).
  - `python3 -m tools.browser_validation`: **PASS** (16/16 HTTPS 운영자·관리자 시나리오).
  - `python3 -m tools.ui2_browser_validation`: **PASS** (12종 물리 해상도·배율·테마 조합 + 키보드·오류·CSV·문맥).
  - 정적 불변 검사: `awqm/static/*.js` 14/14 문법 통과, `WEB_ASSETS` 23/23 정확 일치, `innerHTML` 등 금지 DOM sink 0건, 외부 CDN 0건, `awqm/` 내 `.db`/모의 모듈 0건.
  - 성능·안정성 (`tools/v15_perf_validation.py`, 증거 `/home/antigravity/awqm-evidence/v1.5/perf-report.json`):
    - **2,000 AP (4,000 Radio)**: P-01 p95 `0.148s` (≤2s PASS), P-02 p95 `0.132s` (≤0.5s PASS), P-03 p95 `0.129s` (≤1s PASS), P-04 p95 `0.689s` (≤3s PASS), P-05 추가 SSH `0` (PASS).
    - **10,000 AP (20,000 Radio, 240,000시간행, 2-vCPU 스트레스 분리 보고)**: P-01 p95 `0.618s` (PASS), P-02 p95 `0.677s` (전체 스냅샷 기준), P-03 p95 `0.639s` (PASS), P-04 p95 `3.772s` (3.623s 중앙값), P-05 추가 SSH `0` (PASS).
    - **P-06 (24시간 연속 실행)**: 10초 단축 리허설 33주기·워밍업 후 메모리 변화 `+6.3 KiB` 통과 → **`PENDING_24H_SOAK`** (동일 스크립트 `--soak-seconds 86400`로 대상 호스트 24시간 실행 필요).
    - **P-07 (재시작 영속성)**: 8/8 항목 보존, 유실 `0`건 (**PASS**).
- **남은 인수·현장 검증 항목**:
  - `FIELD_UNVERIFIED`: 실사내 Aruba AOS 8.10.x MD/MM SSH 수집, 비업무 60↔120초 실장비 부하, 경로 C 72시간 현장 관찰, 외부 SSH 기반 단일 AP 수동 재부팅 검증 증빙(`apboot wired-mac`) 및 `#` 직접 진입 제어 계정 실증.
  - `PENDING_24H_SOAK`: 대상 호스트(Windows 11)에서의 실제 24시간 연속 실행(P-06) 및 기준 커밋(`befa7e7`) 대비 동일 Windows 11 실측 비교.
  - `WINDOWS_TRAY_UNVERIFIED`: Windows 11 x64 `windows-build.yml` 6-Job CI, 단일 `AWQM.exe` 설치/업데이트/중복실행/종료, DPAPI/서비스 ACL 보호 저장소, 네이티브 트레이 풍선 클릭(`NIN_BALLOONUSERCLICK`) 딥링크 시각·동작 검증.

---

# AP 행 탐지 후보 · 2026-12-12

기준은 v1.0.39의 `955ea53f7abb32740b91b8e96e9bad494389c385`다. 소유자는 선행 133개·19개 배포 전에 Codex가 별도 브랜치에서 후보 개발을 시작하도록 지정했다. 설치 프로그램의 동등 버전 재실행과 후보 업데이트를 구분하기 위해 후보 내부 버전은 1.0.40을 사용한다. 기준 브랜치에 선행 배포가 반영되면 통합 SHA에서 다시 검증한다. [후보 PR와 최신 검증 기록](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/13)

| v1.0.39 비교 | 후보에서 사용한 경로 |
| --- | --- |
| 동등 | 기존 SSH 세션·CPU 보호, CLI 응답과 수집 시각, 물리 AP 연결, 단일 수집 소유권, 인증·CSRF·감사를 재사용했다. |
| 부분 | 기존 Radio 상세와 포트 카운터, AP 드로어, SQLite 백업·복구에 장비 범위 확인, 사건별 근거, 체크포인트 백업을 연결했다. |
| 신규 | MD/MM 판정 보관, A/B 현장 승인과 C 수동 조회 없는 관찰, AP별 사건·운영자 확인, 노드별 경로 선택과 서비스 위임을 추가했다. |
| 현장 확인 | 개별 MD에서 실제 CLI 범위·부하를 실측하고 경로 C로 72시간 관찰한다. 두 증상별로 신고 전 발견, 신고만으로 확인, 관측 불가 시간을 기록한다. |

검증 대상은 PR의 head SHA다. `development-check.yml`의 `linux_full=true` 실행, `windows-build.yml`의 6개 작업을 같은 SHA에 대조한다. 브라우저 증거에는 새 AP 사건 신고, 기존 NOC 장시간 갱신, Chromium 동시 10세션 결과가 있어야 한다. 실제 실행과 스킵 수, 남은 인수 조건은 PR 본문에 기록한다. 운영 절차는 [AP 행 관찰 안내](../AP_HANG_DETECTION.md)에 있다.

# AWQM UI 3.0 · 2026-12-07 13:45 KST · Codex · Phase 5–6 재검증 · 후보 교체 · CI_PENDING

82a2573326d217c1b35c42dc0e1c36cb6b73b33c는 [47750737273](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47750737273) browser-ui에서 수집 출처가 표시되지 않아 FAILED·STALE이다. 이 빌드의 게시·재사용을 금지한다. 별도로 macOS에서 관측→현황 전환 대기 초과가 1회 있었다. 최초 실패 원인은 미확정이다. Chromium에서 구조 진단 또는 편집기 요청을 각각 차단해 두 증상을 재현했다. 이제 구조 진단을 제공하지 못하면 안내와 함께 기본 수집 표를 보존하며, 편집기가 없으면 원문 요청을 차단하고 메뉴 이동을 유지한다. 루프백의 대기열을 24로 지정하고 처리 한도·시간 제한은 유지했다. 결함 주입 전 실패, 보완 후 browser_device_validation·ui3_incident_diagnostics·런타임 안정성 5건 통과.

다음은 이 기록을 포함한 전용 브랜치 새 HEAD로 전체 Windows 6개 작업과 로컬 검사를 재실행하는 것이다. 새 후보를 고정하고 해당 실행과 artifact만 판정한다. 모두 통과하면 v1.0.30-rc.1을 게시하고 재다운로드를 대조한다. 현장·Windows 셸 수동 확인은 별도다.

[공통 진행 원장](UI_3_PROGRESS.md) · [지시서](AWQM_UI_3.0_REDESIGN_INSTRUCTION_v1.1.0_KO.md) · 아래는 이전 기록이다.

# AWQM UI 3.0 · 2026-12-07 13:38 KST · Codex · Phase 5 확인 · Phase 6 후보 준비

[리뷰 22건](../UI_3_REVIEW.md) 구현 통합 완료. d01eae9·c173ea9 세션, f7fce83 요청량과 큐, c3e8cf7 0행 BSS·서비스 용량, b4c585f 과거 장애·수동 조사·원문·분석 복귀를 반영했다. 9aa02a2에 1.0.30과 릴리스 노트 및 세부 추적표가 있다. [재검증](../UI_3_VALIDATION.md)에서 macOS 전체 1,163건 중 1,124건 성공·39건 제외·실패 0, 실제 브라우저 회귀 통과. 새 후보에서 두 화면 장기 갱신과 동일 조건 성능 비교를 다시 수행한다.

다음 작업은 이 문서를 포함해 고정한 전용 브랜치 원격 HEAD에서 windows-build.yml workflow_dispatch의 SHA·6개 작업·동일 시도를 확인하고, 로컬 비교·설치 파일·출처 검사까지 성공하면 qualified-release.yml로 v1.0.30-rc.1을 게시하는 것이다. 후보 고정 후에는 원격 실행을 먼저 조회하고 게시·재다운로드 검증 전에는 HEAD를 이동하지 않는다. 기존 프리릴리스, main·latest는 유지한다.

[공통 진행 원장](UI_3_PROGRESS.md) · [지시서](AWQM_UI_3.0_REDESIGN_INSTRUCTION_v1.1.0_KO.md) · 아래는 이전 기록이다.

# AWQM UI 3.0 · 2026-12-07 13:31 KST · Codex · REOPENED · Phase 2–5

소유자가 1.0.29 재검토 22건과 검증 사각지대 수정, 전용 브랜치 재검증과 새 프리릴리스를 승인했다. 기존 원격 3310bcb, main 122e139, 지시서 v1.1.0 및 이전 게시 기록을 대조했다. [22건 인수 조건](../UI_3_REVIEW.md). 5bfab02, 765b4ac, d3a557b에서 01·03·05–17·22를 통합했다. macOS Chromium 루프백에서 ui3_session_validation(관리자 CL02 20행 제거, 운영자 403, 쓰기 직전 쿠키 교체, 서버 폐기), ui3_columns_validation, ui3_settings_validation, ui3_navigation, ui3_topology_validation과 실제 이전 코드의 ui3_profile_rollback을 확인했다. ui3_read_actions의 라이트 앱/다크 OS 대비가 1.18에서 14.37로 바뀌었다. 9d8f7f9의 설치·왕복 시험은 Windows 대기 중이다.

다음은 02·04·18–21 장애·진단 통합, 독립 검토, 전체 회귀와 두 화면 장기 갱신, 1.0.30 버전 및 노트 고정, windows-build.yml 수동 실행과 자격 확인이다. 별도 숫자 버전은 이전 프리릴리스의 동일 버전 실행 경로를 피하기 위한 선택이다. 과거 1.0.29의 CI 근거는 신규 후보에 전용하지 않는다. main, latest, 메일은 승인 범위 밖이다.

[공통 진행 원장](UI_3_PROGRESS.md) · [지시서](AWQM_UI_3.0_REDESIGN_INSTRUCTION_v1.1.0_KO.md) · 아래는 이전 기록이다.

# AWQM UI 3.0 · 2026-12-07 13:10 KST · Codex

**PUBLISHED_VERIFIED** · 전용 브랜치 `feature/ui-3.0-simplification`에서 승인된 프리릴리스까지 완료했다. [Windows 전체 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47745589998) 및 [게시 워크플로](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47747181136) 모두 workflow_dispatch, attempt 1, 소스 `f0e64fc88737c465b6961db9057b8f92c907f117`에서 성공했다.

[v1.0.29-rc.1](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.29-rc.1) · [AWQM.exe](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/download/v1.0.29-rc.1/AWQM.exe) · 44,690,944바이트 · SHA-256 `c5fc85b2761035e2b57d11d25637a474af6b8ff04a214665ab4b06a43c1790cb`

[공통 진행 원장](UI_3_PROGRESS.md) · [검증과 제한](../UI_3_VALIDATION.md) · [운영 안내](../UI_3_OPERATIONS.md) · [기능 추적표](../UI_3_FEATURE_MAP.md) · [실행 지시서](AWQM_UI_3.0_REDESIGN_INSTRUCTION_v1.1.0_KO.md)

인계 커밋은 문서·화면 증거에 한정한다. 다음 세션은 태그와 후보 SHA를 먼저 대조하고 게시를 반복하지 않는다. main·정식 latest·메일은 변경하지 않았다. 실제 장비와 72시간 운영, Windows 11 인수는 FIELD_UNVERIFIED / WINDOWS_TRAY_UNVERIFIED 상태다. 아래는 이전 작업 이력이다.

---

# AWQM 안정성·동시성·유지보수성 개선 인계 (`feature/awqm-stability-hardening`)

- **작업 브랜치**: `feature/awqm-stability-hardening` (기준 `origin/main`: `9c67b237fe1c018734a2edd3264ef305bcc067cf`, `main` 직접 수정 없음)
- **승인 범위**: 소유자 승인으로 `v1.0.22-rc.1` 현장 테스트용 **프리릴리스(Pre-release)** 게시 및 지정 수신자 배포 메일 발송까지 완료했다. `main` 병합과 정식 릴리스 전환은 현장 검증 후 별도 승인 대상이다.
- **프리릴리스 산출물**: [v1.0.22-rc.1 프리릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.22-rc.1) · 빌드 소스 SHA `cbc027ccdd7bbd79287dca0f622f5994e633d155` · 단일 `AWQM.exe` (44,294,656 bytes) SHA-256 `03bea7993ddea946ea1e8f8d0fbbd53fef6d652b10562b5c1d662887ce34b233` (공개 다운로드 링크 재다운로드 바이트 대조 일치).
- **절대 불변 계약 확인**: `paramiko==5.1.0` / `cryptography==50.0.2` 유지(레거시 RSA/SHA-1 비허용), SSH 호스트 키 불일치 시 비밀번호 전송 전 차단 유지, 공통 계정 `AuthenticationException` 시 신규 로그인 즉시 중단 유지, 단일 WLC 내부 SSH 세션 1개·명령 1개 직렬 실행 유지, CLI 합계 불일치·부분 실패 시 기존 최신 정상값 보존 유지, 프런트엔드 외부 CDN 0건·`innerHTML` 0건 유지, 단일 `AWQM.exe` 패키지 자원 목록(`tools/windows_runtime.py:WEB_ASSETS`) 일치 확인.

## Phase별 커밋 기록

| 단계 | 커밋 SHA | 주요 변경 |
|---|---|---|
| Phase 1 | `0198f047817e2848a2aa564a91e0997f9f732ec7` | 2단계 SSH 접속(1대 직렬 AAA 검증 → 제한 병렬 `BoundedSemaphore(4)` / 연결 타임아웃 6초 분리 / 세션 상한 64), `session.close()` 실패 시 장비 단위 격리(`isolated`/`close_failed`), `ssh_algorithm_incompatible` 분류 및 비식별 내부 예외 카운터(`awqm/internal_diagnostics.py`). |
| Phase 2 | `f96dbb443112c214a1dc229d42d5f85e287053a0` | SQLite 연결 풀/WAL 튜닝(`busy_timeout=15000`, `synchronous=NORMAL`, 백업·체크포인트 시 `FULL`, `_same()` 정규화 JSON 문자열 빠른 비교), `BoundedLocalHTTPServer`(최대 동시 연결 24 / 소켓 타임아웃 10초), 데스크톱 안전 종료(`_ShutdownCoordinator`, `join(timeout=5.0)`, Windows `WM_QUERYENDSESSION`/`WM_ENDSESSION`). |
| Phase 3 | `0f3f648cdbe7a7de52269a9ef99011602281e0ab` | `ssh_shell.py` 수신 대기(`select` 준비 대기 + 적응형 백오프 폴백), 비표준 CLI 양성/음성 fixture 7종(`tests/fixtures/aruba_cli/`) 추가, 현장 승인 설정 프리플라이트 진단(`awqm/preflight.py`, `launcher.py --preflight`, `/api/operations/preflight`). |
| 통합 회귀 수정 | `362ab8610c86d97ef3304db3e726a36ff8dc145a` | 전체 1,074건 회귀 시험에서 발견한 두 경계 수정: `ssh_shell._receive()` 부동소수점 데드라인 비교·취소 우선순위 정리, `Store` 기본 스코프 기반 풀 해제 + 서비스/데스크톱 런타임 영구 풀(`pooled=True`) 및 명시적 `close()` 연결로 비활성 DB WAL 사이드카 및 Windows 핸들 잠금 방지. |
| Phase 4 | `a20d9e345b57d53eea26c654458a678f62b77d94` | `cli_tables.py` 4단계 모듈 분리(`cli_table_blocks`, `cli_table_columns`, `cli_table_policies`), `cause_candidates.py` 4개 서브모듈 분리(`cause_rules`, `cause_inputs`, `cause_attestation`, `cause_provider`), `static/diagnostic.js` 역할별 분리(`diagnostic-dom.js`, `diagnostic-charts.js`, `diagnostic-panels.js`, 외부 CDN·`innerHTML` 없음) 및 패키지·웹 라우트 등록. |
| 후보 버전 및 Windows CI 수정 | `632b54187696a4ef67420111fc7b54ce3e364cbf`, `cbc027ccdd7bbd79287dca0f622f5994e633d155` | 후보 버전 `1.0.22` 상향(`VERSION.txt`, `awqm/__init__.py`) 및 Windows 비-UTF-8(`cp1252`) 콘솔 stdout 인코딩 오류 수정(`awqm/preflight.py`). |

## 검증 실행 증거 (Windows Full CI 및 프리릴리스 기준 SHA: `cbc027ccdd7bbd79287dca0f622f5994e633d155`)

- **Windows Full CI (`windows-build.yml`, 6/6 Job 1차 성공)**: [실행 #47726408045](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47726408045)
  - `windows`: Python 3.14.10 / SQLite 3.54.1 / `unittest` **1,073/1,074 통과** (1건 비Windows 제외, Node 기반 `test_interest_ui_race.py` 4건 포함), `scale_validation` 5종, DPAPI, 네이티브 Windows 트레이(`Shell_NotifyIcon`), 단일 `AWQM.exe`, SBOM, `ui2_resilience`, `t04_evidence` (`analysis_and_test_sources_clean: true`, Group B 28/28 · Group M 11/11 오탐 0).
  - `standard-user-launch`: 일반 사용자 새 설치 및 `v0.47.0` / `v1.0.13` / `v1.0.18` 업그레이드 설정·호스트 키·DB 보존 검증 통과.
  - `installed-app`: 현재 사용자 설치·시작 메뉴·중복 실행 방지·패키징 SSH 정기 갱신·제거 통과.
  - `service-lifecycle`: 실제 Windows SCM 등록·재시작·업그레이드·롤백 통과.
  - `dependency-audit`: `pip-audit --strict` 취약점 0건(`paramiko==5.1.0`, `cryptography==50.0.2`).
  - `browser-ui`: 실제 Chromium 디스플레이 매트릭스, UI2 8화면, 장비 설정 28항목, AOS 8.10 재생, 10동시 Chromium 부하 통과.

로컬 검증 환경: macOS (Python 3.13 venv, `paramiko==5.1.0`, `cryptography==50.0.2`, Headless Chromium `159.0.8154.6`, SHA `a20d9e345b57d53eea26c654458a678f62b77d94`). 검증 산출물은 저장소 루트 외부 `../awqm-evidence/`에 저장해 저장소 작업 트리를 깨끗하게 유지했다.

| 검증 명령 | 결과 |
|---|---|
| `python -m unittest discover -s tests -v` | 총 1,074건 실행: **1,021건 통과, 0건 실패**, 43건 플랫폼 조건(Windows 전용 39건 + Node 미설치 4건) 제외. 호스트 macOS SSD 여유 공간 3.7%(<=5% `critical` 디스크 보호 기준)로 인해 `test_local_diagnostics`(5건)·`test_local_manual_jobs`(5건) 10건이 의도된 디스크 보호 오류(`진단 저장 공간 부족 · 수집 중지`) 발생. |
| `test_local_diagnostics` + `test_local_manual_jobs` (정상 디스크 100GB/500GB 모의 조건 별도 검증, 제품 임계값 무변경) | **12건 중 12건 통과** (`0.232s`). 즉 비제외 1,031건 전원 통과 확인. |
| `python tests/t04_evidence.py` | **pass** (`analysis_and_test_sources_clean: true`, `source_sha: a20d9e345b57d53eea26c654458a678f62b77d94`, Group B 28/28 일치·오탐 0, Group M 11/11 일치·오탐 0). |
| `python -m tools.ssh_validation` | **pass** (`paramiko: 5.1.0`, `cryptography: 50.0.2`, 루프백 RSA-SHA2·호스트 키 변경 차단·잘못된 비밀번호 거부·미등록 키 거부 전부 통과). |
| `python -m tools.scale_validation lifecycle --output ../awqm-evidence/lifecycle` | **pass** (`write_cycle_p95_seconds: 0.002474`, `backup_restore_verified: true`, `raw_retirement_guard_verified: true`). |
| `python -m tools.browser_device_validation --output ../awqm-evidence/device.json` | **pass** (28개 데스크톱·모바일·원문 뷰어·필터·로컬 인계 항목 전원 통과). |
| `python -m tools.browser_validation --output ../awqm-evidence/web` | **pass** (`1440x900` 라이트 / `390x844` 다크, 상세 페이지, CSV 다운로드, 관리자 수집 재인증, UAC/선택 이력/CL02 이력 등 14개 시나리오 전원 통과). |
| `python -m tools.ui2_browser_validation --output ../awqm-evidence/ui2` | **pass** (8개 해상도·배율·테마 조합, 키보드·빈/지연/거부 상태·인증 데스크톱 CSV 통과). |
| `python -m tools.aos810_replay_validation` | **pass** (`first_mismatch: null`, 정규화·표 분리·SQLite·API·브라우저 일치, 합계 불일치 시 반영 Radio 0행 확인). |

## 남은 검증 및 현장 인수 항목

- **실제 Windows 11 트레이·배율 시각 확인 (`WINDOWS_TRAY_UNVERIFIED`)**: GitHub Windows Server 러너에서 `Shell_NotifyIcon` 및 일반 사용자 설치·업그레이드를 검증했으나, 실제 현장 Windows 11 PC에서의 다중 모니터 배율 및 밝은/어두운 테마 트레이 시각 확인은 현장 확인 항목이다.
- **실장비·현장 운영 미검증 (`FIELD_UNVERIFIED`)**: 실제 사내 Aruba WLC(AOS 8.10.x) SSH 연결 및 알고리즘 협상, 사내 AAA 계정 인증·잠금 보호, 실제 다수 WLC 환경의 2단계 병렬 접속 성능, 현장 승인 매니페스트 `--preflight` 점검, 단일 `AWQM.exe` 설치/업데이트/트레이 종료 및 **72시간 연속 운영**은 소유자 현장 인수 항목이다.

---

# AWQM v1.0.21 정식 배포

소유자가 1.0.21의 main 병합, 정식 릴리스 및 단일 EXE 링크 발송을 승인했다. 정식 배포 파일과 해당 파일의 빌드 SHA·SHA-256·전체 Windows 검증 기록은 버전별 릴리스 페이지에서 확인한다. 아래 후보의 파일 해시 및 다운로드 만료 시각은 후보 빌드에 해당한다. [v1.0.21 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.21) · [릴리스 노트](../releases/v1.0.21.md)

## 확정 기능 개편 순차 개발 인계 (`feature/awqm-sequential-reform-20261204`)

2026-12-04 확정된 RE-001~RE-009 순차 기능 개편 작업(기준선 `9c67b237fe1c018734a2edd3264ef305bcc067cf`)이 v1.2 자동 순차 개발 절차에 따라 **`S00`~`S10` 전체 `VERIFIED` / `COMPLETED`**로 완료됐다(최종 제품 코드 SHA `4474234db901decd36ead2271f6ea787f8d4a542`, Windows Full CI 검증 후보 SHA `582dee692847fd39b101406fa0ddd8b817b91f64`, [Windows Full CI #47652828315](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47652828315) 6/6 Job 성공, `AWQM.exe` SHA-256 `b5fbd1152fd7714d7da3aa7d9039d8eefc989973284c7c4d867bf8b4304438b4`). `main` 병합·태그·공개 릴리스·배포 메일은 미실행이며 현장 검증은 `FIELD_UNVERIFIED` / `WINDOWS_TRAY_UNVERIFIED` 상태를 유지한다.

- [작업지시서 현행 (v1.2)](../reform/WORK_ORDER_KO.md)
- [단일 진행 상태 (PROGRESS)](../reform/PROGRESS.md)
- [최종 작업 인계 (HANDOFF)](../reform/HANDOFF.md)
- [S10 통합 회귀 검증·CI·현장 인수 체크리스트](../reform/evidence/S10.md) · [S00 기준선](../reform/evidence/S00.md)

## AWQM 바탕화면 바로가기 수정 후보 1.0.21

작업 브랜치는 `fix/ui2-desktop-shortcut-icon`이다. 빌드 소스는 `5a003cdc3767ba5c1ec93c4f91f3f4c934741649`, 설치 검증 도구의 커밋은 `4f68fbd63561aaa4f74e79c791ffc700de1d8861`이다. 설치 프로그램이 만드는 바탕화면 바로가기에 실행 아이콘과 같은 `_internal\awqm\assets\app.ico`를 지정했다. 기존 1.0.20의 반복 표 수정도 포함한다.

GitHub에서 받은 단일 `AWQM.exe`는 44,194,304바이트이며 SHA-256은 `b7984aaf9063455a73c7804a6ad22e5bd32b3002592223e62efc47f41faa74c4`다. 공개한 파일을 다시 내려받아 검증한 설치 파일과 바이트 단위로 비교했다. GitHub 로그인 후 2026-12-11 12:06:56 KST까지 받을 수 있다. [AWQM.exe 다운로드](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47256506043/artifacts/15803834967)

| 검증 | 실행 결과 |
|---|---|
| Windows 일반 사용자 새 설치 | 바탕화면에 바로가기 하나가 생겼다. 실행 대상과 작업 폴더, 원본 ICO의 SHA-256과 8개 해상도가 일치했다. 바탕화면과 시작 메뉴에서 각각 앱을 다시 열었다. |
| 1.0.20 → 1.0.21 업데이트 | 이전 설치가 만든 바로가기가 하나로 유지됐고 아이콘 참조가 갱신됐다. 장비 설정과 SSH 호스트 키를 보존했다. [새 설치 및 업데이트 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47256506043) |
| Windows 11 표시 | 후보 패키지의 실행 파일과 아이콘으로 임시 바로가기를 만들었다. Windows 셸이 그린 16·32·48·256픽셀 이미지 모두 기본 바로가기 화살표가 적용된 실행 아이콘과 픽셀 단위로 일치했다. |
| 회귀 시험 | Windows 단위 시험 1,052개 중 1,051개 통과, 1개 플랫폼 조건으로 제외. 브라우저·설치·서비스·의존성 검사를 포함한 전체 CI 6개 작업 성공. [Windows 전체 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47255108665) |

현장 PC에서는 다운로드한 EXE를 한 번 실행한 뒤 기존 바탕화면 바로가기의 아이콘을 확인하고 더블클릭해 대시보드를 열 수 있다.

## AWQM UI 2.0 반복 표 수정 후보 1.0.20

작업 브랜치는 `fix/ui2-counted-table-continuations`, 빌드 소스는 `fb3a4d7b5857186c15c4e32f0d354f8fddc66c45`다. 설치 파일은 단일 `AWQM.exe`(44,193,792바이트), SHA-256은 `91a4bf2706131982444d78a8dea4350085d2b1cdb1086d8839e84cd5165ffc2e`다. GitHub의 단일 파일을 다시 내려받아 검증한 설치 파일과 바이트 단위로 대조했다. 후보의 보관 기한은 2026-12-11 11:47 KST다. [GitHub 단일 EXE](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47254227210/artifacts/15801858341) · [Windows 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47252646772) · [일반 사용자 1.0.19 → 1.0.20 업데이트](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47254227210)

| 확인한 동작 | 실제 결과 |
|---|---|
| 1.0.19 재현 | 한 대의 루프백 합성 WLC에서 두 번째 구간의 열 위치를 바꿨다. 이전 EXE의 활성 AP·AP 목록·단말·BSS는 각각 64·32·32·32행에서 연결을 보류했다. |
| 수정한 실행 본체 | 같은 응답에서 활성 AP 720/720행, 나머지 세 명령 각 33/33행을 채택했다. 활성 AP의 저장 원문은 128KiB 제한에 걸렸고, 마지막 합계는 전체 응답에서 검출했다. 한 번의 SSH 연결에서 원문 보기를 열고 닫는 동안 장비 명령이 추가되지 않았다. |
| 승인 보류 조건 | 네 응답 모두 마지막 합계를 빼면 합계 줄 0개로 진단하고 미확정으로 남겼다. 첫 구간을 비우고 두 번째 머리글 뒤에 유효한 합계를 보내면 합계 줄 1개와 중단 머리글 2번을 구분했다. |
| 브라우저 | 실제 Chromium에서 정상 구간은 ③의 하나의 표로 이어졌고 미확정 표는 분리됐다. 합성 재생에서 SQLite·API와 표시를 대조하고, 합계 불일치 시 새 Radio 저장 행 0개를 확인했다. |
| Windows | 단위 시험 1,051개 중 1,050개 통과, 비Windows 전용 1개 제외. GitHub의 6개 Windows/브라우저 검증이 성공했다. 별도 일반 사용자 업그레이드 시험에서 기존 1.0.19의 설정과 호스트 키를 확인했다. |

실제 사내 WLC에서 다음 일반 수집의 명령별 결과 및 원문을 대조하는 단계와 72시간 운영은 현장 인수 항목이다. [화면에서 확인하는 방법](../DIAGNOSTIC.md#1020에서-캡처-한도와-반복-표-확인)

## 이전 UI 2.0 후보 인계

현재 후보는 `feature/ui-2.0-unified-operations`의 1.0.19다. Windows 빌드 SHA, EXE 해시, 실제 검증 결과 및 현장 인수 항목을 [후보 검증 보고서](../UI_2_VALIDATION.md)에 기록했다. 화면·운영 절차·변경 사항은 [운영 문서](../UI_2_OPERATIONS.md)에서 확인한다.

## 이전 원문 보기·실시간 관측 필터 인계

작업 브랜치는 `feature/cli-viewer-ux-cleanup-20261203`이다. 기준 main은 `85cf2f3feed573dcb3faa00686472d38b2c40daa`(v1.0.16), 작업 시작 브랜치는 `78252304d8f71db01fcc3632218fab5f7984badb`이다. 시작 시점에 추가된 3개 기획 파일을 보존했다. 제품 버전 표기는 1.0.16이다. 구현과 시험 기준은 [통합 확정 v4 작업지시서](../superpowers/plans/2026-12-03-cli-viewer-ux-cleanup.md)다. 승인된 Google 문서와 이 파일의 비어 있지 않은 모든 문장을 대조했다. [이전 v1.0.16 릴리스 인계 원본](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/78252304d8f71db01fcc3632218fab5f7984badb/docs/agent-harness/HANDOFF.md)

## 작업 기록

| 단계 | 작업 커밋 | 결과 |
|---|---|---|
| 0 | `f5d73b1a1ac31f0614ca8540ce24fd651c20a078` | 같은 BSS 응답 전체에서 행별 연결 수 합계·장비 보고값·부호 있는 차이를 계산한다. 세 값은 해당 캡처 열람 응답에서만 제공한다. 정상 조회의 파싱 채택·필드 매핑·행별 값·저장 정책은 유지한다. |
| 1 | `87c1d44c4dd08e7f2a6949c45d3acb970f1ae8e8` | 웹의 선택 장비 1회 관측, AP 대상 정밀 실행, 공유용 체크표를 제거했다. 전용 start/targets 및 이전 view/check 요청을 거절한다. 기본 6개 명령 최근 결과·탭별 열람과 진단 정보 복사, 별도 승인 CLI 일회 수집을 보존했다. |
| 2 | `6446ef5c6635e12cd7155304b75cb69abc34b3f2` | 창 바깥 클릭/탭, Escape, 닫기 버튼으로 종료한 뒤 열기 버튼에 포커스를 돌린다. 일시 열람 실패는 같은 결과로 재시도한다. 늦게 도착한 응답과 만료된 권한을 폐기한다. |
| 3 | `594b7108b30938803449d66152d0d303b16d9c03` | ②에 2-A 라인 에디터와 정리 A를 적용했다. 원래 줄번호·공백·마지막 개행을 보존하며, 확인된 동일 반복을 펼치고 접을 수 있다. 문자열 검색은 접힌 줄을 포함하고 줄바꿈은 표시만 바꾼다. |
| 4 | `d1b1198fe4332e0e078e4a746d12d42df6a206ab` | ③에 3-A 읽기 전용 그리드를 적용했다. 블록별 표시 행 수와 종류, 미확정·잘림 안내를 제공한다. 현재 관측 페이지의 행 수와 고정 캡처의 진단을 각각 표시한다. |
| 5 | `fe79e07fff92cab322ebd58ffae8d2e86c034228` | 대역 A·SSID A·적용 범위 A. 실시간 Radio에는 단일 대역, SSID/BSSID에는 대역 및 정확한 SSID 단일 선택을 적용한다. 필터와 선택지 계산 후 100행씩 나눈다. |
| 6 | `b0a1fc8326e7d0ea66ea80dce42370e627a4d8f2` | 일반 사용자는 서비스 등록 없이 점검한다. 운영 설정 끝의 중복 안내를 제거하고 기존 트레이 SHOW 항목명을 **Windows 서비스 관리 (고급)**으로 바꿨다. |
| 통합 | `72eed099b876bcb5bb5a17c2ce1e18176d467a64` | Active·Database·Association·BSS의 전체 반복 설명을 fixture로 검증했다. 권한 범위 변경 감지 시 원문을 즉시 닫고, BSS 필터와 고정된 합계의 독립성을 확인했다. |
| 7 | `4f26eaa90ee0ce6e26699f9ae3b74d3f8bdb1687` | 운영 절차·진단/파서 계약·기능/영향 맵·개발 검증 지침과 과거 인계의 적용 시점을 정리했다. |
| 최종 화면 검증 | `9e67a17dad9d31f1e29fdda4c92df31ed1b37c43` | 밝은/어두운 테마에서 ②·③의 글자 대비와 포커스를 확인했다. 짧은 줄이 많은 131,072자 응답에서 화면 요소를 묶고, 검색어가 있을 때도 Escape 한 번으로 창을 닫도록 했다. 테마 수정은 `cdef078fe391a6b9a7293eef9fc2b9c575917274`이다. |

## 인수 항목별 실행 증거

| 작업지시서 항목 | 확인 결과 |
|---|---|
| AC-01 | Chromium의 실제 ①에서 클래스, 콘솔 구조, 흰 글씨·어두운 배경·고정폭 공백·스크롤 속성, 제어문자 표시를 대조했다. 시작 SHA와의 소스 대조에서 전용 렌더러와 콘솔 CSS 규칙 17개도 동일했다. |
| AC-02, 03 | 기존 버튼·fieldset이 DOM과 탭 순서에서 제거됐다. 제거 API에 대해 정상으로 위장한 시작·열람이 일어나지 않는 것을 확인했다. |
| AC-04, 23 | 일반 점검 중과 명시적 중지 뒤에 최근 원문을 열었다. 조회 창을 닫으면 해당 권한만 해제됐다. 가상 WLC에서 열람 전후 SSH 접속·명령 횟수는 같고 명시적 중지 뒤 세션은 종료됐다. |
| AC-05, 06, 07 | 실제 포인터·터치와 Escape로 외부 클릭 닫기·원위치 포커스를 확인했다. 내부 스크롤·드래그는 유지됐다. 응답 순서를 역전시켜 닫은 창이나 변경한 명령이 되살아나지 않는지 검사했다. |
| AC-08, 17 | ②에서 반복되는 설명문을 접고 접힌 검색 결과로 이동한 뒤 모두 펼쳤다. 본문 전체·공백·개행이 같은 입력과 일치했다. 표현이 바뀐 머리글·partial·잘린 표는 기본 펼침으로 검사했다. |
| AC-09, 10 | ③에서 다섯 블록 종류·각 셀 문자열·CPU 0·0행·열 수 차이·잘림을 대조했다. 새 결과가 도착해도 고정된 원문은 그대로였고 명시적으로 바꾼 경우에만 갱신됐다. |
| AC-11, 22 | 다중 탭, 만료, 권한 변경·장비 삭제·서비스 전환을 재생했다. 다시 시도한 열람이 고정 snapshot을 읽고 추가 SSH를 만들지 않았다. 빈 캡처, 불완전 응답, 일시 실패, 필터 결과 0건을 구별했다. |
| AC-12 | Windows 11의 실제 Chromium 창에서 프로세스 배율 100/125/150/200%와 뷰포트 360/768/1280px 조합 12개를 검증했다. 접기·검색·줄바꿈·표 양방향 스크롤·고정 머리글·Escape와 포커스가 동작했다. OS의 실제 모니터 설정은 유지했다. 밝은/어두운 테마 일반 글자 대비 4.5:1 이상, 포커스 3:1 이상을 확인했다. |
| AC-13, 15 | 합성 AOS 8.10에서 Radio 2행이 정규화·표 분리·변환·SQLite·API·화면까지 일치했다. CPU·반복 설명·AP 목록 2페이지·진단 복사·알림·트레이·연결 시험을 함께 재생했다. 미확정 preview와 Radio 합계 불일치 시 반영된 Radio는 0행이었다. |
| AC-14, 29 | 현행 운영 절차와 과거 SHA의 기록을 구분했다. 단일 v4 지시서에 있는 확정안으로 구현했고, 진단 절차는 현장 PC 안에서 수행한다. |
| AC-16, 24 | BSS 행별 값 1·2와 장비 합계 9의 합성 응답에서 조회 성공 및 행별 값을 유지하고 합계 3·보고 9·차이 −6을 표시했다. 별도의 300행 예시를 1행, 다시 0행으로 좁혀도 같은 캡처의 20자리 비교값이 유지됐다. |
| AC-25, 26 | grant·요청 식별 결합, 사본 수정 격리, 보관 한도·만료·범위 폐기를 검사했다. 공개 진단·복사·일반 상태와 저장 경로에 세 private 필드를 넣지 않았다. 결측, 정상 0, footer 없음, 탈락 행, 이전 완료 응답과 이후 명령 타임아웃을 재생했다. |
| AC-18, 19 | 전체에서 6 GHz와 미확인 대역을 유지했다. 2.4/5 GHz의 정확 조건, 대소문자·공백·빈 SSID·실제 이름 ‘미확인’·미측정, 페이지 밖의 SSID 선택을 확인했다. |
| AC-20, 21 | 선택·검색 조건을 바꾸면 첫 페이지로 돌아갔다. 갱신 시 페이지 보정, 결과 0건에서 기존 선택 유지, 권한 변경 시 초기화, 늦은 응답 무시를 확인했다. 필터는 실시간 관측표에만 적용됐다. |
| AC-27, 28 | 서비스 미등록 모의 상태에서 웹 로컬 점검과 관리 창에 접근했다. Windows에서 실제 트레이 메뉴 이름·SHOW 명령 ID와 기존 HWND를 확인했고, X로 숨기기를 세 번 반복해도 수집·트레이가 유지됐다. 관리 상태 조회, 권한 취소와 시작·중지 제약, 서비스 전환·복귀를 검증했다. 실제 SCM 수명주기는 아래 hosted Windows 실행에서 확인한다. |

## 재현 및 증거

- 제품과 시험 코드의 검증 기준 SHA는 `9e67a17dad9d31f1e29fdda4c92df31ed1b37c43`이다. 이 문서의 마지막 인계 전용 커밋은 `git log -1 --format=%H -- docs/agent-harness/HANDOFF.md`로 확인한다.
- 동일 SHA의 [Windows 전체 후보 검증 47080086224](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47080086224)에서 `windows`, `browser-ui`, `installed-app`, `standard-user-launch`, `service-lifecycle`, `dependency-audit` 여섯 작업이 같은 실행의 첫 시도에서 모두 성공했다. 설치된 앱으로 가상 WLC 6대를 등록·조회했고, 브라우저 폴링이 없어도 정기 갱신이 진행되며 연결이 끊긴 컨트롤러만 다시 접속했다. 실제 SCM 등록·복구·업그레이드·롤백, 표준 사용자 설치·실행도 검증했다.
- 해당 실행에서 받은 `AWQM-unified-installer`에는 `AWQM.exe` 하나(43,431,424바이트)가 있다. SHA-256 `9321f8ad798867f9a10d63a32232b8789bf1d9a9e54c9f200c0e347d56cefb84`가 같은 실행의 `AWQM-candidate-evidence/candidate.json`과 일치했다. 이 해시는 위 후보의 식별값이다.
- 로컬 Windows 11 빌드 26200, Python 3.13.1, Chromium/Playwright. 명령은 저장소 루트에서 실행했다.

```powershell
python -m unittest discover -s tests -v
python -m tools.browser_device_validation --output <증거폴더>/browser.json
python -m tools.aos810_replay_validation
python -m tools.tray_validation --output <증거폴더>/native.json
```

전체 단위 시험 1,017개 가운데 1,016개 통과, 비 Windows 전용 DPAPI 시험 1개 건너뜀. 브라우저·AOS 재생·실제 Windows 트레이는 각각 통과했다. 설치된 후보 EXE의 일반 점검·최근 원문·재접속·명시적 중지는 Windows 전체 검증에서 `python -m tools.device_settings_validation "$app" device-settings-result.json --wait-for-refresh`로 실행했다. 정기 갱신과 재접속 결과는 `AWQM-installed-web-evidence/device-settings-result.json`에서 확인한다.

로컬 증거는 `D:/AWQM-Validation/cli-viewer-v4-20261203/9e67a17/{unit.log,browser.json,replay.log,native.json,native-menu/results.json}`과 같은 작업 폴더의 `scale/9e67a17-windows-chromium-scale.json`(화면 24장)이다. 경로와 호스트 버전은 재현 환경의 기록이다. 로컬 원문·장비 목록은 저장소에 넣지 않았다.

## 변경 파일과 남은 현장 인수

- 수집 및 BSS 진단은 `awqm/{cli_response,client,diagnostic,local_capture,device_monitor}.py`를 변경했다. 같은 응답에 묶인 비공개 비교값과 메모리 보관·폐기를 연결했다.
- 로컬 조회는 `awqm/{device_web,local_observation_filters}.py`, 정적 화면 제공과 패키지 목록은 `awqm/desktop_web.py`, `tools/windows_runtime.py`에서 변경했다.
- 원문 및 관측 화면은 `awqm/static/{devices.html,devices.css,devices.js,local-capture.js,capture-editor.js,observation-filters.js,diagnostic.js}`, 트레이는 `awqm/desktop_app.py`를 변경했다.
- 검증은 `tests/test_{desktop_alerts,device_monitor,local_capture,local_observation_filters,local_observation_search,private_bss_totals}.py`, `tools/{aos810_replay_validation,browser_bss_totals,browser_device_validation,browser_observation_filters,capture_presentation_validation,device_settings_validation,tray_validation}.py`를 변경했다.
- 운영 문서는 `AGENTS.md`, `README.md`, `docs/{CLI_PARSER_CONTRACTS,DIAGNOSTIC}.md`, `docs/agent-harness/{COMPATIBILITY,DECISIONS,FEATURE_MAP,HANDOFF,HANDOFF_ROUTINE_RAW_VIEWER,IMPACT_MATRIX}.md`, `.agents/skills/awqm-debug/SKILL.md`, `.agents/skills/awqm-verify/{SKILL.md,references/features/local-diagnostics.md}`, `status/index.html`를 변경했다.
- 소유자 현장 인수는 사내 WLC·AAA, 현장 Windows 11 프로필의 설치·실제 모니터 배율과 트레이 표시, 장시간 수집·72시간 연속 운영이다. `FIELD_UNVERIFIED`.

## 1.0.43 병합 후 재검증

PR #18의 병합본 1c56dcdc5271db60272cc5a89fb59fe9ec708d32에서 동시 10세션 표시 지연과 별도 회귀 시험의 대기 순서 문제로 배포를 보류했습니다. 후속 브랜치 fix/ap-stability-qualification에서 라디오 목록의 반복 계산과 시험 대기 순서를 수정했습니다. [T10 재현 근거](AP_STABILITY_V21_RECOVERY.md)를 확인하세요. 후속 후보와 병합본 모두 같은 실행·시도에서 필수 6개 작업과 장시간 갱신·동시 10세션을 확인해야 합니다. 초기 PR의 검증 결과나 설치 파일을 대신 사용하지 않습니다.
