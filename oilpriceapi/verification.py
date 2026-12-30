"""Ed25519 cryptographic response verification and JWKS key caching.

OilPriceAPI signs API responses with an Ed25519 key published at
``/.well-known/jwks.json`` (RFC 8037 OKP). Verification operates on the exact
raw wire bytes received over HTTP — JSON is never re-serialized — so third-party
auditors, trading systems, freight invoices, and AI agents can prove that a
response came from OilPriceAPI and was not altered after receipt.

Offline verification uses the optional ``cryptography`` extra::

    pip install "oilpriceapi[verify]"

Applications that do not install ``cryptography`` can still verify receipts
through the online endpoint ``POST /v1/verify`` via
``client.verify_signature(...)`` or ``client.verify_response(...)``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Union

import httpx

DEFAULT_JWKS_URL = "https://api.oilpriceapi.com/.well-known/jwks.json"
DEFAULT_VERIFY_URL = "https://www.oilpriceapi.com/verify"
DEFAULT_JWKS_TTL_SECONDS = 3600.0
ED25519_ALGORITHM = "Ed25519"
SIGNATURE_PREFIX = "v1="
ED25519_PUBLIC_KEY_BYTES = 32
ED25519_SIGNATURE_BYTES = 64

HEADER_KEY_ID = "x-oilpriceapi-key-id"
HEADER_ALGORITHM = "x-oilpriceapi-signature-algorithm"
HEADER_TIMESTAMP = "x-oilpriceapi-signature-timestamp"
HEADER_CONTENT_SHA256 = "x-oilpriceapi-content-sha256"
HEADER_SIGNATURE = "x-oilpriceapi-signature"
HEADER_VERIFY_URL = "x-oilpriceapi-verify-url"

SyncJWKSFetcher = Callable[[str], Mapping[str, Any]]
AsyncJWKSFetcher = Callable[[str], Awaitable[Mapping[str, Any]]]

__all__ = [
    "DEFAULT_JWKS_URL",
    "DEFAULT_VERIFY_URL",
    "DEFAULT_JWKS_TTL_SECONDS",
    "HEADER_KEY_ID",
    "HEADER_ALGORITHM",
    "HEADER_TIMESTAMP",
    "HEADER_CONTENT_SHA256",
    "HEADER_SIGNATURE",
    "HEADER_VERIFY_URL",
    "SignatureReceipt",
    "JWKSCache",
    "has_cryptography",
    "compute_content_sha256",
    "build_canonical_message",
    "decode_signature",
    "extract_signature_headers",
    "parse_signature_receipt",
    "verify_ed25519_signature",
    "verify_response",
    "async_verify_response",
]


@dataclass(frozen=True)
class SignatureReceipt:
    """Typed cryptographic receipt for a signed OilPriceAPI response.

    Attributes:
        verified: True only when both the SHA-256 body digest and Ed25519
            signature verified successfully (offline or via ``POST /v1/verify``).
        key_id: JWK key identifier from ``X-OilPriceAPI-Key-Id``.
        timestamp: Signature timestamp string from ``X-OilPriceAPI-Signature-Timestamp``.
        content_sha256: Lowercase hex SHA-256 of the raw wire response bytes.
        signature: Signature header value (``v1=<base64url>``).
        verify_url: Public verification URL from ``X-OilPriceAPI-Verify-URL``.
        algorithm: Signature algorithm from ``X-OilPriceAPI-Signature-Algorithm``.
        method: How the receipt was produced (e.g. ``"offline_ed25519"``,
            ``"online_api"``, or ``"unverified"``).
        reason: Failure or status detail when ``verified`` is False.
        verified_at: Server-reported UTC timestamp when verified via ``/v1/verify``.
    """

    verified: bool
    key_id: Optional[str]
    timestamp: Optional[str]
    content_sha256: Optional[str]
    signature: Optional[str]
    verify_url: str = DEFAULT_VERIFY_URL
    algorithm: str = ED25519_ALGORITHM
    method: Optional[str] = None
    reason: Optional[str] = None
    verified_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable audit dictionary for this receipt."""
        data: Dict[str, Any] = {
            "verified": self.verified,
            "key_id": self.key_id,
            "timestamp": self.timestamp,
            "content_sha256": self.content_sha256,
            "signature": self.signature,
            "verify_url": self.verify_url,
            "algorithm": self.algorithm,
        }
        if self.method is not None:
            data["method"] = self.method
        if self.reason is not None:
            data["reason"] = self.reason
        if self.verified_at is not None:
            data["verified_at"] = self.verified_at
        return data


