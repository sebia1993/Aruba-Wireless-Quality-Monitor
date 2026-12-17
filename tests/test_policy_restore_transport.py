import io
import json
from email.message import Message
import unittest

from awqm.policy_restore_transport import (
    MAX_POLICY_FILE_BYTES, PolicyBodyTooLarge, read_upload, upload_size,
)


def headers(size, metadata='{"mode":"merge","selected_sections":null}'):
    result = Message()
    result["Content-Length"] = str(size)
    result["Content-Type"] = "application/json"
    result["X-AWQM-Restore"] = metadata
    return result


class PolicyRestoreTransportTests(unittest.TestCase):
    def test_exact_size_and_single_untouched_unicode_body(self):
        raw = '{"구역":"한글"}'.encode()
        self.assertEqual(read_upload(headers(len(raw)), io.BytesIO(raw))["raw"].encode(), raw)
        self.assertEqual(upload_size(headers(MAX_POLICY_FILE_BYTES)), MAX_POLICY_FILE_BYTES)
        with self.assertRaises(PolicyBodyTooLarge):
            upload_size(headers(MAX_POLICY_FILE_BYTES + 1))

    def test_rejects_duplicate_headers_or_metadata_and_truncation(self):
        for key, value in (("Content-Length","3"), ("Content-Type","application/json"),
                           ("X-AWQM-Restore","{}"),("Transfer-Encoding","chunked")):
            request = headers(3)
            request[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                read_upload(request, io.BytesIO(b"xyz"))
        for metadata in ('{"mode":"merge","mode":"replace","selected_sections":null}',
                         '{"mode":"merge","selected_sections":null,"raw":"override"}',
                         '{"mode":"merge","selected_sections":[["areas"]]}',
                         json.dumps({"mode":"merge","selected_sections":["areas"]*100})):
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                read_upload(headers(3,metadata), io.BytesIO(b"xyz"))
        with self.assertRaises(ValueError):
            read_upload(headers(4), io.BytesIO(b"xyz"))

    def test_policy_document_remains_bounded_and_rejects_duplicate_keys(self):
        from awqm.portable_settings_backup import decode_device_policy_bundle, encode_device_policy_bundle
        safe = json.loads(encode_device_policy_bundle(areas=[]))
        data = "fixture"
        for _ in range(26):
            data = [data]
        safe["sections"]["wlc_metadata"] = {"nested":data}
        with self.assertRaisesRegex(ValueError, "nesting"):
            decode_device_policy_bundle(json.dumps(safe).encode())
        raw = encode_device_policy_bundle(areas=[])
        with self.assertRaises(ValueError):
            decode_device_policy_bundle(raw.replace(b'"areas":[]', b'"areas":[],"areas":[]'))
