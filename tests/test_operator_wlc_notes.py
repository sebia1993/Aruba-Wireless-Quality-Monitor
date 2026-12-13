from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlsplit

from awqm.operations_queries import read_query
from awqm.user_interests import UserInterests


class WlcNoteIdentityTests(unittest.TestCase):
    def test_stable_distinct_identity_for_account_slot_endpoint_and_proof(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "interests.db"
            ids = UserInterests(path)
            args = ("operator", "WLC-1", "192.0.2.10", "trusted-synthetic-key")
            expected = ids.wlc_note_id(*args)
            self.assertRegex(expected, "^[a-f0-9]{32}$")
            self.assertEqual(UserInterests(path).wlc_note_id(*args), expected)
            for i, replacement in enumerate(("admin", "WLC-2", "192.0.2.11", "next-trusted-key")):
                other = list(args)
                other[i] = replacement
                self.assertNotEqual(ids.wlc_note_id(*other), expected)
            self.assertIsNone(ids.wlc_note_id(*args[:3], ""))
            self.assertIsNone(ids.wlc_note_id(*args[:2], "invalid", args[3]))

    def test_only_paged_scoped_wlc_rows_receive_the_note_token(self):
        overview = lambda *_: {"controllers": [
            {"id": "WLC-1", "management_ip": "192.0.2.1"}, {"id": "WLC-2"},
        ]}
        seen = []
        def tokens(slots):
            seen.append(slots)
            return {slot: "a" * 32 for slot, _ in slots}
        code, data = read_query(urlsplit("/api/observations/wlcs?controller=WLC-1"),
                                None, lambda *_: None, overview=overview, wlc_note_ids=tokens)
        self.assertEqual(code, 200)
        self.assertEqual(seen, [(("WLC-1", None),)])
        self.assertEqual(data["rows"][0]["operator_note_id"], "a" * 32)
        self.assertIsNone(data["rows"][0]["management_ip"])
        self.assertNotIn("operator_note_id", data)
