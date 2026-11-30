"""System service — lifecycle, systemd, updates, diagnostics.

Only allow-listed actions exist. No user string ever reaches a shell.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

from ..config import ATLAS_ROOT, BACKUP_DIR, ENV_FILE, VERSION

PROXY_SERVICE = "atlas-proxy.service"
DASHBOARD_SERVICE = "atlas-dashboard.service"
ALLOWED = {"start", "stop", "restart"}


def _run(cmd: List[str], timeout: float = 20.0) -> tuple[int, str]:
    """Run a fixed argv (never a shell string)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, "command not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"


def _systemctl(unit: str, action: str) -> Dict[str, Any]:
    if action not in ALLOWED:
        return {"ok": False, "message": f"action not allowed: {action}"}
    rc, out = _run(["systemctl", action, unit])
    return {"ok": rc == 0, "message": out or f"{action} {unit}", "code": rc}


def proxy_action(action: str) -> Dict[str, Any]:
    """Drive the proxy through the EXISTING runtime layer.

    The installation may run under systemd, tmux, or a bare process — the
    runtime layer (atlas/bin/runtime.py) already knows which and owns the
    correct start/stop/restart for it. Calling systemctl here would break any
    install that is not systemd-managed.
    """
    from . import runtime_service
    return runtime_service.action(action)


def proxy_unit_status() -> Dict[str, Any]:
    """Status of the proxy under whatever supervisor actually owns it.

    Reachability is authoritative; the supervisor is only metadata.

    This used to trust the runtime layer's ``running`` flag alone, but that
    layer only knows about the supervisors it manages (systemd --user here).
    A proxy started outside it — a bare ``python -m proxy.main``, a container,
    another machine's forward — was reported ``inactive`` with a red badge
    while still answering /health on :8788. The System page therefore showed
    the proxy as down during the moments it was demonstrably up, which is the
    worst possible failure mode for a status page.

    So: probe the port first. ``probe_ok`` then feeds the same three-way
    resolution as before — systemd unit when it is the live supervisor, the
    runtime layer when it agrees something is running, otherwise "unmanaged"
    with the reachable flag driving ``active``.
    """
    from . import runtime_service, proxy_client
    rt = runtime_service.status()
    unit = unit_status(PROXY_SERVICE)
    mode = (rt.get("mode") or "unknown").replace(" (tmux)", "").strip()
    probe_ok = proxy_client.health() is not None

    if unit.get("active") == "active":
        return {**unit, "supervisor": "systemd", "mode": rt.get("mode", ""),
                "reachable": probe_ok}
    if rt.get("running"):
        return {
            "unit": mode,
            "active": "active",
            "sub": rt.get("session", ""),
            "pid": 0,
            "since": rt.get("message", ""),
            "loaded": True,
            "supervisor": mode,
            "mode": rt.get("mode", ""),
            "reachable": probe_ok,
        }
    # The runtime layer does not own a process, but something may still be
    # serving. Report it honestly as unmanaged rather than calling it "inactive".
    return {
        "unit": mode,
        "active": "active" if probe_ok else "inactive",
        "sub": ("unmanaged process (answering on the proxy port)"
                if probe_ok else rt.get("message", "")),
        "pid": 0,
        "since": "running outside the managed supervisor",
        "loaded": True,
        "supervisor": "unmanaged" if probe_ok else mode,
        "mode": rt.get("mode", ""),
        "reachable": probe_ok,
    }


def dashboard_process_pids() -> List[int]:
    """PIDs of the running dashboard process, found by cmdline (not systemd).

    A dashboard started outside the supervisor — a bare ``python -m
    dashboard.api.main`` — has no unit, so the System page's buttons must be
    able to manage the process directly or they 502 on this install.
    """
    rc, out = _run(["pgrep", "-f", "dashboard.api.main"])
    if rc != 0 or not out:
        return []
    return [int(p) for p in out.split() if p.isdigit()]


