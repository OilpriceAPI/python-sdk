"""Unit tests for sync and async spark spread endpoints (/v1/spreads/spark*)."""

import json
from datetime import date, datetime, timezone
from unittest.mock import Mock, patch

import httpx
import pytest

from oilpriceapi import AsyncOilPriceAPI, OilPriceAPI
from oilpriceapi.exceptions import ValidationError
from oilpriceapi.metrics_models import (
    SparkSpread,
    SparkSpreadAll,
    SparkSpreadHistory,
)

FIXTURE_KEY = "-".join(["fixture", "not", "a", "real", "key"])
UTC = timezone.utc


def _response(status, payload):
    response = Mock()
    response.status_code = status
    response.headers = {}
    text = json.dumps(payload)
    response.json.return_value = payload
    response.text = text
    response.content = text.encode()
    return response


def _sync():
    return OilPriceAPI(api_key=FIXTURE_KEY, max_retries=1)


def _async():
    return AsyncOilPriceAPI(api_key=FIXTURE_KEY, max_retries=1)


def _sent(mock_request):
    assert mock_request.call_count == 1
    kwargs = mock_request.call_args.kwargs
    url = httpx.URL(kwargs["url"])
    return url.path, kwargs.get("params")


FULL_SPARK_BODY = {
    "status": "success",
    "data": {
        "zone": "de_lu",
        "name": "Germany / Luxembourg (DE-LU)",
        "region": "Central Europe",
        "market": "eu",
        "currency": "EUR",
        "unit": "EUR/MWh",
        "derived_metric": True,
        "components_included": True,
        "spark_spread": 24.15,
        "clean_spark_spread": -2.42,
        "srmc": 94.62,
        "fuel_cost_per_mwh": 68.05,
        "carbon_cost_per_mwh": 26.57,
        "carbon_intensity_tco2_per_mwh": 0.3885,
        "implied_market_heat_rate_mmbtu_per_mwh": 8.89,
        "breakeven_efficiency_pct": 54.02,
        "dispatch_signal": "out_of_the_money",
        "plant": {
            "heat_rate_mmbtu_per_mwh": 6.56,
            "thermal_efficiency_pct": 52.0,
            "default_benchmark_used": True,
            "carbon_included": True,
            "chp_thermal_efficiency_pct": 35.0,
        },
        "chp_thermal_credit_per_mwh": 14.58,
        "chp_effective_spread": 12.16,
        "fleet_economics": {
            "capacity_mw": 50.0,
            "currency": "EUR",
            "effective_margin_per_mwh": 12.16,
            "hourly_margin": 608.0,
            "daily_margin_24h": 14592.0,
            "annualized_margin_at_100pct_cf": 5326080.0,
            "btm_self_gen_advantage_per_mwh": 12.16,
        },
        "historical_context": {
            "window_days": 90,
            "observations": 64,
            "mean": 1.15,
            "std": 8.42,
            "z_score": -0.42,
            "percentile": 34.0,
            "regime": "normal",
            "unit": "EUR/MWh",
        },
        "components": {
            "power": {
                "code": "POWER_DE_LU_EUR",
                "price": 92.20,
                "unit": "EUR/MWh",
                "as_of": "2026-12-14T10:00:00Z",
                "collected_at": "2026-12-14T10:05:00Z",
                "source": "ENTSO-E",
            },
            "gas": {
                "code": "DUTCH_TTF_EUR",
                "price": 35.39,
                "unit": "EUR/MWh_th",
                "raw_price": 35.39,
                "raw_unit": "EUR/MWh_th",
                "as_of": "2026-12-14T09:00:00Z",
                "collected_at": "2026-12-14T09:05:00Z",
                "source": "Market Data",
            },
            "carbon": {
                "code": "EU_CARBON_EUR",
                "price": 68.40,
                "unit": "EUR/tCO2",
                "as_of": "2026-12-14T09:00:00Z",
                "collected_at": "2026-12-14T09:05:00Z",
                "source": "Market Data",
            },
        },
        "methodology": {
            "formula": "Power (EUR/MWh) - (Gas_EUR_MWh_th + 0.202 * EUA) / Efficiency",
            "emission_factor": "0.202 tCO2/MWh_th (NCV)",
        },
        "timestamp": "2026-12-14T10:00:00Z",
    },
}

