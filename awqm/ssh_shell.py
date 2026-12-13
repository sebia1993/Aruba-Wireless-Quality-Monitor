"""Persistent interactive Aruba CLI with bounded reads and read-only commands."""
import codecs
import re
import select
import threading
import time
from .cli_display import MAX_NORMALIZED_CHARS, TerminalOutputLimit, TerminalStructureUncertain, end_column
from .cli_response import CliReply, ParseContext, ParseDiagnostics, ReceiveEvidence, TerminalStateMachine
from .cli_sanitize import (
    ANSI, CAPTURE_METRIC_NAMES, PROMPT, RawCaptureMetrics, normalize_terminal_body,
    parse_echo_line, pending_pager_prefix,
)
from .collector import DENIED, PinnedSSH, UNSUPPORTED, command
from .cli_command_keys import HANG_FAILURE_PROBE
from .internal_diagnostics import record_suppressed_exception


SSH_ALGORITHM_INCOMPATIBLE = "ssh_algorithm_incompatible"
_INCOMPATIBLE_SSH_PATTERNS = (
    "incompatible ssh peer",
    "no acceptable kex algorithm",
    "no acceptable host key",
    "no acceptable cipher",
    "no acceptable mac",
    "no acceptable compression",
    "no matching key exchange",
    "no matching host key",
    "no matching cipher",
    "no matching mac",
    "unable to agree on",
)


class ShellError(RuntimeError):
    def __init__(self, message, *, reason_code=None, diagnostics=None):
        super().__init__(message)
        self.reason_code = reason_code
        self.diagnostics = diagnostics


class SSHAlgorithmIncompatible(ShellError):
    """SSH handshake failed because peer only offers legacy or incompatible algorithms."""

    def __init__(self, message="SSH 알고리즘 협상 실패", *, diagnostics=None):
        super().__init__(message, reason_code=SSH_ALGORITHM_INCOMPATIBLE, diagnostics=diagnostics)


class ShellPromptTimeout(ShellError):
    """The SSH shell opened but no recognized CLI prompt appeared."""


class ShellDisconnected(ShellError):
    """An established command channel closed or lost its response boundary."""


class DispatchedProbeTimeout(ShellDisconnected):
    """The site-qualified command was written before its receive deadline elapsed."""
    def __init__(self, sequence, diagnostics):
        super().__init__("CLI response deadline exceeded", reason_code=diagnostics.reason_code,
                         diagnostics=diagnostics)
        self.sequence = sequence


def is_ssh_algorithm_incompatible(exc):
    """Detect Paramiko handshake algorithm/KEX/host-key-type incompatibility."""
    if isinstance(exc, SSHAlgorithmIncompatible):
        return True
    import paramiko
    if isinstance(exc, paramiko.ssh_exception.IncompatiblePeer):
        return True
    if isinstance(exc, paramiko.SSHException) and not isinstance(
        exc, (paramiko.AuthenticationException, paramiko.BadHostKeyException)
    ):
        text = str(exc).lower()
        if any(pattern in text for pattern in _INCOMPATIBLE_SSH_PATTERNS):
            return True
    return False


def is_ssh_disconnect(exc):
    """An I/O failure for which opening a new SSH connection can restore the CLI."""
    return isinstance(exc, (ShellDisconnected, EOFError, OSError))


_LOCAL_CAPTURE_COMMANDS = frozenset((
    "show cpuload", "show ap radio-summary", "show ap database long", "show ap active details",
    "show ap bss-table", "show ap association", "show ap debug client-table", "show ap arm neighbors",
))
_LOCAL_CAPTURE_LIMIT = 128 * 1024
_COMMAND_VERB = re.compile(r"^(?:show\s|configure\s+terminal\b|enable(?:\s|$)|no\s+paging\b)", re.I)
_SENSITIVE_LINE = re.compile(
    r"(?im)^[ \t]*(?:(?:user ?name|log ?in|password|passphrase)\s*:|"
    r"(?:enable\s+(?:password|secret)|bearer|private[- ]key)\b|authorization\s*:)"
)


def _resume_page(raw, pager):
    """Consume only an observed pager's verified rewind, clear or line advance."""
    if pager is None or not raw:
        return raw
    width, padding, inline, advanced = pager
    if advanced:
        return raw
    erase = "\b" * width + " " * width + "\b" * width
    if raw.startswith(erase):
        # A short next value leaves the rest of the cleared cells visible.
        return padding + " " * width + "\b" * width + raw[len(erase):]
    if not inline:
        for redraw in ("\r\x1b[2K", "\r\n", "\n"):
            if raw.startswith(redraw):
                return raw[len(redraw):]
    raise TerminalStructureUncertain()


