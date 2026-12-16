"""Read-only controller commands and SSH connection handling."""
from collections import deque
from dataclasses import dataclass
from threading import Lock
import re
import socket

from .cli_command_keys import AP_COMMANDS, BASE_COMMANDS, PROTECTED_CLUSTER_COMMANDS, ROLE_COMMANDS, ROLE_PROBE
from .cli_command_keys import HANG_FAILURE_COMMANDS, HANG_FAILURE_PROBE
from .cli_command_keys import MM_COMMANDS, MM_QUERY

MAC=re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}",re.ASCII)
AP=re.compile(r"[A-Za-z0-9_.-]{1,128}",re.ASCII)
DENIED=re.compile(r"(?im)^\s*(?:%\s*)?(?:permission denied|access denied|not authorized|authorization failed)")
UNSUPPORTED=re.compile(r"(?im)^\s*(?:%\s*)?(?:invalid (?:input|command)|unknown command|command not found|unrecognized command|ambiguous command|incomplete command)")

def command(name, target=None):
    if (name in HANG_FAILURE_COMMANDS and type(target) is tuple and len(target) == 2
            and target[0] is HANG_FAILURE_PROBE and isinstance(target[1], str)):
        # A local, reviewed failure-table adapter is the only bearer. The wire
        # grammar is checked a second time at the transport boundary.
        wire = target[1]
        if re.fullmatch(re.escape(name) + r'(?: ap-name (?:[A-Za-z0-9][A-Za-z0-9_.-]{0,63}|"[A-Za-z0-9][ A-Za-z0-9_.-]{0,63}")| wired-mac (?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})?', wire):
            return wire
    if name in ROLE_COMMANDS and target is ROLE_PROBE:
        return name
    if name in MM_COMMANDS and target is MM_QUERY:
        return name
    if name in BASE_COMMANDS and target is None:
        return name
    if name in PROTECTED_CLUSTER_COMMANDS and target=="cluster_approved":
        return name
    if name in AP_COMMANDS and isinstance(target,str) and AP.fullmatch(target):
        return name+" ap-name "+target
    if name in ("show ap association client-mac","show ap arm neighbors bssid","show ap client trail-info") and isinstance(target,str) and MAC.fullmatch(target):
        return name+" "+target
    if (name=="show ap debug radio-stats" and type(target) is tuple and len(target)==2
            and isinstance(target[0],str) and AP.fullmatch(target[0])
            and type(target[1]) is int and target[1] in (0,1,2)):
        return name+" ap-name "+target[0]+" radio "+str(target[1])+" advanced"
    if name=="show ap debug client-stats" and isinstance(target,str) and MAC.fullmatch(target):
        return name+" client-mac "+target+" advanced"
    raise ValueError("command or target not allowed")

@dataclass(frozen=True)
class Task:
    key: str
    cmd: str
    priority: int

class TaskQueue:
    def __init__(self, limit=20):
        self.limit=limit
        self._items=deque()
        self._running=None
        self._lock=Lock()
    def submit(self, task):
        with self._lock:
            if self._running and self._running.key==task.key or any(t.key==task.key for t in self._items):
                return "duplicate"
            if len(self._items)>=self.limit:
                return "full"
            self._items.append(task)
            return "queued"
    def next(self):
        with self._lock:
            if self._running or not self._items:
                return None
            task=min(self._items,key=lambda t:t.priority)
            self._items.remove(task)
            self._running=task
            return task
    def finish(self,key):
        with self._lock:
            if not self._running or self._running.key!=key:
                raise ValueError("task not running")
            self._running=None

SSH_CONNECT_TIMEOUT = 10
SSH_TCP_DEADLINE = 4.0
SSH_BANNER_TIMEOUT = 15
SSH_AUTH_TIMEOUT = 20
SSH_CHANNEL_TIMEOUT = 15


class HostKeyUnapproved(RuntimeError):pass

class PinnedSSH:
    """Pinned SSH transport used by the interactive collection shell."""
    def __init__(self, host, known_hosts, port=22, *, connect_timeout=SSH_CONNECT_TIMEOUT):
        if isinstance(connect_timeout, bool) or not isinstance(connect_timeout, (int, float)) or not 1 <= connect_timeout <= 30:
            raise ValueError("invalid SSH connect timeout")
        self.host,self.known_hosts,self.port=host,known_hosts,port
        self.connect_timeout=connect_timeout
        self.client=None
    def _configure_trust(self, client):
        import paramiko
        try:
            client.load_host_keys(self.known_hosts)
        except (OSError,ValueError,paramiko.SSHException):
            raise HostKeyUnapproved("approved host key file unavailable or invalid") from None
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        key_name=self.host if self.port==22 else f"[{self.host}]:{self.port}"
        if client.get_host_keys().lookup(key_name) is None:
            raise HostKeyUnapproved("no approved host key")

    def _connect_client(self, client, username, password, *, sock=None):
        owned = sock is None
        if owned:
            try:
                sock = socket.create_connection((self.host,self.port),
                                                timeout=min(self.connect_timeout, SSH_TCP_DEADLINE))
            except OSError:
                from .ssh_shell import ShellDisconnected
                raise ShellDisconnected("SSH TCP connection unavailable") from None
        try:
            client.connect(self.host,port=self.port,username=username,password=password,
                           timeout=self.connect_timeout,auth_timeout=SSH_AUTH_TIMEOUT,
                           banner_timeout=SSH_BANNER_TIMEOUT,channel_timeout=SSH_CHANNEL_TIMEOUT,
                           look_for_keys=False,allow_agent=False,sock=sock)
        except BaseException:
            if owned:
                sock.close()
            raise

    def connect(self, username,password):
        import paramiko
        self.close()
        client=paramiko.SSHClient()
        try:
            self._configure_trust(client)
            self._connect_client(client,username,password)
            transport=client.get_transport()
            if transport is None or not transport.is_authenticated():
                raise paramiko.AuthenticationException("SSH authentication incomplete")
            transport.set_keepalive(30)
        except Exception as exc:
            client.close()
            from .ssh_shell import SSHAlgorithmIncompatible, is_ssh_algorithm_incompatible
            if is_ssh_algorithm_incompatible(exc) and not isinstance(exc, SSHAlgorithmIncompatible):
                raise SSHAlgorithmIncompatible("장비의 SSH 알고리즘(KEX/호스트키/암호화)이 보안 정책과 호환되지 않습니다.") from None
            raise
        self.client=client
    def close(self):
        if self.client is not None:
            self.client.close()
            self.client=None
