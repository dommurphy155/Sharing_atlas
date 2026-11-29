"""Startup launcher safety tests (standard-library unittest)."""
from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from setup.startup_launcher import (
    _require_loopback_listener,
    build_launch_env,
    parse_proc_tcp_listeners,
)


class StartupLauncherEnvironmentTests(unittest.TestCase):
    def test_defaults_bind_both_services_to_loopback(self):
        with TemporaryDirectory() as temp:
            env = build_launch_env(Path(temp), {})

        self.assertEqual(env["LISTEN_HOST"], "127.0.0.1")
        self.assertEqual(env["DASHBOARD_HOST"], "127.0.0.1")
        self.assertEqual(env["SYSTEM_PROMPT_OVERRIDE_ENABLED"], "0")
        self.assertEqual(env["FORCE_DEFAULT_MODEL"], "0")

    def test_env_file_is_parsed_as_data_not_executed(self):
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            marker = repo / "should-not-exist"
            (repo / ".env").write_text(
                f"LISTEN_PORT='8788'\nVALUE=$(touch {marker})\n# comment\n",
                encoding="utf-8",
            )

            env = build_launch_env(repo, {})

            self.assertEqual(env["LISTEN_PORT"], "8788")
            self.assertEqual(env["VALUE"], f"$(touch {marker})")
            self.assertFalse(marker.exists())

    def test_explicit_non_loopback_proxy_bind_is_refused(self):
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / ".env").write_text("LISTEN_HOST=0.0.0.0\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "127.0.0.1"):
                build_launch_env(repo, {})

    def test_shell_environment_overrides_env_file(self):
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / ".env").write_text("LISTEN_PORT=8788\n", encoding="utf-8")

            env = build_launch_env(repo, {"LISTEN_PORT": "8799"})

        self.assertEqual(env["LISTEN_PORT"], "8799")

    def test_proc_tcp_listener_parser_distinguishes_loopback_from_wildcard(self):
        lines = [
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode",
            "   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000 1000 0 1",
            "   1: 00000000:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000 1000 0 2",
            "   2: 0100007F:1F90 0100007F:0001 01 00000000:00000000 00:00000000 00000000 1000 0 3",
        ]

        self.assertEqual(parse_proc_tcp_listeners(lines, 8080), ["127.0.0.1", "0.0.0.0"])

    def test_non_loopback_dashboard_bind_is_refused(self):
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / ".env").write_text("DASHBOARD_HOST=0.0.0.0\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "DASHBOARD_HOST"):
                build_launch_env(repo, {})

    def test_require_loopback_listener_accepts_loopback(self):
        with patch("setup.startup_launcher._listener_addresses", return_value=["127.0.0.1"]):
            _require_loopback_listener(8788, "test")

    def test_require_loopback_listener_rejects_wildcard(self):
        with patch("setup.startup_launcher._listener_addresses", return_value=["0.0.0.0"]):
            with self.assertRaisesRegex(RuntimeError, "not loopback-only"):
                _require_loopback_listener(8788, "test")

    def test_require_loopback_listener_rejects_mixed(self):
        with patch("setup.startup_launcher._listener_addresses", return_value=["127.0.0.1", "0.0.0.0"]):
            with self.assertRaisesRegex(RuntimeError, "not loopback-only"):
                _require_loopback_listener(8788, "test")

    def test_startup_wrappers_exist_and_posix_launcher_is_executable(self):
        repo = Path(__file__).resolve().parents[1]
        shell_launcher = repo / "start-atlas.sh"
        powershell_launcher = repo / "start-atlas.ps1"

        self.assertTrue(shell_launcher.is_file())
        self.assertTrue(powershell_launcher.is_file())
        self.assertTrue(shell_launcher.stat().st_mode & 0o111)

    def test_non_loopback_dashboard_bind_is_refused(self):
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            (repo / ".env").write_text("DASHBOARD_HOST=0.0.0.0\n", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "DASHBOARD_HOST"):
                build_launch_env(repo, {})


if __name__ == "__main__":
    unittest.main()