class _CommandCapture:
    """A single opt-in diagnostic. Hold back untrusted bytes until framing is checked."""

    def __init__(self, receiver, key, cmd, prompt, limit):
        self.receiver = receiver
        self.key = key
        self.cmd = cmd
        self.prompt = prompt
        self.raw = bytearray()
        self.limit = min(limit, _LOCAL_CAPTURE_LIMIT)
        self.clipped = False
        self.partial = ""
        self.lock = threading.Lock()
        self.discarded = False
        self.emitted = False
        self.passive = bool(getattr(receiver, "passive", False))
        self.callback = self.discard
        subscribe = getattr(receiver, "on_discard", None)
        if callable(subscribe):
            try:
                subscribe(self.callback)
            except Exception as exc:
                if not self.passive:
                    raise
                record_suppressed_exception("ssh_shell.capture_subscribe", exc)
                self.discarded = True

    def discard(self):
        with self.lock:
            self.discarded = True
            self.raw.clear()
            self.partial = ""

    def close(self):
        unsubscribe = getattr(self.receiver, "remove_discard_callback", None)
        if callable(unsubscribe):
            try:
                unsubscribe(self.callback)
            except Exception as exc:
                if not self.passive:
                    raise
                record_suppressed_exception("ssh_shell.capture_unsubscribe", exc)
        self.discard()

    def add(self, data):
        with self.lock:
            if not self.discarded:
                room = self.limit - len(self.raw)
                self.raw.extend(data[:room])
                self.clipped |= len(data) > room

    def set_partial(self, text):
        with self.lock:
            if not self.discarded:
                self.clipped |= len(text) > _LOCAL_CAPTURE_LIMIT
                self.partial = text[:_LOCAL_CAPTURE_LIMIT]

    def _confirmed_name_rows(self, positions, normalized, evidence):
        """Account for every prompt-shaped physical line in the selected command table."""
        from .diagnostic import COMMANDS, LOCAL_DETAIL

        if evidence is None or self.clipped or len(normalized) >= _LOCAL_CAPTURE_LIMIT:
            return False
        parser = next((parse for name, parse, _ in COMMANDS if name == self.key), LOCAL_DETAIL.get(self.key))
        if parser is None or self.key == "show cpuload":
            return False

        def observe(index, name):
            # A marker inside an identifier (e.g. "LAB #1") must be followed by
            # name characters inside that same cell. An actual prompt stands alone.
            if index in positions and re.fullmatch(r"[\w.-]+[ ]*[#>][\w.-]+(?: [\w.-]+)*", name):
                positions.remove(index)

        ctx = ParseContext(evidence)
        ctx.observe_name_row = observe
        try:
            parser(normalized, context=ctx)
        except (ValueError, TypeError):
            return False
        return ctx.diagnostics.batch_complete is True and not positions

    def _attributable(self, raw_text, normalized, complete, evidence):
        # Inspect the unmodified transcript too: CR/erase may hide a foreign
        # prompt or authentication exchange in the normalized rendering.
        plain = ANSI.sub("", raw_text)
        first = plain.lstrip("\r\n").split("\n", 1)[0].rstrip("\r")
        label, echo = parse_echo_line(first)
        if (echo and echo != self.cmd) or (label and label != self.prompt):
            return False
        if not complete and echo != self.cmd:
            return False
        if _SENSITIVE_LINE.search(plain.replace("\r", "\n")) or _SENSITIVE_LINE.search(normalized):
            return False
        for line in normalized.split("\n"):
            at_prompt = PROMPT.match(line)
            tail = line[at_prompt.end():].strip() if at_prompt else line
            if _COMMAND_VERB.match(tail):
                return False
        # Inspect original physical lines independently of rendered contents.
        # Only the original command echo and the final expected prompt may be framed.
        lines = plain.replace("\r\n", "\n").replace("\r", "\n").strip("\n").split("\n")
        possible_name_rows = set()
        body_start = 1 if echo == self.cmd else 0
        for i, line in enumerate(lines):
            at_prompt = PROMPT.match(line)
            if at_prompt:
                rest = line[at_prompt.end():].strip()
                framed = (i == 0 and rest == self.cmd or i == len(lines) - 1 and not rest)
                if not (framed and at_prompt["label"] == self.prompt):
                    if (not complete or not rest or at_prompt["label"] == self.prompt
                            or at_prompt["label"].startswith("(") or _COMMAND_VERB.match(rest)
                            or _SENSITIVE_LINE.match(rest)):
                        return False
                    possible_name_rows.add(i - body_start)
            if not at_prompt and _COMMAND_VERB.match(line):
                if i or line.strip() != self.cmd:
                    return False
            _, other = parse_echo_line(line)
            if other and (i or other != self.cmd):
                return False
        if not possible_name_rows:
            return True
        # For the AP-name exception the selected row must occupy this exact
        # physical line. Erased/redrawn rows and pager joins lose that mapping.
        if lines[body_start:-1] != normalized.split("\n"):
            return False
        return self._confirmed_name_rows(possible_name_rows, normalized, evidence)

    def emit(self, normalized, status, pages, prompt_seen, evidence=None):
        with self.lock:
            if self.discarded or self.emitted:
                return
            self.emitted = True
            raw = bytes(self.raw)
        try:
            clean = normalized[:_LOCAL_CAPTURE_LIMIT]
            if status == "unavailable" or raw and not self._attributable(raw.decode("utf-8", "replace"), clean,
                                                                         status == "complete", evidence):
                raw, clean, status = b"", "", "unavailable"
            elif status == "complete" and (self.clipped or len(normalized) > _LOCAL_CAPTURE_LIMIT):
                status = "capture_limit"
            clipped_failure = self.clipped and status not in ("complete", "capture_limit", "unavailable")
            overflow = {"truncated": True} if clipped_failure else {}
            self.receiver.receive(self.key, raw=raw, normalized=clean, status=status,
                                  page_transitions=pages, prompt_seen=prompt_seen, **overflow)
        except Exception as exc:
            if not self.passive:
                raise
            record_suppressed_exception("ssh_shell.capture_emit", exc)


