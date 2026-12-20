<p align="center"><img src="awqm/assets/app.svg" width="68" alt="AWQM"></p>
<h1 align="center">Aruba Wireless Quality Monitor</h1>
<p align="center"><strong>AP는 온라인인데, 왜 사용자는 Wi-Fi를 쓸 수 없을까?</strong></p>

<p align="center">
  <a href="https://github.com/user-attachments/assets/02b02671-c21a-485b-9eaa-9883f28a84f1">
    <img src="docs/demo/AWQM_AP_Hang_Demo_30s_Cover.png" width="880" alt="30초 데모 재생. AP는 Up인 상태에서 접속 단말 수가 10대에서 2대로 줄어드는 합성 사례">
  </a>
</p>
<p align="center">
  <a href="https://raw.githubusercontent.com/sebia1993/Aruba-Wireless-Quality-Monitor/main/docs/demo/AWQM_AP_Hang_Demo_30s.mp4">MP4 다운로드</a>
</p>

무선망을 운영하다 보면 컨트롤러에 AP가 `Up`으로 표시돼도 새 단말이 접속하지 못하거나 연결된 단말의 통신이 멈추는 경우가 있습니다. 신고를 받고 장비를 조회할 때는 이미 증상이 사라지기도 합니다.

**AWQM**은 Aruba 무선 컨트롤러(WLC)의 조회 결과를 주기적으로 수집합니다. 운영자는 신고 시각을 기준으로 **접속 단말 수, 무선 채널 혼잡도, 수집 상태**를 대조하고 조사할 AP를 좁힐 수 있습니다.

<p align="center">
  <a href="https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest"><img alt="Windows 11 x64" src="https://img.shields.io/badge/Windows_11-x64-1769aa"></a>
  <a href="requirements.txt"><img alt="Python · Paramiko" src="https://img.shields.io/badge/Python-Paramiko-326b94"></a>
  <a href="docs/STORAGE.md"><img alt="SQLite WAL" src="https://img.shields.io/badge/SQLite-WAL-087f78"></a>
  <a href="https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/50024442705"><img alt="v1.0.46 Windows CI 6/6" src="https://img.shields.io/badge/v1.0.46_CI-6%2F6-218659"></a>
</p>

<p align="center"><a href="#case">탐지 사례</a> · <a href="#design">설계와 코드</a> · <a href="#checks">검증 결과</a> · <a href="https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest">Windows 다운로드</a> · <a href="OPERATIONS_GUIDE.md">운영 매뉴얼</a></p>

[![장애 관리 화면. Radio 102개 중 5 GHz 채널 44의 사용률이 85%로 표시된 예시](docs/ui3-screens/incidents.png)](docs/ui3-screens/incidents.png)

**화면 읽기** · 합성 데이터에서 Radio 102개 중 한 곳이 사용률 기준 75%를 넘었습니다. 해당 채널의 사용률은 85%, 간섭률은 5%입니다. 운영자는 이 지점에서 혼잡이 얼마나 지속됐는지, 같은 시간에 단말 품질도 떨어졌는지 살펴봅니다.

[종합 현황](docs/ui3-screens/overview.png) · [실시간 관측](docs/ui3-screens/observations.png) · [수집 진단](docs/ui3-screens/diagnostics.png) · [CLI 원문 대조](docs/ui3-screens/cli.png)

<a id="case"></a>

## AP가 온라인일 때 서비스 이상을 어떻게 찾을까?

무선 운영 경험을 바탕으로 두 가지 증상을 분리했습니다. **새 단말의 접속 실패**와 **기존 단말의 통신 정지**입니다. 접속 수만으로는 두 증상을 구별하기 어려워서, 조사 후보를 올린 이유와 확인할 수 없었던 항목을 함께 기록합니다.

### 접속 단말 수가 급감한 경우

아래는 [자동화 테스트](tests/test_hang_detection.py)의 입력과 기대 결과입니다. AP 서비스 이상 관찰(경로 C)은 기본 활성화입니다. 신뢰한 호스트 키와 MD 역할이 확인된 WLC의 기존 수집 데이터를 사용하며, 별도 상세 조회는 기본 꺼짐입니다.

| 순서 | 접속 단말 수 | AWQM의 판단 |
| --- | --- | --- |
| 기준선 계산 | 10 → 10 → 11 → 100 → 9대 | 5회 중앙값은 10대입니다. 일시적으로 100대가 잡힌 값의 영향을 줄입니다. |
| 조사 시작 | 2대 | 기준선보다 80% 감소해 관찰을 시작합니다. 송수신 근거가 없어 통신 정지 여부는 미확인으로 둡니다. |
| 지속 확인 | 1 → 2대 | 2분 간격의 후속 관측에서도 감소가 이어져 지속 상태로 전환합니다. |
| 회복 관찰 | 8 → 9 → 9대 | 단말 수의 회복을 기록합니다. 실제 서비스 복구는 해당 AP에서 접속과 통신을 재시험해 확인합니다. |

