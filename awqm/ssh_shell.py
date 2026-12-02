"""Persistent interactive Aruba CLI with bounded reads and read-only commands."""
import codecs
import re
import threading
import time
from .cli_response import CliReply, ParseDiagnostics, ReceiveEvidence
from .collector import (
    AP,
    AP_COMMANDS,
    BASE_COMMANDS,
    DENIED,
    MAC,
    PROTECTED_CLUSTER_COMMANDS,
    PinnedSSH,
    UNSUPPORTED,
    command,
)

PROMPT = re.compile(
    r"(?P<label>\([^\x00-\x1f\x7f]{1,64}?\)|\w[\w.-]{0,63})"
    r"[ \t]*[*^]?[ \t]*(?:\[[^\x00-\x1f\x7f\]]+\][ \t]*)?"
    r"(?:\(config(?:-[\w-]+)?\)[ \t]*)?(?P<mode>[#>])[ \t]*"
)
PAGER_MENU = (r"\(q\)[ \t]+quit[ \t]+\(u\)[ \t]+pageup"
              r"[ \t]+\(/\)[ \t]+search[ \t]+\(n\)[ \t]+repeat")
PAGER = re.compile(
    r"^[ \t]*--[ \t]*More[ \t]*--(?:[ \t]+(?P<menu>" + PAGER_MENU + r"))?[ \t\x08\n]*\Z",
    re.I | re.M,
)
LATE_PAGER_MENU = re.compile(r"\A[ \t]*" + PAGER_MENU + r"(?=[ \t\r\n\x08]|\Z)", re.I)
# The controller may erase its marker with backspaces/spaces or CR + clear-line.
# Keep the next row's indentation, which can carry table column boundaries.
PAGER_ERASE = re.compile(r"\A(?:[ \t\x08\r]*[\x08\r]\n?|\n)")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

_EXACT_COMMANDS = BASE_COMMANDS | PROTECTED_CLUSTER_COMMANDS | frozenset(("no paging",))
_AP_ECHO = re.compile(
    r"^(" + "|".join(re.escape(c) for c in sorted(AP_COMMANDS)) + r") ap-name " + AP.pattern + r"$",
    re.ASCII,
)
_MAC_ECHO = re.compile(
    r"^(?:show ap association client-mac|show ap arm neighbors bssid|show ap client trail-info) "
    + MAC.pattern
    + r"$",
    re.ASCII,
)
_RADIO_STATS_ECHO = re.compile(
    r"^show ap debug radio-stats ap-name " + AP.pattern + r" radio [012] advanced$",
    re.ASCII,
)
_CLIENT_STATS_ECHO = re.compile(
    r"^show ap debug client-stats client-mac " + MAC.pattern + r" advanced$",
    re.ASCII,
)


def _match_allowlisted_command(stripped):
    if stripped in _EXACT_COMMANDS:
        return stripped
    if (
        _AP_ECHO.fullmatch(stripped)
        or _MAC_ECHO.fullmatch(stripped)
        or _RADIO_STATS_ECHO.fullmatch(stripped)
        or _CLIENT_STATS_ECHO.fullmatch(stripped)
    ):
        return stripped
    return None


def _parse_echo_line(line):
    """Classify a standalone line as bare command, standalone prompt, or prompt + command."""
    stripped = line.strip()
    if not stripped:
        return None, None
    bare = _match_allowlisted_command(stripped)
    if bare is not None:
        return None, bare
    prompt = PROMPT.match(stripped)
    if prompt is None:
        return None, None
    rest = stripped[prompt.end():].strip()
    if not rest:
        return prompt["label"], ""
    echoed = _match_allowlisted_command(rest)
    if echoed is not None:
        return prompt["label"], echoed
    return None, None


class ShellError(RuntimeError):
    def __init__(self, message, *, reason_code=None, diagnostics=None):
        super().__init__(message)
        self.reason_code = reason_code
        self.diagnostics = diagnostics


