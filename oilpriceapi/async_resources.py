from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence, Union, cast

from . import _fuel_surcharge_common as fs
from ._subscriptions_common import (
    build_attribution_headers,
    build_create_body,
    build_update_body,
    unwrap_events_page,
    unwrap_subscription,
    unwrap_subscription_list,
    validate_since,
    validate_subscription_id,
)
from .exceptions import ValidationError
from .metrics_models import (
    BasisSpread,
    BasisSpreadHistory,
    CftcPositioning,
    CftcPositioningHistory,
    CrackSpread,
    CrackSpreadAll,
    CrackSpreadHistory,
    CurveStructure,
    FuelSwitching,
    FuelSwitchingHistory,
    GasoilCrackSpread,
    MarketAnnotations,
    MarketAnnotationsBatch,
    PhysicalPremium,
    PhysicalPremiumHistory,
    PriceContext,
    RefineryMargin,
    RefineryMarginHistory,
    SparkSpread,
    SparkSpreadAll,
    SparkSpreadHistory,
    StorageAnalytics,
)
from .models import (
    DieselPrice,
    DieselStationsResponse,
    FuelSurchargeHistoryPage,
    FuelSurchargeRate,
    ParcelFuelSurchargeCarrier,
    PriceAlert,
    Subscription,
)
from .resource_validators import (
    VALID_OPERATORS,
    extract_commodity_catalog,
    format_date,
    normalize_api_number,
    search_commodity_catalog,
)
from .resources import _calculated_metrics as metrics_ops
from .resources._futures_slug import (
    SETTLEMENT_CURVE_SLUGS,
    normalize_futures_slug,
    normalize_quote_slug,
    normalize_settlement_slug,
    require_delivery,
)
from .resources._removed import removed_endpoint
from .resources._route_args import (
    bunker_grade_prefix,
    bunker_port_code,
    bunker_spread_params,
    filter_bunker_history,
    storage_history_code,
    storage_history_period,
)
from .resources.ei._envelopes import ei_data, unwrap_ei_collection, unwrap_ei_object
from .resources.ei.well_permits import unwrap_well_permit_search_response
from .resources.subscriptions import SubscriptionEventsPage


class AsyncDieselResource:
    def __init__(self, client):
        self.client = client

    async def get_price(self, state: str) -> DieselPrice:
        if not isinstance(state, str):
            raise ValidationError(message="State code must be a string", field="state", value=state)
        if len(state) != 2:
            raise ValidationError(
                message="State code must be a 2-letter US state code (e.g., 'CA', 'TX')",
                field="state", value=state
            )
        response = await self.client.request(
            method="GET", path="/v1/diesel-prices", params={"state": state.upper()}
        )
        payload = (
            response["data"]
            if isinstance(response, dict) and isinstance(response.get("data"), dict)
            else response
        )
        location = None
        if isinstance(payload, dict) and isinstance(payload.get("regional_average"), dict):
            price_data = dict(payload["regional_average"])
            location = payload.get("location")
        elif isinstance(payload, dict):
            price_data = dict(payload)
            location = payload.get("location")
        else:
            price_data = payload

        # `regional_average` carries `region` ("california"), not `state`, which
        # the model requires. The envelope's location block has the code; fall
        # back to what the caller asked for.
        #
        # The sync client has had this block since resources/diesel.py:116-118;
        # the async client never did, so the SAME response the sync client
        # parsed made this one raise "state: Field required" (#123).
        if isinstance(price_data, dict) and not price_data.get("state"):
            state_code = location.get("state_code") if isinstance(location, dict) else None
            price_data["state"] = (state_code or state).upper()

        return DieselPrice(**price_data)

    async def get_stations(self, lat: float, lng: float, radius: Optional[float] = 8047) -> DieselStationsResponse:
        if not isinstance(lat, (int, float)):
            raise ValidationError(message="Latitude must be a number", field="lat", value=lat)
        if not isinstance(lng, (int, float)):
            raise ValidationError(message="Longitude must be a number", field="lng", value=lng)
        if lat < -90 or lat > 90:
            raise ValidationError(message="Latitude must be between -90 and 90", field="lat", value=lat)
        if lng < -180 or lng > 180:
            raise ValidationError(message="Longitude must be between -180 and 180", field="lng", value=lng)
        if radius is not None:
            if not isinstance(radius, (int, float)):
                raise ValidationError(message="Radius must be a number", field="radius", value=radius)
            if radius < 0 or radius > 50000:
                raise ValidationError(
                    message="Radius must be between 0 and 50000 meters", field="radius", value=radius
                )
        # Read-shaped POST: a lat/lng/radius query that creates nothing, so
        # repeating it has the same effect as doing it once and it keeps the
        # retries #115 removed from genuine writes (#118).
        response = await self.client.request(
            method="POST", path="/v1/diesel-prices/stations",
            json_data={"lat": lat, "lng": lng, "radius": radius},
            idempotent=True
        )
        return DieselStationsResponse(**response)


