# 단말 Airtime과 원인 후보 검증

## RD-04 운영 입력과 판정 범위

| 방법 | 운영 입력 경로 | 결과와 승인 조건 |
| --- | --- | --- |
| A 실측 | 현재 D11의 AP-535 Tx TID 예시만으로 실제 점유율을 생성할 수 없다. 물리 counter pair v2 계산은 오프라인에서 검증한다. | 단위, Tx/Rx 방향, 전체 카운터 범위, 실제 관측 구간, counter epoch와 MU/OFDMA 비중복이 모두 필요하다. 해당 근거가 없는 운영 표시는 미측정이다. [HPE client-info](https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-debug-client-info.html) |
| B 추정 | 검증된 byte 증가량과 rate별 byte 분포, 명시적 오버헤드가 있는 오프라인 v2 경로가 있다. 운영 수집기의 최근 PHY rate는 이 입력을 충족하지 않는다. | 추정 송신 시간과 계산 모델을 구분해 표시한다. 운영 측정치와 점유 점수는 보류한다. |
| C 간접 비교 | 보호된 단말·스테이션 수집 이력 → 동일 Radio·SSID·관측 구간의 활성 단말군 → 승인된 원인 입력 → SQLite Incident → 상세 화면과 HTML·CSV | 다른 SSID의 더 큰 송신량보다 해당 단말군에서 확인된 동반 저하를 우선한다. RF01/RF02는 낮은 신뢰도의 정성 후보다. 재접속, 자료 누락, 구간 불일치, 승인 철회 시 기존 근거를 다시 평가한다. |

원본 §6.2~6.3은 다수의 일치하는 간접 근거, 활성 트래픽, Radio 혼잡 및 비교 단말 영향을 요구한다. 현재 간접 규칙에서 RF01은 정렬된 단말군 내 최대 송신량이며 비교 단말 평균의 2배 이상이어야 한다. RF02는 승인된 저속 기준을 지속해서 충족하고 송신량이 같은 단말군 평균 이상이어야 한다. 이 두 상대 기준의 수치는 원본에 명시되지 않았다. 해당 정책에 대한 운영 승인 여부를 별도로 확인한다. 실제 Airtime을 포함하는 영향 점수의 0.60/0.20/0.20 가중치는 방법 A의 필요한 입력이 충족될 때만 적용할 수 있다.

동일 Radio 식별이 없거나, 관측 시각이 잘못됐거나, 구간 비율·점유율·동반 저하값이 유효 범위를 벗어나면 후보 근거로 채택하지 않는다. D03에서 같은 관측 쌍의 경계 카운터가 감소하거나 Radio 리셋 횟수가 증가하면 관리 프레임 수가 늘었더라도 그 구간의 RF08 증가율 산출을 보류한다. AP01에는 관측된 리셋 근거를 보존하고 다음 정상 구간에서 RF08을 다시 평가한다. 합성 시험은 코호트 선정, 승인과 철회, 카운터 감소, 충돌, 복합 원인, SQLite 재조회와 보고서 출력을 다룬다. [원인 판정 회귀](../tests/test_cause_candidates.py)

## Client-info offline field inspection (introduced in v0.36)

Official CLI reference:
https://arubanetworking.hpe.com/techdocs/ArubaOS/oxygen/AOS-8%20Command%20Line%20Interface%20Guide/s/show-ap-debug-client-info.html

The published 802.11ax debug example includes repeated HTT Tx TID statistics
and a tid_tx_airtime field. It does not establish this field's time unit,
cumulative versus instantaneous meaning, reset/wrap rules, TID completeness,
or whether shared MU/OFDMA transmission intervals overlap. Do not sum it,
interpret zero as no airtime, or calculate a percentage from it. Actual
support on AP-535 / ArubaOS 8.10.0.24 remains a site validation requirement.

The offline parser accepts a unique matching client/driver target and
peer-statistics block, unique opaque TID field keys and bounded integer
values. It does not decode the packed key, infer a field meaning, verify
the expected number of TIDs, or certify that the whole command is complete.
The same-context pair check compares the reported peer/interface and key
set and counts increased/decreased/unchanged values only. This is not proof
of association continuity or counter behavior. It produces no identifiers,
raw values or measured/estimated occupancy, even with --detail.

