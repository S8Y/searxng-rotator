# SearXNG Rotator — Hermes Plugin

Auto-discovers fast public SearXNG instances from [searx.space](https://searx.space/), rotates through them for each search, and blacklists any instance that returns HTTP 429 for 1 hour. Instance list refreshes every 48 hours.

**No API keys needed.** No self-hosted SearXNG instance required.
 
<img width="1902" height="951" alt="{35F49CDE-0604-4A99-836E-423E3DB9D365}" src="https://github.com/user-attachments/assets/af0853df-e361-4166-98e6-640e90751887" />

 
## How it works

1. On first load, fetches `https://searx.space/data/instances.json`
2. Filters for instances whose **Google** response time (search_go median) is **< 3 seconds** and HTTP status is 200
3. Caches the filtered list to `instances_cache.json` in the plugin directory
4. On each `search()` call, picks a random healthy instance
5. If an instance returns 429, it's blacklisted for 1 hour; the search retries on another instance
6. If all instances are blacklisted, the blacklist is cleared and a fresh attempt is made
7. Every 48 hours, the instance list is re-fetched and re-filtered

## Installation

```bash
# The plugin lives at ~/.hermes/plugins/searxng-rotator/
# If Hermes is installed, this path already exists. If not:
mkdir -p ~/.hermes/plugins/searxng-rotator
```

Copy the plugin files into place:

```bash
cp -r searxng-rotator/* ~/.hermes/plugins/searxng-rotator/
```

## Configuration

Add to `~/.hermes/config.yaml`:

```yaml
web:
  search_backend: "searxng-rotator"
  extract_backend: "firecrawl"   # or tavily, exa — SearXNG is search-only
```

To enable the plugin explicitly (if auto-discovery doesn't pick it up):

```yaml
plugins:
  enabled:
    - searxng-rotator
```

## Verification

Run Hermes and check the banner — look for `searxng-rotator` in the web providers list:

```
hermes
```

Or check with:

```
hermes tools
```

Try a search to verify:

```
web_search "test searxng rotator"
```

## Pre-seeded cache

The plugin ships with a pre-seeded `instances_cache.json` containing instances fetched on 2026-06-11. Without this, the first search would need to fetch from searx.space first.

## Current instances (pre-seeded)

| Instance | Google response | Success rate |
|---|---|---|
| searxng.website | 366ms | 100% |
| search.ctq.ro | 385ms | 100% |
| priv.au | 387ms | 100% |
| searxng.wuemeli.com | 459ms | 100% |
| searx.rhscz.eu | 522ms | 100% |
| search.inetol.net | 527ms | 100% |
| search.internetsucks.net | 545ms | 100% |
| search.ononoki.org | 574ms | 100% |
| search.undertale.uk | 590ms | 100% |
| kantan.cat | 664ms | 100% |
| searxng.gr | 734ms | 100% |
| searx.sev.monster | 760ms | 100% |
| searxng.shreven.org | 932ms | 100% |

All have Google engine enabled and serve the JSON API.

## Files

```
~/.hermes/plugins/searxng-rotator/
├── plugin.yaml             # Manifest
├── __init__.py             # Registration (register_web_search_provider)
├── provider.py             # Rotator provider implementation
└── instances_cache.json    # Pre-seeded instance cache
```
