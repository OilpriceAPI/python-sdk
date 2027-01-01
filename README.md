# OilPriceAPI Python SDK

Official Python client for source-timestamped OilPriceAPI energy data. It
provides typed synchronous and asynchronous clients, bounded retries, explicit
errors, optional pandas helpers, and executable example manifests.

[![PyPI version](https://img.shields.io/pypi/v/oilpriceapi)](https://pypi.org/project/oilpriceapi/)
[![Python](https://img.shields.io/pypi/pyversions/oilpriceapi.svg)](https://pypi.org/project/oilpriceapi/)
[![Tests](https://github.com/OilpriceAPI/python-sdk/actions/workflows/test.yml/badge.svg)](https://github.com/OilpriceAPI/python-sdk/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

[![Rhine Kaub Water Level](https://live.oilpriceapi.com/badge/rhine-kaub.svg)](https://www.oilpriceapi.com/live/rhine-kaub-water-level) [![Panama Canal Tanker Transits](https://live.oilpriceapi.com/badge/panama-chokepoint.svg)](https://www.oilpriceapi.com/live/global-maritime-chokepoints)

Mutable offer, catalog, freshness, entitlement, and data-rights wording is
governed by the reviewed
[`product-facts.json`](https://api.oilpriceapi.com/product-facts.json) contract.
Latest available values include source timestamps; cadence, history depth, and
access vary by source, market hours, dataset, and account entitlement.

## Install

```bash
python -m pip install oilpriceapi
```

Optional extras are installed only when the application uses them:

```bash
python -m pip install "oilpriceapi[verify]"  # Offline Ed25519 response verification
python -m pip install "oilpriceapi[pandas]"
python -m pip install "oilpriceapi[stream]"
```

An installed helper does not imply that every dataset or workflow is enabled
for an account. Confirm access in the current API response and documentation.

## Authenticate

Create an API key in the [OilPriceAPI dashboard](https://www.oilpriceapi.com/auth/signup?utm_source=python-sdk&utm_medium=sdk&utm_content=readme)
and provide it through the environment. Do not put a key in source code, a
notebook cell, a URL, logs, screenshots, or issue text.

```bash
export OILPRICEAPI_KEY="your-key-from-the-dashboard"
```

The API authentication header is `Authorization: Token YOUR_API_KEY`.

## First Request With Source Context

The canonical first request is
`GET /v1/prices/latest?by_code=BRENT_CRUDE_USD`. This example fails closed if
the response omits the context needed to interpret the value:

```python
import math
import os

from oilpriceapi import OilPriceAPI

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"], max_retries=1) as client:
    payload = client.request(
        "GET",
        "/v1/prices/latest",
        params={"by_code": "BRENT_CRUDE_USD"},
        timeout=30,
    )

record = payload.get("data")
if not isinstance(record, dict):
    raise RuntimeError("EMPTY_RESPONSE: no price record returned")

price = record.get("price")
if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price):
    raise RuntimeError("MALFORMED_RESPONSE: price is not a finite number")

source = record.get("source")
metadata = record.get("metadata")
if not source and isinstance(metadata, dict):
    source = metadata.get("source")

timestamp_field = next(
    (
        field
        for field in ("as_of", "source_timestamp", "created_at", "updated_at")
        if isinstance(record.get(field), str) and record[field].strip()
    ),
    None,
)

required_text = {
    "code": record.get("code"),
    "currency": record.get("currency"),
    "unit": record.get("unit"),
    "source": source,
}
if timestamp_field is None or any(
    not isinstance(value, str) or not value.strip()
    for value in required_text.values()
):
    raise RuntimeError("MALFORMED_RESPONSE: source context is incomplete")

print(
    {
        **required_text,
        "price": float(price),
        "api_timestamp_field": timestamp_field,
        "api_timestamp": record[timestamp_field],
        "freshness": record.get("data_status") or record.get("freshness"),
    }
)
```

The reviewed standalone form is
[`examples/snippets/latest_price.py`](examples/snippets/latest_price.py). CI
executes it against production-shaped fixtures and publishes its code and
checksum in the release snippet manifest.

## Typed Client

For applications that only need the normalized core fields:

```python
import os

from oilpriceapi import OilPriceAPI

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"]) as client:
    price = client.prices.get("BRENT_CRUDE_USD")

print(
    price.commodity,
    price.value,
    price.currency,
    price.unit,
    price.timestamp.isoformat(),
)
```

Use the raw first-request pattern when downstream logic requires the exact
source and timestamp-field semantics from the API response.

## Spreads and Indicators

`client.spreads` and `client.indicators` return typed models for the
server-calculated `/v1/spreads/*` and `/v1/indicators/*` routes: crack, gasoil
crack, basis, curve structure, refinery margin, physical premium, fuel-switching
parity, price context, storage analytics, market annotations, and CFTC
positioning. The async client exposes the same methods. These routes require a
paid plan; other plans receive `PermissionDeniedError` (`PREMIUM_REQUIRED`).

```python
import os

from oilpriceapi import OilPriceAPI

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"]) as client:
    crack = client.spreads.crack(spread_type="3-2-1")
    history = client.spreads.crack_historical(start_date="2026-08-01")

print(crack.value, crack.unit, crack.timestamp.isoformat())
print(history.period.start, history.coverage.from_, history.coverage.observations)
```

Units, timestamps, and nulls are kept as sent. A history response reports the
window the server applied (`period`) separately from what it returned
(`coverage`, where available). A successful response that does not match its
model raises `OilPriceAPIError` with code `MALFORMED_RESPONSE`. See
[`examples/spreads_indicators.py`](examples/spreads_indicators.py).

## Permit To Production

Well-level production coverage is narrower than permit coverage. Check the
live coverage response before following a permit into monthly production:

```python
import os

from oilpriceapi import OilPriceAPI
from oilpriceapi.exceptions import DataNotFoundError

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"]) as client:
    summary = client.well_production.summary()
    if not isinstance(summary, dict):
        raise RuntimeError("MALFORMED_RESPONSE: well-production summary is invalid")
    coverage = summary.get("coverage")
    if not isinstance(coverage, dict):
        raise RuntimeError("MALFORMED_RESPONSE: well-production coverage is missing")

    covered_state_values = coverage.get("well_level_states_with_data")
    if not isinstance(covered_state_values, list):
        raise RuntimeError("MALFORMED_RESPONSE: well-level state coverage is missing")
    covered_states = set(covered_state_values)
    permits = client.ei.well_permits.search(states="TX", well_name="Eagle")

    for permit in permits:
        api_number = permit.get("api_number")
        if (
            permit.get("state_code") not in covered_states
            or not isinstance(api_number, str)
            or len(api_number) != 14
            or not api_number.isascii()
            or not api_number.isdigit()
        ):
            continue

        try:
            production = client.well_production.well(api_number)
        except DataNotFoundError:
            continue
        well = permit.get("well")
        well_name = well.get("name") if isinstance(well, dict) else None
        print(well_name, production.get("data", []))
```

An empty permit search or production history is a valid data state. Do not
infer broader well-level coverage from the presence of permit data or an SDK
helper; dataset and account availability come from the current API response.

## Carrier Fuel Surcharges

Weekly fuel surcharges for LTL carriers and, per service level, for parcel
carriers. Each rate keeps the carrier's `effective_date` and the `source` URL
and `retrieved_at` time it was retrieved from; a null the API sends (for
example `doe_diesel_price` on parcel rates) stays `None`.

```python
import os

from oilpriceapi import OilPriceAPI

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"]) as client:
    odfl = client.fuel_surcharge.latest("odfl")
    history = client.fuel_surcharge.history("odfl", per_page=10)
    ups_ground = client.fuel_surcharge.parcel_latest_rate("ups", "ground")

print(odfl.surcharge_percent, odfl.effective_date, odfl.source)
print(history.meta.total_count, [row.effective_date for row in history.history])
print(ups_ground.surcharge_percent, ups_ground.service_level)
```

An unknown or uncovered carrier raises `DataNotFoundError` with the covered
carriers in `error.suggestions`. `page` must be 1 or more and `per_page` 1 to
100; the SDK refuses other values rather than letting the API clamp them.
See [`examples/fuel_surcharge.py`](examples/fuel_surcharge.py).

## Recipes: Signed Receipts, Freight Audits, and AI Grounding

### Quant & Compliance: Point-in-Time (`as_of`) + Ed25519 Signed Receipt

Responses signed with `X-OilPriceAPI-*` Ed25519 headers can be verified locally
against `https://api.oilpriceapi.com/.well-known/jwks.json` (with 1-hour in-memory
JWKS caching and automatic refresh on key rotation) using the exact raw wire
bytes — JSON is never re-serialized:

```python
import os

from oilpriceapi import OilPriceAPI

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"], verify_responses=True) as client:
    payload = client.request("GET", "/v1/prices/latest", params={"by_code": "BRENT_CRUDE_USD"})
    receipt = client.last_signature_receipt

record = payload["data"]
as_of = record.get("as_of") or record.get("created_at")
assert receipt is not None and receipt.verified
print(record["price"], as_of, receipt.key_id, receipt.verify_url)
```

Install `pip install "oilpriceapi[verify]"` for offline Ed25519 verification via
`cryptography`. Without that extra, `client.verify_last_response()` and
`client.verify_signature(...)` verify via `POST /v1/verify`.

### Freight & Maritime: Diesel Lookup + Audit-Ready Fuel Surcharge Receipt

Combine a live state diesel lookup (or your own benchmark fuel price) with the
zero-dependency `calculate_fuel_surcharge` helper to attach an audit-ready
cryptographic receipt to freight or maritime invoices:

```python
import os

from oilpriceapi import OilPriceAPI, calculate_fuel_surcharge

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"]) as client:
    # Live state diesel lookup + verified Ed25519 receipt attached automatically
    invoice_fsc = client.fuel_surcharge.calculate(
        state="CA",
        base_fuel_price=1.25,
        mpg=6.0,
        miles=450,
        verify_receipt=True,
    )

print(
    f"FSC {invoice_fsc.fsc_percent}% | ${invoice_fsc.per_mile_rate:.4f}/mi | "
    f"Total ${invoice_fsc.total_surcharge:.2f} | Verify: {invoice_fsc.verify_url}"
)

# Pure offline calculation (no network call required)
offline = calculate_fuel_surcharge(
    current_fuel_price=3.85,
    base_fuel_price=1.25,
    mpg=6.0,
    miles=450,
    source_timestamp="2026-12-24T00:00:00Z",
)
```

### AI Agents: Cryptographically Grounded Market Briefs

Give agent tool outputs a tamper-evident audit trail (`content_sha256`,
`key_id`, `signature`, and `verify_url`):

```python
import os

from oilpriceapi import OilPriceAPI

with OilPriceAPI(api_key=os.environ["OILPRICEAPI_KEY"]) as client:
    brief = client.market_brief(["BRENT_CRUDE_USD", "WTI_USD"], narrative=True)
    receipt = client.verify_last_response()

grounded_citation = {
    "as_of": brief.as_of.isoformat() if brief.as_of else None,
    "prices": {c.code: c.price for c in brief.commodities},
    "signature_verified": bool(receipt and receipt.verified),
    "verify_url": receipt.verify_url if receipt else None,
}
```

### ETag Conditional Caching (`304 Not Modified`)

`OilPriceAPI` and `AsyncOilPriceAPI` cache `ETag` headers on `GET` requests by
default (`enable_etag_cache=True`) and send `If-None-Match` on repeat calls.
When the server answers `304 Not Modified`, the client returns the cached
response body and preserves the associated signature receipt, avoiding redundant
transfers on unchanged data. Inspect stats with `client.etag_cache_stats` or
clear the cache with `client.clear_etag_cache()`.

## UK NBP Gas and Irish Power Settlements

```python
curve = client.futures.settlement_curve("nbp-gas", date="2026-12-23")
history = client.futures.settlement_history("irish-power", "2027-Q1")
```

NBP is quoted in pence per therm; its quarters, seasons and years are averages
derived from the monthly contracts and are marked `derived`. Irish power is
quoted in EUR per MWh and is thinly traded, so a settlement may be an exchange
estimate. Both are end-of-day values, one per trading date. The UK day-ahead price is the ordinary
code `NATURAL_GAS_NBP_DAY_AHEAD_GBP`, also in pence per therm.

## Complete pandas DataFrames

Install the optional pandas support, then request a historical DataFrame:

```python
df = client.historical.to_dataframe(
    commodity="BRENT_CRUDE_USD",
    start="2026-01-01",
    end="2026-06-30",
    per_page=500,
)
```

`to_dataframe()` fetches every page automatically. `per_page` controls the
request page size, not the total result size, and must be an integer from 1 to
1000. The DataFrame preserves each API row's `currency` and `unit`; a missing
currency remains missing rather than being labeled USD. Exact records repeated
by an overlapping page boundary are returned once, while distinct records are
retained. Empty results have a stable schema with a `date` index.

The same `per_page` behavior applies to date-range queries through
`client.prices.to_dataframe(...)`. See the
[DataFrames and pagination guide](docs/DATAFRAMES.md) for the complete
contract.

## Dates and Commodity Codes

Date strings must be real calendar dates in exact `YYYY-MM-DD` form. Malformed
values are rejected before an API request, while well-formed ranges are still
validated authoritatively by the server.

Search the current API catalog instead of maintaining a local code list:

```python
matches = client.commodities.search("brent crude", limit=5)
print([commodity["code"] for commodity in matches])
```

Invalid-code API responses expose sanitized recovery values through
`error.suggestions` and `error.invalid_codes`. See the
[dates and commodity-code guide](docs/CODE_GUIDANCE.md) for sync/async examples
and failure behavior.

## Recovery

The package exposes typed errors for the customer-recoverable boundaries:

```python
from oilpriceapi import (
    AuthenticationError,
    BillingWarning,
    OilPriceAPI,
    OilPriceAPIError,
    PaymentRequiredError,
    RateLimitError,
    TimeoutError,
)


def handle_billing_warning(warning: BillingWarning) -> None:
    print("Proactive billing notice:", warning.status, warning.action)


client = OilPriceAPI(on_billing_warning=handle_billing_warning)

try:
    price = client.prices.get("BRENT_CRUDE_USD")
except AuthenticationError:
    print("Replace the missing, expired, or revoked API key.")
except PaymentRequiredError as error:
    # Self-serve recovery URLs parsed directly from 402 payloads
    print("One-time credit pack:", error.credit_pack_checkout_url)
    print("Checkout:", error.checkout_url)
    print("Upgrade:", error.upgrade_url)
    print("Billing portal:", error.portal_url)
except RateLimitError as error:
    print("Wait for the API-provided reset window.", error.seconds_until_reset)
except TimeoutError:
    print("Retry once, then check https://status.oilpriceapi.com.")
except OilPriceAPIError as error:
    # Safe support context: do not log your API key or request headers.
    if error.request_id:
        print("Support request ID:", error.request_id)
    if error.status_code == 403:
        print(
            "Review dataset access for this account.",
            error.required_plan,
            error.required_feature,
            error.remediation_url,
        )
    else:
        raise
```

Proactive `X-OilPriceAPI-Billing-Status` and `X-OilPriceAPI-Billing-Action`
headers on 2xx responses are captured on `client.last_billing_warning` and
optionally delivered to `on_billing_warning` or Python `warnings.warn`
(`warn_on_billing_headers=True`).

All non-2xx responses share the same `OilPriceAPIError` attributes, including
`status_code`, `code`, `request_id`, plan/feature recovery fields
(`checkout_url`, `credit_pack_checkout_url`, `upgrade_url`, `portal_url`,
`remediation_url`), retry metadata, commodity `suggestions` and
`invalid_codes`, sanitized response `headers`, `raw_body`, and `raw_text`. Canonical nested, fail/data, and legacy
flat API error envelopes are normalized into that contract. Transport failures
use `NetworkError`; timeouts remain the more specific `TimeoutError`.

Executable recovery examples cover 401, 403, 429, and timeout responses under
[`examples/snippets/`](examples/snippets/). Empty or malformed successful
responses should stop analysis rather than inventing a price, unit, currency,
source, or timestamp.

## Capabilities

The client includes resources for latest and historical values plus additional
dataset and workflow families. Availability is determined by the live API and
account entitlement, not by the presence of a helper method in the package.

- Use [API documentation](https://docs.oilpriceapi.com) for current paths and parameters.
- Use the [commodity catalog](https://www.oilpriceapi.com/commodities) to inspect codes.
- Use [pricing](https://www.oilpriceapi.com/pricing) to review current account options.
- Use the [data usage policy](https://www.oilpriceapi.com/legal/data-usage) before redistributing data.

Standard plans provide API access, normalization, monitoring, and delivery;
they do not transfer ownership of underlying source data or unrestricted raw
data redistribution rights.

## Reproducible Examples

The [OilPriceAPI Python tutorial](https://www.oilpriceapi.com/blog/python-oil-price-api-tutorial)
walks through authentication, source timestamps, error recovery, and a daily
refresh pattern.

Website and documentation snippets are maintained in `examples/snippets/`.
Every release attaches a versioned manifest containing the package version,
minimum runtime, source commit, expected response shape, exact code, and SHA-256
for each example.

```bash
python scripts/generate_snippet_manifest.py \
  --source-commit "$(git rev-parse HEAD)" \
  --output artifacts/snippets/oilpriceapi-python-snippets-v1.json
```

## Development

The [performance guide](docs/PERFORMANCE_GUIDE.md) documents timeout,
connection-pooling, batching, retry, and troubleshooting behavior without
making a universal latency promise. The
[release process](docs/RELEASE_PROCESS.md) documents the actual PyPI gate and
immutable-version recovery procedure.

```bash
python -m pip install -e '.[dev]'
python scripts/validate_storefront_claims.py
pytest tests/ --ignore=tests/integration --ignore=tests/contract -m 'not slow'
python -m build
```

Live tests require an explicitly supplied non-customer test credential. Unit
and snippet tests use local fixtures and do not print or persist credentials.

## Benchmarks & Provider Comparison (Brent & WTI)

For developers evaluating Brent (`BRENT_CRUDE_USD`) and WTI (`WTI_USD`) crude
oil price APIs across dedicated energy feeds, multi-asset vendors (Twelve Data),
institutional exchange feeds (Databento, ICE, CME, Barchart), and U.S. EIA open
data:

- [Oil Price API Benchmark 2026](https://www.oilpriceapi.com/benchmarks/oil-price-api) — honest trade-off matrix and methodology
- [Open-source benchmark harness](https://github.com/OilpriceAPI/oil-price-api-benchmark) — zero-dependency Python & Node.js runner
- [Crude Oil Price API (WTI & Brent)](https://www.oilpriceapi.com/crude-oil-price-api) — canonical codes and single-call REST JSON access
- Hosted MCP server for AI agents: `https://mcp.oilpriceapi.com/mcp` (`npx -y oilpriceapi-mcp`)

## Support

- [API documentation](https://docs.oilpriceapi.com)
- [Service status](https://status.oilpriceapi.com)
- [Product facts](https://api.oilpriceapi.com/product-facts.json)
- [GitHub issues](https://github.com/OilpriceAPI/python-sdk/issues)

Licensed under the [MIT License](LICENSE).
