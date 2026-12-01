"""Score declared T04 labels inside the production-path unittest fixtures.

Run from a checkout with: python tests/t04_evidence.py
The JSON on stdout contains only test IDs and synthetic classification labels.
"""
import json
from pathlib import Path
import subprocess
import sys
import unittest


def labels(test, case, actual, expected, forbidden=()):
    def normalized(value):
        return (value,) if isinstance(value, str) else tuple(sorted(value))

    actual, expected = normalized(actual), normalized(expected)
    with test.subTest(t04=case, actual=actual, expected=expected,
                      forbidden=tuple(forbidden)):
        test.assertEqual(actual, expected)
        test.assertTrue(set(actual).isdisjoint(forbidden))


CAUSE = "test_cause_candidates.TestApprovedCauseCandidates."
CORRELATION = "test_client_correlation.CorrelationTests."
TEST_IDS = (
    CAUSE + "test_final03r_indirect01_qualitative_semantics_aligned_cohort_and_non_airtime_reports_e2e",
    CAUSE + "test_final02_live_neighbors_publish_rf07_and_edge_cases",
    CAUSE + "test_compound_evidence_merge_order_independence_and_reopen",
    CAUSE + "test_rf08_withholds_rising_management_counter_across_reported_d03_decrease",
    CORRELATION + "test_required_baseline_overlap_and_two_peers",
    CORRELATION + "test_peer_baselines_require_common_time_window",
    CORRELATION + "test_current_cohort_requires_common_window",
    "test_station_validation.StationTests.test_airtime_contract",
    "test_foundation.AnalysisTests.test_missing_never_recovers",
    "test_foundation.AnalysisTests.test_hysteresis",
    "test_labelled_cause_boundaries.LabelledCauseBoundaryTests.test_interference_and_counter_evidence",
)


class Evidence(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.cases = {}

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        params = subtest.params
        if "t04" not in params:
            return
        case = params["t04"]
        if case in self.cases:
            raise ValueError("duplicate T04 label " + case)
        actual, expected = params["actual"], params["expected"]
        self.cases[case] = dict(test=test.id(), actual=actual, expected=expected,
                                match=err is None and actual == expected, forbidden=params["forbidden"],
                                false_positives=sorted(set(actual) & set(params["forbidden"])))

    def report(self):
        summaries = {}
        expected_ids = set()
        for group, size in (("M", 11), ("B", 28)):
            keys = [f"{group}{index:02}" for index in range(1, size + 1)]
            expected_ids.update(keys)
            seen = [self.cases[key] for key in keys if key in self.cases]
            summaries[group] = dict(total=size, observed=len(seen),
                                    matched=sum(row["match"] for row in seen),
                                    cases_with_forbidden_labels=sum(bool(row["forbidden"]) for row in seen),
                                    cases_with_false_positives=sum(bool(row["false_positives"]) for row in seen))
        passed = (self.wasSuccessful() and not self.skipped and set(self.cases) == expected_ids
                  and summaries["M"]["matched"] == summaries["M"]["total"]
                  and summaries["B"]["matched"] / summaries["B"]["total"] >= .95
                  and all(not g["cases_with_false_positives"] for g in summaries.values()))
        return dict(result="pass" if passed else "fail", test_methods=self.testsRun,
                    failed_test_ids=[case.id() for case, _ in self.failures + self.errors],
                    groups=summaries, cases=self.cases)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    evidence = Evidence()
    unittest.defaultTestLoader.loadTestsFromNames(TEST_IDS).run(evidence)
    report = evidence.report()
    report["source_sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    changes = subprocess.check_output(["git", "status", "--porcelain", "--", "awqm", "tests"], cwd=root)
    report["analysis_and_test_sources_clean"] = not bool(changes.strip())
    print(json.dumps(report, indent=2, sort_keys=True))
    sys.exit(report["result"] != "pass")

