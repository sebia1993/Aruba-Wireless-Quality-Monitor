"""Persistent interactive Aruba CLI with bounded reads and read-only commands."""
import codecs
import re
import threading
import time
from .collector import PinnedSSH, command

PROMPT = re.compile(
    r"(?P<label>\([^\x00-\x1f\x7f]{1,64}?\)|\w[\w.-]{0,63})"
    r"[ \t]*[*^]?[ \t]*(?:\[[^\x00-\x1f\x7f\]]+\][ \t]*)?"
    r"(?:\(config(?:-[\w-]+)?\)[ \t]*)?[#>][ \t]*"
)
PAGER=re.compile(r"--More--[ \t\x08\n]*\Z",re.I)
ANSI=re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

class ShellError(RuntimeError):
    pass

class ShellPromptTimeout(ShellError):
    """The SSH shell opened but no recognized CLI prompt appeared."""

class ShellSession:
    def __init__(self, transport: PinnedSSH, clock=time.monotonic, sleep=time.sleep, max_bytes=16_000_000):
        self.transport=transport; self.clock=clock; self.sleep=sleep
        self.max_bytes=max_bytes; self.channel=None; self.prompt=None
        self.lock=threading.Lock()
        self._cancel=threading.Event()
    def _receive(self,timeout,idle_timeout,*,allow_pager=True):
        start=self.clock(); last=start; size=0; output=""; pages=0
        # The greeting is discarded. An SSH banner in a local code page
        # must not prevent recognition of the printable CLI prompt after it.
        errors = "replace" if self.prompt is None else "strict"
        decoder=codecs.getincrementaldecoder("utf-8")(errors)
        while self.clock()-start<timeout and self.clock()-last<idle_timeout:
            if self._cancel.is_set():
                raise ShellError("CLI session stopped")
            if self.channel.recv_ready():
                data=self.channel.recv(65536)
                if not data:
                    raise ShellError("SSH channel closed")
                last=self.clock(); size+=len(data)
                if size>self.max_bytes:
                    raise ShellError("CLI response size limit")
                output+=decoder.decode(data)
                # Handle only the known Aruba pager marker, never send arbitrary input.
                clean=ANSI.sub("",output).replace("\r","")
                pager = PAGER.search(clean)
                if allow_pager and pager and not self.channel.recv_ready():
                    pages+=1
                    if pages>1000:
                        raise ShellError("pager limit")
                    output=clean[:pager.start()].replace("\x08","")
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
                        return body
            elif self.channel.closed:
                raise ShellError("SSH channel closed")
            else:
                self.sleep(.02)
        if self.prompt is None:
            raise ShellPromptTimeout("CLI prompt not recognized before deadline")
        raise ShellError("CLI response deadline exceeded")
    def open(self):
        if self.transport.client is None:
            raise ShellError("SSH connection not established")
        self._cancel.clear()
        self.channel=self.transport.client.invoke_shell(term="vt100",width=512,height=1000)
        self.prompt=None
        try:
            self._receive(15,15)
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
            output=self._receive(timeout,idle_timeout,allow_pager=(cmd != "show hostname"))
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
