"""Minimal, dependency-free MCP client used to enumerate tool definitions.

Security posture of this module (see SECURITY.md):

* Responses from servers are UNTRUSTED INPUT. Every code path that touches
  server data is bounded: line-length caps, HTTP body caps, tool-count caps,
  pagination caps, and an overall per-server deadline.
* Server-originated text (stderr, error bodies, JSON-RPC error messages) is
  sanitized before it can reach a report: control characters stripped,
  secret-shaped substrings redacted, length truncated.
* Spawned servers run in their own process group (POSIX) and the whole
  group is terminated on close, so wrapper processes do not survive audits.
* The client deliberately implements only ``initialize`` and ``tools/list``;
  there is no ``tools/call`` code path anywhere. Spawning a server is still
  code execution — the CLI therefore gates live probing behind an explicit
  ``--probe`` opt-in (static config analysis is the default).
* HTTP redirects are refused (never followed), so a probed endpoint cannot
  bounce the request — or the configured ``Authorization`` header — to a
  third party.

Transports: stdio (newline-delimited JSON-RPC 2.0 over a subprocess) and
Streamable HTTP (JSON or text/event-stream responses).
"""

from __future__ import annotations

import http.client
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from . import __version__

if TYPE_CHECKING:  # static shape only; no runtime import of configs
    from .configs import ServerConfig

PROTOCOL_VERSION = "2025-06-18"
CLIENT_NAME = "mcp-waste"

# --- Resource limits: server responses are untrusted input -----------------
MAX_PAGES = 1000                  # pagination sanity bound
MAX_TOOLS = 10_000                # beyond this the catalog is rejected
MAX_LINE_BYTES = 1_048_576        # stdio: drop JSON-RPC lines above 1 MiB
MAX_HTTP_BODY = 16 * 1024 * 1024  # HTTP: refuse bodies above 16 MiB
MAX_QUEUE = 10_000                # drop oldest unread stdio lines beyond this
MAX_QUEUE_BYTES = 16 * 1024 * 1024  # ... and beyond 16 MiB of queued data
MAX_HEADER_LEN = 8_192            # header key or value length cap
OVERALL_BUDGET_FACTOR = 4         # overall deadline = max(4x timeout, floor)
OVERALL_BUDGET_FLOOR = 30.0
NOTIFY_TIMEOUT = 5.0
ERROR_SNIPPET = 120               # shared truncation length for error text

_STDERR_CAP = 65536
_READ_CHUNK = 65536

# --- Redaction of secret-shaped substrings in untrusted text ---------------
_SECRET_PATTERNS = [
    re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]{8,}"),
    re.compile(r"sk-[a-zA-Z0-9_-]{8,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.{0,4096}"),
    re.compile(r"[A-Za-z0-9+/]{40,}={0,2}"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
]


def sanitize_untrusted(text: Optional[str], limit: int = ERROR_SNIPPET) -> str:
    """Make server-originated text safe to display: strip control characters
    (including terminal escapes) and lone surrogates, redact secret-shaped
    substrings, collapse newlines, truncate."""
    if not text:
        return ""
    text = "".join(ch if (ch >= " " or ch in "\n\t") else " " for ch in str(text))
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    text = text.replace("\n", " ").strip()
    # Lone surrogates (e.g. from "\\ud800" in hostile JSON) would crash
    # UTF-8 encoding downstream; replace them here.
    return text.encode("utf-8", "replace").decode("utf-8")[:limit]


class ProbeError(Exception):
    """A server could not be probed (failed to start, handshake error...)."""


class ProbeTimeout(ProbeError):
    """The server did not answer a request within the deadline."""


@dataclass
class ProbeResult:
    """Outcome of probing one server (never raised, always returned)."""

    ok: bool
    error: Optional[str] = None
    protocol_version: Optional[str] = None
    server_info: Optional[Dict[str, Any]] = None
    tools: List[Dict[str, Any]] = field(default_factory=list)
    elapsed_ms: int = 0


def _rpc_request(method: str, params: Dict[str, Any], msg_id: int) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}


def _rpc_notification(method: str, params: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}


def _parse_json_line(raw: str):
    """Parse one JSON-RPC line; returns (message, garbage)."""
    try:
        return json.loads(raw), False
    except (TypeError, ValueError, RecursionError):
        return None, True


