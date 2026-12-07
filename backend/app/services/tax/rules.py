"""Tax Rule storage: effective-dated, versioned, DRAFT/VERIFIED/RETIRED."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from ...core.clock import to_iso, utcnow
from ...core.db import audit, tx


@dataclass(frozen=True)
class TaxRule:
    rule_id: str
    version: int
    rule_type: str
    effective_from: date
    effective_to: date | None
    parameters: dict[str, Any]
    status: str
    source_url: str | None = None
    verified_at: str | None = None
    conditions: dict[str, Any] = field(default_factory=dict)
    jurisdiction: str = "KR"
    note: str | None = None

    @property
    def verified(self) -> bool:
        return self.status == "VERIFIED"

    def covers(self, on: date) -> bool:
        return self.effective_from <= on and (self.effective_to is None or on <= self.effective_to)


class RuleNotFound(LookupError):
    pass


def _row_to_rule(r: sqlite3.Row) -> TaxRule:
    return TaxRule(
        rule_id=r["rule_id"], version=r["version"], rule_type=r["rule_type"],
        effective_from=date.fromisoformat(r["effective_from"]),
        effective_to=date.fromisoformat(r["effective_to"]) if r["effective_to"] else None,
        parameters=json.loads(r["parameters_json"]), status=r["status"],
        source_url=r["source_url"], verified_at=r["verified_at"],
        conditions=json.loads(r["conditions_json"]), jurisdiction=r["jurisdiction"], note=r["note"],
    )


class RuleBook:
    """In-memory set of rules; DB-backed via ``load``."""

    def __init__(self, rules: list[TaxRule]):
        self.rules = rules

    @classmethod
    def load(cls, conn: sqlite3.Connection) -> "RuleBook":
        return cls([_row_to_rule(r) for r in conn.execute("SELECT * FROM tax_rules")])

    def find(self, rule_type: str, on: date) -> TaxRule:
        cands = [r for r in self.rules if r.rule_type == rule_type and r.status != "RETIRED" and r.covers(on)]
        if not cands:
            raise RuleNotFound(f"{rule_type} @ {on}")
        # prefer VERIFIED, then highest version
        cands.sort(key=lambda r: (r.verified, r.version, r.effective_from))
        return cands[-1]


def seed_rules(conn: sqlite3.Connection, path: Path) -> int:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    n = 0
    with tx(conn):
        for r in data["rules"]:
            cur = conn.execute(
                """INSERT OR IGNORE INTO tax_rules(rule_id, version, jurisdiction, rule_type, effective_from,
                   effective_to, source_url, verified_at, conditions_json, parameters_json, status, note)
                   VALUES (?,?,?,?,?,?,?,?,?,?, 'DRAFT', ?)""",
                (r["rule_id"], r["version"], r.get("jurisdiction", "KR"), r["rule_type"], r["effective_from"],
                 r.get("effective_to"), r.get("source_url"), None, json.dumps(r.get("conditions", {})),
                 json.dumps(r["parameters"], ensure_ascii=False), r.get("note")),
            )
            n += cur.rowcount
    return n


def verify_rule(conn: sqlite3.Connection, rule_id: str, version: int, actor: str = "user") -> None:
    """User confirms the rule against the official source -> VERIFIED."""
    with tx(conn):
        cur = conn.execute(
            "UPDATE tax_rules SET status='VERIFIED', verified_at=? WHERE rule_id=? AND version=? AND status='DRAFT'",
            (to_iso(utcnow()), rule_id, version),
        )
        if cur.rowcount != 1:
            raise RuleNotFound(f"DRAFT rule {rule_id} v{version}")
        audit(conn, "verify", "tax_rule", f"{rule_id}:{version}", actor=actor)


def retire_rule(conn: sqlite3.Connection, rule_id: str, version: int) -> None:
    with tx(conn):
        conn.execute("UPDATE tax_rules SET status='RETIRED' WHERE rule_id=? AND version=?", (rule_id, version))
        audit(conn, "retire", "tax_rule", f"{rule_id}:{version}")
