"""Product snapshots and change detection."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from ...core.db import tx
from ...providers.financial_data.base import ProductRecord, SeriesPoint

WATCHED = ("name", "join_way", "special_conditions", "join_deny", "join_member", "max_limit_krw", "sale_status")


def canonical(p: ProductRecord) -> dict:
    return {
        "kind": p.kind, "institution": p.institution, "name": p.name, "join_way": p.join_way,
        "special_conditions": p.special_conditions, "join_deny": p.join_deny, "join_member": p.join_member,
        "max_limit_krw": p.max_limit_krw, "disclosed_on": p.disclosed_on, "sale_status": "ON_SALE",
        "options": {o.option_key: {"rate_type": o.rate_type, "term_months": o.term_months,
                                   "base_rate": str(o.base_rate), "max_rate": str(o.max_rate) if o.max_rate is not None else None,
                                   "reserve_type": o.reserve_type} for o in p.options},
    }


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass
class UpsertStats:
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    changes: list[tuple[str, str, str | None, str | None]] = field(default_factory=list)
    off_sale: int = 0


def _diff(old: dict, new: dict) -> list[tuple[str, str | None, str | None]]:
    out = []
    for f in WATCHED:
        if old.get(f) != new.get(f):
            out.append((f, _s(old.get(f)), _s(new.get(f))))
    oo, no = old.get("options", {}), new.get("options", {})
    for k in sorted(set(oo) | set(no)):
        a, b = oo.get(k), no.get(k)
        if a is None:
            out.append((f"option[{k}]", None, "added"))
        elif b is None:
            out.append((f"option[{k}]", "removed", None))
        else:
            for f in ("base_rate", "max_rate", "term_months"):
                if a.get(f) != b.get(f):
                    out.append((f"option[{k}].{f}", _s(a.get(f)), _s(b.get(f))))
    return out


def _s(v) -> str | None:
    return None if v is None else str(v)


def upsert_products(conn, source_id: str, records: list[ProductRecord], *, collected_at: str,
                    parser_version: str, full_snapshot: bool = False) -> UpsertStats:
    st = UpsertStats()
    seen = set()
    with tx(conn):
        for p in records:
            seen.add(p.product_key)
            payload = canonical(p)
            h = payload_hash(payload)
            prev = conn.execute("SELECT raw_hash, payload_json FROM product_snapshots WHERE product_key=? "
                                "ORDER BY id DESC LIMIT 1", (p.product_key,)).fetchone()
            if prev and prev["raw_hash"] == h:
                st.unchanged += 1
                conn.execute("UPDATE products SET last_seen_at=?, sale_status='ON_SALE' WHERE product_key=?",
                             (collected_at, p.product_key))
                continue
            conn.execute("INSERT OR IGNORE INTO product_snapshots(product_key, disclosed_on, collected_at, raw_hash,"
                         " parser_version, source_url, payload_json) VALUES (?,?,?,?,?,?,?)",
                         (p.product_key, p.disclosed_on, collected_at, h, parser_version, p.source_url,
                          json.dumps(payload, ensure_ascii=False)))
            if prev:
                st.changed += 1
                for f, a, b in _diff(json.loads(prev["payload_json"]), payload):
                    st.changes.append((p.product_key, f, a, b))
                    conn.execute("INSERT INTO product_changes(product_key, detected_at, field, old_value, new_value)"
                                 " VALUES (?,?,?,?,?)", (p.product_key, collected_at, f, a, b))
            else:
                st.new += 1
            conn.execute(
                """INSERT INTO products(product_key, source_id, kind, institution, name, join_way, special_conditions,
                   join_deny, join_member, max_limit_krw, disclosed_on, source_url, first_seen_at, last_seen_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(product_key) DO UPDATE SET kind=excluded.kind, institution=excluded.institution,
                   name=excluded.name, join_way=excluded.join_way, special_conditions=excluded.special_conditions,
                   join_deny=excluded.join_deny, join_member=excluded.join_member, max_limit_krw=excluded.max_limit_krw,
                   disclosed_on=excluded.disclosed_on, source_url=excluded.source_url,
                   last_seen_at=excluded.last_seen_at, sale_status='ON_SALE'""",
                (p.product_key, source_id, p.kind, p.institution, p.name, p.join_way, p.special_conditions,
                 p.join_deny, p.join_member, p.max_limit_krw, p.disclosed_on, p.source_url, collected_at, collected_at))
            conn.execute("DELETE FROM product_options WHERE product_key=?", (p.product_key,))
            conn.executemany("INSERT INTO product_options VALUES (?,?,?,?,?,?,?)",
                             [(p.product_key, o.option_key, o.rate_type, o.term_months, str(o.base_rate),
                               str(o.max_rate) if o.max_rate is not None else None, o.reserve_type)
                              for o in p.options])
        if full_snapshot:
            gone = conn.execute("SELECT product_key FROM products WHERE source_id=? AND sale_status='ON_SALE'",
                                (source_id,)).fetchall()
            for g in gone:
                if g["product_key"] not in seen:
                    conn.execute("UPDATE products SET sale_status='NOT_LISTED' WHERE product_key=?", (g["product_key"],))
                    conn.execute("INSERT INTO product_changes(product_key, detected_at, field, old_value, new_value)"
                                 " VALUES (?,?,?,?,?)", (g["product_key"], collected_at, "sale_status", "ON_SALE",
                                                          "NOT_LISTED"))
                    st.off_sale += 1
    return st


def upsert_points(conn, source_id: str, points: list[SeriesPoint], collected_at: str) -> int:
    with tx(conn):
        n = 0
        for p in points:
            cur = conn.execute("INSERT OR IGNORE INTO series_points VALUES (?,?,?,?,?,?)",
                               (source_id, p.series, p.period, str(p.value), p.unit, collected_at))
            n += cur.rowcount
    return n
