import unittest


class PortableSettingsBackupTests(unittest.TestCase):
    def test_display_and_thresholds_round_trip_without_replacing_missing_fields(self):
        from awqm.portable_settings_backup import decode_backup, encode_backup
        settings = {"display": {"theme": "dark", "highContrast": False},
                    "referenceThresholds": {"clientWatch": 10, "clientDanger": 20,
                                            "rfWatch": 20, "rfDanger": 40}}
        self.assertEqual(decode_backup(encode_backup(settings)), settings)
        self.assertEqual(decode_backup(encode_backup({"display": {"font": "lg"}})),
                         {"display": {"font": "lg"}})

    def test_invalid_inputs_fail_closed_with_fixed_error(self):
        from awqm.portable_settings_backup import decode_backup
        samples = (
            b'{"version":1,"version":1,"settings":{}}',
            b'{"version":true,"settings":{}}',
            b'{"version":2,"settings":{}}',
            b'{"version":1,"settings":{},"session":"SYNTHETIC"}',
            b'{"version":1,"settings":{"display":{"theme":"light","theme":"dark"}}}',
            b'{"version":1,"settings":{"display":{"password":"SYNTHETIC"}}}',
            b'{"version":1,"settings":{"display":{"theme":"/local/SYNTHETIC"}}}',
            b'{"version":1,"settings":{"display":{"font":NaN}}}',
            b'{"version":1,"settings":{"display":{"highContrast":1}}}',
            b'{"version":1,"settings":{"display":{"drawerWidth":1.0}}}',
            b'{"version":1,"settings":{"referenceThresholds":{"clientWatch":50,"clientDanger":40,"rfWatch":20,"rfDanger":40}}}',
            b'{"version":1,"settings":{"referenceThresholds":{"rfWatch":20,"rfDanger":40}}}',
            b'{"version":1,"settings":{"__proto__":{}}}',
            b'\xff',
            b' ' * 65537,
            b'[' * 1000 + b']' * 1000,
        )
        for raw in samples:
            with self.subTest(sample_len=len(raw)):
                with self.assertRaisesRegex(ValueError, r"^Invalid settings backup$"):
                    decode_backup(raw)

    def test_export_does_not_accept_raw_operator_state(self):
        from awqm.portable_settings_backup import encode_backup
        for settings in ({"session": "SYNTHETIC"}, {"audit": []},
                         {"display": {"highContrast": False, "q": "SYNTHETIC"}},
                         {"display": {"drawerWidth": True}}):
            with self.assertRaisesRegex(ValueError, r"^Invalid settings backup$"):
                encode_backup(settings)

    def test_static_columns_and_layout_round_trip_with_no_dynamic_keys(self):
        import re
        from pathlib import Path
        from awqm.portable_settings_backup import decode_backup, encode_backup

        dom_source = (Path(__file__).resolve().parents[1] / "awqm/static/diagnostic-dom.js").read_text(encoding="utf-8")
        spec = dict(re.findall(r'"(obs-[a-z]+)": "([^"]+)"', dom_source))
        self.assertEqual(len(spec), 5)
        order = {}
        for key, tokens in spec.items():
            tokens = tokens.split()
            order[key] = {"version": 1, "order": [t.lstrip("+-") for t in reversed(tokens)],
                          "hidden": [t[1:] for t in tokens if t.startswith("-")]}
        settings = {"columns": order,
                    "overviewLayout": {"order": ["client", "rf", "history", "radio"],
                                       "hidden": ["history", "client"]}}
        self.assertEqual(decode_backup(encode_backup(settings)), settings)
        for table, tokens in spec.items():
            for required in (t[1:] for t in tokens.split() if t.startswith("+")):
                guarded = {"columns": {table: {**order[table], "hidden": [required]}}}
                with self.assertRaisesRegex(ValueError, r"^Invalid settings backup$"):
                    encode_backup(guarded)

    def test_layout_and_column_import_rejects_unknown_or_noncanonical_fields(self):
        import json
        from awqm.portable_settings_backup import decode_backup

        layout = {"order": ["rf", "history", "radio", "client"], "hidden": []}
        cases = (
            {"overviewLayout": {**layout, "hidden": ["summary"]}},
            {"overviewLayout": {**layout, "hidden": ["rf", "rf"]}},
            {"overviewLayout": {**layout, "order": ["radio", "rf"]}},
            {"overviewLayout": {**layout, "source": "SYNTHETIC"}},
            {"columns": {"unknown-77": {"version": 1, "order": ["ap"], "hidden": []}}},
            {"columns": {"obs-ap": {"version": 1, "order": ["ap", "SYNTHETIC"], "hidden": []}}},
            {"columns": {"obs-ap": {"version": 1, "order": ["ap"], "hidden": []}}},
        )
        for settings in cases:
            with self.assertRaisesRegex(ValueError, r"^Invalid settings backup$"):
                decode_backup(json.dumps({"version": 1, "settings": settings}).encode())

    def test_restore_modes_preview_changes_without_mutating_any_input(self):
        from copy import deepcopy
        from awqm import portable_settings_backup as backup
        current = {"display": {"theme": "dark", "font": "lg", "highContrast": False},
                   "referenceThresholds": {"clientWatch": 10, "clientDanger": 20,
                                           "rfWatch": 20, "rfDanger": 40}}
        incoming = {"display": {"theme": "light", "highContrast": True, "density": "compact"}}
        original = deepcopy(current)
        raw = backup.encode_backup(incoming)
        preview = getattr(backup, "preview_backup_restore", lambda *_: {})
        merge = preview(current, raw, "merge")
        self.assertEqual(merge.get("settings"), {**current, "display": {**current["display"], "density": "compact"}})
        self.assertEqual(merge["changes"], [{"section": "display", "field": "density", "action": "add"}])
        replace = preview(current, raw, "replace")
        self.assertEqual(replace["settings"], {**current, **incoming})
        self.assertEqual(replace["changes"], [
            {"section": "display", "field": "density", "action": "add"},
            {"section": "display", "field": "font", "action": "remove"},
            {"section": "display", "field": "highContrast", "action": "update"},
            {"section": "display", "field": "theme", "action": "update"},
        ])
        self.assertEqual(preview(replace["settings"], raw, "replace")["changes"], [])
        replace["settings"]["referenceThresholds"]["rfWatch"] = 25
        self.assertEqual(current, original)
        self.assertEqual(backup.decode_backup(raw), incoming)

    def test_preview_keeps_atomic_threshold_sets_and_rejects_raw_state_or_mode(self):
        from awqm import portable_settings_backup as backup
        preview = getattr(backup, "preview_backup_restore", lambda *_: {})
        prior = {"clientWatch": 10, "clientDanger": 20, "rfWatch": 20, "rfDanger": 40}
        new = {"clientWatch": 15, "clientDanger": 30, "rfWatch": 30, "rfDanger": 55}
        raw = backup.encode_backup({"referenceThresholds": new})
        self.assertEqual(preview({"referenceThresholds": prior}, raw, "merge").get("changes"), [])
        self.assertEqual(preview({}, raw, "merge")["settings"], {"referenceThresholds": new})
        self.assertEqual(preview({"referenceThresholds": prior}, raw, "replace")["changes"],
                         [{"section": "referenceThresholds", "field": None, "action": "update"}])
        for current, mode in (({}, "overwrite"), ({"password": "SYNTHETIC"}, "merge")):
            with self.assertRaisesRegex(ValueError, r"^Invalid settings backup$"):
                preview(current, raw, mode)

    def test_presets_are_canonical_named_filters_and_merge_without_overwriting(self):
        import json
        from awqm.portable_settings_backup import decode_backup, encode_backup, preview_backup_restore

        base = "share=1&view=observations&tab="
        before = [{"name": "업무 시간", "filter": base + "ap&band=5GHz"}]
        edited = [{"name": "업무 시간", "filter": base + "ap&band=2.4GHz"},
                  {"name": "Radio 집중", "filter": base + "radios&band=5GHz&quick=attention&sort=clients_asc"}]
        current = {"presets": before}
        payload = encode_backup({"presets": edited})
        self.assertEqual(decode_backup(payload), {"presets": edited})
        self.assertEqual(preview_backup_restore(current, payload, "merge")["settings"]["presets"], before + edited[1:])
        self.assertEqual(preview_backup_restore(current, payload, "replace")["settings"]["presets"], edited)
        for name, filter_string in (
            ("현장", base + "ap&controller=SYNTHETIC"),
            ("현장", base + "client&sort=clients_asc"),
            ("현장", base + "ap&area=1&quick=attention"),
            ("현장", base + "ap&band=5GHz&band=2.4GHz"),
            ("/tmp/SYNTHETIC", base + "ap"),
            ("API key sample", base + "ap"),
        ):
            with self.assertRaisesRegex(ValueError, r"^Invalid settings backup$"):
                decode_backup(json.dumps({"version": 1, "settings": {
                    "presets": [{"name": name, "filter": filter_string}]}}).encode())
        for values in (
            [{"name": "Radio", "filter": base+"ap"}, {"name": "radio", "filter": base+"ap"}],
            [{"name": "현장", "filter": base+"ap", "token": "SYNTHETIC"}],
            [{"name": str(i), "filter": base+"ap"} for i in range(9)],
        ):
            with self.assertRaisesRegex(ValueError, r"^Invalid settings backup$"):
                encode_backup({"presets": values})
