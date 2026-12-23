# AP 행 탐지 현장 범위 등록

## 기존 표로 확인하는 클러스터

경로 C는 이미 수집된 `show lc-cluster group-membership` 결과에서 현재 세션의 자기 자신 행과 연결된 구성원을 확인한다. 목록의 모든 구성원 주소가 등록된 MD 관리 주소 또는 기존 `config/cluster-aliases.json`의 슬롯별 self-IP와 대응해야 한다. AP가 기존 owner의 완결 Active 표에서 사라진 뒤에 같은 그룹의 다른 MD가 각각 완결 Active 표를 한 번 보내야 소실과 owner 이동을 구분할 수 있다. 다른 클러스터의 수집은 이 유예를 끝내지 않는다. 기존 수집 모드에서 membership을 제공하지 않거나 등록되지 않은 peer가 있으면 해당 AP에 `PEER_POLL_PENDING`을 표시한다. Hang 탐지가 membership 조회를 추가하지 않는다.

## 선택 수집을 여는 조건

§0의 현장 검증 뒤 로컬 관리자만 소유자 프로필의 `config/hang-failure-scopes.json`을 준비한다. 이 파일은 현장 PC에 둔다. 최초 설치 후 수집 프로세스를 다시 시작하면 Desktop 단독 모드와 Service가 같은 형식의 설정을 읽는다. 설정에서 해당 경로의 허용을 켜고 검증된 MD별 옵트인을 켠다. 최초 응답은 기준선으로 저장한다. 표적 조회는 현재 물리 AP와 열린 사건을 재확인한 뒤 동일 SSH 세션의 유휴 슬롯에서 진행한다. 같은 소유자·세션에서 신뢰된 실제 Down이 확인되면 그 AP의 대기 조회는 중지하고 진행 중 결과는 폐기한다. 다른 AP는 영향을 받지 않는다.

파일의 최상위 필드는 정수 `version`(2)과 `nodes` 배열이다. 각 노드에는 다음 필드가 필요하다. 이전 v1은 기존 검증된 일괄 범위만 유지하고 대상 조회는 보류하며, 현장 관리자가 v2의 AP별 목록을 새로 승인한 뒤 옵트인을 다시 켜야 한다. 승인 목록의 값은 화면·로그·공개 자료에 내보내지 않는다.

| 필드 | 현장에서 입력할 값 |
| --- | --- |
| `owner`, `fingerprint`, `account` | 개별 관리 IP, 신뢰된 SHA256 SSH 지문, 검증에 사용한 읽기 전용 계정 |
| `model`, `build` | 같은 세션의 기존 `show version` 결과에 기록되는 모델과 네 부분의 AOS 8 버전. 유효한 기존 버전 관측이 필요하다. |
| `scope`, `revision`, `approved_utc`, `expires_utc` | 검증한 수집 범위, 현장 재검증 식별자, 승인·만료 UTC epoch 초 |
| `checks` | `read_only`, `target_comparison`, `complete_footer`, `output_scope`, `row_identity`, `reason_mapping`, `timing_and_load`, `current_owner_bssid`를 현장에서 각각 확인한 후 모두 true로 기록 |
| `physical_aps_compared` | 해당 노드에서 독립적으로 대조한 물리 AP 수. 일괄 조회는 2대 이상 필요 |
| `bulk_syntax`, `targeted_syntax` | 각 범위에서 검증한 기본 문법. `show ap debug association-failure` 또는 `show ap remote debug association-failure` 중 실측값. 미검증 경로는 빈 문자열 |
| `approved_target_aps` | 별도로 읽기 전용 대상 조회를 승인한 정확한 물리 AP 식별자(`site:소문자 wired MAC`) 목록, 최대 256개, 중복 없음. 대상 조회 미검증이면 빈 목록. 현재 소속·세션·열린 사건·BSSID를 명령 직전 및 결과 수용 시 재확인한다. 같은 AP명이 여러 물리 AP에 대응하면 이름 기반 조회는 보류한다. |
| `mac_syntax`, `quoted_names` | 검증된 wired-mac 표적 문법과 공백 있는 AP명 인용 문법의 지원 여부. 불리언 값 |
| `idle_recurrence`, `count_recurrence` | 같은 행의 유휴 시간 감소 또는 실패 카운터 증가를 실제 재발로 확인했을 때만 true |
| `title`, `footer_label` | 독립된 전체 표 제목과 행 수 바로 앞의 고정 문구. 정규식 대신 현장 문자열을 입력 |
| `columns` | `ap_name`, `bssid`, `client_mac`, `reason`, `ssid`에 해당하는 실제 열 제목. 선택 열은 `idle_seconds`, `failure_count`, `event_id`. 등록한 열 집합과 실제 열 집합이 일치해야 한다. |
| `reasons` | 현장에서 대조한 이유 문자열을 아래 분류 중 하나와 연결한 객체 |

