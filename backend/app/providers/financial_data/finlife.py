"""금융감독원 금융상품한눈에 Open API (예금/적금).

Spec page: https://finlife.fss.or.kr/ (Open API). Field names follow the public
spec; verify with a real key via `pfie source test`.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from ...core.security import SecretStr
from ...services.collection.http import HttpClient
from .base import FetchError, FetchResult, OptionRecord, ProductRecord

BASE = "https://finlife.fss.or.kr/finlifeapi/"
ENDPOINT = {"DEPOSIT": "depositProductsSearch.json", "SAVINGS": "savingProductsSearch.json"}
REQUIRED_BASE = ("fin_co_no", "fin_prdt_cd", "kor_co_nm", "fin_prdt_nm")
REQUIRED_OPT = ("fin_co_no", "fin_prdt_cd", "save_trm", "intr_rate_type")


def _rate(v) -> Decimal | None:
    if v in (None, ""):
        return None
    return Decimal(str(v)) / 100


def _day(v: str | None) -> str | None:
    if not v or len(v) < 8:
        return None
    return f"{v[:4]}-{v[4:6]}-{v[6:8]}"


class FinlifeAdapter:
    parser_version = "finlife-1"

    def __init__(self, client: HttpClient, key: SecretStr, *, kind: str = "DEPOSIT",
                 groups: tuple[str, ...] = ("020000", "030300"), source_id: str = "fss_finlife"):
        self.client, self.key, self.kind, self.groups, self.source_id = client, key, kind, groups, source_id

    def fetch(self, cursor: str | None) -> FetchResult:  # snapshot-type: cursor ignored
        res = FetchResult()
        url = BASE + ENDPOINT[self.kind]
        expected = 0
        for grp in self.groups:
            page, max_page = 1, 1
            while page <= max_page:
                try:
                    data = self.client.get_json(url, {"auth": self.key.get(), "topFinGrpNo": grp, "pageNo": page})
                    body = self._validate(data)
                except FetchError as e:
                    res.errors.append(e)
                    break
                max_page = int(body.get("max_page_no") or 1)
                if int(body.get("now_page_no") or page) != page:
                    res.errors.append(FetchError("INVALID", f"paging mismatch group={grp} page={page}"))
                    break
                if page == 1:
                    expected += max_page
                res.pages_fetched += 1
                res.products.extend(self._normalize(body, url))
                page += 1
        res.pages_expected = expected or None
        if res.pages_expected and res.pages_fetched < res.pages_expected and not res.errors:
            res.errors.append(FetchError("INVALID", "missing pages"))
        return res

    def _validate(self, data) -> dict:
        if not isinstance(data, dict) or "result" not in data:
            raise FetchError("INVALID", "missing 'result'")
        body = data["result"]
        if str(body.get("err_cd", "")) != "000":
            code = str(body.get("err_cd"))
            kind = "AUTH" if code in ("010", "011", "020", "021") else "API"
            raise FetchError(kind, f"err_cd={code} {body.get('err_msg', '')}")
        for k in ("baseList", "optionList"):
            if not isinstance(body.get(k), list):
                raise FetchError("INVALID", f"{k} missing")
        for b in body["baseList"]:
            if any(not b.get(f) for f in REQUIRED_BASE):
                raise FetchError("INVALID", "baseList required field missing")
        for o in body["optionList"]:
            if any(not o.get(f) for f in REQUIRED_OPT):
                raise FetchError("INVALID", "optionList required field missing")
        return body

    def _normalize(self, body: dict, url: str) -> list[ProductRecord]:
        opts = defaultdict(list)
        for o in body["optionList"]:
            opts[(o["fin_co_no"], o["fin_prdt_cd"])].append(o)
        out = []
        for b in body["baseList"]:
            key = (b["fin_co_no"], b["fin_prdt_cd"])
            options = []
            for o in opts.get(key, []):
                base = _rate(o.get("intr_rate"))
                if base is None:
                    continue
                rsrv = o.get("rsrv_type")
                options.append(OptionRecord(
                    option_key=f"{o['intr_rate_type']}:{o['save_trm']}:{rsrv or '-'}",
                    rate_type=o["intr_rate_type"], term_months=int(o["save_trm"]), base_rate=base,
                    max_rate=_rate(o.get("intr_rate2")), reserve_type=rsrv))
            ml = b.get("max_limit")
            out.append(ProductRecord(
                product_key=f"{self.source_id}:{key[0]}:{key[1]}", kind=self.kind, institution=b["kor_co_nm"],
                name=b["fin_prdt_nm"], disclosed_on=_day(b.get("dcls_strt_day")), source_url=url,
                options=sorted(options, key=lambda x: x.option_key), join_way=b.get("join_way"),
                special_conditions=b.get("spcl_cnd"), join_deny=str(b.get("join_deny") or ""),
                join_member=b.get("join_member"), max_limit_krw=int(ml) if ml not in (None, "") else None,
                raw={"base": b, "options": opts.get(key, [])}))
        return out
