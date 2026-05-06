"""
Endpoint Extractor — Extracts API endpoints from JavaScript file content.

Uses multiple regex patterns to find:
- Direct URL strings
- fetch() / axios / XHR / jQuery / Angular HTTP calls
- Router path definitions (React Router, Vue Router, Angular)
- Base URL configurations
- WebSocket and GraphQL endpoints
- Template literal URLs
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urljoin, urlparse

# ── Regex Patterns ─────────────────────────────────────────────────────────────

_API_KEYWORDS = (
    r"api|v\d+|graphql|rest|internal|admin|private|public|auth|oauth|login|logout"
    r"|user|account|billing|payment|order|product|customer|dashboard|config|setting"
    r"|profile|upload|download|export|import|sync|migrate|backup|restore|search"
    r"|filter|webhook|callback|notify|event|stream|socket|ws|pubsub|queue|job"
    r"|task|scheduler|health|status|ping|ready|live|check|debug|metrics|analytics"
)

PATTERNS: dict[str, str | list[str]] = {
    # Direct URL strings with API-like paths
    "url_api_path": (
        r'["\']'
        r'((?:https?:)?\/\/[^"\'\s<>]{4,200}'
        r'|(?:\/)(?:' + _API_KEYWORDS + r')[^\s"\'<>]*)'
        r'["\']'
    ),

    # fetch() calls
    "fetch_string": r'fetch\s*\(\s*["\']([^"\']{4,200})["\']',
    "fetch_template": r'fetch\s*\(\s*`([^`]{4,300})`',
    "fetch_concat": r'fetch\s*\(\s*\w+\s*\+\s*["\']([^"\']{3,100})["\']',

    # axios
    "axios_method": r'axios\.(?:get|post|put|delete|patch|head|options)\s*\(\s*["\']([^"\']{4,200})["\']',
    "axios_config_url": r'axios\s*\(\s*\{[^}]{0,500}?url\s*:\s*["\']([^"\']{4,200})["\']',
    "axios_base_url": r'baseURL\s*:\s*["\']([^"\']{4,200})["\']',

    # XMLHttpRequest
    "xhr_open": r'\.open\s*\(\s*["\'][A-Z]+["\']\s*,\s*["\']([^"\']{4,200})["\']',

    # jQuery
    "jquery_ajax": r'\$\.ajax\s*\([^)]{0,500}?url\s*:\s*["\']([^"\']{4,200})["\']',
    "jquery_get": r'\$\.get\s*\(\s*["\']([^"\']{4,200})["\']',
    "jquery_post": r'\$\.post\s*\(\s*["\']([^"\']{4,200})["\']',

    # Angular HttpClient
    "angular_http": r'this\.http(?:Client)?\.(?:get|post|put|delete|patch)\s*\(\s*["\']([^"\']{4,200})["\']',

    # React / Vue / Angular router paths
    "router_path": r'(?<!\w)path\s*:\s*["\']([/][^"\']*)["\']',
    "router_to": r'(?<!\w)to\s*:\s*["\']([/][^"\']*)["\']',
    "router_redirect": r'redirectTo?\s*:\s*["\']([/][^"\']*)["\']',

    # Next.js
    "nextjs_href": r'href\s*=\s*["\']([/][^"\']{2,200})["\']',

    # Base URL config patterns
    "base_url_config": (
        r'(?:baseUrl|apiUrl|API_URL|BASE_URL|apiEndpoint|API_ENDPOINT'
        r'|baseURL|apiBase|API_BASE|serverUrl|SERVER_URL|endpoint|ENDPOINT'
        r'|API_HOST|apiHost|API_ROOT|apiRoot)\s*[:=]\s*["\']([^"\']{4,200})["\']'
    ),
    "env_var_url": (
        r'(?:REACT_APP_|VUE_APP_|NEXT_PUBLIC_|VITE_|NUXT_PUBLIC_)'
        r'(?:API|BASE|URL|ENDPOINT|HOST|ROOT)[A-Z_]*\s*[=:]\s*["\']([^"\']{4,200})["\']'
    ),

    # WebSocket
    "websocket": r'new\s+WebSocket\s*\(\s*["\']([^"\']{4,200})["\']',
    "socket_io": r'io\s*\(\s*["\']([^"\']{4,200})["\']',

    # GraphQL
    "graphql_url": (
        r'(?:graphql|gql|GRAPHQL|GQL)(?:Endpoint|Url|URL|Uri|URI|_ENDPOINT|_URL|_URI)'
        r'\s*[:=]\s*["\']([^"\']{4,200})["\']'
    ),
    "apollo_uri": r'(?:uri|link)\s*:\s*["\']([^"\']{4,200}/graphql[^"\']*)["\']',

    # Internal / debug paths (high value)
    "internal_path": (
        r'["\'](\/?(?:internal|_internal|__internal|private|_private'
        r'|admin|_admin|debug|_debug|__debug|_dev|__dev'
        r'|_test|__test|_hidden|__hidden)\/[^"\'\s]{2,200})["\']'
    ),

    # Template literals with path fragments
    "template_api": r'`(\/?(?:api|v\d+|internal|admin|graphql)\/[^`\s]{2,200})`',

    # Environment URL patterns (process.env)
    "process_env_url": r'process\.env\.([A-Z_]*(?:URL|ENDPOINT|API|HOST|BASE)[A-Z_]*)',
}

# Paths that are definitely not API endpoints (filter these out)
_SKIP_EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".css", ".scss", ".png", ".jpg",
                    ".jpeg", ".gif", ".svg", ".ico", ".woff", ".woff2", ".ttf",
                    ".eot", ".map", ".md", ".txt", ".json"}
_SKIP_PREFIXES = {"//", "http://fonts.", "https://fonts.", "//fonts."}
_MIN_PATH_SEGMENTS = 1  # At least one path segment after /


class EndpointExtractor:
    def __init__(self, target: str, verbose: bool = False) -> None:
        self.target = target
        self.base_url = f"https://{target}"
        self.verbose = verbose
        self._compiled = {
            name: re.compile(pattern, re.IGNORECASE | re.MULTILINE)
            for name, pattern in PATTERNS.items()
        }

    async def extract_all(self, downloaded: list[dict]) -> list[dict]:
        """Extract endpoints from all downloaded JS files."""
        seen: dict[str, dict] = {}

        for js_entry in downloaded:
            if js_entry.get("failed") or not js_entry.get("content"):
                continue
            content: str = js_entry["content"]
            js_url: str = js_entry.get("url", "")
            js_file: str = js_url.split("/")[-1].split("?")[0] or "unknown.js"

            raw_urls = self._extract_raw(content)
            for raw_url, method, via in raw_urls:
                normalized = self._normalize(raw_url, js_url)
                if not normalized:
                    continue
                if normalized in seen:
                    seen[normalized]["found_in"].append(js_file)
                    seen[normalized]["frequency"] = seen[normalized].get("frequency", 1) + 1
                else:
                    seen[normalized] = {
                        "url": normalized,
                        "method": method,
                        "found_in": [js_file],
                        "found_via": via,
                        "confidence": _confidence(normalized, via),
                        "frequency": 1,
                        "is_internal": _is_internal(normalized),
                    }

        # Sort by frequency descending
        return sorted(seen.values(), key=lambda e: e.get("frequency", 0), reverse=True)

    def _extract_raw(self, content: str) -> list[tuple[str, str, str]]:
        """Return list of (raw_url, method, found_via) tuples from JS content."""
        results: list[tuple[str, str, str]] = []

        for name, pattern in self._compiled.items():
            for match in pattern.finditer(content):
                url = match.group(1) if match.lastindex and match.lastindex >= 1 else match.group(0)
                if url:
                    method = _infer_method(name, content, match.start())
                    results.append((url.strip(), method, name))

        return results

    def _normalize(self, raw: str, js_url: str) -> str | None:
        """Normalize a raw URL string to a canonical API path."""
        if not raw or len(raw) < 2:
            return None

        # Skip data URIs, blobs, etc.
        if any(raw.startswith(p) for p in ("data:", "blob:", "javascript:", "mailto:", "tel:")):
            return None

        # Skip template literal variables (e.g., ${variable})
        if "${" in raw and not raw.startswith("/") and not raw.startswith("http"):
            return None

        # Make absolute
        if raw.startswith("//"):
            raw = "https:" + raw
        elif raw.startswith("/"):
            raw = self.base_url + raw
        elif not raw.startswith("http"):
            # Relative path — resolve against the JS file's base
            try:
                raw = urljoin(js_url, raw)
            except Exception:
                return None

        # Parse and validate
        try:
            parsed = urlparse(raw)
        except Exception:
            return None

        path = parsed.path

        # Must have a meaningful path
        if not path or path == "/" or len(path) < 2:
            return None

        # Skip static asset extensions
        ext = "." + path.rsplit(".", 1)[-1].lower() if "." in path.split("/")[-1] else ""
        if ext in _SKIP_EXTENSIONS:
            return None

        # Skip known CDN / font / analytics domains
        if parsed.netloc and not (
            self.target in parsed.netloc
            or parsed.netloc.endswith(f".{self.target}")
        ):
            # Only keep if it looks like an API host (has "api" in netloc)
            if "api" not in parsed.netloc and "cdn" not in parsed.netloc:
                # Keep external endpoints that look like APIs
                if not any(kw in path.lower() for kw in ["api", "v1", "v2", "graphql", "rest", "auth"]):
                    return None

        # Replace common path parameter formats with {param}
        path = re.sub(r"/:([a-zA-Z_][a-zA-Z0-9_]*)", r"/{param}", path)
        path = re.sub(r"/\[([a-zA-Z_][a-zA-Z0-9_]*)\]", r"/{param}", path)
        path = re.sub(r"/\{([a-zA-Z_][a-zA-Z0-9_]*)\}", r"/{param}", path)
        path = re.sub(r"/\d+(?=/|$)", r"/{id}", path)

        # Rebuild canonical URL
        if parsed.netloc and self.target not in parsed.netloc:
            # External API
            canonical = f"{parsed.scheme}://{parsed.netloc}{path}"
        else:
            canonical = path

        # Strip trailing slash
        canonical = canonical.rstrip("/")

        if len(canonical) < 2:
            return None

        return canonical


def _infer_method(pattern_name: str, content: str, pos: int) -> str:
    """Try to infer the HTTP method from context around the match position."""
    if "get" in pattern_name.lower():
        return "GET"
    if "post" in pattern_name.lower():
        return "POST"
    if "put" in pattern_name.lower():
        return "PUT"
    if "delete" in pattern_name.lower():
        return "DELETE"
    if "patch" in pattern_name.lower():
        return "PATCH"

    # Look at surrounding context (100 chars back)
    ctx = content[max(0, pos - 100):pos].lower()
    if "post" in ctx:
        return "POST"
    if "delete" in ctx:
        return "DELETE"
    if "put" in ctx:
        return "PUT"
    if "patch" in ctx:
        return "PATCH"
    if "get" in ctx:
        return "GET"

    return "UNKNOWN"


def _confidence(url: str, via: str) -> str:
    """Assign confidence level to an extracted endpoint."""
    high_via = {"fetch_string", "axios_method", "xhr_open", "angular_http",
                "graphql_url", "apollo_uri", "websocket", "internal_path"}
    medium_via = {"router_path", "base_url_config", "jquery_get", "jquery_post",
                  "jquery_ajax", "template_api"}
    if via in high_via:
        return "high"
    if via in medium_via:
        return "medium"
    return "low"


def _is_internal(url: str) -> bool:
    internal_keywords = ["internal", "_internal", "__internal", "private", "_private",
                         "debug", "_debug", "admin", "_admin", "_dev", "__dev", "_test"]
    url_lower = url.lower()
    return any(kw in url_lower for kw in internal_keywords)
