"""SQLite connection, pragmas, migrations, audit, backup."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .clock import to_iso, utcnow

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit transaction (connection is in autocommit mode)."""
    if conn.in_transaction:
        # nested: use savepoint
        name = f"sp_{id(conn)}_{utcnow().timestamp():.0f}".replace(".", "_")
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
            raise
        conn.execute(f"RELEASE {name}")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def migrate(conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    done = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    applied = []
    for f in sorted(migrations_dir.glob("*.sql")):
        ver = f.stem
        if ver in done:
            continue
        sql = f.read_text(encoding="utf-8")
        conn.execute("BEGIN IMMEDIATE")
        try:
            # executescript would COMMIT implicitly; split statements instead.
            for stmt in _split_sql(sql):
                conn.execute(stmt)
            conn.execute("INSERT INTO schema_migrations VALUES (?, ?)", (ver, to_iso(utcnow())))
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        applied.append(ver)
    return applied


def _split_sql(sql: str) -> list[str]:
    lines = [ln.split("--", 1)[0] if "--" in ln else ln for ln in sql.splitlines()]
    body = "\n".join(lines)
    return [s.strip() for s in body.split(";") if s.strip()]


def audit(conn: sqlite3.Connection, action: str, entity: str, entity_id: str | None = None,
          detail: dict | None = None, actor: str = "user") -> None:
    conn.execute(
        "INSERT INTO audit_log(at, actor, action, entity, entity_id, detail_json) VALUES (?,?,?,?,?,?)",
        (to_iso(utcnow()), actor, action, entity, entity_id, json.dumps(detail or {}, ensure_ascii=False)),
    )


def backup(conn: sqlite3.Connection, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(str(dest))
    with target:
        conn.backup(target)
    target.close()
    return dest


def restore(src: Path, dest_db: Path) -> None:
    """Restore a backup file into dest_db (dest connection must be closed)."""
    source = sqlite3.connect(str(src))
    target = sqlite3.connect(str(dest_db))
    with target:
        source.backup(target)
    source.close()
    target.close()


def open_db(path: Path | str) -> sqlite3.Connection:
    conn = connect(path)
    migrate(conn)
    return conn
