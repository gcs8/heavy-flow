#!/usr/bin/env python3
"""Fail CI if any pattern from an external private-names list matches tracked files.

The pattern list lives outside the repository so the public tree never contains
the private names or reversible hashes of them. Supply patterns via --patterns,
PRIVATE_NAME_PATTERNS_FILE, or PRIVATE_NAME_PATTERNS (one case-insensitive
regex per line; blank lines and lines starting with '#' are ignored).

Matches are reported by file, line number, and 1-based pattern index only, so
CI logs never reveal the patterns or matched text.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def load_lines(args: argparse.Namespace) -> list[str] | None:
    if args.patterns:
        return Path(args.patterns).read_text(encoding="utf-8").splitlines()
    if file_env := os.environ.get("PRIVATE_NAME_PATTERNS_FILE", "").strip():
        return Path(file_env).read_text(encoding="utf-8").splitlines()
    if raw_env := os.environ.get("PRIVATE_NAME_PATTERNS", ""):
        if raw_env.strip():
            return raw_env.splitlines()
    return None


def compile_patterns(lines: list[str]) -> list[tuple[int, re.Pattern[str]]]:
    compiled: list[tuple[int, re.Pattern[str]]] = []
    for raw in lines:
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        index = len(compiled) + 1
        try:
            compiled.append((index, re.compile(text, re.IGNORECASE)))
        except re.error:
            raise ValueError(f"invalid regex at pattern #{index}") from None
    return compiled


def tracked_files(root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if result.returncode == 0 and result.stdout:
        paths = [root / item.decode("utf-8") for item in result.stdout.split(b"\0") if item]
        return sorted(p for p in paths if p.is_file())
    return sorted(p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)


def scan(root: Path, patterns: list[tuple[int, re.Pattern[str]]]) -> tuple[int, list[str]]:
    files = tracked_files(root)
    hits: list[str] = []
    scanned = 0
    for path in files:
        raw = path.read_bytes()
        if b"\0" in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        rel = path.relative_to(root).as_posix()
        for lineno, line in enumerate(text.splitlines(), 1):
            for index, regex in patterns:
                if regex.search(line):
                    hits.append(f"{rel}:{lineno}: matched pattern #{index}")
    return scanned, hits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check tracked files against an external private-names pattern list.")
    parser.add_argument("--patterns", help="Path to a newline-delimited regex pattern file.")
    parser.add_argument("--require", action="store_true", help="Fail if no pattern list is provided.")
    args = parser.parse_args(argv)

    lines = load_lines(args)
    if lines is None:
        if args.require:
            print("Private name check: FAIL (no pattern list provided)", file=sys.stderr)
            return 1
        print("Private name check: no pattern list configured (nothing checked)")
        return 0

    try:
        patterns = compile_patterns(lines)
    except ValueError as exc:
        print(f"Private name check: FAIL ({exc})", file=sys.stderr)
        return 1

    if not patterns:
        if args.require:
            print("Private name check: FAIL (pattern list is empty)", file=sys.stderr)
            return 1
        print("Private name check: empty pattern list (nothing checked)")
        return 0

    scanned, hits = scan(ROOT, patterns)
    if hits:
        print(f"Private name check: FAIL ({len(hits)} match(es))", file=sys.stderr)
        for hit in hits:
            print("  " + hit, file=sys.stderr)
        return 1
    print(f"Private name check: pass ({len(patterns)} patterns across {scanned} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
