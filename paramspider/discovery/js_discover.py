"""
JS Discoverer — Crawls the live target for JavaScript file references.

Depth-limited crawler that:
- Fetches HTML pages
- Extracts <script src="...">, <link rel="preload">, inline script imports
- Parses webpack/bundle manifests, asset-manifest.json
- Follows links within the same origin (up to configured depth)
"""

from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import urljoin, urlparse, urlunparse

import aiohttp
from bs4 import BeautifulSoup


class JSDiscoverer:
    def __init__(
        self,
        target: str,
        session: aiohttp.ClientSession,
        depth: int = 1,
        delay: float = 0.1,
        verbose: bool = False,
    ) -> None:
        self.target = target
        self.session = session
        self.depth = depth
        self.delay = delay
        self.verbose = verbose
        self.base_url = f"https://{target}"
        self.visited_pages: set[str] = set()
        self.js_urls: list[dict] = []
        self.seen_js: set[str] = set()

    async def discover(self) -> list[dict]:
        """Crawl the target and return discovered JS file URLs."""
        await self._crawl(self.base_url, current_depth=0)

        # Check common manifest files
        await asyncio.gather(
            self._fetch_manifest("/asset-manifest.json"),
            self._fetch_manifest("/manifest.json"),
            self._fetch_manifest("/static/js/chunk-manifest.json"),
            self._fetch_manifest("/_next/static/chunks/framework.js"),
            return_exceptions=True,
        )

        return self.js_urls

    async def _crawl(self, url: str, current_depth: int) -> None:
        if current_depth > self.depth:
            return
        if url in self.visited_pages:
            return
        self.visited_pages.add(url)

        await asyncio.sleep(self.delay)

        try:
            async with self.session.get(url, allow_redirects=True) as resp:
                if resp.status != 200:
                    return
                ct = resp.headers.get("Content-Type", "")
                if "html" not in ct and "javascript" not in ct:
                    return
                text = await resp.text(errors="replace")
        except Exception:
            return

        if "html" in resp.headers.get("Content-Type", "").lower():
            js_refs = self._extract_from_html(text, url)
            page_links = self._extract_page_links(text, url)

            for ref in js_refs:
                norm = _normalize_url(ref, url)
                if norm and norm not in self.seen_js and self._is_js_url(norm):
                    self.seen_js.add(norm)
                    self.js_urls.append({
                        "url": norm,
                        "source": "live_crawl",
                        "found_on": url,
                        "depth": current_depth,
                    })

            if current_depth < self.depth:
                tasks = [
                    self._crawl(link, current_depth + 1)
                    for link in page_links
                    if link not in self.visited_pages and self._is_same_origin(link)
                ]
                await asyncio.gather(*tasks, return_exceptions=True)

    def _extract_from_html(self, html: str, base_url: str) -> list[str]:
        """Extract JS file references from HTML."""
        refs: list[str] = []
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            soup = BeautifulSoup(html, "html.parser")

        # <script src="...">
        for tag in soup.find_all("script", src=True):
            refs.append(tag["src"])

        # <link rel="preload" as="script">
        for tag in soup.find_all("link", rel=True):
            rel = tag.get("rel", [])
            if isinstance(rel, list):
                rel = " ".join(rel)
            if ("preload" in rel or "modulepreload" in rel) and tag.get("href"):
                href = tag["href"]
                as_attr = tag.get("as", "")
                if "script" in as_attr or href.endswith(".js"):
                    refs.append(href)

        # Inline script: look for dynamic imports and service worker registrations
        for tag in soup.find_all("script", src=False):
            text = tag.string or ""
            # Dynamic imports: import("./chunk.js")
            refs.extend(re.findall(r'import\s*\(\s*["\']([^"\']+\.js[^"\']*)["\']', text))
            # Service worker
            refs.extend(re.findall(r'\.register\s*\(\s*["\']([^"\']+\.js[^"\']*)["\']', text))
            # Webpack chunk loading patterns
            refs.extend(re.findall(r'["\']([^"\']*\.chunk\.js)["\']', text))
            refs.extend(re.findall(r'["\']([^"\']*\.bundle\.js)["\']', text))
            # next.js patterns
            refs.extend(re.findall(r'["\'](\/_next\/static\/[^"\']+\.js)["\']', text))

        return refs

    def _extract_page_links(self, html: str, base_url: str) -> list[str]:
        """Extract same-origin page links for crawling."""
        links: list[str] = []
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            soup = BeautifulSoup(html, "html.parser")

        for tag in soup.find_all("a", href=True):
            href = tag["href"]
            full = _normalize_url(href, base_url)
            if full and self._is_same_origin(full) and not self._is_js_url(full):
                # Skip anchors and mailto
                if not href.startswith(("#", "mailto:", "tel:", "javascript:")):
                    links.append(full)

        return list(set(links))[:50]  # Cap to avoid infinite crawl

    async def _fetch_manifest(self, path: str) -> None:
        """Fetch webpack/CRA manifest files that list JS chunks."""
        url = f"{self.base_url}{path}"
        try:
            async with self.session.get(url) as resp:
                if resp.status != 200:
                    return
                text = await resp.text(errors="replace")
                # Extract .js file references
                js_refs = re.findall(r'["\']([^"\']*\.js)["\']', text)
                for ref in js_refs:
                    norm = _normalize_url(ref, self.base_url)
                    if norm and norm not in self.seen_js:
                        self.seen_js.add(norm)
                        self.js_urls.append({
                            "url": norm,
                            "source": "manifest",
                            "found_on": url,
                            "depth": 0,
                        })
        except Exception:
            pass

    def _is_js_url(self, url: str) -> bool:
        path = urlparse(url).path
        return path.endswith(".js") or path.endswith(".mjs")

    def _is_same_origin(self, url: str) -> bool:
        parsed = urlparse(url)
        target_parsed = urlparse(self.base_url)
        return parsed.netloc == target_parsed.netloc or parsed.netloc == ""


def _normalize_url(href: str, base_url: str) -> str | None:
    """Normalize a URL reference to an absolute URL."""
    if not href or href.startswith(("data:", "blob:", "javascript:")):
        return None
    if href.startswith("//"):
        href = "https:" + href
    try:
        return urljoin(base_url, href).split("#")[0]
    except Exception:
        return None
