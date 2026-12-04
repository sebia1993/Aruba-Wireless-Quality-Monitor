# AWQM 순차 기능 개편 작업 인계 (HANDOFF)

## 현재 작업 지점

- **활성 도구**: Antigravity (S05 진행 중)
- **시작/갱신 시각 (KST)**: `2026-12-04T21:10:00+09:00`
- **전용 브랜치**: `feature/awqm-sequential-reform-20261204`
- **고정 기준선 SHA**: `9c67b237fe1c018734a2edd3264ef305bcc067cf`
- **직전 완료 단계**: `S04` (`APPROVED`, 제품 SHA `a6cd00ac2e31cd62fb0895fd0798f76635b55a57`, 원격 HEAD `a4782ca575082df8f9946d9301e669e811c7196d`)
- **현재 단계 / 상태**: `S05` (RE-005 Active/Standby AP 및 단말 부하 분포 (B+C)) / **`IN_PROGRESS`**
- **마지막 완료 체크포인트**: `S04-04`
- **현재 체크포인트**: `S05-01`

## 다음 정확한 작업 1개

- **`S05-02`~`S05-04`**: `awqm/cluster.py`, `awqm/worker.py`, `awqm/local_diagnostics.py`, `awqm/local_capture.py`, `awqm/engine.py`, `awqm/diagnostic_view.py`, `awqm/operations_overview.py`, `awqm/static/unified.js`에서 클러스터 그룹별 대표 WLC 연계 수집(30초 정합 유지, 예산·CPU 보호 준수), 다중 클러스터/부분 등록 분리, 진단·캡처·마지막 유효값 보존, 중복 없는 `show ap active details` 보조 집계 및 부하 분포 UI를 구현한다.

## 주의사항 및 범위 제한

- 이번 세션은 **S05 (RE-005)만** 수행한다. S06~S10 변경은 섞지 않는다.
- 기존 `cluster.py`의 30초 정합 조건, self/peer·멤버 IP·Total/행 합계 검증, 상충 판정, 원시 IP 비노출 및 preamble(VRRP passphrase) 제거 계약을 절대 완화하지 않는다.
- 보조 집계(`show ap active details`)는 검증된 Active 소유 AP만 중복 없이 집계하며, 공식 Cluster Total·Standby AP·단말 수로 추정하거나 다른 출처/시각과 합산하지 않는다.
- 테스트는 저장소 외부 격리 venv(`requirements-browser.txt`, `PYTHONNOUSERSITE=1`)에서 실행한다.
- 현장 검증 상태는 `FIELD_UNVERIFIED`를 유지한다.
