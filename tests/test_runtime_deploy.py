"""Tests for runtime/repo-root/deploy-unit regressions.

The suite verifies that runtime detection only reports installed units, repo
root discovery checks actual markers, and generated units preserve feature
flags while writing only to an explicit temporary destination.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "atlas"))

from bin import runtime as rt  # noqa: E402


class TestUserUnitLoaded:
    """is-active antwoordt 'inactive' voor zowel gestopt als niet-bestaand."""

    def _systemctl(self, stdout, returncode=0):
        def _run(cmd, **kw):
            return type("P", (), {"returncode": returncode, "stdout": stdout})()
        return _run

    def test_known_unit_is_detected(self):
        out = "UNIT FILE STATE PRESET\natlas-proxy.service enabled enabled\n"
        with patch.object(rt.subprocess, "run",
                          self._systemctl(out)):
            assert rt._user_unit_loaded("/usr/bin/systemctl", "atlas-proxy.service")

    def test_unknown_unit_is_not_detected(self):
        # Dit is de echte output voor een unit die NOOIT is geïnstalleerd.
        out = "UNIT FILE STATE PRESET\n0 unit files listed.\n"
        with patch.object(rt.subprocess, "run",
                          self._systemctl(out)):
            assert not rt._user_unit_loaded("/usr/bin/systemctl", "atlas-proxy.service")

    def test_empty_output_is_not_detected(self):
        with patch.object(rt.subprocess, "run", self._systemctl("")):
            assert not rt._user_unit_loaded("/usr/bin/systemctl", "atlas-proxy.service")

    def test_failed_call_is_not_detected(self):
        with patch.object(rt.subprocess, "run",
                          self._systemctl("boom", returncode=1)):
            assert not rt._user_unit_loaded("/usr/bin/systemctl", "atlas-proxy.service")


class TestSystemdDetectionHonesty:
    """Een gezonde user bus maakt nog geen werkende systemd-user runtime."""

    def _env(self, has_user_systemd):
        return rt.RuntimeEnv(
            os="linux", is_root=False, sudo_works=True, has_systemctl=True,
            systemd_pid1=True, has_user_systemd=has_user_systemd,
            has_loginctl=True, tmux_bin=None, has_nohup=True,
        )

    def test_missing_unit_makes_modes_fall_through_to_nohup(self):
        with patch.object(rt, "detect_env",
                          lambda *a, **k: self._env(has_user_systemd=False)), \
             patch.object(rt, "_mode_usable", lambda *a, **k: False):
            env = self._env(False)
            modes = rt._candidate_modes(env)
        assert "systemd-user" not in modes
        assert "nohup" in modes

    def test_present_unit_offers_systemd_user(self):
        with patch.object(rt, "detect_env",
                          lambda *a, **k: self._env(has_user_systemd=True)):
            env = self._env(True)
            assert rt._candidate_modes(env)[0] == "systemd-user"

    def test_detect_env_accepts_the_service_name(self):
        # De oude handtekek was detect_env(); zonder de naam kan de unit-check
        # niet weten WELKE unit hij nodig heeft.
        import inspect
        assert "service_name" in inspect.signature(rt.detect_env).parameters

    def test_default_service_name_matches_the_runtime(self):
        env = rt.detect_env("nope-does-not-exist.service")
        assert env.has_user_systemd is False


class TestSwitchRepoRoot:
    """Repo discovery relies on verified project markers, not guessed paths."""

    def test_repo_root_is_found_from_verified_marker(self, tmp_path, monkeypatch):
        from bin import switch

        root = tmp_path / "checkout"
        (root / "proxy").mkdir(parents=True)
        (root / "proxy" / "main.py").write_text("# test marker", encoding="utf-8")
        fake_entry = root / "atlas" / "bin" / "switch.py"
        monkeypatch.setattr(switch, "__file__", str(fake_entry))

        assert switch._find_repo_root() == root

    def test_no_path_means_an_error_not_a_wrong_repo(self):
        from bin import switch
        # Verwijder elke kandidaat: nu moet het RAISEN, niet gissen.
        with patch.object(Path, "home", return_value=Path("/nonexistent-home")), \
             patch.object(Path, "cwd", return_value=Path("/nonexistent-cwd")), \
             patch.object(Path, "is_file", return_value=False):
            with pytest.raises(RuntimeError):
                switch._find_repo_root()

    def test_real_repo_root_is_found(self):
        from bin import switch
        root = switch._find_repo_root()
        assert (root / "proxy" / "main.py").is_file()


class TestGeneratedUnitCarriesTheFeatureFlags:
    """Een unit zonder de per-request flags zet feature #1 stil uit."""

    def _unit_text(self, tmp_path) -> str:
        """Genereer de unit en lees hem terug uit een TIJDELIJKE map.

        SystemdUserRuntime.install() schrijft standaard naar
        ``Path.home()/.config/systemd/user/<unit>`` — de ECHTE, geladen
        systemd-unit. De constructor neemt expliciet ``unit_dir``; hier wordt
        die naar tmp_path gezet, zodat de test de live installatie per
        constructie niet kan raken. Daarvóór moest het ``Path.home()``
        monkeypatchen, en toen die patch per ongeluk wegviel installeerde de
        test een /fake-unit over de werkende — dat was de bug die deze
        aanpak heeft veroorzaakt.

        De /fake-paden in repo_root/venv zijn expres niet-bestaand: ze mogen
        de echte installatie nooit raken.
        """
        from bin.runtime import SystemdUserRuntime
        env = rt.detect_env("nope-does-not-exist.service")
        r = SystemdUserRuntime(env, Path("/fake/root"), "atlas-proxy.service",
                               Path("/fake/.venv/bin/python"),
                               unit_dir=tmp_path / "systemd" / "user")
        with patch.object(rt, "_run_quiet", lambda *a, **k: None):
            r.install()
        return (tmp_path / "systemd" / "user" / "atlas-proxy.service").read_text(
            encoding="utf-8")

    def test_per_request_flags_are_in_the_unit(self, tmp_path):
        text = self._unit_text(tmp_path)
        assert "ATLAS_PER_REQUEST_PROVIDER_ENABLED=1" in text
        assert "ATLAS_PER_REQUEST_MODEL_ENABLED=1" in text

    def test_unit_still_reads_env_file_and_restarts(self, tmp_path):
        text = self._unit_text(tmp_path)
        assert "EnvironmentFile=-" in text
        assert "Restart=on-failure" in text
        assert "ExecStart=" in text

    def test_writes_only_inside_the_given_home(self, tmp_path):
        """De wacht die hier miste.

        De constructor neemt expliciet ``unit_dir``. Zonder die parameter was
        de enige manier om install() te testen ``Path.home()`` te patchen, en
        toen die patch wegviel installeerde de test een /fake-unit over de
        live installatie terwijl hij nog steeds GROEN bleef — de schade kwam
        pas boven water bij de volgende daemon-reload. Deze test pakt beide
        kanten op: niks buiten tmp_path, en niks in de live unit.
        """
        self._unit_text(tmp_path)
        produced = tmp_path / "systemd" / "user" / "atlas-proxy.service"
        assert produced.is_file()

        # Buiten tmp_path mag niks zijn weggeschreven.
        escaped = [
            p for p in tmp_path.parent.iterdir()
            if p.is_file() and "atlas-proxy.service" in p.name and p != produced
        ]
        assert not escaped, f"install() wrote outside tmp: {escaped}"

        # En de live unit, als die al geïnstalleerd is, mag geen test-pad bevatten.
        live = Path.home() / ".config" / "systemd" / "user" / "atlas-proxy.service"
        if live.is_file() and live.resolve() != produced.resolve():
            for line in live.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s.startswith("#"):
                    continue
                assert "/fake/" not in s, f"live unit has a test path: {s}"


