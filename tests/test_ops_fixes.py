"""Tests for the ops fixes: real update check + two-sided key retirement.

Both bugs these cover shipped silently:

- ``check_updates()`` ran ``git fetch --dry-run``, which never updates
  remote-tracking refs, so ``HEAD..@{u}`` could not advance and the System
  page reported "up to date" forever. It must now perform a real fetch and
  report a failed fetch honestly instead of claiming "up to date".
- ``key_service.remove_key()`` documented a dead-key append for HF/NVIDIA
  that never happened (``_dead_file()`` was computed and discarded), so a
  removed HF key could be silently re-imported later.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_ROOT = str(Path(__file__).resolve().parents[1] / "dashboard")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from api.services import key_service, system_service as s  # noqa: E402


def _fake_run(results):
    """_run replacement returning queued (rc, out) per argv-tail."""
    calls = []

    def _run(cmd, timeout=20.0):
        calls.append(cmd)
        return results.pop(0) if results else (0, "")

    return _run, calls


# ---------------------------------------------------------------------------
# check_updates — must fetch for real
# ---------------------------------------------------------------------------

class TestCheckUpdates:
    def test_uses_a_real_fetch_not_dry_run(self):
        run, calls = _fake_run([(0, ""), (0, "3")])  # fetch ok, rev-list 3
        with patch.object(s, "_run", run):
            out = s.check_updates()
        assert "--dry-run" not in " ".join(calls[0])
        assert "fetch" in calls[0]
        assert out["available"] is True
        assert out["behind"] == 3

    def test_reports_behind_count_and_up_to_date(self):
        run, _ = _fake_run([(0, ""), (0, "0")])
        with patch.object(s, "_run", run):
            out = s.check_updates()
        assert out["available"] is False
        assert out["behind"] == 0
        assert out["detail"] == "up to date"

    def test_failed_fetch_is_not_reported_as_up_to_date(self):
        """Offline must not read as 'up to date' — that is the lie the old
        --dry-run implementation told by construction."""
        run, _ = _fake_run([(1, "Could not resolve host"), (0, "5")])
        with patch.object(s, "_run", run):
            out = s.check_updates()
        assert "fetch failed" in out["detail"]
        # last-known count is still reported, not silently zeroed
        assert out["behind"] == 5
        assert out["available"] is True

    def test_unconfigured_upstream_does_not_crash(self):
        run, _ = _fake_run([(1, "no remote"), (128, "fatal: no upstream")])
        with patch.object(s, "_run", run):
            out = s.check_updates()
        assert out["behind"] == 0
        assert out["detail"]


# ---------------------------------------------------------------------------
# remove_key — two-sided retirement for HF/NVIDIA
# ---------------------------------------------------------------------------

class TestRemoveKeyDeadFile:
    def _cfg(self, provider, key_file, dead_file):
        return SimpleNamespace(
            PROVIDER=provider, KEY_FILE=str(key_file),
            HF_DEAD_KEYS_FILE=str(dead_file),
            NV_DEAD_KEYS_FILE=str(dead_file),
            get_key_prefix=lambda: "hf_" if provider == "huggingface" else "sk-",
        )

    def test_hf_removal_appends_to_dead_file(self, tmp_path):
        kf = tmp_path / "hf_keys.txt"
        dead = tmp_path / "dead_hf.txt"
        kf.write_text("hf_aaa\nhf_bbb\n", encoding="utf-8")
        cfg = self._cfg("huggingface", kf, dead)
        with patch.object(key_service, "_proxy_config", lambda: cfg), \
             patch.object(key_service, "_key_file", lambda: kf):
            assert key_service.remove_key(
                key_service.fingerprint("hf_aaa")) is True
        assert kf.read_text() == "hf_bbb\n"
        # the retired key lands in the dead file so a re-import is filtered
        assert dead.read_text().strip() == "hf_aaa"
        assert stat.S_IMODE(dead.stat().st_mode) & 0o077 == 0

    def test_dead_append_is_idempotent(self, tmp_path):
        kf = tmp_path / "hf_keys.txt"
        dead = tmp_path / "dead_hf.txt"
        kf.write_text("hf_aaa\n", encoding="utf-8")
        dead.write_text("hf_aaa\n", encoding="utf-8")
        cfg = self._cfg("huggingface", kf, dead)
        with patch.object(key_service, "_proxy_config", lambda: cfg), \
             patch.object(key_service, "_key_file", lambda: kf):
            key_service.remove_key(key_service.fingerprint("hf_aaa"))
        assert dead.read_text() == "hf_aaa\n"  # no duplicate line

    def test_openrouter_removal_has_no_dead_file(self, tmp_path):
        """OpenRouter's dead_keys_file aliases the key file — appending there
        would resurrect the removed key, so the append must be skipped."""
        kf = tmp_path / "keys.txt"
        kf.write_text("sk-or-v1-aaa\n", encoding="utf-8")
        cfg = self._cfg("openrouter", kf, kf)  # dead file == key file
        with patch.object(key_service, "_proxy_config", lambda: cfg), \
             patch.object(key_service, "_key_file", lambda: kf):
            assert key_service.remove_key(
                key_service.fingerprint("sk-or-v1-aaa")) is True
        # nothing appended back into the key file
        assert kf.read_text() == ""

    def test_nvidia_removal_appends_to_dead_file(self, tmp_path):
        kf = tmp_path / "keys.txt"
        dead = tmp_path / "dead_nv.txt"
        kf.write_text("nvapi-xxx\n", encoding="utf-8")
        cfg = self._cfg("nvidia", kf, dead)
        with patch.object(key_service, "_proxy_config", lambda: cfg), \
             patch.object(key_service, "_key_file", lambda: kf):
            key_service.remove_key(key_service.fingerprint("nvapi-xxx"))
        assert dead.read_text().strip() == "nvapi-xxx"