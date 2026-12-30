"""
Futures slug normalization.

The OilPriceAPI futures endpoints are keyed by instrument-generic slugs, not by
exchange contract codes. The latest-curve route is ``GET /v1/futures/{slug}``
and the sub-resources are ``/v1/futures/{slug}/curve``, ``/historical``,
``/ohlc``, ``/intraday`` and ``/spread-history``. There is no ``?contract=``
route, so a caller passing a raw ticker such as ``"CL.1"`` would hit
``/v1/futures/CL.1`` and get a 404.

To keep the SDK friendly, callers may pass either:

* a canonical slug (``"brent"``, ``"wti"``, ``"natural-gas"``, ...),
* a legacy venue slug (``"ice-brent"``, ``"ice-wti"``, ...), or
* a familiar exchange/contract code (``"BZ"``, ``"CL"``, ``"NG"``, ...),

and :func:`normalize_futures_slug` resolves it to the canonical slug the API
expects. Continuous slugs (``"continuous/brent"``, ``"continuous/wti"``) are
passed through unchanged.

Mappings verified against the Rails API
(``app/controllers/v1/futures_controller.rb`` + ``config/routes.rb``).
"""

from typing import Dict, Set

from ..exceptions import FuturesContractError

# Canonical slugs emitted by the SDK for latest-curve routes.
VALID_SLUGS: Set[str] = {
    "brent",
    "wti",
    "gasoil",
    "natural-gas",
    "ttf-gas",
    "lng-jkm",
    "eu-carbon",
    "uk-carbon",
    "nbp-gas",
    "irish-power",
    "continuous/brent",
    "continuous/wti",
}

# UK NBP gas and Irish SEM baseload power. The API serves these as a settlement
# curve per trading date (``/v1/futures/{slug}``) plus per-contract history
# (``/historical?contract=``). They have no curve, ohlc, intraday or spreads
# route, and rows carry ``settlement`` rather than ``last_price``.
SETTLEMENT_CURVE_SLUGS: Set[str] = {"nbp-gas", "irish-power"}

# Older public route names remain valid caller inputs, but the SDK emits the
# instrument-generic route so new traffic does not encode a reporting venue.
LEGACY_SLUG_TO_CANONICAL: Dict[str, str] = {
    "ice-brent": "brent",
    "ice-wti": "wti",
    "ice-gasoil": "gasoil",
    "eua-carbon": "eu-carbon",
}

# Friendly exchange/contract codes -> canonical instrument slug.
# Keys are matched case-insensitively against the leading contract symbol
# (e.g. "CL", "CL.1", "CL1!" all resolve to wti).
CONTRACT_CODE_TO_SLUG: Dict[str, str] = {
    "BZ": "brent",
    "BRENT": "brent",
    "CL": "wti",
    "WTI": "wti",
    "G": "gasoil",
    "QS": "gasoil",
    "GASOIL": "gasoil",
    "NG": "natural-gas",    # NYMEX Henry Hub natural gas
    "NATGAS": "natural-gas",
    "TTF": "ttf-gas",       # ICE TTF natural gas
    "JKM": "lng-jkm",       # ICE/CME JKM LNG
    "LNG": "lng-jkm",
    "EUA": "eu-carbon",
    "EU_CARBON": "eu-carbon",
    "UKA": "uk-carbon",     # ICE UKA (UK) carbon
    "UK_CARBON": "uk-carbon",
    "NBP": "nbp-gas",       # UK NBP natural gas, pence per therm
    "ISEM": "irish-power",  # Irish SEM baseload power, EUR per MWh
}


#: A contract-order marker is one or two digits ("CL1", "CL12"). Three or more
#: is a year ("WTI2026") or an unknown code, and must not be discarded (#128).
_MAX_ORDER_MARKER_DIGITS = 2


def _is_month_or_order_suffix(tail: str) -> bool:
    """True when ``tail`` is a month/order marker rather than meaningful text.

    A contract code carries an order or expiry after the symbol ("CL.1",
    "CL1!", "BZ-2025-12"). A commodity code carries geography and currency
    ("LNG_NW_EUROPE_EUR"). Only the former may be discarded.
    """
    stripped = tail.strip().strip("!").replace("-", "").replace("_", "").replace(".", "")
    return stripped.isdigit() or stripped == ""


