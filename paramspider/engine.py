"""
ParamSpider Pro — Engine
Central orchestration: runs all phases in sequence, collects results.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import aiohttp

from .discovery.js_discover import JSDiscoverer
from .discovery.passive_sources import PassiveSources
from .downloader.js_downloader import JSDownloader
from .parser.endpoint_extractor import EndpointExtractor
from .parser.parameter_extractor import ParameterExtractor
from .sourcemap.sourcemap_parser import SourceMapParser
from .wayback.wayback_deep import WaybackDeep
from .wordlist.generator import WordlistGenerator
from .output.terminal import TerminalReporter
from .output.json_writer import JSONWriter


@dataclass
class ScanConfig:
    target: str
    output_dir: Path
    cache_dir: Path
    wordlists_dir: Path
    depth: int = 1
    deep: bool = False
    quick: bool = False
    verbose: bool = False
    demo: bool = False
    delay: float = 0.1          # seconds between requests
    max_concurrent: int = 20
    timeout: int = 15
    max_js_size: int = 50 * 1024 * 1024  # 50 MB


@dataclass
class ScanResults:
    target: str
    timestamp: str = ""
    js_urls: list[dict] = field(default_factory=list)
    js_downloaded: list[dict] = field(default_factory=list)
    endpoints: list[dict] = field(default_factory=list)
    parameters: list[dict] = field(default_factory=list)
    source_map_findings: list[dict] = field(default_factory=list)
    wayback_endpoints: list[dict] = field(default_factory=list)
    wayback_params: list[dict] = field(default_factory=list)
    wordlist_path: Optional[Path] = None
    stats: dict = field(default_factory=dict)


class ParamSpiderEngine:
    """Orchestrates all scan phases."""

    def __init__(self, config: ScanConfig, reporter: TerminalReporter) -> None:
        self.config = config
        self.reporter = reporter
        self.results = ScanResults(target=config.target)
        self.results.timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    async def run(self) -> ScanResults:
        cfg = self.config
        rep = self.reporter

        connector = aiohttp.TCPConnector(limit=cfg.max_concurrent, ssl=False)
        timeout = aiohttp.ClientTimeout(total=cfg.timeout)

        async with aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
            headers={"User-Agent": _random_ua()},
        ) as session:

            # ── Phase 1: JS Discovery ──────────────────────────────────────────
            rep.phase("JS Discovery")
            js_urls: list[dict] = []

            if not cfg.quick:
                # Passive sources first (no target interaction)
                passive = PassiveSources(cfg.target, session, cfg.delay, cfg.verbose)
                passive_urls = await passive.fetch_all()
                js_urls.extend(passive_urls)
                rep.info(f"{len(passive_urls)} JS URLs from passive sources (Wayback, CC, OTX, URLScan)")

            # Active: crawl live target pages
            discoverer = JSDiscoverer(cfg.target, session, cfg.depth, cfg.delay, cfg.verbose)
            active_urls = await discoverer.discover()
            js_urls.extend(active_urls)
            rep.info(f"{len(active_urls)} JS URLs from live target crawl")

            # Deduplicate
            js_urls = _dedup_js_urls(js_urls)
            self.results.js_urls = js_urls
            rep.success(f"Total unique JS file URLs: {len(js_urls)}")

            # ── Phase 2: JS Download ───────────────────────────────────────────
            rep.phase("JS Download")
            downloader = JSDownloader(
                session=session,
                cache_dir=cfg.cache_dir / cfg.target,
                delay=cfg.delay,
                max_size=cfg.max_js_size,
                verbose=cfg.verbose,
            )
            downloaded = await downloader.download_all(js_urls)
            self.results.js_downloaded = downloaded
            cached_count = sum(1 for d in downloaded if d.get("cached"))
            failed_count = sum(1 for d in downloaded if d.get("failed"))
            rep.success(
                f"Downloaded {len(downloaded) - failed_count} JS files "
                f"({cached_count} cached, {failed_count} failed/404)"
            )

            # ── Phase 3: Endpoint Extraction ───────────────────────────────────
            rep.phase("Endpoint Extraction")
            ep_extractor = EndpointExtractor(cfg.target, cfg.verbose)
            endpoints = await ep_extractor.extract_all(downloaded)
            self.results.endpoints = endpoints
            rep.success(f"Extracted {len(endpoints)} unique API endpoints")

            # ── Phase 4: Parameter Extraction ──────────────────────────────────
            rep.phase("Parameter Extraction")
            param_extractor = ParameterExtractor(cfg.verbose)
            parameters = await param_extractor.extract_all(downloaded)
            self.results.parameters = parameters
            rep.success(f"Extracted {len(parameters)} unique parameter names")

            # ── Phase 5: Source Map Parsing ────────────────────────────────────
            rep.phase("Source Map Parsing")
            sm_parser = SourceMapParser(session, cfg.target, cfg.delay, cfg.verbose)
            sm_findings = await sm_parser.parse_all(downloaded)
            self.results.source_map_findings = sm_findings
            sm_ep, sm_params = _source_map_extras(sm_findings)
            rep.success(
                f"Parsed {len(sm_findings)} source maps → "
                f"{len(sm_ep)} extra endpoints, {len(sm_params)} extra param hints"
            )
            # Merge source map discoveries
            endpoints = _merge_endpoints(endpoints, sm_ep)
            parameters = _merge_parameters(parameters, sm_params)
            self.results.endpoints = endpoints
            self.results.parameters = parameters

            # ── Phase 6: Wayback Deep Dive ─────────────────────────────────────
            if not cfg.quick:
                rep.phase("Wayback Deep Dive")
                wb = WaybackDeep(cfg.target, session, cfg.delay, cfg.verbose, deep=cfg.deep)
                wb_endpoints, wb_params = await wb.dive()
                self.results.wayback_endpoints = wb_endpoints
                self.results.wayback_params = wb_params
                rep.success(
                    f"Found {len(wb_endpoints)} historical endpoints, "
                    f"{len(wb_params)} parameters from Wayback"
                )
                # Merge Wayback findings
                endpoints = _merge_endpoints(endpoints, wb_endpoints)
                parameters = _merge_parameters(parameters, wb_params)
                self.results.endpoints = endpoints
                self.results.parameters = parameters

            # ── Phase 7: Wordlist Generation ───────────────────────────────────
            rep.phase("Wordlist Generation")
            wl_gen = WordlistGenerator(
                target=cfg.target,
                output_dir=cfg.wordlists_dir,
                builtin_path=Path(__file__).parent / "wordlist" / "builtin_params.txt",
            )
            wordlist_path = wl_gen.generate(parameters)
            self.results.wordlist_path = wordlist_path
            wl_size = len(open(wordlist_path).readlines())
            rep.success(f"Generated target-specific wordlist: {wl_size} parameters → {wordlist_path}")

            # ── Stats ──────────────────────────────────────────────────────────
            self.results.stats = {
                "js_files_found": len(js_urls),
                "js_downloaded": len(downloaded) - failed_count,
                "js_cached": cached_count,
                "js_failed": failed_count,
                "endpoints": len(self.results.endpoints),
                "parameters": len(self.results.parameters),
                "source_maps_parsed": len(self.results.source_map_findings),
                "wayback_endpoints": len(self.results.wayback_endpoints),
                "wayback_params": len(self.results.wayback_params),
                "wordlist_size": wl_size,
            }

        return self.results


# ── Helpers ────────────────────────────────────────────────────────────────────

def _dedup_js_urls(urls: list[dict]) -> list[dict]:
    """Deduplicate JS URLs, keeping richest metadata entry per normalized URL."""
    seen: dict[str, dict] = {}
    for entry in urls:
        url = entry.get("url", "")
        # Strip query string for dedup key
        base = url.split("?")[0].split("#")[0]
        if base not in seen:
            seen[base] = entry
        else:
            # Keep entry with earliest wayback timestamp if both have one
            existing_ts = seen[base].get("wayback_timestamp", "")
            new_ts = entry.get("wayback_timestamp", "")
            if new_ts and (not existing_ts or new_ts < existing_ts):
                seen[base] = entry
    return list(seen.values())


def _source_map_extras(sm_findings: list[dict]) -> tuple[list[dict], list[dict]]:
    """Extract implied endpoints and param hints from source map findings."""
    endpoints: list[dict] = []
    params: list[dict] = []
    for finding in sm_findings:
        for ep in finding.get("implied_endpoints", []):
            endpoints.append({
                "url": ep,
                "method": "UNKNOWN",
                "found_in": [finding.get("js_file", "")],
                "found_via": "source_map",
                "confidence": "medium",
            })
        for p in finding.get("implied_params", []):
            params.append({
                "name": p,
                "category": "unknown",
                "frequency": 1,
                "sources": ["source_map"],
            })
    return endpoints, params


def _merge_endpoints(existing: list[dict], new: list[dict]) -> list[dict]:
    seen = {e["url"]: e for e in existing}
    for entry in new:
        url = entry.get("url", "")
        if url not in seen:
            seen[url] = entry
        else:
            # Merge found_in sources
            existing_sources = set(seen[url].get("found_in", []))
            new_sources = set(entry.get("found_in", []))
            seen[url]["found_in"] = list(existing_sources | new_sources)
    return list(seen.values())


def _merge_parameters(existing: list[dict], new: list[dict]) -> list[dict]:
    seen = {p["name"]: p for p in existing}
    for entry in new:
        name = entry.get("name", "")
        if not name:
            continue
        if name not in seen:
            seen[name] = entry
        else:
            seen[name]["frequency"] = seen[name].get("frequency", 1) + entry.get("frequency", 1)
            existing_sources = set(seen[name].get("sources", []))
            new_sources = set(entry.get("sources", []))
            seen[name]["sources"] = list(existing_sources | new_sources)
    return sorted(seen.values(), key=lambda x: x.get("frequency", 0), reverse=True)


_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_3_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3.1 Safari/605.1.15",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_3_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3.1 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.6261.105 Mobile Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36 Edg/121.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:122.0) Gecko/20100101 Firefox/122.0",
]

import random as _random

def _random_ua() -> str:
    return _random.choice(_USER_AGENTS)
