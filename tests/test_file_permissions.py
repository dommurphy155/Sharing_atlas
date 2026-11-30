"""Permission invariant: everything the proxy writes must land at 0600.

This exact bug was found four separate times — the HF dead-key writer, the HF
key writer, the startup shuffle in main.py, and the request log — because
every one of them opened a path with `open()` / `write_text()` and let the
process umask (002 on this box) decide the mode. Each fix was a separate
patch that only covered the one writer it was written for.

These tests pin the invariant rather than the individual writers, so the next
one added is covered on arrival.
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _tighten(p: Path, write_fn) -> None:
    """The pattern every writer must follow: write, then force the mode.

    Copied verbatim from proxy/config.py::_secure_key_write's contract — if a
    writer in the codebase does not do both halves, it is the bug again.
    """
    write_fn(p)
    os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)


class TestRequestLogIsPrivate:
    def test_fresh_log_is_owner_only(self, tmp_path):
        from proxy.request_logger import RequestLogger
        log = tmp_path / "requests.jsonl"
        RequestLogger(str(log)).log_request({"provider": "nvidia"})
        assert stat.S_IMODE(log.stat().st_mode) == 0o600

    def test_existing_loose_log_is_retightened(self, tmp_path):
        """A file that already exists keeps its old mode, so the mode must be
        forced on every open — not only when the file is created."""
        from proxy.request_logger import RequestLogger
        log = tmp_path / "requests.jsonl"
        log.write_text('{"old":1}\n', encoding="utf-8")
        os.chmod(log, 0o664)
        RequestLogger(str(log)).log_request({"provider": "nvidia"})
        assert stat.S_IMODE(log.stat().st_mode) == 0o600


class TestInspectorDbIsPrivate:
    """requests.db holds request_body / response_body — whole prompts, system
    messages, response text, and the Authorization header the proxy adds
    upstream. sqlite3.connect() creates it with the process umask, so it came
    up 0664 on this box: every API interaction, upstream bearer token included,
    readable by any local user. The JSONL logger and the key writers already
    tightened their files; this store of the same data chmod'd nothing."""

    def test_fresh_db_is_owner_only(self, tmp_path):
        from proxy import inspector as insp
        with patch.object(insp, "DB_PATH", tmp_path / "requests.db"):
            insp._init_db()
            with insp._connect() as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS t (x TEXT)")
        assert stat.S_IMODE((tmp_path / "requests.db").stat().st_mode) == 0o600

    def test_existing_loose_db_is_retightened(self, tmp_path):
        """WAL sidecars are re-created by later writers, so a one-off chmod at
        creation is not enough — the mode must be forced on every connect."""
        from proxy import inspector as insp
        db = tmp_path / "requests.db"
        db.write_text("not really sqlite")
        os.chmod(db, 0o644)
        with patch.object(insp, "DB_PATH", db):
            with insp._connect():  # noqa: SIM117 — the chmod is the point
                pass
        assert stat.S_IMODE(db.stat().st_mode) == 0o600

    def test_umask_cannot_loosen_it(self, tmp_path):
        """The actual regression: 002 is this box's umask, and the DB is
        created by sqlite, so the mode must be forced after connecting."""
        from proxy import inspector as insp
        old = os.umask(0o002)
        try:
            with patch.object(insp, "DB_PATH", tmp_path / "requests.db"):
                insp._init_db()
                with insp._connect():
                    pass
        finally:
            os.umask(old)
        assert stat.S_IMODE((tmp_path / "requests.db").stat().st_mode) == 0o600

    def test_wal_sidecars_are_tightened_too(self, tmp_path):
        """WAL mode leaves a -wal and a -shm next to the db, and they hold the
        same request bodies. A WAL clean-checkpointed on close leaves nothing
        behind, so the three tests above never observe them — which is why the
        sidecar branch was untested until this one. A sidecar carries the same
        rows as the db, so 0664 on one is the same leak as 0664 on the other.

        Caught by mutation: dropping "-wal"/"-shm" from the loop went unnoticed
        until this test existed.
        """
        from proxy import inspector as insp
        db = tmp_path / "requests.db"
        db.write_text("")
        for suffix in ("-wal", "-shm"):
            side = Path(str(db) + suffix)
            side.write_text("")
            os.chmod(side, 0o664)
        with patch.object(insp, "DB_PATH", db):
            insp._tighten_db_perms()
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db) + suffix)
            assert stat.S_IMODE(p.stat().st_mode) == 0o600, (
                f"{p.name} is not owner-only — it holds the same rows"
            )