def has_cryptography() -> bool:
    """Return True when the optional ``cryptography`` Ed25519 backend is installed."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,  # noqa: F401
        )
    except ImportError:
        return False
    return True


def _to_bytes(raw_body: Union[bytes, bytearray, str]) -> bytes:
    if isinstance(raw_body, bytes):
        return raw_body
    if isinstance(raw_body, bytearray):
        return bytes(raw_body)
    if isinstance(raw_body, str):
        return raw_body.encode("utf-8")
    raise TypeError(f"raw_body must be bytes, bytearray, or str, got {type(raw_body).__name__}")


def _b64url_decode(value: str) -> Optional[bytes]:
    if not isinstance(value, str) or not value:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    padding = "=" * (-len(stripped) % 4)
    try:
        return base64.urlsafe_b64decode(stripped + padding)
    except (ValueError, TypeError):
        return None


def compute_content_sha256(raw_body: Union[bytes, bytearray, str]) -> str:
    """Compute the lowercase hex SHA-256 digest of exact raw wire response bytes."""
    return hashlib.sha256(_to_bytes(raw_body)).hexdigest()


def build_canonical_message(timestamp: str, content_sha256_hex: str) -> bytes:
    """Construct the canonical UTF-8 message signed by OilPriceAPI Ed25519 keys."""
    return f"{timestamp}.{content_sha256_hex}".encode("utf-8")


def decode_signature(signature: str) -> Optional[bytes]:
    """Strip the ``v1=`` prefix and base64url-decode into 64 raw Ed25519 signature bytes."""
    if not isinstance(signature, str):
        return None
    stripped = signature.strip()
    if not stripped.startswith(SIGNATURE_PREFIX):
        return None
    decoded = _b64url_decode(stripped[len(SIGNATURE_PREFIX) :])
    if decoded is None or len(decoded) != ED25519_SIGNATURE_BYTES:
        return None
    return decoded


def _parse_jwks_keys(jwks: Mapping[str, Any]) -> Dict[str, bytes]:
    """Extract RFC 8037 OKP Ed25519 public keys keyed by ``kid``."""
    raw_keys = jwks.get("keys")
    if not isinstance(raw_keys, list):
        return {}
    parsed: Dict[str, bytes] = {}
    for entry in raw_keys:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("kty") != "OKP" or entry.get("crv") != ED25519_ALGORITHM:
            continue
        kid = entry.get("kid")
        x_val = entry.get("x")
        if not isinstance(kid, str) or not kid.strip() or not isinstance(x_val, str):
            continue
        key_bytes = _b64url_decode(x_val)
        if key_bytes is None or len(key_bytes) != ED25519_PUBLIC_KEY_BYTES:
            continue
        parsed[kid.strip()] = key_bytes
    return parsed


def extract_signature_headers(headers: Any) -> Optional[Dict[str, str]]:
    """Extract OilPriceAPI signature headers case-insensitively.

    Returns ``None`` when ``headers`` is not a mapping or contains no signature
    headers (allowing mocked test responses to pass safely).
    """
    if not isinstance(headers, Mapping):
        return None

    normalized: Dict[str, str] = {}
    target_names = {
        HEADER_KEY_ID,
        HEADER_ALGORITHM,
        HEADER_TIMESTAMP,
        HEADER_CONTENT_SHA256,
        HEADER_SIGNATURE,
        HEADER_VERIFY_URL,
    }
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        lower = name.lower()
        if lower in target_names and value.strip():
            normalized[lower] = value.strip()

    if not any(
        key in normalized
        for key in (HEADER_SIGNATURE, HEADER_KEY_ID, HEADER_CONTENT_SHA256, HEADER_TIMESTAMP)
    ):
        return None
    return normalized


def parse_signature_receipt(
    headers: Any,
    raw_body: Optional[Union[bytes, bytearray, str]] = None,
) -> Optional[SignatureReceipt]:
    """Build an unverified :class:`SignatureReceipt` from HTTP response headers.

    When ``raw_body`` is supplied and ``X-OilPriceAPI-Content-SHA256`` is also
    present, the local SHA-256 digest is checked immediately so body tampering
    is surfaced even before signature verification.
    """
    extracted = extract_signature_headers(headers)
    if extracted is None:
        return None

    header_sha = extracted.get(HEADER_CONTENT_SHA256)
    normalized_header_sha = header_sha.lower() if header_sha else None
    computed_sha: Optional[str] = None
    reason: Optional[str] = None
    if raw_body is not None:
        computed_sha = compute_content_sha256(raw_body)
        if normalized_header_sha is not None and not hmac.compare_digest(
            computed_sha, normalized_header_sha
        ):
            reason = "Content SHA-256 header does not match raw response bytes"

    return SignatureReceipt(
        verified=False,
        key_id=extracted.get(HEADER_KEY_ID),
        timestamp=extracted.get(HEADER_TIMESTAMP),
        content_sha256=normalized_header_sha or computed_sha,
        signature=extracted.get(HEADER_SIGNATURE),
        verify_url=extracted.get(HEADER_VERIFY_URL, DEFAULT_VERIFY_URL),
        algorithm=extracted.get(HEADER_ALGORITHM, ED25519_ALGORITHM),
        method="unverified",
        reason=reason,
    )


class JWKSCache:
    """Thread-safe in-memory cache for OilPriceAPI Ed25519 public JWKS keys.

    Supports TTL expiration (default 1 hour) and automatic one-shot refresh
    when a signed response presents an unknown ``kid`` during key rotation.
    """

    def __init__(
        self,
        jwks_url: str = DEFAULT_JWKS_URL,
        *,
        ttl_seconds: float = DEFAULT_JWKS_TTL_SECONDS,
        timeout: float = 10.0,
        fetcher: Optional[SyncJWKSFetcher] = None,
        async_fetcher: Optional[AsyncJWKSFetcher] = None,
    ) -> None:
        self.jwks_url = jwks_url
        self.ttl_seconds = float(ttl_seconds)
        self.timeout = float(timeout)
        self._fetcher = fetcher
        self._async_fetcher = async_fetcher
        self._lock = threading.RLock()
        self._keys: Dict[str, bytes] = {}
        self._expires_at: float = 0.0

    def set_jwks(self, jwks: Mapping[str, Any]) -> Dict[str, bytes]:
        """Populate the cache directly from a JWKS mapping."""
        parsed = _parse_jwks_keys(jwks)
        with self._lock:
            self._keys = parsed
            self._expires_at = time.monotonic() + self.ttl_seconds
            return dict(self._keys)

    def clear(self) -> None:
        """Clear cached keys so the next lookup fetches fresh JWKS."""
        with self._lock:
            self._keys = {}
            self._expires_at = 0.0

    def _fetch_sync(self) -> Mapping[str, Any]:
        if self._fetcher is not None:
            return self._fetcher(self.jwks_url)
        response = httpx.get(
            self.jwks_url,
            headers={"Accept": "application/json"},
            timeout=self.timeout,
            follow_redirects=True,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise ValueError("JWKS endpoint did not return a JSON object")
        return payload

    async def _fetch_async(self) -> Mapping[str, Any]:
        if self._async_fetcher is not None:
            return await self._async_fetcher(self.jwks_url)
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            response = await client.get(
                self.jwks_url,
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, Mapping):
                raise ValueError("JWKS endpoint did not return a JSON object")
            return payload

    def get_key(self, kid: str, *, force_refresh: bool = False) -> Optional[bytes]:
        """Look up a 32-byte Ed25519 public key by ``kid``, auto-refreshing on miss."""
        now = time.monotonic()
        used_cached = False
        with self._lock:
            if not force_refresh and self._keys and now < self._expires_at:
                used_cached = True
                cached_key = self._keys.get(kid)
                if cached_key is not None:
                    return cached_key

        # Fetch fresh JWKS on cold cache, expiry, force_refresh, or unknown kid (rotation).
        jwks = self._fetch_sync()
        parsed = self.set_jwks(jwks)
        key = parsed.get(kid)
        if key is not None or used_cached:
            return key
        return None

    async def aget_key(self, kid: str, *, force_refresh: bool = False) -> Optional[bytes]:
        """Async version of :meth:`get_key` with automatic rotation refresh."""
        now = time.monotonic()
        with self._lock:
            if not force_refresh and self._keys and now < self._expires_at:
                cached_key = self._keys.get(kid)
                if cached_key is not None:
                    return cached_key

        jwks = await self._fetch_async()
        parsed = self.set_jwks(jwks)
        return parsed.get(kid)


_DEFAULT_JWKS_CACHE = JWKSCache()


def _verify_ed25519_bytes(
    *,
    raw_key_bytes: bytes,
    sig_bytes: bytes,
    canonical_message: bytes,
) -> bool:
    """Verify an Ed25519 signature using the optional ``cryptography`` library."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ImportError(
            "Offline Ed25519 verification requires the optional 'verify' extra: "
            "pip install 'oilpriceapi[verify]'. Alternatively, use "
            "client.verify_signature(...) for online verification via POST /v1/verify."
        ) from exc

    public_key = Ed25519PublicKey.from_public_bytes(raw_key_bytes)
    try:
        public_key.verify(sig_bytes, canonical_message)
    except InvalidSignature:
        return False
    return True


