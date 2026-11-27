"""One place to build Flagsmith SDK clients with sensible timeouts and retries.

The SDK's default retry policy doesn't retry POST requests, and identity evaluations
that carry traits are POSTs. A slow Flagsmith response would then surface as an error,
or as the agent falling back to suggest-only mode. Here every method is retried, with a
short timeout and backoff.
"""

from __future__ import annotations

from typing import Any


def make_flagsmith(environment_key: str, api_url: str, **kwargs: Any) -> Any:
    from flagsmith import Flagsmith  # lazy: the SDK is optional at import time
    from urllib3 import Retry

    retries = Retry(
        total=3,
        connect=3,
        read=3,
        backoff_factor=0.3,
        status_forcelist=(429, 502, 503, 504),
        allowed_methods=None,  # retry POST too: identity + traits evaluations are POSTs
    )
    return Flagsmith(
        environment_key=environment_key,
        api_url=f"{api_url.rstrip('/')}/api/v1/",
        request_timeout_seconds=kwargs.pop("request_timeout_seconds", 5),
        retries=retries,
        **kwargs,
    )
