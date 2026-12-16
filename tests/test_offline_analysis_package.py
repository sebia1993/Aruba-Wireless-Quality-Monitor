import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from awqm.offline_analysis_package import (
    PackageError, decode_package, encode_package, encode_verified_package, measure_package, read_package, write_package,
)

START = "2026-01-01T00:00:00+09:00"
END = "2026-01-02T00:00:00+09:00"


def sample():
    manifest = dict(app_version="1.0.44", created_at=END, requested_start=START,
                    requested_end=END, actual_start=START, actual_end=END,
                    cutoff=END, timezone="Asia/Seoul", policy_source="unknown",
                    group_source="unknown",
                    items={"wlc": {"unit": "observation", "status": "measured"}})
    sections = {"wlc": [{"at": START, "wlc_id": "wlc-1", "name": "서울",
                         "ip": "192.0.2.1", "mac": "00:11:22:33:44:55"}]}
    return manifest, sections


class PackageTest(unittest.TestCase):
    def test_measured_size_matches_utf8_and_masked_packet_at_exact_limit(self):
        for encrypt, masked in ((False,False),(False,True),(True,True),(True,False)):
            with self.subTest(encrypt=encrypt, masked=masked):
                password="합성 시험 암호" if encrypt else None
                with patch("awqm.offline_analysis_package._aead",side_effect=AssertionError("preview ran encryption")):
                    size=measure_package(*sample(),encrypt=encrypt,mask_addresses=masked)
                kwargs=dict(encrypt=encrypt,mask_addresses=masked)
                with patch("awqm.offline_analysis_package.MAX_PACKAGE_BYTES",size):
                    self.assertEqual(len(encode_package(*sample(),password=password,**kwargs)),size)
                with patch("awqm.offline_analysis_package.MAX_PACKAGE_BYTES",size-1):
                    with self.assertRaises(PackageError):
                        measure_package(*sample(),**kwargs)
                    with self.assertRaises(PackageError):
                        encode_package(*sample(),password=password,**kwargs)

    def test_hourly_client_peak_rejects_inconsistent_counts_and_extra_fields(self):
        manifest,_=sample()
        manifest["items"]={"hourly_client_peaks":{"unit":"clients","status":"derived_raw"}}
        row=dict(at=START,window_end="2026-01-01T01:00:00+09:00",window="whole_hour",
                 radio="radio-1",wlc_id="wlc-1",ap_id="ap-1",observed=2,valid=1,peak=0)
        original=encode_package(manifest,{"hourly_client_peaks":[row]},encrypt=False)
        self.assertEqual(decode_package(original)["sections"]["hourly_client_peaks"][0]["peak"],0)
        for fields in ({"valid":0},{"valid":3},{"peak":None},{"roster":"private"},
                       {"window_end":END},{"window":"partial_hour"}):
            with self.subTest(fields=fields), self.assertRaises(PackageError):
                encode_package(manifest,{"hourly_client_peaks":[dict(row,**fields)]},encrypt=False)

    def test_default_protection_and_wrong_password(self):
        data = encode_package(*sample(), password="합성 시험 암호")
        self.assertNotIn(b"192.0.2.1", data)
        self.assertNotIn("합성 시험 암호".encode(), data)
        with self.assertRaises(PackageError):
            decode_package(data, password="incorrect")
        opened = decode_package(data, password="합성 시험 암호")
        self.assertTrue(opened["manifest"]["masked"])
        self.assertEqual(opened["sections"]["wlc"][0]["name"], "서울")
        self.assertEqual(opened["manifest"]["items"]["wlc"]["count"], 1)
        damaged = bytearray(data)
        damaged[-1] ^= 1
        with self.assertRaises(PackageError):
            decode_package(bytes(damaged), password="합성 시험 암호")

    def test_default_requires_password(self):
        with self.assertRaises(PackageError):
            encode_package(*sample())

    def test_no_mask_requires_explicit_choice(self):
        data = encode_package(*sample(), encrypt=False, mask_addresses=False)
        self.assertEqual(decode_package(data)["sections"]["wlc"][0]["ip"], "192.0.2.1")

    def test_masks_text_and_reuses_equivalent_address(self):
        m, s = sample()
        row = s["wlc"][0]
        row.update(ip="2001:db8::1", name="router 2001:0db8:0:0:0:0:0:1",
                   wlc_id="192.0.2.5", group="00-11-22-33-44-55")
        data = encode_package(m, s, encrypt=False)
        opened = decode_package(data)["sections"]["wlc"][0]
        self.assertIn(opened["ip"], opened["name"])
        self.assertEqual(opened["mac"], opened["group"])
        self.assertNotIn(b"192.0.2.5", data)
        self.assertNotIn(b"2001:", data)

    def test_rejects_sensitive_unknown_fields_and_bad_shapes(self):
        m, s = sample()
        for field, value in [("password", "secret"), ("state", {"cli": "raw"}),
                             ("wlc_id", True), ("at", "2026-01-01")]:
            original = dict(s["wlc"][0])
            s["wlc"][0][field] = value
            with self.subTest(field=field), self.assertRaises(PackageError):
                encode_package(m, s, encrypt=False)
            s["wlc"][0] = original
        for data in (b"SQLite format 3\0", b"{}", json.dumps(m).encode()):
            with self.assertRaises(PackageError):
                decode_package(data)

    def test_integrity_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "test.awqmdata"
            write_package(path, *sample(), encrypt=False)
            original = path.read_bytes()
            with self.assertRaises(PackageError):
                write_package(path, *sample(), encrypt=False)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(read_package(path)["sections"]["wlc"][0]["name"], "서울")
            path.write_bytes(original[:-1])
            with self.assertRaises(PackageError):
                read_package(path)
            self.assertEqual(list(Path(dirname).iterdir()), [path])

    def test_verified_package_preserves_real_masking_with_two_bounded_kdfs(self):
        manifest, sections = sample()
        size = measure_package(manifest, sections)
        from awqm import offline_analysis_package as codec
        with patch.object(codec, "_aead", wraps=codec._aead) as kdf:
            packet = encode_verified_package(manifest, sections, expected_size=size, password="private fixture")
            self.assertEqual(kdf.call_count, 2)
        self.assertEqual(len(packet), size)
        reopened = decode_package(packet, password="private fixture")
        self.assertTrue(reopened["manifest"]["masked"])
        self.assertEqual(reopened["manifest"]["items"]["wlc"]["count"], 1)
        self.assertTrue(reopened["sections"]["wlc"][0]["ip"].startswith("device-ip-"))
        self.assertNotIn(sections["wlc"][0]["ip"], repr(reopened))
