"""One-command local launcher for the Atlas proxy and dashboard.

This launcher starts both services in child processes, verifies their loopback
health endpoints, and opens the dashboard. It never evaluates ``.env`` as shell
code, writes credentials, overwrites keys, or installs a boot-time service.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import re
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import BinaryIO, Callable, Mapping

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REQUIRED_MODULES = (
    "fastapi", "uvicorn", "httpx", "orjson", "argon2", "pyotp", "bcrypt", "cryptography",
)


def parse_env_file(path: Path) -> dict[str, str]:
    """Read simple KEY=VALUE entries without evaluating shell syntax."""
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc

    for number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ValueError(f"Invalid .env entry on line {number}; expected KEY=VALUE")
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not _ENV_KEY.fullmatch(key):
            raise ValueError(f"Invalid .env key on line {number}")
        if value.startswith(("'", '"')):
            quote = value[0]
            if len(value) < 2 or value[-1] != quote:
                raise ValueError(f"Unclosed quote in .env value on line {number}")
            value = value[1:-1]
        if "\x00" in value or "\r" in value or "\n" in value:
            raise ValueError(f"Invalid control character in .env value on line {number}")
        values[key] = value
    return values


def build_launch_env(repo: Path, inherited: Mapping[str, str] | None = None) -> dict[str, str]:
    """Merge .env with explicit process overrides and enforce loopback defaults."""
    env = parse_env_file(repo / ".env")
    env.update({str(k): str(v) for k, v in (inherited or {}).items() if v is not None})

    for key, default in (
        ("LISTEN_HOST", "127.0.0.1"),
        ("DASHBOARD_HOST", "127.0.0.1"),
        ("SYSTEM_PROMPT_OVERRIDE_ENABLED", "0"),
        ("FORCE_DEFAULT_MODEL", "0"),
        ("DASHBOARD_PORT", "8080"),
    ):
        if not env.get(key, "").strip():
            env[key] = default

    # The proxy API has no authentication. This launcher refuses to expose it
    # beyond loopback, and the dashboard stays on the same local-only boundary.
    if env["LISTEN_HOST"] != "127.0.0.1":
        raise ValueError("LISTEN_HOST must be 127.0.0.1; the proxy API is unauthenticated")
    if env["DASHBOARD_HOST"] != "127.0.0.1":
        raise ValueError("DASHBOARD_HOST must be 127.0.0.1 for this local launcher")

    for key in ("LISTEN_PORT", "DASHBOARD_PORT"):
        if key in env:
            try:
                port = int(env[key])
            except ValueError as exc:
                raise ValueError(f"{key} must be an integer port") from exc
            if not 1 <= port <= 65535:
                raise ValueError(f"{key} must be between 1 and 65535")
    return env


def parse_proc_tcp_listeners(lines: list[str], port: int) -> list[str]:
    """Extract local addresses in LISTEN state from Linux /proc/net/tcp data."""
    addresses: list[str] = []
    for line in lines[1:]:  # the first line is the column header
        fields = line.split()
        if len(fields) < 4 or fields[3] != "0A":  # TCP_LISTEN
            continue
        try:
            address_hex, port_hex = fields[1].split(":", 1)
            if int(port_hex, 16) != int(port):
                continue
            raw = bytes.fromhex(address_hex)
            if len(raw) == 4:
                if sys.byteorder == "little":
                    raw = raw[::-1]
                addresses.append(str(ipaddress.IPv4Address(raw)))
            else:
                # Treat IPv6 listeners as unverified for this IPv4-only launcher.
                addresses.append("<ipv6>")
        except (ValueError, IndexError):
            continue
    return addresses


def _listener_addresses(port: int) -> list[str] | None:
    """Return actual bind addresses, or None when this OS cannot verify them."""
    if sys.platform.startswith("linux"):
        paths = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))
        addresses: list[str] = []
        try:
            for path in paths:
                if path.exists():
                    addresses.extend(parse_proc_tcp_listeners(path.read_text().splitlines(), port))
        except OSError:
            return None
        return addresses

    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
                capture_output=True, text=True, timeout=3, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        addresses = []
        for line in result.stdout.splitlines()[1:]:
            match = re.search(r"TCP\s+(.+?):\d+\s+\(LISTEN\)$", line)
            if match:
                addresses.append(match.group(1).strip("[]"))
        return addresses

    if os.name == "nt":
        try:
            result = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"],
                capture_output=True, text=True, timeout=3, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        addresses = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) < 4 or fields[0].upper() != "TCP":
                continue
            if fields[3].upper() not in ("LISTENING", "LISTEN"):
                continue
            local = fields[1]
            if local.endswith(f":{port}"):
                addresses.append(local.rsplit(":", 1)[0].strip("[]"))
        return addresses
    return None


def _require_loopback_listener(port: int, service: str) -> None:
    addresses = _listener_addresses(port)
    if addresses is None:
        raise RuntimeError(f"Cannot verify {service} bind address on this OS; refusing to assume it is private")
    if not addresses:
        raise RuntimeError(f"Health endpoint for {service} answered but no listening socket was verified")
    if any(address != "127.0.0.1" for address in addresses):
        found = ", ".join(addresses)
        raise RuntimeError(f"{service} is not loopback-only (listener addresses: {found}); stop/reconfigure it manually")


def _verify_active_bindings(repo: Path) -> None:
    """Check bind addresses for healthy services already using configured ports."""
    from setup import core, dashboard_setup

    if core.health_check(repo, timeout=0.5)[0]:
        _require_loopback_listener(core.proxy_port(repo), "Atlas proxy")
    dashboard_config = dashboard_setup.dashboard_config(repo, core.venv_python(repo))
    if dashboard_setup.health_check(repo, timeout=0.5)[0]:
        _require_loopback_listener(dashboard_config["port"], "Atlas dashboard")


def _preflight(repo: Path, env: Mapping[str, str]) -> tuple[Path, str]:
    from setup.core import venv_python

    python = venv_python(repo)
    if not python.is_file():
        raise RuntimeError("Atlas virtual environment is missing; run ./install.sh first")
    missing = []
    for module in _REQUIRED_MODULES:
        try:
            __import__(module)
        except ImportError:
            missing.append(module)
    if missing:
        raise RuntimeError(
            "Atlas dependencies are incomplete ("
            + ", ".join(missing)
            + "); run the project installer before launching"
        )
    port = env.get("DASHBOARD_PORT", "8080")
    return python, f"http://127.0.0.1:{port}"


def _start_and_wait(
    *,
    label: str,
    command: list[str],
    repo: Path,
    env: Mapping[str, str],
    log_path: Path,
    probe: Callable[[float], tuple[bool, str]],
    port_in_use: Callable[[], bool],
    verify_bind: Callable[[], None],
    owned: list[subprocess.Popen],
    log_handles: list[BinaryIO],
    timeout: float = 25.0,
) -> str:
    healthy, message = probe(1.0)
    if healthy:
        verify_bind()
        print(f"{label}: already running ({message})")
        return message
    if port_in_use():
        raise RuntimeError(f"{label}: its port is occupied by an unrelated or unhealthy service")

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("ab")
    try:
        process = subprocess.Popen(
            command,
            cwd=str(repo),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
    except OSError as exc:
        log_handle.close()
        raise RuntimeError(f"Could not start {label}: {exc}") from exc

    owned.append(process)
    log_handles.append(log_handle)
    deadline = time.monotonic() + timeout
    last_message = "not ready yet"
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"{label} exited with status {process.returncode}; see {log_path}"
            )
        healthy, last_message = probe(0.5)
        if healthy:
            verify_bind()
            print(f"{label}: healthy ({last_message}); log={log_path}")
            return last_message
        time.sleep(0.25)
    raise RuntimeError(f"{label} did not become healthy: {last_message}; see {log_path}")


def _stop_owned(processes: list[subprocess.Popen]) -> None:
    for process in processes:
        if process.poll() is None:
            process.terminate()
    for process in processes:
        if process.poll() is None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def launch(repo: Path, *, no_open: bool = False) -> int:
    """Start the proxy and dashboard; Ctrl+C stops only children started here."""
    from setup import core, dashboard_setup

    env = build_launch_env(repo, os.environ)
    os.environ.update(env)
    python, dashboard_url = _preflight(repo, env)
    owned: list[subprocess.Popen] = []
    log_handles: list[BinaryIO] = []

    try:
        proxy_port = core.proxy_port(repo)
        _start_and_wait(
            label="Atlas proxy",
            command=[str(python), "-m", "proxy.main"],
            repo=repo,
            env=env,
            log_path=core.log_file(repo),
            probe=lambda timeout: core.health_check(repo, timeout=timeout),
            port_in_use=lambda: core.is_port_in_use("127.0.0.1", proxy_port, timeout=0.2),
            verify_bind=lambda: _require_loopback_listener(proxy_port, "Atlas proxy"),
            owned=owned,
            log_handles=log_handles,
        )

        dashboard_config = dashboard_setup.dashboard_config(repo, python)
        dashboard_port = dashboard_config["port"]
        _start_and_wait(
            label="Atlas dashboard",
            command=[str(python), "-m", "dashboard.api.main"],
            repo=repo,
            env=env,
            log_path=dashboard_setup.dashboard_log_file(repo),
            probe=lambda timeout: dashboard_setup.health_check(repo, timeout=timeout),
            port_in_use=lambda: dashboard_setup.port_in_use(
                dashboard_config["host"], dashboard_port, timeout=0.2
            ),
            verify_bind=lambda: _require_loopback_listener(dashboard_port, "Atlas dashboard"),
            owned=owned,
            log_handles=log_handles,
        )

        print(f"Dashboard: {dashboard_url}")
        if not dashboard_setup.admin_exists(repo, python):
            print("First run: create a setup token with `atlas dashboard setup-token`.")
        if not no_open and not webbrowser.open(dashboard_url):
            print("Could not open a browser automatically; open the URL above.")

        if not owned:
            print("Both services were already running; no existing process was changed.")
            return 0

        print("Launcher is managing only the services it started. Press Ctrl+C to stop them.")
        while True:
            exited = [p for p in owned if p.poll() is not None]
            if exited:
                for process in exited:
                    print(f"A launched service exited (status {process.returncode}).")
                _stop_owned(owned)
                return 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping services started by this launcher...")
        _stop_owned(owned)
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Atlas launcher: {exc}", file=sys.stderr)
        _stop_owned(owned)
        return 1
    finally:
        for handle in log_handles:
            handle.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start the local Atlas proxy and dashboard")
    parser.add_argument("--no-open", action="store_true", help="do not open the dashboard in a browser")
    parser.add_argument("--check", action="store_true", help="validate setup without starting services")
    args = parser.parse_args(argv)
    repo = Path(__file__).resolve().parents[1]

    try:
        env = build_launch_env(repo, os.environ)
        python, dashboard_url = _preflight(repo, env)
        if args.check:
            os.environ.update(env)
            _verify_active_bindings(repo)
            print("Atlas launcher preflight passed; services were not started.")
            print(f"Dashboard URL: {dashboard_url}")
            print("New launches are configured for 127.0.0.1 only; healthy existing listeners were checked.")
            return 0
        return launch(repo, no_open=args.no_open)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Atlas launcher: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
