"""T01 상품 수집: finlife/ECOS 정상 파싱, HTML/빈 응답/페이징 누락/API 오류 감지, 변경 감지."""
import json
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest

from app.core.security import SecretStr
from app.providers.financial_data.base import FetchError
from app.providers.financial_data.ecos import EcosAdapter
from app.providers.financial_data.finlife import FinlifeAdapter
from app.services.collection.http import HttpClient
from app.services.collection.snapshot import upsert_products

from .conftest import FIX

HOSTS = {"finlife.fss.or.kr", "ecos.bok.or.kr"}


def client_with(handler):
    return HttpClient(HOSTS, transport=httpx.MockTransport(handler), sleep=lambda s: None)


def finlife_json(**over):
    d = json.loads((FIX / "finlife_deposit_p1.json").read_text(encoding="utf-8"))
    d["result"].update(over)
    return d


def test_finlife_parses_products_and_options():
    c = client_with(lambda req: httpx.Response(200, json=finlife_json()))
    res = FinlifeAdapter(c, SecretStr("KEY"), groups=("020000",)).fetch(None)
    assert not res.errors and len(res.products) == 2
    p = {x.name: x for x in res.products}["가상 정기예금"]
    assert p.product_key == "fss_finlife:0010001:WR0001A" and p.disclosed_on == "2026-12-01"
    assert [(o.term_months, o.base_rate, o.max_rate) for o in p.options] == [
        (12, Decimal("0.03"), Decimal("0.032")), (24, Decimal("0.029"), Decimal("0.031"))]
    b = {x.name: x for x in res.products}["가상 회전예금"]
    assert len(b.options) == 1  # null rate option dropped


@pytest.mark.parametrize("resp,code", [
    (httpx.Response(200, text="<html><body>점검중</body></html>", headers={"content-type": "text/html"}), "INVALID"),
    (httpx.Response(200, text=""), "INVALID"),
    (httpx.Response(200, text="{not json"), "INVALID"),
    (httpx.Response(200, json={"result": {"err_cd": "010", "err_msg": "미등록 인증키"}}), "AUTH"),
    (httpx.Response(200, json={"result": {"err_cd": "000", "baseList": []}}), "INVALID"),
])
def test_finlife_detects_bad_responses(resp, code):
    c = client_with(lambda req: resp)
    res = FinlifeAdapter(c, SecretStr("KEY"), groups=("020000",)).fetch(None)
    assert res.failed and res.errors[0].code == code


def test_finlife_paging_gap_is_partial():
    def handler(req):
        page = int(req.url.params["pageNo"])
        if page == 1:
            return httpx.Response(200, json=finlife_json(max_page_no="2", now_page_no="1"))
        return httpx.Response(200, json=finlife_json(max_page_no="2", now_page_no="1"))  # wrong page echoed
    res = FinlifeAdapter(client_with(handler), SecretStr("KEY"), groups=("020000",)).fetch(None)
    assert res.partial and "paging" in str(res.errors[0])


def test_ecos_series_and_no_data():
    def handler(req):
        if "722Y001" in req.url.path:
            return httpx.Response(200, json=json.loads((FIX / "ecos_base_rate.json").read_text(encoding="utf-8")))
        return httpx.Response(200, json={"RESULT": {"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}})
    series = [{"name": "base_rate", "stat_code": "722Y001", "item_code": "0101000"},
              {"name": "cpi", "stat_code": "901Y009", "item_code": "0"}]
    res = EcosAdapter(client_with(handler), SecretStr("SECRETKEY"), series, until="202611").fetch("202608")
    assert not res.errors and [p.value for p in res.points] == [Decimal("2.5"), Decimal("2.5"), Decimal("2.25")]
    assert res.last_period == "202611"


def test_ecos_incomplete_paging():
    body = json.loads((FIX / "ecos_base_rate.json").read_text(encoding="utf-8"))
    body["StatisticSearch"]["list_total_count"] = 5000
    res = EcosAdapter(client_with(lambda r: httpx.Response(200, json=body)), SecretStr("K"),
                      [{"name": "x", "stat_code": "722Y001"}], until="202611").fetch(None)
    assert res.failed and "paging" in str(res.errors[0])


def test_change_detection(conn):
    c = client_with(lambda req: httpx.Response(200, json=finlife_json()))
    ad = FinlifeAdapter(c, SecretStr("KEY"), groups=("020000",))
    t1 = "2026-12-01T00:00:00Z"
    st = upsert_products(conn, "fss_finlife_deposit", ad.fetch(None).products, collected_at=t1, parser_version="x")
    assert st.new == 2
    st = upsert_products(conn, "fss_finlife_deposit", ad.fetch(None).products, collected_at=t1, parser_version="x")
    assert st.unchanged == 2 and st.new == 0
    assert conn.execute("SELECT COUNT(*) FROM product_snapshots").fetchone()[0] == 2
    body = finlife_json()
    body["result"]["optionList"][0]["intr_rate"] = 2.8
    c2 = client_with(lambda req: httpx.Response(200, json=body))
    st = upsert_products(conn, "fss_finlife_deposit", FinlifeAdapter(c2, SecretStr("KEY"), groups=("020000",)).fetch(None).products,
                         collected_at="2026-12-02T00:00:00Z", parser_version="x", full_snapshot=True)
    assert st.changed == 1
    assert ("fss_finlife:0010001:WR0001A", "option[S:12:-].base_rate", "0.03", "0.028") in st.changes