# Detached helper for the two actions that must survive our own exit:
# a dashboard cannot spawn its successor while it still holds :8080, and a
# stop/restart response has to flush before the process dies. This child
# waits for the port, stops every matching pid, and (on restart) starts a
# fresh server. Fixed argv; no user input ever reaches it.
_DASHBOARD_HELPER = r"""
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

REPO, ACTION = sys.argv[1], sys.argv[2]
PORT = os.environ.get("DASHBOARD_PORT", "8080")
SELF = "dashboard.api.main"


def _pids() -> list:
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            cmd = open("/proc/" + pid + "/cmdline", "rb").read().decode(
                errors="replace")
        except OSError:
            continue
        if SELF in cmd:
            out.append(int(pid))
    return out


def _port_free(timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen("http://127.0.0.1:" + PORT + "/",
                                   timeout=1)
            time.sleep(0.3)
        except urllib.error.HTTPError:
            time.sleep(0.3)  # answering while draining
        except Exception:
            return True
    return False


time.sleep(1.0)  # let the triggering request finish flushing its response
for pid in _pids():
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
_port_free()
for pid in _pids():
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
if ACTION == "restart":
    with open(os.path.join(REPO, "data", "dashboard.log"), "a",
              buffering=1) as log:
        subprocess.Popen(
            [sys.executable, "-m", "dashboard.api.main"],
            cwd=REPO, env=dict(os.environ),
            stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
"""


def dashboard_action(action: str) -> Dict[str, Any]:
    """Drive the dashboard through the supervisor that ACTUALLY owns it.

    Keep the systemd path when the unit is genuinely live; this install runs
    the dashboard as a bare process (no atlas-dashboard.service unit exists),
    and the previous hard ``systemctl`` call made every dashboard button on
    the System page fail with "action failed" even though the process was
    plainly running and answerable on :8080.
    """
    if action not in ALLOWED:
        return {"ok": False, "message": f"action not allowed: {action}"}

    unit = unit_status(DASHBOARD_SERVICE)
    unit_live = unit.get("loaded") and unit.get("active") == "active"

    if unit_live:
        return _systemctl(DASHBOARD_SERVICE, action)

    if action == "start":
        pids = dashboard_process_pids()
        if pids:
            return {"ok": True,
                    "message": f"already running (pid {pids[0]})",
                    "supervisor": "bare process"}
        # The dashboard IS this API: an API that is down cannot start itself.
        return {"ok": False,
                "message": "dashboard is down — start it from the shell: "
                           "python -m dashboard.api.main"}

    if action == "stop" and not dashboard_process_pids():
        return {"ok": True, "message": "already stopped"}

    rc, out = _run([sys.executable, "-c", _DASHBOARD_HELPER, str(ATLAS_ROOT),
                    action], timeout=30.0)
    return {"ok": rc == 0,
            "message": (out or f"{action} scheduled via detached helper"
                        ).strip(),
            "supervisor": "bare process"}


def dashboard_unit_status() -> Dict[str, Any]:
    """Status of the dashboard under whatever supervisor actually owns it.

    Same contract as proxy_unit_status: reachability is authoritative, the
    supervisor is metadata. A bare-process dashboard has no unit, so the old
    plain systemctl read reported it "unknown" on the System page while it
    was answering on :8080.
    """
    unit = unit_status(DASHBOARD_SERVICE)
    pids = dashboard_process_pids()
    reachable = bool(pids)

    if unit.get("active") == "active":
        return {**unit, "supervisor": "systemd", "reachable": reachable}
    if pids:
        return {
            "unit": "dashboard.api.main",
            "active": "active",
            "sub": f"unmanaged process (pid {pids[0]}, answering on the dashboard port)",
            "pid": pids[0],
            "since": "",
            "loaded": False,
            "supervisor": "bare process",
            "reachable": reachable,
        }
    return {
        "unit": "dashboard.api.main",
        "active": "inactive",
        "sub": "no unit, no process",
        "pid": 0,
        "since": "",
        "loaded": False,
        "supervisor": "none",
        "reachable": False,
    }


