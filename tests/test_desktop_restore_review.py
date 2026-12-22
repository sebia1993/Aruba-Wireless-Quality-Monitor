"""Actual bounded backup-point review does not modify collection or backup."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from awqm.desktop_restore_review import review_restore_point, RestoreReviewUnavailable
from awqm.maintenance import verified_backup
from awqm.storage import Store
from awqm.storage_locations import resolve_runtime_storage_locations


class DesktopRestoreReviewTest(TestCase):
    def test_newest_bad_backup_uses_verified_earlier_point_and_reports_legacy(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
            stamps=[datetime(2026,12,22,h,tzinfo=timezone.utc) for h in (7,8,9)]
            with Store(root/"data",mode="diagnostic") as store:
                folders=[verified_backup(store,root/"backup"/("manual-"+str(i)*32),include_raw=i!=0,usage=usage)
                         for i in range(3)]
            for folder,stamp in zip(folders,stamps):
                manifest=folder/"manifest.json"
                result=json.loads(manifest.read_text(encoding="utf-8"))
                result["created_at"]=stamp.isoformat()
                manifest.write_text(json.dumps(result),encoding="utf-8")
            with (folders[-1]/"core.db").open("ab") as stream:
                stream.write(b"fixture failed backup")
            snapshot=lambda:{str(p.relative_to(root)):p.read_bytes() for p in root.rglob("*") if p.is_file()}
            original=snapshot()
            selected=lambda:resolve_runtime_storage_locations(root,owner="desktop")
            result=review_restore_point(selected,int(stamps[2].timestamp())+1800,authorized=lambda:True)
            self.assertEqual(result["candidate"]["created_at"],int(stamps[1].timestamp()))
            self.assertEqual(result["difference_seconds"],5400)
            self.assertEqual((result["protected_only"],result["verification_failed"]),(1,1))
            self.assertFalse(result["activation_available"])
            self.assertNotIn(str(root),str(result))
            self.assertIsNone(review_restore_point(selected,int(stamps[0].timestamp()),
                                                   authorized=lambda:True)["candidate"])
            with self.assertRaises(RestoreReviewUnavailable):
                review_restore_point(selected,int(stamps[2].timestamp()),authorized=lambda:False)
            self.assertEqual(snapshot(),original)