후보 근거로 허용하는 실패 사유는 `AP_TIMEOUT`, `RESOURCE`, `UNKNOWN_REJECTION`이다. 공통 서비스 분류는 `AAA`, `DHCP`, `DNS`다. `STEERING`, `LOAD_BALANCE`, `LOW_RSSI`, `CLIENT_CREDENTIAL`은 독립 AP 후보를 만들지 않는다. 검증하지 않은 사유에는 후보를 발행하지 않는다.

이 어댑터는 원문에서 단일 전체 표, 대시로 경계를 표시한 열, 마지막 행 수 합계가 있는 형식만 판독한다. 장비가 다른 형식을 제공하면 해당 노드는 경로 C에서 관찰한다. 카운터·시간·단말 접속 문맥을 별도로 검증해야 하는 Client Table과 D03·D07은 이 실패표 승인으로 새로 조회할 수 없다. 기존에 별도 승인된 결과는 자체 범위에서 평가한다.

일괄 조회가 범위·비용·완전성 기준을 벗어나면 현장 데이터 폴더의 `hang-failure-demotions.json`에 강등 사유와 시각이 저장된다. 같은 승인에서는 재시작 뒤에도 일괄 조회를 재개하지 않는다. 운영자가 현장에서 재검증한 뒤 `revision`을 변경하고 MD별 옵트인을 다시 켠다. 승인 범위·필드 매핑이 바뀌거나 승인이 만료되면 이전 선택으로 조회할 수 없다.

## §0 현장 역할 판정 등록

현장 운영자는 개별 관리 IP에서 읽기 전용 계정으로 빌드·명령 모드와 `show roleinfo` 결과를 대조한 후, 실행 주체의 보호된 `config/hang-role-scope.json`을 준비한다. 설정을 바꾼 뒤 Desktop 또는 Service를 다시 시작한다. 파일의 `version`은 정수 1이고 `nodes`는 최대 64개다. 등록 주소에는 각 장비의 개별 관리 IP를 쓴다.

| 노드 필드 | 확인할 값 |
| --- | --- |
| `ip`, `fingerprint`, `account` | 관리 IP, 별도 신뢰 경로로 확인한 `SHA256:` SSH 지문, SSH 로그인 계정의 정확한 철자 |
| `approved_build`, `ssh_banner`, `prompt_mode` | 승인한 네 부분 빌드 문자열(필요 시 숫자 빌드 접미사 포함), SSH 서버가 보낸 전체 버전 식별 문자열, 인증된 CLI 프롬프트 끝의 `#` 또는 `>` |
| `roleinfo` | 현장 확인한 완결 응답 본문의 SHA-256 소문자 16진수와 `MD_CONFIRMED` 또는 `MM_EXCLUDED`를 연결한 객체. 본문에서 명령 에코와 끝 프롬프트를 제외하고 CRLF를 LF로 통일한 뒤 양 끝 공백을 제거하여 UTF-8로 해시한다. |
| `build_source` | 기본값 `ssh_banner`는 현재 SSH 서버 식별 문자열에서 빌드를 대조한다. `login_line`은 인증 후 CLI가 자발적으로 출력한 빌드 행, `roleinfo`는 최초 또는 수동 재판정의 완결 역할 응답에서 대조한다. |
| `login_build_line_sha256` | `login_line`에만 필요하다. 실제 빌드가 적힌 한 행의 양 끝 공백을 제거한 뒤 UTF-8 SHA-256 소문자 16진수로 기록한다. 로그인 인사말 전체가 8,192바이트·128행 이내이고 해당 행이 512자 이내여야 한다. |
| 선택 `switches` | `header`에 현장 대조한 전체 열 제목, `ip_column`에 관리 IP 열 번호(0부터), `self_rows`에 자기 자신 행의 SHA-256과 역할을 등록한다. 헤더와 행은 연속 공백을 한 칸으로 통일한다. 역할 명령의 권한 거부 또는 미지원, 별도 정책 `role_probe_allow_switches_fallback=true`, 자기 IP가 유일하게 일치하는 경우에만 사용한다. |

