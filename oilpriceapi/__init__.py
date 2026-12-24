"""
OilPriceAPI Python SDK

The official Python SDK for source-timestamped OilPriceAPI energy data.
"""

from typing import Optional

from oilpriceapi.version import __version__  # noqa: F401

__author__ = "OilPriceAPI"
__email__ = "support@oilpriceapi.com"

from oilpriceapi.async_client import AsyncOilPriceAPI
from oilpriceapi.client import OilPriceAPI
from oilpriceapi.exceptions import (
    AuthenticationError,
    BadRequestError,
    BillingWarning,
    ConfigurationError,
    DataNotFoundError,
    FuturesContractError,
    NetworkError,
    OilPriceAPIError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    SubscriptionIntervalError,
    TimeoutError,
    ValidationError,
)
from oilpriceapi.fuel_surcharge_calc import (
    FuelSurchargeAuditReceipt,
    calculate_fuel_surcharge,
)
from oilpriceapi.models import (
    DataConnectorPrice,
    DieselPrice,
    DieselStation,
    DieselStationsResponse,
    FuelSurchargeDieselBand,
    FuelSurchargeHistoryMeta,
    FuelSurchargeHistoryPage,
    FuelSurchargeRate,
    MarketBrief,
    MarketBriefCommodity,
    MarketBriefForecast,
    ParcelFuelSurchargeCarrier,
    PriceAlert,
    Subscription,
    SubscriptionEvent,
    SubscriptionEventDelta,
    SubscriptionEventSnapshot,
    WebhookTestResponse,
)
from oilpriceapi.resources.subscriptions import SubscriptionEventsPage
from oilpriceapi.streaming import (
    PriceStream,
    PriceUpdate,
    RigCountUpdate,
    StreamAuthError,
    StreamingNotInstalledError,
    StreamUpdate,
)
from oilpriceapi.verification import (
    JWKSCache,
    SignatureReceipt,
    parse_signature_receipt,
    verify_ed25519_signature,
    verify_response,
)

__all__ = [
    "OilPriceAPI",
    "AsyncOilPriceAPI",
    "BillingWarning",
    "OilPriceAPIError",
    "BadRequestError",
    "AuthenticationError",
    "PaymentRequiredError",
    "PermissionDeniedError",
    "RateLimitError",
    "DataNotFoundError",
    "ServerError",
    "FuturesContractError",
    "SubscriptionIntervalError",
    "ValidationError",
    "NetworkError",
    "TimeoutError",
    "ConfigurationError",
    "SignatureReceipt",
    "JWKSCache",
    "parse_signature_receipt",
    "verify_ed25519_signature",
    "verify_response",
    "FuelSurchargeAuditReceipt",
    "calculate_fuel_surcharge",
    "DieselPrice",
    "DieselStation",
    "DieselStationsResponse",
    "PriceAlert",
    "WebhookTestResponse",
    "DataConnectorPrice",
    "MarketBrief",
    "MarketBriefCommodity",
    "MarketBriefForecast",
    "FuelSurchargeRate",
    "FuelSurchargeDieselBand",
    "FuelSurchargeHistoryMeta",
    "FuelSurchargeHistoryPage",
    "ParcelFuelSurchargeCarrier",
    "Subscription",
    "SubscriptionEvent",
    "SubscriptionEventDelta",
    "SubscriptionEventSnapshot",
    "SubscriptionEventsPage",
    "PriceStream",
    "StreamUpdate",
    "PriceUpdate",
    "RigCountUpdate",
    "StreamAuthError",
    "StreamingNotInstalledError",
]

from oilpriceapi.resources.webhooks import WebhooksResource

# Standalone webhook signature verification
verify_webhook_signature = WebhooksResource.verify_signature


# Convenience function for quick access
def get_current_price(commodity: str, api_key: Optional[str] = None) -> float:
    """
    Quick helper to get current price without client initialization.

    Args:
        commodity: Commodity code (e.g., "BRENT_CRUDE_USD")
        api_key: Optional API key (uses environment variable if not provided)

    Returns:
        Current price as float

    Example:
        >>> import oilpriceapi as opa
        >>> price = opa.get_current_price("BRENT_CRUDE_USD")
        >>> print(f"Oil: ${price}")
    """
    with OilPriceAPI(api_key=api_key) as client:
        price = client.prices.get(commodity)
        return price.value