def _prepare_verification(
    raw_body: Union[bytes, bytearray, str],
    *,
    key_id: Optional[str],
    timestamp: Optional[str],
    signature: Optional[str],
    content_sha256: Optional[str],
    algorithm: str,
    verify_url: str,
) -> tuple[Optional[SignatureReceipt], Optional[bytes], Optional[str], Optional[bytes]]:
    """Validate structural prerequisites and compute canonical message before crypto."""
    computed_sha = compute_content_sha256(raw_body)
    expected_sha = content_sha256.strip().lower() if isinstance(content_sha256, str) and content_sha256.strip() else computed_sha

    if not algorithm or algorithm.strip().lower() != ED25519_ALGORITHM.lower():
        return (
            SignatureReceipt(
                verified=False,
                key_id=key_id,
                timestamp=timestamp,
                content_sha256=expected_sha,
                signature=signature,
                verify_url=verify_url,
                algorithm=algorithm or "",
                method="offline_ed25519",
                reason=f"Unsupported signature algorithm: {algorithm!r}",
            ),
            None,
            None,
            None,
        )

    if not key_id or not timestamp or not signature:
        return (
            SignatureReceipt(
                verified=False,
                key_id=key_id,
                timestamp=timestamp,
                content_sha256=expected_sha,
                signature=signature,
                verify_url=verify_url,
                algorithm=algorithm,
                method="offline_ed25519",
                reason="Missing required signature headers (key_id, timestamp, or signature)",
            ),
            None,
            None,
            None,
        )

    if content_sha256 is not None and not hmac.compare_digest(computed_sha, expected_sha):
        return (
            SignatureReceipt(
                verified=False,
                key_id=key_id,
                timestamp=timestamp,
                content_sha256=computed_sha,
                signature=signature,
                verify_url=verify_url,
                algorithm=algorithm,
                method="offline_ed25519",
                reason="Content SHA-256 mismatch: response body was modified",
            ),
            None,
            None,
            None,
        )

    sig_bytes = decode_signature(signature)
    if sig_bytes is None:
        return (
            SignatureReceipt(
                verified=False,
                key_id=key_id,
                timestamp=timestamp,
                content_sha256=computed_sha,
                signature=signature,
                verify_url=verify_url,
                algorithm=algorithm,
                method="offline_ed25519",
                reason="Malformed signature header: expected 'v1=<base64url(64 bytes)>'",
            ),
            None,
            None,
            None,
        )

    canonical_message = build_canonical_message(timestamp, computed_sha)
    return None, sig_bytes, computed_sha, canonical_message


