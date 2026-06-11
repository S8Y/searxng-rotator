"""SearXNG rotator provider — auto-discovers fast public instances, rotates, blacklists on 429.

Design:
  - Fetches https://searx.space/data/instances.json on first use
  - Filters for instances whose Google (search_go) median response < 3000ms
  - Caches the filtered list locally with a 48-hour TTL
  - Rotates randomly through healthy instances on each search()
  - Blacklists an instance for 1 hour on HTTP 429
  - On complete exhaustion of healthy instances, clears all temp blacklists
"""

from __future__ import annotations

import json
import logging
import random
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent.web_search_provider import WebSearchProvider

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SEARX_SPACE_URL = "https://searx.space/data/instances.json"
"""Source of truth for public SearXNG instances."""

GOOGLE_TIME_MS_CUTOFF = 3000
"""Maximum acceptable median Google response time in ms."""

BLACKLIST_HOURS = 1
"""How long to blacklist an instance after a 429."""

REFRESH_HOURS = 48
"""How often to re-fetch the instance list."""

CACHE_FILE = "instances_cache.json"
"""Filename for the cached/filtered instance list (under plugin dir)."""

REQUEST_TIMEOUT = 15
"""Timeout in seconds for each SearXNG search request."""

FETCH_TIMEOUT = 30
"""Timeout in seconds for fetching the instance list."""

MAX_RETRIES = 3
"""Max attempts across different instances before giving up."""


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


