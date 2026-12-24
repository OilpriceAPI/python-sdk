"""Unit tests for Ed25519 cryptographic response verification and JWKS rotation."""

from __future__ import annotations

import base64
import hashlib
from typing import Any, Dict, Tuple

import httpx
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from oilpriceapi import (
    AsyncOilPriceAPI,
    JWKSCache,
    OilPriceAPI,
    SignatureReceipt,
    verify_response,
)
from oilpriceapi import async_client as async_client_module
from oilpriceapi import client as client_module
from oilpriceapi import verification as verification_module
from oilpriceapi.exceptions import ValidationError


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _generate_keypair(kid: str = "opa-ed25519-2026-v1") -> Tuple[Ed25519PrivateKey, Dict[str, Any]]:
    private_key = Ed25519PrivateKey.generate()
    raw_public = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    jwk = {
        "kty": "OKP",
        "crv": "Ed25519",
        "alg": "EdDSA",
        "use": "sig",
        "kid": kid,
        "x": _b64url(raw_public),
    }
    return private_key, jwk


def _sign_body(
    private_key: Ed25519PrivateKey,
    raw_body: bytes,
    *,
    kid: str = "opa-ed25519-2026-v1",
    timestamp: str = "1766543210",
    verify_url: str = "https://www.oilpriceapi.com/verify",
) -> Dict[str, str]:
    content_sha256 = hashlib.sha256(raw_body).hexdigest()
    canonical = f"{timestamp}.{content_sha256}".encode("utf-8")
    sig_bytes = private_key.sign(canonical)
    return {
        "X-OilPriceAPI-Key-Id": kid,
        "X-OilPriceAPI-Signature-Algorithm": "Ed25519",
        "X-OilPriceAPI-Signature-Timestamp": timestamp,
        "X-OilPriceAPI-Content-SHA256": content_sha256,
        "X-OilPriceAPI-Signature": f"v1={_b64url(sig_bytes)}",
        "X-OilPriceAPI-Verify-URL": verify_url,
    }


def test_offline_ed25519_verify_preserves_exact_wire_bytes():
    private_key, jwk = _generate_keypair()
    # Non-canonical JSON formatting (extra whitespace & key order) — verification
    # MUST hash raw wire bytes and never re-serialize JSON.
    raw_body = b'{  "status" : "success",  "data": { "price": 78.40, "code": "BRENT_CRUDE_USD" } }\n'
    headers = _sign_body(private_key, raw_body)

    receipt = verify_response(raw_body, headers, jwks={"keys": [jwk]})

    assert isinstance(receipt, SignatureReceipt)
    assert receipt.verified is True
    assert receipt.key_id == "opa-ed25519-2026-v1"
    assert receipt.timestamp == "1766543210"
    assert receipt.content_sha256 == hashlib.sha256(raw_body).hexdigest()
    assert receipt.signature == headers["X-OilPriceAPI-Signature"]
    assert receipt.verify_url == "https://www.oilpriceapi.com/verify"
    assert receipt.algorithm == "Ed25519"
    assert receipt.method == "offline_ed25519"
    assert receipt.reason is None
    assert receipt.to_dict()["verified"] is True


def test_case_insensitive_signature_headers():
    private_key, jwk = _generate_keypair()
    raw_body = b'{"status":"success","data":{"price":71.25}}'
    headers = _sign_body(private_key, raw_body)
    mixed_headers = {k.lower(): v for k, v in headers.items()}

    receipt = verify_response(raw_body, mixed_headers, jwks={"keys": [jwk]})
    assert receipt.verified is True