def verify_ed25519_signature(
    raw_body: Union[bytes, bytearray, str],
    *,
    key_id: Optional[str],
    timestamp: Optional[str],
    signature: Optional[str],
    content_sha256: Optional[str] = None,
    algorithm: str = ED25519_ALGORITHM,
    verify_url: str = DEFAULT_VERIFY_URL,
    jwks: Optional[Mapping[str, Any]] = None,
    jwks_cache: Optional[JWKSCache] = None,
    jwks_url: str = DEFAULT_JWKS_URL,
    timeout: float = 10.0,
) -> SignatureReceipt:
    """Verify an Ed25519 response signature offline against OilPriceAPI JWKS.

    Raises:
        ImportError: If ``cryptography`` is not installed.
    """
    failure, sig_bytes, computed_sha, canonical_message = _prepare_verification(
        raw_body,
        key_id=key_id,
        timestamp=timestamp,
        signature=signature,
        content_sha256=content_sha256,
        algorithm=algorithm,
        verify_url=verify_url,
    )
    if failure is not None:
        return failure
    assert key_id is not None and sig_bytes is not None and canonical_message is not None

    if not has_cryptography():
        raise ImportError(
            "Offline Ed25519 verification requires the optional 'verify' extra: "
            "pip install 'oilpriceapi[verify]'. Alternatively, use "
            "client.verify_signature(...) for online verification via POST /v1/verify."
        )

    if jwks is not None:
        raw_key = _parse_jwks_keys(jwks).get(key_id)
    else:
        cache = jwks_cache
        if cache is None:
            cache = (
                _DEFAULT_JWKS_CACHE
                if jwks_url == DEFAULT_JWKS_URL
                else JWKSCache(jwks_url=jwks_url, timeout=timeout)
            )
        raw_key = cache.get_key(key_id)

    if raw_key is None:
        return SignatureReceipt(
            verified=False,
            key_id=key_id,
            timestamp=timestamp,
            content_sha256=computed_sha,
            signature=signature,
            verify_url=verify_url,
            algorithm=algorithm,
            method="offline_ed25519",
            reason=f"Unknown signing key id {key_id!r} in JWKS",
        )

    valid = _verify_ed25519_bytes(
        raw_key_bytes=raw_key,
        sig_bytes=sig_bytes,
        canonical_message=canonical_message,
    )
    return SignatureReceipt(
        verified=valid,
        key_id=key_id,
        timestamp=timestamp,
        content_sha256=computed_sha,
        signature=signature,
        verify_url=verify_url,
        algorithm=algorithm,
        method="offline_ed25519",
        reason=None if valid else "Ed25519 signature verification failed",
    )


