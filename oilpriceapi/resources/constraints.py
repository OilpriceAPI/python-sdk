"""
Energy Supply Constraints Resource

Typed access to OilPriceAPI's Energy Supply Constraints endpoints:
- ``GET /v1/constraints/monitors``: source-attributed catalog of public-agency
  Global & North American supply constraint monitors (all plans).
- ``GET /v1/constraints/us``: U.S. national seasonal supply-pressure index
  (beta, Starter+ plans).
- ``GET /v1/constraints/padd/{padd}``: PADD 1–5 regional seasonal supply-pressure
  index (beta, Starter+ plans).
"""

from typing import Any, Dict, Optional, Tuple, Union

from ..exceptions import ValidationError

CONSTRAINT_MONITOR_REGIONS: Tuple[str, ...] = ("north_america", "europe", "global")
CONSTRAINT_MONITOR_CATEGORIES: Tuple[str, ...] = (
    "infrastructure",
    "power_grid",
    "waterways_weather",
    "maritime",
    "compliance_positioning",
)
VALID_PADD_NUMBERS: Tuple[int, ...] = (1, 2, 3, 4, 5)


def _normalize_filter(value: Optional[str], allowed: Tuple[str, ...], name: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a string")
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized not in allowed:
        raise ValidationError(
            f"Invalid {name} filter '{value}'. Allowed values: {', '.join(allowed)}."
        )
    return normalized


def _normalize_padd(padd: Union[int, str]) -> int:
    if isinstance(padd, bool):
        raise ValidationError("padd must be an integer 1 through 5 (or 'padd1'..'padd5')")
    if isinstance(padd, int):
        number = padd
    elif isinstance(padd, str):
        cleaned = padd.strip().lower()
        if cleaned.startswith("padd"):
            cleaned = cleaned[4:].strip()
        if not cleaned.isdigit():
            raise ValidationError(
                f"Invalid padd '{padd}'. Use 1 through 5 (or 'padd1'..'padd5')."
            )
        number = int(cleaned)
    else:
        raise ValidationError("padd must be an integer 1 through 5 (or 'padd1'..'padd5')")

    if number not in VALID_PADD_NUMBERS:
        raise ValidationError(f"Invalid padd '{padd}'. Use 1 through 5.")
    return number


def _build_monitors_params(
    region: Optional[str] = None, category: Optional[str] = None
) -> Dict[str, str]:
    params: Dict[str, str] = {}
    norm_region = _normalize_filter(region, CONSTRAINT_MONITOR_REGIONS, "region")
    norm_category = _normalize_filter(category, CONSTRAINT_MONITOR_CATEGORIES, "category")
    if norm_region is not None:
        params["region"] = norm_region
    if norm_category is not None:
        params["category"] = norm_category
    return params


def _unwrap_data(response: Any) -> Dict[str, Any]:
    if isinstance(response, dict) and "data" in response and isinstance(response["data"], dict):
        return response["data"]
    return response


class ConstraintsResource:
    """Synchronous resource for ``/v1/constraints/*``."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def monitors(
        self,
        region: Optional[str] = None,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List OilPriceAPI's Energy Supply Constraint monitors catalog.

        Calls ``GET /v1/constraints/monitors``.

        Args:
            region: Optional region filter: ``"north_america"``, ``"europe"``,
                or ``"global"``.
            category: Optional category filter: ``"infrastructure"``,
                ``"power_grid"``, ``"waterways_weather"``, ``"maritime"``,
                or ``"compliance_positioning"``.

        Returns:
            Dictionary with ``monitors``, ``total``, and ``filters``.
        """
        params = _build_monitors_params(region=region, category=category)
        response = self.client.request(
            method="GET",
            path="/v1/constraints/monitors",
            params=params or None,
        )
        return _unwrap_data(response)

    def us(self) -> Dict[str, Any]:
        """Get the U.S. national Energy Supply Constraints index (beta).

        Calls ``GET /v1/constraints/us``.
        """
        response = self.client.request(method="GET", path="/v1/constraints/us")
        return _unwrap_data(response)

    def padd(self, padd: Union[int, str]) -> Dict[str, Any]:
        """Get a PADD 1–5 regional Energy Supply Constraints index (beta).

        Calls ``GET /v1/constraints/padd/{padd}``.

        Args:
            padd: PADD district number ``1`` through ``5`` (also accepts
                ``"1"``..``"5"`` or ``"padd1"``..``"padd5"``).
        """
        number = _normalize_padd(padd)
        response = self.client.request(method="GET", path=f"/v1/constraints/padd/{number}")
        return _unwrap_data(response)


class AsyncConstraintsResource:
    """Asynchronous resource for ``/v1/constraints/*``."""

    def __init__(self, client: Any) -> None:
        self.client = client

    async def monitors(
        self,
        region: Optional[str] = None,
        category: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List OilPriceAPI's Energy Supply Constraint monitors catalog."""
        params = _build_monitors_params(region=region, category=category)
        response = await self.client.request(
            method="GET",
            path="/v1/constraints/monitors",
            params=params or None,
        )
        return _unwrap_data(response)

    async def us(self) -> Dict[str, Any]:
        """Get the U.S. national Energy Supply Constraints index (beta)."""
        response = await self.client.request(method="GET", path="/v1/constraints/us")
        return _unwrap_data(response)

    async def padd(self, padd: Union[int, str]) -> Dict[str, Any]:
        """Get a PADD 1–5 regional Energy Supply Constraints index (beta)."""
        number = _normalize_padd(padd)
        response = await self.client.request(method="GET", path=f"/v1/constraints/padd/{number}")
        return _unwrap_data(response)
