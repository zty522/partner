#!/usr/bin/env python3
"""Generate docs/catalog.yaml from Markdown front matter (public RSI docs).

The public docs tree is the RSI contract surface; catalog is generated, never
hand-written.  Front matter fields: id/title/tier/authority/updated_at/owner/
tags/schema_ref/max_chars.

Usage:
    python tools/build_docs_catalog.py            # write docs/catalog.yaml
    python tools/build_docs_catalog.py --check    # fail when catalog drifts
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS_ROOT = ROOT / "docs"
CATALOG = DOCS_ROOT / "catalog.yaml"
REQUIRED = ("id", "title", "tier", "authority", "updated_at", "owner", "tags")
TIERS = {"L1", "L2", "L3", "L4"}
AUTHORITIES = {"canonical", "current", "reference", "historical"}


class DocsError(ValueError):
    pass


def parse_front_matter(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise DocsError(f"{path.relative_to(ROOT)}: missing YAML front matter")
    try:
        _, front, _body = text.split("---\n", 2)
    except ValueError as exc:
        raise DocsError(f"{path.relative_to(ROOT)}: unterminated front matter") from exc
    try:
        data = yaml.safe_load(front) or {}
    except yaml.YAMLError as exc:
        raise DocsError(f"{path.relative_to(ROOT)}: invalid YAML front matter: {exc}") from exc
    if not isinstance(data, dict):
        raise DocsError(f"{path.relative_to(ROOT)}: front matter must be an object")
    missing = [key for key in REQUIRED if not data.get(key)]
    if missing:
        raise DocsError(f"{path.relative_to(ROOT)}: missing front matter fields {missing}")
    if data["tier"] not in TIERS:
        raise DocsError(f"{path.relative_to(ROOT)}: invalid tier {data['tier']!r}")
    if data["authority"] not in AUTHORITIES:
        raise DocsError(f"{path.relative_to(ROOT)}: invalid authority {data['authority']!r}")
    if not isinstance(data.get("tags"), list) or not data["tags"]:
        raise DocsError(f"{path.relative_to(ROOT)}: tags must be a non-empty list")
    data["_path"] = path.relative_to(ROOT).as_posix()
    data["_chars"] = len(text)
    return data


def scan_documents() -> List[Dict[str, Any]]:
    documents: List[Dict[str, Any]] = []
    for path in sorted(DOCS_ROOT.rglob("*.md")):
        if path.name.startswith("."):
            continue
        # Governed RSI knowledge entries use their own schema (source/evaluation/
        # version) and are indexed by docs/rsi/knowledge/index.json, not by the
        # contract catalog.  Only the knowledge README belongs to the catalog.
        if path.parent.name == "knowledge" and path.name != "README.md":
            continue
        documents.append(parse_front_matter(path))
    if not documents:
        raise DocsError("no public documents found under docs/")
    return documents


def build_catalog(documents: List[Dict[str, Any]]) -> Dict[str, Any]:
    ids = [str(doc["id"]) for doc in documents]
    duplicates = sorted({value for value in ids if ids.count(value) > 1})
    if duplicates:
        raise DocsError(f"duplicate document ids: {duplicates}")
    updated_at = max(str(doc["updated_at"]) for doc in documents) if documents else ""
    rows = []
    for doc in sorted(documents, key=lambda item: (str(item["tier"]), str(item["_path"]))):
        row = {
            "id": str(doc["id"]),
            "path": str(doc["_path"]),
            "title": str(doc["title"]),
            "tier": str(doc["tier"]),
            "authority": str(doc["authority"]),
            "tags": [str(tag) for tag in doc["tags"]],
            "updated_at": str(doc["updated_at"]),
            "owner": str(doc["owner"]),
            "schema_ref": str(doc.get("schema_ref") or ""),
            "max_chars": int(doc.get("max_chars") or 40000),
            "chars": int(doc["_chars"]),
        }
        rows.append(row)
    return {
        "version": 1,
        "updated_at": updated_at,
        "authority_order": ["canonical", "current", "reference", "historical"],
        "tiers": {
            "L1": "RSI invariants and interfaces",
            "L2": "RSI protocols, evolution, evidence",
            "L3": "generated reference",
            "L4": "historical/archived (never loaded by default)",
        },
        "documents": rows,
    }


def render_catalog(catalog: Dict[str, Any]) -> str:
    return yaml.safe_dump(catalog, allow_unicode=True, sort_keys=False, width=100)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail instead of writing")
    args = parser.parse_args()
    try:
        documents = scan_documents()
        catalog = build_catalog(documents)
        rendered = render_catalog(catalog)
    except DocsError as exc:
        print(f"docs catalog error: {exc}", file=sys.stderr)
        return 1
    if args.check:
        current = CATALOG.read_text(encoding="utf-8") if CATALOG.is_file() else ""
        if current != rendered:
            print("docs/catalog.yaml is stale: run python tools/build_docs_catalog.py",
                  file=sys.stderr)
            return 1
        print(f"docs catalog up to date ({len(documents)} documents)")
        return 0
    CATALOG.write_text(rendered, encoding="utf-8")
    print(f"wrote {CATALOG.relative_to(ROOT)} ({len(documents)} documents)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
