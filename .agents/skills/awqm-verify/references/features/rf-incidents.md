# RF·원인 후보와 장애

`python -m unittest discover -s tests -p test_labelled_cause_boundaries.py -v`로 후보를 만들거나 보류하는 경계를 확인한다. 이어서 `python tests/t04_evidence.py`를 실행하고, 사전 선언한 라벨이 있는 각 합성 시나리오의 실제 판정·금지 라벨·누락을 결과 JSON에서 확인한다.

최종 결과가 pass여도 현장 장비의 장애 원인 정확도, 실제 오탐률 및 72시간 안정성은 `FIELD_UNVERIFIED`로 남긴다. [RF·장애 후보 맵](../../../../../docs/agent-harness/FEATURE_MAP.md#rf-incidents)