class ShellPromptTimeout(ShellError):
    """The SSH shell opened but no recognized CLI prompt appeared."""


class ShellDisconnected(ShellError):
    """An established command channel closed or lost its response boundary."""


def is_ssh_disconnect(exc):
    """An I/O failure for which opening a new SSH connection can restore the CLI."""
    return isinstance(exc, (ShellDisconnected, EOFError, OSError))


class ShellSession:
    def __init__(self, transport: PinnedSSH, clock=time.monotonic, sleep=time.sleep, max_bytes=16_000_000):
        self.transport = transport
        self.clock = clock
        self.sleep = sleep
        self.max_bytes = max_bytes
        self.channel = None
        self.prompt = None
        self.no_paging_status = "unknown"
        self._command_sequence = 0
        self.lock = threading.Lock()
        self._cancel = threading.Event()

    def _failure_diag(
        self,
        command_key,
        reason_code,
        *,
        received_bytes=None,
        elapsed_ms=None,
        page_transitions=0,
        prompt_status="lost",
        echo_status="absent",
    ):
        return ParseDiagnostics(
            command_key=command_key or "",
            reason_code=reason_code,
            page_transition_count=page_transitions,
            prompt_status=prompt_status,
            echo_status=echo_status,
            no_paging_status=self.no_paging_status,
            received_bytes=received_bytes,
            elapsed_ms=elapsed_ms,
            source_kind="ssh",
            field_validated=False,
        )

    def _receive(self, timeout, idle_timeout, *, allow_pager=True, prompt_only=False, command_key=""):
        start = self.clock()
        last = start
        size = 0
        output = ""
        completed_pages = []
        pager = None
        expect_menu_suffix = False
        # Setup consumes only the prompt; banners and refusals can use a local code page.
        errors = "replace" if prompt_only else "strict"
        decoder = codecs.getincrementaldecoder("utf-8")(errors)
        while self.clock() - start < timeout and self.clock() - last < idle_timeout:
            if self._cancel.is_set():
                elapsed = int(round(max(0.0, (self.clock() - start) * 1000)))
                diag = self._failure_diag(
                    command_key,
                    "CLI_BOUNDARY_UNCONFIRMED",
                    received_bytes=size,
                    elapsed_ms=elapsed,
                    page_transitions=len(completed_pages),
                    prompt_status="absent" if self.prompt is None else "lost",
                )
                raise ShellError("CLI session stopped", reason_code="CLI_BOUNDARY_UNCONFIRMED", diagnostics=diag)
            if self.channel.recv_ready():
                data = self.channel.recv(65536)
                if not data:
                    elapsed = int(round(max(0.0, (self.clock() - start) * 1000)))
                    diag = self._failure_diag(
                        command_key,
                        "CLI_BOUNDARY_UNCONFIRMED",
                        received_bytes=size,
                        elapsed_ms=elapsed,
                        page_transitions=len(completed_pages),
                        prompt_status="absent" if self.prompt is None else "lost",
                    )
                    raise ShellDisconnected(
                        "SSH channel closed", reason_code="CLI_BOUNDARY_UNCONFIRMED", diagnostics=diag
                    )
                last = self.clock()
                size += len(data)
                if size > self.max_bytes:
                    elapsed = int(round(max(0.0, (self.clock() - start) * 1000)))
                    diag = self._failure_diag(
                        command_key,
                        "RESPONSE_INVALID",
                        received_bytes=size,
                        elapsed_ms=elapsed,
                        page_transitions=len(completed_pages),
                        prompt_status="absent" if self.prompt is None else "lost",
                    )
                    raise ShellError("CLI response size limit", reason_code="RESPONSE_INVALID", diagnostics=diag)
                output += decoder.decode(data)
                # Handle only the known Aruba pager marker, never send arbitrary input.
                clean = ANSI.sub("", output)
                if completed_pages:
                    if expect_menu_suffix:
                        # The help text can arrive after we advanced a short
                        # marker. Match only the full menu before any erasure.
                        clean = LATE_PAGER_MENU.sub("", clean, count=1)
                    clean = PAGER_ERASE.sub("", clean, count=1)
                clean = clean.replace("\r", "")
                pager = PAGER.search(clean) if allow_pager else None
                body, _, line = clean.rstrip(" \t\n").rpartition("\n")
                prompt = PROMPT.fullmatch(line)
                if prompt and not self.channel.recv_ready():
                    # Flush any remaining buffered bytes in the incremental UTF-8 decoder.
                    decoder.decode(b"", final=True)
                    # The prompt label can differ from the actual hostname.
                    # The Aruba state marker, context and mode can change.
                    label = prompt["label"]
                    if self.prompt in (None, label):
                        self.prompt = label
                        elapsed = int(round(max(0.0, (self.clock() - start) * 1000)))
                        offsets = []
                        pos = 0
                        for page in completed_pages:
                            pos += len(page)
                            offsets.append(pos)
                        combined = "".join(completed_pages) + body
                        return combined, prompt["mode"], tuple(offsets), size, elapsed
            elif self.channel.closed:
                elapsed = int(round(max(0.0, (self.clock() - start) * 1000)))
                diag = self._failure_diag(
                    command_key,
                    "CLI_BOUNDARY_UNCONFIRMED",
                    received_bytes=size,
                    elapsed_ms=elapsed,
                    page_transitions=len(completed_pages),
                    prompt_status="absent" if self.prompt is None else "lost",
                )
                raise ShellDisconnected(
                    "SSH channel closed", reason_code="CLI_BOUNDARY_UNCONFIRMED", diagnostics=diag
                )
            elif pager and (pager["menu"] or self.clock() - last >= .02):
                # Give a short marker one idle poll to disambiguate a split
                # first data cell. Later menu bytes remain tied to this page.
                if len(completed_pages) >= 1000:
                    elapsed = int(round(max(0.0, (self.clock() - start) * 1000)))
                    diag = self._failure_diag(
                        command_key,
                        "PAGING_INCOMPLETE",
                        received_bytes=size,
                        elapsed_ms=elapsed,
                        page_transitions=len(completed_pages),
                        prompt_status="lost",
                    )
                    raise ShellError("pager limit", reason_code="PAGING_INCOMPLETE", diagnostics=diag)
                completed_pages.append(clean[:pager.start()])
                expect_menu_suffix = pager["menu"] is None
                pager = None
                output = ""
                self.channel.sendall(" ")
            else:
                self.sleep(.02)
        elapsed = int(round(max(0.0, (self.clock() - start) * 1000)))
        if self.prompt is None:
            diag = self._failure_diag(
                command_key,
                "CLI_BOUNDARY_UNCONFIRMED",
                received_bytes=size,
                elapsed_ms=elapsed,
                page_transitions=len(completed_pages),
                prompt_status="absent",
            )
            raise ShellPromptTimeout(
                "CLI prompt not recognized before deadline",
                reason_code="CLI_BOUNDARY_UNCONFIRMED",
                diagnostics=diag,
            )
        diag = self._failure_diag(
            command_key,
            "CLI_BOUNDARY_UNCONFIRMED",
            received_bytes=size,
            elapsed_ms=elapsed,
            page_transitions=len(completed_pages),
            prompt_status="lost",
        )
        raise ShellDisconnected(
            "CLI response deadline exceeded",
            reason_code="CLI_BOUNDARY_UNCONFIRMED",
            diagnostics=diag,
        )

    def _classify_no_paging(self, body):
        lines = body.lstrip("\n").splitlines()
        if lines:
            prompt_label, echoed = _parse_echo_line(lines[0])
            if echoed == "no paging" and (prompt_label is None or prompt_label == self.prompt):
                lines = lines[1:]
        remaining = "\n".join(lines).strip()
        if not remaining:
            return "completed_no_error"
        if DENIED.search(remaining):
            return "denied"
        if UNSUPPORTED.search(remaining):
            return "unsupported"
        return "unknown"

    def _check_pending_before_send(self):
        return self.channel is not None and (
            hasattr(self.channel, "get_transport")
            or bool(getattr(self.channel, "detect_pending_before_send", False))
        )

    def open(self):
        if self.transport.client is None:
            raise ShellError("SSH connection not established")
        self._cancel.clear()
        self.channel = self.transport.client.invoke_shell(term="vt100", width=512, height=1000)
        self.prompt = None
        self.no_paging_status = "unknown"
        self._command_sequence = 0
        try:
            _, mode, _, _, _ = self._receive(15, 15, prompt_only=True)
            if mode == "#":
                # AOS 8 applies this only to the current enable-mode session.
                # An AAA rejection is fine once the prompt returns: later show
                # commands still advance the pager if the controller displays it.
                if self._cancel.is_set():
                    raise ShellError("CLI session stopped", reason_code="CLI_BOUNDARY_UNCONFIRMED")
                self.channel.sendall("no paging\n")
                setup_body, _, _, _, _ = self._receive(10, 10, allow_pager=False, prompt_only=True)
                self.no_paging_status = self._classify_no_paging(setup_body)
            else:
                self.no_paging_status = "not_attempted"
        except Exception:
            self.close()
            raise

    def _normalize_and_check_mixed(self, name, cmd, raw_body, raw_offsets, received_bytes, elapsed_ms):
        stripped_leading = raw_body.lstrip("\n")
        delta = len(raw_body) - len(stripped_leading)
        echo_status = "absent"
        after_echo = stripped_leading
        if stripped_leading:
            first_line, sep, rest = stripped_leading.partition("\n")
            prompt_label, echoed_cmd = _parse_echo_line(first_line)
            if echoed_cmd == cmd and (prompt_label is None or prompt_label == self.prompt):
                echo_status = "matched"
                delta += len(first_line) + len(sep)
                after_echo = rest
            elif echoed_cmd == cmd and prompt_label is not None and prompt_label != self.prompt:
                echo_status = "mismatch"
                after_echo = stripped_leading
            elif echoed_cmd and echoed_cmd != cmd:
                diag = self._failure_diag(
                    name,
                    "CLI_RESPONSE_MIXED",
                    received_bytes=received_bytes,
                    elapsed_ms=elapsed_ms,
                    page_transitions=len(raw_offsets),
                    prompt_status="matched",
                    echo_status="mismatch",
                )
                raise ShellDisconnected(
                    "foreign CLI command echo detected",
                    reason_code="CLI_RESPONSE_MIXED",
                    diagnostics=diag,
                )
            elif echoed_cmd == "" and prompt_label == self.prompt:
                diag = self._failure_diag(
                    name,
                    "CLI_RESPONSE_MIXED",
                    received_bytes=received_bytes,
                    elapsed_ms=elapsed_ms,
                    page_transitions=len(raw_offsets),
                    prompt_status="matched",
                    echo_status="mismatch",
                )
                raise ShellDisconnected(
                    "embedded CLI prompt detected",
                    reason_code="CLI_RESPONSE_MIXED",
                    diagnostics=diag,
                )
        final_text = after_echo[:-1] if after_echo.endswith("\n") else after_echo
        body_lines = final_text.split("\n") if final_text else []
        start_check = 1 if (echo_status == "mismatch" and body_lines) else 0
        for line in body_lines[start_check:]:
            if not line.strip():
                continue
            prompt_label, echoed_cmd = _parse_echo_line(line)
            if echoed_cmd == "" and prompt_label == self.prompt:
                diag = self._failure_diag(
                    name,
                    "CLI_RESPONSE_MIXED",
                    received_bytes=received_bytes,
                    elapsed_ms=elapsed_ms,
                    page_transitions=len(raw_offsets),
                    prompt_status="matched",
                    echo_status="mismatch",
                )
                raise ShellDisconnected(
                    "embedded CLI prompt detected",
                    reason_code="CLI_RESPONSE_MIXED",
                    diagnostics=diag,
                )
            if echoed_cmd and (
                echoed_cmd != cmd or (prompt_label is not None and prompt_label == self.prompt)
            ):
                diag = self._failure_diag(
                    name,
                    "CLI_RESPONSE_MIXED",
                    received_bytes=received_bytes,
                    elapsed_ms=elapsed_ms,
                    page_transitions=len(raw_offsets),
                    prompt_status="matched",
                    echo_status="mismatch",
                )
                raise ShellDisconnected(
                    "foreign CLI command echo detected",
                    reason_code="CLI_RESPONSE_MIXED",
                    diagnostics=diag,
                )
        limit = len(final_text)
        adjusted_offsets = tuple(max(0, min(limit, pos - delta)) for pos in raw_offsets)
        return final_text, adjusted_offsets, echo_status

    def run_response(self, name, target=None, timeout=30, idle_timeout=10) -> CliReply:
        cmd = command(name, target)
        if not self.lock.acquire(blocking=False):
            raise ShellError("another CLI command is running")
        try:
            if self._cancel.is_set():
                diag = self._failure_diag(
                    name,
                    "CLI_BOUNDARY_UNCONFIRMED",
                    received_bytes=0,
                    elapsed_ms=0,
                    page_transitions=0,
                    prompt_status="lost",
                )
                raise ShellError("CLI session stopped", reason_code="CLI_BOUNDARY_UNCONFIRMED", diagnostics=diag)
            if self.channel is None:
                raise ShellError("CLI session not initialized")
            if self._check_pending_before_send() and self.channel.recv_ready():
                diag = self._failure_diag(
                    name,
                    "CLI_BOUNDARY_UNCONFIRMED",
                    received_bytes=0,
                    elapsed_ms=0,
                    page_transitions=0,
                    prompt_status="lost",
                )
                raise ShellDisconnected(
                    "unexpected pending bytes before CLI command",
                    reason_code="CLI_BOUNDARY_UNCONFIRMED",
                    diagnostics=diag,
                )
            self._command_sequence += 1
            sequence = self._command_sequence
            self.channel.sendall(cmd + "\n")
            # The hostname reply fits on a single line. Its text can legally
            # contain the pager marker, including at a packet boundary.
            raw_body, _, raw_offsets, received_bytes, elapsed_ms = self._receive(
                timeout,
                idle_timeout,
                allow_pager=(cmd != "show hostname"),
                command_key=name,
            )
            final_text, adjusted_offsets, echo_status = self._normalize_and_check_mixed(
                name, cmd, raw_body, raw_offsets, received_bytes, elapsed_ms
            )
            evidence = ReceiveEvidence(
                command_key=name,
                source="ssh",
                sequence=sequence,
                received_bytes=received_bytes,
                elapsed_ms=elapsed_ms,
                pager_break_offsets=adjusted_offsets,
                prompt_status="matched",
                echo_status=echo_status,
                no_paging_status=self.no_paging_status,
            )
            return CliReply(text=final_text, evidence=evidence)
        except Exception:
            self.close()
            raise
        finally:
            self.lock.release()

    def run(self, name, target=None, timeout=30, idle_timeout=10) -> str:
        return self.run_response(name, target=target, timeout=timeout, idle_timeout=idle_timeout).text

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
                self.no_paging_status = "unknown"
                self._command_sequence = 0
            return
        try:
            if self.channel is not None:
                self.channel.close()
        finally:
            self.channel = None
            try:
                self.transport.close()
            finally:
                self.prompt = None
                self.no_paging_status = "unknown"
                self._command_sequence = 0
