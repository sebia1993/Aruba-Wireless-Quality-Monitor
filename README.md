<p align="center"><img src="awqm/assets/app.svg" width="68" alt="AWQM"></p>
<h1 align="center">Aruba Wireless Quality Monitor</h1>
<p align="center"><strong>AP는 온라인인데, 왜 사용자는 Wi-Fi를 쓸 수 없을까?</strong></p>
<p align="center">
  <a href="https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest"><strong>Windows 11 x64용 AWQM.exe 다운로드</strong></a> ·
  <a href="#start">첫 장비 연결</a> · <a href="#case">탐지 사례</a> · <a href="#design">구조와 코드</a> · <a href="#checks">검증 범위</a>
</p>

**AWQM**은 Aruba 무선 컨트롤러(WLC)에서 AP 상태, 접속 단말 수, 무선 채널 품질을 주기적으로 수집하는 Windows 프로그램입니다. 사용자가 신고한 시각의 기록을 다시 열어 **AP 연결이 끊겼는지, 접속 단말이 급감했는지, 수집 자체가 멈췄는지** 구별할 수 있습니다.

**이 브랜치의 개인 PC용 변경 사항**은 다음과 같습니다. 아래 정식 버전과는 메뉴가 다릅니다.

| 지금 하려는 일 | 시작할 곳 |
| --- | --- |
| 수집되지 않는 WLC 찾기 | **현황 → 수집 상태**에서 대상과 마지막 관측을 확인합니다. |
| 무선 품질 확인 | **현황 → 무선 품질**에서 AP 대수와 문제가 관측된 Radio 수를 구분해 봅니다. |
| 과거 신고 조사 | **현황 → 장애 현황 → 신고 시각 조사**에서 저장된 자료를 조회합니다. 장애가 0건이어도 열 수 있습니다. |
| 특정 AP나 단말 찾기 | **AP 상태**에서는 확인이 필요한 AP가 먼저 보입니다. AP 찾기에 이름·MAC·SSID·BSSID·단말 ID를 입력하면 선택한 WLC 범위의 전체 AP에서 찾습니다. |
| 장비 연결과 수집 설정 | **설정**에서 장비를 등록한 뒤 점검을 시작합니다. |

개인용 앱이 실행 중일 때만 수집합니다. 구버전 Windows 서비스가 등록된 PC에서는 중복 수집 방지를 위해 관리자에게 기존 등록 해제를 요청하세요. 개인용 설정과 이력은 유지하며 구버전 서비스 자료는 이전하거나 삭제하지 않습니다.

**[v1.0.70 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.70)** · 2026년 12월 25일(한국 시간) · [Windows 검증 6개 작업 통과](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/51679823486)

| v1.0.70에서 달라진 점 | 운영자가 확인할 수 있는 내용 |
| --- | --- |
| 시간대별 RF 위험률 | 관측값이 없으면 **미측정**, 유효한 관측에서 위험 AP가 한 대도 없으면 **위험 0%**로 표시합니다. 저장해 둔 점검 제외 기간도 집계에 반영합니다. |
| 대량 저장과 중단 복구 | 같은 시각에 관측한 Radio 자료가 여러 묶음으로 저장돼도 함께 집계합니다. 비정상 종료 후에는 미처리 원본을 다시 읽고 이미 반영한 자료의 중복 집계를 막습니다. |
| 점검 시작과 종료 | SSH 인증 후 명령 셸을 열지 못한 경우 인증 성공과 첫 수집 실패를 구분합니다. 데스크톱은 종료 전에 이미 받은 요청을 처리하고, 서비스는 한 장비에서 종료 오류가 나도 나머지 자원을 정리합니다. |

<a id="start"></a>

## Windows에서 첫 장비 연결하기

1. [최신 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest)의 **Assets**에서 **AWQM.exe** 한 개를 받아 일반 사용자 권한으로 실행합니다. 설치가 끝나면 웹 대시보드가 열립니다. Python을 따로 설치할 필요가 없습니다.
2. **설정 → 장비 및 계정 → 첫 장비 연결**에서 WLC 관리 IP를 한 줄에 하나씩 붙여넣습니다. **계정 입력으로**를 누르고 공통 조회 계정의 아이디와 비밀번호를 입력하세요. 비밀번호 저장은 선택 사항입니다.
3. **연결 확인**을 누르고 결과를 살펴보세요. **모두 등록**을 누르면 연결을 확인하지 못한 장비를 포함해 유효한 새 주소를 모두 저장합니다. 정기 점검은 아직 시작되지 않습니다.
4. **현황으로 이동 → 장비별 점검**에서 확인된 장비를 선택하고 **점검 시작**을 누릅니다. 여러 대를 함께 시작할 때는 선택한 대수를 확인하세요. 인증이 끝난 뒤 **첫 수집 완료**가 표시되는지 확인합니다.

