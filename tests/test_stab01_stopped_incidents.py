"""STAB-01: retained incident remains queryable without restarting collection."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from awqm.storage import Store
from awqm.quality_ledger import QualityLedger
from awqm.local_diagnostics import LocalDiagnostics
from awqm.incidents import Incidents
from test_incidents import feed


class StoppedIncidentRecovery(TestCase):
    def test_stopped_desktop_history_preserves_incident_timeline(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); data=root/'data'; s=Store(data); ledger=QualityLedger(s)
            try:
                with patch('awqm.storage.shutil.disk_usage',return_value=SimpleNamespace(total=500*2**30,free=100*2**30)):
                    for stamp in (1000,1180,1360):ident=feed(s,ledger,stamp)['incident_id']
                    for stamp in (1540,1720,1900):feed(s,ledger,stamp,20)
                expected=ledger.incidents.detail(ident)
                self.assertEqual(expected['state'],'RESOLVED')
            finally:s.close()
            for _ in range(2):
                # The stopped Desktop path uses its actual read-only store.
                diag=LocalDiagnostics(data,profiles=lambda:())
                try:
                    self.assertIsNone(diag._runtime)
                    self.assertEqual(diag.view().incidents.list(start=0,end=3000,status='closed')['total'],1)
                    self.assertEqual(diag.view().incidents.detail(ident),expected)
                finally:diag.close_writer()
                # Service retained ledger can also be reopened without a worker.
                service_store=Store(data,recover=False)
                try:self.assertEqual(Incidents(service_store,initialize=False).detail(ident),expected)
                finally:service_store.close()