class AsyncAlertsResource:
    def __init__(self, client):
        self.client = client

    async def list(self) -> List[PriceAlert]:
        response = await self.client.request(method="GET", path="/v1/alerts")
        if isinstance(response, list):
            alerts_data = response
        elif "alerts" in response:
            alerts_data = response["alerts"]
        elif "data" in response:
            alerts_data = response["data"]
        else:
            alerts_data = []
        return [PriceAlert(**a) for a in alerts_data]

    async def get(self, alert_id: str) -> PriceAlert:
        if not alert_id or not isinstance(alert_id, str):
            raise ValidationError(
                message="Alert ID must be a non-empty string", field="alert_id", value=alert_id
            )
        response = await self.client.request(method="GET", path=f"/v1/alerts/{alert_id}")
        if isinstance(response, dict) and "id" in response:
            alert_data = response
        elif "alert" in response:
            alert_data = response["alert"]
        elif "data" in response:
            alert_data = response["data"]
        else:
            alert_data = response
        return PriceAlert(**alert_data)

    async def create(
        self,
        name: str,
        commodity_code: str,
        condition_operator: str,
        condition_value: float,
        webhook_url: Optional[str] = None,
        enabled: bool = True,
        cooldown_minutes: int = 60,
        metadata: Optional[Dict[str, Any]] = None
    ) -> PriceAlert:
        if not name or not isinstance(name, str):
            raise ValidationError(
                message="Alert name is required and must be a string", field="name", value=name
            )
        if len(name) < 1 or len(name) > 100:
            raise ValidationError(message="Alert name must be 1-100 characters", field="name", value=name)
        if not commodity_code or not isinstance(commodity_code, str):
            raise ValidationError(
                message="Commodity code is required and must be a string",
                field="commodity_code", value=commodity_code
            )
        if not condition_operator:
            raise ValidationError(
                message="Condition operator is required", field="condition_operator", value=condition_operator
            )
        if condition_operator not in VALID_OPERATORS:
            raise ValidationError(
                message=f"Invalid operator. Must be one of: {', '.join(VALID_OPERATORS)}",
                field="condition_operator", value=condition_operator
            )
        if not isinstance(condition_value, (int, float)):
            raise ValidationError(
                message="Condition value must be a number", field="condition_value", value=condition_value
            )
        if condition_value <= 0 or condition_value > 1_000_000:
            raise ValidationError(
                message="Condition value must be greater than 0 and less than or equal to 1,000,000",
                field="condition_value", value=condition_value
            )
        if webhook_url is not None:
            if not isinstance(webhook_url, str):
                raise ValidationError(
                    message="Webhook URL must be a string", field="webhook_url", value=webhook_url
                )
            if webhook_url and not webhook_url.startswith('https://'):
                raise ValidationError(
                    message="Webhook URL must use HTTPS protocol", field="webhook_url", value=webhook_url
                )
        if not isinstance(cooldown_minutes, int):
            raise ValidationError(
                message="Cooldown minutes must be an integer", field="cooldown_minutes", value=cooldown_minutes
            )
        if cooldown_minutes < 0 or cooldown_minutes > 1440:
            raise ValidationError(
                message="Cooldown minutes must be between 0 and 1440 (24 hours)",
                field="cooldown_minutes", value=cooldown_minutes
            )
        response = await self.client.request(
            method="POST", path="/v1/alerts",
            json_data={"price_alert": {
                "name": name, "commodity_code": commodity_code,
                "condition_operator": condition_operator, "condition_value": condition_value,
                "webhook_url": webhook_url, "enabled": enabled,
                "cooldown_minutes": cooldown_minutes, "metadata": metadata
            }}
        )
        if isinstance(response, dict) and "id" in response:
            alert_data = response
        elif "alert" in response:
            alert_data = response["alert"]
        elif "data" in response:
            alert_data = response["data"]
        else:
            alert_data = response
        return PriceAlert(**alert_data)

    async def update(
        self,
        alert_id: str,
        name: Optional[str] = None,
        commodity_code: Optional[str] = None,
        condition_operator: Optional[str] = None,
        condition_value: Optional[float] = None,
        webhook_url: Optional[str] = None,
        enabled: Optional[bool] = None,
        cooldown_minutes: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> PriceAlert:
        if not alert_id or not isinstance(alert_id, str):
            raise ValidationError(
                message="Alert ID must be a non-empty string", field="alert_id", value=alert_id
            )
        update_data: Dict[str, Any] = {}
        if name is not None:
            if not isinstance(name, str) or len(name) < 1 or len(name) > 100:
                raise ValidationError(
                    message="Alert name must be 1-100 characters", field="name", value=name
                )
            update_data["name"] = name
        if commodity_code is not None:
            update_data["commodity_code"] = commodity_code
        if condition_operator is not None:
            if condition_operator not in VALID_OPERATORS:
                raise ValidationError(
                    message=f"Invalid operator. Must be one of: {', '.join(VALID_OPERATORS)}",
                    field="condition_operator", value=condition_operator
                )
            update_data["condition_operator"] = condition_operator
        if condition_value is not None:
            if not isinstance(condition_value, (int, float)):
                raise ValidationError(
                    message="Condition value must be a number", field="condition_value", value=condition_value
                )
            if condition_value <= 0 or condition_value > 1_000_000:
                raise ValidationError(
                    message="Condition value must be greater than 0 and less than or equal to 1,000,000",
                    field="condition_value", value=condition_value
                )
            update_data["condition_value"] = condition_value
        if webhook_url is not None:
            if webhook_url and (not isinstance(webhook_url, str) or not webhook_url.startswith('https://')):
                raise ValidationError(
                    message="Webhook URL must be a valid HTTPS URL", field="webhook_url", value=webhook_url
                )
            update_data["webhook_url"] = webhook_url
        if enabled is not None:
            update_data["enabled"] = enabled
        if cooldown_minutes is not None:
            if not isinstance(cooldown_minutes, int) or cooldown_minutes < 0 or cooldown_minutes > 1440:
                raise ValidationError(
                    message="Cooldown minutes must be between 0 and 1440 (24 hours)",
                    field="cooldown_minutes", value=cooldown_minutes
                )
            update_data["cooldown_minutes"] = cooldown_minutes
        if metadata is not None:
            update_data["metadata"] = metadata
        response = await self.client.request(
            method="PATCH", path=f"/v1/alerts/{alert_id}",
            json_data={"price_alert": update_data}
        )
        if isinstance(response, dict) and "id" in response:
            alert_data = response
        elif "alert" in response:
            alert_data = response["alert"]
        elif "data" in response:
            alert_data = response["data"]
        else:
            alert_data = response
        return PriceAlert(**alert_data)

    async def delete(self, alert_id: str) -> None:
        if not alert_id or not isinstance(alert_id, str):
            raise ValidationError(
                message="Alert ID must be a non-empty string", field="alert_id", value=alert_id
            )
        await self.client.request(method="DELETE", path=f"/v1/alerts/{alert_id}")

    async def test(self, alert_id: str) -> Dict[str, Any]:
        if not alert_id or not isinstance(alert_id, str):
            raise ValidationError(
                message="Alert ID must be a non-empty string", field="alert_id", value=alert_id
            )
        # Read-shaped POST: a simulated trigger that does not count against
        # trigger limits and creates nothing, so it keeps its retries (#118).
        response = await self.client.request(
            method="POST", path=f"/v1/alerts/{alert_id}/test", idempotent=True
        )
        if "data" in response:
            return response["data"]
        return response

    async def triggers(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/alerts/triggers", params=params)
        if isinstance(response, list):
            return response
        elif "triggers" in response:
            return response["triggers"]
        elif "data" in response:
            return response["data"]
        return []

    async def analytics_history(self, **params) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/alerts/analytics_history", params=params
        )
        if "data" in response:
            return response["data"]
        return response


class AsyncCommoditiesResource:
    def __init__(self, client):
        self.client = client

    async def list(self) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/commodities")
        return extract_commodity_catalog(response)

    async def get(self, code: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/commodities/{code}")
        if "data" in response:
            return response["data"]
        return response

    async def search(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Search the API's current catalog without a bundled code list."""
        catalog = await self.list()
        return search_commodity_catalog(catalog, query=query, limit=limit)

    async def categories(self) -> Dict[str, List[Dict[str, Any]]]:
        response = await self.client.request(method="GET", path="/v1/commodities/categories")
        if "data" in response:
            return response["data"]
        return response


class AsyncFuturesResource:
    """Async resource for futures contract operations.

    Endpoints are keyed by instrument-generic slugs (e.g. ``"brent"``).
    Methods accept either a slug or a friendly contract code (``"BZ"``,
    ``"CL"``, ``"NG"``, ...), normalized via
    :func:`normalize_futures_slug`.

    Examples:
        >>> await client.futures.latest("brent")
        >>> await client.futures.latest("wti")
        >>> await client.futures.latest("gasoil")
        >>> await client.futures.latest("eu-carbon")
    """

    def __init__(self, client):
        self.client = client

    async def latest(self, contract: str) -> Dict[str, Any]:
        """Get the latest futures curve. Accepts a slug or contract code.

        Example:
            >>> await client.futures.latest("brent")  # or "BZ"
        """
        slug = normalize_futures_slug(contract)
        response = await self.client.request(method="GET", path=f"/v1/futures/{slug}")
        if "data" in response:
            return response["data"]
        return response

    async def historical(
        self,
        contract: str,
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None
    ) -> List[Dict[str, Any]]:
        slug = normalize_quote_slug(contract)
        params = {}
        if start_date is not None:
            params["start_date"] = format_date(start_date)
        if end_date is not None:
            params["end_date"] = format_date(end_date)
        response = await self.client.request(
            method="GET", path=f"/v1/futures/{slug}/historical", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def ohlc(self, contract: str, date: Optional[str] = None) -> Dict[str, Any]:
        slug = normalize_quote_slug(contract)
        params = {}
        if date is not None:
            params["date"] = format_date(date)
        response = await self.client.request(
            method="GET", path=f"/v1/futures/{slug}/ohlc", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def intraday(self, contract: str) -> List[Dict[str, Any]]:
        slug = normalize_quote_slug(contract)
        response = await self.client.request(method="GET", path=f"/v1/futures/{slug}/intraday")
        if "data" in response:
            return response["data"]
        return response

    async def spreads(self, contract1: str, contract2: str) -> Dict[str, Any]:
        """Deprecated: no API route (#153). Use ``calendar_spreads(contract)``."""
        removed_endpoint(
            "client.futures.spreads()",
            "client.futures.calendar_spreads(contract)",
        )

    async def calendar_spreads(self, contract: str) -> Dict[str, Any]:
        """Calendar spreads for one contract family (``/v1/futures/{slug}/spreads``)."""
        slug = normalize_quote_slug(contract)
        response = await self.client.request(method="GET", path=f"/v1/futures/{slug}/spreads")
        if "data" in response:
            return response["data"]
        return response

    async def curve(self, contract: str) -> List[Dict[str, Any]]:
        slug = normalize_futures_slug(contract)
        path = f"/v1/futures/{slug}/curve"
        if slug in SETTLEMENT_CURVE_SLUGS:
            path = f"/v1/futures/{slug}"
        response = await self.client.request(method="GET", path=path)
        if "data" in response:
            return response["data"]
        return response

    async def settlement_curve(
        self,
        contract: str,
        date: Optional[Union[str, date, datetime]] = None,
    ) -> Dict[str, Any]:
        """UK NBP gas (pence per therm) or Irish power (EUR per MWh) settlement
        curve for one trading date. See ``FuturesResource.settlement_curve``."""
        slug = normalize_settlement_slug(contract)
        params = {}
        if date is not None:
            params["date"] = format_date(date)
        response = await self.client.request(
            method="GET", path=f"/v1/futures/{slug}", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def settlement_history(
        self,
        contract: str,
        delivery: str,
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None,
    ) -> Dict[str, Any]:
        """Daily settlements for one UK NBP gas or Irish power contract.
        See ``FuturesResource.settlement_history``."""
        slug = normalize_settlement_slug(contract)
        params = {"contract": require_delivery(delivery)}
        if start_date is not None:
            params["start_date"] = format_date(start_date)
        if end_date is not None:
            params["end_date"] = format_date(end_date)
        response = await self.client.request(
            method="GET", path=f"/v1/futures/{slug}/historical", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def continuous(self, contract: str, months: int = 12) -> List[Dict[str, Any]]:
        slug = self._continuous_slug(contract)
        response = await self.client.request(
            method="GET", path=f"/v1/futures/{slug}/historical", params={"months": months}
        )
        if "data" in response:
            return response["data"]
        return response

    @staticmethod
    def _continuous_slug(contract: str) -> str:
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

class AsyncStorageResource:
    def __init__(self, client):
        self.client = client

    async def all(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/storage")
        if "data" in response:
            return response["data"]
        return response

    async def cushing(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/storage/cushing")
        if "data" in response:
            return response["data"]
        return response

    async def spr(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/storage/spr")
        if "data" in response:
            return response["data"]
        return response

    async def regional(self, region: Optional[str] = None) -> Dict[str, Any]:
        if region is not None:
            import warnings

            warnings.warn(
                "Passing `region` to storage.regional() is deprecated: "
                "GET /v1/storage/regional returns all regions and refuses `?region=`. "
                "Filtering client-side instead.",
                DeprecationWarning,
                stacklevel=2,
            )
        response = await self.client.request(method="GET", path="/v1/storage/regional")
        payload = response["data"] if isinstance(response, dict) and "data" in response else response
        if region:
            from .resources.storage import _filter_regional_storage

            return _filter_regional_storage(payload, region)
        return payload

    async def history(self, code: str, period: str = "90d") -> Dict[str, Any]:
        """Storage history (``/v1/storage/history/{code}``). See the sync docstring."""
        response = await self.client.request(
            method="GET",
            path=f"/v1/storage/history/{storage_history_code(code)}",
            params={"period": storage_history_period(period)},
        )
        if "data" in response:
            return response["data"]
        return response

class AsyncRigCountsResource:
    def __init__(self, client):
        self.client = client

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/rig-counts/latest")
        if "data" in response:
            return response["data"]
        return response

    async def current(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/rig-counts/current")
        if "data" in response:
            return response["data"]
        return response

    async def historical(
        self,
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None
    ) -> List[Dict[str, Any]]:
        params = {}
        if start_date is not None:
            params["start_date"] = format_date(start_date)
        if end_date is not None:
            params["end_date"] = format_date(end_date)
        response = await self.client.request(
            method="GET", path="/v1/rig-counts/historical", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def trends(self, period: str = "monthly") -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/rig-counts/trends", params={"period": period}
        )
        if "data" in response:
            return response["data"]
        return response

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/rig-counts/summary")
        if "data" in response:
            return response["data"]
        return response



class AsyncBunkerFuelsResource:
    def __init__(self, client):
        self.client = client

    async def all(self) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/bunker-fuels")
        if "data" in response:
            return response["data"]
        return response

    async def port(self, code: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/bunker-fuels/ports/{code}")
        if "data" in response:
            return response["data"]
        return response

    async def compare(self, ports: List[str]) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/bunker-fuels/compare", params={"ports": ",".join(ports)}
        )
        if "data" in response:
            return response["data"]
        return response

    async def spreads(self, from_port: str, to_port: str, grade: Optional[str] = None) -> Dict[str, Any]:
        """Port-to-port spread (``/v1/bunker-fuels/spreads/ports``)."""
        response = await self.client.request(
            method="GET",
            path="/v1/bunker-fuels/spreads/ports",
            params=bunker_spread_params(from_port, to_port, grade),
        )
        if "data" in response:
            return response["data"]
        return response

    async def historical(
        self,
        port: str,
        fuel_type: Optional[str] = None,
        start_date: Optional[Union[str, date, datetime]] = None,
        end_date: Optional[Union[str, date, datetime]] = None,
        interval: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Port history (``/v1/bunker-fuels/historical/{port}``). See the sync docstring."""
        prefix = bunker_grade_prefix(fuel_type)
        params: Dict[str, Any] = {}
        if start_date is not None:
            params["from"] = format_date(start_date)
        if end_date is not None:
            params["to"] = format_date(end_date)
        if interval is not None:
            params["interval"] = interval
        response = await self.client.request(
            method="GET",
            path=f"/v1/bunker-fuels/historical/{bunker_port_code(port)}",
            params=params,
        )
        data = response["data"] if "data" in response else response
        return filter_bunker_history(data, prefix)

    async def export(self, format: str = "json") -> Any:
        response = await self.client.request(
            method="GET", path="/v1/bunker-fuels/export", params={"format": format}
        )
        if format != "json":
            return response
        if "data" in response:
            return response["data"]
        return response


class AsyncAnalyticsResource:
    def __init__(self, client):
        self.client = client

    # Wire params mirror the sync AnalyticsResource: the controller reads
    # code/code1/code2/period (NOT commodity/commodity1/commodity2/days).
    async def performance(self, commodity: Optional[str] = None, days: int = 30) -> Dict[str, Any]:
        range_value = "7d" if days <= 7 else ("90d" if days >= 90 else "30d")
        params: Dict[str, Any] = {"range": range_value}
        response = await self.client.request(
            method="GET", path="/v1/analytics/performance", params=params
        )
        if isinstance(response, dict) and "data" in response:
            return response["data"]
        return response

    async def statistics(self, commodity: str, days: int = 30) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/analytics/statistics",
            params={"code": commodity, "period": days}
        )
        if isinstance(response, dict) and "data" in response:
            return response["data"]
        return response

    async def correlation(self, commodity1: str, commodity2: str, days: int = 90) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/analytics/correlation",
            params={"code1": commodity1, "code2": commodity2, "period": days}
        )
        if isinstance(response, dict) and "data" in response:
            return response["data"]
        return response

    async def trend(self, commodity: str, days: int = 30) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/analytics/trend",
            params={"code": commodity, "period": days}
        )
        if isinstance(response, dict) and "data" in response:
            return response["data"]
        return response

    async def spread(self, spread: str, days: int = 30) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/analytics/spread",
            params={"spread": spread, "period": days}
        )
        if isinstance(response, dict) and "data" in response:
            return response["data"]
        return response

    async def forecast(self, commodity: str, method: str = "ema", days: int = 90) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/analytics/forecast",
            params={"code": commodity, "method": method, "period": days}
        )
        if isinstance(response, dict) and "data" in response:
            return response["data"]
        return response


class AsyncForecastsResource:
    def __init__(self, client):
        self.client = client

    async def monthly(self, commodity: Optional[str] = None) -> Dict[str, Any]:
        params = {}
        if commodity:
            params["commodity"] = commodity
        response = await self.client.request(
            method="GET", path="/v1/forecasts/monthly", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def accuracy(self) -> Dict[str, Any]:
        """Forecast accuracy (``/v1/forecasts/monthly/accuracy``)."""
        response = await self.client.request(method="GET", path="/v1/forecasts/monthly/accuracy")
        if "data" in response:
            return cast(Dict[str, Any], response["data"])
        return cast(Dict[str, Any], response)

    async def archive(self, year: Optional[int] = None) -> List[Dict[str, Any]]:
        """Archived forecasts (``/v1/forecasts/monthly/archive``)."""
        params: Dict[str, Any] = {}
        if year:
            params["year"] = year
        response = await self.client.request(
            method="GET", path="/v1/forecasts/monthly/archive", params=params
        )
        if "data" in response:
            return cast(List[Dict[str, Any]], response["data"])
        return cast(List[Dict[str, Any]], response)

    async def get(self, period: str, commodity: Optional[str] = None) -> Dict[str, Any]:
        params = {}
        if commodity:
            params["commodity"] = commodity
        response = await self.client.request(
            method="GET", path=f"/v1/forecasts/monthly/{period}", params=params
        )
        if "data" in response:
            return response["data"]
        return response


class AsyncDataQualityResource:
    def __init__(self, client):
        self.client = client

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/data-quality/summary")
        if "data" in response:
            return response["data"]
        return response

    async def reports(self) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/data-quality/reports")
        if "data" in response:
            return response["data"]
        return response

    async def report(self, code: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/data-quality/reports/{code}")
        if "data" in response:
            return response["data"]
        return response


class AsyncDrillingIntelligenceResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/drilling-intelligence", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/drilling-intelligence/latest")
        if "data" in response:
            return response["data"]
        return response

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/drilling-intelligence/summary")
        if "data" in response:
            return response["data"]
        return response

    async def trends(self, **params: Any) -> List[Dict[str, Any]]:
        """Deprecated: no API route (#153). Use ``client.rig_counts.trends()``."""
        removed_endpoint("client.drilling.trends()", "client.rig_counts.trends()")

    async def frac_spreads(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/drilling-intelligence/frac-spreads", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def well_permits(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/drilling-intelligence/well-permits", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def duc_wells(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/drilling-intelligence/duc-wells", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def completions(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/drilling-intelligence/completions", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def wells_drilled(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/drilling-intelligence/wells-drilled", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def basin(self, name: str) -> Dict[str, Any]:
        """Deprecated: no API route (#153). Use ``client.ei.drilling_productivity.by_basin()``."""
        removed_endpoint(
            "client.drilling.basin()",
            "client.ei.drilling_productivity.by_basin()",
        )

class AsyncWellProductionResource:
    """Async resource for US well production data (beta).

    Mirror of ``oilpriceapi.resources.well_production.WellProductionResource``.
    """

    def __init__(self, client):
        self.client = client

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/well-production")
        if "data" in response:
            return response["data"]
        return response

    async def states(self, period: Optional[str] = None, **params) -> Dict[str, Any]:
        if period is not None:
            params["period"] = period
        response = await self.client.request(
            method="GET", path="/v1/well-production/states", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def state(
        self,
        code: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        **params,
    ) -> Dict[str, Any]:
        if start_date is not None:
            params["start_date"] = format_date(start_date)
        if end_date is not None:
            params["end_date"] = format_date(end_date)
        response = await self.client.request(
            method="GET", path=f"/v1/well-production/states/{code}", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def well(self, api_number: str) -> Dict[str, Any]:
        normalized = normalize_api_number(api_number)
        response = await self.client.request(
            method="GET", path=f"/v1/well-production/wells/{normalized}"
        )
        if "data" in response:
            return response["data"]
        return response

    async def top_producers(
        self,
        state_code: str = "TX",
        limit: int = 20,
        months: Optional[int] = None,
        **params,
    ) -> Dict[str, Any]:
        params["state_code"] = state_code
        params["limit"] = limit
        if months is not None:
            params["months"] = months
        response = await self.client.request(
            method="GET", path="/v1/well-production/top-producers", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def cycle_time(
        self,
        state: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        operator: Optional[str] = None,
        formation: Optional[str] = None,
        lat: Optional[float] = None,
        lng: Optional[float] = None,
        radius_miles: Optional[float] = None,
        **params,
    ) -> Dict[str, Any]:
        filters = {
            "state": state,
            "start_date": format_date(start_date) if start_date is not None else None,
            "end_date": format_date(end_date) if end_date is not None else None,
            "operator": operator,
            "formation": formation,
            "lat": lat,
            "lng": lng,
            "radius_miles": radius_miles,
        }
        params.update({k: v for k, v in filters.items() if v is not None})
        response = await self.client.request(
            method="GET", path="/v1/well-production/cycle-time", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def cycle_time_cohorts(
        self,
        state: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        lat: Optional[float] = None,
        lng: Optional[float] = None,
        radius_miles: Optional[float] = None,
        group_by: Optional[str] = None,
        **params,
    ) -> Dict[str, Any]:
        filters = {
            "state": state,
            "start_date": format_date(start_date) if start_date is not None else None,
            "end_date": format_date(end_date) if end_date is not None else None,
            "lat": lat,
            "lng": lng,
            "radius_miles": radius_miles,
            "group_by": group_by,
        }
        params.update({k: v for k, v in filters.items() if v is not None})
        response = await self.client.request(
            method="GET", path="/v1/well-production/cycle-time/cohorts", params=params
        )
        if "data" in response:
            return response["data"]
        return response


# EI sub-resources

class AsyncEIRigCountsResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/ei/rig_counts", params=params)
        return ei_data(response)

    async def get(self, id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/ei/rig_counts/{id}")
        return ei_data(response)

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/rig_counts/latest")
        return ei_data(response)

    async def by_basin(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/rig_counts/by_basin", params=params
        )
        return unwrap_ei_collection(
            response, collection="basins", subject="rig-count by-basin"
        )

    async def by_state(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/rig_counts/by_state", params=params
        )
        return unwrap_ei_collection(
            response, collection="states", subject="rig-count by-state"
        )

    async def historical(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/rig_counts/historical", params=params
        )
        return unwrap_ei_collection(
            response, collection="records", subject="rig-count historical"
        )


class AsyncEIOilInventoriesResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/ei/oil_inventories", params=params)
        return ei_data(response)

    async def get(self, id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/ei/oil_inventories/{id}")
        return ei_data(response)

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/oil_inventories/latest")
        return ei_data(response)

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/oil_inventories/summary")
        return ei_data(response)

    async def by_product(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/oil_inventories/by_product", params=params
        )
        return unwrap_ei_collection(
            response, collection="products", subject="oil-inventory by-product"
        )

    async def historical(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/oil_inventories/historical", params=params
        )
        return unwrap_ei_collection(
            response, collection="records", subject="oil-inventory historical"
        )

    async def cushing(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/oil_inventories/cushing")
        return ei_data(response)


class AsyncEIOpecProductionResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/ei/opec_productions", params=params)
        return ei_data(response)

    async def get(self, id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/ei/opec_productions/{id}")
        return ei_data(response)

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/opec_productions/latest")
        return ei_data(response)

    async def total(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/opec_productions/total")
        return ei_data(response)

    async def by_country(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/opec_productions/by_country", params=params
        )
        return unwrap_ei_collection(
            response, collection="countries", subject="OPEC by-country"
        )

    async def historical(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/opec_productions/historical", params=params
        )
        return unwrap_ei_collection(
            response, collection="records", subject="OPEC historical"
        )

    async def top_producers(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/opec_productions/top_producers", params=params
        )
        return unwrap_ei_collection(
            response, collection="producers", subject="OPEC top-producers"
        )


class AsyncEIDrillingProductivityResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/drilling_productivities", params=params
        )
        return ei_data(response)

    async def get(self, id: str) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path=f"/v1/ei/drilling_productivities/{id}"
        )
        return ei_data(response)

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/ei/drilling_productivities/latest"
        )
        return ei_data(response)

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/ei/drilling_productivities/summary"
        )
        return ei_data(response)

    async def duc_wells(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/drilling_productivities/duc_wells", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="by_basin",
            subject="drilling-productivity DUC wells",
        )

    async def by_basin(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/drilling_productivities/by_basin", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="months",
            subject="drilling-productivity by-basin",
        )

    async def historical(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/drilling_productivities/historical", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="records",
            subject="drilling-productivity historical",
        )

    async def trends(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/drilling_productivities/trends", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="trends",
            subject="drilling-productivity trends",
        )


class AsyncEIForecastsResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/ei/forecasts", params=params)
        return ei_data(response)

    async def get(self, id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/ei/forecasts/{id}")
        return ei_data(response)

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/forecasts/latest")
        return ei_data(response)

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/forecasts/summary")
        return ei_data(response)

    async def prices(self, **params) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/ei/forecasts/prices", params=params
        )
        return ei_data(response)

    async def production(self, **params) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/ei/forecasts/production", params=params
        )
        return ei_data(response)

    async def historical(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/forecasts/historical", params=params
        )
        return unwrap_ei_collection(
            response, collection="actuals", subject="forecast historical"
        )

    async def compare(self, **params) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path="/v1/ei/forecasts/compare", params=params
        )
        return ei_data(response)


class AsyncEIWellPermitsResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/ei/well-permits", params=params)
        return unwrap_ei_collection(
            response, collection="well_permits", subject="well-permit list"
        )

    async def get(self, id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/ei/well-permits/{id}")
        return unwrap_ei_object(
            response, key="well_permit", subject="well-permit record"
        )

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/well-permits/latest")
        return ei_data(response)

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/well-permits/summary")
        return ei_data(response)

    async def by_state(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/well-permits/by-state", params=params
        )
        return unwrap_ei_collection(
            response, collection="well_permits", subject="well-permit by-state"
        )

    async def by_operator(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/well-permits/by-operator", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="well_permits",
            subject="well-permit by-operator",
        )

    async def by_formation(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/well-permits/by-formation", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="well_permits",
            subject="well-permit by-formation",
        )

    async def search(
        self,
        query: Optional[str] = None,
        **params: Any,
    ) -> List[Dict[str, Any]]:
        if query is not None:
            params["query"] = query
        response = await self.client.request(
            method="GET", path="/v1/ei/well-permits/search", params=params
        )
        return unwrap_well_permit_search_response(response)


class AsyncEIFracFocusResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/ei/frac-focus", params=params)
        return unwrap_ei_collection(
            response,
            collection="frac_focus_disclosures",
            subject="frac-focus list",
        )

    async def get(self, id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/ei/frac-focus/{id}")
        return unwrap_ei_object(
            response,
            key="frac_focus_disclosure",
            subject="frac-focus record",
        )

    async def latest(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/frac-focus/latest")
        return ei_data(response)

    async def summary(self) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path="/v1/ei/frac-focus/summary")
        return ei_data(response)

    async def by_state(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/frac-focus/by-state", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="frac_focus_disclosures",
            subject="frac-focus by-state",
        )

    async def by_operator(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/frac-focus/by-operator", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="frac_focus_disclosures",
            subject="frac-focus by-operator",
        )

    async def by_chemical(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path="/v1/ei/frac-focus/by-chemical", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="frac_focus_disclosures",
            subject="frac-focus by-chemical",
        )

    async def search(self, query: str, **params) -> List[Dict[str, Any]]:
        params["query"] = query
        response = await self.client.request(
            method="GET", path="/v1/ei/frac-focus/search", params=params
        )
        return unwrap_ei_collection(
            response,
            collection="frac_focus_disclosures",
            subject="frac-focus search",
        )

    async def chemicals(self, id: str) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path=f"/v1/ei/frac-focus/{id}/chemicals"
        )
        return unwrap_ei_collection(
            response, collection="chemicals", subject="frac-focus chemicals"
        )

    async def for_well(self, api_number: str) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path=f"/v1/ei/frac-focus/for-well/{api_number}"
        )
        return unwrap_ei_collection(
            response,
            collection="frac_focus_disclosures",
            subject="frac-focus for-well",
        )


class AsyncEnergyIntelligenceResource:
    def __init__(self, client):
        self.client = client
        self.rig_counts = AsyncEIRigCountsResource(client)
        self.oil_inventories = AsyncEIOilInventoriesResource(client)
        self.opec_production = AsyncEIOpecProductionResource(client)
        self.drilling_productivity = AsyncEIDrillingProductivityResource(client)
        self.forecasts = AsyncEIForecastsResource(client)
        self.well_permits = AsyncEIWellPermitsResource(client)
        self.frac_focus = AsyncEIFracFocusResource(client)

    async def well_timeline(self, api_number: str) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path=f"/v1/ei/wells/{api_number}/timeline"
        )
        return ei_data(response)


class AsyncWebhooksResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/webhooks", params=params)
        if "data" in response:
            return response["data"]
        return response

    async def get(self, webhook_id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/webhooks/{webhook_id}")
        if "data" in response:
            return response["data"]
        return response

    async def create(
        self,
        url: str,
        events: List[str],
        description: Optional[str] = None,
        secret: Optional[str] = None,
        enabled: bool = True,
        **kwargs
    ) -> Dict[str, Any]:
        # Controller permits `status` ("active"/"inactive"/"paused"), not boolean `enabled`.
        json_data: Dict[str, Any] = {
            "url": url,
            "events": events,
            "status": "active" if enabled else "inactive",
        }
        if description:
            json_data["description"] = description
        if secret:
            json_data["secret"] = secret
        json_data.update(kwargs)
        response = await self.client.request(method="POST", path="/v1/webhooks", json_data=json_data)
        if "data" in response:
            return response["data"]
        return response

    async def update(
        self,
        webhook_id: str,
        url: Optional[str] = None,
        events: Optional[List[str]] = None,
        description: Optional[str] = None,
        secret: Optional[str] = None,
        enabled: Optional[bool] = None,
        **kwargs
    ) -> Dict[str, Any]:
        json_data: Dict[str, Any] = {}
        if url is not None:
            json_data["url"] = url
        if events is not None:
            json_data["events"] = events
        if description is not None:
            json_data["description"] = description
        if secret is not None:
            json_data["secret"] = secret
        if enabled is not None:
            # Controller permits `status`, not boolean `enabled`.
            json_data["status"] = "active" if enabled else "inactive"
        json_data.update(kwargs)
        response = await self.client.request(
            method="PATCH", path=f"/v1/webhooks/{webhook_id}", json_data=json_data
        )
        if "data" in response:
            return response["data"]
        return response

    async def delete(self, webhook_id: str) -> None:
        await self.client.request(method="DELETE", path=f"/v1/webhooks/{webhook_id}")

    async def test(self, webhook_id: str) -> Dict[str, Any]:
        # Read-shaped POST: a diagnostic against an already-configured
        # webhook. It creates nothing, so it keeps its retries (#118).
        response = await self.client.request(
            method="POST", path=f"/v1/webhooks/{webhook_id}/test", idempotent=True
        )
        if "data" in response:
            return response["data"]
        return response

    async def events(self, webhook_id: str, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path=f"/v1/webhooks/{webhook_id}/events", params=params
        )
        if "data" in response:
            return response["data"]
        return response


class AsyncDataSourcesResource:
    def __init__(self, client):
        self.client = client

    async def list(self, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(method="GET", path="/v1/data-sources", params=params)
        if "data" in response:
            return response["data"]
        return response

    async def get(self, source_id: str) -> Dict[str, Any]:
        response = await self.client.request(method="GET", path=f"/v1/data-sources/{source_id}")
        if "data" in response:
            return response["data"]
        return response

    async def create(
        self,
        name: str,
        source_type: str,
        credentials: Dict[str, Any],
        config: Optional[Dict[str, Any]] = None,
        enabled: bool = True,
        **kwargs
    ) -> Dict[str, Any]:
        # Controller requires nesting under `data_source` with `status` /
        # `scraper_config` (not boolean `enabled` / `config`).
        data_source: Dict[str, Any] = {
            "name": name, "source_type": source_type,
            "credentials": credentials,
            "status": "active" if enabled else "paused",
        }
        if config:
            data_source["scraper_config"] = config
        data_source.update(kwargs)
        response = await self.client.request(
            method="POST", path="/v1/data-sources", json_data={"data_source": data_source}
        )
        if "data" in response:
            return response["data"]
        return response

    async def update(
        self,
        source_id: str,
        name: Optional[str] = None,
        credentials: Optional[Dict[str, Any]] = None,
        config: Optional[Dict[str, Any]] = None,
        enabled: Optional[bool] = None,
        **kwargs
    ) -> Dict[str, Any]:
        data_source: Dict[str, Any] = {}
        if name is not None:
            data_source["name"] = name
        if credentials is not None:
            data_source["credentials"] = credentials
        if config is not None:
            data_source["scraper_config"] = config
        if enabled is not None:
            data_source["status"] = "active" if enabled else "paused"
        data_source.update(kwargs)
        response = await self.client.request(
            method="PATCH", path=f"/v1/data-sources/{source_id}",
            json_data={"data_source": data_source}
        )
        if "data" in response:
            return response["data"]
        return response

    async def delete(self, source_id: str) -> None:
        await self.client.request(method="DELETE", path=f"/v1/data-sources/{source_id}")

    async def test(self, source_id: str) -> Dict[str, Any]:
        response = await self.client.request(
            method="POST", path=f"/v1/data-sources/{source_id}/test"
        )
        if "data" in response:
            return response["data"]
        return response

    async def logs(self, source_id: str, **params) -> List[Dict[str, Any]]:
        response = await self.client.request(
            method="GET", path=f"/v1/data-sources/{source_id}/logs", params=params
        )
        if "data" in response:
            return response["data"]
        return response

    async def health(self, source_id: str) -> Dict[str, Any]:
        response = await self.client.request(
            method="GET", path=f"/v1/data-sources/{source_id}/health"
        )
        if "data" in response:
            return response["data"]
        return response

    async def rotate_credentials(self, source_id: str, new_credentials: Dict[str, Any]) -> Dict[str, Any]:
        response = await self.client.request(
            method="POST", path=f"/v1/data-sources/{source_id}/rotate_credentials",
            json_data={"credentials": new_credentials}
        )
        if "data" in response:
            return response["data"]
        return response


class AsyncSubscriptionsResource:
    """Async resource for agent-subscription CRUD and event polling (#3245)."""

    def __init__(self, client: Any) -> None:
        self.client = client

    async def list(self) -> List[Subscription]:
        """List all subscriptions. See ``SubscriptionsResource.list``.

        Raises ``OilPriceAPIError(code="MALFORMED_RESPONSE")`` when a success
        body has no ``data.subscriptions`` list; empty only when the API sent [].
        """
        response = await self.client.request(method="GET", path="/v1/subscriptions")
        return unwrap_subscription_list(response, subject="subscriptions.list")

    async def create(
        self,
        codes: List[str],
        interval: Union[str, int],
        name: Optional[str] = None,
        source: Optional[str] = None,
        tool: Optional[str] = None,
    ) -> Subscription:
        """Create a new subscription (watch).

        Args:
            codes: Commodity codes to watch (e.g. ["BRENT_CRUDE_USD"]).
            interval: Friendly interval ("5m", "1h", "daily") or seconds (int).
            name: Optional human-friendly name.
            source: Attribution source header (defaults to "sdk-python").
            tool: Optional attribution tool name header.
        """
        body = build_create_body(codes, interval, name=name)
        headers = build_attribution_headers(source=source, tool=tool)
        response = await self.client.request(
            method="POST",
            path="/v1/subscriptions",
            json_data=body,
            headers=headers,
        )
        return unwrap_subscription(response, subject="subscriptions.create")

    async def get(self, subscription_id: str) -> Subscription:
        """Fetch one subscription. See ``SubscriptionsResource.get``."""
        subscription_id = validate_subscription_id(subscription_id)
        response = await self.client.request(
            method="GET",
            path=f"/v1/subscriptions/{subscription_id}",
        )
        return unwrap_subscription(response, subject="subscriptions.get")

    async def update(
        self,
        subscription_id: str,
        *,
        name: Optional[str] = None,
        codes: Optional[List[str]] = None,
        interval: Optional[Union[str, int]] = None,
        deliver_webhook: Optional[bool] = None,
        status: Optional[str] = None,
    ) -> Subscription:
        """Change a subscription; only the arguments passed are sent.

        Sent once (PATCH is not replayed). See ``SubscriptionsResource.update``.
        """
        subscription_id = validate_subscription_id(subscription_id)
        body = build_update_body(
            name=name,
            codes=codes,
            interval=interval,
            deliver_webhook=deliver_webhook,
            status=status,
        )
        response = await self.client.request(
            method="PATCH",
            path=f"/v1/subscriptions/{subscription_id}",
            json_data=body,
        )
        return unwrap_subscription(response, subject="subscriptions.update")

    async def pause(self, subscription_id: str) -> Subscription:
        """Pause a subscription. See ``SubscriptionsResource.pause``."""
        subscription_id = validate_subscription_id(subscription_id)
        response = await self.client.request(
            method="POST",
            path=f"/v1/subscriptions/{subscription_id}/pause",
        )
        return unwrap_subscription(response, subject="subscriptions.pause")

    async def resume(self, subscription_id: str) -> Subscription:
        """Resume a paused subscription. See ``SubscriptionsResource.resume``."""
        subscription_id = validate_subscription_id(subscription_id)
        response = await self.client.request(
            method="POST",
            path=f"/v1/subscriptions/{subscription_id}/resume",
        )
        return unwrap_subscription(response, subject="subscriptions.resume")

    async def delete(self, subscription_id: str) -> bool:
        """Delete a subscription. Returns True on success."""
        subscription_id = validate_subscription_id(subscription_id)
        await self.client.request(
            method="DELETE",
            path=f"/v1/subscriptions/{subscription_id}",
        )
        return True

    async def events(
        self,
        since: Optional[int] = None,
        limit: Optional[int] = None,
        watch_id: Optional[str] = None,
    ) -> SubscriptionEventsPage:
        """Poll for subscription events newer than a cursor.

        See ``SubscriptionsResource.events``. ``since`` must be a non-negative
        int (``ValidationError``, nothing sent, otherwise), and a success body
        without an integer cursor raises ``MALFORMED_RESPONSE`` rather than
        returning ``cursor=None``, which would restart polling from event 1.
        """
        since = validate_since(since)
        params: Dict[str, Any] = {}
        if since is not None:
            params["since"] = since
        if limit is not None:
            params["limit"] = limit
        if watch_id is not None:
            params["watch_id"] = watch_id

        response = await self.client.request(
            method="GET",
            path="/v1/subscriptions/events",
            params=params,
        )
        return unwrap_events_page(response, since=since, subject="subscriptions.events")


class AsyncFuelSurchargeResource:
    """Async LTL and parcel carrier fuel surcharges (#101).

    Same routes, validation and parsing as ``FuelSurchargeResource``; see its
    docstrings for arguments, return types and errors.
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    async def list(self) -> List[FuelSurchargeRate]:
        """Latest LTL surcharge for every carrier that has data."""
        response = await self.client.request(method="GET", path=fs.LTL_LIST_PATH)
        return fs.parse_rate_list(response, subject="fuel-surcharge list")

    async def latest(self, carrier: str) -> FuelSurchargeRate:
        """Latest LTL surcharge for one carrier."""
        path = fs.carrier_path(carrier, "latest")
        response = await self.client.request(method="GET", path=path)
        return fs.parse_rate(response, mode="ltl", subject="fuel-surcharge latest", carrier=carrier)

    async def history(
        self,
        carrier: str,
        page: Optional[int] = None,
        per_page: Optional[int] = None,
    ) -> FuelSurchargeHistoryPage:
        """Weekly LTL surcharge history for one carrier, newest first."""
        path = fs.carrier_path(carrier, "history")
        params = fs.history_params(page, per_page)
        response = await self.client.request(method="GET", path=path, params=params or None)
        return fs.parse_history(
            response, mode="ltl", subject="fuel-surcharge history", carrier=carrier
        )

    async def parcel_list(self) -> List[ParcelFuelSurchargeCarrier]:
        """Latest parcel surcharge per service level, for every parcel carrier."""
        response = await self.client.request(method="GET", path=fs.PARCEL_LIST_PATH)
        return fs.parse_parcel_carrier_list(response, subject="parcel fuel-surcharge list")

    async def parcel_latest(self, carrier: str) -> ParcelFuelSurchargeCarrier:
        """Latest surcharge for every service level of one parcel carrier."""
        path = fs.parcel_carrier_path(carrier, "latest")
        response = await self.client.request(method="GET", path=path)
        return fs.parse_parcel_carrier(
            response, subject="parcel fuel-surcharge latest", carrier=carrier
        )

    async def parcel_latest_rate(self, carrier: str, service_level: str) -> FuelSurchargeRate:
        """Latest surcharge for one parcel carrier and service level."""
        path = fs.parcel_carrier_path(carrier, "latest")
        params = {"service_level": fs.validate_slug(service_level, "service_level")}
        response = await self.client.request(method="GET", path=path, params=params)
        return fs.parse_rate(
            response,
            mode="parcel",
            subject="parcel fuel-surcharge latest",
            carrier=carrier,
            service_level=service_level,
        )

    async def parcel_history(
        self,
        carrier: str,
        service_level: str,
        page: Optional[int] = None,
        per_page: Optional[int] = None,
    ) -> FuelSurchargeHistoryPage:
        """Weekly surcharge history for one parcel carrier and service level."""
        path = fs.parcel_carrier_path(carrier, "history")
        params = fs.parcel_history_params(service_level, page, per_page)
        response = await self.client.request(method="GET", path=path, params=params)
        return fs.parse_history(
            response,
            mode="parcel",
            subject="parcel fuel-surcharge history",
            carrier=carrier,
            service_level=service_level,
        )

    async def calculate(
        self,
        *,
        current_fuel_price: Optional[float] = None,
        state: Optional[str] = None,
        commodity: Optional[str] = None,
        base_fuel_price: float = 1.25,
        mpg: float = 6.0,
        miles: Optional[float] = None,
        linehaul_charge: Optional[float] = None,
        increment_step: float = 0.05,
        increment_percent: float = 0.5,
        surcharge_percent: Optional[float] = None,
        source_timestamp: Optional[Union[str, datetime]] = None,
        source: Optional[str] = None,
        currency: str = "USD",
        unit: str = "gallon",
        verify_receipt: bool = False,
        signature_receipt: Optional[Any] = None,
        verify_url: Optional[str] = None,
    ) -> Any:
        """Async counterpart to :meth:`FuelSurchargeResource.calculate`."""
        from .fuel_surcharge_calc import calculate_fuel_surcharge

        resolved_price = current_fuel_price
        resolved_ts = source_timestamp
        resolved_source = source
        resolved_commodity = commodity
        resolved_currency = currency
        resolved_unit = unit
        resolved_receipt = signature_receipt

        if resolved_price is None:
            if state is not None:
                diesel = await self.client.diesel.get_price(state)
                resolved_price = diesel.price
                resolved_ts = resolved_ts or diesel.updated_at
                resolved_source = resolved_source or diesel.source
                resolved_commodity = resolved_commodity or f"DIESEL_{diesel.state.upper()}"
                resolved_currency = diesel.currency or resolved_currency
                resolved_unit = diesel.unit or resolved_unit
            elif commodity is not None:
                price = await self.client.prices.get(commodity)
                resolved_price = price.value
                resolved_ts = resolved_ts or price.timestamp
                resolved_commodity = price.commodity or commodity
                resolved_currency = price.currency or resolved_currency
                resolved_unit = price.unit or resolved_unit
            else:
                raise ValidationError(
                    "Provide current_fuel_price, state, or commodity to calculate a fuel surcharge",
                    field="current_fuel_price",
                    status_code=None,
                )

            if resolved_receipt is None:
                if verify_receipt:
                    resolved_receipt = await self.client.verify_last_response()
                else:
                    resolved_receipt = getattr(self.client, "last_signature_receipt", None)

        return calculate_fuel_surcharge(
            current_fuel_price=resolved_price,
            base_fuel_price=base_fuel_price,
            mpg=mpg,
            miles=miles,
            linehaul_charge=linehaul_charge,
            increment_step=increment_step,
            increment_percent=increment_percent,
            surcharge_percent=surcharge_percent,
            source_timestamp=resolved_ts,
            source=resolved_source,
            commodity=resolved_commodity,
            currency=resolved_currency,
            unit=resolved_unit,
            signature_receipt=resolved_receipt,
            verify_url=verify_url,
        )


class AsyncSpreadsResource:
    """Async resource for ``/v1/spreads/*`` (#99).

    Mirrors :class:`oilpriceapi.resources.spreads.SpreadsResource`: the same
    request building, validation and typed parsing, shared through
    ``oilpriceapi.resources._calculated_metrics``.
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    async def crack(self, spread_type: Optional[str] = None, crude: Optional[str] = None) -> CrackSpread:
        """Latest crack spread. See ``SpreadsResource.crack``."""
        return await metrics_ops.run_async(self.client, metrics_ops.crack(spread_type, crude))

    async def crack_historical(
        self,
        spread_type: Optional[str] = None,
        crude: Optional[str] = None,
        start_date: Optional[metrics_ops.DateInput] = None,
        end_date: Optional[metrics_ops.DateInput] = None,
    ) -> CrackSpreadHistory:
        """Daily crack spread history. See ``SpreadsResource.crack_historical``."""
        return await metrics_ops.run_async(
            self.client, metrics_ops.crack_historical(spread_type, crude, start_date, end_date)
        )

    async def crack_all(self, crude: Optional[str] = None) -> CrackSpreadAll:
        """Every crack spread type for one crude benchmark."""
        return await metrics_ops.run_async(self.client, metrics_ops.crack_all(crude))

    async def gasoil_crack(self) -> GasoilCrackSpread:
        """European gasoil crack (ICE Low Sulphur Gasoil vs ICE Brent)."""
        return await metrics_ops.run_async(self.client, metrics_ops.gasoil_crack())

    async def basis(self, pair: str) -> BasisSpread:
        """Latest basis spread for a pair. See ``SpreadsResource.basis``."""
        return await metrics_ops.run_async(self.client, metrics_ops.basis(pair))

    async def basis_historical(
        self,
        pair: str,
        start_date: Optional[metrics_ops.DateInput] = None,
        end_date: Optional[metrics_ops.DateInput] = None,
    ) -> BasisSpreadHistory:
        """Daily basis spread history. See ``SpreadsResource.basis_historical``."""
        return await metrics_ops.run_async(
            self.client, metrics_ops.basis_historical(pair, start_date, end_date)
        )

    async def basis_all(self) -> List[BasisSpread]:
        """Latest value for every basis pair with data."""
        return await metrics_ops.run_async(self.client, metrics_ops.basis_all())

    async def curve_structure(self, commodity: str) -> CurveStructure:
        """Futures curve structure for a market."""
        return await metrics_ops.run_async(self.client, metrics_ops.curve_structure(commodity))

    async def curve_structure_all(self) -> List[CurveStructure]:
        """Curve structure for every market with a usable curve."""
        return await metrics_ops.run_async(self.client, metrics_ops.curve_structure_all())

    async def margin(self, index: Optional[str] = None) -> RefineryMargin:
        """Latest refinery margin (``usgc``, ``singapore`` or ``nwe``)."""
        return await metrics_ops.run_async(self.client, metrics_ops.margin(index))

    async def margin_historical(
        self,
        index: Optional[str] = None,
        start_date: Optional[metrics_ops.DateInput] = None,
        end_date: Optional[metrics_ops.DateInput] = None,
    ) -> RefineryMarginHistory:
        """Daily refinery margin history."""
        return await metrics_ops.run_async(
            self.client, metrics_ops.margin_historical(index, start_date, end_date)
        )

    async def margin_all(self) -> List[RefineryMargin]:
        """Latest margin for every index with data."""
        return await metrics_ops.run_async(self.client, metrics_ops.margin_all())

    async def physical_premium(self, commodity: Optional[str] = None) -> PhysicalPremium:
        """Latest physical vs futures premium (``BRENT`` or ``WTI``)."""
        return await metrics_ops.run_async(self.client, metrics_ops.physical_premium(commodity))

    async def physical_premium_historical(
        self,
        commodity: Optional[str] = None,
        start_date: Optional[metrics_ops.DateInput] = None,
        end_date: Optional[metrics_ops.DateInput] = None,
    ) -> PhysicalPremiumHistory:
        """Daily physical premium history."""
        return await metrics_ops.run_async(
            self.client, metrics_ops.physical_premium_historical(commodity, start_date, end_date)
        )

    async def physical_premium_all(self) -> List[PhysicalPremium]:
        """Latest premium for every commodity with data."""
        return await metrics_ops.run_async(self.client, metrics_ops.physical_premium_all())

    async def spark(
        self,
        zone: Optional[str] = None,
        heat_rate: Optional[float] = None,
        efficiency: Optional[float] = None,
        carbon_price: Optional[float] = None,
        chp_thermal_efficiency: Optional[float] = None,
        capacity_mw: Optional[float] = None,
        include_components: Optional[bool] = None,
    ) -> SparkSpread:
        """Latest spark spread and clean spark spread for a US, UK, or EU power zone."""
        return await metrics_ops.run_async(
            self.client,
            metrics_ops.spark(
                zone=zone,
                heat_rate=heat_rate,
                efficiency=efficiency,
                carbon_price=carbon_price,
                chp_thermal_efficiency=chp_thermal_efficiency,
                capacity_mw=capacity_mw,
                include_components=include_components,
            ),
        )

    async def spark_all(
        self,
        market: Optional[str] = None,
        heat_rate: Optional[float] = None,
        efficiency: Optional[float] = None,
        chp_thermal_efficiency: Optional[float] = None,
        capacity_mw: Optional[float] = None,
        include_components: Optional[bool] = None,
    ) -> SparkSpreadAll:
        """Latest spark spreads across all zones (or filtered by ``us`` / ``uk`` / ``eu``)."""
        return await metrics_ops.run_async(
            self.client,
            metrics_ops.spark_all(
                market=market,
                heat_rate=heat_rate,
                efficiency=efficiency,
                chp_thermal_efficiency=chp_thermal_efficiency,
                capacity_mw=capacity_mw,
                include_components=include_components,
            ),
        )

    async def spark_historical(
        self,
        zone: Optional[str] = None,
        heat_rate: Optional[float] = None,
        efficiency: Optional[float] = None,
        carbon_price: Optional[float] = None,
        start_date: Optional[metrics_ops.DateInput] = None,
        end_date: Optional[metrics_ops.DateInput] = None,
    ) -> SparkSpreadHistory:
        """Daily historical spark spread and clean spark spread series."""
        return await metrics_ops.run_async(
            self.client,
            metrics_ops.spark_historical(
                zone=zone,
                heat_rate=heat_rate,
                efficiency=efficiency,
                carbon_price=carbon_price,
                start_date=start_date,
                end_date=end_date,
            ),
        )


class AsyncIndicatorsResource:
    """Async resource for ``/v1/indicators/*`` (#99).

    Mirrors :class:`oilpriceapi.resources.indicators.IndicatorsResource`.
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    async def fuel_switching(self, gas: Optional[str] = None, crude: Optional[str] = None) -> FuelSwitching:
        """Gas-to-oil parity. See ``IndicatorsResource.fuel_switching``."""
        return await metrics_ops.run_async(self.client, metrics_ops.fuel_switching(gas, crude))

    async def fuel_switching_historical(
        self,
        gas: Optional[str] = None,
        crude: Optional[str] = None,
        start_date: Optional[metrics_ops.DateInput] = None,
        end_date: Optional[metrics_ops.DateInput] = None,
    ) -> FuelSwitchingHistory:
        """Daily gas-to-oil parity history."""
        return await metrics_ops.run_async(
            self.client, metrics_ops.fuel_switching_historical(gas, crude, start_date, end_date)
        )

    async def price_context(self, code: str, related_spreads: bool = False) -> PriceContext:
        """Latest price with historical context. See ``IndicatorsResource.price_context``."""
        return await metrics_ops.run_async(
            self.client, metrics_ops.price_context(code, related_spreads)
        )

    async def storage_analytics(self, location: Optional[str] = None) -> StorageAnalytics:
        """Storage analytics for ``CUSHING`` or ``SPR``."""
        return await metrics_ops.run_async(self.client, metrics_ops.storage_analytics(location))

    async def storage_analytics_all(self) -> List[StorageAnalytics]:
        """Storage analytics for every location with data."""
        return await metrics_ops.run_async(self.client, metrics_ops.storage_analytics_all())

    async def annotations(self, code: str) -> MarketAnnotations:
        """Notable-condition annotations for a commodity code."""
        return await metrics_ops.run_async(self.client, metrics_ops.annotations(code))

    async def annotations_batch(self, codes: Sequence[str]) -> MarketAnnotationsBatch:
        """Annotations for up to 20 codes. See ``IndicatorsResource.annotations_batch``."""
        return await metrics_ops.run_async(self.client, metrics_ops.annotations_batch(codes))

    async def cftc_positioning(self, commodity: Optional[str] = None) -> CftcPositioning:
        """Latest CFTC Commitments of Traders positioning."""
        return await metrics_ops.run_async(self.client, metrics_ops.cftc_positioning(commodity))

    async def cftc_positioning_historical(
        self,
        commodity: Optional[str] = None,
        start_date: Optional[metrics_ops.DateInput] = None,
        end_date: Optional[metrics_ops.DateInput] = None,
    ) -> CftcPositioningHistory:
        """Weekly CFTC speculative net positioning history."""
        return await metrics_ops.run_async(
            self.client, metrics_ops.cftc_positioning_historical(commodity, start_date, end_date)
        )

    async def cftc_positioning_all(self) -> List[CftcPositioning]:
        """Latest positioning for every market with data."""
        return await metrics_ops.run_async(self.client, metrics_ops.cftc_positioning_all())
