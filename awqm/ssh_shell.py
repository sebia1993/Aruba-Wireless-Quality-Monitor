"""Persistent interactive Aruba CLI with bounded reads and read-only commands."""
import codecs
import re
import threading
import time
from .collector import PinnedSSH, command

PROMPT = re.compile(
    r"(?P<label>\([^\x00-\x1f\x7f]{1,64}?\)|\w[\w.-]{0,63})"
    r"[ \t]*[*^]?[ \t]*(?:\[[^\x00-\x1f\x7f\]]+\][ \t]*)?"
    r"(?:\(config(?:-[\w-]+)?\)[ \t]*)?(?P<mode>[#>])[ \t]*"
)
PAGER = re.compile(r"^[ \t]*--[ \t]*More[ \t]*--[ \t\x08\n]*\Z", re.I | re.M)
# The controller may erase its marker with backspaces/spaces or CR + clear-line.
# Keep the next row's indentation, which can carry table column boundaries.
PAGER_ERASE = re.compile(r"\A(?:[ \t\x08\r]*[\x08\r]\n?|\n)")
ANSI=re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

class ShellError(RuntimeError):
    pass

class ShellPromptTimeout(ShellError):
    """The SSH shell opened but no recognized CLI prompt appeared."""

class ShellDisconnected(ShellError):
    """An established command channel closed or lost its response boundary."""

def is_ssh_disconnect(exc):
    """An I/O failure for which opening a new SSH connection can restore the CLI."""
    return isinstance(exc, (ShellDisconnected, EOFError, OSError))


class ShellSession:
    def __init__(self, transport: PinnedSSH, clock=time.monotonic, sleep=time.sleep, max_bytes=16_000_000):
        self.transport=transport; self.clock=clock; self.sleep=sleep
        self.max_bytes=max_bytes; self.channel=None; self.prompt=None
        self.lock=threading.Lock()
        self._cancel=threading.Event()
    def _receive(self,timeout,idle_timeout,*,allow_pager=True,prompt_only=False):
        start=self.clock(); last=start; size=0; output=""; completed_pages=[]
        # Setup consumes only the prompt; banners and refusals can use a local code page.
        errors = "replace" if prompt_only else "strict"
        decoder=codecs.getincrementaldecoder("utf-8")(errors)
        while self.clock()-start<timeout and self.clock()-last<idle_timeout:
            if self._cancel.is_set():
                raise ShellError("CLI session stopped")
            if self.channel.recv_ready():
                data=self.channel.recv(65536)
                if not data:
                    raise ShellDisconnected("SSH channel closed")
                last=self.clock(); size+=len(data)
                if size>self.max_bytes:
                    raise ShellError("CLI response size limit")
                output+=decoder.decode(data)
                # Handle only the known Aruba pager marker, never send arbitrary input.
                clean=ANSI.sub("",output)
                if completed_pages:
                    clean = PAGER_ERASE.sub("", clean, count=1)
                clean = clean.replace("\r", "")
                pager = PAGER.search(clean) if allow_pager else None
                if pager and not self.channel.recv_ready():
                    if len(completed_pages) >= 1000:
                        raise ShellError("pager limit")
                    completed_pages.append(clean[:pager.start()])
                    output = ""
                    self.channel.sendall(" ")
                    continue
                body, _, line = clean.rstrip(" \t\n").rpartition("\n")
                prompt = PROMPT.fullmatch(line)
                if prompt and not self.channel.recv_ready():
                    # The prompt label can differ from the actual hostname.
                    # The Aruba state marker, context and mode can change.
                    label = prompt["label"]
                    if self.prompt in (None, label):
                        self.prompt = label
                        return ("" if prompt_only else "".join(completed_pages) + body), prompt["mode"]
            elif self.channel.closed:
                raise ShellDisconnected("SSH channel closed")
            else:
                self.sleep(.02)
        if self.prompt is None:
            raise ShellPromptTimeout("CLI prompt not recognized before deadline")
        raise ShellDisconnected("CLI response deadline exceeded")
    def open(self):
        if self.transport.client is None:
            raise ShellError("SSH connection not established")
        self._cancel.clear()
        self.channel=self.transport.client.invoke_shell(term="vt100",width=512,height=1000)
        self.prompt=None
        try:
            _, mode = self._receive(15,15,prompt_only=True)
            if mode == "#":
                # AOS 8 applies this only to the current enable-mode session.
                # An AAA rejection is fine once the prompt returns: later show
                # commands still advance the pager if the controller displays it.
                if self._cancel.is_set():
                    raise ShellError("CLI session stopped")
                self.channel.sendall("no paging\n")
                self._receive(10, 10, allow_pager=False, prompt_only=True)
        except Exception:
            self.close()
            raise
    def run(self,name,target=None,timeout=30,idle_timeout=10):
        cmd=command(name,target)
        if not self.lock.acquire(blocking=False):
            raise ShellError("another CLI command is running")
        try:
            if self._cancel.is_set():
                raise ShellError("CLI session stopped")
            if self.channel is None:
                raise ShellError("CLI session not initialized")
            self.channel.sendall(cmd+"\n")
            # The hostname reply fits on a single line. Its text can legally
            # contain the pager marker, including at a packet boundary.
            output, _ = self._receive(timeout,idle_timeout,allow_pager=(cmd != "show hostname"))
            lines=output.lstrip("\n").splitlines()
            if lines and lines[0].strip().endswith(cmd):
                # Some CLIs redraw the prompt before echoing a command.
                prefix = lines[0].strip().removesuffix(cmd).rstrip()
                echoed_prompt = PROMPT.fullmatch(prefix)
                if not prefix or (echoed_prompt and echoed_prompt["label"] == self.prompt):
                    lines = lines[1:]
            return "\n".join(lines)
        except Exception:
            self.close()
            raise
        finally:
            self.lock.release()
    def cancel(self):
        """Signal the reading thread; it owns the channel and closes its transport."""
        self._cancel.set()
    def close(self):
        # Device transports may cancel their socket before the CLI worker
        # exits. Sending a graceful channel EOF then raises even though the
        # local TCP connection is gone. Use the transport's explicit
        # whole-session close contract; never ignore an actual close error.
        close_cli = getattr(self.transport, "close_cli", None)
        if close_cli is not None:
            try:
                close_cli()
            finally:
                self.channel = None
                self.prompt = None
            return
        try:
            if self.channel is not None:
                self.channel.close()
        finally:
            self.channel=None
            try:
                self.transport.close()
            finally:
                self.prompt=None