class TestDeployUnits:
    """Kontrollen op de meegeleverde unit-bestanden."""

    # rt.__file__ is <repo>/atlas/bin/runtime.py -> repo root is three up.
    REPO = Path(rt.__file__).resolve().parents[2]
    DEPLOY = REPO / "dashboard" / "deploy"

    @staticmethod
    def _directives(name: str) -> list[str]:
        """Alleen de actieve directives — comments mijn de buggeschiedenis.

        Comments die de oude waarde noemen ("the old ProtectHome=read-only")
        mogen blijven; ze zijn documentatie. Wat telt is wat systemd leest.
        """
        lines = []
        for line in (TestDeployUnits.DEPLOY / name).read_text(
                encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            lines.append(s.split("=", 1)[0] if "=" in s else s)
        return lines

    def _directive_text(self, name: str, key: str) -> list[str]:
        out = []
        for line in (self.DEPLOY / name).read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith(f"{key}="):
                out.append(s[len(key) + 1:])
        return out

    def test_unit_paths_are_home_relative_and_resolve(self):
        """Home-relative (systemd's %h, no private absolute paths) AND real.

        The first half only — a literal %h/Sharing_atlas — pinned the wrong
        location: the repo is at ~/Projects/Sharing_atlas, so the unit pointed
        at a directory that does not exist and every start failed with
        203/EXEC. systemd-analyze caught it; the old string assertion did not,
        because it was asserting the broken value.

        So both halves are checked: %h-relative, and the resolved path exists.
        """
        import os
        for name in ("atlas-proxy.service", "atlas-dashboard.service"):
            for key in ("WorkingDirectory", "ExecStart", "EnvironmentFile"):
                for value in self._directive_text(name, key):
                    if not value:
                        continue
                    clean = value.lstrip("-")  # systemd's optional-file prefix
                    assert clean.startswith("%h/"), (
                        f"{name}: {key} is not home-relative: {value}"
                    )
                    # %h is the user's home.
                    resolved = clean.replace("%h", os.path.expanduser("~"), 1)
                    target = resolved.split()[0]
                    # ExecStart's first word is the binary; the rest are args.
                    assert os.path.exists(target), (
                        f"{name}: {key} resolves to a missing path: {resolved}"
                    )

    def test_dashboard_unit_is_a_user_unit(self):
        text = (self.DEPLOY / "atlas-dashboard.service").read_text(encoding="utf-8")
        # multi-user.target is a SYSTEM target; a user service never reaches
        # it, so `enable` succeeded while nothing started it at boot.
        assert "WantedBy=default.target" in text
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("#"):
                continue
            assert "WantedBy=multi-user.target" not in s, s

    def test_dashboard_unit_does_not_hide_the_repo_from_itself(self):
        text = (self.DEPLOY / "atlas-dashboard.service").read_text(encoding="utf-8")
        # A read-only home could hide the repo and make the venv exec fail.
        # The unit keeps the home visible and applies narrower path controls.
        assert "ProtectHome=no" in text
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("#"):
                continue
            assert not s.startswith("ProtectHome=read-only"), s

    def test_dashboard_unit_declares_no_new_privileges_once(self):
        text = (self.DEPLOY / "atlas-dashboard.service").read_text(encoding="utf-8")
        # It used to appear twice; the duplicate was meant to be RestrictSUIDSGID.
        directives = self._directives("atlas-dashboard.service")
        assert directives.count("NoNewPrivileges") == 1
        assert "RestrictSUIDSGID" in directives

    def test_proxy_unit_is_present_at_all(self):
        # There was NO proxy unit: `atlas restart` fell through to a bare
        # process and the dashboard correctly reported "unmanaged".
        assert (self.DEPLOY / "atlas-proxy.service").is_file()