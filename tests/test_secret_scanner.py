"""Tests for the repository secret/path scanner."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

SCANNER_PATH = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "scan_secrets.py"
_spec = importlib.util.spec_from_file_location("scan_secrets", SCANNER_PATH)
assert _spec is not None and _spec.loader is not None
scanner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scanner)


def test_scanner_does_not_flag_its_own_pattern_definitions():
    assert scanner.scan_file(str(SCANNER_PATH)) == []


def test_separator_and_long_test_name_are_not_high_entropy(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text(
        "# ------------------------------------------------------------\n"
        "def test_correct_password_forwards_the_clear_request(): pass\n",
        encoding="utf-8",
    )

    findings = scanner.scan_file(str(sample))

    assert not any(name == "High-entropy string (possible secret)" for name, _, _ in findings)
    assert not any(name == "Password" for name, _, _ in findings)


def test_high_entropy_token_is_reported(tmp_path):
    candidate = "Kx9F2pQ7vN4zR8wA1cD6hJ3mT5yB0gL2sE9iU4oP7aC1dF6"
    sample = tmp_path / "sample.py"
    sample.write_text(candidate, encoding="utf-8")

    findings = scanner.scan_file(str(sample))

    assert any(name == "High-entropy string (possible secret)" for name, _, _ in findings)


def test_pre_push_scans_the_remote_ref_from_hook_input():
    local_sha = "a" * 40
    remote_sha = "b" * 40
    hook_input = f"refs/heads/local {local_sha} refs/heads/feature {remote_sha}\n"
    result = CompletedProcess(args=[], returncode=0, stdout="proxy/main.py\n", stderr="")

    with patch.object(scanner.sys, "stdin") as stdin, patch.object(scanner.subprocess, "run", return_value=result) as run:
        stdin.isatty.return_value = False
        stdin.read.return_value = hook_input
        files = scanner.get_pushed_files()

    assert files == ["proxy/main.py"]
    run.assert_called_once_with(
        ["git", "diff", "--name-only", f"{remote_sha}...{local_sha}"],
        capture_output=True,
        text=True,
        check=True,
    )