def normalize_futures_slug(contract: str) -> str:
    """Resolve a futures ``contract`` argument to the API's canonical slug.

    Accepts a canonical slug (returned unchanged), a continuous slug, or a
    friendly exchange/contract code (e.g. ``"BZ"``, ``"CL.1"``, ``"NG"``).

    Args:
        contract: A slug (``"brent"``) or a contract code (``"BZ"``).

    Returns:
        The instrument-generic slug the API expects (e.g. ``"brent"``).

    Raises:
        ValueError: If ``contract`` is empty or cannot be resolved.
    """
    if not contract or not str(contract).strip():
        raise ValueError("futures contract/slug must be a non-empty string")

    raw = str(contract).strip()
    lowered = raw.lower()

    # Already a canonical (or continuous) slug.
    if lowered in VALID_SLUGS:
        return lowered

    legacy_slug = LEGACY_SLUG_TO_CANONICAL.get(lowered)
    if legacy_slug is not None:
        return legacy_slug

    symbol = raw.upper()
    exact_code_slug = CONTRACT_CODE_TO_SLUG.get(symbol)
    if exact_code_slug is not None:
        return exact_code_slug

    # Contract code form: take the leading symbol before a month/order suffix
    # such as ".1", "1!", "-2025-12", "_2025_12".
    #
    # The discarded tail MUST look like a month/order marker. Splitting
    # unconditionally truncated spot commodity codes into contract codes and
    # returned a different instrument: measured against all 604 live catalog
    # codes on 2026-09-13, 18 were silently rewritten --
    #
    #   LNG_NW_EUROPE_EUR  -> lng-jkm  (NW Europe LNG in EUR -> JKM in USD)
    #   WTI_MIDLAND_USD    -> wti      (Permian basis grade -> Cushing WTI)
    #
    # -- discarding exactly the geography and currency that distinguish them.
    # Same class as the mcp-server substitution fixed in its v3.3.0. An
    # unrecognised input must raise, never guess: a refusal is recoverable, a
    # wrong instrument's curve is not.
    for sep in (".", "!", "-", "_", " "):
        if sep in symbol:
            head, tail = symbol.split(sep, 1)
            if not _is_month_or_order_suffix(tail):
                break
            symbol = head
    # Strip a trailing contract-ORDER marker (TradingView "CL1!" -> "CL1" -> "CL").
    #
    # This used to be an unconditional `rstrip("0123456789")`, which is the
    # other half of the guess #111 removed from the separator branch above.
    # A year is not an order marker, so "WTI2026" was answered with the
    # generic front-month "wti" -- a different instrument -- and the call
    # succeeded with nothing telling the caller their year had been discarded:
    #
    #   WTI2026   -> 'wti'        BRENT2027 -> 'brent'
    #   NG2026    -> 'natural-gas'  TTF2026 -> 'ttf-gas'
    #
    # CONTRACT_CODE_TO_SLUG holds no key containing a digit, so every one of
    # those came from the strip rather than a real mapping (#128).
    #
    # An order marker is one or two digits -- the same bound
    # `_is_month_or_order_suffix` already implies for the separator branch, and
    # wide enough for any front-month/second-month/"CL12" spelling. Anything
    # longer is a year or an unknown code and must fall through to the refusal
    # below: a refusal is recoverable, a wrong instrument's curve is not.
    trailing = len(symbol) - len(symbol.rstrip("0123456789"))
    if 0 < trailing <= _MAX_ORDER_MARKER_DIGITS:
        symbol = symbol[: len(symbol) - trailing].strip()

    slug = CONTRACT_CODE_TO_SLUG.get(symbol)
    if slug is not None:
        return slug

    valid = ", ".join(sorted(VALID_SLUGS))
    codes = ", ".join(sorted(CONTRACT_CODE_TO_SLUG))
    # FuturesContractError subclasses both ValidationError -- so the SDK's
    # documented `except OilPriceAPIError` catches it -- and ValueError, so
    # callers written against the old bare `raise ValueError` are unaffected.
    # #111 made this path far more common: it turned 18 live catalog codes from
    # a wrong answer into a refusal, and a refusal must be catchable (#122).
    raise FuturesContractError(
        f"Unknown futures contract/slug {contract!r}. "
        f"Pass a slug ({valid}) or a contract code ({codes}).",
        field="contract",
        value=contract,
    )


def normalize_quote_slug(contract: str) -> str:
    """Resolve ``contract`` for a route the settlement-curve families lack.

    Raises:
        FuturesContractError: For ``nbp-gas`` and ``irish-power``, naming the
            methods that do serve them.
    """
    slug = normalize_futures_slug(contract)
    if slug in SETTLEMENT_CURVE_SLUGS:
        raise FuturesContractError(
            f"The API has no such route for {slug!r}. Use "
            f"client.futures.settlement_curve({slug!r}) for the curve on one "
            f"trading date, or client.futures.settlement_history({slug!r}, "
            f"'2027-Q1') for one contract by trading date.",
            field="contract",
            value=contract,
        )
    return slug


def normalize_settlement_slug(contract: str) -> str:
    """Resolve ``contract`` to ``nbp-gas`` or ``irish-power``, or raise."""
    slug = normalize_futures_slug(contract)
    if slug not in SETTLEMENT_CURVE_SLUGS:
        raise FuturesContractError(
            f"Settlement curves are available for nbp-gas (NBP) and irish-power "
            f"(ISEM), got {contract!r}. Use client.futures.curve() for other "
            f"families.",
            field="contract",
            value=contract,
        )
    return slug


def require_delivery(delivery: str) -> str:
    """Return the trimmed delivery contract, or raise when it is blank."""
    if not delivery or not str(delivery).strip():
        raise FuturesContractError(
            "delivery must name one contract: a month ('2027-01'), a quarter "
            "('2027-Q1'), a year ('2027') or, for NBP, a season ('2027-summer', "
            "'2027-winter').",
            field="delivery",
            value=delivery,
        )
    return str(delivery).strip()
