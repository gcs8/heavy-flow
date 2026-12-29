#!/usr/bin/env python3
"""Fail if any setting from app/store.py, app/config.py, or compose.yaml is missing from docs/settings.md."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.store import DEFAULTS  # noqa: E402


def expected_from_store() -> tuple[set[str], set[str]]:
    keys = set(DEFAULTS)
    variables = {"HEAVY_FLOW_" + key.replace(".", "__").upper() for key in keys}
    store_src = (ROOT / "app" / "store.py").read_text(encoding="utf-8")
    variables.update(re.findall(r'"(HEAVY_FLOW_[A-Z0-9_]+)"', store_src))
    return keys, variables


def expected_from_config() -> set[str]:
    text = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    return set(re.findall(r'"((?:HEAVY_FLOW_|CLICKHOUSE_)[A-Z0-9_]+)"', text))


def expected_from_compose() -> set[str]:
    text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    variables = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", text))
    variables.update(re.findall(r"^\s+((?:HF_|HEAVY_FLOW_|CLICKHOUSE_)[A-Z0-9_]+):", text, re.M))
    return variables


def documented_defaults(doc: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for match in re.finditer(r"^\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`", doc, re.M):
        found[match.group(1)] = match.group(3)
    return found


def check(doc_path: Path) -> list[str]:
    doc = doc_path.read_text(encoding="utf-8")
    tokens = set(re.findall(r"`([^`\n]+)`", doc))

    keys, store_vars = expected_from_store()
    config_vars = expected_from_config()
    compose_vars = expected_from_compose()
    all_vars = store_vars | config_vars | compose_vars

    errors: list[str] = []
    install = (ROOT / "docs/install.md").read_text(encoding="utf-8")
    command = install.split("## Upgrade\n", 1)[1].split("```sh\n", 1)[1].split("\n```", 1)[0]
    admin = (ROOT / "app/static/js/admin/system.js").read_text(encoding="utf-8")
    if f"`{command}`" not in admin:
        errors.append("Use the exact docs/install.md upgrade command in Admin.")
    missing_keys = sorted(k for k in keys if k not in tokens)
    missing_vars = sorted(v for v in all_vars if v not in tokens)
    if missing_keys:
        errors.append("Missing managed setting keys: " + ", ".join(missing_keys))
    if missing_vars:
        errors.append("Missing environment variables: " + ", ".join(missing_vars))

    doc_defaults = documented_defaults(doc)
    wrong_defaults = []
    for key, value in DEFAULTS.items():
        expected = json.dumps(value)
        got = doc_defaults.get(key)
        if got != expected:
            wrong_defaults.append(f"{key} (expected {expected}, got {got!r})")
    if wrong_defaults:
        errors.append("Mismatched defaults: " + ", ".join(wrong_defaults))
    return errors


def main() -> int:
    doc_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "settings.md"
    errors = check(doc_path)
    if errors:
        for line in errors:
            print(line, file=sys.stderr)
        return 1
    keys, store_vars = expected_from_store()
    all_vars = store_vars | expected_from_config() | expected_from_compose()
    print(f"ok: {len(keys)} managed settings and {len(all_vars)} environment variables verified in {doc_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