**확인 필요**에 표시된 장비는 사유를 확인하고 문제를 해결한 뒤 **이 장비만 다시 확인**을 누르세요. 공통 계정으로 로그인을 거부당했다면 추가 접속을 보류합니다. 이미 연결을 확인했던 장비도 새 로그인이 필요하면 기다려야 합니다.

다음 장비는 **장비 추가**에서 등록합니다. 이미 수집 중인 장비가 비어 보이면 **현황 → 수집 상태**에서 명령별 상태와 마지막 성공 시각을 확인하세요.

브라우저를 닫아도 데스크톱 수집은 계속됩니다. 트레이 아이콘을 더블클릭하면 대시보드가 다시 열립니다. 앱을 끝낼 때는 트레이 메뉴에서 **AWQM 종료**를 선택합니다.

[설치·업데이트와 트레이 사용법](OPERATIONS_GUIDE.md) · [점검을 시작할 수 없을 때](docs/STARTUP_RECOVERY.md)

## 신고를 받았을 때

| 확인할 내용 | 화면과 판단 기준 |
| --- | --- |
| 지금 먼저 볼 AP는 어디인가요? | **현황 → NOC 전체화면**에서 서비스 영향이 확인된 장애와 추가 확인이 필요한 AP를 구분합니다. |
| 특정 AP의 상태가 바뀌었나요? | **AP 상태**에서 AP를 선택합니다. 전체 접속 단말 수와 대역별 수치를 구분하고 Radio·SSID별 근거를 확인합니다. |
| 신고 시점에도 같았나요? | **현황 → 장애 현황**에서 현재 사건과 지난 이력을 대조합니다. 당시 관측과 현재 AP 요약을 구분하고, 현장에서 확인한 영향과 조치를 기록합니다. |
| 같은 AP가 반복해서 끊기나요? | **설정 → 감시 및 알림**에서 **반복 단절 감시 범위와 알림 조건**을 펼칩니다. 가용성 감시는 기본으로 꺼져 있습니다. 사이트와 담당 WLC 범위를 지정해야 반복 단절을 평가합니다. |

Radio 이력은 원본 최대 7일, 5분 집계 최대 30일, 1시간 집계 최대 365일까지 [조회](docs/DIAGNOSTIC_HISTORY.md)할 수 있습니다.

**설정 → 데이터 및 백업**에서 **설정 백업 및 복원**과 **수집 데이터 백업 및 복원**을 따로 관리합니다. 수집 경로와 백업 경로를 따로 지정할 수 있습니다. 예약 백업은 처음에는 꺼져 있으며 기본 간격은 6시간입니다. 복원할 때는 복원 지점을 검토하고 승인합니다. **수집 데이터 불러오기**는 별도 자료를 오프라인으로 분석하는 기능입니다.

<a id="case"></a>

## 접속 단말이 10대에서 2대로 줄었다면

회의가 끝나 여러 사람이 동시에 나가도 접속 단말은 줄어듭니다. AWQM은 이 변화를 **조사 신호**로 기록합니다. 송수신 근거가 부족하면 통신 정지 여부는 **미확인**으로 남깁니다.

<p align="center">
  <a href="https://sebia1993.github.io/Aruba-Wireless-Quality-Monitor/">
    <img src="docs/demo/AWQM_AP_Hang_Demo_30s_Cover.png" width="800" alt="AP가 Up인 동안 접속 단말 수가 급감하는 합성 사례의 30초 영상 재생">
  </a>
</p>
<p align="center"><a href="https://sebia1993.github.io/Aruba-Wireless-Quality-Monitor/">30초 데모 보기</a> · <a href="https://raw.githubusercontent.com/sebia1993/Aruba-Wireless-Quality-Monitor/main/docs/demo/AWQM_AP_Hang_Demo_30s.mp4">MP4 다운로드</a> · 합성 데이터 예시</p>

신뢰한 호스트 키와 관리형 장비(MD) 역할이 확인된 WLC에서는 기존 수집 결과를 이용하는 AP Hang 관찰(경로 C)이 기본으로 켜집니다. 이 경로는 정기 조회 명령을 추가하지 않습니다. [단말 급감 판정](awqm/hang_detection.py)은 직전 유효 표본 5개의 중앙값이 5대 이상이고 현재 접속 수가 그 값보다 80% 이상 감소했을 때 조사 후보로 올립니다.

