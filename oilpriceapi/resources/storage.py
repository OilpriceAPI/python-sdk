"""
Storage Resource

Oil inventory and storage data operations.
"""

import warnings
from datetime import date, datetime
from typing import Any, Dict, Optional, Union

from ..resource_validators import format_date
from ._route_args import storage_history_code, storage_history_period


def _filter_regional_storage(payload: Any, region: str) -> Any:
    """Filter a ``/v1/storage/regional`` payload client-side by region token.

    ``GET /v1/storage/regional`` returns all PADD regions and refuses unknown
    query parameters (such as ``?region=``) with HTTP 400.
    """
    target = region.strip().lower()
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).strip().lower() == target:
                return value
        if str(payload.get("region", "")).strip().lower() == target:
            return payload
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                code = str(item.get("code") or item.get("region") or "").strip().lower()
                if code == target:
                    return item
    return payload


class StorageResource:
    """Resource for oil storage and inventory data."""

    def __init__(self, client):
        """Initialize storage resource.

        Args:
            client: OilPriceAPI client instance
        """
        self.client = client

    def all(self) -> Dict[str, Any]:
        """Get all current storage data.

        Returns:
            Dictionary with all storage data including Cushing, SPR, and regional

        Example:
            >>> storage = client.storage.all()
            >>> print(f"Cushing: {storage['cushing']['value']} barrels")
            >>> print(f"SPR: {storage['spr']['value']} barrels")
        """
        response = self.client.request(
            method="GET",
            path="/v1/storage"
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def cushing(self) -> Dict[str, Any]:
        """Get Cushing, OK storage data.

        Returns:
            Cushing inventory data

        Example:
            >>> cushing = client.storage.cushing()
            >>> print(f"Cushing Inventory: {cushing['value']} barrels")
            >>> print(f"Change: {cushing['change']} barrels")
        """
        response = self.client.request(
            method="GET",
            path="/v1/storage/cushing"
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def spr(self) -> Dict[str, Any]:
        """Get Strategic Petroleum Reserve data.

        Returns:
            SPR inventory data

        Example:
            >>> spr = client.storage.spr()
            >>> print(f"SPR Inventory: {spr['value']} barrels")
            >>> print(f"Updated: {spr['updated_at']}")
        """
        response = self.client.request(
            method="GET",
            path="/v1/storage/spr"
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def regional(self, region: Optional[str] = None) -> Dict[str, Any]:
        """Get regional storage data.

        ``GET /v1/storage/regional`` returns all regions without accepting a
        ``region`` query parameter. Passing ``region`` is deprecated and now
        filters the response client-side rather than sending an unsupported
        query parameter.

        Args:
            region: Deprecated optional region filter (e.g., ``"PADD3"``),
                applied client-side.

        Returns:
            Regional storage data
        """
        if region is not None:
            warnings.warn(
                "Passing `region` to storage.regional() is deprecated: "
                "GET /v1/storage/regional returns all regions and refuses `?region=`. "
                "Filtering client-side instead.",
                DeprecationWarning,
                stacklevel=2,
            )

        response = self.client.request(
            method="GET",
            path="/v1/storage/regional",
        )

        payload = response["data"] if isinstance(response, dict) and "data" in response else response
        if region:
            return _filter_regional_storage(payload, region)
        return payload

    def history(self, code: str, period: str = "90d") -> Dict[str, Any]:
        """Get historical storage data for a storage series.

        Calls ``GET /v1/storage/history/{code}``.

        Args:
            code: Storage series code: ``CUSHING_STORAGE``, ``US_SPR``,
                ``SINGAPORE_STORAGE_TOTAL`` or ``ARA_STORAGE_TOTAL``. The
                short forms ``"cushing"`` and ``"spr"`` are accepted.
            period: Lookback window: ``"7d"``, ``"30d"``, ``"90d"``
                (default), ``"1y"`` or ``"all"``.

        Returns:
            ``{"code", "period", "history": [...], "statistics": {...}}``.
            Each history record has ``value`` (million barrels),
            ``data_date``, ``week_change`` and ``capacity_utilization``.

        Example:
            >>> result = client.storage.history("cushing", period="30d")
            >>> for record in result["history"]:
            ...     print(f"{record['data_date']}: {record['value']}M bbl")
        """
        response = self.client.request(
            method="GET",
            path=f"/v1/storage/history/{storage_history_code(code)}",
            params={"period": storage_history_period(period)}
        )

        if "data" in response:
            return response["data"]
        return response

    def _format_date(self, date_input: Union[str, date, datetime]) -> str:
        """Format date for API."""
        return format_date(date_input)
