"""
OilPriceAPI Client

Main client class for interacting with OilPriceAPI.
"""

import logging
import os
import time
import warnings
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

import httpx

if TYPE_CHECKING:
    from .visualization import PriceVisualizer

logger = logging.getLogger(__name__)

from ._body import decode_json_body
from ._etag_cache import ETagCache, ETagCacheEntry
from ._subscriptions_common import unwrap_data
from ._url import resolve_api_url
from .exceptions import (
    BillingWarning,
    ConfigurationError,
    OilPriceAPIError,
    ValidationError,
    billing_warning_from_headers,
    error_from_exception,
    error_from_response,
)
from .models import DataConnectorPrice, MarketBrief
from .resources.alerts import AlertsResource
from .resources.analysis import AnalysisResource
from .resources.analytics import AnalyticsResource
from .resources.bunker_fuels import BunkerFuelsResource
from .resources.commodities import CommoditiesResource
from .resources.constraints import ConstraintsResource
from .resources.data_quality import DataQualityResource
from .resources.data_sources import DataSourcesResource
from .resources.demo import DemoResource
from .resources.diesel import DieselResource
from .resources.drilling import DrillingIntelligenceResource
from .resources.ei import EnergyIntelligenceResource
from .resources.forecasts import ForecastsResource
from .resources.fuel_surcharge import FuelSurchargeResource
from .resources.futures import FuturesResource
from .resources.historical import HistoricalResource
from .resources.indicators import IndicatorsResource
from .resources.prices import PricesResource
from .resources.rig_counts import RigCountsResource
from .resources.spreads import SpreadsResource
from .resources.storage import StorageResource
from .resources.subscriptions import SubscriptionsResource
from .resources.webhooks import WebhooksResource
from .resources.well_production import WellProductionResource
from .retry import (
    RetryStrategy,
    mark_ambiguous_write,
    validated_base_url,
    validated_max_retries,
    validated_timeout,
)
from .verification import (
    DEFAULT_JWKS_TTL_SECONDS,
    DEFAULT_VERIFY_URL,
    ED25519_ALGORITHM,
    HEADER_CONTENT_SHA256,
    HEADER_KEY_ID,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    HEADER_VERIFY_URL,
    JWKSCache,
    SignatureReceipt,
    compute_content_sha256,
    extract_signature_headers,
    has_cryptography,
    parse_signature_receipt,
)
from .verification import verify_response as _verify_response_offline


