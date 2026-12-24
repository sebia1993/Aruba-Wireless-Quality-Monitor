"""STAB-04 exact Engine shutdown, synthetic sessions and no collector I/O."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from awqm.engine import Engine
from awqm.storage import Store
from awqm.worker import ControllerWorker


class EngineShutdown(TestCase):
    def test_first_middle_last_transport_close_failure_does_not_skip_other_cleanup(self):
        for failed in (0,1,3):
            with self.subTest(failed=failed), TemporaryDirectory() as tmp:
                store=Store(Path(tmp));calls=[];suspended=[];workers=[]
                def forbidden():raise AssertionError('unexpected connection')
                def close(i):
                    calls.append(i)
                    if i==failed:raise OSError('fixture shutdown')
                for i in range(4):
                    worker=ControllerWorker(f'WLC-{i+1}',forbidden)
                    worker.session=SimpleNamespace(close=lambda i=i:close(i))
                    workers.append(worker)
                engine=Engine(workers,store,hang_detector=SimpleNamespace(suspend=lambda:suspended.append(True)))
                try:
                    with self.assertRaises(OSError):engine.close()
                    self.assertTrue(engine.closed)
                    # The stop failure must not report success or skip the rest.
                    self.assertEqual(calls,[0,1,2,3])
                    self.assertEqual(suspended,[True])
                    self.assertTrue(all(not w.identity_peers and not w.retain_selected_history for w in workers))
                    engine.close()
                    self.assertEqual(calls,[0,1,2,3])
                finally:store.close()

    def test_storage_failure_remains_primary_and_service_terminal_state_is_failed(self):
        import json
        from threading import Event
        from awqm.service_runtime import service_lifetime
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            root=Path(tmp);store=Store(root/'data');calls=[];suspended=[]
            def forbidden():raise AssertionError('unexpected connection')
            workers=[ControllerWorker(f'WLC-{i+1}',forbidden) for i in range(4)]
            def close(i):
                calls.append(i)
                if i==1:raise OSError('fixture transport close')
            for i,w in enumerate(workers):w.session=SimpleNamespace(close=lambda i=i:close(i))
            engine=Engine(workers,store,selected_history=True,hang_detector=SimpleNamespace(suspend=lambda:suspended.append(True)))
            stop=Event();status=root/'status.json'
            try:
                with patch.object(engine,'_drain_selected_on_close',side_effect=RuntimeError('fixture storage drain')):
                    with self.assertRaisesRegex(RuntimeError,'fixture storage drain'):
                        with service_lifetime(stop,status,lambda:1000) as resources:
                            resources.callback(engine.close)
                self.assertTrue(stop.is_set())
                self.assertEqual(json.loads(status.read_text())['state'],'failed')
                self.assertEqual(calls,[0,1,2,3]);self.assertEqual(suspended,[True])
            finally:store.close()
