"""ABOF bridge: public data + business-experiment budget only. Never personal data."""
from __future__ import annotations

import json
from datetime import datetime

from ...core.clock import to_iso

SCHEMA_VERSION = "pfie-abof-export/1"


def export_public(conn, now: datetime) -> dict:
    series = [
        {"source_id": r["source_id"], "indicator": r["series"], "period": r["period"], "value": r["value"],
         "unit": r["unit"], "collected_at": r["collected_at"], "license": "공공데이터 이용조건 확인"}
        for r in conn.execute("SELECT * FROM series_points ORDER BY source_id, series, period")
    ]
    products = [
        {"source_id": r["source_id"], "product_key": r["product_key"], "kind": r["kind"],
         "institution": r["institution"], "name": r["name"], "published_on": r["disclosed_on"],
         "collected_at": r["last_seen_at"], "source_url": r["source_url"]}
        for r in conn.execute("SELECT * FROM products WHERE source_id IS NOT NULL AND source_id<>'manual'")
    ]
    budget = [{"period": r["period"], "cap_krw": r["cap_krw"], "spent_krw": r["spent_krw"]}
              for r in conn.execute("SELECT * FROM business_budget WHERE approved_at IS NOT NULL")]
    return {"schema": SCHEMA_VERSION, "exported_at": to_iso(now), "public_series": series,
            "public_products": products, "business_experiment_budget": budget}


def export_json(conn, now: datetime) -> str:
    return json.dumps(export_public(conn, now), ensure_ascii=False, indent=2)
