"""Tests voor de System page's health checks and proxy liveness reporting.

These exist because every bug they cover shipped silently: the health checks
were only exercised by loading the page by hand, so a wrong JSON shape or a
missing provider stayed green in the file and red in production.

``proxy_client``, ``runtime_service`` and ``_proxy_config`` are imported
function-locally inside system_service (partly to keep the dashboard's import
weight low), so the patches target the source modules, not attributes of
system_service.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

_ROOT = str(Path(__file__).resolve().parents[1] / "dashboard")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from api.services import config_service  # noqa: E402
from api.services import proxy_client  # noqa: E402
from api.services import runtime_service  # noqa: E402
from api.services import system_service as s  # noqa: E402


def _prov(key_file: str, dead_keys_file: str):
    """A provider entry with proxy.config's ProviderConfig shape."""
    return type("P", (), {"key_file": key_file, "dead_keys_file": dead_keys_file})()


class TestKeyPoolHealthAggregation:
    """/health/keys nests each provider's summary; the check must read it there."""

    def test_reads_summary_from_each_provider_not_top_level(self):
        """Regression: a top-level kh.get('summary') is always {} -> 0/0 forever."""
        shape = {
            "status": "ok",
            "providers": {
                "openrouter": {"summary": {"total": 4, "healthy": 4}},
                "huggingface": {"summary": {"total": 1, "healthy": 1}},
                "nvidia": {"summary": {"total": 1, "healthy": 0}},
            },
        }
        with patch.object(proxy_client, "key_health", return_value=shape), \
             patch.object(proxy_client, "health", return_value={"status": "ok"}):
            checks = {c["name"]: c for c in s.health_checks()["checks"]}
        assert checks["keypool has healthy keys"]["ok"] is True
        # Healthy sums across providers; total does too.
        assert checks["keypool has healthy keys"]["detail"] == "5/6 healthy"

    def test_zero_healthy_is_a_failure_not_a_zero(self):
        shape = {
            "status": "ok",
            "providers": {"openrouter": {"summary": {"total": 4, "healthy": 0}}},
        }
        with patch.object(proxy_client, "key_health", return_value=shape), \
             patch.object(proxy_client, "health", return_value={"status": "ok"}):
            checks = {c["name"]: c for c in s.health_checks()["checks"]}
        assert checks["keypool has healthy keys"]["ok"] is False

    def test_unreachable_proxy_reports_zero_not_a_crash(self):
        with patch.object(proxy_client, "key_health", return_value=None), \
             patch.object(proxy_client, "health", return_value=None):
            checks = {c["name"]: c for c in s.health_checks()["checks"]}
        # The keypool check must still answer when the proxy is gone, or the
        # whole /diagnostics payload 500s and the page dies with it.
        assert checks["keypool has healthy keys"]["ok"] is False
        assert "0/0" in checks["keypool has healthy keys"]["detail"]
        assert checks["proxy reachable"]["ok"] is False

    def test_empty_providers_dict_is_not_a_crash(self):
        with patch.object(proxy_client, "key_health", return_value={"providers": {}}), \
             patch.object(proxy_client, "health", return_value={"status": "ok"}):
            checks = {c["name"]: c for c in s.health_checks()["checks"]}
        assert checks["keypool has healthy keys"]["detail"] == "0/0 healthy"


