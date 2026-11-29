"""
Asynchronous OilPriceAPI Client

Async/await support for high-performance applications.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, List, Optional, Union, cast

import httpx

logger = logging.getLogger(__name__)

from ._body import decode_json_body
from ._subscriptions_common import unwrap_data
from ._url import resolve_api_url
from .async_resources import (
    AsyncAlertsResource,
    AsyncAnalyticsResource,
    AsyncBunkerFuelsResource,
    AsyncCommoditiesResource,
    AsyncDataQualityResource,
    AsyncDataSourcesResource,
    AsyncDieselResource,
    AsyncDrillingIntelligenceResource,
    AsyncEnergyIntelligenceResource,
    AsyncForecastsResource,
    AsyncFuelSurchargeResource,
    AsyncFuturesResource,
    AsyncIndicatorsResource,
    AsyncRigCountsResource,
    AsyncSpreadsResource,
    AsyncStorageResource,
    AsyncSubscriptionsResource,
    AsyncWebhooksResource,
    AsyncWellProductionResource,
)
from .exceptions import (
    ConfigurationError,
    OilPriceAPIError,
    error_from_exception,
    error_from_response,
)
from .models import HistoricalPrice, HistoricalResponse, MarketBrief, Price
from .resource_validators import format_date
from .resources.constraints import AsyncConstraintsResource
from .retry import (
    RetryStrategy,
    mark_ambiguous_write,
    validated_base_url,
    validated_max_retries,
    validated_timeout,
)


class AsyncOilPriceAPI:
    """Asynchronous client for OilPriceAPI.

    Provides async/await support for all API operations.

    Args:
        api_key: API key for authentication
        base_url: Base URL for API
        timeout: Request timeout in seconds
        max_retries: Total request ATTEMPTS, not retries after the first.
            Must be at least 1; anything less raises ConfigurationError.
        retry_on: Status codes to retry on. An explicit empty list is honoured.

    Retry safety: POST and PATCH are sent exactly once -- a timeout, transport
    error or 5xx is ambiguous, so replaying could duplicate the write. Pass
    ``idempotent=True`` to ``request()`` to opt back in.

    Example:
        >>> async with AsyncOilPriceAPI() as client:
        ...     price = await client.prices.get("BRENT_CRUDE_USD")
        ...     print(f"Brent: ${price.value:.2f}")
    """

    DEFAULT_BASE_URL = "https://api.oilpriceapi.com"
    DEFAULT_TIMEOUT = 30
    DEFAULT_MAX_RETRIES = 3
    DEFAULT_RETRY_CODES = [429, 500, 502, 503, 504]

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        retry_on: Optional[List[int]] = None,
        headers: Optional[Dict[str, str]] = None,
        max_connections: int = 100,
        max_keepalive_connections: int = 20,
        app_url: Optional[str] = None,
        app_name: Optional[str] = None,
        enable_telemetry: bool = False,
    ):
        # Get API key
        self.api_key = api_key or os.environ.get("OILPRICEAPI_KEY")
        if not self.api_key:
            raise ConfigurationError(
                "API key required. Set OILPRICEAPI_KEY environment variable or pass api_key parameter."
            )

        # Configuration
        # Explicit None checks, not `or`, on every one of these four lines.
        # #115 fixed the two below and left these two, so `timeout=0` silently
        # became 30 and `base_url=""` silently became production (#120).
        self.base_url = (
            self.DEFAULT_BASE_URL if base_url is None else validated_base_url(base_url)
        )
        self.timeout = self.DEFAULT_TIMEOUT if timeout is None else validated_timeout(timeout)
        # Explicit None checks, not `or` (#104) -- see OilPriceAPI.__init__.
        self.max_retries = (
            self.DEFAULT_MAX_RETRIES if max_retries is None else validated_max_retries(max_retries)
        )
        self.retry_on = (
            list(self.DEFAULT_RETRY_CODES) if retry_on is None else list(retry_on)
        )
        self.max_connections = max_connections
        self.max_keepalive_connections = max_keepalive_connections
        self.app_url = app_url
        self.app_name = app_name

        # Initialize retry strategy
        self._retry_strategy = RetryStrategy(max_retries=self.max_retries, retry_on=self.retry_on)

        # Build headers
        import sys

        from .version import SDK_NAME, SDK_VERSION

        python_version = (
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        )
        self.headers = {
            "Authorization": f"Token {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"{SDK_NAME}/{SDK_VERSION} python/{python_version}",
            "X-SDK-Name": SDK_NAME,
            "X-SDK-Version": SDK_VERSION,
            "X-SDK-Language": "python",
            "X-Client-Type": "sdk",
        }

        # Add optional usage-attribution headers.
        if self.app_url:
            self.headers["X-App-URL"] = self.app_url
        if self.app_name:
            self.headers["X-App-Name"] = self.app_name

        if headers:
            self.headers.update(headers)

        # Client will be created in __aenter__ or when needed
        self._client: Optional[httpx.AsyncClient] = None

        # Initialize resources
        self.prices = AsyncPricesResource(self)
        self.historical = AsyncHistoricalResource(self)
        self.diesel = AsyncDieselResource(self)
        self.alerts = AsyncAlertsResource(self)
        self.commodities = AsyncCommoditiesResource(self)
        self.futures = AsyncFuturesResource(self)
        self.storage = AsyncStorageResource(self)
        self.rig_counts = AsyncRigCountsResource(self)
        self.bunker_fuels = AsyncBunkerFuelsResource(self)
        self.analytics = AsyncAnalyticsResource(self)
        self.forecasts = AsyncForecastsResource(self)
        self.data_quality = AsyncDataQualityResource(self)
        self.drilling = AsyncDrillingIntelligenceResource(self)
        # US well production aggregates + per-well beta data (#50).
        self.well_production = AsyncWellProductionResource(self)
        self.ei = AsyncEnergyIntelligenceResource(self)
        self.webhooks = AsyncWebhooksResource(self)
        self.data_sources = AsyncDataSourcesResource(self)
        # Agent watch subscriptions + event polling (#3245 Phase 2).
        self.subscriptions = AsyncSubscriptionsResource(self)
        # Server-calculated spreads and market indicators (#99).
        self.spreads = AsyncSpreadsResource(self)
        self.indicators = AsyncIndicatorsResource(self)
        # LTL + parcel carrier fuel surcharges (#101).
        self.fuel_surcharge = AsyncFuelSurchargeResource(self)
        # Energy Supply Constraints monitors and US/PADD indices (/v1/constraints/*).
        self.constraints = AsyncConstraintsResource(self)

        # WebSocket price-update namespace (requires the [stream] extra).
        # Lazily imports `websockets` only when a stream is actually opened.
        from .streaming import AsyncStreamNamespace

        self.stream = AsyncStreamNamespace(self)

        # Initialize telemetry (opt-in, disabled by default)
        from .telemetry import Telemetry

        self._telemetry = Telemetry(enabled=enable_telemetry)

    async def _ensure_client(self):
        """
        Ensure HTTP client is created with connection pooling.

        Configures connection limits to prevent resource exhaustion under
        concurrent load. Max 100 concurrent connections prevents spawning
        unlimited connections, while keeping 20 alive improves performance
        for subsequent requests.
        """
        if self._client is None:
            limits = httpx.Limits(
                max_connections=self.max_connections,
                max_keepalive_connections=self.max_keepalive_connections,
            )

            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers=self.headers,
                timeout=self.timeout,
                limits=limits,
                follow_redirects=True,
            )

    async def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        idempotent: Optional[bool] = None,
        **kwargs,
    ) -> Union[Dict[str, Any], List[Any]]:
        """Make async HTTP request to API.

        Args:
            idempotent: Assert that repeating this request is safe. Without it,
                a non-idempotent method (POST, PATCH) is sent exactly once and
                never replayed after an ambiguous outcome (#104).
        """
        await self._ensure_client()
        assert self._client is not None  # set by _ensure_client

        # Pin the request to the configured API origin. A raw path may not
        # move the destination host, because the API key rides on this client
        # and would go with it (#102).
        url = resolve_api_url(self.base_url, path)

        # Retry logic
        import time as _time

        start_time = _time.time()
        last_exception: Optional[OilPriceAPIError] = None
        for attempt in range(self.max_retries):
            try:
                logger.debug(
                    f"Async API request: {method} {url} (attempt {attempt + 1}/{self.max_retries})"
                )

                response = await self._client.request(
                    method=method, url=url, params=params, json=json_data, **kwargs
                )

                logger.debug(f"Async API response: {response.status_code} for {method} {url}")

                if 200 <= response.status_code < 300:
                    self._track_telemetry(
                        operation=self._sanitize_path(method, path),
                        duration=_time.time() - start_time,
                        success=True,
                    )
                    return decode_json_body(response)
                if response.status_code == 429:
                    retry_after = response.headers.get("Retry-After")
                    logger.warning(
                        f"Rate limit exceeded. Limit: {response.headers.get('X-RateLimit-Limit')}, "
                        f"Remaining: {response.headers.get('X-RateLimit-Remaining')}"
                    )

                    # Auto-retry with Retry-After if we have attempts left
                    if self._retry_strategy.should_retry(
                        attempt, 429, response.headers, method=method, idempotent=idempotent
                    ):
                        wait_time = self._retry_strategy.bounded_wait(
                            retry_after, self._retry_strategy.calculate_wait_time(attempt)
                        )
                        logger.info(
                            f"Rate limited. Retrying in {wait_time}s (attempt {attempt + 1}/{self.max_retries})"
                        )
                        await asyncio.sleep(wait_time)
                        continue
                elif response.status_code >= 500:
                    if self._retry_strategy.should_retry(
                        attempt,
                        response.status_code,
                        response.headers,
                        method=method,
                        idempotent=idempotent,
                    ):
                        wait_time = self._retry_strategy.calculate_wait_time(attempt)
                        self._retry_strategy.log_retry(
                            attempt,
                            f"Server error {response.status_code}",
                            wait_time,
                            is_async=True,
                        )
                        await asyncio.sleep(wait_time)
                        continue
                error = error_from_response(
                    response,
                    commodity=params.get("commodity") if params else None,
                )
                # A 5xx is ambiguous, not a refusal: a gateway can return 502
                # after the origin already committed. The write was correctly
                # sent once and not replayed -- tell the caller the outcome is
                # unknown so they reconcile instead of assuming it failed
                # (#116). 4xx and 429 refused the request outright, so nothing
                # landed and there is nothing to reconcile.
                if response.status_code >= 500 and not self._retry_strategy.is_replay_safe(
                    method, idempotent
                ):
                    raise mark_ambiguous_write(error, method)
                raise error

            except httpx.TimeoutException as error:
                last_exception = error_from_exception(
                    error,
                    api_key=self.api_key,
                    timeout=self.timeout,
                )
                if self._retry_strategy.should_retry_on_exception(
                    attempt, method=method, idempotent=idempotent
                ):
                    wait_time = self._retry_strategy.calculate_wait_time(attempt)
                    self._retry_strategy.log_retry(
                        attempt, "Request timeout", wait_time, is_async=True
                    )
                    await asyncio.sleep(wait_time)
                    continue
                if not self._retry_strategy.is_replay_safe(method, idempotent):
                    raise mark_ambiguous_write(last_exception, method)
                raise last_exception
            except httpx.RequestError as error:
                last_exception = error_from_exception(
                    error,
                    api_key=self.api_key,
                )
                if self._retry_strategy.should_retry_on_exception(
                    attempt, method=method, idempotent=idempotent
                ):
                    wait_time = self._retry_strategy.calculate_wait_time(attempt)
                    self._retry_strategy.log_retry(
                        attempt,
                        f"Request error: {error.__class__.__name__}",
                        wait_time,
                        is_async=True,
                    )
                    await asyncio.sleep(wait_time)
                    continue
                if not self._retry_strategy.is_replay_safe(method, idempotent):
                    raise mark_ambiguous_write(last_exception, method)
                raise last_exception

        if last_exception:
            self._track_telemetry(
                operation=self._sanitize_path(method, path),
                duration=_time.time() - start_time,
                success=False,
                error_type=type(last_exception).__name__,
            )
            raise last_exception

        raise OilPriceAPIError("Max retries exceeded")

    def _track_telemetry(self, **fields: Any) -> None:
        """
        Record a telemetry event without ever affecting the request result.

        Telemetry is opt-in and best effort: a failure inside the collector
        must never change, delay, or fail an API call (#105).
        """
        try:
            self._telemetry.track_request(**fields)
        except Exception:  # pragma: no cover - telemetry must never surface
            logger.debug("Telemetry tracking failed", exc_info=True)

    @staticmethod
    def _sanitize_path(method: str, path: str) -> str:
        """Strip resource IDs from path for telemetry privacy."""
        import re

        sanitized = re.sub(
            r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "/:id", path
        )
        sanitized = re.sub(r"/\d+", "/:id", sanitized)
        return f"{method} {sanitized}"

    async def market_brief(
        self,
        codes: List[str],
        narrative: bool = False,
    ) -> MarketBrief:
        """Get a multi-commodity structured (+ optional narrative) market brief.

        Composes existing price/forecast data for the given commodity codes into
        a single structured summary (#3245 Phase 1a). Counts as one request.

        Args:
            codes: Commodity codes to include (e.g. ["BRENT_CRUDE_USD", "WTI"]).
            narrative: When True, request a natural-language narrative as well.

        Returns:
            A MarketBrief model.
        """
        params: Dict[str, Any] = {"codes": ",".join(codes)}
        if narrative:
            params["narrative"] = "true"

        response = await self.request(
            method="GET",
            path="/v1/market-brief",
            params=params,
        )
        return MarketBrief(**unwrap_data(response))

    async def close(self):
        """Close the HTTP client and stop telemetry."""
        try:
            self._telemetry.close()
        except Exception:  # pragma: no cover - telemetry must never surface
            logger.debug("Telemetry close failed", exc_info=True)
        if self._client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self):
        """Async context manager entry."""
        await self._ensure_client()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close()


class AsyncPricesResource:
    """Async resource for current prices."""

    #: See PricesResource.MAX_CODES_PER_REQUEST — the API caps one request at
    #: 20 codes and bills it once. Verified against production 2026-08-23.
    MAX_CODES_PER_REQUEST = 20

    def __init__(self, client: AsyncOilPriceAPI):
        self.client = client

    @staticmethod
    def _to_price(price_data: Dict[str, Any]) -> Price:
        """Map one API price row onto the Price model.

        An absent ``code`` maps to ``""`` and is never back-filled with the
        requested code (#127) — see PricesResource._to_price for why. Kept
        signature-identical to the sync mapper so the two cannot drift.

        Casts are for mypy; pydantic does the real validation.
        """
        return Price(
            commodity=cast(str, price_data.get("code", "")),
            value=cast(float, price_data.get("price")),
            currency=price_data.get("currency", "USD"),
            unit=cast(str, price_data.get("unit", "barrel")),
            timestamp=cast(datetime, price_data.get("created_at")),
        )

    async def _fetch_batch(self, codes: List[str]) -> List[Price]:
        """One request for up to MAX_CODES_PER_REQUEST codes.

        One code returns a flat ``data`` object; two or more return
        ``data.prices[]``.
        """
        response = await self.client.request(
            method="GET",
            path="/v1/prices/latest",
            params={"by_code": ",".join(codes)},
        )
        data = response.get("data", response) if isinstance(response, dict) else response

        if isinstance(data, dict) and "prices" in data:
            rows = data["prices"]
        else:
            rows = [data]

        return [self._to_price(row) for row in rows]

    async def get(self, commodity: str) -> Price:
        """Get current price for commodity."""
        response = await self.client.request(
            method="GET", path="/v1/prices/latest", params={"by_code": commodity}
        )

        if isinstance(response, dict) and "data" in response:
            price_data = response["data"]
        else:
            price_data = response

        # Single mapper for every async price read, so this path cannot drift
        # from _fetch_batch (it previously carried its own copy, including its
        # own `code` fallback to the requested commodity — #127).
        # Note: API should provide 'unit' field. If missing, _to_price defaults
        # to 'barrel' for backwards compatibility, which may be incorrect for
        # non-oil commodities.
        return self._to_price(price_data)

    async def get_multiple(
        self, commodities: List[str], raise_on_error: bool = False, return_failures: bool = False
    ) -> Union[List[Price], tuple[List[Price], List[tuple[str, str]]]]:
        """Get prices for multiple commodities concurrently.

        Args:
            commodities: List of commodity codes
            raise_on_error: If True, raise exception on first failure. If False, skip failed commodities.
            return_failures: If True, return tuple of (prices, failures). Failures is list of (commodity, error_message).

        Returns:
            List of Price objects, or tuple of (prices, failures) if return_failures=True

        Raises:
            OilPriceAPIError: If raise_on_error=True and any commodity fails
        """

        # api#7240: batch first, THEN fan out. Previously this issued one
        # request per code concurrently, which spent quota per code and could
        # trip the 60-per-60s rate limit instantly on a long list. Chunks of 20
        # are still gathered concurrently, so 25 codes cost 2 requests, not 25.
        chunks = [
            commodities[i : i + self.MAX_CODES_PER_REQUEST]
            for i in range(0, len(commodities), self.MAX_CODES_PER_REQUEST)
        ]
        results = await asyncio.gather(
            *(self._fetch_batch(chunk) for chunk in chunks), return_exceptions=True
        )

        prices = []
        failures = []

        for chunk, result in zip(chunks, results, strict=False):
            if isinstance(result, list):
                prices.extend(result)
                continue
            if raise_on_error:
                raise result
            # The API rejects the WHOLE request when any code in it is unknown,
            # so retry this chunk per code to say which one was at fault.
            retry = await asyncio.gather(
                *(self.get(code) for code in chunk), return_exceptions=True
            )
            for code, item in zip(chunk, retry, strict=False):
                if isinstance(item, Price):
                    prices.append(item)
                else:
                    failures.append((code, str(item)))

        if return_failures:
            return prices, failures
        return prices

    async def get_all(self) -> List[Price]:
        """Get price records available to the current account."""
        response = await self.client.request(method="GET", path="/v1/prices/all")

        if isinstance(response, dict) and "data" in response:
            prices_data = response["data"]
        else:
            prices_data = response

        return [Price(**price_data) for price_data in prices_data]


class AsyncHistoricalResource:
    """Async resource for historical data."""

    def __init__(self, client: AsyncOilPriceAPI):
        self.client = client

    async def get(
        self,
        commodity: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        interval: str = "daily",
        page: int = 1,
        per_page: int = 100,
        type_name: str = "spot_price",
    ) -> HistoricalResponse:
        """Get historical price data."""
        params = {
            "commodity": commodity,
            "interval": interval,
            "page": page,
            "per_page": min(per_page, 1000),
            "by_type": type_name,
        }

        if start_date is not None:
            params["start_date"] = format_date(start_date)
        if end_date is not None:
            params["end_date"] = format_date(end_date)

        response = await self.client.request(
            method="GET", path="/v1/prices/past_year", params=params
        )

        # Parse response - handle nested structure
        # API returns: {"status": "success", "data": {"prices": [...]}}
        if (
            isinstance(response, dict)
            and isinstance(response.get("data"), dict)
            and "prices" in response["data"]
        ):
            prices_data = response["data"]["prices"]
        elif isinstance(response, dict) and isinstance(response.get("data"), list):
            prices_data = response["data"]
        else:
            prices_data = response if isinstance(response, list) else []

        # Create HistoricalPrice objects
        prices = []
        for price_data in prices_data:
            if isinstance(price_data, dict):
                # Map API fields to model fields
                mapped_data = {
                    "created_at": price_data.get("created_at"),
                    "commodity_name": price_data.get("code", price_data.get("commodity_name")),
                    "price": price_data.get("price"),
                    "unit_of_measure": price_data.get("unit", "barrel"),
                    "type_name": price_data.get("type", "spot_price"),
                }
                prices.append(HistoricalPrice(**mapped_data))

        return HistoricalResponse(success=True, data=prices, meta=None)  # Simplified for now

    async def get_all(
        self,
        commodity: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        interval: str = "daily",
    ) -> List[HistoricalPrice]:
        """Get all historical data with automatic pagination."""
        all_prices = []
        page = 1

        while True:
            response = await self.get(
                commodity=commodity,
                start_date=start_date,
                end_date=end_date,
                interval=interval,
                page=page,
                per_page=1000,
            )

            all_prices.extend(response.data)

            # Check if we got a full page (might be more)
            if len(response.data) < 1000:
                break

            page += 1

        return all_prices

    async def iter_pages(
        self,
        commodity: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        interval: str = "daily",
        per_page: int = 100,
    ) -> AsyncGenerator[List[HistoricalPrice], None]:
        """Async iterate through pages of historical data.

        Memory-efficient async iterator for large datasets.

        Example:
            >>> async for page_data in client.historical.iter_pages("BRENT_CRUDE_USD"):
            ...     for price in page_data:
            ...         print(f"{price.created_at}: {price.price}")
        """
        page = 1

        while True:
            response = await self.get(
                commodity=commodity,
                start_date=start_date,
                end_date=end_date,
                interval=interval,
                page=page,
                per_page=per_page,
            )

            if response.data:
                yield response.data

            if len(response.data) < per_page:
                break

            page += 1
