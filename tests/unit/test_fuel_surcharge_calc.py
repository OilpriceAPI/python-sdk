"""Unit tests for the zero-dependency fuel surcharge audit receipt helper."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone

import httpx
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from oilpriceapi import (
    AsyncOilPriceAPI,
    FuelSurchargeAuditReceipt,
    OilPriceAPI,
    SignatureReceipt,
    calculate_fuel_surcharge,
)
from oilpriceapi.exceptions import ValidationError


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _signed_diesel_fixture(state: str = "CA", price: float = 4.25):
    private_key = Ed25519PrivateKey.generate()
    raw_public = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    jwk = {
        "kty": "OKP",
        "crv": "Ed25519",
        "alg": "EdDSA",
        "use": "sig",
        "kid": "opa-ed25519-2026-v1",
        "x": _b64url(raw_public),
    }
    raw_body = json.dumps(
        {
            "status": "success",
            "data": {
                "location": {"state_code": state},
                "regional_average": {
                    "state": state,
                    "price": price,
                    "currency": "USD",
                    "unit": "gallon",
                    "source": "EIA",
                    "updated_at": "2026-12-24T00:00:00Z",
                    "granularity": "state",
                },
            },
        }
    ).encode("utf-8")
    digest = hashlib.sha256(raw_body).hexdigest()
    ts = "1766543210"
    sig = private_key.sign(f"{ts}.{digest}".encode("utf-8"))
    headers = {
        "Content-Type": "application/json",
        "X-OilPriceAPI-Key-Id": "opa-ed25519-2026-v1",
        "X-OilPriceAPI-Signature-Algorithm": "Ed25519",
        "X-OilPriceAPI-Signature-Timestamp": ts,
        "X-OilPriceAPI-Content-SHA256": digest,
        "X-OilPriceAPI-Signature": f"v1={_b64url(sig)}",
        "X-OilPriceAPI-Verify-URL": "https://www.oilpriceapi.com/verify",
    }
    return raw_body, headers, {"keys": [jwk]}


def test_pure_per_mile_fuel_surcharge_calculation():
    receipt = calculate_fuel_surcharge(
        current_fuel_price=3.85,
        base_fuel_price=1.25,
        mpg=6.0,
        miles=600,
        source="EIA",
        commodity="DIESEL_US_AVERAGE",
        source_timestamp=datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc),
    )

    assert isinstance(receipt, FuelSurchargeAuditReceipt)
    assert receipt.fsc_percent == 26.0
    assert receipt.per_mile_rate == pytest.approx(0.4333, abs=1e-4)
    assert receipt.total_surcharge == 260.0
    assert receipt.calculation_basis == "per_mile"
    assert receipt.source == "EIA"
    assert receipt.source_timestamp == "2026-12-24T00:00:00+00:00"
    assert receipt.verify_url == "https://www.oilpriceapi.com/verify"
    assert receipt.is_cryptographically_verified is False

    audit = receipt.to_audit_dict()
    assert audit["total_surcharge"] == 260.0
    assert audit["cryptographically_verified"] is False
    # Must serialize cleanly to JSON for invoice/ERP logs
    json.dumps(audit)


def test_ltl_percent_of_linehaul_calculation_with_attached_receipt():
    sig = SignatureReceipt(
        verified=True,
        key_id="opa-ed25519-2026-v1",
        timestamp="1766543210",
        content_sha256="a" * 64,
        signature="v1=AAAA",
        verify_url="https://www.oilpriceapi.com/verify",
        method="offline_ed25519",
    )

    receipt = calculate_fuel_surcharge(
        current_fuel_price=3.85,
        base_fuel_price=1.25,
        linehaul_charge=1200.0,
        surcharge_percent=24.5,
        signature_receipt=sig,
    )

    assert receipt.fsc_percent == 24.5
    assert receipt.total_surcharge == 294.0
    assert receipt.calculation_basis == "percent_of_linehaul"
    assert receipt.is_cryptographically_verified is True
    assert receipt.to_audit_dict()["signature_receipt"]["key_id"] == "opa-ed25519-2026-v1"


def test_price_at_or_below_base_clamps_surcharge_to_zero():
    receipt = calculate_fuel_surcharge(
        current_fuel_price=1.10,
        base_fuel_price=1.25,
        mpg=6.0,
        miles=500,
    )
    assert receipt.fsc_percent == 0.0
    assert receipt.per_mile_rate == 0.0
    assert receipt.total_surcharge == 0.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"current_fuel_price": -1.0},
        {"current_fuel_price": float("nan")},
        {"current_fuel_price": 3.5, "mpg": 0},
        {"current_fuel_price": 3.5, "miles": -10},
        {"current_fuel_price": 3.5, "linehaul_charge": -50},
        {"current_fuel_price": True},
    ],
)
def test_invalid_inputs_raise_local_validation_error(kwargs):
    with pytest.raises(ValidationError) as exc_info:
        calculate_fuel_surcharge(**kwargs)
    assert exc_info.value.status_code is None


@respx.mock
def test_sync_fuel_surcharge_calculate_fetches_diesel_and_verifies_receipt():
    raw_body, headers, jwks = _signed_diesel_fixture(state="CA", price=4.25)
    respx.get("https://api.oilpriceapi.com/.well-known/jwks.json").mock(
        return_value=httpx.Response(200, json=jwks)
    )
    respx.get("https://api.oilpriceapi.com/v1/diesel-prices").mock(
        return_value=httpx.Response(200, content=raw_body, headers=headers)
    )

    with OilPriceAPI(api_key="test-key") as client:
        audit = client.fuel_surcharge.calculate(
            state="CA",
            base_fuel_price=1.25,
            mpg=6.0,
            miles=400,
            verify_receipt=True,
        )

    assert audit.current_fuel_price == 4.25
    assert audit.per_mile_rate == 0.5
    assert audit.total_surcharge == 200.0
    assert audit.fsc_percent == 30.0
    assert audit.commodity == "DIESEL_CA"
    assert audit.source == "EIA"
    assert audit.is_cryptographically_verified is True
    assert audit.signature_receipt is not None
    assert audit.signature_receipt.key_id == "opa-ed25519-2026-v1"


@pytest.mark.asyncio
@respx.mock
async def test_async_fuel_surcharge_calculate_fetches_diesel_and_verifies_receipt():
    raw_body, headers, jwks = _signed_diesel_fixture(state="TX", price=3.65)
    respx.get("https://api.oilpriceapi.com/.well-known/jwks.json").mock(
        return_value=httpx.Response(200, json=jwks)
    )
    respx.get("https://api.oilpriceapi.com/v1/diesel-prices").mock(
        return_value=httpx.Response(200, content=raw_body, headers=headers)
    )

    async with AsyncOilPriceAPI(api_key="test-key") as client:
        audit = await client.fuel_surcharge.calculate(
            state="TX",
            base_fuel_price=1.25,
            mpg=6.0,
            miles=500,
            verify_receipt=True,
        )

    assert audit.current_fuel_price == 3.65
    assert audit.per_mile_rate == 0.4
    assert audit.total_surcharge == 200.0
    assert audit.fsc_percent == 24.0
    assert audit.is_cryptographically_verified is True
