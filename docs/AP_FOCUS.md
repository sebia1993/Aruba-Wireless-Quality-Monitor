# 데스크톱 AP 집중 관측 승인

현장 관리자가 승인한 WLC에서 사용자가 ☆로 지정한 AP의 Client Table을 주기적으로 읽는다. 기본값은 꺼짐이다. 승인이 없으면 집중 관측 기록만 남는다. 미측정은 0 Mbps를 뜻하지 않는다. 합성 시험 결과로 실제 장비의 명령 지원 여부, 바이트 방향, 운영 부하, 개인정보 처리 또는 72시간 동작을 보증할 수 없다.

## 현장 관리자 준비

1. 현장 PC에서 로컬 수집을 중지한다. 일반 사용자에게 승인 파일 작성을 맡기지 않는다. 관리자만 승인 내용을 변경할 수 있도록 파일과 상위 폴더의 Windows 접근 권한을 관리한다. 앱은 현재 사용자로 파일을 읽는다. 파일 형식 검사는 운영체제의 권한 관리를 대신하지 않는다.
2. 기본 데스크톱 경로는 `%LOCALAPPDATA%\AWQM\desktop\config`이다. 서비스용 ProgramData 설정과 분리한다. 실제 설정, 키, 원문, 식별자, 캡처는 현장 PC에만 보관한다.
3. [Radio 현장 검증](FIELD_VALIDATION.md)과 [Client Table 검증](CLIENT_VALIDATION.md)의 항목을 현장에서 확인한다. 같은 데스크톱 폴더에 `radio-validation.json`, `client-validation.json`을 준비하고 두 파일의 `site`를 `desktop`으로 지정한다. 실제 등록 ID, 관리 IP, SSH 호스트 키, 모델, 펌웨어 및 읽기 전용 권한을 확인한다. Client Table의 `automatic`은 명시적으로 `true`여야 한다. 이 값은 기존 혼잡 기반 자동 수집도 허용하므로 해당 경로까지 검토해 승인한 경우에만 설정한다.
4. 별도 파일 `ap-focus.json`에 아래 내용을 등록한다. 이 승인은 혼잡 여부와 관계없이 사용자가 선택한 AP에 적용된다. 기존 혼잡 판정과 수동 예약 권한은 그대로 유지된다. `show ap debug client-table`과 대상 확인에 필요한 association 및 BSS 조회의 부하·권한을 함께 검토한다.
5. 앱을 다시 열고 수집을 시작한다. 현재 버전과 서비스 Radio, 물리 AP 및 활성 담당 WLC의 관측이 갖춰진 뒤 실시간 RF 화면에서 ☆를 선택한다. 다음 수집 시점에 집중 관측 상세에서 측정 여부를 확인한다. 화면 조회로 SSH 세션을 추가하지 않는다. 지정 해제, 승인 철회 또는 연결 변경 후에는 이전 세션의 수집을 신뢰하지 않는다. 필요하면 기존 집중 관측을 종료하고 현재 관측에서 다시 지정한다.

## 승인 문서

아래 값은 스키마를 보여 주는 **만료된 합성 예시**다. 주기와 한도는 현장 검토 후 명시적으로 정한다. 실제 승인 태그나 운영 설정을 저장소에 올리지 않는다.

```json
{
  "version": 1,
  "enabled": true,
  "site": "desktop",
  "contract": "aos8-ap-focus-v1",
  "poll": {
    "per_controller": 1,
    "max_targets": 2,
    "cadence": 60,
    "max_gap": 180,
    "max_duration": 3600,
    "rf_skew": 30,
    "slow_after": 10,
    "backoff": 120
  },
  "direction": null,
  "controllers": [
    {
      "controller": "FIXTURE-1",
      "client_tag": "REPLACE_WITH_LOCAL_APPROVAL_TAG",
      "approved_at": 10000,
      "valid_until": 11000,
      "reviewed_by": "fixture-reviewer",
      "checks": {
        "selected_ap_only": true,
        "read_only_permission": true,
        "poll_budget": true,
        "privacy_approval": true
      }
    }
  ]
}
```

