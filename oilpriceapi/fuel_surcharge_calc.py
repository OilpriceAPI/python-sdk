"""Zero-dependency freight and maritime fuel surcharge calculator with audit receipts.

Calculates DOE/EIA-style per-mile fuel surcharge rates, percentage-of-linehaul
surcharges, and shipment totals, returning a typed :class:`FuelSurchargeAuditReceipt`
that carries source timestamp metadata and an optional Ed25519
:class:`~oilpriceapi.verification.SignatureReceipt` for invoice dispute resolution
and audit trails.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional, Union

from .exceptions import ValidationError
from .verification import DEFAULT_VERIFY_URL, SignatureReceipt

__all__ = [
    "FuelSurchargeAuditReceipt",
    "calculate_fuel_surcharge",
]


def _validate_finite_number(
    value: Any,
    field: str,
    *,
    allow_zero: bool = True,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(
            f"{field} must be a finite number, got {value!r}",
            field=field,
            value=value,
            status_code=None,
        )
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValidationError(
            f"{field} must be a finite number, got {value!r}",
            field=field,
            value=value,
            status_code=None,
        )
    if allow_zero and numeric < 0:
        raise ValidationError(
            f"{field} must be >= 0, got {value!r}",
            field=field,
            value=value,
            status_code=None,
        )
    if not allow_zero and numeric <= 0:
        raise ValidationError(
            f"{field} must be > 0, got {value!r}",
            field=field,
            value=value,
            status_code=None,
        )
    return numeric


def _normalize_timestamp(value: Optional[Union[str, datetime]]) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    raise ValidationError(
        f"source_timestamp must be a datetime, ISO string, or None, got {value!r}",
        field="source_timestamp",
        value=value,
        status_code=None,
    )


@dataclass(frozen=True)
class FuelSurchargeAuditReceipt:
    """Audit-ready fuel surcharge breakdown with cryptographic proof metadata.

    Attributes:
        fsc_percent: Fuel surcharge percentage (e.g. ``26.0`` for 26.0%).
        per_mile_rate: Fuel surcharge per mile in ``currency`` (e.g. ``0.4333``).
        total_surcharge: Total calculated surcharge for the shipment in ``currency``.
        current_fuel_price: Observed fuel/diesel price per ``unit``.
        base_fuel_price: Contractual baseline (peg) fuel price per ``unit``.
        mpg: Fleet fuel economy used for per-mile calculation.
        miles: Shipment distance in miles when supplied.
        linehaul_charge: Base freight / linehaul charge when supplied.
        calculation_basis: Basis used for ``total_surcharge`` (``"per_mile"``,
            ``"percent_of_linehaul"``, or ``"rate_only"``).
        currency: ISO currency code (default ``"USD"``).
        unit: Fuel price unit (default ``"gallon"``).
        commodity: Commodity or benchmark code (e.g. ``"DIESEL_US_AVERAGE"``, ``"CA_DIESEL"``).
        source: Data source label or URL (e.g. ``"EIA"`` or carrier tariff URL).
        source_timestamp: ISO-8601 source publication timestamp.
        signature_receipt: Attached Ed25519 :class:`SignatureReceipt` from the API response.
        verify_url: Public verification URL for third-party invoice auditors.
    """

    fsc_percent: float
    per_mile_rate: float
    total_surcharge: float
    current_fuel_price: float
    base_fuel_price: float
    mpg: float
    miles: Optional[float] = None
    linehaul_charge: Optional[float] = None
    calculation_basis: str = "rate_only"
    currency: str = "USD"
    unit: str = "gallon"
    commodity: Optional[str] = None
    source: Optional[str] = None
    source_timestamp: Optional[str] = None
    signature_receipt: Optional[SignatureReceipt] = None
    verify_url: str = DEFAULT_VERIFY_URL

    @property
    def is_cryptographically_verified(self) -> bool:
        """Return True when an attached signature receipt has been verified."""
        return bool(self.signature_receipt and self.signature_receipt.verified)

    def to_audit_dict(self) -> Dict[str, Any]:
        """Serialize into a flat JSON-friendly audit record for invoices and ERPs."""
        return {
            "fsc_percent": self.fsc_percent,
            "per_mile_rate": self.per_mile_rate,
            "total_surcharge": self.total_surcharge,
            "current_fuel_price": self.current_fuel_price,
            "base_fuel_price": self.base_fuel_price,
            "mpg": self.mpg,
            "miles": self.miles,
            "linehaul_charge": self.linehaul_charge,
            "calculation_basis": self.calculation_basis,
            "currency": self.currency,
            "unit": self.unit,
            "commodity": self.commodity,
            "source": self.source,
            "source_timestamp": self.source_timestamp,
            "verify_url": self.verify_url,
            "cryptographically_verified": self.is_cryptographically_verified,
            "signature_receipt": (
                self.signature_receipt.to_dict() if self.signature_receipt is not None else None
            ),
        }


def calculate_fuel_surcharge(
    *,
    current_fuel_price: float,
    base_fuel_price: float = 1.25,
    mpg: float = 6.0,
    miles: Optional[float] = None,
    linehaul_charge: Optional[float] = None,
    increment_step: float = 0.05,
    increment_percent: float = 0.5,
    surcharge_percent: Optional[float] = None,
    source_timestamp: Optional[Union[str, datetime]] = None,
    source: Optional[str] = None,
    commodity: Optional[str] = None,
    currency: str = "USD",
    unit: str = "gallon",
    signature_receipt: Optional[SignatureReceipt] = None,
    verify_url: Optional[str] = None,
) -> FuelSurchargeAuditReceipt:
    """Calculate a freight or maritime fuel surcharge and return an audit-ready receipt.

    Pure, zero-dependency calculation:

    * ``per_mile_rate = max(0.0, current_fuel_price - base_fuel_price) / mpg``
    * ``fsc_percent`` uses ``surcharge_percent`` when provided (for example from
      ``client.fuel_surcharge.latest("odfl").surcharge_percent``), or computes the
      DOE/EIA step percentage ``(max(0.0, current - base) / increment_step) * increment_percent``.
    * ``total_surcharge`` is ``per_mile_rate * miles`` when ``miles`` is supplied
      (FTL/per-mile contracts), or ``linehaul_charge * (fsc_percent / 100)`` when
      ``linehaul_charge`` is supplied without ``miles`` (LTL/parcel contracts).

    Raises:
        ValidationError: Locally (``status_code=None``) for invalid numeric inputs.
    """
    current = _validate_finite_number(current_fuel_price, "current_fuel_price", allow_zero=True)
    base = _validate_finite_number(base_fuel_price, "base_fuel_price", allow_zero=True)
    fleet_mpg = _validate_finite_number(mpg, "mpg", allow_zero=False)
    step = _validate_finite_number(increment_step, "increment_step", allow_zero=False)
    step_pct = _validate_finite_number(increment_percent, "increment_percent", allow_zero=True)

    validated_miles = (
        _validate_finite_number(miles, "miles", allow_zero=True) if miles is not None else None
    )
    validated_linehaul = (
        _validate_finite_number(linehaul_charge, "linehaul_charge", allow_zero=True)
        if linehaul_charge is not None
        else None
    )
    validated_override_pct = (
        _validate_finite_number(surcharge_percent, "surcharge_percent", allow_zero=True)
        if surcharge_percent is not None
        else None
    )
    normalized_ts = _normalize_timestamp(source_timestamp)

    price_delta = max(0.0, current - base)
    raw_per_mile = price_delta / fleet_mpg
    per_mile_rate = round(raw_per_mile, 4)

    if validated_override_pct is not None:
        fsc_percent = round(validated_override_pct, 4)
    elif price_delta <= 0.0:
        fsc_percent = 0.0
    else:
        fsc_percent = round((price_delta / step) * step_pct, 2)

    if validated_miles is not None and not (
        validated_linehaul is not None and validated_override_pct is not None
    ):
        total_surcharge = round(raw_per_mile * validated_miles, 2)
        calculation_basis = "per_mile"
    elif validated_linehaul is not None:
        total_surcharge = round(validated_linehaul * (fsc_percent / 100.0), 2)
        calculation_basis = "percent_of_linehaul"
    else:
        total_surcharge = 0.0
        calculation_basis = "rate_only"

    effective_verify_url = (
        verify_url
        or (signature_receipt.verify_url if signature_receipt is not None else None)
        or DEFAULT_VERIFY_URL
    )

    return FuelSurchargeAuditReceipt(
        fsc_percent=fsc_percent,
        per_mile_rate=per_mile_rate,
        total_surcharge=total_surcharge,
        current_fuel_price=current,
        base_fuel_price=base,
        mpg=fleet_mpg,
        miles=validated_miles,
        linehaul_charge=validated_linehaul,
        calculation_basis=calculation_basis,
        currency=currency,
        unit=unit,
        commodity=commodity,
        source=source,
        source_timestamp=normalized_ts,
        signature_receipt=signature_receipt,
        verify_url=effective_verify_url,
    )
