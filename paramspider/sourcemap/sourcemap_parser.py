"""
Source Map Parser — Extracts original file paths and variable names from .map files.

Source maps reveal the pre-minification structure of a JavaScript bundle.
The `sources` array contains original file paths, often revealing:
  - API service file names (e.g., src/api/internal/debug.ts)
  - Controller names (e.g., src/controllers/adminController.js)
  - Endpoint groupings by feature

The `names` array contains original variable/function names before minification.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from urllib.parse import urljoin, urlparse

import aiohttp


_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

# Patterns in original source file paths that suggest API routes
_API_PATH_PATTERN = re.compile(
    r'(?:api|service|endpoint|controller|route|handler|view|resource)'
    r'[^/]*\.(?:js|ts|jsx|tsx|coffee|mjs)$',
    re.IGNORECASE,
)

# Keywords in file names that make them high-value
_HIGH_VALUE_KEYWORDS = [
    "admin", "internal", "debug", "private", "secret", "auth", "login",
    "token", "payment", "billing", "user", "account", "config", "setting",
    "migrate", "backup", "export", "import", "sync", "webhook",
]

# Variable/function name patterns that suggest API parameters
_API_NAME_PATTERN = re.compile(
    r'(?:Url|URL|Uri|URI|Endpoint|Route|Path|Api|API|Key|Token|Secret|Auth|'
    r'Id|ID|Request|Response|Param|Query|Body|Header)',
)


class SourceMapParser:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        target: str,
        delay: float = 0.1,
        verbose: bool = False,
    ) -> None:
        self.session = session
        self.target = target
        self.delay = delay
        self.verbose = verbose

    async def parse_all(self, downloaded: list[dict]) -> list[dict]:
        """Check each downloaded JS file for a source map and parse it."""
        tasks = [self._process_js(entry) for entry in downloaded if not entry.get("failed")]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        return [r for r in results if isinstance(r, dict) and r]

    async def _process_js(self, entry: dict) -> dict | None:
        """Find and parse the source map for a single JS file."""
        content: str = entry.get("content", "") or ""
        js_url: str = entry.get("url", "")

        # Look for sourceMappingURL comment at end of file
        map_url = self._find_map_url(content, js_url)
        if not map_url:
            return None

        await asyncio.sleep(self.delay)

        # Download the source map
        map_data = await self._download_map(map_url)
        if not map_data:
            return None

        return self._parse_map(map_data, js_url, map_url)

    def _find_map_url(self, content: str, js_url: str) -> str | None:
        """Extract the sourceMappingURL from JS file content."""
        # Standard comment: //# sourceMappingURL=...
        match = re.search(r'//[#@]\s*sourceMappingURL=([^\s\n]+)', content)
        if match:
            map_ref = match.group(1).strip()
            if map_ref.startswith("data:"):
                return None  # Inline source maps (base64) — skip for now
            return urljoin(js_url, map_ref)

        # Also check if there's a .map file at the same URL with .map appended
        if js_url.endswith(".js"):
            return js_url + ".map"

        return None

    async def _download_map(self, map_url: str) -> dict | None:
        """Download and parse a source map JSON file."""
        try:
            headers = {"User-Agent": random.choice(_USER_AGENTS)}
            async with self.session.get(
                map_url,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status != 200:
                    return None
                text = await resp.text(errors="replace")
                return json.loads(text)
        except (json.JSONDecodeError, aiohttp.ClientError, asyncio.TimeoutError):
            return None
        except Exception:
            return None

    def _parse_map(self, map_data: dict, js_url: str, map_url: str) -> dict | None:
        """Extract valuable information from a source map JSON object."""
        if not isinstance(map_data, dict):
            return None

        sources: list[str] = map_data.get("sources", []) or []
        names: list[str] = map_data.get("names", []) or []
        source_root: str = map_data.get("sourceRoot", "") or ""

        if not sources:
            return None

        # Normalize source paths
        normalized_sources = []
        for src in sources:
            if not src:
                continue
            if source_root:
                src = urljoin(source_root, src)
            # Remove webpack:// prefix
            src = re.sub(r'^webpack:/+', '', src)
            src = re.sub(r'^webpack:///\./', '', src)
            normalized_sources.append(src)

        # Analyze sources for implied API structure
        implied_endpoints: list[str] = []
        high_value_files: list[str] = []
        api_related_files: list[str] = []

        for src in normalized_sources:
            if not src or src.startswith("external"):
                continue

            # High-value file detection
            src_lower = src.lower()
            if any(kw in src_lower for kw in _HIGH_VALUE_KEYWORDS):
                high_value_files.append(src)

            # API-related files
            if _API_PATH_PATTERN.search(src):
                api_related_files.append(src)

            # Extract implied API paths from file structure
            ep = _infer_endpoint_from_path(src)
            if ep:
                implied_endpoints.extend(ep)

        # Extract API-relevant variable names
        api_names = [n for n in names if n and _API_NAME_PATTERN.search(n) and len(n) > 3]

        # Extract implied parameters from name hints
        implied_params = _extract_param_hints(names)

        js_filename = js_url.split("/")[-1].split("?")[0] or "unknown.js"

        return {
            "js_file": js_filename,
            "js_url": js_url,
            "map_url": map_url,
            "source_count": len(sources),
            "original_files": normalized_sources[:200],  # Cap to avoid huge output
            "high_value_files": high_value_files,
            "api_related_files": api_related_files,
            "implied_endpoints": list(set(implied_endpoints))[:50],
            "api_names": api_names[:100],
            "implied_params": implied_params[:100],
            "reveals": _describe_findings(high_value_files, api_related_files, implied_endpoints),
        }


def _infer_endpoint_from_path(src_path: str) -> list[str]:
    """Infer API endpoint paths from a source file path."""
    endpoints = []

    # e.g., src/api/users/userController.js → /api/users
    # e.g., src/services/api/v2/endpoints.js → /api/v2
    api_match = re.search(
        r'(?:src|app|lib)/(?:.*?/)?'
        r'((?:api|services?|endpoints?)(?:/[a-zA-Z0-9_-]+){0,5})',
        src_path,
        re.IGNORECASE,
    )
    if api_match:
        path_segment = api_match.group(1)
        # Convert to URL path
        ep = "/" + path_segment.replace("\\", "/").lower()
        # Remove generic suffixes
        ep = re.sub(r'/(controller|service|handler|route|endpoint|view|model)s?$', '', ep)
        if len(ep) > 3:
            endpoints.append(ep)

    # e.g., src/api/v2/users.ts → /api/v2/users
    version_match = re.search(r'/(v\d+)/([a-zA-Z0-9_/-]+?)(?:\.(?:js|ts|jsx|tsx))?$', src_path)
    if version_match:
        ep = f"/api/{version_match.group(1)}/{version_match.group(2).rstrip('/').lower()}"
        ep = re.sub(r'/(controller|service|handler|route|endpoint|view|model)s?$', '', ep)
        endpoints.append(ep)

    return endpoints


def _extract_param_hints(names: list[str]) -> list[str]:
    """Extract parameter name hints from the source map names array."""
    params = []
    # Look for names that look like request/response field names
    param_pattern = re.compile(
        r'^(?:[a-z][a-zA-Z0-9]*)?(?:Id|Token|Key|Secret|Auth|Url|URL|'
        r'Query|Param|Filter|Sort|Page|Limit|Offset|Cursor|Search|'
        r'Status|Type|Mode|Format|Include|Expand|Fields|Select)$'
    )
    snake_pattern = re.compile(
        r'^[a-z][a-z0-9]*(?:_[a-z][a-z0-9]*)+$'  # snake_case names
    )
    for name in names:
        if not name or len(name) < 3 or len(name) > 50:
            continue
        if param_pattern.match(name) or snake_pattern.match(name):
            params.append(name)
    return list(set(params))


def _describe_findings(
    high_value: list[str],
    api_related: list[str],
    endpoints: list[str],
) -> str:
    parts = []
    if high_value:
        parts.append(f"{len(high_value)} sensitive file(s) ({', '.join(high_value[:3])})")
    if api_related:
        parts.append(f"{len(api_related)} API service file(s)")
    if endpoints:
        parts.append(f"{len(endpoints)} implied endpoint path(s)")
    return "; ".join(parts) if parts else "Source structure revealed"
