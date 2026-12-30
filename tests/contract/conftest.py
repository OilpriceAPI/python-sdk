"""
Shared configuration for contract tests.
"""

import os
import time
import pytest
from pathlib import Path
try:
    from dotenv import dotenv_values
except ImportError:
    # python-dotenv is optional (not in the [dev] extra). In CI the API key
    # comes from the environment, so don't make the contract suite
    # uncollectable when dotenv isn't installed.
    def dotenv_values(_path):  # type: ignore[misc]
        return {}
from oilpriceapi import OilPriceAPI
from oilpriceapi.exceptions import RateLimitError

# Load .env file from project root
project_root = Path(__file__).parent.parent.parent
env_path = project_root / '.env'

# Read .env file
env_vars = dotenv_values(env_path)

# Get API credentials
# Prefer .env for local dev, fall back to the environment for CI
# (live-tests.yml sets OILPRICEAPI_TEST_KEY; weekly-health.yml sets OILPRICEAPI_KEY).
API_KEY = (
    env_vars.get('OILPRICEAPI_KEY')
    or os.environ.get('OILPRICEAPI_KEY')
    or env_vars.get('OILPRICEAPI_TEST_KEY')
    or os.environ.get('OILPRICEAPI_TEST_KEY')
)
BASE_URL = env_vars.get('OILPRICEAPI_BASE_URL') or os.environ.get('OILPRICEAPI_BASE_URL', 'https://api.oilpriceapi.com')

MIN_CALL_SPACING_SECONDS = 1.1
_last_live_call_at = 0.0


def _throttle_live_calls():
    """Enforce >=1.1s spacing between live API calls (1 req/sec shared key)."""
    global _last_live_call_at
    now = time.monotonic()
    elapsed = now - _last_live_call_at
    if elapsed < MIN_CALL_SPACING_SECONDS:
        time.sleep(MIN_CALL_SPACING_SECONDS - elapsed)
    _last_live_call_at = time.monotonic()


@pytest.fixture(scope="session")
def api_key():
    """Provide API key for tests."""
    if not API_KEY:
        pytest.skip("OILPRICEAPI_KEY not found in .env file or environment")
    return API_KEY


@pytest.fixture(scope="session")
def base_url():
    """Provide base URL for tests."""
    return BASE_URL


@pytest.fixture
def live_client(api_key, base_url):
    """Create a client for live API testing."""
    client = OilPriceAPI(api_key=api_key, base_url=base_url)
    yield client
    client.close()


@pytest.fixture
def live_call():
    """Run a live API call with rate-limit resilience."""
    def _call(func, *args, **kwargs):
        _throttle_live_calls()
        try:
            return func(*args, **kwargs)
        except RateLimitError:
            pytest.skip(
                "rate-limited (shared CI key) - skipping live assertion"
            )

    return _call