| [합성 시험](tests/test_hang_detection.py)의 순서 | 접속 단말 수 | 판정 |
| --- | --- | --- |
| 기준선 계산 | 10 → 10 → 11 → 100 → 9대 | 중앙값은 10대입니다. 한 번만 기록된 100대의 영향을 줄입니다. |
| 관찰 시작 | 2대 | 80% 감소했습니다. 단말 급감과 통신 정지를 구분합니다. |
| 지속 확인 | 1 → 2대 | 이 예시에서는 2분 간격의 후속 관측에서도 감소가 이어집니다. |
| 회복 관찰 | 8 → 9 → 9대 | 단말 수가 회복됐습니다. 실제 서비스 복구는 해당 AP에서 접속과 통신을 재시험해 확인합니다. |

수집이 끊긴 구간은 단말 0대로 계산하지 않습니다. 중복 응답이나 뒤늦게 도착한 과거 응답도 새 표본에서 제외합니다.

[AP Hang 판정 근거](docs/AP_HANG_DETECTION.md) · [AP 가용성과 반복 단절](docs/AP_AVAILABILITY.md) · [현장 확인 범위](docs/AP_HANG_FIELD_SCOPE.md)

<details>
<summary>이전 화면 구성의 합성 예시 보기</summary>

아래 이미지는 기능 설명용으로 남겨 둔 이전 UI 예시입니다. 현재 메뉴 위치는 위의 데스크톱 안내를 참고하세요.

[![채널 44의 사용률이 85%인 합성 장애 관리 화면](docs/ui3-screens/incidents.png)](docs/ui3-screens/incidents.png)

[종합 현황](docs/ui3-screens/overview.png) · [관측 목록](docs/ui3-screens/observations.png) · [수집 진단](docs/ui3-screens/diagnostics.png) · [CLI 원문 대조](docs/ui3-screens/cli.png)

</details>

<a id="design"></a>

## 수집부터 장애 보고까지

```mermaid
flowchart TD
    W["Aruba 무선 컨트롤러"] -->|SSH 조회| C["Python 수집기"]
    C --> P["CLI 응답 해석"]
    P --> Q{"시각과 관측 근거가 유효한가?"}
    Q -->|예| A["AP 상태와 RF 품질 분석"]
    Q -->|아니요| D["수집 누락과 실패 원인 표시"]
    A --> S["SQLite 관측 이력"]
    S --> U["웹 대시보드"]
    D --> U
    U --> R["장애 보고서와 주간 요약"]
```

| 설계 결정 | 구현과 근거 |
| --- | --- |
| 장비 조회와 데이터 해석을 분리합니다. | [SSH 세션](awqm/ssh_shell.py) · [수집 작업](awqm/worker.py) · [ArubaOS 8 응답 해석](awqm/aos8.py) |
| 클러스터 부하는 대표 WLC 한 대의 보고값을 사용합니다. 30초 이내의 유효한 보고값이 서로 다르면 해당 합계를 보류합니다. | [클러스터 부하](awqm/cluster_load.py) · [관측 범위](docs/CLUSTER.md) |
| 원본 저장과 RF 재집계 과정에서 같은 관측이 두 번 반영되지 않도록 합니다. | [SQLite 저장](awqm/storage.py) · [시간대별 RF 집계](awqm/hourly_rf_store.py) · [중단 복구 시험](tests/test_stab22_rf_chunk.py) |
| 운영자가 관측 근거와 실제 서비스 영향을 구분해 기록합니다. | [장애 기록](docs/INCIDENTS.md) · [보고서 생성](awqm/incident_reports.py) |

<a id="checks"></a>

## 검증 범위

| 구분 | 확인한 내용 |
| --- | --- |
| [v1.0.70 배포 소스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/0ea5573f16b1ceca9e0f00146aec4f2853106b47) | [Windows CI #966](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/51679823486)에서 빌드·단위 시험, 브라우저 UI, 일반 사용자 실행, 설치 앱, 서비스 수명 주기, 의존성 검사까지 6개 작업이 통과했습니다. |
| [RF 화면 시험](tools/stab22_hourly_rf_browser.py) | 합성 데이터로 미측정, 위험 AP 0/150대(0%), 5/150대(3.3%)를 구분했습니다. |
| [릴리스 전 4시간 합성 시험](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/57#issuecomment-8047596330) | AP 2,000대, Radio 4,000개, 브라우저 2개로 240회 수집을 모의했습니다. 종료와 재시작 후 미처리 건수는 모두 0건이었습니다. 실제 장비에는 명령을 보내지 않았습니다. |
| 별도 확인이 필요한 범위 | 24시간 장기 시험 기준, 실제 WLC·AAA 호환성, 운영 DB와 72시간 연속 운용, Windows 11 물리 화면 배율과 탐색기 재시작 후 트레이 표시가 남아 있습니다. |

[Python 의존성](requirements.txt) · [회귀 시험 안내](docs/VALIDATION.md) · [Windows CI 정의](.github/workflows/windows-build.yml) · [릴리스 이력](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases)
