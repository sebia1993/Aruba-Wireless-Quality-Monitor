import json
import unittest
from copy import deepcopy
from awqm.aos8 import ParseError
from awqm.counter_epoch import CHECKS, MODEL, inspect_epoch_pair


def manifest():
    row = dict(generator_kind="ap", generator_id="private-generator", target_id="private-target",
               session_id="private-session", configuration_id="private-config", source_id="private-source",
               generation_id="private-boot", metric_id="private-counter", unit="frames", scope="tx",
               counter_width_bits=64, uac_id="private-uac-1", at=1000, value=100)
    return dict(version=1, model=MODEL, previous=row, current=dict(row, at=1060, value=200),
                checks=dict.fromkeys(CHECKS, True))


class CounterEpochTests(unittest.TestCase):
    def inspect(self, data):
        return inspect_epoch_pair(json.dumps(data))

    def test_ap_uac_only_change_and_exact_delta(self):
        data = manifest()
        data["current"]["uac_id"] = "private-uac-2"
        data["previous"]["value"] = 0
        data["current"]["value"] = 2**64-1
        result = self.inspect(data)
        self.assertEqual(result["status"], "conditional_delta")
        self.assertEqual(result["conditional_delta_decimal"], str(2**64-1))
        self.assertTrue(result["uac_changed"])
        self.assertFalse(result["physical_epoch_verified"])
        self.assertFalse(result["live_scoring_enabled"])
        self.assertIsNone(result["airtime_percent"])
        self.assertNotIn("private-", json.dumps(result))

    def test_wlc_uac_change_is_boundary(self):
        data = manifest()
        data["previous"]["generator_kind"] = data["current"]["generator_kind"] = "wlc"
        data["current"]["uac_id"] = "private-uac-2"
        result = self.inspect(data)
        self.assertEqual(result["boundary_reasons"], ["uac_id"])
        self.assertIsNone(result["conditional_delta_decimal"])

    def test_each_context_boundary_withholds(self):
        for key, value in (("generator_kind", "wlc"), ("generator_id", "other"),
                           ("target_id", "other"), ("session_id", None),
                           ("configuration_id", "other"), ("source_id", "other"),
                           ("generation_id", "other"), ("metric_id", "other"),
                           ("unit", "bytes"), ("scope", "rx"), ("counter_width_bits", 32)):
            with self.subTest(key=key):
                data = manifest()
                data["current"][key] = value
                result = self.inspect(data)
                self.assertEqual(result["status"], "new_epoch_or_withhold")
                self.assertEqual(result["boundary_reasons"], [key])
                self.assertIsNone(result["conditional_delta_decimal"])

    def test_decrease_never_wraps_even_at_known_width(self):
        data = manifest()
        for row in (data["previous"], data["current"]):
            row["counter_width_bits"] = 32
        data["previous"]["value"] = 2**32-1
        data["current"]["value"] = 0
        result = self.inspect(data)
        self.assertEqual(result["boundary_reasons"], ["counter_decrease"])
        self.assertFalse(result["wrap_corrected"])
        self.assertIsNone(result["conditional_delta_decimal"])

    def test_zero_delta_and_absent_session(self):
        data = manifest()
        for row in (data["previous"], data["current"]):
            row.update(session_id=None, uac_id=None, counter_width_bits=None)
        data["current"]["value"] = data["previous"]["value"]
        self.assertEqual(self.inspect(data)["conditional_delta_decimal"], "0")

    def test_invalid_metadata_and_checks(self):
        data = manifest()
        for key, value in (("at", 1000), ("at", 1181), ("at", True), ("value", True),
                           ("value", -1), ("value", 2**64), ("generator_id", " "),
                           ("generation_id", "private\nboot"), ("unit", []), ("scope", {}),
                           ("counter_width_bits", True), ("counter_width_bits", 0)):
            with self.subTest(key=key, value=value):
                changed = deepcopy(data)
                changed["current"][key] = value
                with self.assertRaises(ParseError):
                    self.inspect(changed)
        data["checks"]["source_identity"] = False
        with self.assertRaises(ParseError):
            self.inspect(data)
        with self.assertRaises(ParseError):
            inspect_epoch_pair('{"version":1,"version":1}')

    def test_probe_summary_and_private_error(self):
        import contextlib
        import io
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from awqm.probe import main
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private-manifest.json"
            path.write_text(json.dumps(manifest()), encoding="utf-8")
            args = ["probe", "counter-epoch", str(path), "--detail"]
            out = io.StringIO()
            with patch.object(sys, "argv", args), contextlib.redirect_stdout(out):
                main()
            result = json.loads(out.getvalue())
            self.assertEqual(result["kind"], "counter-epoch")
            self.assertEqual(result["conditional_delta_decimal"], "100")
            self.assertNotIn("private-", out.getvalue())
            path.unlink()
            err = io.StringIO()
            with patch.object(sys, "argv", args), contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as raised:
                    main()
            self.assertEqual(raised.exception.code, 2)
            self.assertNotIn("private-", err.getvalue())