DERIVED_ONLY_SPARK_BODY = {
    "status": "success",
    "data": {
        "zone": "houston",
        "name": "ERCOT Houston",
        "region": "Texas",
        "market": "us",
        "currency": "USD",
        "unit": "USD/MWh",
        "derived_metric": True,
        "components_included": False,
        "spark_spread": 18.40,
        "clean_spark_spread": 18.40,
        "dispatch_signal": "in_the_money",
        "plant": {
            "heat_rate_mmbtu_per_mwh": 7.0,
            "thermal_efficiency_pct": 48.74,
            "default_benchmark_used": True,
            "carbon_included": False,
        },
        "historical_context": {
            "window_days": 90,
            "observations": 75,
            "mean": 11.2,
            "std": 4.5,
            "z_score": 1.6,
            "percentile": 92.0,
            "regime": "wide_margin",
            "unit": "USD/MWh",
        },
        "methodology": {
            "formula": "Power ($/MWh) - (Gas ($/MMBtu) * HeatRate) - OptionalCarbon",
            "emission_factor": "0.05306 tCO2/MMBtu (EPA HHV)",
            "heat_rate_efficiency_identity": "efficiency = 3.412141633 / heat_rate",
        },
        "timestamp": "2026-12-14T10:00:00Z",
    },
}

SPARK_ALL_BODY = {
    "status": "success",
    "data": {
        "market": "all",
        "derived_metric": True,
        "components_included": False,
        "zones_requested": 22,
        "zones_available": 2,
        "spreads": [
            DERIVED_ONLY_SPARK_BODY["data"],
            {
                **DERIVED_ONLY_SPARK_BODY["data"],
                "zone": "gb",
                "name": "Great Britain (UK)",
                "region": "United Kingdom",
                "market": "uk",
                "currency": "GBP",
                "unit": "GBP/MWh",
                "historical_context": None,
            },
        ],
    },
}

SPARK_HISTORICAL_BODY = {
    "status": "success",
    "data": {
        "zone": "de_lu",
        "name": "Germany / Luxembourg (DE-LU)",
        "market": "eu",
        "currency": "EUR",
        "unit": "EUR/MWh",
        "period": {"start": "2026-12-01", "end": "2026-12-14"},
        "coverage": {
            "from": "2026-12-01",
            "to": "2026-12-14",
            "observations": 2,
            "complete": True,
        },
        "data_revised_at": "2026-12-14T00:05:00Z",
        "count": 2,
        "data": [
            {
                "date": "2026-12-13",
                "spark_spread": 22.1,
                "clean_spark_spread": -4.2,
                "srmc": 95.3,
                "power_price": 91.1,
                "gas_price": 35.8,
                "carbon_price": 67.9,
                "implied_market_heat_rate_mmbtu_per_mwh": 8.68,
            },
            {
                "date": "2026-12-14",
                "spark_spread": 24.15,
                "clean_spark_spread": -2.42,
                "srmc": 94.62,
                "power_price": 92.2,
                "gas_price": 35.39,
                "carbon_price": 68.4,
                "implied_market_heat_rate_mmbtu_per_mwh": 8.89,
            },
        ],
    },
}


def test_spark_sync_full_payload_and_params():
    with patch.object(
        httpx.Client, "request", return_value=_response(200, FULL_SPARK_BODY)
    ) as mock_req:
        with _sync() as client:
            res = client.spreads.spark(
                zone="de_lu",
                efficiency=52,
                carbon_price=68.4,
                chp_thermal_efficiency=35,
                capacity_mw=50,
                include_components=True,
            )

    path, params = _sent(mock_req)
    assert path == "/v1/spreads/spark"
    assert params == {
        "zone": "de_lu",
        "efficiency": "52.0",
        "carbon_price": "68.4",
        "chp_thermal_efficiency": "35.0",
        "capacity_mw": "50.0",
        "include_components": "true",
    }
    assert isinstance(res, SparkSpread)
    assert res.zone == "de_lu"
    assert res.derived_metric is True
    assert res.components_included is True
    assert res.clean_spark_spread == -2.42
    assert res.chp_effective_spread == 12.16
    assert res.fleet_economics is not None
    assert res.fleet_economics.hourly_margin == 608.0
    assert res.historical_context is not None
    assert res.historical_context.z_score == -0.42
    assert res.historical_context.regime == "normal"
    assert res.components is not None
    assert res.components["power"].code == "POWER_DE_LU_EUR"
    assert res.timestamp == datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)