```powershell
.\AWQM.exe --validate-cli client-info-airtime .\sample1.txt
.\AWQM.exe --validate-cli client-info-airtime .\sample1.txt --compare-file .\sample2.txt
```

Run installed-program commands from the installed application directory. The optional
`--client-mac` argument checks both files against the expected client. When a
command echo is present, it must agree with the driver and client headers.
Only use locally authorized output files. Do not upload actual debug output.
This tool never connects to devices. For a future live integration, separately
validate exact firmware/AP model, full layout and key coverage, elapsed time
and association continuity, time units, counter/reset behavior, Tx/Rx scope,
whether MU/OFDMA intervals are shared, and effects on WLC/AP CLI load. Until
that validation is available, live Airtime and RF01/RF02 occupancy attribution
remain unknown. The existing numeric contract now additionally rejects
nonboolean validation flags and counter values outside unsigned 64-bit range.


## Offline estimated transmission time (Airtime B)

The executable accepts a local JSON manifest through the existing offline
validation entry point. This is a theoretical transmission-time calculation,
not measured Airtime and not a new live collector. The operator must establish
the interval byte distribution by reliable rates, exact byte-delta coverage,
a reviewed overhead model output in microseconds, scope/nonoverlapping
transmission intervals, and counter/association continuity before setting the
checks. The tool does not verify those real-device assertions or enable
scoring. The fixed calculation model version is reported separately from
measured occupancy and indirect evidence. No single last PHY rate substitute
or guessed overhead is authorized.

Synthetic example only (not real CLI output):

```json
{
  "version": 1,
  "start": 1000,
  "end": 1060,
  "previous_epoch": "synthetic-epoch",
  "current_epoch": "synthetic-epoch",
  "scope": "tx",
  "byte_delta": 9000000,
  "groups": [{"bytes": 3000000, "rate_mbps": 24}, {"bytes": 6000000, "rate_mbps": 48}],
  "overhead_us": 1000000,
  "model": "payload-rate-plus-attested-overhead-v1",
  "checks": {
    "byte_delta_coverage": true,
    "rate_distribution": true,
    "overhead_model": true,
    "scope_and_nonoverlap": true,
    "counter_and_association_continuity": true
  }
}
```

```powershell
.\AWQM.exe --validate-cli airtime-estimate .\estimate.json
```

Expected synthetic calculation: 2 seconds payload + 1 second attested
overhead = 3 seconds of estimated transmission time in a 60-second interval
(5%, Tx scope). Measured `airtime_percent` remains null. Incomplete byte
coverage, missing attestations, epoch mismatch, duplicate rate groups,
invalid numeric inputs and estimates beyond the interval fail closed. Even
with `--detail`, raw rate groups and epoch identifiers are not output. Do
not share real manifests or use this result to confirm client causation.


## Offline normalized counter-pair check (Airtime A)

Use this only after locally establishing a single normalized cumulative time
counter's semantics, unit, scope, complete coverage, nonoverlapping
MU-MIMO/OFDMA accounting, association and counter epoch continuity, and exact
observation interval. This is not an authorization to sum opaque TID counters.
The following example is entirely synthetic:

```json
{
  "version": 1,
  "model": "attested-counter-pair-v1",
  "previous": {"at": 1000, "value": 1000, "unit": "us", "scope": "tx", "epoch": "synthetic-epoch", "metric_id": "synthetic-counter"},
  "current": {"at": 1060, "value": 30001000, "unit": "us", "scope": "tx", "epoch": "synthetic-epoch", "metric_id": "synthetic-counter"},
  "checks": {
    "time_unit_and_cumulative_semantics": true,
    "direction_and_aggregation_scope": true,
    "nonoverlap_including_mu_ofdma": true,
    "complete_counter_coverage": true,
    "counter_epoch_and_association_continuity": true,
    "observation_interval": true
  }
}
```

```powershell
.\AWQM.exe --validate-cli airtime-counter .\counter-pair.json
```

