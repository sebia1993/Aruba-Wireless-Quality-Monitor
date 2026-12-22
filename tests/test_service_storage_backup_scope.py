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
        with TemporaryDirectory() as td:
            root=Path(td)
            state=root/"AWQM"
            with Store(state/"data",recover=False) as store:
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
