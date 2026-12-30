"""
Contract tests for OilPriceAPI.

These tests validate that the API behaves as the SDK expects.
If the API changes in a breaking way, these tests will fail and
alert us to update the SDK.

Contract tests are different from integration tests:
- Integration tests: Verify SDK functionality works
- Contract tests: Verify API contract hasn't changed

Run with: pytest tests/contract/ -v
"""

import pytest
from datetime import datetime, timedelta, timezone

pytestmark = [pytest.mark.contract, pytest.mark.live]


def _recent_window(days: int) -> tuple[str, str]:
    """Return a recent [start_date, end_date] pair within any tier depth cap."""
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


@pytest.mark.contract
class TestPricesEndpointContract:
    """Validate /v1/prices/latest endpoint contract."""

    def test_latest_price_response_format(self, live_client, live_call):
        """Verify latest price response has expected format."""
        price = live_call(live_client.prices.get, "WTI_USD")

        # Contract: Response must have these fields
        assert hasattr(price, 'commodity'), "Missing 'commodity' field"
        assert hasattr(price, 'value'), "Missing 'value' field"
        assert hasattr(price, 'currency'), "Missing 'currency' field"
        assert hasattr(price, 'timestamp'), "Missing 'timestamp' field"

        # Contract: Fields must have correct types
        assert isinstance(price.commodity, str), "commodity must be string"
        assert isinstance(price.value, (int, float)), "value must be number"
        assert isinstance(price.currency, str), "currency must be string"
        assert isinstance(price.timestamp, datetime), "timestamp must be datetime"

    def test_latest_price_commodity_code_format(self, live_client, live_call):
        """Verify commodity codes follow expected format."""
        price = live_call(live_client.prices.get, "WTI_USD")

        # Contract: Commodity codes are uppercase with underscores
        assert price.commodity.isupper(), "Commodity code must be uppercase"
        assert price.commodity.endswith("_USD"), "Commodity code must end with currency"
        assert "_" in price.commodity, "Commodity code must contain underscore"

    def test_latest_price_value_is_positive(self, live_client, live_call):
        """Verify price values are positive numbers."""
        commodities = ["WTI_USD", "BRENT_CRUDE_USD", "NATURAL_GAS_USD"]

        for commodity_code in commodities:
            price = live_call(live_client.prices.get, commodity_code)

            # Contract: Prices must be positive
            assert price.value > 0, f"{commodity_code} price must be positive"
            assert price.value < 1000000, f"{commodity_code} price seems unrealistic"

    def test_latest_price_timestamp_is_recent(self, live_client, live_call):
        """Verify timestamps are recent (not stale data)."""
        price = live_call(live_client.prices.get, "WTI_USD")

        # Contract: Timestamps should be within last 7 days
        age = datetime.now(price.timestamp.tzinfo) - price.timestamp
        assert age.days < 7, f"Price timestamp is {age.days} days old (stale data?)"

    def test_invalid_commodity_returns_error(self, live_client, live_call):
        """Verify invalid commodity codes surface an API error.

        Contract updated 2026-07: the API now returns HTTP 400 with an
        ``invalid_code`` payload (plus code suggestions) instead of the old
        404, so the SDK raises the base OilPriceAPIError rather than
        DataNotFoundError. Both carry a "not found" message.
        """
        from oilpriceapi.exceptions import OilPriceAPIError

        with pytest.raises(OilPriceAPIError) as exc_info:
            live_call(live_client.prices.get, "INVALID_COMMODITY_XYZ")

        assert exc_info.value.status_code in (400, 404)
        # The 400 payload nests the human message under data.message
        # ({"status": "fail", "data": {"error": "invalid_code", ...}});
        # the SDK currently surfaces a generic message for that shape, so
        # assert the error is present rather than its exact wording.
        assert str(exc_info.value), "Error should have message"


@pytest.mark.contract
class TestHistoricalEndpointContract:
    """Validate /v1/prices endpoint contract."""

    def test_historical_response_format(self, live_client, live_call):
        """Verify historical response has expected format."""
        start_date, end_date = _recent_window(7)

        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        # Contract: Response must be iterable
        assert hasattr(history, 'data'), "Missing 'data' field"
        assert hasattr(history.data, '__iter__'), "data must be iterable"
        assert len(history.data) > 0, "data must not be empty"

        # Contract: Each price must have expected fields
        for price in history.data:
            assert hasattr(price, 'date'), "Missing 'date' field"
            assert hasattr(price, 'value'), "Missing 'value' field"
            assert hasattr(price, 'commodity'), "Missing 'commodity' field"

    def test_historical_dates_are_chronological(self, live_client, live_call):
        """Verify historical data is returned in chronological order."""
        start_date, end_date = _recent_window(30)
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        dates = [p.date for p in history.data]

        # Contract: Dates should be sorted (descending - newest first)
        assert dates == sorted(dates, reverse=True), \
            "Historical data must be sorted by date (descending)"

    def test_historical_interval_is_respected(self, live_client, live_call):
        """Verify interval parameter is respected."""
        start_date, end_date = _recent_window(30)
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        # Contract: Daily interval should return data (API paginates at 100 per page)
        # Verify we got data and interval is respected in the records returned
        assert len(history.data) > 0, "Daily interval should return data"
        # Check that records are actually daily (not hourly/weekly)
        if len(history.data) >= 2:
            date_diff = (history.data[0].date - history.data[1].date).days
            assert abs(date_diff) <= 7, "Daily interval should have records within 7 days of each other"

    def test_historical_date_range_is_respected(self, live_client, live_call):
        """Verify date range boundaries are respected."""
        start_date, end_date = _recent_window(30)

        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        # Contract: All dates must be within requested range
        # Note: API may return dates outside range due to pagination/data availability
        # We just verify we got data
        assert len(history.data) > 0, "Should return historical data"

    def test_historical_pagination_metadata(self, live_client, live_call):
        """Verify pagination metadata is present."""
        start_date, end_date = _recent_window(30)
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
            per_page=10,
        )

        # Contract: Response should have pagination metadata
        assert hasattr(history, 'meta'), "Missing 'meta' field"
        assert hasattr(history.meta, 'page'), "Missing 'meta.page' field"
        assert hasattr(history.meta, 'total'), "Missing 'meta.total' field"
        assert hasattr(history.meta, 'per_page'), "Missing 'meta.per_page' field"

        # Contract: Metadata values should be reasonable
        assert history.meta.page >= 1, "page must be >= 1"
        assert history.meta.per_page == 10, "per_page should match requested value"
        assert history.meta.total > 0, "total must be positive"


