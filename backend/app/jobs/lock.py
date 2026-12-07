"""Single-writer job lock with heartbeat; stale locks can be taken over."""
from __future__ import annotations

from datetime import datetime, timedelta

from ..core.clock import from_iso, to_iso
from ..core.db import tx


class LockBusy(RuntimeError):
    pass


def acquire(conn, name: str, owner: str, now: datetime, stale_seconds: int) -> bool:
    """Returns True if a stale lock was taken over (previous run crashed)."""
    with tx(conn):
        row = conn.execute("SELECT * FROM job_lock WHERE name=?", (name,)).fetchone()
        if row:
            age = now - from_iso(row["heartbeat_at"])
            if age < timedelta(seconds=stale_seconds) and row["owner"] != owner:
                raise LockBusy(f"{name} held by {row['owner']} (heartbeat {int(age.total_seconds())}s ago)")
            conn.execute("UPDATE job_lock SET owner=?, acquired_at=?, heartbeat_at=? WHERE name=?",
                         (owner, to_iso(now), to_iso(now), name))
            return row["owner"] != owner
        conn.execute("INSERT INTO job_lock VALUES (?,?,?,?)", (name, owner, to_iso(now), to_iso(now)))
        return False


def heartbeat(conn, name: str, owner: str, now: datetime) -> None:
    with tx(conn):
        conn.execute("UPDATE job_lock SET heartbeat_at=? WHERE name=? AND owner=?", (to_iso(now), name, owner))


def release(conn, name: str, owner: str) -> None:
    with tx(conn):
        conn.execute("DELETE FROM job_lock WHERE name=? AND owner=?", (name, owner))
