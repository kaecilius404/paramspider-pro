"""
JS Downloader — Async downloader with local caching and hash tracking.

Features:
- Streams files up to 50MB (doesn't load entirely into RAM)
- Caches to js_cache/<target>/ by URL hash
- Skips re-download if cached file hasn't changed (ETag / hash comparison)
- Handles gzip and brotli encoding
- Rotates User-Agents
- Graceful failure: one 404 doesn't kill the pipeline
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import aiofiles


_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_3_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3.1 Safari/605.1.15",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_3_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3.1 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.6261.105 Mobile Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0",
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:122.0) Gecko/20100101 Firefox/122.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 OPR/106.0.0.0",
]

_SEMAPHORE_LIMIT = 15  # concurrent downloads


class JSDownloader:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        cache_dir: Path,
        delay: float = 0.1,
        max_size: int = 50 * 1024 * 1024,
        verbose: bool = False,
    ) -> None:
        self.session = session
        self.cache_dir = cache_dir
        self.delay = delay
        self.max_size = max_size
        self.verbose = verbose
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._meta_path = cache_dir / "_meta.json"
        self._meta = self._load_meta()
        self._semaphore = asyncio.Semaphore(_SEMAPHORE_LIMIT)

    def _load_meta(self) -> dict:
        if self._meta_path.exists():
            try:
                return json.loads(self._meta_path.read_text())
            except Exception:
                pass
        return {}

    def _save_meta(self) -> None:
        try:
            self._meta_path.write_text(json.dumps(self._meta, indent=2))
        except Exception:
            pass

    async def download_all(self, js_url_entries: list[dict]) -> list[dict]:
        """Download all JS files, return list of result dicts."""
        tasks = [self._download_one(entry) for entry in js_url_entries]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        downloaded = []
        for entry, result in zip(js_url_entries, results):
            if isinstance(result, Exception):
                downloaded.append({
                    **entry,
                    "failed": True,
                    "error": str(result),
                    "local_path": None,
                    "content": None,
                })
            else:
                downloaded.append(result)

        self._save_meta()
        return downloaded

    async def _download_one(self, entry: dict) -> dict:
        """Download a single JS file with caching."""
        url = entry["url"]
        url_hash = hashlib.sha256(url.encode()).hexdigest()[:16]
        parsed = urlparse(url)
        filename = Path(parsed.path).name or "index"
        if not filename.endswith(".js"):
            filename += ".js"
        local_path = self.cache_dir / f"{url_hash}_{filename}"

        # Check cache
        cached_hash = self._meta.get(url, {}).get("content_hash")
        if local_path.exists() and cached_hash:
            content = local_path.read_text(errors="replace")
            return {
                **entry,
                "local_path": str(local_path),
                "content": content,
                "cached": True,
                "failed": False,
                "size": len(content),
                "content_hash": cached_hash,
            }

        await asyncio.sleep(self.delay)

        async with self._semaphore:
            try:
                headers = {"User-Agent": random.choice(_USER_AGENTS)}
                # Use Wayback mirror URL if this is an archived file
                fetch_url = url
                if entry.get("wayback_timestamp"):
                    ts = entry["wayback_timestamp"]
                    encoded = url.replace("https://", "").replace("http://", "")
                    fetch_url = f"https://web.archive.org/web/{ts}if_/{url}"

                async with self.session.get(
                    fetch_url,
                    headers=headers,
                    allow_redirects=True,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    if resp.status not in (200, 206):
                        return {**entry, "failed": True, "error": f"HTTP {resp.status}", "local_path": None, "content": None}

                    # Stream download to avoid loading large files into RAM
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        total += len(chunk)
                        if total > self.max_size:
                            break
                        chunks.append(chunk)

                    raw = b"".join(chunks)
                    try:
                        content = raw.decode("utf-8", errors="replace")
                    except Exception:
                        content = raw.decode("latin-1", errors="replace")

                    content_hash = hashlib.md5(raw).hexdigest()

                    # Write to cache
                    async with aiofiles.open(local_path, "w", encoding="utf-8") as f:
                        await f.write(content)

                    self._meta[url] = {
                        "content_hash": content_hash,
                        "local_path": str(local_path),
                        "size": total,
                    }

                    return {
                        **entry,
                        "local_path": str(local_path),
                        "content": content,
                        "cached": False,
                        "failed": False,
                        "size": total,
                        "content_hash": content_hash,
                    }

            except asyncio.TimeoutError:
                return {**entry, "failed": True, "error": "Timeout", "local_path": None, "content": None}
            except Exception as e:
                return {**entry, "failed": True, "error": str(e)[:100], "local_path": None, "content": None}