class ShellSession:
    _IDLE_BACKOFF = (0.002, 0.005, 0.01, 0.02)
    _SYNTHETIC_BACKOFF = (0.005, 0.01, 0.02)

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
        self._terminal_state = TerminalStateMachine()

    def terminal_trace(self):
        """Return recent receive state events as an immutable metadata snapshot."""
        return self._terminal_state.trace()

    def _confirm_terminal_boundary(self, deadline, *, pager):
        self._terminal_state.candidate(pager=pager)
        self._wait_boundary_quiet(.04, deadline)
        if self._cancel.is_set() or self.channel.recv_ready():
            self._terminal_state.resume_body()
            return False
        return True

    def _wait_ready(self, max_wait):
        """Wait up to max_wait seconds for channel readability using select() when supported."""
        if max_wait <= 0 or self._cancel.is_set() or self.channel.recv_ready():
            return
        if self.sleep is time.sleep:
            fileno = getattr(self.channel, "fileno", None)
            if callable(fileno):
                try:
                    fd = fileno()
                    if isinstance(fd, int) and fd >= 0:
                        select.select([fd], [], [], max_wait)
                        return
                except (OSError, TypeError, ValueError):
                    pass
        self.sleep(max_wait)

    def _wait_boundary_quiet(self, window, deadline):
        """Wait up to window seconds for trailing packets to disprove a tentative boundary."""
        remaining = min(window, max(0.0, deadline - self.clock()))
        if remaining <= 0:
            return
        if self.sleep is time.sleep:
            end = self.clock() + remaining
            while True:
                if self._cancel.is_set() or self.channel.recv_ready():
                    return
                left = end - self.clock()
                if left <= 0:
                    return
                self._wait_ready(min(0.01, left))
            return
        self.sleep(remaining)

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

    def _receive(self, timeout, idle_timeout, *, allow_pager=True, prompt_only=False, command_key="", capture=None):
        self._terminal_state.begin(prompt_only=prompt_only)
        start = self.clock()
        last = start
        size = 0
        chunks = []
        suffix = ""
        metrics = RawCaptureMetrics()
        completed_pages = []
        pager = None
        completed_chars = 0
        page_column = 0
        max_chars = min(self.max_bytes, MAX_NORMALIZED_CHARS)
        # Setup consumes only the prompt; banners and refusals can use a local code page.
        errors = "replace" if prompt_only else "strict"
        decoder = codecs.getincrementaldecoder("utf-8")(errors)
        nul_bytes = invalid_utf8_bytes = 0

        def boundary_diagnostics(status, reason_code):
            diag = self._failure_diag(
                command_key, reason_code, received_bytes=size,
                elapsed_ms=int(round(max(0.0, (self.clock() - start) * 1000))),
                page_transitions=len(completed_pages), prompt_status="absent" if self.prompt is None else "lost",
            )
            diag.structure = {"collection_status": status, "prompt_truncation_suspected": bool(size),
                              "terminal_uncertain": status == "terminal_uncertain"}
            if nul_bytes or invalid_utf8_bytes:
                diag.structure.update(nul_byte_count=nul_bytes, invalid_utf8_byte_count=invalid_utf8_bytes)
            if size and command_key and not prompt_only:
                raw = "".join(chunks)
                metrics.add_page(raw, byte_count=size - metrics.raw_bytes)
                try:
                    partial = _resume_page(raw, pager)
                    clean = normalize_terminal_body(partial, initial_column=page_column,
                                                    max_chars=max_chars - completed_chars)
                    clean = "".join(completed_pages) + clean
                    if capture is not None:
                        capture.set_partial(clean)
                    shape = dict(zip(CAPTURE_METRIC_NAMES, metrics.finish(clean)))
                except (TerminalOutputLimit, TerminalStructureUncertain):
                    if capture is not None:
                        capture.set_partial("".join(completed_pages))
                    shape = dict(zip(CAPTURE_METRIC_NAMES, metrics.finish("")))
                    shape.update(clean_line_count=None, clean_max_line_length=None)
                diag.structure.update(shape)
            return diag

        idle_polls = 0
        deadline = start + timeout
        backoff_steps = self._IDLE_BACKOFF if self.sleep is time.sleep else self._SYNTHETIC_BACKOFF
        while self.clock() < deadline and self.clock() < last + idle_timeout:
            if self._cancel.is_set():
                diag = boundary_diagnostics("cancelled", "CAPTURE_INCOMPLETE")
                raise ShellError("CLI session stopped", reason_code=diag.reason_code, diagnostics=diag)
            if self.channel.recv_ready():
                idle_polls = 0
                try:
                    data = self.channel.recv(65536)
                except (EOFError, OSError):
                    data = b""
                if not data:
                    diag = boundary_diagnostics("disconnected", "CAPTURE_INCOMPLETE")
                    raise ShellDisconnected("SSH channel closed", reason_code=diag.reason_code, diagnostics=diag)
                if capture is not None:
                    capture.add(data)
                last = self.clock()
                size += len(data)
                if size > self.max_bytes:
                    available = max(0, self.max_bytes - (size - len(data)))
                    chunks.append(data[:available].decode("utf-8", "replace"))
                    diag = boundary_diagnostics("byte_limit", "CAPTURE_INCOMPLETE")
                    raise ShellError("CLI response size limit", reason_code=diag.reason_code, diagnostics=diag)
                buffered = decoder.getstate()[0] if not prompt_only else b""
                if not prompt_only:
                    nul_bytes = data.count(b"\x00")
                try:
                    chunk = decoder.decode(data)
                except UnicodeDecodeError:
                    damaged = (buffered + data).decode("utf-8", "surrogateescape")
                    invalid_utf8_bytes = sum("\udc80" <= char <= "\udcff" for char in damaged)
                    diag = boundary_diagnostics("terminal_uncertain", "CAPTURE_INCOMPLETE")
                    raise ShellError("CLI terminal encoding uncertain", reason_code=diag.reason_code,
                                     diagnostics=diag) from None
                if nul_bytes:
                    # Removing an embedded NUL can join digits, headers or prompt text.
                    diag = boundary_diagnostics("terminal_uncertain", "CAPTURE_INCOMPLETE")
                    raise ShellError("CLI terminal encoding uncertain", reason_code=diag.reason_code,
                                     diagnostics=diag)
                chunks.append(chunk)
                # Keep preceding bytes when an escape sequence spans packets.
                suffix = (suffix + chunk[-512:])[-512:]
                if self.channel.recv_ready():
                    continue
                # A table can span many SSH packets. Only assemble a page when
                # there is a possible terminal boundary in the current packet.
                tail = ANSI.sub("", suffix).rstrip(" \t\r\n\b")
                if not tail or tail[-1] not in "#>-":
                    continue
                raw_page = "".join(chunks)
                try:
                    page = _resume_page(raw_page, pager)
                    clean = normalize_terminal_body(page, initial_column=page_column,
                                                    max_chars=max_chars - completed_chars)
                except TerminalStructureUncertain:
                    diag = boundary_diagnostics("terminal_uncertain", "CAPTURE_INCOMPLETE")
                    raise ShellError("CLI terminal structure uncertain", reason_code=diag.reason_code,
                                     diagnostics=diag) from None
                except TerminalOutputLimit:
                    diag = boundary_diagnostics("byte_limit", "CAPTURE_INCOMPLETE")
                    raise ShellError("CLI display size limit", reason_code=diag.reason_code, diagnostics=diag) from None
                prefix = pending_pager_prefix(page, clean) if allow_pager else None
                if prefix is not None:
                    if not self._confirm_terminal_boundary(deadline, pager=True):
                        continue
                    if len(completed_pages) >= 1000:
                        diag = boundary_diagnostics("pager_limit", "CAPTURE_INCOMPLETE")
                        raise ShellError("pager limit", reason_code=diag.reason_code, diagnostics=diag)
                    metrics.add_page(raw_page, byte_count=size - metrics.raw_bytes)
                    completed_pages.append(prefix)
                    completed_chars += len(prefix)
                    page_column = end_column(prefix, page_column)
                    marker = clean[len(prefix):].rstrip(" \t\n")
                    padding = marker[:len(marker) - len(marker.lstrip(" \t"))]
                    pager = (len(marker) - len(padding), padding, bool(page_column), clean.endswith("\n"))
                    chunks.clear()
                    suffix = ""
                    try:
                        self.channel.sendall(" ")
                    except (OSError, EOFError):
                        diag = boundary_diagnostics("disconnected", "CAPTURE_INCOMPLETE")
                        raise ShellDisconnected("SSH channel closed", reason_code=diag.reason_code,
                                                diagnostics=diag) from None
                    self._terminal_state.resume_body()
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
                        # A split data line can momentarily end in a full prompt.
                        # Give pending SSH segments a bounded chance to disprove it.
                        if not self._confirm_terminal_boundary(deadline, pager=False):
                            continue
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
                diag = boundary_diagnostics("disconnected", "CAPTURE_INCOMPLETE")
                raise ShellDisconnected("SSH channel closed", reason_code=diag.reason_code, diagnostics=diag)
            else:
                now = self.clock()
                remaining = min(deadline - now, (last + idle_timeout) - now)
                if remaining <= 0:
                    break
                step = backoff_steps[min(idle_polls, len(backoff_steps) - 1)]
                idle_polls += 1
                self._wait_ready(min(step, remaining))
                if self.sleep is not time.sleep and self.clock() <= now and not self.channel.recv_ready() and not self._cancel.is_set():
                    break
        if self.prompt is None:
            diag = boundary_diagnostics("timeout", "CLI_BOUNDARY_UNCONFIRMED")
            raise ShellPromptTimeout("CLI prompt not recognized before deadline", reason_code=diag.reason_code,
                                     diagnostics=diag)
        diag = boundary_diagnostics("timeout", "PROMPT_TRUNCATION_SUSPECTED" if size else "CAPTURE_INCOMPLETE")
        raise ShellDisconnected("CLI response deadline exceeded", reason_code=diag.reason_code, diagnostics=diag)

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

    def _drain_pending(self, command_key):
        """Discard complete pre-command console records; never attribute them to the next command."""
        if not self.channel.recv_ready():
            return False

        def reject():
            diag = self._failure_diag(command_key, "CAPTURE_INCOMPLETE", received_bytes=0)
            diag.structure = {"collection_status": "boundary_unconfirmed"}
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

        try:
            # A syntactically prompt-looking tail can itself be a stale or
            # partially overwritten line. Only trust verified terminal edits.
            source = discarded.decode("utf-8")
            visible = normalize_terminal_body(source, max_chars=limit)
        except (UnicodeDecodeError, TerminalOutputLimit):
            reject()
        if not visible.strip():
            return False
        last = visible.rstrip().splitlines()[-1]
        prompt = PROMPT.fullmatch(last)
        if prompt and prompt["label"] == self.prompt:
            return False
        if not prompt and source.rstrip(" \t").endswith("\n"):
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
            greeting, mode, _, size, _, _ = self._receive(20, 20, prompt_only=True)
            from .hang_role_scope import login_build_witnesses
            self.login_build_witnesses = login_build_witnesses(greeting, size)
            self.prompt_mode = mode
            if mode == "#":
                # AOS 8 applies this only to the current enable-mode session.
                # An AAA rejection is fine once the prompt returns: later show
                # commands still advance the pager if the controller displays it.
                if self._cancel.is_set():
                    raise ShellError("CLI session stopped", reason_code="CLI_BOUNDARY_UNCONFIRMED")
                require_echo = self._drain_pending("no paging")
                self.channel.sendall("no paging\n")
                setup_body, _, _, _, _, _ = self._receive(15, 15, allow_pager=False, prompt_only=True)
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
            at_prompt = PROMPT.match(line)
            body_command = line[at_prompt.end():].strip() if at_prompt else line
            if (at_prompt and _COMMAND_VERB.match(body_command)) or _SENSITIVE_LINE.match(body_command):
                diag = self._failure_diag(name, "CLI_RESPONSE_MIXED", received_bytes=received_bytes,
                                          elapsed_ms=elapsed_ms, page_transitions=len(raw_offsets),
                                          prompt_status="matched", echo_status="mismatch")
                diag.structure = {"collection_status": "boundary_unconfirmed"}
                raise ShellDisconnected("unexpected CLI exchange", reason_code=diag.reason_code, diagnostics=diag)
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

    def run_response(self, name, target=None, timeout=30, idle_timeout=15, *, capture=None) -> CliReply:
        cmd = command(name, target)
        if not self.lock.acquire(blocking=False):
            raise ShellError("another CLI command is running")
        tap = None
        sent_sequence = None
        try:
            if capture is not None and name in _LOCAL_CAPTURE_COMMANDS:
                tap = _CommandCapture(capture, name, cmd, self.prompt, self.max_bytes)
            if self._cancel.is_set():
                diag = self._failure_diag(
                    name,
                    "CAPTURE_INCOMPLETE",
                    received_bytes=0,
                    elapsed_ms=0,
                    page_transitions=0,
                    prompt_status="lost",
                )
                diag.structure = {"collection_status": "cancelled"}
                raise ShellError("CLI session stopped", reason_code=diag.reason_code, diagnostics=diag)
            if self.channel is None:
                raise ShellError("CLI session not initialized")
            require_echo = self._drain_pending(name)
            self._command_sequence += 1
            sequence = self._command_sequence
            self.channel.sendall(cmd + "\n")
            sent_sequence = sequence
            # The hostname reply fits on a single line. Its text can legally
            # contain the pager marker, including at a packet boundary.
            raw_body, _, raw_offsets, received_bytes, elapsed_ms, metrics = self._receive(
                timeout,
                idle_timeout,
                allow_pager=(cmd != "show hostname"),
                command_key=name, capture=tap,
            )
            final_text, adjusted_offsets, echo_status = self._normalize_and_check_mixed(
                name, cmd, raw_body, raw_offsets, received_bytes, elapsed_ms
            )
            if require_echo and echo_status != "matched":
                diag = self._failure_diag(name, "CAPTURE_INCOMPLETE", received_bytes=received_bytes,
                                          elapsed_ms=elapsed_ms, page_transitions=len(raw_offsets),
                                          prompt_status="matched", echo_status=echo_status)
                diag.structure = {"collection_status": "boundary_unconfirmed"}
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
            reply = CliReply(text=final_text, evidence=evidence)
            if tap is not None:
                tap.emit(final_text, "complete" if echo_status != "mismatch" else "unavailable",
                         len(adjusted_offsets), True, evidence)
            return reply
        except Exception as exc:
            if tap is not None:
                diag = getattr(exc, "diagnostics", None)
                status = (diag.structure or {}).get("collection_status", "unavailable") if diag else "unavailable"
                pages = (diag.page_transition_count or 0) if diag else 0
                partial = tap.partial.lstrip("\n")
                if parse_echo_line(partial.partition("\n")[0])[1] == cmd:
                    partial = partial.partition("\n")[2]
                capture_status = {"pager_limit": "pager_incomplete", "boundary_unconfirmed": "unavailable"}.get(status, status)
                tap.emit(partial, capture_status, pages,
                         bool(diag and diag.prompt_status == "matched"))
            self.close()
            diag = getattr(exc, "diagnostics", None)
            if (isinstance(exc, ShellDisconnected) and sent_sequence is not None
                    and isinstance(target, tuple) and target[0] is HANG_FAILURE_PROBE
                    and diag and diag.command_key == name and (diag.structure or {}).get("collection_status") == "timeout"):
                raise DispatchedProbeTimeout(sent_sequence, diag) from None
            raise
        finally:
            try:
                if tap is not None:
                    tap.close()
            finally:
                self.lock.release()

    def run(self, name, target=None, timeout=30, idle_timeout=15) -> str:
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
