<p align="center"><img src="awqm/assets/app.svg" width="68" alt="AWQM"></p>
<h1 align="center">Aruba Wireless Quality Monitor</h1>
<p align="center"><strong>AP는 온라인인데, 왜 사용자는 Wi-Fi를 쓸 수 없을까?</strong></p>
<p align="center">
  <a href="https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest"><strong>Windows 11 x64용 AWQM.exe 다운로드</strong></a> ·
  <a href="#start">첫 장비 연결</a> · <a href="#case">탐지 사례</a> · <a href="#design">구조와 코드</a> · <a href="#checks">검증 범위</a>
</p>

**AWQM**은 Aruba 무선 컨트롤러(WLC)에서 AP 상태, 접속 단말 수, 무선 채널 품질을 주기적으로 수집하는 Windows 프로그램입니다. 사용자가 신고한 시각의 기록을 다시 열어 **AP 연결이 끊겼는지, 접속 단말이 급감했는지, 수집 자체가 멈췄는지** 구별할 수 있습니다.

**[v1.0.74 변경 안내](docs/releases/v1.0.74.md)** · [Windows 최신 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest)

| 지금 하려는 일 | 시작할 곳 |
| --- | --- |
| 첫 장비 연결 | **설정 → 장비 및 계정**에서 장비를 등록한 뒤 **현황 → 장비별 수집 관리**에서 정기 수집을 시작합니다. |
| 수집이 늦은 장비 찾기 | **현황 → WLC 수집 상태**에서 최근 자료가 확인된 WLC 수와 장비별 마지막 수집 성공 시각을 봅니다. |
| 문제가 의심되는 AP 찾기 | **현황 → 확인 필요 AP**를 누르면 **AP 상태**에서 해당 목록과 확인 사유가 열립니다. |
| 신고 시각 조사 | **AP 상태 → 시간대별 조회**에서 WLC와 발생 시각을 선택합니다. 장애 기록이 없어도 저장된 측정값을 조회할 수 있습니다. |
| 특정 AP나 단말 찾기 | **AP 상태 → AP 찾기**에 이름·MAC·SSID·BSSID·단말 ID를 입력합니다. 선택한 WLC 범위 안에서 전체 AP를 검색합니다. |

개인용 앱이 실행 중일 때만 수집합니다. 구버전 Windows 서비스가 등록된 PC에서는 중복 수집 방지를 위해 관리자에게 기존 등록 해제를 요청하세요. 개인용 설정과 이력은 유지하며 구버전 서비스 자료는 이전하거나 삭제하지 않습니다.

<a id="start"></a>

## Windows에서 첫 장비 연결하기

1. [최신 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest)의 **Assets**에서 **AWQM.exe** 한 개를 받아 일반 사용자 권한으로 실행합니다. 설치가 끝나면 웹 대시보드가 열립니다. Python을 따로 설치할 필요가 없습니다.
2. **설정 → 장비 및 계정 → 첫 장비 연결**에서 WLC 관리 IP를 한 줄에 하나씩 붙여넣습니다. **계정 입력으로**를 누르고 공통 조회 계정의 아이디와 비밀번호를 입력하세요. 비밀번호 저장은 선택 사항입니다.
3. **연결 한 번 확인**을 눌러 결과를 살펴보세요. 예를 들어 3대 중 1대만 연결을 확인했어도 **3대 목록에 저장**을 누르면 나머지 2대까지 저장합니다. 저장만으로 정기 수집이 시작되지는 않습니다.
4. **현황에서 수집 대상 선택**을 누르고 수집할 WLC에 체크합니다. 예를 들어 3대를 체크했다면 **선택한 3대 수집 시작**을 누릅니다. 인증 성공 후 첫 수집 결과까지 확인하세요.

**확인 필요**에 표시된 장비는 사유를 살펴보세요. 공통 계정으로 로그인이 거부되면 다른 장비의 연결 확인도 중단될 수 있습니다. 계정 문제를 해결한 뒤 **이 장비만 다시 확인**을 누르세요. 다음 장비는 **장비 추가**에서 등록합니다.

브라우저를 닫아도 수집은 계속됩니다. 트레이에서 일시정지한 뒤 재개하면 원래 수집하던 장비만 다시 연결합니다. 트레이 아이콘을 더블클릭하면 대시보드가 다시 열립니다. 앱을 끝낼 때는 작업 표시줄 시계 옆 AWQM 아이콘을 오른쪽 클릭하고 **AWQM 종료**를 선택합니다.

[설치·업데이트와 트레이 사용법](OPERATIONS_GUIDE.md) · [정기 수집을 시작할 수 없을 때](docs/STARTUP_RECOVERY.md)

## 신고를 받았을 때