def test_tamper_detection_catches_body_and_signature_modification():
    private_key, jwk = _generate_keypair()
    raw_body = b'{"status":"success","data":{"price":75.00}}'
    headers = _sign_body(private_key, raw_body)
    jwks = {"keys": [jwk]}

    # 1. Body altered without updating SHA-256 header
    tampered_body = b'{"status":"success","data":{"price":95.00}}'
    receipt_body_tamper = verify_response(tampered_body, headers, jwks=jwks)
    assert receipt_body_tamper.verified is False
    assert "SHA-256" in (receipt_body_tamper.reason or "")

    # 2. Body altered AND attacker forged Content-SHA256 header (signature still fails)
    forged_headers = dict(headers)
    forged_headers["X-OilPriceAPI-Content-SHA256"] = hashlib.sha256(tampered_body).hexdigest()
    receipt_sig_tamper = verify_response(tampered_body, forged_headers, jwks=jwks)
    assert receipt_sig_tamper.verified is False
    assert "verification failed" in (receipt_sig_tamper.reason or "").lower()

    # 3. Malformed signature prefix
    bad_sig_headers = dict(headers)
    bad_sig_headers["X-OilPriceAPI-Signature"] = "badprefix=AAAA"
    assert verify_response(raw_body, bad_sig_headers, jwks=jwks).verified is False

    # 4. Unsupported algorithm
    bad_alg_headers = dict(headers)
    bad_alg_headers["X-OilPriceAPI-Signature-Algorithm"] = "RS256"
    assert verify_response(raw_body, bad_alg_headers, jwks=jwks).verified is False


def test_jwks_cache_ttl_and_auto_refresh_on_kid_rotation():
    key_v1, jwk_v1 = _generate_keypair(kid="opa-ed25519-2026-v1")
    key_v2, jwk_v2 = _generate_keypair(kid="opa-ed25519-2026-v2")

    fetches = {"count": 0}
    active_jwks: Dict[str, Any] = {"keys": [jwk_v1]}

    def fake_fetcher(url: str) -> Dict[str, Any]:
        assert url == "https://api.oilpriceapi.com/.well-known/jwks.json"
        fetches["count"] += 1
        return active_jwks

    cache = JWKSCache(ttl_seconds=3600.0, fetcher=fake_fetcher)

    body_1 = b'{"price":70.1}'
    receipt_1 = verify_response(
        body_1, _sign_body(key_v1, body_1, kid="opa-ed25519-2026-v1"), jwks_cache=cache
    )
    assert receipt_1.verified is True
    assert fetches["count"] == 1

    # Second call with same kid hits in-memory cache (no additional fetch)
    body_2 = b'{"price":70.2}'
    receipt_2 = verify_response(
        body_2, _sign_body(key_v1, body_2, kid="opa-ed25519-2026-v1"), jwks_cache=cache
    )
    assert receipt_2.verified is True
    assert fetches["count"] == 1

    # Key rotates on the API to v2: unknown kid triggers one automatic refresh
    active_jwks = {"keys": [jwk_v1, jwk_v2]}
    body_3 = b'{"price":70.3}'
    receipt_3 = verify_response(
        body_3, _sign_body(key_v2, body_3, kid="opa-ed25519-2026-v2"), jwks_cache=cache
    )
    assert receipt_3.verified is True
    assert receipt_3.key_id == "opa-ed25519-2026-v2"
    assert fetches["count"] == 2

    # Unknown kid even after refresh returns verified=False cleanly
    unknown_headers = _sign_body(key_v2, body_3, kid="opa-ed25519-unknown")
    receipt_unknown = verify_response(body_3, unknown_headers, jwks_cache=cache)
    assert receipt_unknown.verified is False
    assert "Unknown signing key" in (receipt_unknown.reason or "")


@respx.mock
def test_sync_client_tracks_and_verifies_signed_responses():
    private_key, jwk = _generate_keypair()
    raw_body = (
        b'{"status":"success","data":{"code":"BRENT_CRUDE_USD","price":81.25,'
        b'"currency":"USD","unit":"barrel","created_at":"2026-12-24T01:00:00Z"}}'
    )
    sig_headers = _sign_body(private_key, raw_body)

    respx.get("https://api.oilpriceapi.com/.well-known/jwks.json").mock(
        return_value=httpx.Response(200, json={"keys": [jwk]})
    )
    respx.get("https://api.oilpriceapi.com/v1/prices/latest").mock(
        return_value=httpx.Response(
            200,
            content=raw_body,
            headers={"Content-Type": "application/json", **sig_headers},
        )
    )

    with OilPriceAPI(api_key="test-key", verify_responses=True) as client:
        price = client.prices.get("BRENT_CRUDE_USD")
        assert price.value == 81.25
        assert client.last_signature_receipt is not None
        assert client.last_signature_receipt.verified is True
        assert client.last_signature_receipt.method == "offline_ed25519"
        assert client.last_signature_receipt.key_id == "opa-ed25519-2026-v1"

    # Also verify lazy manual verification (verify_responses=False default)
    with OilPriceAPI(api_key="test-key") as client:
        client.prices.get("BRENT_CRUDE_USD")
        assert client.last_signature_receipt is not None
        assert client.last_signature_receipt.verified is False
        verified = client.verify_last_response()
        assert verified is not None
        assert verified.verified is True
        assert client.last_signature_receipt.verified is True


