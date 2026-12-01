# Client-info Airtime field inspection (v0.36)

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
AWQM.exe --validate-cli client-info-airtime .\sample1.txt
AWQM.exe --validate-cli client-info-airtime .\sample1.txt --compare-file .\sample2.txt
```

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
AWQM.exe --validate-cli airtime-estimate .\estimate.json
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
AWQM.exe --validate-cli airtime-counter .\counter-pair.json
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
AWQM.exe --validate-cli counter-epoch .\epoch-pair.json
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