1. **현황 → WLC 수집 상태**의 ‘3 / 4대’는 대상 WLC 4대 중 3대의 최근 자료를 확인했다는 뜻입니다. 나머지 1대는 수집이 늦었을 수 있으니 마지막 수집 성공 시각과 명령별 결과를 확인합니다.
2. **확인 필요 AP**에 먼저 확인할 3대의 사유와 관련 측정값, 나머지 사유별 대수가 표시됩니다. 이름을 누르면 AP 상세가 열립니다. 카드를 눌러 목록에서 연결 끊김, 통신 정지 의심, 무선 품질 이상 등 실제 확인 사유를 살펴봅니다. 사유가 여러 개여도 한 AP는 한 대로 셉니다. **자료가 부족한 AP**에도 함께 표시될 수 있습니다.
3. AP를 모르면 **AP 상태 → 시간대별 조회**에서 발생 시각을 지정하고 **발생 시각 전후 조회**를 누릅니다. 상단의 **전체 WLC**를 유지하면 현재 범위의 모든 WLC를 한 대씩, Radio 50개씩 자동 조회합니다. WLC별 버튼에서 측정값이 있는 Radio 수와 위험 여부를 확인하세요. 결과에서 AP를 누르고 발생 전·당시·후와 최근의 측정 시각과 수치를 대역별로 비교하세요. AP를 이미 알면 해당 AP 상세에서 **발생 시각 전후 조회**를 바로 엽니다. 측정값이 없는 구간은 정상 여부를 판단할 수 없습니다.
4. AP 상세의 **장애 이력·조치**에서 이전 기록을 확인합니다. 새 신고를 남길 때는 **현장 기록 → 사용자 신고 → 신고만 기록**을 선택합니다. 저장 자료를 조회하거나 신고만 기록할 때는 장비에 추가로 접속하지 않습니다.

Radio 이력은 원본 최대 7일, 5분 집계 최대 30일, 1시간 집계 최대 365일까지 [조회](docs/DIAGNOSTIC_HISTORY.md)할 수 있습니다.

정기 수집 중 연결된 AP가 끊김으로 바뀔 때 한 번만 기록합니다. 재실행해도 최근 24시간에 확인한 끊김을 합산합니다. 첫 관측부터 끊긴 AP는 현재 상태만 표시합니다. 앱이 꺼져 있던 시간과 수집 사이의 짧은 끊김은 알 수 없습니다. 별도 감시 설정은 필요 없습니다.

**설정 → 감시 및 알림**에서 Windows 알림을 설정합니다. AP 연결 끊김과 복구는 AP 상세에서 확인하세요. 수집 오류, 통신 정지 의심(Hang), 브라우저의 무선 품질 알림은 각각 설정한 조건을 따릅니다.

**설정 → 데이터 및 백업**에서 **설정 백업 및 복원**과 **수집 데이터 백업 및 복원**을 따로 관리합니다. 예약 백업은 처음에 꺼져 있으며 기본 간격은 6시간입니다. 복원 전에는 실제 복원 시점을 확인합니다. **수집 데이터 불러오기**는 별도 자료를 오프라인으로 분석하는 기능입니다.

<a id="case"></a>

## 접속 단말이 10대에서 2대로 줄었다면

회의가 끝나 여러 사람이 동시에 나가도 접속 단말은 줄어듭니다. AWQM은 이 변화를 **조사 신호**로 기록합니다. 송수신 근거가 부족하면 통신 정지 여부는 **미확인**으로 남깁니다.

<p align="center">
  <a href="https://sebia1993.github.io/Aruba-Wireless-Quality-Monitor/">
    <img src="docs/demo/AWQM_AP_Hang_Demo_30s_Cover.png" width="800" alt="AP가 Up인 동안 접속 단말 수가 급감하는 합성 사례의 30초 영상 재생">
  </a>
</p>
<p align="center"><a href="https://sebia1993.github.io/Aruba-Wireless-Quality-Monitor/">30초 데모 보기</a> · <a href="https://raw.githubusercontent.com/sebia1993/Aruba-Wireless-Quality-Monitor/main/docs/demo/AWQM_AP_Hang_Demo_30s.mp4">MP4 다운로드</a> · 이전 화면으로 만든 합성 데이터 예시</p>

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

아래 이미지는 이전 버전입니다. 예전의 ‘장애 관리’ 화면에 있던 이력과 조치는 **AP 상태 → AP 선택 → 장애 이력·조치**에서 확인하세요. 신고 당시 측정값은 **AP 상태 → 시간대별 조회**에서 찾습니다.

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

아래 v1.0.70의 Windows 시험과 4시간 합성 시험은 해당 **이전 버전**의 기록입니다. 현재 소스의 검증 결과는 [Windows 작업 이력](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/workflows/windows-build.yml)에서 대상 커밋을 확인하세요.

| 구분 | 확인한 내용 |
| --- | --- |
| [v1.0.70 배포 소스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/commit/0ea5573f16b1ceca9e0f00146aec4f2853106b47) | [Windows CI #966](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/51679823486)에서 빌드·단위 시험, 브라우저 UI, 일반 사용자 실행, 설치 앱, 서비스 수명 주기, 의존성 검사까지 6개 작업이 통과했습니다. |
| [RF 화면 시험](tools/stab22_hourly_rf_browser.py) | 합성 데이터로 미측정, 위험 AP 0/150대(0%), 5/150대(3.3%)를 구분했습니다. |
| [릴리스 전 4시간 합성 시험](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/pull/57#issuecomment-8047596330) | AP 2,000대, Radio 4,000개, 브라우저 2개로 240회 수집을 모의했습니다. 종료와 재시작 후 미처리 건수는 모두 0건이었습니다. 실제 장비에는 명령을 보내지 않았습니다. |
| 별도 확인이 필요한 범위 | 24시간 장기 시험 기준, 실제 WLC·AAA 호환성, 운영 DB와 72시간 연속 운용, Windows 11 물리 화면 배율과 탐색기 재시작 후 트레이 표시가 남아 있습니다. |

[Python 의존성](requirements.txt) · [회귀 시험 안내](docs/VALIDATION.md) · [Windows CI 정의](.github/workflows/windows-build.yml) · [릴리스 이력](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases)