class SearXNGRotatorProvider(WebSearchProvider):
    """Web search provider that rotates through fast public SearXNG instances."""

    def __init__(self) -> None:
        self._plugin_dir = Path(__file__).resolve().parent
        self._cache_path = self._plugin_dir / CACHE_FILE

        self._instances: List[Dict[str, Any]] = []
        self._blacklist: Dict[str, float] = {}  # url -> unix_ts when blacklist expires
        self._last_refresh: float = 0.0

        self._load_cache()

    # -- Properties ---------------------------------------------------------

    @property
    def name(self) -> str:
        return "searxng-rotator"

    @property
    def display_name(self) -> str:
        return "SearXNG Rotator"

    # -- Capabilities -------------------------------------------------------

    def is_available(self) -> bool:
        """Available if we have at least one cached instance (cheap, no network)."""
        return len(self._instances) > 0

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return False

    # -- Setup schema -------------------------------------------------------

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "name": "SearXNG Rotator",
            "badge": "free · public instances",
            "tag": (
                "Auto-discovers fast public SearXNG instances from searx.space. "
                "Rotates through them and blacklists on 429. No env vars needed."
            ),
            "env_vars": [],
        }

    # -- Core: search -------------------------------------------------------

    def search(self, query: str, limit: int = 5) -> Dict[str, Any]:
        """Execute a search against a randomly chosen healthy instance."""
        self._ensure_fresh()
        return self._try_search(query, limit, attempts_left=MAX_RETRIES)

    def _try_search(
        self,
        query: str,
        limit: int,
        attempts_left: int = MAX_RETRIES,
        skip_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Try searching, recursing into a different instance on failure.

        Parameters
        ----------
        query, limit:
            Passed through to the SearXNG JSON API.
        attempts_left:
            How many more times we may retry with a different instance.
        skip_url:
            If set, excludes this base URL from the candidate pool (used to
            avoid retrying the same failing instance).
        """
        import httpx

        # Refresh check (lightweight — mostly a no-op)
        self._ensure_fresh()

        # Build candidate pool
        candidates = self._healthy_instances()
        if skip_url:
            skip = skip_url.rstrip("/")
            candidates = [c for c in candidates if c["url"].rstrip("/") != skip]

        # No candidates left: clear blacklists and try once more, or bail
        if not candidates:
            if attempts_left > 1:
                logger.warning("All instances blacklisted; clearing and retrying")
                self._blacklist.clear()
                return self._try_search(query, limit, attempts_left=1)
            return {
                "success": False,
                "error": "No SearXNG instances available to fulfill the request",
            }

        if attempts_left <= 0:
            return {
                "success": False,
                "error": "All SearXNG instances failed (errors or rate-limited)",
            }

        # Pick a random instance from candidates
        instance = random.choice(candidates)
        base_url = instance["url"].rstrip("/")

        params: Dict[str, Any] = {
            "q": query,
            "format": "json",
            "pageno": 1,
        }

        try:
            resp = httpx.get(
                f"{base_url}/search",
                params=params,
                timeout=REQUEST_TIMEOUT,
                headers={"Accept": "application/json"},
            )

            # 429 → blacklist + retry
            if resp.status_code == 429:
                self._blacklist_candidate(base_url)
                return self._try_search(query, limit, attempts_left - 1, skip_url=skip_url)

            resp.raise_for_status()

        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                self._blacklist_candidate(base_url)
                return self._try_search(query, limit, attempts_left - 1, skip_url=skip_url)
            logger.warning("SearXNG HTTP %d from %s", exc.response.status_code, base_url)
            return self._try_search(query, limit, attempts_left - 1, skip_url=base_url)

        except httpx.RequestError as exc:
            logger.warning("SearXNG connection error to %s: %s", base_url, exc)
            return self._try_search(query, limit, attempts_left - 1, skip_url=base_url)

        # Parse JSON response
        try:
            data = resp.json()
        except Exception as exc:
            logger.warning("SearXNG JSON parse error from %s: %s", base_url, exc)
            return self._try_search(query, limit, attempts_left - 1, skip_url=base_url)

        # Normalise results
        raw_results = data.get("results", [])
        sorted_results = sorted(
            raw_results,
            key=lambda r: float(r.get("score", 0)),
            reverse=True,
        )[:limit]

        web_results = [
            {
                "title": str(r.get("title", "")),
                "url": str(r.get("url", "")),
                "description": str(r.get("content", "")),
                "position": i + 1,
            }
            for i, r in enumerate(sorted_results)
        ]

        logger.info(
            "SearXNG rotator: %s — %d results (from %d raw, limit %d)",
            base_url,
            len(web_results),
            len(raw_results),
            limit,
        )

        return {"success": True, "data": {"web": web_results}}

    # -- Instance list management -------------------------------------------

    def _ensure_fresh(self) -> None:
        """Trigger a refresh if the instance list is missing or stale (48h TTL)."""
        if not self._instances:
            self._refresh()
            return

        age = time.time() - self._last_refresh
        if age > REFRESH_HOURS * 3600:
            logger.info("Instance list is %.1f hours old; refreshing", age / 3600)
            self._refresh()

    def _refresh(self) -> None:
        """Fetch and filter the instance list from searx.space."""
        import httpx

        try:
            resp = httpx.get(SEARX_SPACE_URL, timeout=FETCH_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            logger.warning("Failed to fetch SearXNG instance list: %s", exc)
            self._fallback_to_cache()
            return

        raw_instances = data.get("instances", {})
        filtered = self._filter_instances(raw_instances)

        if not filtered:
            logger.warning("Filter returned 0 instances; keeping existing cache")
            self._fallback_to_cache()
            return

        self._instances = filtered
        self._last_refresh = time.time()
        self._save_cache()
        logger.info(
            "SearXNG rotator: loaded %d fast instances (median Google < %dms)",
            len(filtered),
            GOOGLE_TIME_MS_CUTOFF,
        )

    def _fallback_to_cache(self) -> None:
        """If a refresh fails, keep existing instances or try stale cache."""
        if self._instances:
            self._last_refresh = time.time()
            return
        self._load_cache()
        if self._instances:
            self._last_refresh = time.time()

    @staticmethod
    def _filter_instances(raw: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Filter raw instances to those with fast Google response times."""
        results = []
        for url, info in raw.items():
            if not info.get("main", True):
                continue

            timing = info.get("timing", {})
            search_go = timing.get("search_go", {})
            if not isinstance(search_go, dict):
                continue

            all_stats = search_go.get("all")
            if not all_stats or not isinstance(all_stats, dict):
                continue

            median = all_stats.get("median")
            success_pct = search_go.get("success_percentage", 0)
            if median is None or success_pct < 50:
                continue

            median_ms = float(median) * 1000
            if median_ms <= 0 or median_ms > GOOGLE_TIME_MS_CUTOFF:
                continue

            http = info.get("http", {})
            if http.get("status_code") != 200:
                continue

            results.append({
                "url": url,
                "median_ms": median_ms,
                "success_pct": success_pct,
                "version": info.get("version", ""),
            })

        results.sort(key=lambda x: x["median_ms"])
        return results

    # -- Blacklist -----------------------------------------------------------

    def _blacklist_candidate(self, url: str) -> None:
        """Blacklist *url* for BLACKLIST_HOURS."""
        expiry = time.time() + BLACKLIST_HOURS * 3600
        self._blacklist[url.rstrip("/")] = expiry
        logger.warning(
            "SearXNG instance %s blacklisted for %dh (429)", url, BLACKLIST_HOURS
        )

    def _healthy_instances(self) -> List[Dict[str, Any]]:
        """Return instances not currently blacklisted."""
        now = time.time()
        healthy = []
        for inst in self._instances:
            url = inst["url"].rstrip("/")
            expiry = self._blacklist.get(url, 0)
            if expiry > now:
                continue
            healthy.append(inst)

        # Purge expired blacklist entries
        expired = [url for url, ts in self._blacklist.items() if ts <= now]
        for url in expired:
            del self._blacklist[url]

        return healthy

    # -- Cache persistence --------------------------------------------------

    def _cache_data(self) -> Dict[str, Any]:
        return {
            "instances": self._instances,
            "last_refresh": self._last_refresh,
            "blacklist": {k: v for k, v in self._blacklist.items()},
        }

    def _save_cache(self) -> None:
        try:
            self._cache_path.write_text(json.dumps(self._cache_data(), indent=2))
        except OSError as exc:
            logger.warning("Failed to write instance cache: %s", exc)

    def _load_cache(self) -> None:
        try:
            if not self._cache_path.exists():
                return
            data = json.loads(self._cache_path.read_text())
            self._instances = data.get("instances", [])
            self._last_refresh = data.get("last_refresh", 0.0)
            raw_blacklist = data.get("blacklist", {})
            now = time.time()
            self._blacklist = {
                k: v for k, v in raw_blacklist.items() if v > now
            }
            logger.info(
                "Loaded %d cached instances (%.1f hours old)",
                len(self._instances),
                (time.time() - self._last_refresh) / 3600 if self._last_refresh else 0,
            )
        except Exception as exc:
            logger.warning("Failed to load instance cache: %s", exc)
            self._instances = []
            self._last_refresh = 0.0
            self._blacklist = {}

    def instance_count(self) -> int:
        return len(self._instances)