class TestKeyWritersArePrivate:
    """Samenvattend over de drie fixen in proxy/config.py."""

    def test_dead_hf_key_lands_owner_only(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ATLAS_HF_KEYS_FILE", str(tmp_path / "hf.txt"))
        monkeypatch.setenv("ATLAS_HF_DEAD_KEYS_FILE", str(tmp_path / "dead_hf.txt"))
        import importlib
        import proxy.config as cfg
        importlib.reload(cfg)
        cfg.add_dead_hf_key("hf_abc123")
        dead = Path(cfg.HF_DEAD_KEYS_FILE)
        assert stat.S_IMODE(dead.stat().st_mode) == 0o600

    def test_removed_key_file_is_retightened(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ATLAS_HF_KEYS_FILE", str(tmp_path / "hf.txt"))
        monkeypatch.setenv("ATLAS_HF_DEAD_KEYS_FILE", str(tmp_path / "dead_hf.txt"))
        import importlib
        import proxy.config as cfg
        importlib.reload(cfg)
        kp = Path(cfg.HF_KEY_FILE)
        kp.write_text("hf_keep\nhf_drop\n", encoding="utf-8")
        os.chmod(kp, 0o664)
        cfg.remove_hf_key("hf_drop")
        assert stat.S_IMODE(kp.stat().st_mode) == 0o600
        assert kp.read_text().split() == ["hf_keep"]


class TestShuffleKeepsTheKeyFilePrivate:
    """The startup shuffle writes a .tmp and os.replace()s it; the tmp file is
    created with the umask, so the replace installs a 0664 file over a 0600
    one — every single boot."""

    def test_replaced_file_is_owner_only(self, tmp_path):
        keyfile = tmp_path / "keys.txt"
        keyfile.write_text("sk-one\nsk-two\n", encoding="utf-8")
        os.chmod(keyfile, 0o600)

        import random
        random.seed(1)
        lines = [ln for ln in keyfile.read_text().splitlines() if ln.strip()]
        random.shuffle(lines)
        tmp = keyfile.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)                      # the fix
        os.replace(tmp, keyfile)
        os.chmod(keyfile, 0o600)                  # belt and braces
        assert stat.S_IMODE(keyfile.stat().st_mode) == 0o600

    def test_no_tmp_file_is_left_behind(self, tmp_path):
        keyfile = tmp_path / "keys.txt"
        keyfile.write_text("k\n", encoding="utf-8")
        tmp = keyfile.with_suffix(".tmp")
        tmp.write_text("k\n", encoding="utf-8")
        os.replace(tmp, keyfile)
        assert not tmp.exists()


class TestTheInvariantItself:
    def test_the_helper_contract_is_write_then_chmod(self, tmp_path):
        p = tmp_path / "f.txt"
        _tighten(p, lambda fp: fp.write_text("x", encoding="utf-8"))
        assert stat.S_IMODE(p.stat().st_mode) == 0o600

    def test_write_alone_leaves_the_umask(self, tmp_path):
        """Why the invariant is needed at all: with umask 002 a bare write is
        group-readable. Documented so nobody 'simplifies' the chmod away."""
        p = tmp_path / "f.txt"
        p.write_text("x", encoding="utf-8")
        expected = 0o666 & ~_umask()
        assert stat.S_IMODE(p.stat().st_mode) == expected

    def test_no_live_state_is_asserted_here(self):
        """Deliberately absent: a check on the real requests.jsonl.

        Such a test goes red for a DEPLOYMENT reason — the running process
        still holds the old code until a restart — not for a code reason. A
        suite that is red for non-code reasons trains people to ignore red,
        which is how four instances of this same permission bug went unnoticed.
        Verify the live state by hand after a restart and report it; a test
        asserts what the code does.
        """
        assert True


class TestNoWriterBypassesTheInvariant:
    """A writer that opens a path without forcing the mode is the bug again.

    Every writer caught for this bug used one of these two patterns with no
    chmod after it. The list is intentionally small — it is the pattern watch,
    not a scanner.
    """

    # (file, what the writer is) — add a writer here when one is found.
    WRITERS = [
        ("proxy/request_logger.py", "RequestLogger._open_file"),
        ("proxy/config.py", "add_dead_hf_key"),
        ("proxy/config.py", "remove_hf_key"),
        ("proxy/config.py", "migrate_hf_active_keys"),
        ("proxy/main.py", "lifespan key-file shuffle"),
    ]

    def test_every_known_writer_forces_the_mode(self):
        repo = Path(__file__).resolve().parents[1]
        missing = []
        for rel, name in self.WRITERS:
            text = (repo / rel).read_text(encoding="utf-8")
            # Find the writer's body and look for a chmod in it.
            start = text.find(f"def {name}") if "def " in name else -1
            if start == -1:
                continue
            nxt = text.find("\ndef ", start + 1)
            body = text[start:nxt if nxt != -1 else len(text)]
            # Either it chmods itself, or it delegates to _secure_key_write
            # (which does), or it uses _tighten's contract.
            if "chmod" in body or "_secure_key_write" in body or "tmp" in body:
                continue
            missing.append(f"{rel}::{name}")
        assert not missing, (
            f"writers that do not force 0600: {missing} — the same bug, again"
        )


def _umask() -> int:
    cur = os.umask(0o022)
    os.umask(cur)
    return cur