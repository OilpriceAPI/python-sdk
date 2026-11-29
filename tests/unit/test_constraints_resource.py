"""Unit tests for ConstraintsResource, AsyncConstraintsResource, and CrackSpread benchmark_basis."""

from unittest.mock import AsyncMock, patch

import pytest

from oilpriceapi import AsyncOilPriceAPI, OilPriceAPI
from oilpriceapi.exceptions import ValidationError
from oilpriceapi.metrics_models import CrackSpread, CrackSpreadHistory


class TestConstraintsResource:
    @pytest.fixture
    def client(self):
        return OilPriceAPI(api_key="test_key")

    def test_monitors_without_filters(self, client):
        payload = {
            "monitors": [
                {
                    "id": "us_energy_constraints",
                    "name": "U.S. Energy Constraints Index (National & PADD 1-5)",
                    "region": "north_america",
                    "category": "infrastructure",
                    "api_status": "live_beta",
                    "api_endpoint": "/v1/constraints/us",
                    "related_commodity_codes": ["WTI_USD", "NATURAL_GAS_USD"],
                }
            ],
            "total": 1,
            "filters": {
                "region": None,
                "category": None,
                "available_regions": ["north_america", "europe", "global"],
                "available_categories": [
                    "infrastructure",
                    "power_grid",
                    "waterways_weather",
                    "maritime",
                    "compliance_positioning",
                ],
            },
        }
        with patch.object(client, "request", return_value={"status": "success", "data": payload}) as req:
            result = client.constraints.monitors()

        req.assert_called_once_with(
            method="GET",
            path="/v1/constraints/monitors",
            params=None,
        )
        assert result["total"] == 1
        assert result["monitors"][0]["id"] == "us_energy_constraints"

    def test_monitors_with_filters_normalizes_case(self, client):
        with patch.object(client, "request", return_value={"data": {"monitors": [], "total": 0}}) as req:
            client.constraints.monitors(region="North_America", category="Power_Grid")

        req.assert_called_once_with(
            method="GET",
            path="/v1/constraints/monitors",
            params={"region": "north_america", "category": "power_grid"},
        )

    def test_monitors_rejects_invalid_region_or_category(self, client):
        with pytest.raises(ValidationError, match="Invalid region filter"):
            client.constraints.monitors(region="antarctica")
        with pytest.raises(ValidationError, match="Invalid category filter"):
            client.constraints.monitors(category="unknown")

    def test_us_snapshot(self, client):
        snapshot = {"region": "us", "beta": True, "warnings": []}
        with patch.object(client, "request", return_value={"data": snapshot}) as req:
            result = client.constraints.us()

        req.assert_called_once_with(method="GET", path="/v1/constraints/us")
        assert result["region"] == "us"
        assert result["beta"] is True

    @pytest.mark.parametrize("raw,expected", [(1, 1), (3, 3), ("5", 5), ("padd2", 2), ("PADD4", 4)])
    def test_padd_snapshot_accepts_int_and_string_forms(self, client, raw, expected):
        snapshot = {"region": f"padd{expected}", "beta": True}
        with patch.object(client, "request", return_value={"data": snapshot}) as req:
            result = client.constraints.padd(raw)

        req.assert_called_once_with(method="GET", path=f"/v1/constraints/padd/{expected}")
        assert result["region"] == f"padd{expected}"

    @pytest.mark.parametrize("bad", [0, 6, -1, "padd6", "us", "", True])
    def test_padd_rejects_invalid_values(self, client, bad):
        with pytest.raises(ValidationError):
            client.constraints.padd(bad)

    @pytest.mark.asyncio
    async def test_async_constraints_parity(self):
        client = AsyncOilPriceAPI(api_key="test_key")
        with patch.object(
            client,
            "request",
            new=AsyncMock(
                side_effect=[
                    {"data": {"monitors": [], "total": 0}},
                    {"data": {"region": "us", "beta": True}},
                    {"data": {"region": "padd3", "beta": True}},
                ]
            ),
        ) as req:
            monitors = await client.constraints.monitors(region="europe")
            us = await client.constraints.us()
            padd3 = await client.constraints.padd(3)

        assert monitors["total"] == 0
        assert us["region"] == "us"
        assert padd3["region"] == "padd3"
        assert req.call_args_list[0].kwargs == {
            "method": "GET",
            "path": "/v1/constraints/monitors",
            "params": {"region": "europe"},
        }
        assert req.call_args_list[1].kwargs == {"method": "GET", "path": "/v1/constraints/us"}
        assert req.call_args_list[2].kwargs == {"method": "GET", "path": "/v1/constraints/padd/3"}


def test_crack_spread_models_preserve_benchmark_basis_and_unit():
    crack = CrackSpread.model_validate(
        {
            "spread_type": "diesel",
            "crude_benchmark": "WTI_SPOT_USD",
            "value": 28.4,
            "unit": "USD/bbl",
            "components": {
                "crude": {"code": "WTI_SPOT_USD", "price": 71.2, "unit": "USD/bbl"},
                "product": {"code": "HEATING_OIL_USD", "price": 2.37, "unit": "USD/gal"},
            },
            "benchmark_basis": {
                "WTI_SPOT_USD": "physical_spot",
                "HEATING_OIL_USD": "futures",
            },
            "timestamp": "2026-11-29T12:00:00Z",
            "changes": {},
        }
    )
    assert crack.benchmark_basis == {
        "WTI_SPOT_USD": "physical_spot",
        "HEATING_OIL_USD": "futures",
    }

    history = CrackSpreadHistory.model_validate(
        {
            "spread_type": "diesel",
            "crude_benchmark": "WTI_SPOT_USD",
            "unit": "USD/bbl",
            "benchmark_basis": {
                "WTI_SPOT_USD": "physical_spot",
                "HEATING_OIL_USD": "futures",
            },
            "period": {"start": "2026-11-01", "end": "2026-11-29"},
            "coverage": {"from": "2026-11-01", "to": "2026-11-29", "observations": 1, "complete": True},
            "data_revised_at": None,
            "count": 1,
            "data": [{"date": "2026-11-28", "value": 28.4, "crude": 71.2, "product": 99.6}],
        }
    )
    assert history.unit == "USD/bbl"
    assert history.benchmark_basis == {
        "WTI_SPOT_USD": "physical_spot",
        "HEATING_OIL_USD": "futures",
    }
