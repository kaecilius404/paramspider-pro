"""
ParamSpider Pro — CLI Entry Point

Commands:
  scan      Full passive reconnaissance scan
  wordlist  Generate target-specific wordlist only
  analyze   JS analysis only (no Wayback)
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import click
from rich.console import Console

from .engine import ParamSpiderEngine, ScanConfig
from .output.terminal import TerminalReporter
from .output.json_writer import JSONWriter


_console = Console()


def _resolve_output(output: str | None, target: str) -> Path:
    if output:
        return Path(output)
    return Path("output") / target.replace(".", "_")


@click.group()
@click.version_option("1.0.0", prog_name="ParamSpider Pro")
def main() -> None:
    """
    ParamSpider Pro — Passive reconnaissance and attack surface mapping.

    Discovers hidden API endpoints and parameters from JavaScript files,
    source maps, and web archives. Zero attack traffic.
    """


@main.command()
@click.option("--target", "-t", required=True, help="Target domain (e.g., example.com)")
@click.option("--output", "-o", default=None, help="Output directory (default: output/<target>)")
@click.option("--depth", "-d", default=1, type=int, show_default=True, help="JS crawl depth")
@click.option("--deep", is_flag=True, help="Deep mode: depth=2, full Wayback dive (100k URLs)")
@click.option("--quick", is_flag=True, help="Quick mode: live JS only, skip Wayback/passive")
@click.option("--verbose", "-v", is_flag=True, help="Verbose output")
@click.option("--demo", is_flag=True, help="Demo mode: run against httpbin.org")
@click.option("--delay", default=0.1, type=float, show_default=True, help="Delay between requests (seconds)")
@click.option("--concurrent", default=20, type=int, show_default=True, help="Max concurrent connections")
def scan(
    target: str,
    output: str | None,
    depth: int,
    deep: bool,
    quick: bool,
    verbose: bool,
    demo: bool,
    delay: float,
    concurrent: int,
) -> None:
    """Full passive reconnaissance scan."""

    if demo:
        target = "httpbin.org"
        _console.print("[bold yellow]Demo mode: scanning httpbin.org[/bold yellow]")

    # Strip protocol if accidentally included
    target = target.replace("https://", "").replace("http://", "").rstrip("/")

    output_dir = _resolve_output(output, target)
    cache_dir = Path("js_cache")
    wordlists_dir = Path("wordlists")

    if deep:
        depth = max(depth, 2)

    config = ScanConfig(
        target=target,
        output_dir=output_dir,
        cache_dir=cache_dir,
        wordlists_dir=wordlists_dir,
        depth=depth,
        deep=deep,
        quick=quick,
        verbose=verbose,
        demo=demo,
        delay=delay,
        max_concurrent=concurrent,
    )

    reporter = TerminalReporter(target=target, verbose=verbose)
    reporter.banner()

    async def _run() -> None:
        engine = ParamSpiderEngine(config=config, reporter=reporter)
        results = await engine.run()

        # Write JSON output
        writer = JSONWriter(output_dir=output_dir)
        written = writer.write_all(results)

        results.stats["output_dir"] = str(output_dir)

        # Print final terminal report
        reporter.print_final_report(results)

        _console.print(
            f"\n[bold green]Done.[/bold green] Results saved to "
            f"[cyan]{output_dir}/[/cyan]\n"
        )

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        _console.print("\n[yellow]Interrupted.[/yellow]")
        sys.exit(1)
    except Exception as exc:
        _console.print(f"\n[red]Fatal error: {exc}[/red]")
        if verbose:
            import traceback
            traceback.print_exc()
        sys.exit(1)


@main.command()
@click.option("--target", "-t", required=True, help="Target domain")
@click.option("--output", "-o", default=None, help="Output directory")
@click.option("--verbose", "-v", is_flag=True)
def analyze(target: str, output: str | None, verbose: bool) -> None:
    """JavaScript analysis only — no Wayback Machine queries."""

    target = target.replace("https://", "").replace("http://", "").rstrip("/")
    output_dir = _resolve_output(output, target)

    config = ScanConfig(
        target=target,
        output_dir=output_dir,
        cache_dir=Path("js_cache"),
        wordlists_dir=Path("wordlists"),
        quick=True,  # Skip Wayback
        verbose=verbose,
    )

    reporter = TerminalReporter(target=target, verbose=verbose)
    reporter.banner()

    async def _run() -> None:
        engine = ParamSpiderEngine(config=config, reporter=reporter)
        results = await engine.run()
        writer = JSONWriter(output_dir=output_dir)
        writer.write_all(results)
        results.stats["output_dir"] = str(output_dir)
        reporter.print_final_report(results)

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        _console.print("\n[yellow]Interrupted.[/yellow]")


@main.command()
@click.option("--target", "-t", required=True, help="Target domain")
@click.option("--output", "-o", default=None, help="Output path for wordlist file")
@click.option("--verbose", "-v", is_flag=True)
def wordlist(target: str, output: str | None, verbose: bool) -> None:
    """Generate a target-specific parameter wordlist from Wayback data only."""
    from .wordlist.generator import WordlistGenerator
    from .wayback.wayback_deep import WaybackDeep
    import aiohttp

    target = target.replace("https://", "").replace("http://", "").rstrip("/")
    out_dir = Path(output).parent if output else Path("wordlists")
    out_dir.mkdir(parents=True, exist_ok=True)

    reporter = TerminalReporter(target=target, verbose=verbose)
    reporter.banner()

    async def _run() -> None:
        reporter.phase("Wayback Parameter Discovery")
        connector = aiohttp.TCPConnector(limit=10, ssl=False)
        async with aiohttp.ClientSession(connector=connector) as session:
            wb = WaybackDeep(target, session, delay=0.1, verbose=verbose)
            _, wb_params = await wb.dive()
        reporter.success(f"Found {len(wb_params)} parameters from Wayback")

        reporter.phase("Wordlist Generation")
        builtin_path = Path(__file__).parent / "wordlist" / "builtin_params.txt"
        wl_gen = WordlistGenerator(
            target=target,
            output_dir=out_dir,
            builtin_path=builtin_path,
        )
        wl_path = wl_gen.generate(wb_params)
        wl_size = len(open(wl_path).readlines())
        reporter.success(f"Wordlist written: {wl_path} ({wl_size} params)")

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        _console.print("\n[yellow]Interrupted.[/yellow]")


if __name__ == "__main__":
    main()