Expected: conditional counter ratio 50% for the Tx direction in 60 seconds.
The result is `conditional_counter_percent`, not a verified physical
`airtime_percent`. The operator checks are declarations, not proof of actual
field semantics; field validation and live scoring remain false. The contract
accepts us/ms/ns and explicit tx/rx/whole_interval scopes. Exact counter ID,
epoch, unit and scope must match; reset, wrap, zero-duration or overlong
interval, excessive duration delta and malformed inputs fail closed. Zero
increase is only a numeric result for that supplied counter, not evidence of
idle clients or service health. Even with --detail the manifest's raw values,
identifiers and path are not returned. Do not publish actual manifests.


## Offline physical counter Epoch comparison

The section 4 counter continuity contract is distinct from the volatile
Radio configuration epoch and the Airtime A/B numerical checks. For two
locally attested normalized counter samples 1–180 seconds apart, use:

```powershell
.\AWQM.exe --validate-cli counter-epoch .\epoch-pair.json
```

The manifest is JSON with version 1, model "physical-counter-epoch-pair-v1",
previous/current objects, and checks. Each sample must have at (integer UTC
seconds), value (unsigned integer), generator_kind ("ap" or "wlc"),
generator_id, target_id, session_id (null only for a non-session counter),
configuration_id, source_id, generation_id (observed reset/boot generation,
not a guessed identifier), metric_id, unit (frames/bytes/events/us/ms/ns),
scope (tx/rx/whole_interval), counter_width_bits (8/16/32/64 or null when
unknown), and uac_id (null when not applicable). IDs are local opaque strings.
Checks must be exactly generator_target_binding, generation_marker_semantics,
session_and_configuration_binding, source_identity, counter_unit_and_scope,
measurement_timestamps, all true only after local verification.

A conditional delta is emitted as a decimal string only when all context
fields match and the unsigned counter is nondecreasing. UAC-only change
is recorded separately and does not reset an AP-generated counter under
otherwise unchanged attested context; WLC-generated counters with a changed
UAC withhold the delta. Any source, configuration, generation, metric or
session change, or decrease, requires a new epoch or withholding. Even a
known width does not justify assuming a wrap. No raw identities are output,
even with --detail; false or missing checks and invalid data fail closed.
The output is not proof of physical continuity, field support, Airtime,
service impact or a verified cause. The live collector, scoring and storage
remain unchanged until actual source semantics and continuity are established.


## Bind Airtime A/B to the physical counter pair (version 2)

The existing two offline commands also accept version 2 manifests. The
standalone version 1 contracts are unchanged. Use the physical counter
Epoch manifest described above as the entire nested `counter_pair`.
The outer checks are the same exact A or B checks described in their
version 1 sections, not a substitute for the nested physical checks.

| Outer field | Airtime A | Airtime B |
|---|---|---|
| version | 2 | 2 |
| model | physical-counter-ratio-v2 | physical-byte-rate-plus-attested-overhead-v2 |
| counter_pair | physical pair, unit us/ms/ns | physical pair, unit bytes |
| checks | existing A checks | existing B checks |
| groups, overhead_us | not accepted | existing B rate groups and overhead |

No outer interval, direction, epoch, metric or byte_delta override is
accepted. The interval, direction and exact unsigned difference come from
the same nested pair. A change in physical context or counter decrease
rejects the calculation; an AP-generated UAC-only change is allowed only
under all other unchanged attested context and the existing Airtime checks.
For B the exact physical byte delta must match the sum of the rate groups.
For A the time delta must not exceed the observation interval.

Synthetic A: a nested us counter increases from 1000 to 30001000 between
1000 and 1060 seconds, with all context and checks matching; the conditional
ratio is 50%. Synthetic B: a nested bytes counter increases from 1000 to
9001000 over the same interval, with the example rate groups and overhead
above; the estimated transmission ratio is 5%. Both results report the
version 2 model and the physical comparison model, not raw counter IDs or
values. Field validation, physical epoch verification, physical occupancy
verification and live scoring remain false. The result is not actual
measured Airtime or authorization for live field use. No new SSH or storage
operation occurs.