@respx.mock
def test_sync_client_online_fallback_when_cryptography_missing(monkeypatch):
    private_key, _ = _generate_keypair()
    raw_body = b'{"status":"success","data":{"price":72.0}}'
    sig_headers = _sign_body(private_key, raw_body)

    monkeypatch.setattr(verification_module, "has_cryptography", lambda: False)
    monkeypatch.setattr(client_module, "has_cryptography", lambda: False)

    # Standalone offline verify_response raises helpful ImportError without cryptography
    with pytest.raises(ImportError, match=r"oilpriceapi\[verify\]"):
        verify_response(raw_body, sig_headers)

    verify_route = respx.post("https://api.oilpriceapi.com/v1/verify").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "valid": True,
                    "key_id": sig_headers["X-OilPriceAPI-Key-Id"],
                    "algorithm": "Ed25519",
                    "content_sha256": sig_headers["X-OilPriceAPI-Content-SHA256"],
                    "timestamp": sig_headers["X-OilPriceAPI-Signature-Timestamp"],
                    "verified_at": "2026-12-24T02:35:47Z",
                },
            },
        )
    )

    with OilPriceAPI(api_key="test-key") as client:
        receipt = client.verify_response(raw_body, sig_headers)

    assert verify_route.called
    assert receipt.verified is True
    assert receipt.method == "online_api"
    assert receipt.verified_at == "2026-12-24T02:35:47Z"


def test_verify_signature_requires_body_or_content_sha256():
    with OilPriceAPI(api_key="test-key") as client:
        with pytest.raises(ValidationError) as exc_info:
            client.verify_signature(timestamp="1700000000", signature="v1=AAAA")
        assert exc_info.value.status_code is None


@pytest.mark.asyncio
@respx.mock
async def test_async_client_offline_and_online_verification(monkeypatch):
    private_key, jwk = _generate_keypair()
    raw_body = (
        b'{"status":"success","data":{"code":"WTI_USD","price":74.10,'
        b'"currency":"USD","unit":"barrel","created_at":"2026-12-24T01:00:00Z"}}'
    )
    sig_headers = _sign_body(private_key, raw_body)

    respx.get("https://api.oilpriceapi.com/.well-known/jwks.json").mock(
        return_value=httpx.Response(200, json={"keys": [jwk]})
    )
    respx.get("https://api.oilpriceapi.com/v1/prices/latest").mock(
        return_value=httpx.Response(
            200,
            content=raw_body,
            headers={"Content-Type": "application/json", **sig_headers},
        )
    )

    async with AsyncOilPriceAPI(api_key="test-key", verify_responses=True) as client:
        price = await client.prices.get("WTI_USD")
        assert price.value == 74.10
        assert client.last_signature_receipt is not None
        assert client.last_signature_receipt.verified is True
        assert client.last_signature_receipt.method == "offline_ed25519"

    # Now test async online fallback when cryptography is unavailable
    monkeypatch.setattr(verification_module, "has_cryptography", lambda: False)
    monkeypatch.setattr(async_client_module, "has_cryptography", lambda: False)

    respx.post("https://api.oilpriceapi.com/v1/verify").mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "valid": True,
                    "key_id": sig_headers["X-OilPriceAPI-Key-Id"],
                    "algorithm": "Ed25519",
                    "content_sha256": sig_headers["X-OilPriceAPI-Content-SHA256"],
                    "timestamp": sig_headers["X-OilPriceAPI-Signature-Timestamp"],
                    "verified_at": "2026-12-24T02:35:47Z",
                },
            },
        )
    )

    async with AsyncOilPriceAPI(api_key="test-key") as client:
        receipt = await client.verify_response(raw_body, sig_headers)
        assert receipt.verified is True
        assert receipt.method == "online_api"
