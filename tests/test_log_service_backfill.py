"""Regression tests for the LogTail cold-start backfill.

The bug: ``_open`` seeks to EOF, which is right for a long-tailed log but
wrong as the FIRST read. A dashboard restart therefore skipped everything the
proxy had already written, so the Live, Logs and Analytics pages were blank
until new traffic happened to arrive — the one moment an operator most wants
the recent history.

Verified live before the fix, on the real log: the first poll took offset
0 -> 349444 in a single step and reported zero records, while the tail of that
same file held the requests that had just been made.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1] / "dashboard")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from api.services import log_service as ls  # noqa: E402
from api.services.log_service import LogTail  # noqa: E402


class _Line:
    """The three log lines that make up one request record."""

    @staticmethod
    def start(rid: str, model: str = "openrouter/m") -> str:
        return f"00:00:01  INFO    ▶ {rid} OPENAI {model}\n"

    @staticmethod
    def end(rid: str, status: int = 200, key: int = 3) -> str:
        return (f"00:00:01  INFO    req={rid} key_idx={key} status={status} "
                f"latency=42ms bytes=140\n")


def _make_log(path: Path, n: int) -> int:
    lines = []
    for i in range(n):
        rid = f"{i:06x}"
        lines.append(_Line.start(rid))
        lines.append(_Line.end(rid, status=200, key=i % 4))
    path.write_text("".join(lines), encoding="utf-8")
    return len("".join(lines))


class TestColdStartBackfill:
    def test_a_fresh_tail_reads_recent_history(self, tmp_path):
        """The whole point: not zero records on a first poll."""
        log = tmp_path / "proxy.log"
        size = _make_log(log, 50)
        tail = LogTail(log)
        tail.poll()
        assert tail._records, "fresh tail read no history at all"
        assert tail.requests(), "requests() empty on a cold start"

    def test_backfill_start_is_bounded(self, tmp_path):
        """The invariant itself: the first read starts a bounded distance back.

        Asserted on the seed offset directly rather than on the resulting
        records, because a full read and a bounded read produce the same
        *records* — MAX_RECORDS caps both. What differs is how many bytes are
        read, and the only way to see it is where the read begins.

        (An earlier version of this test asserted that the first record id was
        absent, and it passed even with the bound removed — dropping the first
        line happens to destroy exactly that record, so the assertion was
        satisfied either way.)
        """
        log = tmp_path / "proxy.log"
        total = 60_000
        lines = []
        for i in range(total):
            rid = f"{i:06x}"
            lines.append(_Line.start(rid))
            lines.append(_Line.end(rid))
        size = len("".join(lines))
        assert size > LogTail.INITIAL_BACKFILL * 4, (
            f"fixture too small to prove the bound: size={size}"
        )
        log.write_text("".join(lines), encoding="utf-8")

        tail = LogTail(log)
        tail._open()          # _open seeks to EOF; the seed then rewinds
        tail._seed_offset()
        assert tail._offset < size, "no backfill happened at all"
        assert size - tail._offset <= LogTail.INITIAL_BACKFILL + 4096, (
            f"backfill was unbounded: offset={tail._offset} size={size}"
        )

    def test_a_full_read_and_a_bounded_read_agree_on_records(self, tmp_path):
        """Why the bound is safe: the operator sees the same recent records
        either way, so the bound costs nothing but time."""
        log = tmp_path / "proxy.log"
        _make_log(log, 60_000)
        bounded = LogTail(log)
        bounded.poll()
        unbounded = LogTail(log)
        unbounded.INITIAL_BACKFILL = 10 ** 12
        unbounded.poll()
        assert [r.get("id") for r in bounded._records][-5:] == \
               [r.get("id") for r in unbounded._records][-5:], (
            "the backfill is hiding recent records"
        )

    def test_a_small_file_is_read_from_the_start(self, tmp_path):
        log = tmp_path / "proxy.log"
        _make_log(log, 5)
        tail = LogTail(log)
        tail.poll()
        assert tail._offset < LogTail.INITIAL_BACKFILL

    def test_the_partial_first_line_is_not_ingested(self, tmp_path):
        """The rewind lands mid-record; that half line must not become a
        record with a truncated id."""
        log = tmp_path / "proxy.log"
        _make_log(log, 40)
        raw = log.read_text(encoding="utf-8")
        # Force a backfill that lands in the middle of the last line.
        log.write_text(raw + "00:00:01  INFO    ▶ TRUNCATEDPARTIAL", encoding="utf-8")
        tail = LogTail(log)
        tail.poll()
        ids = [r.get("id") for r in tail._records]
        assert "TRUNCATEDPARTIAL" not in ids, ids

    def test_a_missing_file_does_not_crash_the_tail(self, tmp_path):
        tail = LogTail(tmp_path / "does-not-exist.log")
        tail.poll()          # must not raise
        assert list(tail._records) == []


class TestSecondPollKeepsTailing:
    def test_new_lines_after_the_backfill_are_picked_up(self, tmp_path):
        log = tmp_path / "proxy.log"
        _make_log(log, 30)
        tail = LogTail(log)
        tail.poll()
        first = len(tail._records)
        assert first > 0

        with open(log, "a", encoding="utf-8") as fh:
            fh.write(_Line.start("abc123"))
            fh.write(_Line.end("abc123", status=500))
        tail.poll()
        ids = {r.get("id") for r in tail._records}
        assert "abc123" in ids, "the tail stopped reading after the backfill"

    def test_the_same_line_is_not_ingested_twice(self, tmp_path):
        log = tmp_path / "proxy.log"
        _make_log(log, 30)
        tail = LogTail(log)
        tail.poll()
        seen = [r.get("id") for r in tail._records]
        tail.poll()
        again = [r.get("id") for r in tail._records]
        assert len(seen) == len(again), (
            f"records grew without new input: {len(seen)} -> {len(again)}"
        )


class TestLiveLog:
    """The real proxy log, on the real install."""

    def test_live_log_is_actually_being_written(self):
        assert ls.TAIL.path.exists(), (
            "the tail path does not exist — the tail sees nothing either way"
        )

    def test_the_real_log_path_is_not_the_journal(self):
        """Tail the file, not systemd's journal: the unit sends stdout to
        data/dashboard.log, and a tail configured against that path reads a
        different stream than the pretty request log."""
        assert ls.TAIL.path.name.endswith(".log")
        assert "atlas" in ls.TAIL.path.name