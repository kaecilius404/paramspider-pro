# ParamSpider Pro

**Passive reconnaissance and attack surface mapping for bug bounty hunters.**

Discovers hidden API endpoints and parameter names by parsing JavaScript files, source maps, and web archives. **Zero attack traffic** — pure data collection from public sources.

---

## What It Does

Given a target domain, ParamSpider Pro:

1. **Discovers JavaScript files** — from the live target AND from public archives (Wayback Machine, CommonCrawl, AlienVault OTX, URLScan.io)
2. **Downloads and parses** all JS files using a comprehensive set of regex patterns
3. **Extracts API endpoints** — fetch() calls, axios, XHR, jQuery, Angular HTTP, router definitions, GraphQL, WebSocket
4. **Extracts parameter names** — URLSearchParams, FormData, JSON bodies, req.body, headers, cookies, GraphQL args
5. **Parses source maps** — recovers original variable names and file paths before minification
6. **Wayback Machine deep dive** — extracts historical endpoints and query params from all archived URLs
7. **Generates a target-specific wordlist** — merged with 500+ common API parameters, sorted by discovery frequency
8. **Outputs structured JSON** — endpoints, parameters, source map findings, full report

---

## Why This Finds Things Others Miss

- **Historical JS files** from Wayback Machine often contain endpoints that were removed from live code but are still running on the server
- **Source maps** reveal the original file structure: `src/api/internal/debug.ts` tells you there's an internal debug API even if the endpoint isn't in current JS
- **Source map `names` arrays** contain pre-minification variable names like `userAuthenticationToken` — these become targeted wordlist entries
- **Wayback URL parameters** — URLs archived years ago often contain parameters that still work but are undocumented

---

## Installation

```bash
# Clone the repo
git clone https://github.com/your-handle/paramspider-pro
cd paramspider-pro

# Install (preferably in a virtualenv)
pip install -e .

# Or install requirements directly
pip install -r requirements.txt
python -m paramspider.cli scan --target example.com
```

**Requirements:** Python 3.11+

---

## Quick Start

```bash
# Full passive scan
paramspider scan --target target.com

# Demo against httpbin.org (safe, legal, demonstrates functionality)
paramspider scan --target httpbin.org --demo

# Deep mode (more Wayback data, depth-2 crawl)
paramspider scan --target target.com --deep

# Quick mode (live JS only, no Wayback or passive sources)
paramspider scan --target target.com --quick

# Generate wordlist only
paramspider wordlist --target target.com

# JS analysis only (no Wayback)
paramspider analyze --target target.com

# Custom output directory
paramspider scan --target target.com --output ./results/

# Verbose output
paramspider scan --target target.com --verbose
```

---

## Commands

### `paramspider scan`

Full passive reconnaissance scan. Runs all phases.

| Option | Default | Description |
|--------|---------|-------------|
| `--target` / `-t` | *required* | Target domain (e.g., `example.com`) |
| `--output` / `-o` | `output/<target>` | Output directory |
| `--depth` / `-d` | `1` | JS crawl depth (pages to follow) |
| `--deep` | off | Full Wayback dive (100k URLs), depth-2 crawl |
| `--quick` | off | Live JS only, skip Wayback and passive sources |
| `--delay` | `0.1` | Seconds between requests (be polite) |
| `--concurrent` | `20` | Max concurrent connections |
| `--verbose` / `-v` | off | Verbose output |
| `--demo` | off | Demo mode against httpbin.org |

### `paramspider analyze`

JavaScript analysis only — fetches live JS and passive sources, skips Wayback deep dive.

### `paramspider wordlist`

Builds a target-specific wordlist from Wayback URL parameters only (fastest way to get a custom wordlist).

---

## Output Files

All output is written to `output/<target>/`:

| File | Contents |
|------|----------|
| `endpoints.json` | Unique API endpoints with method, source, confidence, frequency |
| `params.json` | Parameter names with category, frequency, sources |
| `source_maps.json` | Source map findings with original file paths and implied endpoints |
| `wayback.json` | Historical endpoints and parameters from Wayback Machine |
| `report.json` | Full structured report (everything combined) |
| `wordlists/<target>_params.txt` | Target-specific wordlist (ready for ffuf/Burp Intruder) |

### Endpoint JSON Schema

```json
{
  "url": "/api/v2/users",
  "method": "GET",
  "found_in": ["main.bundle.js", "apiClient.js"],
  "found_via": "fetch_string",
  "confidence": "high",
  "frequency": 12,
  "is_internal": false
}
```

### Parameter JSON Schema

```json
{
  "name": "user_id",
  "category": "id",
  "frequency": 89,
  "sources": ["js_files", "wayback"],
  "first_seen_in_wayback": "2019-03-15"
}
```

### Source Map JSON Schema

