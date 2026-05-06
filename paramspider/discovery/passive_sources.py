"""
Passive Sources — Queries public archives for historical JS file URLs.

Sources:
- Wayback Machine CDX API
- CommonCrawl index
- AlienVault OTX
- URLScan.io

All sources are free and require no API keys.
No traffic is sent to the target domain from this module.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from urllib.parse import quote

import aiohttp


class PassiveSources:
    def __init__(
        self,
        target: str,
        session: aiohttp.ClientSession,
        delay: float = 0.1,
        verbose: bool = False,
    ) -> None:
        self.target = target
        self.session = session
        self.delay = delay
        self.verbose = verbose
        self.seen: set[str] = set()
        self.results: list[dict] = []

    async def fetch_all(self) -> list[dict]:
        """Fetch JS URLs from all passive sources concurrently."""
        await asyncio.gather(
            self._fetch_wayback(),
            self._fetch_commoncrawl(),
            self._fetch_alienvault(),
            self._fetch_urlscan(),
            return_exceptions=True,
        )
        return self.results

    def _add(self, url: str, source: str, timestamp: str = "") -> None:
        base = url.split("?")[0].split("#")[0]
        if base not in self.seen:
            self.seen.add(base)
            self.results.append({
                "url": url,
                "source": source,
                "wayback_timestamp": timestamp,
            })

    # ── Wayback Machine CDX API ────────────────────────────────────────────────

    async def _fetch_wayback(self) -> None:
        """Query Wayback CDX API for JS files on the target domain."""
        # Wildcard search across all subdomains
        cdx_url = (
            f"https://web.archive.org/cdx/search/cdx"
            f"?url=*.{self.target}/*.js"
            f"&output=json"
            f"&fl=original,timestamp"
            f"&filter=statuscode:200"
            f"&collapse=original"
            f"&limit=5000"
        )
        try:
            async with self.session.get(cdx_url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    return
                data = await resp.json(content_type=None)
                if not data:
                    return
                # First row is header: ["original", "timestamp"]
                for row in data[1:]:
                    if len(row) >= 2:
                        original_url, timestamp = row[0], row[1]
                        if _is_js_url(original_url):
                            self._add(original_url, "wayback", timestamp)
        except Exception:
            pass

    # ── CommonCrawl ────────────────────────────────────────────────────────────

    async def _fetch_commoncrawl(self) -> None:
        """Query the latest CommonCrawl index for JS files on the target."""
        # Get the latest index
        index_list_url = "https://index.commoncrawl.org/collinfo.json"
        try:
            async with self.session.get(index_list_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status != 200:
                    return
                indexes = await resp.json(content_type=None)
                if not indexes:
                    return
                # Use the most recent index
                latest = indexes[0].get("cdx-api", "")
                if not latest:
                    return
        except Exception:
            return

        cc_url = (
            f"{latest}"
            f"?url=*.{self.target}/*.js"
            f"&output=json"
            f"&filter=status:200"
            f"&fl=url,timestamp"
            f"&limit=2000"
        )
        try:
            async with self.session.get(cc_url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    return
                text = await resp.text()
                for line in text.strip().splitlines():
                    try:
                        row = json.loads(line)
                        url = row.get("url", "")
                        ts = row.get("timestamp", "")
                        if url and _is_js_url(url):
                            self._add(url, "commoncrawl", ts)
                    except json.JSONDecodeError:
                        continue
        except Exception:
            pass

    # ── AlienVault OTX ────────────────────────────────────────────────────────

    async def _fetch_alienvault(self) -> None:
        """Query AlienVault OTX passive DNS API (no auth required for basic queries)."""
        url = f"https://otx.alienvault.com/api/v1/indicators/domain/{self.target}/url_list?limit=500&page=1"
        try:
            async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status != 200:
                    return
                data = await resp.json(content_type=None)
                url_list = data.get("url_list", [])
                for entry in url_list:
                    u = entry.get("url", "")
                    if u and _is_js_url(u):
                        self._add(u, "alienvault")
        except Exception:
            pass

    # ── URLScan.io ─────────────────────────────────────────────────────────────

    async def _fetch_urlscan(self) -> None:
        """Query URLScan.io for JS resources associated with the target."""
        search_url = (
            f"https://urlscan.io/api/v1/search/"
            f"?q=domain:{self.target}&size=100&fields=page.url"
        )
        try:
            async with self.session.get(
                search_url,
                headers={"User-Agent": "paramspider-pro/1.0 (security research)"},
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status != 200:
                    return
                data = await resp.json(content_type=None)
                results = data.get("results", [])
                scan_uuids = [r.get("task", {}).get("uuid", "") for r in results if r.get("task", {}).get("uuid")]

                # Fetch resource lists from a few scans
                for uuid in scan_uuids[:5]:
                    await self._fetch_urlscan_result(uuid)
                    await asyncio.sleep(self.delay)
        except Exception:
            pass

    async def _fetch_urlscan_result(self, uuid: str) -> None:
        """Fetch resources from a specific URLScan result."""
        url = f"https://urlscan.io/api/v1/result/{uuid}/"
        try:
            async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status != 200:
                    return
                data = await resp.json(content_type=None)
                data_section = data.get("data", {})
                requests = data_section.get("requests", [])
                for req in requests:
                    request_url = req.get("request", {}).get("url", "")
                    if request_url and _is_js_url(request_url) and self.target in request_url:
                        self._add(request_url, "urlscan")
        except Exception:
            pass


def _is_js_url(url: str) -> bool:
    path = url.split("?")[0].split("#")[0]
    return path.endswith(".js") or path.endswith(".mjs")
