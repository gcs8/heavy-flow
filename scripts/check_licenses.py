#!/usr/bin/env python3
"""Fail CI if any runtime package in requirements.lock has an unknown or copyleft license."""

import ast
import importlib.metadata as md
import re
import sys

from dependency_locks import ROOT, parse_lock

ALLOWED = frozenset({
    "0BSD", "Apache-2.0", "BSD", "BSD-2-Clause", "BSD-3-Clause",
    "CC0-1.0", "ISC", "MIT", "MIT-0", "PSF-2.0", "Unlicense", "Zlib",
})
CLASSIFIERS = {
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: BSD License": "BSD",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "License :: OSI Approved :: zlib/libpng License": "Zlib",
    "License :: Public Domain": "Unlicense",
}
TOKENS = re.compile(r"\(|\)|\bAND\b|\bOR\b|[A-Za-z0-9.+-]+")


def allowed_expr(expr: str) -> bool:
    tokens = TOKENS.findall(expr)
    if not tokens or "".join(tokens) != re.sub(r"\s+", "", expr):
        return False
    py = " ".join({"AND": "and", "OR": "or", "(": "(", ")": ")"}.get(t, str(t in ALLOWED)) for t in tokens)

    def evaluate(node: ast.AST) -> bool:
        if isinstance(node, ast.Constant) and isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.BoolOp):
            vals = [evaluate(v) for v in node.values]
            return all(vals) if isinstance(node.op, ast.And) else any(vals)
        raise ValueError

    try:
        return evaluate(ast.parse(py, mode="eval").body)
    except (SyntaxError, ValueError):
        return False


def package_license(dist: md.Distribution) -> str:
    if expr := (dist.metadata.get("License-Expression") or "").strip():
        return expr
    clfs = [c.strip() for c in (dist.metadata.get_all("Classifier") or []) if c.strip().startswith("License ::")]
    if clfs:
        return " AND ".join(CLASSIFIERS.get(c, f"UNKNOWN({c})") for c in clfs)
    raw = (dist.metadata.get("License") or "").strip()
    return raw if raw and "\n" not in raw and raw.upper() != "UNKNOWN" else ""


def main() -> int:
    pkgs = sorted(parse_lock((ROOT / "requirements.lock").read_text(encoding="utf-8")))
    errors = []
    for pkg in pkgs:
        try:
            dist = md.distribution(pkg)
        except md.PackageNotFoundError:
            errors.append(f"{pkg}: not installed")
            continue
        expr = package_license(dist)
        if not expr or not allowed_expr(expr):
            errors.append(f"{pkg}=={dist.version}: disallowed or unknown license {expr!r}")
    if errors:
        print("Dependency license check: FAIL\n  - " + "\n  - ".join(errors), file=sys.stderr)
        return 1
    print(f"Dependency license check: pass ({len(pkgs)} runtime packages)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