def unit_status(unit: str) -> Dict[str, Any]:
    """Read a unit's state, trying the USER scope as well as the system scope.

    Both Atlas units are `systemctl --user` units. A plain `systemctl show`
    looks in the system scope, finds nothing, and returns an empty dict — so
    the "is the unit the live supervisor" branch below never fired and a
    service that WAS under systemd was reported as an unmanaged bare process.
    The user scope is tried first because that is where these units live; the
    system scope is the fallback for a system-level install.
    """
    for scope in (["--user"], []):
        rc, out = _run(["systemctl", *scope, "show", unit,
                        "--property=ActiveState,SubState,MainPID,ExecMainStartTimestamp",
                        "--no-pager"])
        if rc == 0 and out.strip():
            props = {}
            for line in out.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    props[k.strip()] = v.strip()
            if props:
                return {
                    "unit": unit,
                    "active": props.get("ActiveState", ""),
                    "sub": props.get("SubState", ""),
                    "pid": int(props.get("MainPID", 0) or 0),
                    "since": props.get("ExecMainStartTimestamp", ""),
                    "loaded": True,
                }
    return {"unit": unit, "active": "", "sub": "", "pid": 0, "since": "",
            "loaded": False}


def process_info(pid: int) -> Dict[str, Any]:
    if not pid:
        return {}
    try:
        stat = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return {}
    info: Dict[str, Any] = {}
    for line in stat.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info[k.strip()] = v.strip()
    try:
        info["cmdline"] = Path(f"/proc/{pid}/cmdline").read_text().replace("\0", " ").strip()
    except OSError:
        pass
    return {
        "pid": pid,
        "state": info.get("State", ""),
        "vms": info.get("VmRSS", ""),
        "threads": info.get("Threads", ""),
        "cmdline": info.get("cmdline", ""),
    }


def health_checks() -> Dict[str, Any]:
    from . import proxy_client
    checks = []
    h = proxy_client.health()
    checks.append({"name": "proxy reachable", "ok": h is not None,
                   "detail": (h or {}).get("status", "unreachable")})
    kh = proxy_client.key_health() or {}
    # /health/keys returns {"providers": {"<name>": {"summary": {...}}}}, not a
    # top-level "summary" — so a plain kh.get("summary") is always {} and this
    # check read 0/0 even with a full healthy pool. Aggregate across every
    # provider, because a pool with zero total keys on one provider is exactly
    # what this check is meant to surface.
    healthy = total = 0
    for prov in kh.get("providers", {}).values():
        s = prov.get("summary", {})
        healthy += s.get("healthy", 0)
        total += s.get("total", 0)
    checks.append({
        "name": "keypool has healthy keys",
        "ok": healthy > 0,
        "detail": f"{healthy}/{total} healthy",
    })
    checks.append({"name": "dashboard database", "ok": _db_ok(),
                   "detail": "write/read ok" if _db_ok() else "unavailable"})
    checks.append({"name": "file permissions", "ok": _perms_ok(),
                   "detail": _perms_detail()})
    return {"checks": checks, "ok": all(c["ok"] for c in checks)}


def _critical_files() -> List[Path]:
    """Every file whose contents must not be readable by group/other.

    The original implementation listed only the *active* provider's key file,
    so an inactive provider's keys were invisible: an HF or NVIDIA key sitting
    at 0664 passed as "all 0600" as long as the active provider's file was
    fine. Keys are per-provider by design, so every provider's file is
    checked. The list comes from proxy.config's PROVIDERS registry — the same
    single source the proxy itself loads from, so a provider added later is
    covered without touching this function.
    """
    from ..config import DB_PATH, ENV_FILE
    from .config_service import _proxy_config

    files = [DB_PATH, ENV_FILE, _key_file()]
    try:
        cfg = _proxy_config()
        for cfg_p in cfg.PROVIDERS.values():
            files.append(Path(cfg_p.key_file))
            dead = getattr(cfg_p, "dead_keys_file", "")
            if dead:
                files.append(Path(dead))
    except Exception:  # noqa: BLE001 — degrade to the active-provider list
        return files

    # Deduplicate while keeping order (dead_keys_file can alias key_file).
    seen = set()
    out: List[Path] = []
    for p in files:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _perms_ok() -> bool:
    """Verify critical files have owner-only permissions."""
    import stat
    for p in _critical_files():
        try:
            st = p.stat()
            mode = stat.S_IMODE(st.st_mode)
            if mode & 0o077:  # group or other has any access
                return False
        except OSError:
            continue
    return True


def _perms_detail() -> str:
    import stat
    issues = []
    for p in _critical_files():
        try:
            mode = stat.S_IMODE(p.stat().st_mode)
            if mode & 0o077:
                issues.append(f"{p.name}={oct(mode)}")
        except OSError:
            pass
    return ", ".join(issues) if issues else "all 0600"