범용 SSH 식별 문자열을 쓰는 장비는 빌드가 들어 있는 인증 후 로그인 행을 우선 확인한다. `roleinfo`에만 빌드가 있으면 최초 또는 수동 재판정 세션에서 역할과 빌드를 함께 검증한다. 이후 새 SSH 연결에서는 기존 MD 판정의 빌드를 입증할 수 없어 `build_unverified`로 보류한다. 재접속 때 역할 조회를 자동 반복하지 않는 §1 조건에 따른 동작이다. 이 구성을 쓰는 장비는 운영자가 역할 다시 확인을 수행해야 해당 세션의 수집을 재개할 수 있다. 역할 조회가 거부되고 빌드를 확인하지 못한 경우에는 자기 자신 행 fallback도 보류한다.

설정의 장비별 공개 키 승인에서 OpenSSH 공개 키의 알고리즘·Base64 값과 독립적으로 확인한 SHA-256 지문을 입력한다. 등록 대상 한 대의 키만 교체한다. 폐기된 키와 현장의 기존 공유 `known_hosts` 규칙이 새 키와 충돌하면 운영자가 그 규칙을 먼저 확인한다. 역할 매핑에 새 지문을 등록한 뒤 역할 다시 확인을 실행한다. 원문 SSH 출력, 실제 계정 이름과 지문은 현장의 보호된 설정에 보관한다.

## §6 Service 소유 모드에서 Desktop 사용

현장 관리자가 Service용 HTTPS 인증서·개인 키 및 기존 웹 사용자의 역할을 먼저 구성한다. 보호된 Service 루트의 `config/hang-local-api.json`에 정수 `version` 1, 실제 Windows 사용자 계정 `windows_account`, 기존 승인된 웹 사용자 `web_user`를 기록하고 서비스를 다시 시작한다. 지정한 Windows 사용자 한 명에게 기존 웹 사용자의 권한이 위임되므로 같은 운영자를 가리키는 두 계정을 확인한다. 관리·연결 시험은 `admin` 역할이 필요하다.

Service가 루프백 TLS 포트를 열고 해당 사용자의 SID에만 권한을 제한한 연결 정보를 게시한다. Desktop은 실행 중인 SCM 서비스 계정·파일 ACL·서버 인증서를 확인한 후 요청한다. 자격 증명은 서비스에서 읽는다. Desktop에서 AP를 선택하면 Service가 관리 주소와 물리 AP를 현재 관측에 대조한다. 대상이 여러 장비에 걸쳐 보이거나 관측이 오래된 경우에는 신고 연결을 보류한다. 매핑 또는 인증서 검증이 실패하면 화면에 연결 오류를 표시한다.

### 별도로 설치한 Service로 처음 전환할 때

Desktop의 **서비스 전환 준비**는 로컬 수집을 중지하고 장비 연결을 정리한다. 독립 설치에서는 사용자별 역할 기록 `%LOCALAPPDATA%\AWQM\desktop\controller-roles.sqlite3`과 서비스 역할 기록 `%ProgramData%\AWQM\data\controller-roles.sqlite3`이 서로 다른 계정에 속한다. 기존 전환·설치 절차는 사용자 프로필, SSH 키 또는 역할 기록을 계정 간 전달하지 않는다.

현장 관리자는 보호된 서비스 설정에 같은 개별 관리 IP와 검증된 `secrets/known_hosts`를 등록하고, 서비스 계정으로 읽기 전용 자격 증명을 준비한다. 이어서 서비스 루트에 §0의 역할 매핑을 등록하고 파일럿을 켠 뒤 최초 역할 판정을 확인한다. 서비스가 실행되는 동안 Desktop 연결 시험과 역할 재확인은 이 서비스 기록을 사용한다. 나중에 단독 Desktop으로 복귀하면 Windows 사용자의 원래 판정 기록을 사용하므로 그 사이 키·역할이 바뀌었다면 해당 장비에서 다시 확인한다. [서비스 계정 준비 절차](WINDOWS_SERVICE.md) · [모드 전환 및 복구](UI_2_RECOVERY.md)
