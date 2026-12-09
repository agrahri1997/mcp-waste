"""End-to-end CLI tests: demo, static-vs-probe modes, gates, and error paths."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"


def run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    # Isolate the CLI from this machine's real MCP configs and Claude sessions.
    env["HOME"] = tempfile.mkdtemp(prefix="mcpdw-home-")
    env["USERPROFILE"] = env["HOME"]
    env["APPDATA"] = str(Path(env["HOME"]) / "appdata")
    return subprocess.run(
        [sys.executable, "-m", "mcpdeadweight"] + list(args),
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO),
        timeout=180,
    )


class CliDemoTests(unittest.TestCase):
    def test_demo_json(self):
        proc = run_cli("--demo", "--format", "json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("probing 1 configured server(s)", proc.stderr)
        audit = json.loads(proc.stdout)
        self.assertEqual(audit["tool"], "mcp-waste")
        self.assertEqual(audit["version"], "0.2.1")
        self.assertEqual(audit["servers"][0]["name"], "github")
        self.assertEqual(audit["totals"]["tools"], 3)  # eager only
        self.assertGreater(audit["totals"]["deferred_tokens"], 0)
        self.assertTrue(audit["usage"]["available"])
        dead = {row["name"] for row in audit["findings"]["not_observed"]}
        self.assertEqual(dead, {"get_workflow_run_logs"})
        deferred = {row["name"] for row in audit["findings"]["deferred"]}
        self.assertEqual(deferred, {"get_status"})
        self.assertIn("confidence", audit["usage"])
        self.assertNotIn("budget", audit)

    def test_demo_text(self):
        proc = run_cli("--demo")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Not observed — available but not called", proc.stdout)
        self.assertIn("confidence:", proc.stdout)
        self.assertIn("get_workflow_run_logs", proc.stdout)
        self.assertIn("Deferred tools", proc.stdout)
        self.assertIn("TOTAL:", proc.stdout)
        self.assertIn("confirm over a longer observation window", proc.stdout)

    def test_demo_markdown(self):
        proc = run_cli("--demo", "--format", "markdown")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("## Per-server weight", proc.stdout)
        self.assertIn("## Not observed", proc.stdout)
        self.assertIn("## Deferred tools", proc.stdout)

    def test_demo_budget_exceeded(self):
        proc = run_cli("--demo", "--budget", "1")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("budget exceeded", proc.stderr)

    def test_demo_budget_ok(self):
        proc = run_cli("--demo", "--budget", "100000000")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("BUDGET:", proc.stdout)

    def test_demo_ignores_other_flags_with_notice(self):
        proc = run_cli("--demo", "--config", "examples/mcp.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--demo ignores --config", proc.stderr)

    def test_demo_output_file_is_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.md"
            proc = run_cli("--demo", "--format", "markdown", "--output", str(out))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.exists())
            content = out.read_text(encoding="utf-8")
            self.assertIn("## Not observed", content)
            if os.name == "posix":
                mode = out.stat().st_mode & 0o777
                self.assertEqual(mode, 0o600, "report file must be owner-only (0o600)")

    def test_demo_deterministic(self):
        one = run_cli("--demo", "--format", "json")
        two = run_cli("--demo", "--format", "json")
        self.assertEqual(one.returncode, two.returncode)
        a, b = json.loads(one.stdout), json.loads(two.stdout)
        for audit in (a, b):
            for server in audit["servers"]:
                server["elapsed_ms"] = None
        self.assertEqual(a, b)

    def test_version(self):
        proc = run_cli("--version")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("mcp-waste 0.2.1", proc.stdout)

    def test_module_cli_entrypoint_version(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run(
            [sys.executable, "-m", "mcpdeadweight.cli", "--version"],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(REPO),
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("mcp-waste 0.2.1", proc.stdout)


class CliStaticVsProbeTests(unittest.TestCase):
    EXAMPLE_ARGS = [
        "--config",
        "examples/mcp.json",
        "--sessions",
        "examples/generic-usage.jsonl",
        "--usage-format",
        "generic",
    ]

    def test_static_by_default_starts_nothing(self):
        proc = run_cli(*self.EXAMPLE_ARGS)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("probing", proc.stderr)  # nothing was spawned
        self.assertIn("Not probed", proc.stdout)
        self.assertIn("pass --probe to measure", proc.stdout)
        # the disabled entry must be absent entirely
        self.assertNotIn("lazy-helper", proc.stdout)

    def test_probe_measures(self):
        cfg_data = json.loads((REPO / "examples" / "mcp.json").read_text(encoding="utf-8"))
        for entry in cfg_data.get("mcpServers", {}).values():
            if entry.get("command") == "python3":
                entry["command"] = sys.executable
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "mcp.json"
            cfg_path.write_text(json.dumps(cfg_data), encoding="utf-8")
            proc = run_cli(
                "--config",
                str(cfg_path),
                "--sessions",
                "examples/generic-usage.jsonl",
                "--usage-format",
                "generic",
                "--probe",
                "--format",
                "json",
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("probing 1 configured server(s)", proc.stderr)
        audit = json.loads(proc.stdout)
        self.assertEqual(audit["totals"]["reachable"], 1)
        self.assertEqual(audit["totals"]["tools"], 3)
        self.assertGreater(audit["totals"]["tokens"], 0)
        dead = {row["name"] for row in audit["findings"]["not_observed"]}
        self.assertEqual(dead, {"get_workflow_run_logs"})

    def test_usage_evidence_in_static_mode(self):
        proc = run_cli(*self.EXAMPLE_ARGS, "--format", "json")
        audit = json.loads(proc.stdout)
        demo_server = audit["servers"][0]
        self.assertEqual(demo_server["total_calls"], 5)
        self.assertEqual(audit["usage"]["total_mcp_calls"], 5)


class CliErrorTests(unittest.TestCase):
    def test_no_discover_requires_config(self):
        proc = run_cli("--no-discover")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--no-discover", proc.stderr)

    def test_missing_config_is_fatal(self):
        proc = run_cli("--config", "/nonexistent/path.json")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("no MCP servers found", proc.stderr)

    def test_negative_since_days_rejected(self):
        proc = run_cli("--demo", "--since-days", "-1")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("must be >= 0", proc.stderr)

    def test_no_servers_found_lists_checked_locations_and_demo_hint(self):
        with tempfile.TemporaryDirectory() as empty_cwd, tempfile.TemporaryDirectory() as home:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
            env["HOME"] = home
            env["USERPROFILE"] = home
            env.pop("APPDATA", None)
            proc = subprocess.run(
                [sys.executable, "-m", "mcpdeadweight"],
                capture_output=True,
                text=True,
                env=env,
                cwd=empty_cwd,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("no MCP servers found", proc.stderr)
            self.assertIn("checked locations:", proc.stderr)
            self.assertIn("mcp-waste --demo", proc.stderr)
            self.assertIn("mcp-waste --config", proc.stderr)


if __name__ == "__main__":
    unittest.main()