```json
{
  "js_file": "main.bundle.js",
  "js_url": "https://target.com/static/js/main.bundle.js",
  "map_url": "https://target.com/static/js/main.bundle.js.map",
  "source_count": 247,
  "original_files": ["src/api/users/userController.js", ...],
  "high_value_files": ["src/api/internal/debug.ts"],
  "api_related_files": ["src/services/apiClient.js"],
  "implied_endpoints": ["/api/internal/debug", "/api/v2"],
  "implied_params": ["userId", "accessToken"],
  "reveals": "1 sensitive file(s) (src/api/internal/debug.ts); 2 implied endpoint path(s)"
}
```

---

## Parameter Categories

Parameters are automatically categorized:

| Category | Examples |
|----------|---------|
| `auth` | token, access_token, api_key, jwt, csrf, otp |
| `id` | id, user_id, account_id, tenant_id, uuid |
| `flag` | debug, test, admin, force, bypass, preview, internal |
| `pagination` | page, limit, offset, cursor, sort, order |
| `search` | q, query, search, filter, keyword, term |
| `file` | file, upload, image, avatar, document, csv |
| `action` | action, method, mode, view, format, output |
| `webhook` | callback, webhook, redirect, return_url |
| `include` | include, expand, fields, select, embed |

**Flag-category parameters are high-value** for manual testing — these are parameters like `debug=true`, `force=1`, `bypass=admin` that developers add and forget.

---

## Passive Sources

ParamSpider Pro queries the following public sources — all free, no API keys required:

| Source | What It Provides |
|--------|-----------------|
| **Wayback Machine CDX API** | Historical JS file URLs + ALL archived URLs for the domain |
| **CommonCrawl** | Web crawl index for JS files |
| **AlienVault OTX** | Passive DNS / URL data for the domain |
| **URLScan.io** | Browser-based scans that capture loaded JS resources |

---

## Demo

```bash
paramspider scan --target httpbin.org --demo
```

httpbin.org is a free, public HTTP testing service. This demo:
- Crawls httpbin.org and discovers its JS files
- Extracts endpoint patterns from the source
- Queries Wayback Machine for historical httpbin.org URLs
- Builds a wordlist
- Outputs results to `output/httpbin_org/`

---

## Architecture

```
JS Discovery  →  JS Download  →  Endpoint Extraction
      ↓               ↓                   ↓
Passive Sources    Source Maps      Parameter Extraction
      ↓               ↓                   ↓
Wayback Deep    Source Map Parse    Categorization
      ↓               ↓                   ↓
                 Wordlist Generation
                        ↓
              JSON Output + Terminal Report
```

All phases run asynchronously with `aiohttp`. Downloaded JS files are cached locally and only re-parsed if the file changes.

---

## Folder Structure

```
paramspider-pro/
├── setup.py
├── requirements.txt
├── README.md
├── paramspider/
│   ├── cli.py                     # CLI entry point
│   ├── engine.py                  # Orchestration
│   ├── discovery/
│   │   ├── js_discover.py         # Live target crawling
│   │   └── passive_sources.py     # Wayback, CC, OTX, URLScan
│   ├── downloader/
│   │   └── js_downloader.py       # Async downloader with caching
│   ├── parser/
│   │   ├── endpoint_extractor.py  # Endpoint regex patterns
│   │   └── parameter_extractor.py # Parameter regex patterns
│   ├── sourcemap/
│   │   └── sourcemap_parser.py    # Source map discovery + parsing
│   ├── wayback/
│   │   └── wayback_deep.py        # Wayback CDX API deep dive
│   ├── wordlist/
│   │   ├── generator.py           # Wordlist builder
│   │   └── builtin_params.txt     # 500+ common API params
│   └── output/
│       ├── terminal.py            # Rich terminal output
│       └── json_writer.py         # JSON file writer
├── js_cache/                      # Cached JS files (auto-created)
├── wordlists/                     # Generated wordlists (auto-created)
└── output/                        # Scan results (auto-created)
```

---

## Using the Wordlist

The generated wordlist is ready to use with any parameter fuzzer:

```bash
# ffuf — fuzz parameters on a discovered endpoint
ffuf -u "https://target.com/api/v1/users?FUZZ=test" \
     -w wordlists/target.com_params.txt \
     -fs 124  # Filter by baseline response size

# Burp Suite Intruder
# Load wordlists/target.com_params.txt as the payload list
# Set the parameter name position as §§

# wfuzz
wfuzz -c -z file,wordlists/target.com_params.txt \
      "https://target.com/api/v1/users?FUZZ=1"
```

---

## Legal & Ethics

This tool performs **passive reconnaissance only**:
- No attack payloads are sent
- No brute-force or fuzzing is performed
- No authentication bypass is attempted
- All data sources (Wayback, CommonCrawl, OTX, URLScan) are public

Always ensure you have **written authorization** before scanning any target. Use this tool only on:
- Targets you own
- Targets with an active bug bounty program that authorizes reconnaissance
- CTF/lab environments

The authors assume no liability for misuse.

---

## License

MIT License — see LICENSE file.
