"""
Wordlist Generator — Builds a target-specific parameter wordlist.

Merges:
1. Parameters extracted from the target's JS files (highest relevance)
2. Parameters found in Wayback Machine historical URLs
3. Built-in wordlist of 500+ common API parameters

Output: wordlists/<target>_params.txt
"""

from __future__ import annotations

from pathlib import Path


class WordlistGenerator:
    def __init__(
        self,
        target: str,
        output_dir: Path,
        builtin_path: Path,
    ) -> None:
        self.target = target
        self.output_dir = output_dir
        self.builtin_path = builtin_path
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def generate(self, parameters: list[dict]) -> Path:
        """
        Build the wordlist and write it to disk.

        Parameters are already sorted by frequency (descending).
        We emit target-specific params first, then fill in built-ins that
        weren't already discovered.
        """
        output_path = self.output_dir / f"{self.target}_params.txt"

        # Target-specific params (discovered from JS/Wayback)
        target_params = [p["name"] for p in parameters if p.get("name")]

        # Built-in params
        builtin = self._load_builtin()

        # Merge: target params first, then builtin entries not already present
        seen: set[str] = set()
        merged: list[str] = []

        for p in target_params:
            if p not in seen:
                seen.add(p)
                merged.append(p)

        for p in builtin:
            if p not in seen:
                seen.add(p)
                merged.append(p)

        # Write output
        lines = [
            f"# ParamSpider Pro — Target-Specific Wordlist",
            f"# Target: {self.target}",
            f"# Total parameters: {len(merged)}",
            f"# Target-specific (from JS/Wayback): {len(target_params)}",
            f"# Built-in (common API params): {len(merged) - len(target_params)}",
            f"# ─────────────────────────────────────────────",
            f"# Target-specific parameters (sorted by discovery frequency):",
        ]

        for i, p in enumerate(target_params):
            if i == len(target_params):
                break
            lines.append(p)

        lines.append("")
        lines.append("# ─────────────────────────────────────────────")
        lines.append("# Built-in common API parameters:")

        for p in merged[len(target_params):]:
            lines.append(p)

        output_path.write_text("\n".join(lines) + "\n")
        return output_path

    def _load_builtin(self) -> list[str]:
        """Load the built-in parameter list, stripping comments and blanks."""
        if not self.builtin_path.exists():
            return []
        params = []
        for line in self.builtin_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                params.append(line)
        return params
