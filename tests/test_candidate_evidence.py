import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from tools.candidate_evidence import write_evidence
from tools.windows_runtime import EXPECTED


class CandidateEvidenceTests(unittest.TestCase):
    def test_receipt_binds_installer_freeze_native_runtime_and_sbom(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installer, freeze, native = (root / name for name in ("AWQM.exe", "freeze.txt", "native.json"))
            installer.write_bytes(b"fixture installer bytes")
            freeze.write_text("sample==1.2.3\n", encoding="utf-8-sig")
            native.write_text(json.dumps(EXPECTED), encoding="utf-8")
            output = root / "receipt"
            write_evidence(installer, freeze, native, output)
            receipt = json.loads((output / "candidate.json").read_text())
            sbom = output / "build-sbom.cdx.json"
            for name, path in (("installer", installer), ("build_dependencies", freeze),
                               ("native_runtime", native), ("build_sbom", sbom)):
                self.assertEqual(receipt[name + "_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            bom = json.loads(sbom.read_text())
            self.assertEqual(bom["metadata"]["component"]["hashes"][0]["content"], receipt["installer_sha256"])
            self.assertEqual(bom["components"][0]["purl"], "pkg:pypi/sample@1.2.3")
            report = (output / "REMAINING_DEVELOPMENT_REPORT_KO.md").read_text(encoding="utf-8")
            self.assertIn(receipt["source_sha"], report)
            self.assertIn(receipt["installer_sha256"], report)
            freeze.write_text("sample>=1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                write_evidence(installer, freeze, native, root / "invalid")
            self.assertFalse((root / "invalid").exists())