def verify_response(
    raw_body: Union[bytes, bytearray, str],
    headers: Mapping[str, Any],
    *,
    jwks: Optional[Mapping[str, Any]] = None,
    jwks_cache: Optional[JWKSCache] = None,
    jwks_url: str = DEFAULT_JWKS_URL,
    timeout: float = 10.0,
) -> SignatureReceipt:
    """Verify an HTTP response's Ed25519 signature from raw wire bytes and headers.

    Args:
        raw_body: Exact raw response bytes (never re-serialized JSON).
        headers: Response headers mapping (matched case-insensitively).
        jwks: Optional pre-loaded JWKS dict for fully air-gapped verification.
        jwks_cache: Optional :class:`JWKSCache` instance.
        jwks_url: JWKS endpoint URL (defaults to production).
        timeout: HTTP timeout when fetching JWKS.

    Returns:
        :class:`SignatureReceipt` with ``verified=True`` when valid.
    """
    extracted = extract_signature_headers(headers) or {}
    return verify_ed25519_signature(
        raw_body,
        key_id=extracted.get(HEADER_KEY_ID),
        timestamp=extracted.get(HEADER_TIMESTAMP),
        signature=extracted.get(HEADER_SIGNATURE),
        content_sha256=extracted.get(HEADER_CONTENT_SHA256),
        algorithm=extracted.get(HEADER_ALGORITHM, ED25519_ALGORITHM),
        verify_url=extracted.get(HEADER_VERIFY_URL, DEFAULT_VERIFY_URL),
        jwks=jwks,
        jwks_cache=jwks_cache,
        jwks_url=jwks_url,
        timeout=timeout,
    )


