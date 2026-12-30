"""Unit tests for 402 recovery URLs, proactive billing headers, and ETag 304 caching."""

from __future__ import annotations

import warnings
from typing import List

import httpx
import pytest
import respx

from oilpriceapi import AsyncOilPriceAPI, BillingWarning, OilPriceAPI, PaymentRequiredError
from oilpriceapi.exceptions import error_from_response


class TestPaymentRequiredRecovery:
    """Self-serve 402 recovery links and formatted exception messages."""

    def test_parses_all_402_recovery_urls_from_top_level_payload(self):
        request = httpx.Request("GET", "https://api.oilpriceapi.com/v1/prices/latest")
        response = httpx.Response(
            402,
            request=request,
            json={
                "status": "error",
                "code": "REQUEST_LIMIT_EXCEEDED",
                "message": "Monthly request limit reached.",
                "checkout_url": "https://checkout.stripe.com/c/pay/cs_plan_123",
                "credit_pack_checkout_url": "https://checkout.stripe.com/c/pay/cs_pack_9",
                "upgrade_url": "https://www.oilpriceapi.com/pricing",
                "portal_url": "https://billing.stripe.com/p/session/bps_123",
            },
        )

        error = error_from_response(response)
        assert isinstance(error, PaymentRequiredError)
        assert error.checkout_url == "https://checkout.stripe.com/c/pay/cs_plan_123"
        assert error.credit_pack_checkout_url == "https://checkout.stripe.com/c/pay/cs_pack_9"
        assert error.upgrade_url == "https://www.oilpriceapi.com/pricing"
        assert error.portal_url == "https://billing.stripe.com/p/session/bps_123"
        assert error.remediation_url == "https://www.oilpriceapi.com/pricing"

        formatted = str(error)
        assert "[402] Monthly request limit reached." in formatted
        assert "https://checkout.stripe.com/c/pay/cs_pack_9" in formatted
        assert "https://checkout.stripe.com/c/pay/cs_plan_123" in formatted
        assert "https://billing.stripe.com/p/session/bps_123" in formatted

    def test_parses_nested_error_402_recovery_urls(self):
        request = httpx.Request("GET", "https://api.oilpriceapi.com/v1/prices/latest")
        response = httpx.Response(
            402,
            request=request,
            json={
                "status": "fail",
                "error": {
                    "code": "QUOTA_EXCEEDED",
                    "message": "Quota exhausted.",
                    "credit_pack_checkout_url": "https://checkout.stripe.com/c/pay/cs_nested_pack",
                    "checkout_url": "https://checkout.stripe.com/c/pay/cs_nested_sub",
                    "portal_url": "https://billing.stripe.com/p/session/bps_nested",
                },
            },
        )

        error = error_from_response(response)
        assert isinstance(error, PaymentRequiredError)
        assert error.credit_pack_checkout_url == "https://checkout.stripe.com/c/pay/cs_nested_pack"
        assert error.checkout_url == "https://checkout.stripe.com/c/pay/cs_nested_sub"
        assert error.portal_url == "https://billing.stripe.com/p/session/bps_nested"
        # Falls back to checkout_url when upgrade_url/remediation_url omitted
        assert error.remediation_url == "https://checkout.stripe.com/c/pay/cs_nested_sub"

        formatted = str(error)
        assert "https://checkout.stripe.com/c/pay/cs_nested_pack" in formatted
        assert "https://checkout.stripe.com/c/pay/cs_nested_sub" in formatted

    def test_402_without_links_keeps_clean_str(self):
        err = PaymentRequiredError("Payment required")
        assert str(err) == "[402] Payment required"
        assert err.checkout_url is None
        assert err.credit_pack_checkout_url is None
        assert err.upgrade_url is None
        assert err.portal_url is None