**오탐을 줄이는 기준** · 같은 시각의 중복 응답과 뒤늦게 도착한 과거 응답은 새 표본에서 제외합니다. 수집이 끊긴 구간은 단말 0대로 계산하지 않습니다.

[탐지 로직](awqm/hang_detection.py) · [관찰 모드와 판정 기준](docs/AP_HANG_DETECTION.md) · [현장 검증 범위](docs/AP_HANG_FIELD_SCOPE.md)

<a id="design"></a>

## 수집부터 장애 보고까지

```mermaid
flowchart TD
    W["Aruba WLC 클러스터"] -->|SSH 조회| C["Python 수집기"]
    C --> P["CLI 응답 정규화 및 표 해석"]
    P --> Q{"응답이 완전하고 최신인가?"}
    Q -->|예| A["접속 변화 및 RF 품질 분석"]
    Q -->|아니요| D["누락 항목과 마지막 성공 시각 기록"]
    A --> S["SQLite 관측 이력"]
    S --> U["웹 대시보드"]
    D --> U
    U --> R["장애 보고서 및 주간 요약"]
```

[설계 목표](docs/DESIGN.md) · WLC **4대**를 한 클러스터로 구성하고 AP **2,000대**, Radio **4,000개**, 단말 **20,000대**를 관측하는 규모를 목표로 삼았습니다. 실제 현장에서 확인한 처리 한도는 아직 측정하지 않았습니다.

| 운영 중 마주치는 문제 | 설계 결정 | 구현 근거 |
| --- | --- | --- |
| 관측을 늘리면 장비 부하도 커집니다. | WLC별 SSH 세션을 재사용하고 한 장비에는 한 번에 한 명령만 보냅니다. 혼잡이 지속된 AP를 선별해 상세 조회합니다. | [수집기](awqm/worker.py) · [집중 관측](docs/AP_FOCUS.md) |
| 여러 컨트롤러가 같은 클러스터 부하를 보고합니다. | 대표 출처를 선택해 중복 합산을 막고, 장비 간 보고가 충돌하면 미확인으로 표시합니다. | [클러스터 집계](docs/CLUSTER.md) |
| 신고 시점과 조사 시점의 무선 상태가 다릅니다. | Radio 원본은 7일, 5분 집계는 30일, 1시간 집계는 365일 범위로 조회합니다. | [관측 이력](docs/DIAGNOSTIC_HISTORY.md) |
| 보고서에서 관측값과 현장 판단이 섞이기 쉽습니다. | 시점별 근거를 HTML·CSV와 주간 요약으로 내보내고, 서비스 영향과 조치 결과는 운영자가 기록합니다. | [보고서 생성](awqm/incident_reports.py) |

<a id="checks"></a>

## 검증 결과와 다음 단계

| 구분 | 범위 |
| --- | --- |
| [v1.0.46 정식 배포](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.46) | 설정 개편과 트레이 개선 · [병합본 Windows CI 6/6](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/50024442705) |
| [v1.0.41 정식 배포 (이전 기록)](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/tag/v1.0.41) | WLC·AP·Radio 관측, RF 비교, 이력 내보내기, 온라인 AP 서비스 이상 후보 탐지 |
| [v1.0.41 Windows CI 6개 작업 통과](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/actions/runs/49198111793) | Windows 빌드, 브라우저 UI, 일반 사용자 실행, 설치 앱, 서비스 수명 주기, 의존성 검사 |
| 현장 검증 예정 | 실제 WLC·AAA 호환성, 72시간 연속 구동, 최초 자동 발견과 사용자 신고 시각 비교 |
| 후속 개발 범위 | AP 반복 단절 탐지 v2.1은 v1.0.41 당시 배포 범위에 포함되지 않았습니다. |

[v1.0.46에서 확인한 운영 제약 및 재현 시험](docs/STABILITY_V1046.md)

## Windows에서 시작하기

1. [최신 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest)에서 **AWQM.exe**를 받아 Windows 11 x64에서 일반 사용자 권한으로 실행합니다.
2. 대시보드에서 승인된 WLC 관리 주소와 공통 조회 계정을 등록하고 점검을 시작합니다.
3. **수집 진단**에서 명령별 마지막 성공 시각을 확인한 뒤 **실시간 관측**에서 AP와 Radio를 조회합니다.

[설치·트레이·업데이트 및 개발 환경](OPERATIONS_GUIDE.md) · [Windows 서비스](docs/WINDOWS_SERVICE.md) · [회귀 시험](docs/VALIDATION.md) · [CI 운영 기준](docs/CI_WORKFLOW.md)
