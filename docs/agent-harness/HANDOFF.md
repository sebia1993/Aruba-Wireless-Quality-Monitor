# 1.0.25 후보 · AP 추세 확대와 선택한 AP의 CLI 원문

작업 브랜치는 `feature/ui2-four-screen-console`이다. 1.0.24 후보를 기준으로 수집 원문과 Radio의 연결을 `589cb76196be88039571af11b2dddf06bf6524a4`, 추세 확대·원문 탐색·설치 검증을 `2f86bb2f77cc686fd073ba2c0c12b22d12d3b4d6`에 반영했다. 기존 캡처 처리와 동명 AP 회귀 시험을 포함한 빌드 SHA는 `e25aa9846077ae86fd8f23db76c3ffb547b32c54`다. [사용법과 실제 화면](../UI_2_OPERATIONS.md#1025에서-한-ap의-추세와-수집-원문-확인하기)

| 확인한 내용 | 실행 결과 |
|---|---|
| 추세 확대 | 로컬과 서비스 Chromium에서 그래프 클릭·터치·키보드 조작, 15분·1시간·6시간 범위, 실제 저장 시점의 값 표시, 상세 이력의 동일 Radio·기간·종료 시각, 원래 AP와 포커스 복귀를 확인했다. |
| 선택 AP 원문 | 반복 머리글을 포함한 합성 Radio 622행에서 마지막 물리 AP의 5GHz·2.4GHz 행을 각각 정확한 머리글과 원문·정규화 줄까지 대조했다. 브라우저에서는 이름 앞부분이 같은 다른 AP를 포함한 3행 중 2행을 발췌하고 선택 Radio만 강조했다. 전체 응답 전환과 다음 일치 행 이동 시 추가 장비 명령은 0건이었다. |
| 근거가 부족한 경우 | 보관 한도를 넘긴 1,502행 응답, 같은 이름과 다른 관리 주소, 편집된 원문 줄, 교체된 수집 회차, 권한 만료를 시험했다. 원문 위치가 불확실한 경우 발췌를 보류했다. |
| Windows와 설치 | GitHub 6개 작업이 첫 실행에 모두 성공했다. Windows 단위 시험 1,084개 중 1,083개 통과, 플랫폼 조건 1개 제외. 화면 8개 조합 및 4,000개 Radio·동시 세션 10개를 확인했다. 일반 사용자 설치본에서 선택 AP의 두 행과 원문·정규화 위치를 확인했고 v1.0.21 업데이트에서 설정·SSH 호스트 키·바탕화면 아이콘이 보존됐다. [빌드 및 검증 기록](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47282351194) |

배포 파일을 GitHub에서 다시 내려받아 Windows PE 형식과 일반 사용자 시험에 사용한 EXE의 해시를 대조했다. 파일은 44,301,312바이트이며 SHA-256은 `327aa45627ea913a8304d83134465a7c9d8f54b9be99ae1d40b0b018b63fee3c`이다. GitHub 로그인 후 2026-12-11 15:48:40 KST까지 내려받을 수 있다. 지정 수신자에게 동일 링크를 한 차례 메일로 전달하고 보낸편지함에서 확인했다. [단일 AWQM.exe 후보](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47282351194/artifacts/15816757634)

현장 인수 항목은 실제 사내 WLC·AAA를 사용한 대조와 72시간 연속 운영이다. 이 SHA에서 `python -m unittest discover -s tests`와 `python -m tools.ui2_browser_validation --output <검증폴더>`로 재검증할 수 있다.

## 1.0.24 후보 · AP 상세의 RF 품질 점수와 위험 상태

작업 브랜치는 `feature/ui2-four-screen-console`이다. 점수와 승인 근거는 `03399d29dd64f3289f1148e10a18f14c2d4a791e`에서 구현했고, 화면·검증·설치 후보의 소스는 `f284587c8f55e47846a40b6fcbb82aa7f17d004e`다. 1.0.23 후보 위에서 개발했으며 정식 v1.0.21에서 업데이트를 시험했다. [현장 사용법과 화면 예시](../UI_2_OPERATIONS.md#1024에서-ap의-rf-품질-읽기)

| 확인한 내용 | 실행 결과 |
|---|---|
| AP 상세 | 합성 장비에서 사용률 78%, 간섭률 5%, 잡음 −95 dBm일 때 참고 50/100, 채널 사용률에 따른 50점 감점, 현장 승인 전 상태가 함께 표시됐다. 필수 지표 누락, 범위 오류, 물리 Radio 식별 불가, 관측 만료를 구분했다. 유효시간이 지난 열린 상세 화면에서도 점수가 보류됐다. |
| 정식 위험 판정 | 승인 전 같은 위험 수치를 3회 관측한 시험에서 주의 목록과 장애 이력은 비어 있었다. 승인된 관측의 연속 위험·회복 횟수와 원장 재시작을 확인했다. 설치한 EXE가 표시한 승인 점수와 위험 상태는 실제 합성 관측의 정책 원장 값과 일치했다. |
| 장비 설정과 화면 | 수집 표의 AP에서 해당 등록 WLC의 승인 상태로 이동했고 추가 장비 명령은 0건이었다. Windows Chromium에서 화면 크기·배율·테마 8조합과 4,000개 Radio를 조회하는 동시 접속 10개가 통과했다. |
| Windows 설치·회귀 | 동일 소스의 GitHub 검증 6개 작업이 첫 실행에서 모두 성공했다. 단위 시험 1,075개 중 1,074개 통과, 플랫폼 조건 1개 제외. 일반 사용자 설치, v1.0.21에서 장비 설정·SSH 호스트 키·바탕화면 바로가기 아이콘 보존, 정지 후 재시작 시 이전 점수 보류를 확인했다. [GitHub 검증 기록](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47277703790) |

GitHub 단일 실행 파일을 내려받아 Windows PE 형식과 설치·업데이트 시험에 사용한 파일의 SHA-256을 대조했다. 파일 크기는 44,268,544바이트, SHA-256은 `9c4e28ad4e3509546906cbe25e71d42a294cf9997346057651abc2f070a8f0b2`이다. GitHub 로그인 후 2026-12-11 15:12:27 KST까지 다운로드할 수 있다. 동일 링크를 소유자가 지정한 메일 주소로 한 번 발송한 뒤 보낸편지함에서 확인했다. [AWQM.exe 후보 다운로드](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47277703790/artifacts/15814368721)

남은 현장 인수는 실제 사내 WLC·AAA에서 수집한 RF 지표와 승인 상태 대조, 72시간 연속 운영이다. 재검증은 이 빌드 SHA에서 `python -m unittest discover -s tests`와 `python -m tools.ui2_browser_validation --output <검증폴더>`로 시작한다.

## 1.0.23 후보 · 네 화면의 시각 표현과 점검 제어

작업 브랜치는 `feature/ui2-four-screen-console`, 빌드 SHA는 `55277079cdb6c224c12aff8272a1f47e9e2ce4c2`다. 기준은 1.0.22 후보와 정식 v1.0.21이다. 고객이 승인한 HTML의 네 화면을 실제 저장 관측과 연결했다. [메뉴별 사용법과 화면](../UI_2_OPERATIONS.md)

| 확인한 내용 | 실행 결과 |
|---|---|
| 화면과 관측 | KPI 아이콘·비율, 상호 관측된 WLC 연결도, CPU·활성 AP 막대, Radio 상태 도넛과 채널 사용률 강조를 확인했다. RF 이력은 관측 당시 WLC·대역과 선택 기간을 기준으로 Radio별 평균을 집계한다. 근거가 없는 시각과 지표는 결측으로 처리한다. |
| 실제 조회 경로 | 합성 CLI를 수집한 뒤 채널 44 → Radio 1건 → 같은 물리 AP의 Radio 2개 → 같은 회차의 원문과 파싱된 표 2행을 확인했다. 행의 원문 버튼, 0·미측정·오래된 값, 필터를 적용한 AP별 Radio 수와 장애 타임라인·CSV도 검증했다. 이 조회 경로에서 추가 장비 명령은 0건이었다. |
| 점검과 회귀 | 로컬 헤더에서 전체 WLC 시작·중지·재시작, NOC 전체 화면, 서비스 전환 보호를 확인했다. Windows 단위 시험 1,063개 중 1,062개 통과, 플랫폼 조건 1개 제외. 통합 화면의 해상도·배율·테마 8조합과 합성 Radio 4,000개·동시 브라우저 세션 10개 조회가 통과했다. |
| Windows 배포 | 동일 SHA의 6개 작업이 모두 첫 시도에 성공했다. 정식 v1.0.21 → 1.0.23 일반 사용자 업데이트에서 장비 설정, SSH 호스트 키, 바탕화면 바로가기 아이콘을 확인했다. 최초 검증에서 누락된 v1.0.21 기준 해시를 정식 EXE와 대조해 검증 도구에 등록했다. [전체 Windows 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47272867200) |

GitHub 단일 파일을 다시 내려받아 Windows PE 형식과 검증 설치 파일의 SHA-256 일치를 확인했다. 파일 크기는 44,248,064바이트, SHA-256은 `b14b0f48c3e1cfa948d58abe040a1eaf93449476aee18b9e001e63278a5e82a7`이다. GitHub 로그인 후 2026-12-11 14:32:24 KST까지 다운로드할 수 있다. 소유자에게 동일 링크를 한 차례 메일로 전달하고 보낸편지함에서 확인했다. [AWQM.exe 후보 다운로드](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47272867200/artifacts/15811868673)

현장 확인은 사내 WLC·AAA에서 실제 수치·원문·장비 연결 관계 대조와 72시간 연속 운영이다. `FIELD_UNVERIFIED`. 로컬 재현은 `python -m unittest discover -s tests`, `python -m tools.ui2_browser_validation --output <증거폴더>`, `python -m tools.browser_device_validation --output <증거폴더>/devices.json`, `python -m tools.aos810_replay_validation`을 사용한다.

## 1.0.22 후보 · 네 화면으로 구성한 운영 콘솔

작업 브랜치는 `feature/ui2-four-screen-console`, 빌드 소스는 `3375100bc5f3f46d9aa6e3f24ac6fa6cae177571`다. v1.0.21을 기반으로 첨부 HTML의 종합 현황, 실시간 관측, NOC 상황판, 장애 분석 순서를 적용했다. 하단 설정은 기존 장비·운영 설정으로 연결하며, 등록 장비가 없는 로컬 사용자는 종합 현황에서 장비 등록을 연다. [화면 예시와 사용법](../UI_2_OPERATIONS.md)

단일 Windows x64 설치 파일은 44,223,488바이트, SHA-256은 `c22f7799fa9433911ac1e0cf3098808a6d54db259e26eaa78f858bd2714d543d`다. GitHub 로그인 후 2026-12-11 13:25:39 KST까지 받을 수 있다. [AWQM.exe 후보 다운로드](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47266349386/artifacts/15809216403)

| 검증 | 실행 결과 |
|---|---|
| 소스 및 브라우저 | 후보 SHA에서 Windows 단위 시험 1,057개 중 1,056개 통과, 플랫폼 조건 1개 제외. Chrome·Edge 각 14개 표시 조건, 통합 UI의 해상도·테마·배율 8조합을 확인했다. |
| 네 화면 운영 | 5개 KPI와 WLC·채널별 이동, 범위별 Radio CSV, 로컬 원문과 파싱된 표, 권한에 따른 서비스 조회, 장애 선택·근거·CSV, 계정 변경 시 이전 관측 폐기를 합성 데이터로 확인했다. 통합 UI 시험의 장비 접속은 0건이다. |
| Windows 패키지 | Windows·브라우저·설치·일반 사용자·서비스·의존성 등 6개 작업이 성공했다. [전체 실행](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47264451473) |
| 정식 v1.0.21에서 업데이트 | 일반 사용자 권한으로 정식 v1.0.21에서 후보 v1.0.22로 업데이트해 장비 설정·SSH 호스트 키·바탕화면 바로가기를 확인했다. [업데이트 및 EXE 전달 검증](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/47266349386) |

현장 인수에는 실제 사내 WLC의 표시값과 CLI 원문 대조, 장시간 연속 운영이 남아 있다. RF 추세에는 선택한 실제 Radio의 시계열을 표시한다. 서비스에서 보관하지 않는 로컬 CLI 원문과 승인되지 않은 단말 자료는 해당 범위를 화면에 안내한다.

## AWQM v1.0.21 정식 배포

소유자가 1.0.21의 main 병합, 정식 릴리스 및 단일 EXE 링크 발송을 승인했다. 정식 배포 파일과 해당 파일의 빌드 SHA·SHA-256·전체 Windows 검증 기록은 버전별 릴리스 페이지에서 확인한다. 아래 후보의 파일 해시 및 다운로드 만료 시각은 후보 빌드에 해당한다. [v1.0.21 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.21) · [릴리스 노트](../releases/v1.0.21.md)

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