class TestProactiveBillingHeaders:
    """Proactive X-OilPriceAPI-Billing-Status / Action headers on 2xx responses."""

    @respx.mock
    def test_sync_client_surfaces_billing_warning_callback_and_python_warning(self):
        received: List[BillingWarning] = []
        route = respx.get("https://api.oilpriceapi.com/v1/prices/latest")
        route.side_effect = [
            httpx.Response(
                200,
                json={"status": "success", "data": {"price": 76.5}},
                headers={
                    "X-OilPriceAPI-Billing-Status": "past_due",
                    "X-OilPriceAPI-Billing-Action": "https://www.oilpriceapi.com/dashboard/billing",
                },
            ),
            httpx.Response(
                200,
                json={"status": "success", "data": {"price": 76.6}},
            ),
        ]

        with OilPriceAPI(
            api_key="test-key",
            on_billing_warning=received.append,
            warn_on_billing_headers=True,
        ) as client:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                client.request("GET", "/v1/prices/latest", params={"by_code": "BRENT_CRUDE_USD"})

            assert len(received) == 1
            assert received[0] == BillingWarning(
                status="past_due",
                action="https://www.oilpriceapi.com/dashboard/billing",
            )
            assert client.last_billing_warning == received[0]
            assert any("past_due" in str(w.message) for w in caught)

            # Subsequent clean 2xx clears last_billing_warning
            client.request("GET", "/v1/prices/latest", params={"by_code": "WTI_USD"})
            assert client.last_billing_warning is None

    @pytest.mark.asyncio
    @respx.mock
    async def test_async_client_supports_async_billing_warning_callback(self):
        received: List[BillingWarning] = []

        async def on_warning(warning: BillingWarning) -> None:
            received.append(warning)

        respx.get("https://api.oilpriceapi.com/v1/prices/latest").mock(
            return_value=httpx.Response(
                200,
                json={"status": "success", "data": {"price": 76.5}},
                headers={
                    "x-oilpriceapi-billing-status": "past_due",
                    "x-oilpriceapi-billing-action": "Update payment method",
                },
            )
        )

        async with AsyncOilPriceAPI(api_key="test-key", on_billing_warning=on_warning) as client:
            await client.request("GET", "/v1/prices/latest", params={"by_code": "BRENT_CRUDE_USD"})
            assert len(received) == 1
            assert client.last_billing_warning is not None
            assert client.last_billing_warning.status == "past_due"
            assert client.last_billing_warning.action == "Update payment method"