def test_spark_sync_derived_only_mode():
    with patch.object(
        httpx.Client, "request", return_value=_response(200, DERIVED_ONLY_SPARK_BODY)
    ) as mock_req:
        with _sync() as client:
            res = client.spreads.spark(zone="houston", heat_rate=7.0, include_components=False)

    path, params = _sent(mock_req)
    assert path == "/v1/spreads/spark"
    assert params == {"zone": "houston", "heat_rate": "7.0", "include_components": "false"}
    assert res.components_included is False
    assert res.components is None
    assert res.srmc is None
    assert res.historical_context is not None
    assert res.historical_context.regime == "wide_margin"


def test_spark_all_sync():
    with patch.object(
        httpx.Client, "request", return_value=_response(200, SPARK_ALL_BODY)
    ) as mock_req:
        with _sync() as client:
            res = client.spreads.spark_all(market="US", include_components=False)

    path, params = _sent(mock_req)
    assert path == "/v1/spreads/spark/all"
    assert params == {"market": "us", "include_components": "false"}
    assert isinstance(res, SparkSpreadAll)
    assert res.zones_requested == 22
    assert res.zones_available == 2
    assert [s.zone for s in res.spreads] == ["houston", "gb"]


def test_spark_historical_sync():
    with patch.object(
        httpx.Client, "request", return_value=_response(200, SPARK_HISTORICAL_BODY)
    ) as mock_req:
        with _sync() as client:
            res = client.spreads.spark_historical(
                zone="de_lu",
                efficiency=0.52,
                start_date=date(2026, 12, 1),
                end_date="2026-12-14",
            )

    path, params = _sent(mock_req)
    assert path == "/v1/spreads/spark/historical"
    assert params == {
        "zone": "de_lu",
        "efficiency": "0.52",
        "start_date": "2026-12-01",
        "end_date": "2026-12-14",
    }
    assert isinstance(res, SparkSpreadHistory)
    assert res.count == 2
    assert res.coverage.complete is True
    assert res.data[0].date == date(2026, 12, 13)
    assert res.data[1].clean_spark_spread == -2.42


@pytest.mark.asyncio
async def test_spark_async_all_three_routes():
    with patch.object(
        httpx.AsyncClient,
        "request",
        side_effect=[
            _response(200, DERIVED_ONLY_SPARK_BODY),
            _response(200, SPARK_ALL_BODY),
            _response(200, SPARK_HISTORICAL_BODY),
        ],
    ):
        async with _async() as client:
            single = await client.spreads.spark(zone="houston", include_components=False)
            matrix = await client.spreads.spark_all(market="eu")
            hist = await client.spreads.spark_historical(
                zone="de_lu", start_date="2026-12-01", end_date="2026-12-14"
            )

    assert isinstance(single, SparkSpread)
    assert single.components_included is False
    assert isinstance(matrix, SparkSpreadAll)
    assert len(matrix.spreads) == 2
    assert isinstance(hist, SparkSpreadHistory)
    assert hist.count == 2


def test_spark_local_validation_errors():
    with _sync() as client:
        with pytest.raises(ValidationError):
            client.spreads.spark(zone="houston", heat_rate=7.0, efficiency=52)
        with pytest.raises(ValidationError):
            client.spreads.spark(zone="houston", heat_rate=2.0)
        with pytest.raises(ValidationError):
            client.spreads.spark(zone="houston", efficiency=95.0)
        with pytest.raises(ValidationError):
            client.spreads.spark(zone="houston", capacity_mw=0.01)
        with pytest.raises(ValidationError):
            client.spreads.spark(zone="houston", include_components="false")  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            client.spreads.spark_all(market="apac")
        with pytest.raises(ValidationError):
            client.spreads.spark_historical(
                zone="de_lu", start_date="2026-12-14", end_date="2026-12-01"
            )