class _StdioTransport:
    """Newline-delimited JSON-RPC over a spawned subprocess (own process group)."""

    def __init__(self, command: str, args: List[str], env: Dict[str, str]):
        resolved = shutil.which(command) or command
        popen_env = dict(os.environ)
        for key, value in (env or {}).items():
            popen_env[str(key)] = str(value)
        try:
            # Own process group on POSIX: close() can then take down wrapper
            # processes (npx/docker/sh -c) together with the direct child.
            # Binary pipes on purpose: reading happens with os.read() below,
            # which returns as soon as ANY bytes are available (a text-mode
            # read(n) would block until n chars or EOF).
            self._proc = subprocess.Popen(
                [resolved] + [str(a) for a in (args or [])],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=popen_env,
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            # Never interpolate `exc`: its message embeds the expanded command
            # line, which may contain secrets expanded from ${VAR}.
            raise ProbeError("failed to start server (%s)" % type(exc).__name__) from exc
        self._lines: "queue.Queue" = queue.Queue()
        self._stderr_chunks: List[bytes] = []
        self._stderr_len = 0
        self._garbage = 0
        self._dropped = 0
        self._queued_bytes = 0
        # Capture the process group id while the child is definitely alive so
        # close() can sweep the group even after the direct child has exited
        # (wrapper processes must not survive the audit).
        self._pgid: Optional[int] = None
        if os.name == "posix":
            try:
                self._pgid = os.getpgid(self._proc.pid)
            except (OSError, ProcessLookupError):
                self._pgid = None
        self._threads = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _read_stdout(self) -> None:
        """Read stdout at the byte level; drop untrusted oversized lines."""
        buffer = b""
        try:
            fd = self._proc.stdout.fileno()
        except (OSError, ValueError):
            self._lines.put(("eof", None))
            return
        try:
            while True:
                chunk = os.read(fd, _READ_CHUNK)
                if not chunk:
                    break
                buffer += chunk
                if len(buffer) > MAX_LINE_BYTES:
                    # Oversized untrusted line: discard up to the next newline.
                    self._dropped += 1
                    nl = buffer.find(b"\n")
                    buffer = b"" if nl < 0 else buffer[nl + 1 :]
                    continue
                while b"\n" in buffer:
                    line, _, buffer = buffer.partition(b"\n")
                    self._put_line(line.decode("utf-8", "replace"))
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            self._lines.put(("eof", None))

    def _put_line(self, line: str) -> None:
        if len(line) > MAX_LINE_BYTES:  # defensive; the reader pre-caps
            self._dropped += 1
            return
        self._lines.put(("line", line))
        self._queued_bytes += len(line)
        # Bound the queue by BOTH entry count and queued bytes: a server
        # flooding stdout between requests must not grow memory without
        # limit. Oldest unread lines are discarded.
        while (
            self._lines.qsize() > MAX_QUEUE or self._queued_bytes > MAX_QUEUE_BYTES
        ) and not self._lines.empty():
            try:
                kind, dropped = self._lines.get_nowait()
            except queue.Empty:
                break
            if dropped:
                self._queued_bytes -= len(dropped)
                self._dropped += 1

    def _read_stderr(self) -> None:
        try:
            fd = self._proc.stderr.fileno()
        except (OSError, ValueError):
            return
        try:
            while True:
                chunk = os.read(fd, _STDERR_CAP)
                if not chunk:
                    return
                if self._stderr_len < _STDERR_CAP:
                    self._stderr_chunks.append(chunk)
                    self._stderr_len += len(chunk)
        except (OSError, ValueError):
            return

    def stderr_tail(self, limit: int = ERROR_SNIPPET) -> str:
        tail = b"".join(self._stderr_chunks).strip()
        return sanitize_untrusted(tail.decode("utf-8", "replace"), limit)

    def _dead_error(self) -> ProbeError:
        code = self._proc.poll()
        if len(getattr(self, "_threads", ())) > 1:
            self._threads[1].join(timeout=0.5)
        tail = self.stderr_tail()
        detail = " stderr: %s" % tail if tail else ""
        return ProbeError("server exited (code %s)%s" % (code, detail))

    def _wait(self, timeout: float) -> bool:
        try:
            self._proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def _signal_group(self, sig: Optional[int]) -> None:
        if sig is None and os.name == "posix":
            return
        try:
            if os.name == "posix" and self._pgid is not None:
                try:
                    os.killpg(self._pgid, sig)  # type: ignore[arg-type]
                except ProcessLookupError:
                    return  # group already gone
            elif os.name != "posix":
                if self._proc.poll() is None:
                    sigterm = getattr(signal, "SIGTERM", None)
                    if sig is not None and sigterm is not None and sig == sigterm:
                        self._proc.terminate()
                    else:
                        self._proc.kill()
            elif self._proc.poll() is None and sig is not None:
                self._proc.send_signal(sig)
        except (OSError, ProcessLookupError, PermissionError):
            try:
                if os.name != "posix":
                    self._proc.kill()
                elif sig is not None:
                    self._proc.send_signal(sig)
            except (OSError, ProcessLookupError):
                pass

    def request(self, method: str, params: Dict[str, Any], msg_id: int, timeout: float) -> Dict[str, Any]:
        line = json.dumps(_rpc_request(method, params, msg_id), separators=(",", ":"))
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write((line + "\n").encode("utf-8"))
            self._proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise self._dead_error() from exc
        deadline = time.monotonic() + max(timeout, 0.001)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if self._proc.poll() is not None:
                    raise self._dead_error()
                raise ProbeTimeout("no response to %r within %.1fs" % (method, timeout))
            try:
                kind, raw = self._lines.get(timeout=remaining)
            except queue.Empty:
                if self._proc.poll() is not None:
                    raise self._dead_error()
                raise ProbeTimeout("no response to %r within %.1fs" % (method, timeout))
            if kind == "line" and raw:
                self._queued_bytes -= len(raw)
            if kind == "eof":
                self._wait(0.5)
                if self._proc.poll() is not None:
                    raise self._dead_error()
                raise ProbeTimeout("server closed stdout without answering %r" % method)
            message, garbage = _parse_json_line(raw)
            if garbage or not isinstance(message, dict):
                self._garbage += 1
                continue  # tolerate non-JSON noise on stdout
            if message.get("id") == msg_id:
                if message.get("error") is not None:
                    err = message["error"] or {}
                    raise ProbeError(
                        "%s failed: %s %s"
                        % (
                            method,
                            # `code` is server-originated untrusted data too (R-1):
                            # a lone surrogate here would crash report encoding.
                            sanitize_untrusted(str(err.get("code")), 64),
                            sanitize_untrusted(str(err.get("message", ""))),
                        )
                    )
                return message
            # notifications or stray responses are ignored

    def notify(self, method: str, params: Dict[str, Any]) -> None:
        line = json.dumps(_rpc_notification(method, params), separators=(",", ":"))
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write((line + "\n").encode("utf-8"))
            self._proc.stdin.flush()
        except (OSError, ValueError):
            pass  # a server that already exited will surface via request()

    def close(self) -> None:
        try:
            if self._proc.stdin and not self._proc.stdin.closed:
                self._proc.stdin.close()
        except (OSError, ValueError):
            pass
        sigterm = getattr(signal, "SIGTERM", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if not self._wait(2):
            if os.name == "posix":
                self._signal_group(sigterm)
            elif self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except (OSError, ProcessLookupError):
                    pass
            if not self._wait(3):
                if os.name == "posix":
                    self._signal_group(sigkill)
                elif self._proc.poll() is None:
                    try:
                        self._proc.kill()
                    except (OSError, ProcessLookupError):
                        pass
                self._wait(2)
        # Sweep the whole process group even after the direct child exited
        # (and was reaped): wrapper processes (npx/docker/sh -c) spawned into
        # the group must not survive the audit. Both signals are best-effort:
        # an empty group raises ProcessLookupError, which is ignored.
        if os.name == "posix":
            self._signal_group(sigterm)
            self._signal_group(sigkill)
        elif self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.kill()
            except (OSError, ProcessLookupError):
                pass
        # The process is dead, so its pipe write-ends are closed: the reader
        # threads see EOF and exit. Join them BEFORE touching the pipe objects
        # so close() never races a blocked os.read(); the bounded timeout
        # keeps a hostile straggler from hanging close() (its next read then
        # hits EBADF on the closed fd, which the reader loop tolerates).
        for thread in self._threads:
            thread.join(timeout=2.0)
        # Deterministic cleanup of every subprocess pipe: without this, the
        # interpreter flags the stdout/stderr pipe objects as unclosed
        # (ResourceWarning) when they are garbage-collected.
        for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except (OSError, ValueError):
                pass


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: a probed endpoint must not be able to bounce the
    request (and its Authorization header) to a third-party host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: R0201
        return None


_OPENER = urllib.request.build_opener(_NoRedirectHandler)


class _HttpTransport:
    """Streamable HTTP transport (JSON or text/event-stream responses)."""

    def __init__(self, url: str, headers: Optional[Dict[str, str]] = None):
        self._url = url
        self._headers = dict(headers or {})
        self._session_id: Optional[str] = None
        self._protocol_version: Optional[str] = None
        for key, value in self._headers.items():
            if (
                not isinstance(key, str)
                or not isinstance(value, str)
                or "\r" in key
                or "\n" in key
                or "\r" in value
                or "\n" in value
                or len(key) > MAX_HEADER_LEN
                or len(value) > MAX_HEADER_LEN
            ):
                raise ProbeError("invalid header in server config (control characters or oversized)")

    def request(self, method: str, params: Dict[str, Any], msg_id: int, timeout: float) -> Dict[str, Any]:
        body = _rpc_request(method, params, msg_id)
        try:
            resp = self._post(body, timeout)
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read(4096).decode("utf-8", "replace").strip()
            except Exception:
                detail = ""
            # `reason` comes from the server's response line: untrusted (R-3).
            raise ProbeError(
                "HTTP %s %s%s"
                % (
                    exc.code,
                    sanitize_untrusted(str(exc.reason), 64),
                    ": " + sanitize_untrusted(detail) if detail else "",
                )
            )
        except urllib.error.URLError as exc:
            raise ProbeError("connection failed: %s" % sanitize_untrusted(str(getattr(exc, "reason", exc))))
        except (OSError, ValueError) as exc:
            raise ProbeError("connection failed: %s" % sanitize_untrusted(str(exc)))
        with resp:
            session_id = resp.headers.get("Mcp-Session-Id")
            if session_id:
                self._session_id = session_id[:256]
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype == "text/event-stream":
                return self._read_sse(resp, msg_id, timeout)
            payload = self._read_capped(resp)
            try:
                message = json.loads(payload.decode("utf-8", "replace"))
            except (TypeError, ValueError, RecursionError) as exc:
                raise ProbeError("invalid JSON response body (%s)" % type(exc).__name__)
            if not isinstance(message, dict):
                raise ProbeError("unexpected non-object response to %r" % method)
            if message.get("id") == msg_id and message.get("error") is not None:
                err = message["error"] or {}
                raise ProbeError(
                    "%s failed: %s %s"
                    % (
                        method,
                        sanitize_untrusted(str(err.get("code")), 64),  # R-1
                        sanitize_untrusted(str(err.get("message", ""))),
                    )
                )
            return message

    def _read_capped(self, resp: Any) -> bytes:
        """Read at most MAX_HTTP_BODY bytes; refuse anything larger."""
        length = resp.headers.get("Content-Length")
        if length and str(length).strip().isdigit() and int(length) > MAX_HTTP_BODY:
            raise ProbeError("HTTP response body exceeds %d MiB cap" % (MAX_HTTP_BODY // 1048576))
        body = b""
        while True:
            chunk = resp.read(_READ_CHUNK)
            if not chunk:
                return body
            body += chunk
            if len(body) > MAX_HTTP_BODY:
                raise ProbeError("HTTP response body exceeds %d MiB cap" % (MAX_HTTP_BODY // 1048576))

    def _read_sse(self, resp: Any, msg_id: int, timeout: float) -> Dict[str, Any]:
        deadline = time.monotonic() + max(timeout, 0.001)
        received = 0
        try:
            for raw in resp:
                received += len(raw)
                if received > MAX_HTTP_BODY:
                    raise ProbeError("SSE stream exceeds %d MiB cap" % (MAX_HTTP_BODY // 1048576))
                if time.monotonic() > deadline:
                    raise ProbeTimeout("SSE stream did not deliver a response to id %s" % msg_id)
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if not line.startswith("data:"):
                    continue
                message, garbage = _parse_json_line(line[len("data:"):].strip())
                if garbage or not isinstance(message, dict):
                    continue
                if message.get("id") == msg_id:
                    if message.get("error") is not None:
                        err = message["error"] or {}
                        raise ProbeError(
                            "request failed: %s %s"
                            % (
                                sanitize_untrusted(str(err.get("code")), 64),  # R-1
                                sanitize_untrusted(str(err.get("message", ""))),
                            )
                        )
                    return message
                # notifications interleaved in the stream are ignored
        except ProbeError:
            raise
        except (TimeoutError, socket.timeout):
            raise ProbeTimeout("SSE stream timed out without a response to id %s" % msg_id)
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise ProbeError("SSE stream failed: %s" % sanitize_untrusted(str(exc)))
        raise ProbeTimeout("SSE stream ended without a response to id %s" % msg_id)

    def _post(self, body: Dict[str, Any], timeout: float) -> Any:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        headers.update(self._headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        req = urllib.request.Request(self._url, data=data, headers=headers, method="POST")
        return _OPENER.open(req, timeout=max(timeout, 0.001))

    def notify(self, method: str, params: Dict[str, Any]) -> None:
        try:
            self._post(_rpc_notification(method, params), NOTIFY_TIMEOUT).close()
        except (ProbeError, OSError):
            pass

    def close(self) -> None:
        return None


def _sanitize_server_info(server_info: Any) -> Optional[Dict[str, Any]]:
    """Keep only bounded name/version strings from server_info."""
    if not isinstance(server_info, dict):
        return None
    sanitized = {}
    for key in ("name", "version"):
        value = server_info.get(key)
        if isinstance(value, str) and value:
            sanitized[key] = sanitize_untrusted(value, 100)
    return sanitized or None


def probe_server(server: Any, timeout: float = 20.0) -> ProbeResult:
    """Connect to a server, handshake, and enumerate its tools.

    ``server`` is a :class:`mcpdeadweight.configs.ServerConfig` (duck-typed
    here to keep the client layer independent of config parsing). The probe
    never raises: every failure — including unexpected exceptions from
    malformed server data — comes back as ``ProbeResult(ok=False, error=...)``.
    """
    started = time.monotonic()
    overall_deadline = started + max(timeout * OVERALL_BUDGET_FACTOR, OVERALL_BUDGET_FLOOR)
    transport: Optional[Any] = None
    next_id = 1

    def remaining() -> float:
        left = overall_deadline - time.monotonic()
        return min(timeout, left) if left > 0 else 0.0

    try:
        if getattr(server, "transport", "stdio") == "http":
            transport = _HttpTransport(server.url, getattr(server, "headers", None))
        else:
            transport = _StdioTransport(server.command, server.args, server.env)

        init_params = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": __version__},
        }
        response = transport.request("initialize", init_params, next_id, remaining())
        next_id += 1
        result = response.get("result")
        if not isinstance(result, dict):
            raise ProbeError("initialize response has no result object")
        protocol_version = result.get("protocolVersion")
        if not isinstance(protocol_version, str) or not protocol_version:
            raise ProbeError("initialize response is missing protocolVersion")
        # Server-originated string reaching every report format (R-2): a lone
        # surrogate here would crash JSON rendering for the whole run.
        protocol_version = sanitize_untrusted(protocol_version, 100)
        server_info = _sanitize_server_info(result.get("serverInfo"))
        if isinstance(transport, _HttpTransport):
            transport._protocol_version = protocol_version
        transport.notify("notifications/initialized", {})

        tools: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        seen_cursors = set()
        pages = 0
        while True:
            budget = remaining()
            if budget <= 0:
                raise ProbeTimeout(
                    "overall probe deadline (%.0fs) exceeded"
                    % max(timeout * OVERALL_BUDGET_FACTOR, OVERALL_BUDGET_FLOOR)
                )
            params: Dict[str, Any] = {"cursor": cursor} if cursor else {}
            response = transport.request("tools/list", params, next_id, budget)
            next_id += 1
            result = response.get("result")
            if not isinstance(result, dict):
                raise ProbeError("tools/list response has no result object")
            page_tools = result.get("tools")
            if not isinstance(page_tools, list):
                raise ProbeError("tools/list returned a non-list 'tools' field")
            tools.extend(t for t in page_tools if isinstance(t, dict))
            if len(tools) > MAX_TOOLS:
                raise ProbeError(
                    "server advertised more than %d tools; catalog rejected as untrusted" % MAX_TOOLS
                )
            cursor = result.get("nextCursor")
            pages += 1
            if not cursor or not isinstance(cursor, str) or cursor in seen_cursors or pages > MAX_PAGES:
                break
            seen_cursors.add(cursor)
        return ProbeResult(
            ok=True,
            protocol_version=protocol_version,
            server_info=server_info,
            tools=tools,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
    except ProbeError as exc:
        return ProbeResult(
            ok=False,
            error=str(exc),
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
    except Exception as exc:  # untrusted server data must never crash the audit
        return ProbeResult(
            ok=False,
            error="probe failed: %s: %s" % (type(exc).__name__, sanitize_untrusted(str(exc))),
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
    finally:
        if transport is not None:
            transport.close()
