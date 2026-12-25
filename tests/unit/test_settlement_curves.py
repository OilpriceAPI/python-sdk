"""UK NBP gas and Irish power: two routes only, and a settlement-curve shape.

``GET /v1/futures/{slug}`` returns the whole curve for one trading date and
``/historical`` returns one contract. There is no /curve, /ohlc, /intraday or
/spreads route for these two families.
"""

import asyncio
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from oilpriceapi import AsyncOilPriceAPI, OilPriceAPI
from oilpriceapi.exceptions import FuturesContractError
from oilpriceapi.resources._futures_slug import normalize_futures_slug

CURVE = {
    "currency": "GBp",
    "unit": "pence per therm",
    "trade_date": "2026-12-23",
    "contracts": [
        {"contract": "2027-Q1", "period": "quarter", "settlement": 161.73, "derived": True}
    ],
}


def call(kind, method, *args, response=CURVE, **kwargs):
    """Run a futures method on the sync or async client; return (result, mock)."""
    if kind == "sync":
        client = OilPriceAPI(api_key="test_key")
        with patch.object(client, "request", return_value=response) as request:
            return getattr(client.futures, method)(*args, **kwargs), request
    client = AsyncOilPriceAPI(api_key="test_key")
    request = AsyncMock(return_value=response)
    with patch.object(client, "request", new=request):
        return asyncio.run(getattr(client.futures, method)(*args, **kwargs)), request


pytestmark = pytest.mark.parametrize("kind", ["sync", "async"])


@pytest.mark.parametrize(
    "contract,slug",
    [
        ("nbp-gas", "nbp-gas"),
        ("NBP", "nbp-gas"),
        ("irish-power", "irish-power"),
        ("ISEM", "irish-power"),
    ],
)
@pytest.mark.parametrize("method", ["settlement_curve", "latest", "curve"])
def test_curve_uses_the_base_route(kind, method, contract, slug):
    result, request = call(kind, method, contract)
    assert request.call_args.kwargs["path"] == f"/v1/futures/{slug}"
    assert result == CURVE


def test_curve_sends_the_trading_date(kind):
    _, request = call(kind, "settlement_curve", "NBP", date=date(2026, 12, 23))
    assert request.call_args.kwargs["params"] == {"date": "2026-12-23"}


def test_history_sends_contract_and_dates(kind):
    payload = {
        "contract": "2027-Q1",
        "settlements": [{"trade_date": "2026-12-23", "settlement": 161.73}],
    }
    result, request = call(
        kind,
        "settlement_history",
        "nbp-gas",
        "2027-Q1",
        start_date="2026-12-01",
        end_date=date(2026, 12, 23),
        response=payload,
    )
    assert request.call_args.kwargs == {
        "method": "GET",
        "path": "/v1/futures/nbp-gas/historical",
        "params": {
            "contract": "2027-Q1",
            "start_date": "2026-12-01",
            "end_date": "2026-12-23",
        },
    }
    assert result == payload


@pytest.mark.parametrize("method", ["historical", "ohlc", "intraday", "calendar_spreads"])
def test_methods_without_a_route_refuse_and_name_the_working_call(kind, method):
    with pytest.raises(FuturesContractError, match="settlement_history"):
        call(kind, method, "nbp-gas")


@pytest.mark.parametrize("method,args", [("settlement_curve", ()), ("settlement_history", ("2027-01",))])
def test_other_families_are_refused(kind, method, args):
    with pytest.raises(FuturesContractError, match="nbp-gas"):
        call(kind, method, "brent", *args)


def test_blank_history_contract_is_refused(kind):
    with pytest.raises(FuturesContractError, match="2027-Q1"):
        call(kind, "settlement_history", "nbp-gas", " ")


def test_day_ahead_price_code_is_not_a_futures_contract(kind):
    with pytest.raises(FuturesContractError):
        normalize_futures_slug("NATURAL_GAS_NBP_DAY_AHEAD_GBP")