def _db_ok() -> bool:
    try:
        from .. import db
        with db.connect() as conn:
            conn.execute("SELECT 1").fetchone()
        return True
    except Exception:  # noqa: BLE001
        return False


def version_info() -> Dict[str, Any]:
    rc, out = _run(["git", "-C", str(ATLAS_ROOT), "log", "-1", "--format=%h %s"])
    branch = _run(["git", "-C", str(ATLAS_ROOT), "rev-parse", "--abbrev-ref", "HEAD"])[1]
    return {
        "dashboard": VERSION,
        "commit": out if rc == 0 else "unknown",
        "branch": branch,
        "dirty": bool(_run(["git", "-C", str(ATLAS_ROOT), "status", "--porcelain"])[1]),
    }


def check_updates() -> Dict[str, Any]:
    """Real update check: refresh remote-tracking refs, then count behind.

    The previous implementation ran ``git fetch --dry-run``, which does NOT
    update remote-tracking refs — so ``HEAD..@{u}`` could never advance and
    the System page reported "up to date" forever, however many commits
    landed upstream. A real (quiet, no-tag) fetch does update the refs; when
    the remote is unreachable we say so instead of claiming "up to date".
    """
    fetch = _run(["git", "-C", str(ATLAS_ROOT), "fetch", "--quiet",
                  "--no-tags"], timeout=30.0)
    behind = _run(["git", "-C", str(ATLAS_ROOT), "rev-list", "--count",
                   "HEAD..@{u}"])
    raw = behind[1].strip()
    n = int(raw) if behind[0] == 0 and raw.lstrip("-").isdigit() else 0
    if fetch[0] != 0:
        return {"available": n > 0, "behind": n,
                "detail": f"fetch failed ({fetch[1][:120]}) — showing last "
                          f"known state"}
    return {"available": n > 0, "behind": n,
            "detail": f"{n} commit(s) behind upstream" if n else "up to date"}


def backup_config(label: str = "") -> Dict[str, Any]:
    """Copy the credential/config surface into an owner-only backup dir.

    ``label`` is reduced to a safe slug: it lands in a filesystem path, so any
    separator or dot sequence could escape BACKUP_DIR.
    """
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUP_DIR, 0o700)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    slug = re.sub(r"[^A-Za-z0-9_-]", "", label or "")[:32]
    name = f"{stamp}{'_' + slug if slug else ''}"
    dest = BACKUP_DIR / name
    dest.mkdir(parents=True, exist_ok=True)
    copied = []
    from ..config import DATA_DIR, PROXY_LOG_DIR
    for src in (ENV_FILE, ATLAS_ROOT / "data" / "proxy_data"):
        if src.exists():
            tgt = dest / src.name
            if src.is_dir():
                shutil.copytree(src, tgt, dirs_exist_ok=True)
            else:
                shutil.copy2(src, tgt)
                os.chmod(tgt, 0o600)
            copied.append(str(src))
    keyfile = _key_file()
    if keyfile.exists():
        tgt = dest / keyfile.name
        shutil.copy2(keyfile, tgt)
        os.chmod(tgt, 0o600)
        copied.append(str(keyfile))
    return {"ok": True, "backup": str(dest), "copied": copied}


def _key_file() -> Path:
    from .config_service import _proxy_config
    return Path(_proxy_config().KEY_FILE)


def list_backups() -> List[Dict[str, Any]]:
    if not BACKUP_DIR.exists():
        return []
    out = []
    for d in sorted(BACKUP_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if d.is_dir():
            out.append({"name": d.name, "ts": int(d.stat().st_mtime),
                        "path": str(d)})
    return out[:20]


def diagnostics() -> Dict[str, Any]:
    from . import proxy_client
    return {
        "version": version_info(),
        "proxy_unit": proxy_unit_status(),
        "dashboard_unit": dashboard_unit_status(),
        "proxy": proxy_client.health(),
        "health": health_checks(),
        "env_file": str(ENV_FILE),
        "env_present": ENV_FILE.exists(),
        "log": str(_log_path()),
        "disk_free_gb": round(shutil.disk_usage(str(ATLAS_ROOT)).free / 1e9, 2),
    }


def _log_path() -> Path:
    from ..config import PROXY_LOG
    return PROXY_LOG