- UTF-8 JSON, 최대 64,000바이트다. 위 필드는 모두 필수다. 중복 키, 추가 필드, 미등록·중복 WLC, 빈 대상 목록, 만료되거나 불일치하는 승인 중 하나라도 있으면 이 파일의 상세 수집을 차단한다. 파일을 제거하거나 `{"version":1,"enabled":false}`로 교체하면 승인을 철회한다.
- `controller`는 등록 ID다. `client_tag`는 해당 WLC의 유효한 Client Table 승인 레코드 전체를 사용해 계산한 SHA-256 소문자 64자리다. 현장 도구에서 `awqm.live_clients.load_client_approvals`가 반환하는 해당 컨트롤러의 `.tag`를 사용한다. 동일한 계산식은 아래와 같다. `record`는 `client-validation.json`의 해당 레코드이며 필드를 생략하거나 바꾸면 안 된다.
- `approved_at`, `valid_until`은 정수 Unix 초다. Client 승인 시작 ≤ 집중 관측 승인 시작 ≤ 현재 시각 < 집중 관측 만료 ≤ Client 만료여야 한다. Client 승인은 해당 Radio 승인 범위 안에 있어야 한다. `reviewed_by`는 공백뿐인 값과 제어 문자를 허용하지 않는 1~128자의 현장 검토자 참조다.
- `checks`는 선택 AP 범위, 읽기 전용 권한, 수집 부하 한도 및 개인정보 처리 승인을 각각 확인한 뒤에만 참으로 설정한다.
- `direction`은 모든 등록 대상에 공통이다. 바이트 누적값의 존재와 방향이 미확인인 경우 `null`을 유지한다. 이때 Mbps는 미측정이다. 전체 대상에서 TX가 AP 송신이면 `"tx_down"`, RX가 AP 송신이면 `"rx_down"`으로 설정하고 각 `checks`에 `"byte_direction": true`를 추가한다. `null`일 때는 이 키를 넣지 않는다. 매핑이 서로 다르면 한 문서에서 함께 승인하지 않는다. 카운터 누락 또는 연속 구간 부족 시 승인만으로 측정값을 생성하지 않는다.

```python
import hashlib, json

payload = {"site": "desktop", "contract": "aos8-client-table-v1", "record": record}
client_tag = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
```

## 수집 한도

`poll`의 값은 모두 양의 정수다. 대상 수 외의 단위는 초다.

| 필드 | 조건과 의미 |
|---|---|
| `per_controller`, `max_targets` | WLC별 한도 ≤ 전체 한도 ≤ 32 |
| `cadence`, `max_gap`, `max_duration` | 60 ≤ 수집 주기 ≤ 허용 측정 간격 ≤ 지정 유효시간 ≤ 7,200 |
| `rf_skew` | RF 시각 차이 허용치로 수집 주기 미만 |
| `slow_after` | 지연으로 판단할 실행 시간으로 수집 주기 미만 |
| `backoff` | 지연·오류 시 WLC별 대기 시간으로 최대 7,200 |

실제 시점은 기존 장비 수집 슬롯, CPU 보호와 명령 실행 한도에 따라 늦어질 수 있다. 동일 연결에서 성공한 버전 관측은 660초 이내, 서비스 Radio 관측은 90초 이내여야 한다. 버전 관측 이후의 Radio만 사용한다. 이 파일은 주변 AP 스캔이나 별도 단말 상세 명령을 추가 승인하지 않는다.

## 화면에서 확인할 항목

- ☆를 누르면 관측 기록을 열고, 조건이 갖춰진 AP만 다음 WLC 점검 회차부터 조회한다. 브라우저에서 세부 화면을 열거나 새로 고쳐도 추가 명령을 보내지 않는다. 설정의 단말 상세 주기는 최소 간격이다. 장비의 기본 점검 간격이 더 길면 그 간격을 따른다.
- 기본 표시 범위는 최근 5분이다. 최근 1분도 선택할 수 있다. 한 구간에 연속 표본 두 개가 모두 들어와야 차이를 계산한다. 예를 들어 표본 간격이 61초이면 최근 1분에서 송수신량을 계산할 수 없다. 연결 시간·연결 횟수·AID가 불명확하거나 연결이 바뀐 경우에도 누적값을 이어 붙이지 않는다. 단말별 가명은 현재 앱에서만 사용하며 계정 소유자를 추측하지 않는다.
- 기존 SSH 세션의 CPU가 70% 미만이고 보호 상태가 정상일 때만 진행한다. 한 회차의 30초 제한 안에서 전체 명령은 최근 300초 중 150초, 상세 명령은 최근 60초 중 10초까지 허용한다. 장비의 활성 담당 정보와 인벤토리의 물리 식별이 일치해야 한다. 모호한 경우 점검 간격과 최신 관측 상태를 먼저 확인한다.
- 별표 해제 후 상세 명령이 더 실행되지 않는지, 승인 철회와 재접속 뒤 이전 표본이 다시 보이지 않는지 확인한다. 권한 변경을 감지하면 파일을 원복해도 기존 지정이 재개되지 않는다. 관리자가 다시 승인한 후 앱에서 수집을 중지하고 다시 시작해 새 관측을 지정한다. 별표 기록과 메모는 별개로 남는다.
- 실장비 TX/RX는 현장에서 단방향 전송을 대조한 뒤에만 승인한다. 외부 AP의 실제 탐지 시각과 동일 채널의 독립 스캔 근거는 이 경로에서 수집하지 않는다. RF 후보가 없다는 결론을 내리지 않는다.
