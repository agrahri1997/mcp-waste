"""Tests for the read-only MCP probe client (stdio and Streamable HTTP).

Covers the "probe never raises, never leaks" contract: every hostile server
behavior below must come back as ProbeResult(ok=False) — never an exception,
never a secret in the error text.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcpdeadweight.client import probe_server, sanitize_untrusted  # noqa: E402
from mcpdeadweight.configs import ServerConfig  # noqa: E402

MOCK = Path(__file__).resolve().parent / "mock_mcp_server.py"
from mock_http_server import MockMcpHTTP  # noqa: E402


def _mock_server(env: dict = None, name: str = "mock") -> ServerConfig:
    return ServerConfig(
        name=name,
        transport="stdio",
        command=sys.executable,
        args=[str(MOCK)],
        env=env or {},
    )


class StdioProbeTests(unittest.TestCase):
    def test_basic_probe(self):
        result = probe_server(_mock_server(), timeout=10)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.tools), 3)
        self.assertEqual(result.tools[0]["name"], "alpha")
        self.assertEqual(result.protocol_version, "2025-06-18")
        self.assertEqual(result.server_info["name"], "mock-server")

    def test_pagination(self):
        tools = [
            {"name": "t%d" % i, "description": "tool", "inputSchema": {"type": "object"}}
            for i in range(5)
        ]
        import json

        result = probe_server(
            _mock_server({"MOCK_TOOLS_JSON": json.dumps(tools), "MOCK_PAGE_SIZE": "2"}),
            timeout=10,
        )
        self.assertTrue(result.ok, result.error)
        self.assertEqual([t["name"] for t in result.tools], ["t0", "t1", "t2", "t3", "t4"])

    def test_non_json_noise_tolerated(self):
        result = probe_server(_mock_server({"MOCK_GARBAGE": "1"}), timeout=10)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.tools), 3)

    def test_stray_response_ignored(self):
        result = probe_server(_mock_server({"MOCK_STRAY": "1"}), timeout=10)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.tools), 3)

    def test_oversized_line_dropped_not_buffered(self):
        # A 2 MiB untrusted line must be dropped, and the probe must still
        # read the real response that follows it.
        result = probe_server(_mock_server({"MOCK_BIG_LINE": "1"}), timeout=10)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.tools), 3)

    def test_deeply_nested_payload_never_raises(self):
        # Valid JSON nested 2000 deep: recursive parsers die with
        # RecursionError; the client must treat it as garbage and time out.
        result = probe_server(_mock_server({"MOCK_DEEP": "1"}), timeout=1.0)
        self.assertFalse(result.ok)
        self.assertIn("no response", (result.error or "").lower())

    def test_timeout_on_hang(self):
        result = probe_server(_mock_server({"MOCK_HANG_ON": "tools/list"}), timeout=0.5)
        self.assertFalse(result.ok)
        self.assertIn("no response", (result.error or "").lower())

    def test_initialize_error(self):
        result = probe_server(_mock_server({"MOCK_INIT_ERROR": "1"}), timeout=10)
        self.assertFalse(result.ok)
        self.assertIn("initialize", (result.error or "").lower())

    def test_server_crash(self):
        result = probe_server(_mock_server({"MOCK_DIE_ON": "initialize"}), timeout=10)
        self.assertFalse(result.ok)
        self.assertIn("exited", (result.error or "").lower())

    def test_stderr_secret_is_redacted(self):
        result = probe_server(_mock_server({"MOCK_STDERR_SECRET": "1"}), timeout=10)
        self.assertFalse(result.ok)
        error = result.error or ""
        self.assertNotIn("sk-abc123def456ghi789jkl012", error)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", error)
        self.assertIn("[REDACTED]", error)

    def test_protocol_version_negotiation_reported(self):
        result = probe_server(_mock_server({"MOCK_PROTOCOL": "2025-03-26"}), timeout=10)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.protocol_version, "2025-03-26")

    def test_missing_binary_never_leaks_command(self):
        bad = "definitely-not-a-real-binary-xyz"
        result = probe_server(
            ServerConfig(name="ghost", transport="stdio", command=bad), timeout=10
        )
        self.assertFalse(result.ok)
        self.assertIn("failed to start", (result.error or "").lower())
        self.assertNotIn(bad, (result.error or ""))

    def test_close_leaves_no_unclosed_pipe_warnings(self):
        # Regression: close() used to leave the subprocess stdout/stderr
        # pipe objects unclosed (ResourceWarning under gc / -W error).
        import gc
        import warnings

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            result = probe_server(_mock_server(), timeout=10)
            self.assertTrue(result.ok, result.error)
            gc.collect()
        leaks = [w for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(
            leaks,
            [],
            "unclosed subprocess pipe: %s" % [str(w.message) for w in leaks],
        )

    def test_close_leaves_no_mock_server_processes(self):
        # A hanging server must be killed and fully reaped by close(): no
        # orphaned server process may survive the probe.
        import os
        import shutil
        import subprocess as sp

        result = probe_server(_mock_server({"MOCK_HANG_ON": "tools/list"}), timeout=0.5)
        self.assertFalse(result.ok)
        if os.name == "nt" or not shutil.which("pgrep"):
            leftovers = sp.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -like '*mock_mcp_server.py*' } | Select-Object -ExpandProperty ProcessId",
                ],
                capture_output=True,
                text=True,
            )
        else:
            leftovers = sp.run(
                ["pgrep", "-f", "mock_mcp_server.py"],
                capture_output=True,
                text=True,
            )
        self.assertEqual(
            leftovers.stdout.strip(),
            "",
            "orphaned server process survived close(): %s" % leftovers.stdout,
        )

    def test_surrogate_in_error_code_never_crashes(self):
        # R-1 regression: a lone surrogate in a JSON-RPC error `code` used to
        # be interpolated raw and crash report encoding for the whole run.
        result = probe_server(
            _mock_server({"MOCK_INIT_ERROR": "1", "MOCK_ERROR_CODE_SURROGATE": "1"}), timeout=10
        )
        self.assertFalse(result.ok)
        error = result.error or ""
        error.encode("utf-8")  # must not raise
        self.assertIn("initialize", error.lower())
        self.assertNotIn("\ud800", error)

    def test_surrogate_in_protocol_version_never_crashes(self):
        # R-2 regression: a lone surrogate in protocolVersion used to crash
        # the JSON report rendering for the whole run.
        result = probe_server(_mock_server({"MOCK_PROTOCOL_SURROGATE": "1"}), timeout=10)
        self.assertTrue(result.ok, result.error)
        (result.protocol_version or "").encode("utf-8")  # must not raise
        self.assertNotIn("\ud800", result.protocol_version or "")


class HttpProbeTests(unittest.TestCase):
    def test_json_responses(self):
        with MockMcpHTTP() as url:
            result = probe_server(
                ServerConfig(name="remote", transport="http", url=url), timeout=10
            )
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.tools), 2)
        self.assertEqual(result.tools[0]["name"], "remote_alpha")
        self.assertEqual(result.server_info["name"], "mock-http-server")

    def test_sse_responses(self):
        with MockMcpHTTP(sse=True) as url:
            result = probe_server(
                ServerConfig(name="remote", transport="http", url=url), timeout=10
            )
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.tools), 2)

    def test_http_error_status(self):
        with MockMcpHTTP(fail_on="initialize") as url:
            result = probe_server(
                ServerConfig(name="remote", transport="http", url=url), timeout=10
            )
        self.assertFalse(result.ok)
        self.assertIn("http 500", (result.error or "").lower())

    def test_non_json_success_body_never_raises(self):
        with MockMcpHTTP(bad_body=True) as url:
            result = probe_server(
                ServerConfig(name="remote", transport="http", url=url), timeout=10
            )
        self.assertFalse(result.ok)
        self.assertIn("invalid json", (result.error or "").lower())

    def test_redirects_are_refused(self):
        with MockMcpHTTP(redirect="http://127.0.0.1:9/evil") as url:
            result = probe_server(
                ServerConfig(name="remote", transport="http", url=url), timeout=10
            )
        self.assertFalse(result.ok)
        self.assertIn("301", (result.error or ""))

    def test_cr_lf_header_rejected(self):
        with MockMcpHTTP() as url:
            result = probe_server(
                ServerConfig(
                    name="remote",
                    transport="http",
                    url=url,
                    headers={"Authorization": "Bearer x\r\nX-Injected: pwned"},
                ),
                timeout=10,
            )
        self.assertFalse(result.ok)
        self.assertIn("invalid header", (result.error or "").lower())

    def test_http_unreachable(self):
        result = probe_server(
            ServerConfig(name="remote", transport="http", url="http://127.0.0.1:1/mcp"),
            timeout=2,
        )
        self.assertFalse(result.ok)
        self.assertIn("connection failed", (result.error or "").lower())


class SanitizeTests(unittest.TestCase):
    def test_redacts_secret_shapes(self):
        text = "key=sk-abc123def456ghi789jkl012 aws=AKIAIOSFODNN7EXAMPLE bearer Bearer abcdef123456"
        sanitized = sanitize_untrusted(text)
        self.assertNotIn("sk-abc123def456ghi789jkl012", sanitized)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", sanitized)
        self.assertNotIn("abcdef123456", sanitized)
        self.assertIn("[REDACTED]", sanitized)

    def test_strips_lone_surrogates(self):
        sanitized = sanitize_untrusted("boom \ud800 end")
        self.assertNotIn("\ud800", sanitized)
        sanitized.encode("utf-8")  # must not raise

    def test_strips_control_characters(self):
        text = "line1\x1b[31m\x00\x07line2"
        sanitized = sanitize_untrusted(text)
        self.assertNotIn("\x1b", sanitized)
        self.assertNotIn("\x00", sanitized)
        self.assertNotIn("\x07", sanitized)
        self.assertIn("line1", sanitized)

    def test_redacts_long_homogeneous_runs(self):
        # a 500-char blob is secret-shaped by definition: redacted wholesale
        sanitized = sanitize_untrusted("blob=" + "x" * 500)
        self.assertNotIn("x" * 40, sanitized)
        self.assertIn("[REDACTED]", sanitized)

    def test_truncates_long_text(self):
        sanitized = sanitize_untrusted("ab " * 300)
        self.assertEqual(len(sanitized), 120)


class QueueBoundTests(unittest.TestCase):
    def test_queue_is_byte_bounded(self):
        # White-box: a flood of ~1 MiB lines must not grow the queue's
        # memory without limit (entry-count bound alone allowed ~10 GiB).
        from mcpdeadweight import client as client_module

        transport = object.__new__(client_module._StdioTransport)
        transport._lines = __import__("queue").Queue()
        transport._dropped = 0
        transport._queued_bytes = 0
        big = "x" * (1024 * 1024)
        for _ in range(40):  # 40 MiB attempted
            transport._put_line(big)
        queued_bytes = sum(
            len(item[1]) for item in list(transport._lines.queue) if item[1]
        )
        self.assertLessEqual(queued_bytes, client_module.MAX_QUEUE_BYTES + 1024 * 1024)
        self.assertLessEqual(transport._lines.qsize(), client_module.MAX_QUEUE)
        self.assertGreater(transport._dropped, 0)


class WindowsTransportCloseTests(unittest.TestCase):
    def test_windows_close_without_sigkill_uses_terminate_and_kill(self):
        import types
        from unittest import mock
        from mcpdeadweight import client as client_module

        class DummyStream:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        proc = mock.MagicMock()
        proc.poll.return_value = None
        proc.stdin = DummyStream()
        proc.stdout = DummyStream()
        proc.stderr = DummyStream()

        transport = object.__new__(client_module._StdioTransport)
        transport._proc = proc
        transport._pgid = None
        transport._threads = []
        transport._wait = mock.MagicMock(return_value=False)

        win_signal = types.SimpleNamespace(SIGTERM=15)  # no SIGKILL on Windows
        with mock.patch.object(client_module.os, "name", "nt"):
            with mock.patch.object(client_module, "signal", win_signal):
                transport.close()
                transport._signal_group(win_signal.SIGTERM)
                transport._signal_group(None)

        self.assertGreaterEqual(proc.terminate.call_count, 2)
        self.assertGreaterEqual(proc.kill.call_count, 2)
        self.assertTrue(proc.stdin.closed)
        self.assertTrue(proc.stdout.closed)
        self.assertTrue(proc.stderr.closed)


if __name__ == "__main__":
    unittest.main()