class TestETagConditionalCaching:
    """ETag / If-None-Match 304 Not Modified conditional caching."""

    @respx.mock
    def test_sync_etag_304_cache_hit_miss_and_refresh(self):
        seen_if_none_match: List[str | None] = []

        def responder(request: httpx.Request) -> httpx.Response:
            inm = request.headers.get("If-None-Match")
            seen_if_none_match.append(inm)
            if len(seen_if_none_match) == 1:
                return httpx.Response(
                    200,
                    json={"status": "success", "data": {"code": "BRENT_CRUDE_USD", "price": 80.0}},
                    headers={
                        "ETag": 'W/"v1-etag"',
                        "X-OilPriceAPI-Key-Id": "opa-ed25519-2026-v1",
                        "X-OilPriceAPI-Signature-Timestamp": "1766543210",
                        "X-OilPriceAPI-Signature": "v1=AAAA",
                    },
                )
            if len(seen_if_none_match) == 2:
                assert inm == 'W/"v1-etag"'
                return httpx.Response(
                    304,
                    headers={
                        "ETag": 'W/"v1-etag"',
                        "X-OilPriceAPI-Billing-Status": "past_due",
                    },
                )
            assert inm == 'W/"v1-etag"'
            return httpx.Response(
                200,
                json={"status": "success", "data": {"code": "BRENT_CRUDE_USD", "price": 81.5}},
                headers={"ETag": 'W/"v2-etag"'},
            )

        respx.get("https://api.oilpriceapi.com/v1/prices/latest").mock(side_effect=responder)

        with OilPriceAPI(api_key="test-key") as client:
            first = client.request("GET", "/v1/prices/latest", params={"by_code": "BRENT_CRUDE_USD"})
            assert first["data"]["price"] == 80.0
            assert client.etag_cache_stats == {"hits": 0, "misses": 1, "entries": 1, "max_entries": 256}

            # Mutating caller dict must not corrupt cached payload
            first["data"]["price"] = 999.0

            second = client.request("GET", "/v1/prices/latest", params={"by_code": "BRENT_CRUDE_USD"})
            assert second["data"]["price"] == 80.0
            assert client.etag_cache_stats["hits"] == 1
            # Cached signature receipt and 304 billing header are preserved/processed
            assert client.last_signature_receipt is not None
            assert client.last_signature_receipt.key_id == "opa-ed25519-2026-v1"
            assert client.last_billing_warning is not None
            assert client.last_billing_warning.status == "past_due"

            # Third call receives updated 200 and refreshes cache
            third = client.request("GET", "/v1/prices/latest", params={"by_code": "BRENT_CRUDE_USD"})
            assert third["data"]["price"] == 81.5
            assert client.etag_cache_stats["misses"] == 2

            client.clear_etag_cache()
            assert client.etag_cache_stats["entries"] == 0

        assert seen_if_none_match == [None, 'W/"v1-etag"', 'W/"v1-etag"']

    @respx.mock
    def test_sync_request_with_headers_supports_304(self):
        route = respx.get("https://api.oilpriceapi.com/v1/prices/all")
        route.side_effect = [
            httpx.Response(
                200,
                json={"status": "success", "data": {"prices": []}},
                headers={"ETag": '"all-1"', "X-Has-Next": "false"},
            ),
            httpx.Response(304, headers={"ETag": '"all-1"'}),
        ]

        with OilPriceAPI(api_key="test-key") as client:
            body1, headers1 = client.request_with_headers("GET", "/v1/prices/all", params={"page": 1})
            body2, headers2 = client.request_with_headers("GET", "/v1/prices/all", params={"page": 1})

        assert body1 == body2
        assert headers1.get("X-Has-Next") == "false"
        assert headers2.get("X-Has-Next") == "false"
        assert route.calls[1].request.headers.get("If-None-Match") == '"all-1"'

    @respx.mock
    def test_etag_cache_can_be_disabled(self):
        route = respx.get("https://api.oilpriceapi.com/v1/prices/latest")
        route.side_effect = [
            httpx.Response(200, json={"data": {"price": 70.0}}, headers={"ETag": '"e1"'}),
            httpx.Response(200, json={"data": {"price": 70.5}}, headers={"ETag": '"e2"'}),
        ]

        with OilPriceAPI(api_key="test-key", enable_etag_cache=False) as client:
            client.request("GET", "/v1/prices/latest", params={"by_code": "WTI_USD"})
            client.request("GET", "/v1/prices/latest", params={"by_code": "WTI_USD"})

        assert route.calls[1].request.headers.get("If-None-Match") is None

    @pytest.mark.asyncio
    @respx.mock
    async def test_async_etag_304_cache_hit(self):
        route = respx.get("https://api.oilpriceapi.com/v1/prices/latest")
        route.side_effect = [
            httpx.Response(
                200,
                json={"status": "success", "data": {"code": "WTI_USD", "price": 73.2}},
                headers={"ETag": 'W/"async-1"'},
            ),
            httpx.Response(304, headers={"ETag": 'W/"async-1"'}),
        ]

        async with AsyncOilPriceAPI(api_key="test-key") as client:
            first = await client.request("GET", "/v1/prices/latest", params={"by_code": "WTI_USD"})
            second = await client.request("GET", "/v1/prices/latest", params={"by_code": "WTI_USD"})
            assert first == second
            assert client.etag_cache_stats["hits"] == 1

        assert route.calls[1].request.headers.get("If-None-Match") == 'W/"async-1"'