class OilPriceAPI:
    """Main synchronous client for OilPriceAPI.

    Thread Safety: The underlying httpx.Client is thread-safe and can be used
    from multiple threads. However, you should not modify client attributes
    (like headers) after initialization when using from multiple threads.

    Resource Management: Always use context managers (with statement) or
    explicitly call close() to ensure proper cleanup of network resources.
    Do not rely on __del__ for cleanup as it is non-deterministic.

    Args:
        api_key: API key for authentication. If not provided, uses OILPRICEAPI_KEY env var.
        base_url: Base URL for API. Defaults to production.
        timeout: Request timeout in seconds. Defaults to 30.
        max_retries: Total request ATTEMPTS, not retries after the first.
            Defaults to 3. Must be at least 1; pass 1 for a single attempt with
            no retries. Anything less, or a non-int, raises ConfigurationError
            rather than being silently replaced by the default.
        retry_on: Status codes to retry on. Defaults to [429, 500, 502, 503, 504].
            An explicit empty list is honoured and disables status-code retries.

    Retry safety: a non-idempotent method (POST, PATCH) is sent exactly ONCE.
    A timeout, a transport error or a 5xx is an ambiguous outcome — the server
    may have committed the write before the response was lost — so replaying it
    could create a duplicate. Idempotent methods (GET, HEAD, OPTIONS, TRACE,
    PUT, DELETE) still retry as before, and a 429 still retries any method
    because it is an outright refusal. Pass ``idempotent=True`` to ``request()``
    to opt a specific write back into retrying.

    Example:
        >>> # Recommended: Use context manager for automatic cleanup
        >>> with OilPriceAPI() as client:
        ...     price = client.prices.get("BRENT_CRUDE_USD")
        ...     print(f"Brent: ${price.value:.2f}")

        >>> # Or explicitly manage lifecycle
        >>> client = OilPriceAPI()
        >>> try:
        ...     price = client.prices.get("BRENT_CRUDE_USD")
        ... finally:
        ...     client.close()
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
        app_url: Optional[str] = None,
        app_name: Optional[str] = None,
        enable_telemetry: bool = False,
        *,
        verify_responses: bool = False,
        jwks_ttl: float = DEFAULT_JWKS_TTL_SECONDS,
        on_billing_warning: Optional[Callable[[BillingWarning], Any]] = None,
        warn_on_billing_headers: bool = False,
        enable_etag_cache: bool = True,
        etag_cache_max_entries: int = 256,
    ):
        # Get API key from parameter or environment
        self.api_key = api_key or os.environ.get("OILPRICEAPI_KEY")
        if not self.api_key:
            logger.error("API key not provided - client initialization failed")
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
        # max_retries=0 and retry_on=[] used to be discarded the same way (#104).
        self.max_retries = (
            self.DEFAULT_MAX_RETRIES if max_retries is None else validated_max_retries(max_retries)
        )
        self.retry_on = (
            list(self.DEFAULT_RETRY_CODES) if retry_on is None else list(retry_on)
        )

        # Initialize retry strategy
        self._retry_strategy = RetryStrategy(max_retries=self.max_retries, retry_on=self.retry_on)

        logger.debug(
            f"Initialized OilPriceAPI client: base_url={self.base_url}, "
            f"timeout={self.timeout}s, max_retries={self.max_retries}"
        )

        # Store telemetry settings
        self.app_url = app_url
        self.app_name = app_name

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

        # Create HTTP client
        self._client = httpx.Client(
            base_url=self.base_url,
            headers=self.headers,
            timeout=self.timeout,
            follow_redirects=True,
        )

        # Initialize resources
        self.prices = PricesResource(self)
        self.historical = HistoricalResource(self)
        self.diesel = DieselResource(self)
        self.alerts = AlertsResource(self)
        self.commodities = CommoditiesResource(self)
        self.futures = FuturesResource(self)
        self.storage = StorageResource(self)
        self.rig_counts = RigCountsResource(self)
        self.bunker_fuels = BunkerFuelsResource(self)
        self.analytics = AnalyticsResource(self)
        self.analysis = AnalysisResource(self)
        self.forecasts = ForecastsResource(self)
        self.data_quality = DataQualityResource(self)
        self.drilling = DrillingIntelligenceResource(self)
        # US well production aggregates + per-well beta data (#50).
        self.well_production = WellProductionResource(self)
        self.ei = EnergyIntelligenceResource(self)
        self.webhooks = WebhooksResource(self)
        self.data_sources = DataSourcesResource(self)
        # Agent watch subscriptions + event polling (#3245 Phase 2).
        self.subscriptions = SubscriptionsResource(self)
        # Server-calculated spreads and market indicators (#99).
        self.spreads = SpreadsResource(self)
        self.indicators = IndicatorsResource(self)
        # Public, no-auth demo endpoints (/v1/demo/*).
        self.demo = DemoResource(self)
        # LTL + parcel carrier fuel surcharges (#101).
        self.fuel_surcharge = FuelSurchargeResource(self)
        # Energy Supply Constraints monitors and US/PADD indices (/v1/constraints/*).
        self.constraints = ConstraintsResource(self)

        # Visualization is optional and built on first use of ``viz`` (#151):
        # constructing a client must not import matplotlib or warn about it.
        self._viz: Optional["PriceVisualizer"] = None

        # Initialize telemetry (opt-in, disabled by default)
        from .telemetry import Telemetry

        self._telemetry = Telemetry(enabled=enable_telemetry)

        # Cryptographic signature verification, proactive billing warnings, and ETag cache
        self._verify_responses = bool(verify_responses)
        self._jwks_cache = JWKSCache(
            jwks_url=f"{self.base_url.rstrip('/')}/.well-known/jwks.json",
            ttl_seconds=jwks_ttl,
            timeout=self.timeout,
        )
        self.last_signature_receipt: Optional[SignatureReceipt] = None
        self._last_raw_response_body: Optional[bytes] = None
        self._last_response_headers: Dict[str, str] = {}

        self._on_billing_warning = on_billing_warning
        self._warn_on_billing_headers = bool(warn_on_billing_headers)
        self.last_billing_warning: Optional[BillingWarning] = None

        self._enable_etag_cache = bool(enable_etag_cache)
        self._etag_cache = ETagCache(max_entries=etag_cache_max_entries)

    @property
    def viz(self) -> "PriceVisualizer":
        """Tufte-style charts, built on first access.

        Building the visualizer imports nothing optional and never warns. If
        matplotlib is missing, each plotting method raises ``ImportError``
        naming the extra: ``pip install 'oilpriceapi[viz]'``.
        """
        if self._viz is None:
            from .visualization import PriceVisualizer

            self._viz = PriceVisualizer(self)
        return self._viz

    @staticmethod
    def _extract_str_headers(response: Any) -> Dict[str, str]:
        raw_headers = getattr(response, "headers", None)
        if not isinstance(raw_headers, Mapping):
            return {}
        return {
            str(k): v
            for k, v in raw_headers.items()
            if isinstance(k, str) and isinstance(v, str)
        }

    @staticmethod
    def _get_header_ci(headers: Mapping[str, str], name: str) -> Optional[str]:
        target = name.lower()
        for k, v in headers.items():
            if k.lower() == target and v.strip():
                return v.strip()
        return None

    @staticmethod
    def _extract_raw_bytes(response: Any) -> Optional[bytes]:
        raw = getattr(response, "content", None)
        if isinstance(raw, bytes):
            return raw
        if isinstance(raw, bytearray):
            return bytes(raw)
        return None

    def _prepare_etag_request(
        self,
        method: str,
        url: str,
        params: Optional[Dict[str, Any]],
        kwargs: Dict[str, Any],
    ) -> Tuple[Optional[str], Dict[str, Any]]:
        if not self._enable_etag_cache or method.upper() != "GET":
            return None, kwargs
        cache_key = ETagCache.make_key(method, url, params)
        cached = self._etag_cache.get(cache_key)
        if cached is None:
            return cache_key, kwargs
        existing_headers = kwargs.get("headers")
        if isinstance(existing_headers, Mapping) and any(
            str(k).lower() == "if-none-match" for k in existing_headers
        ):
            return cache_key, kwargs
        merged_headers = dict(existing_headers) if isinstance(existing_headers, Mapping) else {}
        merged_headers["If-None-Match"] = cached.etag
        updated_kwargs = dict(kwargs)
        updated_kwargs["headers"] = merged_headers
        return cache_key, updated_kwargs

    def _process_billing_headers(self, response: Any) -> None:
        warning = billing_warning_from_headers(getattr(response, "headers", None))
        self.last_billing_warning = warning
        if warning is None:
            return
        logger.warning(str(warning))
        if self._warn_on_billing_headers:
            warnings.warn(str(warning), UserWarning, stacklevel=3)
        if self._on_billing_warning is not None:
            self._on_billing_warning(warning)

    def _process_signature_headers(
        self, response: Any, *, path: str
    ) -> Tuple[Optional[SignatureReceipt], Optional[bytes], Dict[str, str]]:
        str_headers = self._extract_str_headers(response)
        raw_bytes = self._extract_raw_bytes(response)
        self._last_raw_response_body = raw_bytes
        self._last_response_headers = str_headers
        receipt = parse_signature_receipt(str_headers, raw_body=raw_bytes)
        if (
            receipt is not None
            and self._verify_responses
            and raw_bytes is not None
            and path.rstrip("/") != "/v1/verify"
        ):
            receipt = self.verify_response(raw_bytes, str_headers, online_fallback=True)
        self.last_signature_receipt = receipt
        return receipt, raw_bytes, str_headers

    def _handle_not_modified(
        self,
        response: Any,
        cache_key: Optional[str],
    ) -> Tuple[Dict[str, Any], httpx.Headers]:
        self._process_billing_headers(response)
        response_headers = self._extract_str_headers(response)
        if cache_key is not None:
            cached = self._etag_cache.record_hit(cache_key)
            if cached is not None:
                merged_headers = dict(cached.headers)
                merged_headers.update(response_headers)
                new_etag = self._get_header_ci(response_headers, "etag")
                if new_etag and new_etag != cached.etag:
                    self._etag_cache.set(
                        cache_key,
                        ETagCacheEntry(
                            etag=new_etag,
                            body=cached.body,
                            raw_body=cached.raw_body,
                            headers=merged_headers,
                            signature_receipt=cached.signature_receipt,
                        ),
                    )
                fresh_receipt = parse_signature_receipt(
                    response_headers, raw_body=cached.raw_body
                )
                self._last_raw_response_body = cached.raw_body
                self._last_response_headers = merged_headers
                self.last_signature_receipt = fresh_receipt or cached.signature_receipt
                return cached.body, httpx.Headers(merged_headers)
        raw_headers = getattr(response, "headers", None)
        if isinstance(raw_headers, httpx.Headers):
            return {}, raw_headers
        return {}, httpx.Headers(response_headers)

    def clear_etag_cache(self) -> None:
        """Clear the in-memory ETag conditional GET cache."""
        self._etag_cache.clear()

    @property
    def etag_cache_stats(self) -> Dict[str, int]:
        """Return ETag cache hit, miss, and entry counts."""
        return self._etag_cache.stats

    def verify_signature(
        self,
        *,
        timestamp: str,
        signature: str,
        body: Optional[Union[bytes, bytearray, str]] = None,
        content_sha256: Optional[str] = None,
        key_id: Optional[str] = None,
        verify_url: Optional[str] = None,
    ) -> SignatureReceipt:
        """Verify a response signature online via ``POST /v1/verify``.

        Useful when the optional ``cryptography`` extra is not installed.
        """
        if body is None and content_sha256 is None:
            raise ValidationError(
                "Provide either 'body' or 'content_sha256' to verify_signature()",
                field="content_sha256",
                status_code=None,
            )

        payload: Dict[str, Any] = {
            "timestamp": str(timestamp),
            "signature": signature,
        }
        computed_sha: Optional[str] = None
        if content_sha256 is not None:
            payload["content_sha256"] = content_sha256.strip().lower()
            computed_sha = payload["content_sha256"]
        elif isinstance(body, (bytes, bytearray)):
            computed_sha = compute_content_sha256(body)
            payload["content_sha256"] = computed_sha
        else:
            assert isinstance(body, str)
            computed_sha = compute_content_sha256(body)
            payload["body"] = body

        if key_id is not None:
            payload["key_id"] = key_id

        response = self.request(
            method="POST",
            path="/v1/verify",
            json_data=payload,
            idempotent=True,
        )
        data = unwrap_data(response)
        valid = bool(data.get("valid", False))
        return SignatureReceipt(
            verified=valid,
            key_id=data.get("key_id") or key_id,
            timestamp=str(data.get("timestamp") or timestamp),
            content_sha256=data.get("content_sha256") or computed_sha,
            signature=signature,
            verify_url=verify_url or DEFAULT_VERIFY_URL,
            algorithm=str(data.get("algorithm") or ED25519_ALGORITHM),
            method="online_api",
            reason=None if valid else str(data.get("reason") or "Online signature verification failed"),
            verified_at=data.get("verified_at"),
        )

    def verify_response(
        self,
        raw_body: Union[bytes, bytearray, str],
        headers: Mapping[str, Any],
        *,
        online_fallback: bool = True,
        jwks: Optional[Mapping[str, Any]] = None,
    ) -> SignatureReceipt:
        """Verify an API response's Ed25519 signature.

        Uses local offline Ed25519 verification against cached JWKS when the
        optional ``cryptography`` extra is installed, and falls back to
        ``POST /v1/verify`` when ``online_fallback=True``.
        """
        if has_cryptography():
            return _verify_response_offline(
                raw_body,
                headers,
                jwks=jwks,
                jwks_cache=self._jwks_cache,
            )

        if not online_fallback:
            return _verify_response_offline(
                raw_body,
                headers,
                jwks=jwks,
                jwks_cache=self._jwks_cache,
            )

        extracted = extract_signature_headers(headers) or {}
        key_id = extracted.get(HEADER_KEY_ID)
        timestamp = extracted.get(HEADER_TIMESTAMP)
        signature = extracted.get(HEADER_SIGNATURE)
        header_sha = extracted.get(HEADER_CONTENT_SHA256)
        verify_url = extracted.get(HEADER_VERIFY_URL, DEFAULT_VERIFY_URL)
        computed_sha = compute_content_sha256(raw_body)

        if not timestamp or not signature:
            return SignatureReceipt(
                verified=False,
                key_id=key_id,
                timestamp=timestamp,
                content_sha256=computed_sha,
                signature=signature,
                verify_url=verify_url,
                method="online_api",
                reason="Missing required signature headers (timestamp or signature)",
            )
        if header_sha is not None and header_sha.lower() != computed_sha:
            return SignatureReceipt(
                verified=False,
                key_id=key_id,
                timestamp=timestamp,
                content_sha256=computed_sha,
                signature=signature,
                verify_url=verify_url,
                method="online_api",
                reason="Content SHA-256 mismatch: response body was modified",
            )

        return self.verify_signature(
            timestamp=timestamp,
            signature=signature,
            content_sha256=computed_sha,
            key_id=key_id,
            verify_url=verify_url,
        )

    def verify_last_response(
        self,
        *,
        online_fallback: bool = True,
        jwks: Optional[Mapping[str, Any]] = None,
    ) -> Optional[SignatureReceipt]:
        """Verify the most recent signed API response received by this client."""
        if self._last_raw_response_body is None or not self._last_response_headers:
            return self.last_signature_receipt
        if extract_signature_headers(self._last_response_headers) is None:
            return None
        receipt = self.verify_response(
            self._last_raw_response_body,
            self._last_response_headers,
            online_fallback=online_fallback,
            jwks=jwks,
        )
        self.last_signature_receipt = receipt
        return receipt

    def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        idempotent: Optional[bool] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """Make HTTP request to API.

        Warning: This method uses blocking time.sleep() for retries.
        For async/await applications, use AsyncOilPriceAPI instead.

        Args:
            method: HTTP method (GET, POST, etc.)
            path: API endpoint path
            params: Query parameters
            json_data: JSON body data
            timeout: Request timeout in seconds. If None, uses client's default timeout.
            idempotent: Assert that repeating this request is safe. Without it,
                POST and PATCH are sent exactly once and never replayed after an
                ambiguous outcome (#104).
            **kwargs: Additional httpx request arguments

        Returns:
            Parsed JSON response dict

        Raises:
            OilPriceAPIError: On API errors
            AuthenticationError: On 401 status
            RateLimitError: On 429 status
            DataNotFoundError: On 404 status
            ServerError: On 5xx status
            TimeoutError: On request timeout
        """
        # Pin the request to the configured API origin. A raw path may not
        # move the destination host, because the API key rides on this client
        # and would go with it (#102).
        url = resolve_api_url(self.base_url, path)

        # Use provided timeout or default
        effective_timeout = timeout if timeout is not None else self.timeout
        cache_key, request_kwargs = self._prepare_etag_request(method, url, params, kwargs)

        # Retry logic using retry strategy
        last_exception: Optional[OilPriceAPIError] = None
        start_time = time.time()
        for attempt in range(self.max_retries):
            try:
                logger.debug(
                    f"API request: {method} {url} (attempt {attempt + 1}/{self.max_retries})"
                )

                response = self._client.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_data,
                    timeout=effective_timeout,
                    **request_kwargs,
                )

                logger.debug(f"API response: {response.status_code} for {method} {url}")

                if response.status_code == 304:
                    cached_body, _ = self._handle_not_modified(response, cache_key)
                    self._track_telemetry(
                        operation=self._sanitize_path_for_telemetry(method, path),
                        duration=time.time() - start_time,
                        success=True,
                    )
                    return cached_body

                if 200 <= response.status_code < 300:
                    self._process_billing_headers(response)
                    body = decode_json_body(response)
                    receipt, raw_bytes, str_headers = self._process_signature_headers(
                        response, path=path
                    )
                    if cache_key is not None:
                        etag = self._get_header_ci(str_headers, "etag")
                        if etag:
                            self._etag_cache.record_miss()
                            self._etag_cache.set(
                                cache_key,
                                ETagCacheEntry(
                                    etag=etag,
                                    body=body,
                                    raw_body=raw_bytes,
                                    headers=str_headers,
                                    signature_receipt=receipt,
                                ),
                            )
                    self._track_telemetry(
                        operation=self._sanitize_path_for_telemetry(method, path),
                        duration=time.time() - start_time,
                        success=True,
                    )
                    return body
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
                        # Bounded in BOTH directions: a server Retry-After of
                        # 31612 would park the process for 8.8 hours, and a
                        # negative one makes time.sleep() raise (#104).
                        wait_time = self._retry_strategy.bounded_wait(
                            retry_after, self._retry_strategy.calculate_wait_time(attempt)
                        )
                        logger.info(
                            f"Rate limited. Retrying in {wait_time}s (attempt {attempt + 1}/{self.max_retries})"
                        )
                        time.sleep(wait_time)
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
                            is_async=False,
                        )
                        time.sleep(wait_time)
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
                    timeout=effective_timeout,
                )
                if self._retry_strategy.should_retry_on_exception(
                    attempt, method=method, idempotent=idempotent
                ):
                    wait_time = self._retry_strategy.calculate_wait_time(attempt)
                    self._retry_strategy.log_retry(
                        attempt, "Request timeout", wait_time, is_async=False
                    )
                    time.sleep(wait_time)
                    continue
                if not self._retry_strategy.is_replay_safe(method, idempotent):
                    raise mark_ambiguous_write(last_exception, method)
                logger.error(f"Request timed out after {self.max_retries} attempts")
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
                        is_async=False,
                    )
                    time.sleep(wait_time)
                    continue
                if not self._retry_strategy.is_replay_safe(method, idempotent):
                    raise mark_ambiguous_write(last_exception, method)
                logger.error(
                    f"Request failed after {self.max_retries} attempts: "
                    f"{error.__class__.__name__}"
                )
                raise last_exception

        if last_exception:
            self._track_telemetry(
                operation=f"{method} {path}",
                duration=time.time() - start_time,
                success=False,
                error_type=type(last_exception).__name__,
            )
            raise last_exception

        raise OilPriceAPIError("Max retries exceeded")

    def request_with_headers(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_data: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        idempotent: Optional[bool] = None,
        **kwargs,
    ) -> Tuple[Dict[str, Any], httpx.Headers]:
        """Make HTTP request and return (json_body, headers) tuple.

        Identical to request() but also returns response headers so callers
        can inspect pagination headers like X-Has-Next, X-Page, X-Per-Page.

        Returns:
            Tuple of (parsed JSON dict, httpx.Headers)
        """
        # Pin the request to the configured API origin. A raw path may not
        # move the destination host, because the API key rides on this client
        # and would go with it (#102).
        url = resolve_api_url(self.base_url, path)

        effective_timeout = timeout if timeout is not None else self.timeout
        cache_key, request_kwargs = self._prepare_etag_request(method, url, params, kwargs)

        last_exception: Optional[OilPriceAPIError] = None
        for attempt in range(self.max_retries):
            try:
                response = self._client.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_data,
                    timeout=effective_timeout,
                    **request_kwargs,
                )

                if response.status_code == 304:
                    return self._handle_not_modified(response, cache_key)

                if 200 <= response.status_code < 300:
                    self._process_billing_headers(response)
                    body = decode_json_body(response)
                    receipt, raw_bytes, str_headers = self._process_signature_headers(
                        response, path=path
                    )
                    if cache_key is not None:
                        etag = self._get_header_ci(str_headers, "etag")
                        if etag:
                            self._etag_cache.record_miss()
                            self._etag_cache.set(
                                cache_key,
                                ETagCacheEntry(
                                    etag=etag,
                                    body=body,
                                    raw_body=raw_bytes,
                                    headers=str_headers,
                                    signature_receipt=receipt,
                                ),
                            )
                    return body, response.headers
                if response.status_code == 429:
                    retry_after = response.headers.get("Retry-After")

                    if self._retry_strategy.should_retry(
                        attempt, 429, response.headers, method=method, idempotent=idempotent
                    ):
                        # Bounded in BOTH directions: a server Retry-After of
                        # 31612 would park the process for 8.8 hours, and a
                        # negative one makes time.sleep() raise (#104).
                        wait_time = self._retry_strategy.bounded_wait(
                            retry_after, self._retry_strategy.calculate_wait_time(attempt)
                        )
                        logger.info(
                            f"Rate limited. Retrying in {wait_time}s (attempt {attempt + 1}/{self.max_retries})"
                        )
                        time.sleep(wait_time)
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
                            is_async=False,
                        )
                        time.sleep(wait_time)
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
                    timeout=effective_timeout,
                )
                if self._retry_strategy.should_retry_on_exception(
                    attempt, method=method, idempotent=idempotent
                ):
                    wait_time = self._retry_strategy.calculate_wait_time(attempt)
                    self._retry_strategy.log_retry(
                        attempt, "Request timeout", wait_time, is_async=False
                    )
                    time.sleep(wait_time)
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
                        is_async=False,
                    )
                    time.sleep(wait_time)
                    continue
                if not self._retry_strategy.is_replay_safe(method, idempotent):
                    raise mark_ambiguous_write(last_exception, method)
                raise last_exception

        if last_exception:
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
    def _sanitize_path_for_telemetry(method: str, path: str) -> str:
        """Strip resource IDs from path to avoid leaking user data in telemetry."""
        import re

        # Replace UUIDs and numeric IDs with :id
        sanitized = re.sub(
            r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "/:id", path
        )
        sanitized = re.sub(r"/\d+", "/:id", sanitized)
        return f"{method} {sanitized}"

    def get_data_connector_prices(
        self,
        fuel_type: Optional[str] = None,
        port: Optional[str] = None,
        region: Optional[str] = None,
        since: Optional[str] = None,
    ) -> List[DataConnectorPrice]:
        """
        Get prices from connected data sources (BYOS - Bring Your Own Subscription).

        Requires Data Connector feature enabled on your organization.

        Args:
            fuel_type: Filter by fuel type (VLSFO, MGO, IFO380)
            port: Filter by port name
            region: Filter by region (AMERICAS, EMEA, APAC)
            since: ISO 8601 timestamp to fetch prices after

        Returns:
            List of DataConnectorPrice objects

        Example:
            >>> prices = client.get_data_connector_prices(fuel_type='VLSFO')
            >>> for p in prices:
            ...     print(f"{p.port}: ${p.price}/{p.unit}")
        """
        params = {}
        if fuel_type:
            params["fuel_type"] = fuel_type
        if port:
            params["port"] = port
        if region:
            params["region"] = region
        if since:
            params["since"] = since

        response = self.request("GET", "/v1/prices/data-connector", params=params)
        prices_data = response.get("data", {}).get("prices", [])
        return [DataConnectorPrice(**p) for p in prices_data]

    def market_brief(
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

        Example:
            >>> brief = client.market_brief(["BRENT_CRUDE_USD"], narrative=True)
            >>> print(brief.commodities[0].price)
        """
        params: Dict[str, Any] = {"codes": ",".join(codes)}
        if narrative:
            params["narrative"] = "true"

        response = self.request(
            method="GET",
            path="/v1/market-brief",
            params=params,
        )
        return MarketBrief(**unwrap_data(response))

    def close(self):
        """Close the HTTP client and stop telemetry."""
        try:
            self._telemetry.close()
        except Exception:  # pragma: no cover - telemetry must never surface
            logger.debug("Telemetry close failed", exc_info=True)
        self._client.close()

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit."""
        self.close()

    def __del__(self):
        """Cleanup on deletion.

        Note: Relying on __del__ for cleanup is non-deterministic.
        Prefer using context managers (with statement) or explicitly calling close().
        """
        try:
            self.close()
        except Exception:
            # Silently fail during cleanup - cannot handle exceptions in __del__
            # GC is already running, logging or raising would cause issues
            pass
