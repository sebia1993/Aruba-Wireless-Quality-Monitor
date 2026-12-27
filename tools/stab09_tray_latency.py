"""STAB-09 isolated source Windows handler timing with shell adapters (no native claim)."""
import json,sys,time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event,Thread
from types import SimpleNamespace
from unittest.mock import Mock,patch
from awqm.desktop_app import DesktopWindow,Dashboard,_TraySyncController,_ShutdownCoordinator
from awqm.device_monitor import DeviceMonitor
from awqm.device_profiles import Profiles
from awqm.device_web import DeviceWeb
from tests.test_device_monitor import Session,profile,until


def trial(kind):
    with TemporaryDirectory() as tmp:
        root=Path(tmp);session=Session(); connections=[]
        def factory(*args,**kwargs):connections.append(True);return session
        monitor=DeviceMonitor(session_factory=factory,interval=60)
        profiles=Profiles(root); devices=DeviceWeb(profiles,monitor)
        dashboard=Dashboard();dashboard.devices=devices;dashboard.local_port=12345
        dashboard.local_web_alive=lambda:True
        dashboard.resources.callback(dashboard._close_devices)
        devices.monitored.add('WLC-1')
        monitor.start(profile(),'fixture-password').result(timeout=5)
        until(lambda:bool(session.calls))
        opened=[];launch=Event();window=object.__new__(DesktopWindow)
        window.dashboard=dashboard
        def browser_open(_):opened.append(True);launch.set();return True
        window.browser=SimpleNamespace(open=browser_open,closed=Event());window.hwnd=0
        window.live=None;window._first_controller=False;window._browser_pending=False;window._shutting_down=False
        window.smoke=False;window._loop_running=True;window._local_web_failed=False;window._set_notice=Mock()
        window.controls={window.MODE:1,window.ADDRESS:2,window.COPY_ADDRESS:3}
        window.tray_icon=Mock(registered=True);window._tray_sync=_TraySyncController(window.tray_icon)
        window._sync_tray=lambda:window._evaluate_tray()
        window._shutdown=_ShutdownCoordinator(dashboard)
        locked=Event();holder=None
        if kind=='device_lock':
            def hold():
                with devices.lock:locked.set();time.sleep(5)
            holder=Thread(target=hold);holder.start();assert locked.wait(2)
        read_profiles=profiles.list
        def read_local_profiles():
            if kind=='file_read':time.sleep(5)
            return read_profiles()
        modules={'pywintypes':SimpleNamespace(error=OSError),'win32gui':SimpleNamespace(IsWindow=lambda _:False,SetWindowText=lambda *_:None,EnableWindow=lambda *_:None)}
        before=len(session.calls)
        try:
            with patch.dict(sys.modules,modules),patch.object(profiles,'list',side_effect=read_local_profiles):
                start=time.monotonic();window.open();open_elapsed=time.monotonic()-start
                assert launch.wait(5);during=len(session.calls);still_running=monitor.state('WLC-1')['running']
                start=time.monotonic();window.begin_shutdown();exit_elapsed=time.monotonic()-start
                if holder:holder.join(7)
                window._shutdown.thread.join(10);assert not window._shutdown.thread.is_alive()
            assert opened==[True] and connections==[True] and still_running and session.closed
            assert dashboard.lifecycle()=='shutdown_complete'
            return {'case':kind,'open_seconds':round(open_elapsed,3),'exit_request_seconds':round(exit_elapsed,3),
                    'commands_before':before,'commands_at_exit':during,'commands_closed':len(session.calls),
                    'sessions':len(connections),'running_at_exit':still_running,'native_shell':False,'terminal':dashboard.lifecycle()}
        finally:
            if holder:holder.join(7)
            dashboard.close()

if __name__=='__main__':
    for case in ('normal','device_lock','file_read'):print(json.dumps(trial(case)),flush=True)
