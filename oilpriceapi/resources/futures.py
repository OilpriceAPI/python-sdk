"""
Futures Resource

Futures contract price operations.

Endpoints are keyed by instrument-generic slugs (e.g. ``"brent"``), not by raw
exchange contract code. The latest-curve route is ``GET /v1/futures/{slug}``
and the sub-resources are ``/{slug}/curve``, ``/historical``, ``/ohlc``,
``/intraday`` and ``/spread-history``. Each method accepts either a slug or a
friendly contract code (e.g. ``"BZ"``, ``"CL"``, ``"NG"``) and normalizes it
via :mod:`._futures_slug`.

Valid slugs: ``brent``, ``wti``, ``gasoil``, ``natural-gas``,
``ttf-gas``, ``lng-jkm``, ``eu-carbon``, ``uk-carbon`` (+ continuous slugs
``continuous/brent`` and ``continuous/wti``).

``nbp-gas`` (UK NBP gas) and ``irish-power`` (Irish SEM baseload power) are
daily settlement curves: use ``settlement_curve`` and ``settlement_history``.

Examples:
    >>> client.futures.latest("brent")
    >>> client.futures.latest("wti")
    >>> client.futures.latest("gasoil")
    >>> client.futures.latest("eu-carbon")
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional, Union

from ..resource_validators import format_date
from ._futures_slug import (
    SETTLEMENT_CURVE_SLUGS,
    normalize_futures_slug,
    normalize_quote_slug,
    normalize_settlement_slug,
    require_delivery,
)
from ._removed import removed_endpoint


class FuturesResource:
    """Resource for futures contract operations."""

    def __init__(self, client):
        """Initialize futures resource.

        Args:
            client: OilPriceAPI client instance
        """
        self.client = client

    def latest(self, contract: str) -> Dict[str, Any]:
        """Get the latest futures curve for a contract family.

        Args:
            contract: Futures slug (e.g. ``"brent"``, ``"wti"``) or a
                friendly contract code (e.g. ``"BZ"``, ``"CL"``, ``"NG"``).

        Returns:
            Latest futures curve data (front month + forward contracts)

        Example:
            >>> curve = client.futures.latest("brent")
            >>> # Friendly code form also works:
            >>> curve = client.futures.latest("BZ")
            >>> print(curve["front_month"]["last_price"])
        """
        slug = normalize_futures_slug(contract)
        response = self.client.request(
            method="GET",
            path=f"/v1/futures/{slug}"
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def historical(
        self,
        contract: str,
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None
    ) -> List[Dict[str, Any]]:
        """Get historical futures prices for a contract.

        Args:
            contract: Futures slug or friendly contract code (see ``latest``).
            start_date: Start date for historical data
            end_date: End date for historical data

        Returns:
            List of historical price records

        Example:
            >>> history = client.futures.historical(
            ...     contract="wti",
            ...     start_date="2024-01-01",
            ...     end_date="2024-12-31"
            ... )
            >>> for record in history:
            ...     print(f"{record['date']}: ${record['price']:.2f}")
        """
        slug = normalize_quote_slug(contract)
        params = {}
        if start_date is not None:
            params["start_date"] = self._format_date(start_date)
        if end_date is not None:
            params["end_date"] = self._format_date(end_date)

        response = self.client.request(
            method="GET",
            path=f"/v1/futures/{slug}/historical",
            params=params
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def ohlc(self, contract: str, date: Optional[str] = None) -> Dict[str, Any]:
        """Get OHLC (Open, High, Low, Close) data for a contract.

        Args:
            contract: Futures slug or friendly contract code (see ``latest``).
            date: Specific date for OHLC data (defaults to latest)

        Returns:
            OHLC data with open, high, low, close, and volume

        Example:
            >>> ohlc = client.futures.ohlc("wti")
            >>> print(f"Open: ${ohlc['open']:.2f}")
            >>> print(f"High: ${ohlc['high']:.2f}")
            >>> print(f"Low: ${ohlc['low']:.2f}")
            >>> print(f"Close: ${ohlc['close']:.2f}")
        """
        slug = normalize_quote_slug(contract)
        params = {}
        if date is not None:
            params["date"] = format_date(date)

        response = self.client.request(
            method="GET",
            path=f"/v1/futures/{slug}/ohlc",
            params=params
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def intraday(self, contract: str) -> List[Dict[str, Any]]:
        """Get intraday futures prices for a contract.

        Args:
            contract: Futures slug or friendly contract code (see ``latest``).

        Returns:
            List of intraday price records

        Example:
            >>> intraday = client.futures.intraday("wti")
            >>> for record in intraday:
            ...     print(f"{record['time']}: ${record['price']:.2f}")
        """
        slug = normalize_quote_slug(contract)
        response = self.client.request(
            method="GET",
            path=f"/v1/futures/{slug}/intraday"
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def spreads(self, contract1: str, contract2: str) -> Dict[str, Any]:
        """Deprecated: the API has no two-contract spread route (#153).

        Use ``client.futures.calendar_spreads(contract)`` for the calendar
        spreads of one contract family.

        Raises:
            ValidationError: Always (``code="ENDPOINT_NOT_AVAILABLE"``); no
                request is sent.
        """
        removed_endpoint(
            "client.futures.spreads()",
            "client.futures.calendar_spreads(contract)",
        )

    def calendar_spreads(self, contract: str) -> Dict[str, Any]:
        """Get calendar spreads across the forward curve of a contract family.

        Calls ``GET /v1/futures/{slug}/spreads``.

        Args:
            contract: Futures slug or friendly contract code (see ``latest``).

        Returns:
            Spread analysis: ``analysis_period``, ``date_range``,
            ``total_pairs`` and a ``spreads`` list of front/back contract
            pairs.

        Example:
            >>> result = client.futures.calendar_spreads("brent")
            >>> for s in result["spreads"]:
            ...     print(s["front_contract"], s["back_contract"])
        """
        slug = normalize_quote_slug(contract)
        response = self.client.request(
            method="GET",
            path=f"/v1/futures/{slug}/spreads"
        )

        if "data" in response:
            return response["data"]
        return response

    def curve(self, contract: str) -> List[Dict[str, Any]]:
        """Get the futures curve (contango/backwardation) for a contract.

        Args:
            contract: Futures slug or friendly contract code (see ``latest``).

        Returns:
            List of futures curve data points. ``nbp-gas`` and ``irish-power``
            return the ``settlement_curve`` response instead.

        Example:
            >>> curve = client.futures.curve("wti")
            >>> for point in curve:
            ...     print(f"{point['month']}: ${point['price']:.2f}")
        """
        slug = normalize_futures_slug(contract)
        path = f"/v1/futures/{slug}/curve"
        if slug in SETTLEMENT_CURVE_SLUGS:
            path = f"/v1/futures/{slug}"
        response = self.client.request(method="GET", path=path)

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    def settlement_curve(
        self,
        contract: str,
        date: Optional[Union[str, date, datetime]] = None,
    ) -> Dict[str, Any]:
        """Get the UK NBP gas or Irish power settlement curve for one trading date.

        NBP is quoted in pence per therm (``currency`` is ``"GBp"``, not
        pounds). Its quarters, seasons and years are day-weighted averages
        derived from the monthly contracts and carry ``derived: True``. Irish
        power is quoted in EUR per MWh and is thinly traded, so a settlement
        may be an exchange estimate.

        Args:
            contract: ``"nbp-gas"`` (or ``"NBP"``) or ``"irish-power"`` (or
                ``"ISEM"``).
            date: Trading date. Defaults to the latest available date.

        Returns:
            ``name``, ``exchange``, ``currency``, ``unit``, ``trade_date``,
            ``stale`` and a ``contracts`` list with ``contract``, ``period``,
            ``delivery_start``, ``delivery_end``, ``settlement``, ``derived``.

        Example:
            >>> curve = client.futures.settlement_curve("nbp-gas", date="2026-12-23")
            >>> for row in curve["contracts"]:
            ...     print(row["contract"], row["settlement"], curve["unit"])
        """
        slug = normalize_settlement_slug(contract)
        params = {}
        if date is not None:
            params["date"] = format_date(date)
        response = self.client.request(
            method="GET", path=f"/v1/futures/{slug}", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    def settlement_history(
        self,
        contract: str,
        delivery: str,
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None,
    ) -> Dict[str, Any]:
        """Get daily settlements for one UK NBP gas or Irish power contract.

        Args:
            contract: ``"nbp-gas"`` (or ``"NBP"``) or ``"irish-power"`` (or
                ``"ISEM"``).
            delivery: Month ``"2027-01"``, quarter ``"2027-Q1"``, year
                ``"2027"`` or, for NBP only, season ``"2027-summer"`` or
                ``"2027-winter"``.
            start_date: First trading date. Defaults to 365 days before
                ``end_date``. The API allows at most 1830 days.
            end_date: Last trading date. Defaults to today.

        Returns:
            ``currency``, ``unit``, ``contract``, ``derived``, ``count`` and a
            ``settlements`` list of ``trade_date`` and ``settlement``, oldest
            first.

        Example:
            >>> history = client.futures.settlement_history("irish-power", "2027-Q1")
            >>> for row in history["settlements"]:
            ...     print(row["trade_date"], row["settlement"])
        """
        slug = normalize_settlement_slug(contract)
        params = {"contract": require_delivery(delivery)}
        if start_date is not None:
            params["start_date"] = format_date(start_date)
        if end_date is not None:
            params["end_date"] = format_date(end_date)
        response = self.client.request(
            method="GET", path=f"/v1/futures/{slug}/historical", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    def continuous(self, contract: str, months: int = 12) -> List[Dict[str, Any]]:
        """Get continuous (auto-rolled) front-month futures history.

        Continuous series are exposed at ``/v1/futures/continuous/{brent,wti}``.

        Args:
            contract: A continuous slug (``"continuous/brent"`` /
                ``"continuous/wti"``) or a friendly code that resolves to one
                of the continuous families (``"BZ"`` -> Brent, ``"CL"`` -> WTI).
            months: Number of months of history (default: 12)

        Returns:
            List of continuous contract prices

        Example:
            >>> history = client.futures.continuous("continuous/wti", months=24)
            >>> for record in history:
            ...     print(f"{record['date']}: ${record['price']:.2f}")
        """
        slug = self._continuous_slug(contract)
        response = self.client.request(
            method="GET",
            path=f"/v1/futures/{slug}/historical",
            params={"months": months}
        )

        # Parse response
        if "data" in response:
            return response["data"]
        return response

    @staticmethod
    def _continuous_slug(contract: str) -> str:
        """Resolve ``contract`` to a ``continuous/{brent,wti}`` slug."""
        slug = normalize_futures_slug(contract)
        if slug.startswith("continuous/"):
            return slug
        if slug == "brent":
            return "continuous/brent"
        if slug == "wti":
            return "continuous/wti"
        raise ValueError(
            f"Continuous futures are only available for Brent and WTI, "
            f"got {contract!r}. Use 'continuous/brent', 'continuous/wti', "
            f"'BZ' or 'CL'."
        )

    def _format_date(self, date_input: Union[str, date, datetime]) -> str:
        """Format date for API."""
        return format_date(date_input)