class TestCriticalFilesCoversEveryProvider:
    """An inactive provider's keys are the same secret as the active one's."""

    def test_lists_all_three_provider_key_files(self, tmp_path):
        """Regression: only the ACTIVE provider's key file was checked."""
        cfg_paths = {
            "openrouter": tmp_path / "or_keys.txt",
            "huggingface": tmp_path / "hf_keys.txt",
            "nvidia": tmp_path / "nv_keys.txt",
        }
        for p in cfg_paths.values():
            p.write_text("k\n", encoding="utf-8")

        class _Cfg:
            KEY_FILE = str(cfg_paths["openrouter"])
            # proxy.config's registry is a name -> ProviderConfig mapping.
            PROVIDERS = {
                "openrouter": _prov(str(cfg_paths["openrouter"]), ""),
                "huggingface": _prov(str(cfg_paths["huggingface"]),
                                     str(tmp_path / "dead_hf.txt")),
                "nvidia": _prov(str(cfg_paths["nvidia"]),
                                str(tmp_path / "dead_nv.txt")),
            }

        with patch.object(config_service, "_proxy_config", lambda: _Cfg()), \
             patch.object(s, "_key_file", lambda: cfg_paths["openrouter"]):
            found = {Path(p).name for p in s._critical_files()}

        assert {"or_keys.txt", "hf_keys.txt", "nv_keys.txt"} <= found
        # dead-key files are credentials too.
        assert {"dead_hf.txt", "dead_nv.txt"} <= found

    def test_deduplicates_aliased_paths(self, tmp_path):
        """dead_keys_file may alias key_file; a repeat must not double-count."""
        kf = tmp_path / "or_keys.txt"
        kf.write_text("k\n", encoding="utf-8")

        class _Cfg:
            KEY_FILE = str(kf)
            PROVIDERS = {"openrouter": _prov(str(kf), str(kf))}

        with patch.object(config_service, "_proxy_config", lambda: _Cfg()), \
             patch.object(s, "_key_file", lambda: kf):
            files = s._critical_files()
        assert len(files) == len({str(p) for p in files})

    def test_falls_back_to_active_file_when_proxy_config_unreadable(self, tmp_path):
        """A broken proxy.config must degrade, not break the whole health check."""
        kf = tmp_path / "or_keys.txt"
        kf.write_text("k\n", encoding="utf-8")
        with patch.object(config_service, "_proxy_config",
                          side_effect=ImportError("broken")), \
             patch.object(s, "_key_file", lambda: kf):
            files = s._critical_files()
        assert str(kf) in {str(p) for p in files}

    def test_group_readable_key_file_fails_the_check(self, tmp_path):
        kf = tmp_path / "or_keys.txt"
        kf.write_text("k\n", encoding="utf-8")
        os.chmod(kf, 0o664)

        class _Cfg:
            KEY_FILE = str(kf)
            PROVIDERS = {"openrouter": _prov(str(kf), "")}

        with patch.object(config_service, "_proxy_config", lambda: _Cfg()), \
             patch.object(s, "_key_file", lambda: kf):
            ok = s._perms_ok()
            detail = s._perms_detail()
        assert ok is False
        assert "or_keys.txt=0o664" in detail

    def test_owner_only_key_file_passes(self, tmp_path):
        kf = tmp_path / "or_keys.txt"
        kf.write_text("k\n", encoding="utf-8")
        os.chmod(kf, 0o600)

        class _Cfg:
            KEY_FILE = str(kf)
            PROVIDERS = {"openrouter": _prov(str(kf), "")}

        with patch.object(config_service, "_proxy_config", lambda: _Cfg()), \
             patch.object(s, "_key_file", lambda: kf):
            assert s._perms_ok() is True
        assert s._perms_detail() == "all 0600"


class TestProxyUnitStatusLiveness:
    """A live-but-unmanaged proxy must not be reported as inactive."""

    def _runtime(self, running=False, mode="systemd --user",
                 session="atlas-proxy.service"):
        return {"running": running, "message": "active" if running else "inactive",
                "mode": mode, "session": session}

    def test_systemd_active_is_authoritative(self):
        with patch.object(runtime_service, "status",
                          return_value=self._runtime(running=True)), \
             patch.object(s, "unit_status",
                          return_value={"active": "active", "sub": "running"}):
            st = s.proxy_unit_status()
        assert st["supervisor"] == "systemd"
        assert st["active"] == "active"

    def test_runtime_running_reports_active(self):
        with patch.object(runtime_service, "status",
                          return_value=self._runtime(running=True)), \
             patch.object(s, "unit_status", return_value={"active": "inactive"}):
            st = s.proxy_unit_status()
        assert st["active"] == "active"
        assert st["supervisor"] == "systemd --user"

    def test_unmanaged_but_reachable_is_active_not_inactive(self):
        """Regression: the runtime layer only recognises systemd, so a bare
        process read as inactive while answering /health - a red badge on a
        live proxy."""
        with patch.object(runtime_service, "status",
                          return_value=self._runtime(running=False)), \
             patch.object(s, "unit_status", return_value={"active": "inactive"}), \
             patch.object(proxy_client, "health", return_value={"status": "ok"}):
            st = s.proxy_unit_status()
        assert st["active"] == "active"
        assert st["reachable"] is True
        assert st["supervisor"] == "unmanaged"
        assert "unmanaged" in st["sub"].lower()

    def test_truly_down_is_inactive(self):
        with patch.object(runtime_service, "status",
                          return_value=self._runtime(running=False)), \
             patch.object(s, "unit_status", return_value={"active": "inactive"}), \
             patch.object(proxy_client, "health", return_value=None):
            st = s.proxy_unit_status()
        assert st["active"] == "inactive"
        assert st["reachable"] is False
        assert st["supervisor"] == "systemd --user"


class TestAggregateHealth:
    def test_all_green(self):
        with patch.object(proxy_client, "health", return_value={"status": "ok"}), \
             patch.object(proxy_client, "key_health",
                          return_value={"providers": {"openrouter":
                                                      {"summary": {"total": 1, "healthy": 1}}}}):
            hc = s.health_checks()
        assert hc["ok"] is True

    def test_one_failure_pulls_the_whole_aggregate_down(self):
        with patch.object(proxy_client, "health", return_value={"status": "ok"}), \
             patch.object(proxy_client, "key_health",
                          return_value={"providers": {"openrouter":
                                                      {"summary": {"total": 1, "healthy": 0}}}}):
            hc = s.health_checks()
        assert hc["ok"] is False
        failed = [c["name"] for c in hc["checks"] if not c["ok"]]
        assert "keypool has healthy keys" in failed