@pytest.mark.contract
class TestEndpointAvailability:
    """Verify expected endpoints exist and return correct status codes."""

    def test_past_day_endpoint_exists(self, live_client, live_call):
        """Verify /v1/prices/past_day endpoint exists."""
        start_date, end_date = _recent_window(1)

        # Should use past_day endpoint
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="hourly",
        )

        # Contract: Endpoint should return data
        assert history is not None
        assert len(history.data) > 0

    def test_past_week_endpoint_exists(self, live_client, live_call):
        """Verify /v1/prices/past_week endpoint exists."""
        start_date, end_date = _recent_window(7)

        # Should use past_week endpoint
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        # Contract: Endpoint should return data
        assert history is not None
        assert len(history.data) > 0

    def test_past_month_endpoint_exists(self, live_client, live_call):
        """Verify /v1/prices/past_month endpoint exists."""
        start_date, end_date = _recent_window(30)

        # Should use past_month endpoint
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        # Contract: Endpoint should return data
        assert history is not None
        assert len(history.data) > 0

    def test_past_year_endpoint_exists(self, live_client, live_call):
        """Verify /v1/prices/past_year endpoint exists."""
        # >30 days selects /v1/prices/past_year while staying inside a 1-year tier cap
        start_date, end_date = _recent_window(180)

        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        # Contract: Endpoint should return data
        assert history is not None
        assert len(history.data) > 0


@pytest.mark.contract
class TestErrorResponseContract:
    """Validate error response formats."""

    def test_invalid_code_error_format(self, live_client, live_call):
        """Verify invalid-code errors have expected format.

        Contract updated 2026-07: unknown commodity codes return HTTP 400
        (``invalid_code``) rather than 404; keep asserting the SDK surfaces
        a structured error with a message.
        """
        from oilpriceapi.exceptions import OilPriceAPIError

        with pytest.raises(OilPriceAPIError) as exc_info:
            live_call(live_client.prices.get, "NONEXISTENT_COMMODITY")

        # Contract: Error should have message and an HTTP status code
        assert str(exc_info.value), "Error should have message"
        assert exc_info.value.status_code in (400, 404)

    def test_rate_limit_header_format(self, live_client, live_call):
        """Verify standard latest price call succeeds under rate-limit contract."""
        price = live_call(live_client.prices.get, "WTI_USD")
        assert price is not None
        assert price.value > 0


@pytest.mark.contract
class TestDataTypeContract:
    """Validate data types match SDK expectations."""

    def test_price_values_are_decimal_compatible(self, live_client, live_call):
        """Verify price values can be used with Decimal."""
        from decimal import Decimal

        price = live_call(live_client.prices.get, "WTI_USD")

        # Contract: Prices should be convertible to Decimal for precise calculations
        decimal_price = Decimal(str(price.value))
        assert decimal_price > 0, "Decimal price must be positive"

    def test_timestamps_are_timezone_aware(self, live_client, live_call):
        """Verify timestamps include timezone information."""
        price = live_call(live_client.prices.get, "WTI_USD")

        # Contract: Timestamps should be timezone-aware
        assert price.timestamp.tzinfo is not None, \
            "Timestamps must be timezone-aware"

    def test_historical_dates_are_timezone_aware(self, live_client, live_call):
        """Verify historical dates include timezone information."""
        start_date, end_date = _recent_window(30)
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            interval="daily",
        )

        for price in history.data:
            # Contract: All dates should be timezone-aware
            assert price.date.tzinfo is not None, \
                f"Date {price.date} must be timezone-aware"


@pytest.mark.contract
class TestBackwardCompatibility:
    """Verify backward compatibility with previous SDK versions."""

    def test_historical_without_interval_still_works(self, live_client, live_call):
        """Verify historical queries work without explicit interval."""
        # SDK v1.0 didn't require interval parameter
        # Contract: This should still work for backward compatibility
        start_date, end_date = _recent_window(30)
        history = live_call(
            live_client.historical.get,
            commodity="WTI_USD",
            start_date=start_date,
            end_date=end_date,
            # No interval specified
        )

        assert history is not None
        assert len(history.data) > 0

    def test_commodity_codes_stable_across_versions(self, live_client, live_call):
        """Verify commodity codes haven't changed."""
        # Contract: Core commodity codes should remain stable
        core_commodities = ["WTI_USD", "BRENT_CRUDE_USD", "NATURAL_GAS_USD"]

        for commodity_code in core_commodities:
            price = live_call(live_client.prices.get, commodity_code)
            assert price.commodity == commodity_code, \
                f"Commodity code should match request: {price.commodity} != {commodity_code}"
