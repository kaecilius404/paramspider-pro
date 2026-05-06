"""
Parameter Extractor — Extracts parameter names from JavaScript file content.

Sources:
- URL query string construction
- URLSearchParams API
- FormData API
- JSON body construction
- req.body / req.params / req.query patterns
- Custom header names
- GraphQL argument names
- localStorage / sessionStorage keys
- Cookie names
- Object destructuring patterns
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict


# ── Parameter Patterns ─────────────────────────────────────────────────────────

PARAM_PATTERNS: dict[str, str] = {
    # URL query string construction: ?foo=bar or &foo=bar
    "query_string": r'[?&]([a-zA-Z_][a-zA-Z0-9_]{1,50})=',

    # URLSearchParams methods
    "url_search_params": (
        r'(?:searchParams|params|urlParams|queryParams)'
        r'\.(?:set|append|get|has|delete)\s*\(\s*["\']([a-zA-Z_][a-zA-Z0-9_]{1,50})["\']'
    ),

    # FormData
    "form_data": (
        r'(?:formData|form|data|fd)\s*\.(?:append|set|get)\s*\(\s*'
        r'["\']([a-zA-Z_][a-zA-Z0-9_]{1,50})["\']'
    ),

    # JSON body key construction (high frequency, may produce noise — deduplicated)
    "json_body_key": r'["\']([a-zA-Z_][a-zA-Z0-9_]{1,50})["\']\s*:(?!\s*\{|\s*\[)',

    # Object property access on request objects
    "req_body": r'req\.(?:body|params|query)\s*\[?\s*["\']([a-zA-Z_][a-zA-Z0-9_]{1,50})["\']',
    "req_body_dot": r'req\.(?:body|params|query)\.([a-zA-Z_][a-zA-Z0-9_]{1,50})\b',

    # Destructured request body/params/query
    "destructured_req": (
        r'\{\s*([a-zA-Z_][a-zA-Z0-9_]{1,50})'
        r'(?:\s*,\s*[a-zA-Z_][a-zA-Z0-9_]{1,50})*\s*\}'
        r'\s*=\s*(?:req|request)\.(?:body|params|query|data)'
    ),

    # Custom request headers in code
    "custom_headers": (
        r'(?:headers|Headers)\s*[\[\.]\s*["\']([a-zA-Z][a-zA-Z0-9_-]{1,50})["\']'
    ),

    # GraphQL query/mutation arguments
    "graphql_args": r'(?:query|mutation)\s+\w+\s*\([^)]*\$([a-zA-Z_][a-zA-Z0-9_]{1,50})\s*:',

    # localStorage / sessionStorage keys
    "storage_keys": (
        r'(?:localStorage|sessionStorage)'
        r'\.(?:getItem|setItem|removeItem)\s*\(\s*["\']([^"\']{2,50})["\']'
    ),

    # Cookie names
    "cookie_names": (
        r'(?:document\.cookie\s*=\s*["\']|Cookies\.(?:get|set)\s*\(\s*["\']|'
        r'cookie\.(?:get|set)\s*\(\s*["\']).([a-zA-Z_][a-zA-Z0-9_]{1,50})["\']?'
    ),

    # Template literal path params ${varName} in API URLs
    "template_path_param": (
        r'["`](?:\/[^"`]*)\$\{([a-zA-Z_][a-zA-Z0-9_]{1,50})\}[^"`]*["`]'
    ),

    # axios params / data config objects
    "axios_params_key": (
        r'(?:params|data|body|query|qs)\s*:\s*\{'
        r'[^}]{0,200}?["\']?([a-zA-Z_][a-zA-Z0-9_]{1,50})["\']?\s*:'
    ),

    # fetch body: JSON.stringify({key: ...})
    "stringify_key": (
        r'JSON\.stringify\s*\(\s*\{[^}]{0,500}?'
        r'["\']?([a-zA-Z_][a-zA-Z0-9_]{1,50})["\']?\s*:'
    ),

    # Named function parameters that suggest API fields
    "function_api_param": (
        r'function\s+\w*(?:fetch|get|post|create|update|delete|load|save|send|request)\w*'
        r'\s*\(\s*\{[^)]{0,300}?([a-zA-Z_][a-zA-Z0-9_]{1,50})\s*[,}]'
    ),
}

# Known noisy/meaningless "params" to filter out
_BLOCKLIST = {
    # JS keywords
    "var", "let", "const", "function", "return", "if", "else", "for", "while",
    "true", "false", "null", "undefined", "this", "new", "class", "import",
    "export", "default", "from", "async", "await", "try", "catch", "throw",
    # Common JS identifiers that aren't params
    "length", "push", "pop", "map", "filter", "reduce", "forEach", "find",
    "indexOf", "slice", "splice", "join", "split", "toString", "valueOf",
    "prototype", "constructor", "hasOwnProperty", "keys", "values", "entries",
    "console", "window", "document", "navigator", "location", "history",
    "Math", "JSON", "Promise", "Object", "Array", "String", "Number", "Boolean",
    "Error", "Date", "RegExp", "Symbol", "Set", "Map", "WeakMap", "WeakSet",
    # Single letters (usually loop variables)
    "a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m",
    "n", "o", "p", "q", "r", "s", "t", "u", "v", "w", "x", "y", "z",
    # Common generic names
    "key", "val", "value", "item", "index", "element", "node", "child",
    "parent", "event", "err", "error", "res", "req", "next", "done",
    "resolve", "reject", "callback", "cb", "fn", "func",
}

# Category tags for known parameter name patterns
_CATEGORIES: list[tuple[re.Pattern, str]] = [
    (re.compile(r'(?:access_?token|refresh_?token|id_?token|bearer|api_?key|apikey|api_?token|auth_?token|secret|client_?secret|csrf|jwt|otp|totp|mfa)', re.I), "auth"),
    (re.compile(r'(?:password|pass(?:word)?|passwd|pin|passphrase|credential)', re.I), "auth"),
    (re.compile(r'(?:user_?id|account_?id|org_?id|tenant_?id|workspace_?id|project_?id|team_?id|group_?id|role_?id|session_?id|profile_?id|customer_?id|client_?id|member_?id|entity_?id|resource_?id|record_?id)$', re.I), "id"),
    (re.compile(r'^(?:id|uuid|guid)$', re.I), "id"),
    (re.compile(r'(?:debug|test|dev|preview|draft|internal|force|bypass|override|admin|superuser|elevated|mock|sandbox|verbose|dry_?run)', re.I), "flag"),
    (re.compile(r'(?:page|limit|offset|cursor|per_?page|page_?size|start|end|after|before|sort|order|group|aggregate)', re.I), "pagination"),
    (re.compile(r'(?:search|query|filter|keyword|term|tag|category|status|state|type)', re.I), "search"),
    (re.compile(r'(?:file|upload|download|image|photo|avatar|document|attachment|media|asset|thumbnail|import|export|csv|pdf)', re.I), "file"),
    (re.compile(r'(?:action|method|mode|view|layout|template|format|output)', re.I), "action"),
    (re.compile(r'(?:callback|webhook|redirect|return_?url|next|success|cancel|notify|hook)', re.I), "webhook"),
    (re.compile(r'(?:include|expand|fields|select|embed|nested|deep|related|populate)', re.I), "include"),
]


def _categorize(name: str) -> str:
    for pattern, category in _CATEGORIES:
        if pattern.search(name):
            return category
    return "general"


class ParameterExtractor:
    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose
        self._compiled = {
            name: re.compile(pattern, re.MULTILINE)
            for name, pattern in PARAM_PATTERNS.items()
        }

    async def extract_all(self, downloaded: list[dict]) -> list[dict]:
        """Extract all parameter names from downloaded JS files."""
        freq: dict[str, int] = defaultdict(int)
        sources: dict[str, set[str]] = defaultdict(set)

        for js_entry in downloaded:
            if js_entry.get("failed") or not js_entry.get("content"):
                continue
            content: str = js_entry["content"]
            source_label = js_entry.get("source", "js_file")

            params = self._extract_from_content(content)
            for param in params:
                freq[param] += 1
                sources[param].add(source_label)

        # Build result list
        results = []
        for name, count in sorted(freq.items(), key=lambda x: x[1], reverse=True):
            results.append({
                "name": name,
                "category": _categorize(name),
                "frequency": count,
                "sources": sorted(sources[name]),
            })

        return results

    def _extract_from_content(self, content: str) -> list[str]:
        """Extract parameter names from JS content using all patterns."""
        found: set[str] = set()

        for name, pattern in self._compiled.items():
            for match in pattern.finditer(content):
                # Some patterns have multiple groups — take the last non-None one
                param = None
                if match.lastindex:
                    for g in range(match.lastindex, 0, -1):
                        param = match.group(g)
                        if param:
                            break
                if not param:
                    param = match.group(0)

                if param:
                    # For destructured params, split on comma/whitespace
                    for p in re.split(r'[\s,}]+', param):
                        p = p.strip().strip('"\'')
                        if _is_valid_param(p):
                            found.add(p)

        return list(found)


def _is_valid_param(name: str) -> bool:
    """Filter out obvious non-parameters."""
    if not name:
        return False
    if len(name) < 2 or len(name) > 60:
        return False
    if name.lower() in _BLOCKLIST:
        return False
    # Must start with letter or underscore
    if not re.match(r'^[a-zA-Z_$]', name):
        return False
    # No spaces or special chars (except _ - $)
    if re.search(r'[^a-zA-Z0-9_\-$]', name):
        return False
    # Skip likely variable names that are single uppercase letters
    if len(name) == 1:
        return False
    # Skip likely CSS class names (start with uppercase followed by mixed)
    if re.match(r'^[A-Z][a-z]+[A-Z]', name) and len(name) > 15:
        return False
    return True
