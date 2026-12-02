"""Persistent interactive Aruba CLI with bounded reads and read-only commands."""
import codecs
import threading
import time
from .cli_display import MAX_NORMALIZED_CHARS, TerminalOutputLimit, end_column
from .cli_response import CliReply, ParseDiagnostics, ReceiveEvidence
from .cli_sanitize import (
    ANSI, CAPTURE_METRIC_NAMES, PAGER_ERASE, PROMPT, RawCaptureMetrics, normalize_terminal_body,
    parse_echo_line, pending_pager_prefix,
)
from .collector import DENIED, PinnedSSH, UNSUPPORTED, command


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
        chunks = []
        suffix = ""
        metrics = RawCaptureMetrics()
        completed_pages = []
        completed_chars = 0
        page_column = 0
        max_chars = min(self.max_bytes, MAX_NORMALIZED_CHARS)
        # Setup consumes only the prompt; banners and refusals can use a local code page.
        errors = "replace" if prompt_only else "strict"
        decoder = codecs.getincrementaldecoder("utf-8")(errors)
        def boundary_diagnostics():
            diag = self._failure_diag(
                command_key, "CLI_BOUNDARY_UNCONFIRMED", received_bytes=size,
                elapsed_ms=int(round(max(0.0, (self.clock() - start) * 1000))),
                page_transitions=len(completed_pages), prompt_status="absent" if self.prompt is None else "lost",
            )
            if size and command_key and not prompt_only:
                raw = "".join(chunks)
                metrics.add_page(raw, byte_count=size - metrics.raw_bytes)
                partial = PAGER_ERASE.sub("", raw, count=1) if completed_pages else raw
                try:
                    clean = normalize_terminal_body(partial, initial_column=page_column,
                                                    max_chars=max_chars - completed_chars)
                    shape = dict(zip(CAPTURE_METRIC_NAMES, metrics.finish("".join(completed_pages) + clean)))
                except TerminalOutputLimit:
                    shape = dict(zip(CAPTURE_METRIC_NAMES, metrics.finish("")))
                    shape.update(clean_line_count=None, clean_max_line_length=None)
                diag.structure = dict(shape, prompt_truncation_suspected=True)
            return diag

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
                    raise ShellDisconnected(
                        "SSH channel closed", reason_code="CLI_BOUNDARY_UNCONFIRMED",
                        diagnostics=boundary_diagnostics(),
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
                chunk = decoder.decode(data)
                chunks.append(chunk)
                # Keep preceding bytes when an escape sequence spans packets.
                suffix = (suffix + chunk[-512:])[-512:]
                if self.channel.recv_ready():
                    continue
                # A table can span many SSH packets. Only assemble a page when
                # there is a possible terminal boundary in the current packet.
                tail = ANSI.sub("", suffix).rstrip(" \t\r\n\b")
                if tail and tail[-1] not in "#>-":
                    continue
                raw_page = "".join(chunks)
                page = raw_page
                if completed_pages:
                    page = PAGER_ERASE.sub("", page, count=1)
                try:
                    clean = normalize_terminal_body(page, initial_column=page_column,
                                                    max_chars=max_chars - completed_chars)
                except TerminalOutputLimit:
                    diag = self._failure_diag(command_key, "RESPONSE_INVALID", received_bytes=size,
                                              page_transitions=len(completed_pages))
                    raise ShellError("CLI display size limit", reason_code="RESPONSE_INVALID", diagnostics=diag) from None
                prefix = pending_pager_prefix(page, clean) if allow_pager else None
                if prefix is not None:
                    if self.channel.recv_ready():
                        continue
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
                    metrics.add_page(raw_page, byte_count=size - metrics.raw_bytes)
                    completed_pages.append(prefix)
                    completed_chars += len(prefix)
                    page_column = end_column(prefix, page_column)
                    chunks.clear()
                    suffix = ""
                    self.channel.sendall(" ")
                    continue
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
                        metrics.add_page(raw_page, byte_count=size - metrics.raw_bytes)
                        return combined, prompt["mode"], tuple(offsets), size, elapsed, metrics
            elif self.channel.closed:
                raise ShellDisconnected(
                    "SSH channel closed", reason_code="CLI_BOUNDARY_UNCONFIRMED", diagnostics=boundary_diagnostics(),
                )
            else:
                self.sleep(.02)
        if self.prompt is None:
            raise ShellPromptTimeout(
                "CLI prompt not recognized before deadline",
                reason_code="CLI_BOUNDARY_UNCONFIRMED", diagnostics=boundary_diagnostics(),
            )
        raise ShellDisconnected(
            "CLI response deadline exceeded",
            reason_code="CLI_BOUNDARY_UNCONFIRMED", diagnostics=boundary_diagnostics(),
        )

    def _classify_no_paging(self, body):
        lines = body.lstrip("\n").splitlines()
        if lines:
            prompt_label, echoed = parse_echo_line(lines[0])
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

    def _drain_pending(self, command_key):
        """Discard complete pre-command console records; never attribute them to the next command."""
        if not self._check_pending_before_send() or not self.channel.recv_ready():
            return False

        def reject():
            diag = self._failure_diag(command_key, "CLI_BOUNDARY_UNCONFIRMED", received_bytes=0)
            raise ShellDisconnected("CLI idle boundary unconfirmed", reason_code=diag.reason_code, diagnostics=diag)

        # Run only when input is already pending. A quiet window catches split
        # console records without delaying the normal command/response cycle.
        deadline = self.clock() + .25
        last_data = self.clock()
        limit = min(self.max_bytes, 65536)
        discarded = bytearray()
        while self.clock() < deadline:
            if self._cancel.is_set() or self.channel.closed:
                reject()
            if self.channel.recv_ready():
                data = self.channel.recv(min(4096, limit - len(discarded) + 1))
                if not data or len(discarded) + len(data) > limit:
                    reject()
                discarded.extend(data)
                last_data = self.clock()
            elif self.clock() - last_data >= .04:
                break
            else:
                self.sleep(.01)
        else:
            reject()

        visible = ANSI.sub("", discarded.decode("utf-8", errors="replace"))
        if not visible.strip():
            return False
        last = visible.rstrip().splitlines()[-1]
        prompt = PROMPT.fullmatch(last)
        if prompt and prompt["label"] == self.prompt:
            return False
        if not prompt and visible.rstrip(" \t").endswith(("\r", "\n")):
            # A complete asynchronous log line can arrive without prompt
            # repaint. Require a matching new echo before trusting this reply.
            return True
        reject()

    def open(self):
        if self.transport.client is None:
            raise ShellError("SSH connection not established")
        self._cancel.clear()
        self.channel = self.transport.client.invoke_shell(term="vt100", width=512, height=1000)
        self.prompt = None
        self.no_paging_status = "unknown"
        self._command_sequence = 0
        try:
            _, mode, _, _, _, _ = self._receive(15, 15, prompt_only=True)
            if mode == "#":
                # AOS 8 applies this only to the current enable-mode session.
                # An AAA rejection is fine once the prompt returns: later show
                # commands still advance the pager if the controller displays it.
                if self._cancel.is_set():
                    raise ShellError("CLI session stopped", reason_code="CLI_BOUNDARY_UNCONFIRMED")
                require_echo = self._drain_pending("no paging")
                self.channel.sendall("no paging\n")
                setup_body, _, _, _, _, _ = self._receive(10, 10, allow_pager=False, prompt_only=True)
                if require_echo and parse_echo_line(setup_body.lstrip("\n").partition("\n")[0])[1] != "no paging":
                    raise ShellDisconnected("CLI setup echo missing after drain", reason_code="CLI_BOUNDARY_UNCONFIRMED")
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
            prompt_label, echoed_cmd = parse_echo_line(first_line)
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
            prompt_label, echoed_cmd = parse_echo_line(line)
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
            require_echo = self._drain_pending(name)
            self._command_sequence += 1
            sequence = self._command_sequence
            self.channel.sendall(cmd + "\n")
            # The hostname reply fits on a single line. Its text can legally
            # contain the pager marker, including at a packet boundary.
            raw_body, _, raw_offsets, received_bytes, elapsed_ms, metrics = self._receive(
                timeout,
                idle_timeout,
                allow_pager=(cmd != "show hostname"),
                command_key=name,
            )
            final_text, adjusted_offsets, echo_status = self._normalize_and_check_mixed(
                name, cmd, raw_body, raw_offsets, received_bytes, elapsed_ms
            )
            if require_echo and echo_status != "matched":
                diag = self._failure_diag(name, "CLI_BOUNDARY_UNCONFIRMED", received_bytes=received_bytes,
                                          elapsed_ms=elapsed_ms, page_transitions=len(raw_offsets),
                                          prompt_status="matched", echo_status=echo_status)
                raise ShellDisconnected("CLI echo missing after drain", reason_code=diag.reason_code, diagnostics=diag)
            evidence = ReceiveEvidence(
                command_key=name,
                source="ssh",
                sequence=sequence,
                received_bytes=received_bytes,
                elapsed_ms=elapsed_ms,
                pager_break_offsets=adjusted_offsets,
                sanitize_metrics=metrics.finish(final_text),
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
