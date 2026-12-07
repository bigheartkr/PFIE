"""한국은행 ECOS Open API - StatisticSearch (time series).

URL form: https://ecos.bok.or.kr/api/StatisticSearch/{KEY}/json/kr/{start}/{end}/{STAT}/{CYCLE}/{FROM}/{TO}/{ITEM}
Verify stat/item codes in the ECOS developer guide before activating.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from ...core.security import SecretStr
from ...services.collection.http import HttpClient
from .base import FetchError, FetchResult, SeriesPoint

BASE = "https://ecos.bok.or.kr/api/StatisticSearch"
PAGE = 1000


def _next_month(p: str) -> str:
    y, m = int(p[:4]), int(p[4:6])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{y:04d}{m:02d}"


class EcosAdapter:
    parser_version = "ecos-1"

    def __init__(self, client: HttpClient, key: SecretStr, series: list[dict], *, until: str,
                 default_from: str = "202001"):
        self.client, self.key, self.series, self.until, self.default_from = client, key, series, until, default_from

    def fetch(self, cursor: str | None) -> FetchResult:
        res = FetchResult()
        start = _next_month(cursor) if cursor else self.default_from
        if start > self.until:
            return res
        last = cursor
        for s in self.series:
            url = f"{BASE}/{self.key.get()}/json/kr/1/{PAGE}/{s['stat_code']}/{s.get('cycle', 'M')}/{start}/{self.until}"
            if s.get("item_code"):
                url += f"/{s['item_code']}"
            try:
                data = self.client.get_json(url)
                rows = self._validate(data)
            except FetchError as e:
                res.errors.append(e)
                continue
            res.pages_fetched += 1
            for r in rows:
                try:
                    v = Decimal(str(r["DATA_VALUE"]).replace(",", ""))
                except (InvalidOperation, KeyError):
                    res.errors.append(FetchError("INVALID", f"bad DATA_VALUE in {s['name']}"))
                    continue
                res.points.append(SeriesPoint(s["name"], r["TIME"], v, r.get("UNIT_NAME")))
                last = max(last or "", r["TIME"])
        res.last_period = last
        return res

    @staticmethod
    def _validate(data) -> list[dict]:
        if not isinstance(data, dict):
            raise FetchError("INVALID", "not an object")
        if "RESULT" in data:
            code = data["RESULT"].get("CODE", "")
            if code == "INFO-200":  # 해당하는 데이터가 없습니다
                return []
            kind = "AUTH" if code in ("INFO-100", "ERROR-300") else "API"
            raise FetchError(kind, f"{code} {data['RESULT'].get('MESSAGE', '')}")
        body = data.get("StatisticSearch")
        if not isinstance(body, dict) or not isinstance(body.get("row"), list):
            raise FetchError("INVALID", "StatisticSearch.row missing")
        total = int(body.get("list_total_count", len(body["row"])))
        if total > len(body["row"]):
            raise FetchError("INVALID", f"paging incomplete {len(body['row'])}/{total}")
        for r in body["row"]:
            if "TIME" not in r or "DATA_VALUE" not in r:
                raise FetchError("INVALID", "row missing TIME/DATA_VALUE")
        return body["row"]
