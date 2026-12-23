from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from awqm.maintenance import verified_backup,verify
from awqm.service_storage_topology import service_backup_binding
from awqm.storage import Store
from awqm.storage_locations import LocationSelectionStore,desktop_backup_binding


class ServicePointOwnerScope(unittest.TestCase):
    def test_real_verified_point_has_exact_exclusive_service_owner(self):
        import json
        from unittest.mock import patch
        with TemporaryDirectory() as td:
            root=Path(td)
            state=root/"AWQM"
            with Store(state/"data",recover=False) as store:
                # Backup provenance unit test uses a synthetic service SID;
                # the installed service manager separately attests its token.
                with patch("awqm.service_storage_binding.runtime_service_storage_binding",
                           side_effect=lambda root,identity:("service","S-1-5-21-1234",identity)):
                    binding=LocationSelectionStore(state,owner="service")._binding()
                marker=service_backup_binding(binding)
                desktop=desktop_backup_binding(state)
                with self.assertRaises(ValueError):
                    verified_backup(store,root/"unauthorized",service_binding=marker)
                with self.assertRaises(ValueError):
                    verified_backup(store,root/"mixed",authorized=lambda:True,
                                    desktop_binding=desktop,service_binding=marker)
                out=verified_backup(store,root/"service-backup",include_raw=True,
                                    authorized=lambda:True,service_binding=marker)
                current=verify(out)
                self.assertEqual(current["service_binding"],marker)
                self.assertNotIn("desktop_binding",current)
                current["desktop_binding"]=desktop
                (out/"manifest.json").write_text(json.dumps(current),encoding="utf-8")
                with self.assertRaises(ValueError):
                    verify(out)

    def test_modern_service_point_is_owner_bound_and_concurrent_commit_refused(self):
        from awqm.hourly_rf_store import HourlyRFStore
        from awqm.storage import day_start
        from contextlib import closing
        from datetime import datetime,timezone
        import sqlite3
        from unittest.mock import patch
        from types import SimpleNamespace
        with TemporaryDirectory() as td:
            root=Path(td);data=root/"data";backup=root/"backup";backup.mkdir()
            marker=service_backup_binding(("service","fixture",((1,2),)))
            usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
            moment=day_start("20261113")+60
            modern=HourlyRFStore(data)
            def ingest(at):
                modern.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
                    radio_id="fixture-radio",band="5GHz",observed_at=at,ap_name="fixture",owner_wlc_id="WLC-1",
                    utilization=30,interference=2,noise=-95,clients=3)])
            try:
                ingest(moment)
                with Store(data,mode="diagnostic") as core:
                    out=verified_backup(core,backup/"first",include_raw=True,authorized=lambda:True,
                        service_binding=marker,usage=usage)
                    manifest=verify(out)
                    self.assertEqual(manifest["format"],2)
                    self.assertTrue(manifest["include_modern_rf"])
                    self.assertEqual(manifest["service_binding"],marker)
                    with closing(sqlite3.connect(out/"hourly-rf-v2.db")) as db:
                        self.assertEqual(db.execute("SELECT max(last_valid_at) FROM rf_hourly_v2").fetchone(),(moment,))
                    real=core.backup
                    def mutating_backup(*a,**kw):
                        result=real(*a,**kw);ingest(moment+60);return result
                    with patch.object(core,"backup",side_effect=mutating_backup),self.assertRaises(ValueError):
                        verified_backup(core,backup/"must-not-publish",include_raw=True,authorized=lambda:True,
                            service_binding=marker,usage=usage)
                    self.assertFalse((backup/"must-not-publish").exists())
                    self.assertEqual(verify(out),manifest)
            finally:modern.close()
