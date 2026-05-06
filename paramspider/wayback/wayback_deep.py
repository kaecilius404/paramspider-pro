"""
Wayback Machine Deep Dive — Extracts historical endpoints and parameters from web archives.

Queries the CDX API for ALL historical URLs (not just JS files), then:
- Extracts API paths from archived URLs
- Extracts parameter names from archived URL query strings
- Counts frequency to surface important params
- Identifies oldest/forgotten endpoints that might still be live
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from urllib.parse import urlparse, parse_qs

import aiohttp


class WaybackDeep:
    def __init__(
        self,
        target: str,
        session: aiohttp.ClientSession,
        delay: float = 0.1,
        verbose: bool = False,
        deep: bool = False,
    ) -> None:
        self.target = target
        self.session = session
        self.delay = delay
        self.verbose = verbose
        self.deep = deep

    async def dive(self) -> tuple[list[dict], list[dict]]:
        """
        Returns (endpoints, parameters) extracted from Wayback archive.
        Both are lists of dicts with frequency and metadata.
        """
        raw_urls = await self._fetch_all_wayback_urls()
        endpoints = self._extract_endpoints(raw_urls)
        parameters = self._extract_parameters(raw_urls)
        return endpoints, parameters

    async def _fetch_all_wayback_urls(self) -> list[dict]:
        """Fetch all archived URLs from Wayback CDX API."""
        limit = 100000 if self.deep else 20000

        # Query 1: All URLs for the domain
        cdx_url = (
            f"https://web.archive.org/cdx/search/cdx"
            f"?url=*.{self.target}/*"
            f"&output=json"
            f"&fl=original,timestamp,statuscode"
            f"&collapse=digest"
            f"&limit={limit}"
        )

        raw: list[dict] = []
        try:
            async with self.session.get(cdx_url, timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status != 200:
                    return raw
                data = await resp.json(content_type=None)
                if not data or len(data) < 2:
                    return raw
                # Skip header row
                for row in data[1:]:
                    if len(row) >= 3:
                        raw.append({
                            "url": row[0],
                            "timestamp": row[1],
                            "status": row[2],
                        })
        except Exception:
            pass

        return raw

    def _extract_endpoints(self, raw_urls: list[dict]) -> list[dict]:
        """Extract unique API endpoint paths from historical URLs."""
        freq: dict[str, dict] = {}

        for entry in raw_urls:
            url = entry.get("url", "")
            status = entry.get("status", "")
            ts = entry.get("timestamp", "")

            try:
                parsed = urlparse(url)
            except Exception:
                continue

            path = parsed.path
            if not path or path == "/":
                continue

            # Skip static assets
            if _is_static_asset(path):
                continue

            # Normalize: replace numeric IDs with {id}
            normalized = _normalize_path(path)

            if normalized in freq:
                freq[normalized]["frequency"] += 1
                # Track oldest timestamp
                if ts < freq[normalized].get("oldest_seen", "99999999999999"):
                    freq[normalized]["oldest_seen"] = ts
                # Track status codes seen
                if status not in freq[normalized]["status_codes"]:
                    freq[normalized]["status_codes"].append(status)
            else:
                freq[normalized] = {
                    "url": normalized,
                    "method": "UNKNOWN",
                    "found_in": ["wayback"],
                    "found_via": "wayback_url",
                    "confidence": _path_confidence(normalized),
                    "frequency": 1,
                    "oldest_seen": ts,
                    "status_codes": [status] if status else [],
                    "is_internal": _is_internal_path(normalized),
                    "source": "wayback",
                }

        # Filter to interesting paths (API-like)
        interesting = [
            ep for ep in freq.values()
            if _is_interesting_path(ep["url"])
        ]

        return sorted(interesting, key=lambda x: x["frequency"], reverse=True)

    def _extract_parameters(self, raw_urls: list[dict]) -> list[dict]:
        """Extract query parameter names from historical URLs."""
        freq: dict[str, dict] = defaultdict(lambda: {
            "count": 0,
            "oldest_seen": "99999999999999",
            "seen_on_paths": set(),
        })

        for entry in raw_urls:
            url = entry.get("url", "")
            ts = entry.get("timestamp", "")

            try:
                parsed = urlparse(url)
            except Exception:
                continue

            if not parsed.query:
                continue

            try:
                query_params = parse_qs(parsed.query, keep_blank_values=True)
            except Exception:
                continue

            for param_name in query_params:
                if not _is_valid_param_name(param_name):
                    continue

                freq[param_name]["count"] += 1
                if ts < freq[param_name]["oldest_seen"]:
                    freq[param_name]["oldest_seen"] = ts
                freq[param_name]["seen_on_paths"].add(parsed.path[:100])

        results = []
        for name, data in sorted(freq.items(), key=lambda x: x[1]["count"], reverse=True):
            oldest = data["oldest_seen"]
            year = oldest[:4] if len(oldest) >= 4 else "unknown"
            results.append({
                "name": name,
                "category": _categorize_param(name),
                "frequency": data["count"],
                "sources": ["wayback"],
                "first_seen_year": year,
                "first_seen_in_wayback": oldest,
                "seen_on_paths": sorted(data["seen_on_paths"])[:5],
            })

        return results


# ── Helpers ────────────────────────────────────────────────────────────────────

_STATIC_EXTENSIONS = {
    ".js", ".mjs", ".css", ".scss", ".sass", ".less",
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".avif",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".map", ".json", ".xml", ".txt", ".md", ".csv",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".mp4", ".mp3", ".ogg", ".webm", ".avi",
    ".zip", ".tar", ".gz", ".bz2",
}

_API_KEYWORDS = re.compile(
    r'(?:api|v\d+|graphql|rest|internal|admin|private|auth|oauth|'
    r'login|logout|user|account|billing|payment|order|product|customer|'
    r'dashboard|config|setting|profile|upload|download|export|import|'
    r'sync|migrate|backup|restore|search|webhook|debug|metrics|health|'
    r'status|ping|ready|check|live)',
    re.IGNORECASE,
)


def _is_static_asset(path: str) -> bool:
    ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path.split("/")[-1] else ""
    return ext in _STATIC_EXTENSIONS


def _normalize_path(path: str) -> str:
    """Replace numeric IDs and UUIDs with placeholders."""
    # Replace UUIDs
    path = re.sub(r'/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', '/{uuid}', path, flags=re.I)
    # Replace numeric IDs
    path = re.sub(r'/\d{1,12}(?=/|$)', '/{id}', path)
    # Remove trailing slash
    return path.rstrip("/") or "/"


def _is_interesting_path(path: str) -> bool:
    """Filter to paths that look like API endpoints."""
    return bool(_API_KEYWORDS.search(path))


def _is_internal_path(path: str) -> bool:
    internal = ["internal", "_internal", "__internal", "private", "_private",
                 "debug", "_debug", "admin", "_admin", "_dev", "__dev"]
    path_lower = path.lower()
    return any(kw in path_lower for kw in internal)


def _path_confidence(path: str) -> str:
    if any(kw in path.lower() for kw in ["api/", "/v1/", "/v2/", "/graphql", "/rest/"]):
        return "high"
    if any(kw in path.lower() for kw in ["auth", "login", "user", "account", "admin"]):
        return "medium"
    return "low"


def _is_valid_param_name(name: str) -> bool:
    if not name or len(name) < 2 or len(name) > 60:
        return False
    if not re.match(r'^[a-zA-Z_$]', name):
        return False
    return True


def _categorize_param(name: str) -> str:
    name_lower = name.lower()
    if any(kw in name_lower for kw in ["token", "key", "secret", "auth", "password", "pass", "csrf", "jwt"]):
        return "auth"
    if any(kw in name_lower for kw in ["_id", "id", "uuid", "guid"]):
        return "id"
    if any(kw in name_lower for kw in ["debug", "test", "dev", "admin", "force", "bypass", "internal", "preview"]):
        return "flag"
    if any(kw in name_lower for kw in ["page", "limit", "offset", "cursor", "sort", "order"]):
        return "pagination"
    if any(kw in name_lower for kw in ["search", "query", "filter", "keyword", "term", "q"]):
        return "search"
    return "general"