async def async_verify_response(
    raw_body: Union[bytes, bytearray, str],
    headers: Mapping[str, Any],
    *,
    jwks: Optional[Mapping[str, Any]] = None,
    jwks_cache: Optional[JWKSCache] = None,
    jwks_url: str = DEFAULT_JWKS_URL,
    timeout: float = 10.0,
) -> SignatureReceipt:
    """Async counterpart to :func:`verify_response` using async JWKS fetching."""
    extracted = extract_signature_headers(headers) or {}
    key_id = extracted.get(HEADER_KEY_ID)
    timestamp = extracted.get(HEADER_TIMESTAMP)
    signature = extracted.get(HEADER_SIGNATURE)
    content_sha256 = extracted.get(HEADER_CONTENT_SHA256)
    algorithm = extracted.get(HEADER_ALGORITHM, ED25519_ALGORITHM)
    verify_url = extracted.get(HEADER_VERIFY_URL, DEFAULT_VERIFY_URL)

    failure, sig_bytes, computed_sha, canonical_message = _prepare_verification(
        raw_body,
        key_id=key_id,
        timestamp=timestamp,
        signature=signature,
        content_sha256=content_sha256,
        algorithm=algorithm,
        verify_url=verify_url,
    )
    if failure is not None:
        return failure
    assert key_id is not None and sig_bytes is not None and canonical_message is not None

    if not has_cryptography():
        raise ImportError(
            "Offline Ed25519 verification requires the optional 'verify' extra: "
            "pip install 'oilpriceapi[verify]'. Alternatively, use "
            "await client.verify_signature(...) for online verification via POST /v1/verify."
        )

    if jwks is not None:
        raw_key = _parse_jwks_keys(jwks).get(key_id)
    else:
        cache = jwks_cache
        if cache is None:
            cache = (
                _DEFAULT_JWKS_CACHE
                if jwks_url == DEFAULT_JWKS_URL
                else JWKSCache(jwks_url=jwks_url, timeout=timeout)
            )
        raw_key = await cache.aget_key(key_id)

    if raw_key is None:
        return SignatureReceipt(
            verified=False,
            key_id=key_id,
            timestamp=timestamp,
            content_sha256=computed_sha,
            signature=signature,
            verify_url=verify_url,
            algorithm=algorithm,
            method="offline_ed25519",
            reason=f"Unknown signing key id {key_id!r} in JWKS",
        )

    valid = _verify_ed25519_bytes(
        raw_key_bytes=raw_key,
        sig_bytes=sig_bytes,
        canonical_message=canonical_message,
    )
    return SignatureReceipt(
        verified=valid,
        key_id=key_id,
        timestamp=timestamp,
        content_sha256=computed_sha,
        signature=signature,
        verify_url=verify_url,
        algorithm=algorithm,
        method="offline_ed25519",
        reason=None if valid else "Ed25519 signature verification failed",
    )
