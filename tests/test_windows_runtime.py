import hashlib
import io
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from tools import windows_runtime as runtime


class WindowsRuntimeTests(unittest.TestCase):
    def test_packaged_web_assets_match_the_dashboard_sources(self):
        root = Path(__file__).resolve().parents[1]
        assets = {
            item.relative_to(root).as_posix()
            for base in (root / "awqm/static", root / "awqm/assets/tray")
            for item in base.rglob("*")
            if item.is_file()
        }
        asset = root / "awqm/assets/app.ico"
        self.assertTrue(asset.is_file())
        assets.add(asset.relative_to(root).as_posix())
        runtime.verify_live_inventory({"awqm.desktop_web", "awqm.diagnostic_runtime"}, assets)

    def test_frozen_inventory_rejects_fixtures_and_seed_data(self):
        assets = (
            {"awqm/static/" + name for name in runtime.WEB_ASSETS}
            | {"awqm/assets/tray/" + name for name in runtime.TRAY_ASSETS}
            | {"awqm/assets/app.ico"}
        )
        modules = {"awqm.desktop_web", "awqm.diagnostic_runtime", "awqm.engine", "awqm.live_clients", "awqm.tray_status",
                   "awqm.tray_icon", "awqm.desktop_endpoint", "awqm.service_config", "awqm.service_ap_scope"}
        runtime.verify_live_inventory(modules, assets)
        for missing in ("awqm.desktop_web", "awqm.diagnostic_runtime"):
            with self.subTest(module=missing), self.assertRaisesRegex(ValueError, "module inventory"):
                runtime.verify_live_inventory(modules - {missing}, assets)
        for unexpected in ("awqm.client_history", "awqm.parser", "awqm.fixture_session",
                           "awqm.winservice", "awqm.manager", "awqm.windows_update",
                           "awqm.service_runtime", "awqm.package_stage", "awqm.diagnostic_web",
                           "awqm.windows_service_reset_dialog", "awqm.service_storage_binding",
                           "awqm.service_reset_seal", "awqm.auth", "awqm.web_config", "awqm.notifications",
                           "awqm.data_rollback", "awqm.program_switch", "awqm.update_snapshot",
                           "awqm.hang_local_api", "awqm.hang_local_client",
                           "tools.fixtures.demo", "tools.tray_validation", "tests.test_demo"):
            with self.subTest(module=unexpected), self.assertRaisesRegex(ValueError, "module inventory"):
                runtime.verify_live_inventory(modules | {unexpected}, assets)
        for unexpected in ("awqm/static/index.html", "awqm/static/fixtures/seed.json",
                           "awqm/assets/tray/extra.ico", "awqm/assets/tray/green.ico",
                           "awqm/assets/tray/seed.sqlite3",
                           "awqm/fixtures/devices.csv", "seed/data.sqlite3", "old.db-wal"):
            with self.subTest(asset=unexpected), self.assertRaises(ValueError):
                runtime.verify_live_inventory(modules, assets | {unexpected})
        with self.assertRaisesRegex(ValueError, "resources"):
            runtime.verify_live_inventory(modules, assets - {"awqm/static/devices.html"})
        with self.assertRaisesRegex(ValueError, "resources"):
            runtime.verify_live_inventory(modules, assets - {"awqm/assets/app.ico"})
        for icon in sorted(runtime.TRAY_ASSETS):
            with self.subTest(missing_icon=icon), self.assertRaisesRegex(ValueError, "resources"):
                runtime.verify_live_inventory(modules, assets - {"awqm/assets/tray/" + icon})

    def test_release_folder_contains_only_operator_documents_and_build_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = Path(directory)
            for name in ("AWQM.exe", "VERSION.txt", "README.md", "native-runtime.json",
                         "BUILD-DEPENDENCIES.txt"):
                (payload / name).touch()
            (payload / "_internal").mkdir()
            seed = payload / "samples.json"
            seed.touch()
            with self.assertRaisesRegex(ValueError, "samples.json"):
                runtime.stage_operator_documents(payload)
            seed.unlink()
            runtime.stage_operator_documents(payload)
            docs = payload / "docs"
            self.assertFalse((docs / "WINDOWS_SERVICE.md").is_file())
            self.assertTrue((docs / "DIAGNOSTIC.md").is_file())
            self.assertTrue((payload / "OPERATIONS_GUIDE.md").is_file())
            self.assertFalse((docs / "HISTORY.md").exists())
            self.assertFalse((docs / "superpowers").exists())
            self.assertEqual({p.name for p in docs.iterdir()}, runtime.OPERATOR_DOCUMENTS)

    def test_sqlite_vendor_digest_checked_before_reading_archive(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            runtime.sqlite_dll(b"corrupt archive")

    def test_reads_exact_dll_from_verified_vendor_archive(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("sqlite3.dll", b"synthetic dll")
        data = stream.getvalue()
        with patch.object(runtime, "SQLITE_ARCHIVE_DIGEST", hashlib.sha3_256(data).hexdigest()):
            self.assertEqual(runtime.sqlite_dll(data), b"synthetic dll")

    def test_packaged_runtime_must_match_all_reviewed_versions(self):
        for key in runtime.EXPECTED:
            with self.subTest(component=key):
                report = dict(runtime.EXPECTED, **{key: "unexpected"})
                with self.assertRaisesRegex(ValueError, key):
                    runtime.verify_report(report)
        runtime.verify_report(dict(runtime.EXPECTED))
