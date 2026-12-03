# Aruba Wireless Quality Monitor (AWQM)

Windows 11 x64에서 Aruba 무선 네트워크의 상태를 확인하는 프로그램입니다.

## 설치하고 대시보드 열기

1. [최신 정식 릴리스](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/releases/latest)에서 **AWQM.exe**를 내려받아 더블클릭합니다. 처음에는 일반 사용자 권한으로 오프라인 설치하고, 다음부터는 같은 파일로 설치된 앱을 엽니다.
2. 웹 대시보드가 자동으로 열립니다. Windows 앱은 알림 영역(시스템 트레이)에 숨겨집니다. 트레이 등록이 실패하면 서비스 관리 창을 표시합니다.
3. v0.50.2부터 설치하거나 업데이트하면 바탕화면에 **Aruba Wireless Quality Monitor** 바로가기가 생깁니다. 이 아이콘이나 시작 메뉴에서 대시보드를 다시 열 수 있습니다. 새 버전으로 업데이트하기 전에는 트레이에서 **AWQM 종료**를 선택하세요.

트레이 아이콘을 더블클릭하면 대시보드를 열고, 우클릭 메뉴에서 로컬 웹 설정, 서비스 관리 창, 업데이트 확인, 프로그램 종료를 선택합니다. 브라우저나 서비스 관리 창을 닫아도 로컬 수집은 유지됩니다. 명시적으로 AWQM을 종료하면 로컬 수집이 중단되지만 등록된 Windows 서비스는 독립적으로 동작합니다.

일반 설치 위치는 `%LOCALAPPDATA%\\Programs\\AWQM`입니다. v0.47.0 이전 설치 파일 자체는 재실행 동작이 바뀌지 않으며 다운로드 EXE를 설치 폴더에 덮어쓰지 마세요.

### 웹에서 실제 WLC 연결하기

관리자가 승인한 운영 HTTPS 주소가 있으면 기존 서버 관제 화면을 엽니다. 로컬 PC에서 처음 사용하거나 조회 계정 입력이 필요하면 **장비 설정**이 열립니다. 등록 장비와 계정이 준비된 PC에서 일반 진입하면 **운영 대시보드**가 열립니다.

왼쪽 첫 메뉴 **운영 대시보드**에서 WLC별 연결 상태, CPU 이용률, 활성 연결 수, 각 값의 마지막 성공 시각과 최근 수집 오류 5건을 확인하세요. **이전 값**은 함께 표시된 시각에 마지막으로 성공한 값입니다. **미측정**은 성공한 값이 아직 없다는 뜻입니다. 카드의 **AP**, **Radio**, **SSID · BSSID**, **명령 결과**를 누르면 해당 WLC에서 수집해 둔 상세 표의 첫 페이지가 열립니다. 이 이동 중에도 기존 수집은 계속됩니다.

