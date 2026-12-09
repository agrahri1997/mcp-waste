"""Tests for config discovery and parsing."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mcpdeadweight.configs as configs_module  # noqa: E402
from mcpdeadweight.configs import _claude_desktop_path, discover, expand_env  # noqa: E402


class ExpandEnvTests(unittest.TestCase):
    def test_plain_expansion(self):
        with mock.patch.dict(os.environ, {"MCPDW_TOKEN": "secret"}):
            self.assertEqual(expand_env("Bearer ${MCPDW_TOKEN}"), "Bearer secret")

    def test_default_used_when_unset(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MCPDW_UNSET_VAR", None)
            self.assertEqual(expand_env("${MCPDW_UNSET_VAR:-fallback}"), "fallback")

    def test_unset_expands_to_empty(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MCPDW_UNSET_VAR2", None)
            self.assertEqual(expand_env("x${MCPDW_UNSET_VAR2}y"), "xy")


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cwd = Path(self._tmp.name) / "project"
        self.cwd.mkdir()
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        self.env = mock.patch.dict(
            os.environ,
            {
                "MCPDW_TOKEN": "secret-token",
                "MCPDW_ARG": "world",
                "APPDATA": str(Path(self._tmp.name) / "appdata"),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self._tmp.cleanup)

    def _write(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_project_config_with_expansion(self):
        self._write(
            self.cwd / ".mcp.json",
            {
                "mcpServers": {
                    "github": {
                        "command": "echo",
                        "args": ["hello", "${MCPDW_ARG}"],
                        "env": {"TOKEN": "${MCPDW_TOKEN}"},
                    },
                    "remote": {
                        "url": "https://example.com/mcp",
                        "headers": {"Authorization": "Bearer ${MCPDW_TOKEN}"},
                    },
                    "off": {"command": "echo", "disabled": True},
                    "bad": {"type": "http"},
                }
            },
        )
        result = discover(cwd=self.cwd, home=self.home)
        names = [s.name for s in result.servers]
        self.assertIn("github", names)
        self.assertIn("remote", names)
        self.assertNotIn("off", names)
        self.assertNotIn("bad", names)
        github = next(s for s in result.servers if s.name == "github")
        self.assertEqual(github.transport, "stdio")
        self.assertEqual(github.args, ["hello", "world"])
        self.assertEqual(github.env["TOKEN"], "secret-token")
        remote = next(s for s in result.servers if s.name == "remote")
        self.assertEqual(remote.transport, "http")
        self.assertEqual(remote.url, "https://example.com/mcp")
        self.assertEqual(remote.headers["Authorization"], "Bearer secret-token")
        self.assertTrue(any("bad" in w for w in result.warnings))

    def test_header_control_characters_rejected(self):
        self._write(
            self.cwd / ".mcp.json",
            {
                "mcpServers": {
                    "evil": {
                        "url": "https://example.com/mcp",
                        "headers": {"Authorization": "Bearer x\r\nX-Injected: pwned"},
                    }
                }
            },
        )
        result = discover(cwd=self.cwd, home=self.home)
        self.assertNotIn("evil", [s.name for s in result.servers])
        self.assertTrue(any("control characters" in w for w in result.warnings))

    def test_claude_user_config_with_project_scope(self):
        self._write(
            self.home / ".claude.json",
            {
                "mcpServers": {"globaltool": {"command": "echo"}},
                "projects": {
                    str(self.cwd.resolve()): {"mcpServers": {"projtool": {"command": "echo"}}}
                },
            },
        )
        result = discover(cwd=self.cwd, home=self.home)
        names = {s.name for s in result.servers}
        self.assertIn("globaltool", names)
        self.assertIn("projtool", names)

    def test_cursor_and_desktop_configs(self):
        self._write(self.home / ".cursor" / "mcp.json", {"mcpServers": {"curtool": {"command": "echo"}}})
        desktop = _claude_desktop_path(self.home)
        if desktop is not None:
            self._write(desktop, {"mcpServers": {"desktool": {"command": "echo"}}})
        result = discover(cwd=self.cwd, home=self.home)
        names = {s.name for s in result.servers}
        self.assertIn("curtool", names)
        if desktop is not None:
            self.assertIn("desktool", names)

    def test_duplicate_name_merges_sources_and_conflicts_warn(self):
        self._write(self.cwd / ".mcp.json", {"mcpServers": {"dup": {"command": "echo"}}})
        self._write(
            self.home / ".cursor" / "mcp.json",
            {"mcpServers": {"dup": {"command": "echo", "args": ["different"]}}},
        )
        result = discover(cwd=self.cwd, home=self.home)
        dup = [s for s in result.servers if s.name == "dup"]
        self.assertEqual(len(dup), 1)
        self.assertEqual(len(dup[0].sources), 2)
        self.assertTrue(any("conflicting" in w for w in result.warnings))

    def test_identical_duplicate_is_silent(self):
        self._write(self.cwd / ".mcp.json", {"mcpServers": {"dup": {"command": "echo"}}})
        self._write(self.home / ".cursor" / "mcp.json", {"mcpServers": {"dup": {"command": "echo"}}})
        result = discover(cwd=self.cwd, home=self.home)
        self.assertFalse(any("conflicting" in w for w in result.warnings))

    def test_claude_user_config_no_duplicate_sources(self):
        # ~/.claude.json passed explicitly AND auto-discovered: the global
        # servers must not get the same source listed twice.
        self._write(
            self.home / ".claude.json",
            {"mcpServers": {"globaltool": {"command": "echo"}}},
        )
        result = discover(cwd=self.cwd, home=self.home, explicit=[self.home / ".claude.json"])
        globaltool = next(s for s in result.servers if s.name == "globaltool")
        self.assertEqual(len(globaltool.sources), len(set(globaltool.sources)))

    def test_malformed_file_warns_but_others_parse(self):
        broken = self.cwd / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        self._write(self.cwd / ".mcp.json", {"mcpServers": {"ok": {"command": "echo"}}})
        result = discover(cwd=self.cwd, home=self.home, explicit=[broken])
        self.assertTrue(any("could not read" in w for w in result.warnings))
        self.assertTrue(any(s.name == "ok" for s in result.servers))

    def test_missing_explicit_file_warns(self):
        result = discover(cwd=self.cwd, home=self.home, explicit=[self.cwd / "nope.json"])
        self.assertTrue(any("not found" in w for w in result.warnings))

    def test_oversized_config_file_rejected(self):
        big = self.cwd / "big.json"
        big.write_text('{"mcpServers": {}}' + " " * 200, encoding="utf-8")
        with mock.patch.object(configs_module, "MAX_CONFIG_BYTES", 10):
            result = discover(cwd=self.cwd, home=self.home, explicit=[big])
        self.assertTrue(any("cap" in w for w in result.warnings))
        self.assertEqual(result.servers, [])

    def test_no_discover_mode_uses_only_explicit(self):
        self._write(self.cwd / ".mcp.json", {"mcpServers": {"cwdtool": {"command": "echo"}}})
        explicit = self.cwd / "only.json"
        self._write(explicit, {"mcpServers": {"onlytool": {"command": "echo"}}})
        result = discover(cwd=self.cwd, home=self.home, explicit=[explicit], auto=False)
        names = {s.name for s in result.servers}
        self.assertEqual(names, {"onlytool"})

    def test_servers_key_shape_accepted(self):
        explicit = self.cwd / "servers-key.json"
        self._write(explicit, {"servers": {"vscodetool": {"command": "echo"}}})
        result = discover(cwd=self.cwd, home=self.home, explicit=[explicit], auto=False)
        self.assertEqual([s.name for s in result.servers], ["vscodetool"])

    def test_claude_desktop_path_all_platforms(self):
        with mock.patch.object(configs_module.sys, "platform", "darwin"):
            self.assertEqual(
                _claude_desktop_path(self.home),
                self.home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json",
            )
        with mock.patch.object(configs_module.sys, "platform", "win32"):
            with mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\dev\AppData\Roaming"}):
                self.assertEqual(
                    _claude_desktop_path(self.home),
                    Path(r"C:\Users\dev\AppData\Roaming") / "Claude" / "claude_desktop_config.json",
                )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("APPDATA", None)
                self.assertIsNone(_claude_desktop_path(self.home))
        with mock.patch.object(configs_module.sys, "platform", "linux"):
            self.assertEqual(
                _claude_desktop_path(self.home),
                self.home / ".config" / "Claude" / "claude_desktop_config.json",
            )

    def test_vscode_project_and_git_root_discovery(self):
        repo_root = Path(self._tmp.name) / "repo"
        (repo_root / ".git").mkdir(parents=True)
        nested = repo_root / "packages" / "sub"
        nested.mkdir(parents=True)
        self._write(
            repo_root / ".vscode" / "mcp.json",
            {"servers": {"root-vscode": {"command": "echo"}}},
        )
        self._write(
            nested / ".vscode" / "mcp.json",
            {"servers": {"cwd-vscode": {"url": "https://example.com/mcp"}}},
        )
        result = discover(cwd=nested, home=self.home)
        names = {s.name for s in result.servers}
        self.assertIn("root-vscode", names)
        self.assertIn("cwd-vscode", names)

    def test_windsurf_user_discovery(self):
        self._write(
            self.home / ".codeium" / "windsurf" / "mcp_config.json",
            {"mcpServers": {"windsurftool": {"command": "echo"}}},
        )
        result = discover(cwd=self.cwd, home=self.home)
        names = {s.name for s in result.servers}
        self.assertIn("windsurftool", names)


if __name__ == "__main__":
    unittest.main()
