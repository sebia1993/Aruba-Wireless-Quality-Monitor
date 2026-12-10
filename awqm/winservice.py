"""Windows SCM host for the explicitly authorized diagnostic service."""
import logging
import multiprocessing
import sys,threading,time
from uuid import uuid4
from .fs_safe import configure_utf8_output
from .package_stage import uses_unified_launcher, validated_program_version
from .service_config import default_root
from .service_runtime import run_service
from .watchdog import RecoveryBudget

SERVICE_NAME="AWQM"
DISPLAY_NAME="Aruba Wireless Quality Monitor (diagnostic)"


def unified_command(installed):
    return f'"{installed / "AWQM.exe"}" --service'


def installed_command(installed):
    if uses_unified_launcher(validated_program_version(installed)):
        return unified_command(installed)
    return f'"{installed / "AWQM_Service.exe"}"'


def registration_command(installed, command):
    """Recognize only the two supported ImagePaths. Arguments are case-sensitive."""
    if isinstance(command, str):
        suffix = " --service"
        if command.endswith(suffix) and command.removesuffix(suffix).casefold() == f'"{installed / "AWQM.exe"}"'.casefold():
            return unified_command(installed)
        legacy = str(installed / "AWQM_Service.exe")
        if command.casefold() == f'"{legacy}"'.casefold():
            return f'"{legacy}"'
        if command.casefold() == legacy.casefold():
            # Recognize old registrations during offline migration. A path with
            # spaces has to be re-quoted before it may be activated.
            return legacy if any(c.isspace() for c in legacy) else f'"{legacy}"'
    raise ValueError("unexpected AWQM service executable or arguments")

class ServiceWorkerJob:
    """Own only this service's child tree, never the SCM host or other jobs."""
    def __init__(self):
        import win32job
        # The pywin32 binding requires a Unicode name, unlike CreateJobObjectW.
        # Use a new unpredictable local-only name rather than a shared job.
        self._job = win32job.CreateJobObject(None, "Local\\AWQM-service-" + uuid4().hex)
        try:
            form = win32job.JobObjectExtendedLimitInformation
            info = win32job.QueryInformationJobObject(self._job, form)
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self._job, form, info)
        except BaseException:
            self.close()
            raise

    def attach(self, pid):
        import win32api, win32con, win32job
        if not isinstance(pid, int) or pid <= 0:
            raise ValueError("invalid AWQM service worker")
        access = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE
        handle = win32api.OpenProcess(access, False, pid)
        try:
            win32job.AssignProcessToJobObject(self._job, handle)
        finally:
            handle.Close()

    def close(self):
        handle, self._job = self._job, None
        if handle is not None:
            handle.Close()


def _collection_worker(root, admitted, stop, ready):
    # An orphaned but unassigned process cannot touch credentials/data/device.
    if not admitted.wait(15) or stop.is_set():
        return
    try:
        run_service(root, stop, ready.set)
    except Exception:
        # Multiprocessing otherwise emits the original exception traceback.
        raise RuntimeError("AWQM collection worker failed") from None


class _ReadyWorkerExit(RuntimeError):
    """Only an admitted, previously ready worker exited without a stop request."""


def run_job_worker(root, service_stop, on_ready, *, context=None,
                   job_factory=ServiceWorkerJob, stop_timeout=105):
    context = context or multiprocessing.get_context("spawn")
    budget = RecoveryBudget()
    ready_notified = False

    def ready():
        nonlocal ready_notified
        budget.mark_ready()
        if not ready_notified:
            ready_notified = True
            on_ready()

    while True:
        try:
            return _run_job_worker_once(root, service_stop, ready, context, job_factory, stop_timeout)
        except _ReadyWorkerExit:
            if service_stop.is_set():
                return
            delay = budget.next_delay()
            if delay is None:
                raise RuntimeError("AWQM collection worker recovery exhausted") from None
            logging.getLogger("awqm.service").warning("collection worker exited; retry in %d seconds", delay)
            if service_stop.wait(delay):
                return


def _run_job_worker_once(root, service_stop, on_ready, context, job_factory, stop_timeout):
    admitted, child_stop, child_ready = context.Event(), context.Event(), context.Event()
    child = context.Process(target=_collection_worker, args=(root, admitted, child_stop, child_ready),
                            name="AWQM collection worker")
    job, started, attached = job_factory(), False, False
    try:
        child.start()
        started = True
        job.attach(child.pid)
        attached = True
        if service_stop.is_set():
            child_stop.set()
        admitted.set()
        ready_sent = False
        stop_by = None
        while child.is_alive():
            if service_stop.is_set():
                if stop_by is None:
                    child_stop.set()
                    stop_by = time.monotonic() + stop_timeout
                if time.monotonic() >= stop_by:
                    raise RuntimeError("AWQM worker stop deadline exceeded")
            elif child_ready.is_set() and not ready_sent:
                ready_sent = True
                on_ready()
            child.join(0.15)
        if not service_stop.is_set() and ready_sent:
            raise _ReadyWorkerExit("AWQM owned worker exited")
        if child.exitcode != 0 or not service_stop.is_set():
            raise RuntimeError("AWQM worker stopped unexpectedly")
    finally:
        child_stop.set()
        try:
            job.close()  # Kill-on-close fences any worker descendants.
        finally:
            if started:
                if not attached and child.is_alive():
                    child.terminate()  # only the just-created process, still gated
                child.join(5)
                if child.is_alive():
                    raise RuntimeError("AWQM owned worker termination unconfirmed")
                child.close()


def service_class(*, service_runner=None):
    import win32serviceutil,win32service,servicemanager
    class AWQMService(win32serviceutil.ServiceFramework):
        _svc_name_=SERVICE_NAME
        _svc_display_name_=DISPLAY_NAME
        _svc_description_="Read-only, field-unvalidated Aruba diagnostic collection"
        def __init__(self,args):
            self.stop_event=threading.Event()
            self.status_lock=threading.Lock()
            super().__init__(args)
        def SvcStop(self):
            with self.status_lock:
                self.stop_event.set()
                self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING,waitHint=120000)
        def SvcShutdown(self):self.SvcStop()
        def SvcInterrogate(self):
            # SCM already has the last transition. The framework default sends RUNNING.
            return 0
        def SvcRun(self):
            # pywin32's default SvcRun publishes RUNNING before SvcDoRun.
            self.ReportServiceStatus(win32service.SERVICE_START_PENDING,waitHint=120000)
            self.SvcDoRun()
            # The native host reports the final STOPPED status and error code.
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        def report_ready(self):
            with self.status_lock:
                if not self.stop_event.is_set():
                    self.ReportServiceStatus(win32service.SERVICE_RUNNING)
        def SvcDoRun(self):
            # No device details, credential strings or untrusted exception text
            # are sent to the Windows Event Log.
            try:
                (service_runner or run_job_worker)(default_root(),self.stop_event,self.report_ready)
            except Exception as exc:
                servicemanager.LogErrorMsg("AWQM diagnostic service stopped: "+type(exc).__name__)
                raise RuntimeError("AWQM diagnostic service failed") from None
    return AWQMService

def main():
    configure_utf8_output(sys.stdout, sys.stderr)
    if sys.platform!="win32":raise SystemExit("Windows service only")
    if sys.argv[1:]==["--smoke-test"]:
        cls=service_class()
        print("AWQM Windows service host import passed:",cls._svc_name_,"(no service registration)")
        return
    if len(sys.argv)!=1:raise SystemExit("Windows SCM starts AWQM.exe --service. Use AWQM.exe --manager for service management.")
    import servicemanager
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(service_class())
    servicemanager.StartServiceCtrlDispatcher()