1. **장비 설정**에서 공통 조회 계정명과 비밀번호를 한 번 입력합니다. 기본값은 이번 실행 동안만 사용입니다. **이 Windows 계정에 비밀번호 저장**을 선택하면 Windows 사용자 계정으로 암호화한 공통 비밀번호 하나를 저장합니다.
2. WLC 관리 IP를 한 줄에 하나씩 입력하고 **저장하고 점검 시작**을 누릅니다. 이미 등록한 장비는 **점검 시작**을 누르면 됩니다. 장비별로 로그인한 뒤 같은 SSH 세션에서 `show hostname`과 첫 점검을 실행합니다. 목록에는 **호스트네임 (관리 IP)**가 표시됩니다. 재실행 후에는 마지막으로 확인한 이름을 표시하며 다시 연결하면 갱신합니다.
3. 통신이 끊긴 장비는 15초, 30초, 1분, 2분, 이후 최대 5분 간격으로 재접속합니다. 공통 계정 인증이 거부되면 새 로그인을 보류합니다. 계정을 확인한 뒤 점검을 다시 시작하세요. 장비의 SSH 키는 첫 접속에서 자동 저장합니다. 같은 IP의 키가 바뀌면 해당 장비는 비밀번호 전송 전에 차단합니다.
4. **실시간 관측**에서 현재 실행 중인 명령과 항목별 마지막 성공·다음 조회 시각을 확인합니다. CPU만 성공하면 부분 관측으로 표시합니다. 이전 값을 볼 때는 시각을 함께 확인하세요. **명령 결과**에서 표를 읽지 못한 이유와 마지막 시도를 확인할 수 있습니다. 브라우저를 닫아도 점검은 계속됩니다.
   AWQM은 새 SSH 세션이 `#` 프롬프트로 열리면 첫 조회 전에 `no paging`을 한 번 실행합니다. 조회 계정이 이 명령을 사용할 수 없거나 `>` 프롬프트로 접속한 경우에는 `-- More --`가 나타날 때 자동으로 다음 페이지를 읽습니다. [ArubaOS 8 페이징 명령](https://arubanetworking.hpe.com/techdocs/CLI-Bank/Content/aos8/paging.htm)
5. **운영 설정**에서 기본 수집 간격(60~600초)을 지정할 수 있습니다. 조회를 중단하거나 장비를 삭제하려면 로컬 웹에서 처리하세요.
6. 서비스 수집으로 전환할 때는 **운영 설정 → Windows 서비스 관리**에서 서비스 준비 상태를 확인하세요. **운영 서비스 전환 준비**를 누르고 로컬 SSH 종료가 확인되면 서비스 호스트의 관리자가 트레이에서 서비스를 시작합니다. 승인 주소를 확인한 뒤 **서버 운영 관제 화면 열기**를 눌러 기존 Aruba 개인 계정으로 로그인하세요. 장기 이력·보존·백업은 운영 서비스에서 관리합니다.

로컬 웹 설정은 127.0.0.1의 데스크톱 앱에서만 발급한 실행 세션 토큰과 정확한 Origin을 요구합니다. 승인된 원격 운영 HTTPS 대시보드의 기존 인증/권한, 서비스 설정과 보호된 저장소는 별도로 유지합니다. 로컬 화면은 실행 중 관측만 표시하며 장기 DB 보존·백업·장애 알림 설정 및 실측 단말 Airtime은 지원하지 않습니다. 원격 설정 변경 API를 추가하지 않았습니다.

### 수집 서비스를 운영하는 관리자

서비스 호스트에서는 `AWQM.exe /ALLUSERS`로 시스템 설치를 준비합니다. 신규 호스트에는 `%ProgramFiles%\AWQM`에 프로그램이 설치됩니다. 승인된 WLC 설정·호스트 키·인증서와 전용 서비스 계정을 준비한 관리자는 같은 앱에서 서비스를 등록·시작·중지할 수 있습니다. 기존 서비스가 있는 호스트에는 설치 프로그램이 별도 업데이트 후보를 준비합니다. [서비스 설치와 운영](docs/WINDOWS_SERVICE.md) · [기존 설치 업데이트](docs/PROGRAM_SWITCH.md)

운영 적합성 확인에는 현장 WLC·AAA·Airtime 검증, Windows 11 재부팅 후 서비스 자동 시작, 해당 빌드의 72시간 시험 결과가 필요합니다. 버전별 상태는 릴리스 노트에서 확인하세요.

## 실행 (개발 환경)

소스 저장소에서 [개발용 회귀 시험 절차](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/v1.0.0/docs/VALIDATION.md)와 [FR별 개발 결과](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/v1.0.0/docs/REMAINING_DEVELOPMENT_REPORT_KO.md)를 확인할 수 있습니다. 설치 파일을 처음 실행하면 실제 장비 등록 화면 또는 관리자가 지정한 운영 대시보드가 열립니다.
```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python launcher.py
```
Windows에서 실행하면 운영 대시보드 또는 로컬 장비 설정이 열립니다.

## 오프라인 CLI 파서 확인
```sh
python launcher.py --validate-cli radio local-output.txt
```
Windows EXE에서도 동일하게 `AWQM.exe --validate-cli radio local-output.txt`를 사용할 수 있습니다. 명령 종류: radio, inventory, active, association, cpu, client, stats, bss. 기본 결과는 건수 또는 CPU 값이며 SSH에 연결하지 않습니다. 실제 CLI 결과는 사내 PC 밖으로 전송하지 않습니다. --detail 출력에는 식별 정보가 포함될 수 있으므로 주의하십시오.

## 승인된 현장 검증용 1회 진단 (선택)

`AWQM.exe --collect-once --help`로 옵션을 확인합니다. 실제 접속은 운영자가 승인된 관리 IP와 검증된 known_hosts, 조회 계정을 제공하고 명시적으로 실행할 때만 수행합니다. 기존 승인된 운영 절차에 따르십시오. 진단 모드는 웹 서버를 열지 않으며, 실제 CLI/장비 호환성은 아직 미검증입니다. 자세한 절차는 [현장 진단 안내](docs/DIAGNOSTIC.md) 참고.

## Windows 진단 서비스 (현장 검증 후보 기능)

시스템 설치의 `AWQM.exe`가 Windows 서비스와 관리 작업을 함께 처리합니다. 명령줄에서는 설치 폴더에서 `.\\AWQM.exe --manager --help`로 관리 명령을 확인할 수 있습니다. 사내 승인, 비관리자 전용 서비스 계정, 보호된 NTFS 폴더, 검증된 WLC Host Key 및 DPAPI 자격 증명을 준비한 뒤 설치합니다. 관리자는 등록 전에 설치 폴더와 런타임 파일의 쓰기 권한을 확인합니다. [서비스 구성 및 검증 절차](docs/WINDOWS_SERVICE.md).

## 진단 서비스의 HTTPS 웹 조회 (선택)

기본적으로 웹은 비활성화됩니다. 운영자가 사내 승인된 IP/CIDR, 등록된 인증 WLC, 인증서 SAN 및 기존 개인 ID 권한을 보호된 config/web.json에 명시한 경우에만 서비스의 진단 조회 화면을 활성화합니다. Radio 필드 의미와 호환성은 아직 미검증이며 사용자 식별·자동 원인 판정은 제공하지 않습니다. [진단 웹 설정 및 제한](docs/DIAGNOSTIC_WEB.md).

## 현장 검증 기반 Radio 품질 점수 (선택)

기본값은 미검증 진단 관측입니다. 운영자가 실제 장비의 측정값 의미와 식별 관계를 검증하고 보호된 로컬 검증 기록을 구성하면, 승인된 Radio에 대해서만 기존 균형형 점수/지속 위험 정책을 적용합니다. Host Key·OS·검증 기간이 일치하지 않으면 점수를 제공하지 않습니다. [현장 검증 및 활성화 조건](docs/FIELD_VALIDATION.md).

## Radio 위험 이력 및 운영자 검증

승인된 Radio 통계의 지속 위험, 회복 관측, 확인 불가 및 관측 조건 변경 이력을 보존합니다. RF04(혼잡 관측)과 원인 미확인을 구분하며, 특정 단말이나 외부 간섭 원인은 확정하지 않습니다. 인증된 운영자는 근거 버전을 선택하여 검증 결과를 기록할 수 있습니다. [장애 관측·근거 검증 안내](docs/INCIDENTS.md).

## 현장 승인 기반 단말 정밀 조회 (기본 비활성)

별도 client-validation.json으로 Radio 검증 및 Client Table 지표 의미·개인정보 처리 승인을 연결해야 합니다. 지속적인 Radio 혼잡 AP만 자동 정밀 조회 대상으로 선정합니다. 임시 식별자 기반 단말 품질 관측을 제공하며 MAC·SSID 원문은 단말 이력 DB에 저장하지 않습니다. 재전송·Airtime·실제 원인 기여는 아직 산정하지 않습니다. [단말 상세 수집 안내](docs/CLIENT_VALIDATION.md).

## RF Neighbor 오프라인 검증

`AWQM.exe --validate-cli neighbors local-arm-neighbors.txt`로 AOS 8.9+ 형식의 저장된 ARM Neighbor 결과를 로컬에서 검사합니다. 채널 블록 중첩과 상관관계는 명시적으로 검증된 채널 구성과 직접 관측을 요구합니다. 현재 실제 Neighbor 자동 수집 및 장애 후보 통합은 활성화하지 않습니다. [RF 분석 계약](docs/RF_NEIGHBORS.md).

## 별도 Station Stats 현장 검증 (기본 비활성)

현장 승인된 단말 상세 수집에 한해 Station Stats의 성공 프레임 재시도 구간 분석을 별도 승인으로 활성화할 수 있습니다. 동일 접속 조건과 최소 프레임 수가 충족되지 않으면 미확인으로 표시합니다. Airtime 실측은 아직 활성화하지 않습니다. [Station Stats 검증 안내](docs/STATION_VALIDATION.md).

## WLC 클러스터 상태 및 부하 관측

WLC별 CPU·Peer 상태 및 Active/Standby AP·단말 수를 종합 현황에서 확인할 수 있습니다. 클러스터 전체 부하는 한 대표 출처로 계산하고, 동일 관측을 중복 합산하지 않습니다. 누락 및 상태 상충은 미확인으로 처리하며 장비 Hang/Down을 확정하지 않습니다. [클러스터 관측 안내](docs/CLUSTER.md).

## 장애 보고서 및 데이터 보존

위험 관측 상세에서 HTML·CSV 보고서와 주간보고 요약을 제공합니다. 실제 서비스 영향이나 조치 결과를 임의 생성하지 않습니다. 선택적 로컬 보존 정책은 집계와 백업, 장애 근거가 검증된 경우만 오래된 원본을 삭제합니다. 기본값은 자동 삭제 비활성입니다. [유지보수 안내](docs/MAINTENANCE.md).

## 선택적 RF Neighbor 실제 조회

별도 현장 검증 기록을 통해 BSSID 지정 조회와 수신 Radio·채널 블록·OTA 시간을 검증한 경우에만 자동 RF Neighbor 조회가 가능하도록 연결했습니다. 실제 원인 확정이나 물리 위치 추정은 하지 않습니다. [RF Neighbor 검증 조건](docs/RF_NEIGHBORS.md).

## 선택적 단말 접속 관측 이력

현장 검증 및 개인정보/보존 승인, 별도 DPAPI 키가 있는 경우 관리자 전용 30일 단말 접속 관측 이력과 A/S-UAC 테이블 관측을 제공합니다. Radio와 분리된 association.db를 사용하며 원본 단말 식별 정보를 저장하지 않습니다. [설정 및 제약](docs/ASSOCIATION_HISTORY.md).

## 규모 검증 및 업데이트 준비

[검증 안내](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/v1.0.0/docs/VALIDATION.md)와 [오프라인 업데이트 준비](docs/PACKAGE_STAGE.md). 전체 합성 규모의 단회 수집 검증은 개발 측에서 수행합니다. 72시간 연속 구동 시험은 사용자 직접 검증 항목(2026-11-25 확정)으로 분리하며, 실제 시험 결과 확인 전에는 통과로 기록하지 않습니다. 패키지 스테이징은 설치나 서비스 변경을 수행하지 않습니다.

## 선택적 수동 정밀 조사 예약

현장 승인된 지속 혼잡 AP를 선택해 Client Table 조회를 예약하고, 동일 요청 재전송 및 자동 작업 중복 접수를 방지합니다. 실행 전 물리 AP 식별과 보호 정책을 다시 확인합니다. [수동 조사 및 제한](docs/MANUAL_JOBS.md).

## Radio 관측 이력과 추세

AP 상세에서 원본 7일, 5분 집계 30일, 1시간 집계 365일 조회 및 HTML/CSV 출력과 채널 추세 차트를 지원합니다. 미집계·결측 구간을 정상으로 간주하지 않습니다. [장기 이력 안내](docs/DIAGNOSTIC_HISTORY.md).

## 점검 시간 수집 제어

관리자 전용 WLC별/전체 수집 일시정지·재개와 로컬 관리자 복구 기능을 제공합니다. 요청 접수와 실제 적용을 구분하고 진행 중인 조회는 종료할 때까지 기다립니다. 장비 설정이나 재부팅은 수행하지 않습니다. [점검 제어 안내](docs/OPERATIONS.md).

## 업데이트 준비 및 롤백 복구 사본

정지된 서비스의 이전 실행 파일, 보호된 설정·자격 증명·DB·로그와 신규 ZIP을 검증된 복구 묶음으로 생성합니다. 기존 설치를 덮어쓰거나 서비스를 시작하지 않습니다. [업데이트 준비 절차](docs/UPDATE_SNAPSHOT.md).

## 중지된 서비스의 프로그램 교체

승인된 ZIP과 기존 복구 묶음을 검증한 후 중지·시작 비활성화 상태에서 프로그램 폴더만 교체하고, 운영 상태 변경 전 이전 프로그램으로 되돌리는 기능입니다. 실제 설치 검증은 아직 필요하며 운영 데이터 자동 덮어쓰기 및 자동 시작은 제공하지 않습니다. [프로그램 교체 및 제한](docs/PROGRAM_SWITCH.md).

## 실시간 화면 알림

인증된 WSS로 새 게시 상태를 알리고 기존 HTTPS 조회로 갱신합니다. 연결 불가 시 주기 조회로 대체하며 장비 명령은 전송하지 않습니다. [실시간 알림 안내](docs/REALTIME.md).

## 선택적 단말 재시도 상관관계

별도 현장 승인과 개인정보 검증 후 동일 Radio의 시간 정렬된 단말 품질 저하를 비교하여 RF03 간접 후보를 표시합니다. 단말 원인 확정 및 실측 Airtime은 제공하지 않습니다. [비교 기준 및 제한](docs/CLIENT_CORRELATION.md).

## 선택적 RF03 집계 근거 보존

별도 보존 승인 시 Radio 수준의 비교·저하 단말 수 및 관측 시각만 장애 이력에 기록합니다. 개인 단말 식별자 또는 원인 확정은 저장하지 않습니다. [승인 및 제한](docs/CLIENT_CORRELATION.md).

## 선택적 WLC 메모리·Datapath 관측

별도 현장 검증과 승인 후 메모리 요약과 Datapath CPU별 1초·4초 사용률을 조회합니다. CPU 목록·검증 만료·보호 상태를 확인하며 64초 통계는 원인 판단에 사용하지 않습니다. [자원 관측 안내](docs/CONTROLLER_RESOURCES.md).

## 빌드 의존성 보안 검증

Windows 실행 파일에 포함된 의존성 버전을 별도 CI에서 취약점 조회하고 누락·검사 실패·알려진 취약점은 보안 검증 미통과로 처리합니다. [보안 검증 범위](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/v1.0.0/docs/DEPENDENCY_AUDIT.md).

## SSH 호환성

조회 연결에는 Paramiko 5.1.0과 cryptography 50.0.2를 사용합니다. 장비별 SSH 알고리즘 지원 여부는 현장에서 확인하세요. [의존성 검증 안내](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/v1.0.0/docs/DEPENDENCY_AUDIT.md)

## AP Standby / UAC DB 관측

별도 현장 검증 후 AP Standby 및 UAC AP DB의 현재 물리 AP 일치 관측을 제공하며, 단말 UAC 또는 장애 상태로 단정하지 않습니다. [검증 및 제한](docs/AP_ANCHORS.md).

## HTTPS 요청 보호

절대 연결 시간과 헤더 크기를 제한하고 정상 WSS 전환을 보존합니다. [보안 제한](docs/HTTP_BOUNDS.md).

## 업데이트 이후 데이터 복구

설정과 자격 증명이 이전 사본과 동일한 중지·시작 비활성 서비스에 한해, 신규 데이터와 로그를 별도 보존하고 이전 데이터 및 프로그램을 복원합니다. 자동 시작하지 않습니다. [복구 조건 및 제한](docs/DATA_ROLLBACK.md).

## Airtime 현장 검증용 오프라인 검사

`--validate-cli client-info-airtime`와 `--compare-file`로 두 출력의 TID 필드 구조·변화 수를 확인합니다. 실제 Airtime 수치나 원인 확정은 하지 않습니다. [검증 기준](docs/AIRTIME_VALIDATION.md).

## 진단 웹 화면 검증

별도 Chromium CI에서 실제 로그인, AP 검색/페이지 이동, 상세 및 이력 내보내기, 메뉴 전환, 권한과 세션 만료, WSS 및 두 화면 크기를 합성 데이터로 검사합니다. 브라우저 테스트 도구는 EXE에 포함하지 않습니다. [검증 안내](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/v1.0.0/docs/VALIDATION.md).

## Windows 설치 프로그램 빌드

서비스와 데스크톱 창은 같은 실행 파일을 사용합니다. Windows 빌드 워크플로는 고정된 Python 및 SQLite 런타임으로 PyInstaller 폴더 빌드를 만들고, 내부 서비스 업데이트 ZIP을 검증합니다. Inno Setup으로 내부 설치 파일을 만들고 Windows 기본 .NET Framework 기반 단일 다운로드 EXE `AWQM.exe`에 내장합니다. [Windows 빌드 및 검사](.github/workflows/windows-build.yml)

## 개발/배포 CI 구분

일반 커밋은 변경 기반 빠른 검증, 핵심 브랜치의 웹 관련 수정은 독립 브라우저 검증을 수행합니다. 전체 빌드와 보안 검증은 명시적인 `[awqm-full]` 요청으로 실행합니다. [CI/CD 운영 기준](https://github.com/sebia1993/Aruba-Wireless-Quality-Monitor/blob/v1.0.0/docs/CI_WORKFLOW.md).

### 수집 오류 알림 및 운영 DB 상태

로컬 웹 운영 설정에서 Windows 트레이 수집 오류 알림을 켤 수 있습니다(기본 꺼짐). 같은 오류 반복을 억제하고, 현재 실행 동안 최근 50건을 웹에서 확인합니다. 의도적인 중지·삭제·일회성 연결 테스트는 알리지 않습니다. 이는 실제 AP Down/서비스 장애 판정이 아닙니다. 승인된 HTTPS 운영 서비스의 관리자 상태 조회에는 백업 시각, 디스크 상태, 보존 정책 및 아카이브 만료 적용 상태를 표시합니다. 데이터 삭제·보존 정책 변경은 기존 보호된 로컬 승인 절차를 유지합니다.
