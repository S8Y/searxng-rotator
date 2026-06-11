"""SearXNG rotator — auto-discovers fast public instances, rotates, blacklists on 429.

No need to set SEARXNG_URL. The provider fetches the public instance list from
searx.space, filters for instances with sub-3s Google response times, and
rotates through them. Instances that return 429 are blacklisted for 1 hour.
The instance list is refreshed every 48 hours.
"""

from __future__ import annotations

import logging

from plugins.searxng_rotator.provider import SearXNGRotatorProvider

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    """Register the SearXNG rotator provider."""
    provider = SearXNGRotatorProvider()
    ctx.register_web_search_provider(provider)
    logger.info(
        "searxng-rotator registered: %d instances loaded, "
        "refresh every 48h, 429 blacklist 1h",
        provider.instance_count(),
    )
