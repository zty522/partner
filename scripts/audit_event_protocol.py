#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P5 Event protocol health audit (report-only by default).

For every builtin ``EventDefinition`` from :func:`partner.events.builtin_definitions`
this audit reports, with explainable heuristics:

* ``producer``          — an active Event Flow node references the event type, or
                          partner source emits it (``event_type=`` kwarg, dispatch /
                          ledger / candidate literals);
* ``consumer``          — the registered handler is callable and the event is in the
                          frozen canonical catalog;
* ``schema``            — EventDefinition input/output schema, the frozen contract
                          (``scripts/frozen_contracts.json``), or a schema-named doc;
* ``documentation``     — the exact event type or a ``<series>.*`` wildcard is
                          documented under ``docs/`` or ``docs-local/evidence/``;
* ``payload_fields``    — ``event_id`` / ``correlation_id`` / ``actor`` / ``version``
                          evidence from the EventEnvelope, handler AST, definition
                          schema/docs (the envelope provides the first two and
                          ``schema_version``/``catalog_version``; it has no ``actor``);
* ``idempotency``       — declared ``idempotent`` plus ``event_id`` / idempotent /
                          dedup / replay evidence in the handler or tests;
* ``direct_state_write`` — heuristic AST scan: a handler writes files directly
                          (``open(..., 'w')``, ``write_text``, ``json.dump``, ...)
                          without an audit/emit call in the handler body.

The new protocol-evolve-v2 surface is the ``review.*`` / ``review_`` series.  It
is reported as ``pending_p2`` while absent; ``--strict`` then exits 2.  Once
present, ``--strict`` exits 0 only when the new series has zero gaps and exits 1
otherwise.  Old event gaps are always reported honestly and never fail the
default (report-only) run.

Usage::

    python scripts/audit_event_protocol.py                # write JSON+MD to evidence dir
    python scripts/audit_event_protocol.py --json         # print JSON report to stdout
    python scripts/audit_event_protocol.py --strict       # zero-gap gate for review.*
    python scripts/audit_event_protocol.py --out-dir /tmp/p5 --no-write
"""
from __future__ import annotations

import argparse
import ast
import inspect
import json
import re
import sys
import textwrap
from pathlib import Path
from typing import Any, Iterable

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_VERSION = 1
AUDIT_NAME = "event_protocol"
EVIDENCE_DIR_REL = "docs-local/evidence/20261216-protocol-evolve-v2"
REPORT_JSON_NAME = "audit-event-protocol.json"
REPORT_MD_NAME = "audit-event-protocol.md"

NEW_SERIES_PREFIXES = ("review.", "review_")
NEW_SERIES_NAME = "review"

# Functions that emit an Event type.  ``EventDefinition`` / ``Node`` / ``FlowNode``
# construct definitions/flows and are deliberately NOT emission call sites.
EMIT_FUNCS = {
    "_run_event", "run_event", "dispatch_event", "dispatch", "_emit", "emit",
    "emit_event", "create_event", "enqueue_event", "append_event",
    "record_event", "run_review_event", "fire_event",
}
FLOW_CONSTRUCTORS = {"EventDefinition", "Node", "FlowNode", "Flow"}

# Idempotency / dedup evidence tokens (case-insensitive) searched in handler
# source and in tests that reference the event type.
IDEMPOTENCY_TOKENS = (
    "idempot", "dedup", "event_id", "already", "duplicate", "exactly once",
    "replay", "skip_if", "seen",
)

# Calls/dicts that show the handler records an audit/event instead of silently
# mutating state on its own.
EMISSION_TOKENS = (
    "append_event", "append_audit", "record_event", "record_audit", "emit_event",
    "dispatch", "_run_event", "run_event", "EventLedger", "ledger.create",
    "next_event_candidates", "event_type",
)

FILEISH_NAMES = {"f", "fh", "fp", "handle", "file", "out", "stream", "writer", "w"}
WRITE_ATTRS = {"write_text", "write_bytes", "touch", "unlink", "truncate"}
OS_WRITE_ATTRS = {"replace", "remove", "unlink", "rename", "rmtree", "copy",
                  "copy2", "copyfile", "move"}
DUMP_ATTRS = {"dump", "safe_dump", "dump_all"}

DOC_CORPUS_EXCLUDE = re.compile(
    r"(?:^|/)(?:audit-(?:event|api|frontend)-protocol\.(?:md|json)|P5\.md)$"
)


# ---------------------------------------------------------------------------
# small utilities
# ---------------------------------------------------------------------------

def _rel(path: str | Path, root: Path) -> str:
    try:
        return Path(path).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path).as_posix()


def _iter_files(root: Path, subdir: str, suffix: str) -> list[Path]:
    base = root / subdir
    if not base.is_dir():
        return []
    return sorted(p for p in base.rglob("*" + suffix) if p.is_file())


_TEXT_CACHE: dict[tuple[str, int, int], str] = {}
_AST_CACHE: dict[tuple[str, int, int], ast.AST | None] = {}


def _cache_key(path: Path) -> tuple[str, int, int]:
    try:
        st = path.stat()
        return (str(path), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (str(path), 0, 0)


def _read_text(path: Path) -> str:
    key = _cache_key(path)
    cached = _TEXT_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        value = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        value = ""
    _TEXT_CACHE[key] = value
    return value


def _parse_python(path: Path) -> ast.AST | None:
    key = _cache_key(path)
    if key in _AST_CACHE:
        return _AST_CACHE[key]
    text = _read_text(path)
    try:
        tree: ast.AST | None = ast.parse(text)
    except SyntaxError:
        tree = None
    _AST_CACHE[key] = tree
    return tree


def _name_regex(names: Iterable[str]) -> re.Pattern[str]:
    ordered = sorted(set(names), key=lambda n: (-len(n), n))
    return re.compile("|".join(re.escape(n) for n in ordered)) if ordered else re.compile(r"(?!x)x")


def _line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, max(0, offset)) + 1


def _dedupe_sorted(rows: Iterable[dict[str, Any]], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        key = tuple(row.get(k) for k in keys)
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return sorted(out, key=lambda r: tuple(str(r.get(k, "")) for k in keys))


def _first_refs(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    return rows[:limit]


def is_new_surface_event(name: str, series: str = "") -> bool:
    """True for the protocol-evolve-v2 review event surface."""
    name = str(name or "")
    series = str(series or "")
    return name.startswith(NEW_SERIES_PREFIXES) or series == NEW_SERIES_NAME


def _new_surface_label(name: str, series: str = "") -> str:
    return "review" if is_new_surface_event(name, series) else "legacy"


# ---------------------------------------------------------------------------
# partner scans
# ---------------------------------------------------------------------------

def load_builtin_definitions() -> list[Any]:
    """Builtin EventDefinitions, sorted by name (deterministic)."""
    from partner.events import builtin_definitions

    defs = list(builtin_definitions())
    return sorted(defs, key=lambda d: d.name)


def _collect_flow_refs(root: Path) -> dict[str, list[dict[str, Any]]]:
    from partner.event_flows.loader import load_flow_definitions

    active, versions = load_flow_definitions()
    out: dict[str, list[dict[str, Any]]] = {}
    for (flow_name, _version), definition in sorted(versions.items()):
        is_active = bool(
            flow_name in active and active[flow_name].version == definition.version
        )
        for node in definition.nodes:
            out.setdefault(node.event_type, []).append({
                "flow": definition.name,
                "version": definition.version,
                "active": is_active,
                "node_id": node.node_id,
            })
    return out


def _collect_builder_refs(root: Path, names: set[str], name_re: re.Pattern[str]) -> dict[str, list[dict[str, Any]]]:
    """String literals in ``partner/event_flows/*.py`` (Python authoring path)."""
    out: dict[str, list[dict[str, Any]]] = {}
    base = root / "partner" / "event_flows"
    if not base.is_dir():
        return out
    for path in sorted(base.rglob("*.py")):
        text = _read_text(path)
        if not name_re.search(text):
            continue
        tree = _parse_python(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in names:
                out.setdefault(node.value, []).append({
                    "file": _rel(path, root),
                    "line": node.lineno,
                    "kind": "flow_builder_literal",
                })
    return out


def _handler_file(defn: Any, root: Path) -> str:
    try:
        path = inspect.getsourcefile(defn.handler)
    except (TypeError, OSError):
        path = None
    if not path:
        module = sys.modules.get(getattr(defn.handler, "__module__", ""))
        path = getattr(module, "__file__", None)
    return _rel(path, root) if path else ""


def _collect_source_refs(
    root: Path, defs: list[Any], name_re: re.Pattern[str]
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Return ``(emit_refs, other_refs)`` for every event name.

    ``emit_refs`` are runtime emission patterns (``event_type=`` kwarg, dispatch /
    ledger calls, ``next_event_candidates``-style dicts).  ``other_refs`` are any
    other string-literal references outside the handler's own module (display
    labels, context lists, validation tables) and are NOT treated as producers.
    """
    by_name = {d.name: d for d in defs}
    names = set(by_name)
    handler_files = {name: _handler_file(d, root) for name, d in by_name.items()}
    emit_refs: dict[str, list[dict[str, Any]]] = {}
    other_refs: dict[str, list[dict[str, Any]]] = {}
    partner = root / "partner"
    if not partner.is_dir():
        return emit_refs, other_refs
    for path in sorted(partner.rglob("*.py")):
        rel = _rel(path, root)
        if rel.startswith("partner/event_flows/"):
            continue  # counted as flow builder / flow definition refs
        text = _read_text(path)
        if not name_re.search(text):
            continue  # fast path: no event-name literal in this file
        tree = _parse_python(path)
        if tree is None:
            continue
        emit_sites: set[tuple[int, str]] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                fname = (
                    func.id if isinstance(func, ast.Name)
                    else func.attr if isinstance(func, ast.Attribute)
                    else ""
                )
                if fname in FLOW_CONSTRUCTORS:
                    continue
                candidates: list[tuple[str, int, str]] = []
                for kw in node.keywords:
                    if kw.arg == "event_type" and isinstance(kw.value, ast.Constant) \
                            and isinstance(kw.value.value, str):
                        candidates.append((kw.value.value, kw.value.lineno, "event_type_kwarg"))
                if fname in EMIT_FUNCS:
                    for arg in node.args[:1]:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            candidates.append((arg.value, arg.lineno, "emit_call"))
                if fname == "create" and isinstance(func, ast.Attribute):
                    for arg in node.args[:1]:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            candidates.append((arg.value, arg.lineno, "ledger_create"))
                for name, line, kind in candidates:
                    if name not in names:
                        continue
                    emit_sites.add((line, name))
                    emit_refs.setdefault(name, []).append({
                        "file": rel, "line": line, "kind": kind,
                    })
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                name = node.value
                if name not in names:
                    continue
                if (node.lineno, name) in emit_sites:
                    continue
                if handler_files.get(name) == rel:
                    continue
                other_refs.setdefault(name, []).append({
                    "file": rel, "line": node.lineno, "kind": "source_literal_ref",
                })
    return emit_refs, other_refs


def _build_docs_corpus(root: Path) -> list[tuple[str, str]]:
    corpus: list[tuple[str, str]] = []
    for sub in ("docs", "docs-local/evidence"):
        for path in _iter_files(root, sub, ".md"):
            rel = _rel(path, root)
            if DOC_CORPUS_EXCLUDE.search(rel):
                continue
            corpus.append((rel, _read_text(path)))
    return sorted(corpus, key=lambda item: item[0])


def _collect_docs(
    root: Path, defs: list[Any], name_re: re.Pattern[str]
) -> tuple[list[tuple[str, str]], dict[str, dict[str, Any]]]:
    """Index docs once per run: event literals and '<series>.*' wildcards."""
    corpus = _build_docs_corpus(root)
    literal: dict[str, list[dict[str, Any]]] = {}
    for rel, text in corpus:
        seen_names: set[str] = set()
        for match in name_re.finditer(text):
            name = match.group(0)
            if name in seen_names:
                continue
            seen_names.add(name)
            literal.setdefault(name, []).append({
                "file": rel,
                "line": _line_number(text, match.start()),
            })
    series_set = sorted({str(getattr(d, "series", "") or d.name.split(".", 1)[0]) for d in defs})
    wildcard: dict[str, list[dict[str, Any]]] = {}
    for series in series_set:
        token = f"{series}.*"
        for rel, text in corpus:
            if token not in text:
                continue
            offset = text.find(token)
            wildcard.setdefault(series, []).append({
                "file": rel,
                "line": _line_number(text, offset),
            })
    out: dict[str, dict[str, Any]] = {}
    for defn in defs:
        series = str(getattr(defn, "series", "") or defn.name.split(".", 1)[0])
        lit_refs_all = sorted(literal.get(defn.name, []), key=lambda r: (r["file"], r["line"]))
        wild_refs_all = sorted(wildcard.get(series, []), key=lambda r: (r["file"], r["line"]))
        out[defn.name] = {
            "literal_count": len(lit_refs_all),
            "literal_refs": lit_refs_all[:5],
            "series_wildcard": f"{series}.*",
            "wildcard_count": len(wild_refs_all),
            "wildcard_refs": wild_refs_all[:5],
            "_literal_all": lit_refs_all,
            "_wildcard_all": wild_refs_all,
        }
    return corpus, out


def _collect_tests(root: Path, name_re: re.Pattern[str]) -> tuple[list[tuple[str, str]], dict[str, list[tuple[str, int]]]]:
    """Read tests once and map event names -> [(file, first line)]."""
    corpus = [(_rel(p, root), _read_text(p)) for p in _iter_files(root, "tests", ".py")]
    index: dict[str, list[tuple[str, int]]] = {}
    for rel, text in corpus:
        if not name_re.search(text):
            continue
        first: dict[str, int] = {}
        for match in name_re.finditer(text):
            name = match.group(0)
            if name not in first:
                first[name] = _line_number(text, match.start())
        for name, line in first.items():
            index.setdefault(name, []).append((rel, line))
    return corpus, index


# ---------------------------------------------------------------------------
# handler AST analysis
# ---------------------------------------------------------------------------

def _function_ast_from_source(source: str, first_line: int) -> tuple[ast.AST, str]:
    snippet = textwrap.dedent("".join(source))
    tree = ast.parse(snippet)
    return tree.body[0], snippet


def _handler_ast(defn: Any, root: Path) -> dict[str, Any]:
    """Locate the handler function and same-module helpers it calls."""
    try:
        source, first_line = inspect.getsourcelines(defn.handler)
    except (OSError, TypeError):
        return {"ok": False, "reason": "source_unavailable"}
    handler_node, handler_src = _function_ast_from_source(source, first_line)
    file_rel = _handler_file(defn, root)
    helper_defs: list[dict[str, Any]] = []
    helper_names: set[str] = set()
    helper_sources: list[str] = []
    # Same-module helpers: follow calls to module-level functions reachable from
    # the handler (depth <= 2, skip the handler's own name).  Closures defined
    # inside the handler body are already covered by the handler AST walk.
    module_tree = _parse_python(root / file_rel)
    if module_tree is not None:
        module_funcs: dict[str, list[ast.AST]] = {}
        for node in module_tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                module_funcs.setdefault(node.name, []).append(node)
        handler_name = getattr(defn.handler, "__name__", "")
        # discover callees from handler AST directly (bounded fan-out)
        queue: list[ast.AST] = [handler_node]
        depth = 0
        seen_names: set[str] = {handler_name}
        while queue and depth <= 2 and len(helper_defs) < 12:
            next_queue: list[ast.AST] = []
            for fn_node in queue:
                for node in ast.walk(fn_node):
                    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                        continue
                    callee = node.func.id
                    if callee in seen_names:
                        continue
                    candidates = module_funcs.get(callee)
                    if not candidates or len(candidates) != 1:
                        continue
                    if len(helper_defs) >= 12:
                        break
                    fn = candidates[0]
                    seen_names.add(callee)
                    helper_names.add(callee)
                    helper_defs.append({"name": callee, "node": fn})
                    next_queue.append(fn)
            queue = next_queue
            depth += 1
        for helper in helper_defs:
            helper_sources.append(ast.unparse(helper["node"]))
    return {
        "ok": True,
        "file": file_rel,
        "first_line": first_line,
        "handler_node": handler_node,
        "handler_source": handler_src,
        "handler_name": getattr(defn.handler, "__name__", ""),
        "helpers": helper_defs,
        "helper_sources": helper_sources,
    }


def _call_name(node: ast.Call) -> tuple[str, str]:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id, ""
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else ""
        return func.attr, owner
    return "", ""


def _find_writes_in_node(
    node: ast.AST, source: str, file_rel: str, first_line: int
) -> list[dict[str, Any]]:
    writes: list[dict[str, Any]] = []
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        fname, owner = _call_name(sub)
        kind = ""
        if fname == "open":
            mode = ""
            if len(sub.args) >= 2 and isinstance(sub.args[1], ast.Constant) \
                    and isinstance(sub.args[1].value, str):
                mode = sub.args[1].value
            for kw in sub.keywords:
                if kw.arg == "mode" and isinstance(kw.value, ast.Constant) \
                        and isinstance(kw.value.value, str):
                    mode = kw.value.value
            if any(ch in mode for ch in "wax+"):
                kind = f"open(mode={mode!r})"
        elif fname in WRITE_ATTRS:
            kind = f".{fname}()"
        elif owner in {"os", "shutil"} and fname in OS_WRITE_ATTRS:
            kind = f"{owner}.{fname}()"
        elif owner in {"json", "pickle", "yaml"} and fname in DUMP_ATTRS:
            kind = f"{owner}.{fname}()"
        elif fname == "write" and owner in FILEISH_NAMES:
            kind = ".write()"
        if not kind:
            continue
        target = ""
        if sub.args and isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str):
            target = sub.args[0].value
        if not target:
            try:
                target = ast.unparse(sub)
            except Exception:  # noqa: BLE001 - best-effort diagnostic snippet
                target = kind
        line = first_line + getattr(sub, "lineno", 1) - 1
        writes.append({
            "file": file_rel,
            "line": line,
            "call": kind,
            "target": target[:120],
            "target_kind": "literal" if (sub.args and isinstance(sub.args[0], ast.Constant) and isinstance(sub.args[0].value, str)) else "expression",
        })
    return writes


def _handler_analysis(defn: Any, root: Path) -> dict[str, Any]:
    info = _handler_ast(defn, root)
    if not info.get("ok"):
        return {
            "ok": False,
            "writes": [],
            "emission_evidence": False,
            "handler_source": "",
            "helper_sources": [],
        }
    file_rel = info["file"]
    writes = _find_writes_in_node(info["handler_node"], info["handler_source"], file_rel, info["first_line"])
    module_source = _read_text(root / file_rel)
    for helper in info["helpers"]:
        writes.extend(_find_writes_in_node(helper["node"], module_source, file_rel, 1))
    writes = _dedupe_sorted(writes, ("file", "line", "call", "target"))
    combined = "\n".join([info["handler_source"], *info["helper_sources"]])
    emission = any(token in combined for token in EMISSION_TOKENS)
    return {
        "ok": True,
        "file": file_rel,
        "first_line": info["first_line"],
        "handler_source": info["handler_source"],
        "helper_sources": info["helper_sources"],
        "handler_name": info["handler_name"],
        "helper_names": sorted(h["name"] for h in info["helpers"]),
        "writes": writes,
        "emission_evidence": emission,
    }


# ---------------------------------------------------------------------------
# per-event checks
# ---------------------------------------------------------------------------

_FIELD_PATTERNS = {
    "event_id": re.compile(r"\bevent_id\b"),
    "correlation_id": re.compile(r"\bcorrelation_id\b"),
    "actor": re.compile(r"\bactor\b"),
    "version": re.compile(r"\b(?:version|event_version|schema_version|catalog_version|definition_version)\b"),
}
_PAYLOAD_FIELDS = ("event_id", "correlation_id", "actor", "version")


def _envelope_support() -> dict[str, Any]:
    try:
        from partner.event_fabric.models import EventEnvelope

        fields = set(EventEnvelope.__dataclass_fields__)
    except Exception:  # noqa: BLE001 - report the failure instead of crashing
        fields = set()
    return {
        "fields": sorted(fields),
        "event_id": "event_id" in fields,
        "correlation_id": "correlation_id" in fields,
        "actor": "actor" in fields,
        "version": bool({"schema_version", "catalog_version"} & fields),
        "version_fields": sorted({"schema_version", "catalog_version"} & fields),
    }


def _token_refs(
    text: str, file_rel: str, first_line: int, pattern: re.Pattern[str],
    *, limit: int = 3,
) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if pattern.search(line):
            refs.append({"file": file_rel, "line": first_line + lineno - 1, "token": pattern.pattern})
            if len(refs) >= limit:
                break
    return refs


def _payload_fields(
    defn: Any,
    handler: dict[str, Any],
    docs_hits: list[tuple[str, str]],
    envelope: dict[str, Any],
) -> dict[str, Any]:
    handler_file = handler.get("file", "")
    handler_sources = [handler.get("handler_source", ""), *handler.get("helper_sources", [])]
    handler_text = "\n".join(handler_sources)
    definition_text = " ".join([
        str(getattr(defn, "description", "") or ""),
        " ".join(str(x) for x in (getattr(defn, "evidence_contract", ()) or ())),
        " ".join(str(x) for x in (getattr(defn, "preconditions", ()) or ())),
        " ".join(str(x) for x in (getattr(defn, "postconditions", ()) or ())),
        json.dumps(getattr(defn, "input_schema", {}) or {}, ensure_ascii=False, sort_keys=True),
        json.dumps(getattr(defn, "output_schema", {}) or {}, ensure_ascii=False, sort_keys=True),
    ])
    files: dict[str, Any] = {}
    for field in _PAYLOAD_FIELDS:
        pattern = _FIELD_PATTERNS[field]
        envelope_present = bool(envelope.get(field))
        handler_refs: list[dict[str, Any]] = []
        if handler_text:
            handler_refs = _token_refs(handler_text, handler_file, int(handler.get("first_line", 1) or 1), pattern)
        definition_present = bool(pattern.search(definition_text))
        doc_refs: list[dict[str, Any]] = []
        for rel, text in docs_hits:
            match = pattern.search(text)
            if not match:
                continue
            doc_refs.append({
                "file": rel,
                "line": _line_number(text, match.start()),
                "token": pattern.pattern,
            })
            if len(doc_refs) >= 3:
                break
        evidence_sources = []
        if envelope_present:
            evidence_sources.append("envelope")
        if handler_refs:
            evidence_sources.append("handler")
        if definition_present:
            evidence_sources.append("definition")
        if doc_refs:
            evidence_sources.append("docs")
        files[field] = {
            "present": bool(evidence_sources),
            "evidence_sources": evidence_sources,
            "envelope": envelope_present,
            "handler": handler_refs,
            "definition": definition_present,
            "docs": doc_refs,
            "payload_evidence": bool(handler_refs or definition_present or doc_refs),
        }
    present_fields = [f for f in _PAYLOAD_FIELDS if files[f]["present"]]
    missing = [f for f in _PAYLOAD_FIELDS if not files[f]["present"]]
    # Strict gate: event_id/correlation_id/version may be satisfied by the
    # canonical envelope; actor has no envelope field, so it MUST be attested by
    # the handler, definition schema/docs, or documentation.
    strict_ok = (
        files["event_id"]["present"]
        and files["correlation_id"]["present"]
        and files["version"]["present"]
        and files["actor"]["payload_evidence"]
    )
    return {
        "fields": files,
        "present_fields": present_fields,
        "missing_fields": missing,
        "has_payload_fields": not missing,
        "strict_ok": strict_ok,
        "envelope": envelope,
    }


def _idempotency(
    defn: Any,
    handler: dict[str, Any],
    test_refs: list[dict[str, Any]],
    test_index: dict[str, list[tuple[str, int]]],
    test_texts: dict[str, str],
    docs_hits: list[tuple[str, str]],
) -> dict[str, Any]:
    declared = bool(getattr(defn, "idempotent", True))
    handler_text = "\n".join([handler.get("handler_source", ""), *handler.get("helper_sources", [])])
    handler_refs: list[dict[str, Any]] = []
    lowered = handler_text.lower()
    for token in IDEMPOTENCY_TOKENS:
        if token in lowered:
            pattern = re.compile(re.escape(token), re.IGNORECASE)
            handler_refs.extend(_token_refs(
                handler_text, handler.get("file", ""), int(handler.get("first_line", 1) or 1),
                pattern, limit=2,
            ))
    handler_refs = _dedupe_sorted(handler_refs, ("file", "line", "token"))
    test_refs_out: list[dict[str, Any]] = []
    for rel, line in test_index.get(defn.name, []):
        text = test_texts.get(rel, "")
        low = text.lower()
        matched = [t for t in IDEMPOTENCY_TOKENS if t in low]
        if not matched:
            continue
        test_refs_out.append({
            "file": rel,
            "line": line,
            "tokens": matched,
        })
    test_refs_out = sorted(test_refs_out, key=lambda r: (r["file"], r["line"]))[:5]
    doc_refs: list[dict[str, Any]] = []
    for rel, text in docs_hits:
        low = text.lower()
        matched = [t for t in IDEMPOTENCY_TOKENS if t in low]
        if not matched:
            continue
        match = re.search(re.escape(defn.name), text) or re.search(
            re.escape(f"{defn.series}.*"), text
        )
        doc_refs.append({
            "file": rel,
            "line": _line_number(text, match.start()) if match else 1,
            "tokens": matched,
        })
        if len(doc_refs) >= 3:
            break
    has_evidence = bool(handler_refs or test_refs_out) if declared else False
    return {
        "declared_idempotent": declared,
        "handler_evidence": handler_refs[:8],
        "test_evidence": test_refs_out,
        "doc_evidence": doc_refs,
        "test_reference_count": len(test_refs),
        "has_evidence": has_evidence,
        "description_claim": "idempot" in str(getattr(defn, "description", "") or "").lower(),
    }


def _documentation(defn: Any, doc: dict[str, Any]) -> dict[str, Any]:
    literal = bool(doc.get("literal_count"))
    wildcard = bool(doc.get("wildcard_count"))
    strength = "event" if literal else ("series_wildcard" if wildcard else "none")
    return {
        "has_documentation": literal or wildcard,
        "strength": strength,
        "event_specific": literal,
        "literal_count": int(doc.get("literal_count", 0)),
        "literal_refs": _first_refs(doc.get("literal_refs") or [], 5),
        "series_wildcard": doc.get("series_wildcard", ""),
        "wildcard_count": int(doc.get("wildcard_count", 0)),
        "wildcard_refs": _first_refs(doc.get("wildcard_refs") or [], 5),
    }


def _schema(defn: Any, doc: dict[str, Any], frozen_names: set[str]) -> dict[str, Any]:
    input_schema = bool(getattr(defn, "input_schema", None))
    output_schema = bool(getattr(defn, "output_schema", None))
    typed = input_schema or output_schema
    frozen = defn.name in frozen_names
    docs_schema: list[dict[str, Any]] = []
    for ref in (doc.get("literal_refs") or []) + (doc.get("wildcard_refs") or []):
        file_rel = str(ref.get("file", ""))
        if "schema" in file_rel.lower():
            docs_schema.append(ref)
            if len(docs_schema) >= 3:
                break
    docs_schema_ref = bool(docs_schema)
    sources = []
    if typed:
        sources.append("definition_schema")
    if frozen:
        sources.append("frozen_contract")
    if docs_schema_ref:
        sources.append("schema_doc")
    strength = "definition_schema" if typed else ("frozen_contract" if frozen else ("schema_doc" if docs_schema_ref else "none"))
    return {
        "has_schema": typed or frozen or docs_schema_ref,
        "strength": strength,
        "input_schema": input_schema,
        "output_schema": output_schema,
        "typed_schema": typed,
        "frozen_contract": frozen,
        "schema_doc": docs_schema_ref,
        "schema_doc_refs": docs_schema,
        "sources": sources,
    }


def _producer(
    defn: Any,
    flow_refs: dict[str, list[dict[str, Any]]],
    emit_refs: dict[str, list[dict[str, Any]]],
    builder_refs: dict[str, list[dict[str, Any]]],
    other_refs: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    nodes = flow_refs.get(defn.name, [])
    active = [n for n in nodes if n.get("active")]
    historical = [n for n in nodes if not n.get("active")]
    emits = emit_refs.get(defn.name, [])
    builders = builder_refs.get(defn.name, [])
    others = other_refs.get(defn.name, [])
    has_producer = bool(active or emits)
    if active:
        basis = "active_flow_node"
    elif emits:
        basis = "emit_site"
    elif historical or builders:
        basis = "historical_or_builder_only"
    elif others:
        basis = "source_reference_only"
    else:
        basis = "none"
    return {
        "has_producer": has_producer,
        "basis": basis,
        "active_flow_nodes": active[:8],
        "active_flow_node_count": len(active),
        "historical_flow_nodes": historical[:5],
        "historical_flow_node_count": len(historical),
        "flow_builder_refs": _first_refs(builders, 5),
        "flow_builder_ref_count": len(builders),
        "emit_refs": _first_refs(emits, 8),
        "emit_ref_count": len(emits),
        "other_source_refs": _first_refs(others, 5),
        "other_source_ref_count": len(others),
        "stale_producer_evidence": bool(not has_producer and (historical or builders or others)),
    }


def _direct_state_write(handler: dict[str, Any]) -> dict[str, Any]:
    writes = handler.get("writes") or []
    emission = bool(handler.get("emission_evidence"))
    without_event = bool(writes and not emission)
    return {
        "suspected": bool(without_event),
        "direct_write_count": len(writes),
        "writes": writes[:12],
        "emission_evidence": emission,
        "without_event": without_event,
        "helper_names": handler.get("helper_names") or [],
    }


def audit_events(root: str | Path | None = None) -> dict[str, Any]:
    """Build the event protocol audit report (pure read; deterministic)."""
    root_path = Path(root).resolve() if root else ROOT
    defs = load_builtin_definitions()
    name_re = _name_regex(d.name for d in defs)
    flow_refs = _collect_flow_refs(root_path)
    builder_refs = _collect_builder_refs(root_path, {d.name for d in defs}, name_re)
    emit_refs, other_refs = _collect_source_refs(root_path, defs, name_re)
    docs_corpus, docs_meta = _collect_docs(root_path, defs, name_re)
    test_corpus, test_index = _collect_tests(root_path, name_re)
    test_texts = dict(test_corpus)
    envelope = _envelope_support()

    # frozen contract (scripts/frozen_contracts.json event_names)
    frozen_names: set[str] = set()
    frozen_path = root_path / "scripts" / "frozen_contracts.json"
    frozen_note = ""
    try:
        frozen_doc = json.loads(_read_text(frozen_path) or "{}")
        frozen_names = {str(x) for x in (frozen_doc.get("event_names") or [])}
        frozen_note = f"{len(frozen_names)} event names frozen"
    except (ValueError, TypeError) as exc:  # noqa: BLE001
        frozen_note = f"frozen contract unreadable: {type(exc).__name__}"

    # canonical catalog registration (no workspace extensions).  Kernel ports
    # are bound by the composition root; bind them here when the audit runs as
    # a standalone script (the pytest session fixture does the same).
    catalog_names: set[str] = set()
    catalog_note = ""
    try:
        from partner.boot.composer import ensure_installed

        ensure_installed()
        from partner.event_fabric.catalog import build_catalog

        catalog = build_catalog()
        catalog_names = set(catalog.names())
        catalog_note = f"catalog_version={catalog.version}"
    except Exception as exc:  # noqa: BLE001 - report honestly
        catalog_note = f"catalog unavailable: {type(exc).__name__}: {exc}"

    # EventLedger.create rejects an unknown series at runtime; a builtin whose
    # series is missing from EVENT_SERIES would crash flow startup.
    try:
        from partner.event_fabric.models import EVENT_SERIES

        event_series_set = set(EVENT_SERIES)
    except Exception:  # noqa: BLE001
        event_series_set = set()

    events: list[dict[str, Any]] = []
    for defn in defs:
        series = str(getattr(defn, "series", "") or defn.name.split(".", 1)[0])
        new_surface = is_new_surface_event(defn.name, series)
        doc = docs_meta.get(defn.name, {})
        handler = _handler_analysis(defn, root_path)
        docs_hits = []
        seen_docs: set[str] = set()
        ordered_docs: list[str] = []
        for ref in (doc.get("literal_refs") or []) + (doc.get("wildcard_refs") or []):
            r = str(ref.get("file", ""))
            if r and r not in seen_docs:
                seen_docs.add(r)
                ordered_docs.append(r)
        # A wildcard-only event is documented by the whole series doc; collect
        # those files in a deterministic (sorted) order so evidence lists do not
        # depend on set iteration/hash order.
        by_file = dict(docs_corpus)
        for rel in sorted(ordered_docs):
            if rel in by_file:
                docs_hits.append((rel, by_file[rel]))
        test_refs = [
            {"file": rel, "line": line}
            for rel, line in test_index.get(defn.name, [])
        ]
        handler_file = handler.get("file", "")
        payload = _payload_fields(defn, handler, docs_hits, envelope)
        idem = _idempotency(defn, handler, test_refs, test_index, test_texts, docs_hits)
        documentation = _documentation(defn, doc)
        schema = _schema(defn, doc, frozen_names)
        producer = _producer(defn, flow_refs, emit_refs, builder_refs, other_refs)
        direct = _direct_state_write(handler)
        consumer = {
            "has_consumer": bool(callable(defn.handler) and defn.name in catalog_names),
            "handler": getattr(defn.handler, "__name__", ""),
            "handler_module": getattr(defn.handler, "__module__", ""),
            "handler_file": handler_file,
            "registered_in_catalog": defn.name in catalog_names,
            "callable_handler": bool(callable(defn.handler)),
            "execution_method": str(getattr(defn, "execution_method", "") or ""),
            "series_registered": series in event_series_set,
        }
        gaps: list[str] = []
        if not producer["has_producer"]:
            gaps.append("producer")
        if not consumer["has_consumer"]:
            gaps.append("consumer_handler")
        if not consumer["series_registered"]:
            gaps.append("series_registration")
        if not schema["has_schema"]:
            gaps.append("schema")
        if not schema["frozen_contract"]:
            gaps.append("frozen_contract")
        if not documentation["has_documentation"]:
            gaps.append("documentation")
        if not payload["has_payload_fields"]:
            gaps.append("payload_fields")
        if idem["declared_idempotent"] and not idem["has_evidence"]:
            gaps.append("idempotency_evidence")
        if direct["without_event"]:
            gaps.append("direct_state_write_without_event")
        risks: list[str] = []
        if not idem["declared_idempotent"]:
            risks.append("declared_non_idempotent")
        if direct["direct_write_count"] and not direct["without_event"]:
            risks.append("direct_state_write_with_audit")
        if not test_refs:
            risks.append("no_test_reference")
        events.append({
            "event_type": defn.name,
            "series": series,
            "surface": "review" if new_surface else "legacy",
            "new_surface": new_surface,
            "handler": consumer["handler"],
            "handler_module": consumer["handler_module"],
            "handler_file": handler_file,
            "definition_version": str(getattr(defn, "version", "") or ""),
            "execution_method": str(getattr(defn, "execution_method", "") or ""),
            "legacy_declared": bool(getattr(defn, "legacy", False)),
            "producer": producer,
            "has_producer": producer["has_producer"],
            "consumer": consumer,
            "has_consumer": consumer["has_consumer"],
            "schema": schema,
            "has_schema": schema["has_schema"],
            "documentation": documentation,
            "has_documentation": documentation["has_documentation"],
            "payload_fields": payload,
            "has_payload_fields": payload["has_payload_fields"],
            "idempotency": idem,
            "has_idempotency_evidence": idem["has_evidence"],
            "direct_state_write": direct,
            "test_refs": test_refs[:8],
            "test_ref_count": len(test_refs),
            "handler_analysis_ok": bool(handler.get("ok")),
            "gaps": gaps,
            "risks": risks,
            "gap_count": len(gaps),
        })

    review_events = [e for e in events if e["new_surface"]]
    new_surface_status = "present" if review_events else "pending_p2"
    new_surface_gaps = [
        {"event_type": e["event_type"], "gaps": e["gaps"], "risks": e["risks"]}
        for e in review_events if e["gaps"] or e["risks"]
    ]
    # Strict only cares about true gaps; risks are reported in the summary but
    # only strict-idempotency / direct-write gaps are promoted through `gaps`
    # above.  (A declared non-idempotent review event also has no idempotency
    # evidence, so it already appears in `gaps`.)
    strict_zero = bool(review_events) and not any(e["gaps"] for e in review_events)

    def _coverage(pred) -> int:
        return sum(1 for e in events if pred(e))

    total = len(events)
    old_events = [e for e in events if not e["new_surface"]]
    gap_kind_counts: dict[str, int] = {}
    for e in events:
        for gap in e["gaps"]:
            gap_kind_counts[gap] = gap_kind_counts.get(gap, 0) + 1
    gap_kind_events: dict[str, list[str]] = {}
    for e in events:
        for gap in e["gaps"]:
            gap_kind_events.setdefault(gap, []).append(e["event_type"])

    series_summary: dict[str, dict[str, Any]] = {}
    for e in events:
        row = series_summary.setdefault(e["series"], {
            "total": 0, "new_surface": e["new_surface"], "events_with_gaps": 0,
            "gaps": {}, "producer": 0, "consumer": 0, "schema": 0,
            "documentation": 0, "payload_fields": 0, "idempotency": 0,
            "direct_state_write_without_event": 0,
        })
        row["total"] += 1
        if e["gaps"]:
            row["events_with_gaps"] += 1
        for gap in e["gaps"]:
            row["gaps"][gap] = row["gaps"].get(gap, 0) + 1
        if e["has_producer"]:
            row["producer"] += 1
        if e["has_consumer"]:
            row["consumer"] += 1
        if e["has_schema"]:
            row["schema"] += 1
        if e["has_documentation"]:
            row["documentation"] += 1
        if e["has_payload_fields"]:
            row["payload_fields"] += 1
        if e["has_idempotency_evidence"]:
            row["idempotency"] += 1
        if e["direct_state_write"]["without_event"]:
            row["direct_state_write_without_event"] += 1
    for row in series_summary.values():
        row["gaps"] = dict(sorted(row["gaps"].items()))

    old_gap_by_kind: dict[str, int] = {}
    for e in old_events:
        for gap in e["gaps"]:
            old_gap_by_kind[gap] = old_gap_by_kind.get(gap, 0) + 1
    top_events = sorted(old_events, key=lambda e: (-e["gap_count"], e["event_type"]))[:25]
    examples_by_gap = {
        gap: sorted(gap_kind_events.get(gap, []))[:20]
        for gap in sorted(gap_kind_events)
    }

    summary = {
        "total_events": total,
        "new_surface_events": len(review_events),
        "old_events": len(old_events),
        "coverage": {
            "producer": _coverage(lambda e: e["has_producer"]),
            "producer_any_evidence": _coverage(lambda e: bool(
                e["producer"]["has_producer"]
                or e["producer"]["stale_producer_evidence"]
                or e["producer"]["other_source_refs"]
            )),
            "consumer_handler": _coverage(lambda e: e["has_consumer"]),
            "series_registered": _coverage(lambda e: e["consumer"]["series_registered"]),
            "schema": _coverage(lambda e: e["has_schema"]),
            "frozen_contract": _coverage(lambda e: e["schema"]["frozen_contract"]),
            "schema_typed": _coverage(lambda e: e["schema"]["typed_schema"]),
            "schema_frozen_contract": _coverage(lambda e: e["schema"]["frozen_contract"]),
            "documentation_any": _coverage(lambda e: e["has_documentation"]),
            "documentation_event_specific": _coverage(lambda e: e["documentation"]["event_specific"]),
            "documentation_series_wildcard_only": _coverage(lambda e: (
                e["has_documentation"] and not e["documentation"]["event_specific"]
            )),
            "payload_fields_all": _coverage(lambda e: e["has_payload_fields"]),
            "payload_actor_attested": _coverage(lambda e: e["payload_fields"]["fields"]["actor"]["payload_evidence"]),
            "payload_version_attested": _coverage(lambda e: e["payload_fields"]["fields"]["version"]["payload_evidence"]),
            "idempotency_evidence": _coverage(lambda e: e["has_idempotency_evidence"]),
            "idempotency_declared": _coverage(lambda e: e["idempotency"]["declared_idempotent"]),
            "direct_state_write_without_event": _coverage(lambda e: e["direct_state_write"]["without_event"]),
            "direct_state_write_any": _coverage(lambda e: e["direct_state_write"]["direct_write_count"] > 0),
            "test_reference": _coverage(lambda e: bool(e["test_refs"])),
        },
        "gap_kind_counts": dict(sorted(gap_kind_counts.items())),
        "old_gap_kind_counts": dict(sorted(old_gap_by_kind.items())),
        "legacy_gaps": {
            "blocking": False,
            "events_with_gaps": sum(1 for e in old_events if e["gaps"]),
            "by_kind": dict(sorted(old_gap_by_kind.items())),
            "research_series": [
                {"event_type": e["event_type"], "series": e["series"], "gaps": e["gaps"]}
                for e in old_events
                if e["series"] == "research" or e["event_type"].startswith("research.")
            ],
            "note": (
                "old event gaps are reported honestly and are non-blocking for --strict, "
                "which only enforces review.* / review_ zero-gap"
            ),
        },
        "events_with_gaps": sum(1 for e in events if e["gaps"]),
        "old_events_with_gaps": sum(1 for e in old_events if e["gaps"]),
        "events_without_gaps": sum(1 for e in events if not e["gaps"]),
        "review_series": {
            "status": new_surface_status,
            "event_count": len(review_events),
            "zero_gap": strict_zero if review_events else None,
            "gaps": new_surface_gaps,
            "event_types": [e["event_type"] for e in review_events],
        },
        "series": dict(sorted(series_summary.items())),
        "envelope": envelope,
        "frozen_contract": {"event_names": len(frozen_names), "note": frozen_note},
        "catalog": {"note": catalog_note, "names": len(catalog_names)},
        "docs_corpus": {"files": len(docs_corpus)},
        "tests_corpus": {"files": len(test_corpus)},
    }

    strict = {
        "enabled": False,
        "status": "report_only",
        "exit_code": 0,
        "new_surface_status": new_surface_status,
        "zero_gap": strict_zero if review_events else False,
        "gaps": new_surface_gaps,
        "reason": "report-only run (no --strict)",
    }
    report = {
        "schema_version": SCHEMA_VERSION,
        "audit": AUDIT_NAME,
        "generated_by": "scripts/audit_event_protocol.py",
        "scope": {
            "events": "partner.events.builtin_definitions()",
            "flow_definitions": "partner/event_flows/definitions/*.json (active + historical)",
            "source_scan": "partner/**/*.py (AST)",
            "docs_corpus": "docs/**/*.md + docs-local/evidence/**/*.md (excluding this audit's own reports and P5.md)",
            "tests_corpus": "tests/**/*.py",
            "new_surface": "review.* / review_* / series == review",
        },
        "methodology": {
            "producer": (
                "has_producer = an active Event Flow node uses the event_type OR partner AST "
                "contains an emission call site (event_type= kwarg, dispatch/emit/_run_event/"
                "append_event positional arg, ledger.create, or next_event_candidates dict). "
                "Historical flow nodes, Python flow-builder literals and other source literals "
                "are reported as stale/weak evidence and do NOT count as a producer. Caveat: "
                "soft-orchestrated flows may materialise any whitelisted catalog event at "
                "runtime, which is a generic dispatch path and not per-event evidence."
            ),
            "consumer": (
                "has_consumer = catalog registration (build_catalog().names()) and a callable "
                "registered handler. series_registered = the definition's series is in "
                "partner.event_fabric.models.EVENT_SERIES (EventLedger.create rejects unknown "
                "series at runtime)."
            ),
            "schema": (
                "has_schema = non-empty EventDefinition input/output schema OR membership in "
                "scripts/frozen_contracts.json event_names OR a schema-named doc that mentions "
                "the event/series. typed_schema counts definitions with explicit input/output schema. "
                "A builtin missing from frozen_contracts.json is a separate 'frozen_contract' gap "
                "even when it has a typed schema."
            ),
            "documentation": (
                "has_documentation = exact event_type literal in docs/ or docs-local/evidence/ "
                "Markdown, OR a '<series>.*' wildcard in that corpus (series-level documentation, "
                "reported separately as event_specific=false). This audit's own reports are excluded "
                "to avoid self-documentation."
            ),
            "payload_fields": (
                "Evidence for event_id/correlation_id/actor/version is collected from the "
                "EventEnvelope dataclass (event_id, correlation_id, schema_version/catalog_version; "
                "there is NO actor field), from handler AST source, from EventDefinition schema/docs, "
                "and from docs that mention the event/series. present = any evidence; payload_evidence "
                "= handler/definition/docs only (not envelope). Strict requires event_id, correlation_id "
                "and version present and actor attested outside the envelope."
            ),
            "idempotency": (
                "has_evidence = declared idempotent (EventDefinition.idempotent) AND at least one "
                "of event_id/idempotent/dedup/already/duplicate/replay/seen token in handler source "
                "or in a test file that references the event_type. This is evidence, not a proof; "
                "a declared non-idempotent event is reported as a risk and has no idempotency evidence."
            ),
            "direct_state_write": (
                "AST scan of the handler function and same-module helper functions (call depth <= 3): "
                "open(..., 'w'/'a'/'x'/'+'), write_text/write_bytes/touch/unlink/truncate, "
                "os/shutil replace/remove/unlink/rename/rmtree/copy/move, json/pickle/yaml dump, and "
                "file-like .write(). without_event = at least one direct write AND no audit/emit token "
                "(append_event/append_audit/record_event/emit/dispatch/_run_event/EventLedger/"
                "next_event_candidates/event_type) in the handler or its helpers. Writes through "
                "called subsystem helpers are NOT detected by this AST heuristic."
            ),
        },
        "summary": summary,
        "new_surface": {
            "series": NEW_SERIES_NAME,
            "status": new_surface_status,
            "pending_stage": "P2" if not review_events else "",
            "zero_gap": strict_zero if review_events else None,
            "gaps": new_surface_gaps,
            "event_types": [e["event_type"] for e in review_events],
        },
        "top_old_gaps": {
            "by_kind": dict(sorted(old_gap_by_kind.items(), key=lambda kv: (-kv[1], kv[0]))),
            "examples_by_kind": examples_by_gap,
            "top_events": [
                {"event_type": e["event_type"], "gaps": e["gaps"],
                 "producer_basis": e["producer"]["basis"]}
                for e in top_events
            ],
        },
        "strict": strict,
        "events": events,
    }
    return report


def apply_strict(report: dict[str, Any]) -> dict[str, Any]:
    """Compute the strict gate result and attach it to ``report['strict']``."""
    new_surface = report.get("new_surface") or {}
    status = new_surface.get("status")
    events = [e for e in report.get("events") or [] if e.get("new_surface")]
    gaps = [
        {"event_type": e["event_type"], "gaps": e["gaps"], "risks": e["risks"]}
        for e in events if e["gaps"]
    ]
    if status != "present" or not events:
        strict = {
            "enabled": True,
            "status": "pending",
            "exit_code": 2,
            "new_surface_status": status,
            "zero_gap": False,
            "gaps": [],
            "reason": (
                "review.* / review_ events are not registered yet (pending P2); "
                "rerun after P2 lands"
            ),
        }
    elif gaps:
        strict = {
            "enabled": True,
            "status": "fail",
            "exit_code": 1,
            "new_surface_status": status,
            "zero_gap": False,
            "gaps": gaps,
            "reason": (
                f"{len(gaps)} review.* event(s) have protocol gaps: "
                + ", ".join(sorted({g for row in gaps for g in row["gaps"]}))
            ),
        }
    else:
        strict = {
            "enabled": True,
            "status": "pass",
            "exit_code": 0,
            "new_surface_status": status,
            "zero_gap": True,
            "gaps": [],
            "reason": "all review.* events have zero gaps",
        }
    legacy = report.get("summary", {}).get("legacy_gaps") or {}
    strict["legacy_gaps_non_blocking"] = {
        "events_with_gaps": legacy.get("events_with_gaps", 0),
        "by_kind": legacy.get("by_kind", {}),
        "research_series": legacy.get("research_series", []),
    }
    report["strict"] = strict
    return report


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------

def _pct(n: int, total: int) -> str:
    return f"{n}/{total} ({n * 100.0 / total:.1f}%)" if total else "0/0 (0.0%)"


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    total = s["total_events"]
    cov = s["coverage"]
    lines: list[str] = []
    lines.append("# 事件协议体检报告（P5 / audit-event-protocol）")
    lines.append("")
    lines.append("本报告由 `scripts/audit_event_protocol.py` 自动生成，确定性输出（无时间戳）。")
    lines.append("")
    lines.append("## 范围与方法")
    lines.append("")
    lines.append("- 事件全集：`partner.events.builtin_definitions()`，共 **%d** 个 builtin EventDefinition。" % total)
    lines.append("- Flow 引用：`partner/event_flows/definitions/*.json`（active + historical）与 `partner/event_flows/*.py` 构建器字面量。")
    lines.append("- 源码：`partner/**/*.py` AST 扫描（发射点与 handler 文件写入）。")
    lines.append("- 文档：`docs/**/*.md` + `docs-local/evidence/**/*.md`（排除本体检报告自身与 `P5.md`）。")
    lines.append("- 测试：`tests/**/*.py`（事件名与幂等/去重 token 证据）。")
    lines.append("- 每条判定是**可解释启发式**，详见文末「方法学与局限」；JSON 为逐事件明细。")
    lines.append("")
    lines.append("## 新协议面（review 系列）状态")
    lines.append("")
    ns = report["new_surface"]
    strict = report.get("strict") or {}
    if ns["status"] == "present":
        lines.append("- 状态：**present**（已注册 %d 个 review 事件：%s）" % (
            len(ns["event_types"]), ", ".join(f"`{x}`" for x in ns["event_types"]) or "—"))
        lines.append("- 零缺口：**%s**" % ("是" if ns["zero_gap"] else "否"))
        if ns["gaps"]:
            lines.append("")
            lines.append("| 事件 | 缺口 | 风险 |")
            lines.append("| --- | --- | --- |")
            for row in ns["gaps"]:
                lines.append("| `%s` | %s | %s |" % (
                    row["event_type"], ", ".join(row["gaps"]) or "—", ", ".join(row["risks"]) or "—"))
        else:
            lines.append("- 所有 review.* 事件：producer、consumer、schema、documentation、payload 四字段、幂等证据、无直接状态写均通过。")
    else:
        lines.append("- 状态：**pending P2**（`review.*` / `review_` 事件尚未在 `builtin_definitions()` 中注册）。")
        lines.append("- 零缺口：待 P2 落地后复跑；`--strict` 当前返回 **exit 2（pending）**，用于区分「尚未实现」与「已实现但有缺口」。")
    lines.append("")
    if strict.get("enabled"):
        lines.append("- 本次 `--strict`：**%s**（exit %s）— %s" % (
            strict.get("status"), strict.get("exit_code"), strict.get("reason", "")))
        lines.append("")
    lines.append("## 覆盖率总览")
    lines.append("")
    lines.append("| 检查项 | 覆盖 | 说明 |")
    lines.append("| --- | --- | --- |")
    rows = [
        ("producer（active flow / emit site）", cov["producer"], "active flow 节点或运行时发射点；historical/builder 引用不计入"),
        ("producer_any_evidence", cov["producer_any_evidence"], "含 historical/builder/source 引用等弱证据"),
        ("consumer / registered handler", cov["consumer_handler"], "catalog 注册 + 可调用 handler"),
        ("series_registered（EVENT_SERIES）", cov["series_registered"], "series 必须已注册，否则 EventLedger.create 运行期拒绝"),
        ("schema（typed 或 frozen 或 schema doc）", cov["schema"], "frozen contract 计入；typed schema 单列"),
        ("frozen_contract", cov["frozen_contract"], "scripts/frozen_contracts.json event_names 成员"),
        ("schema_typed（input/output schema）", cov["schema_typed"], "EventDefinition 显式 schema 字段非空"),
        ("documentation（事件名或 series.* 通配）", cov["documentation_any"], "事件名精确命中或 `<series>.*` 系列级文档"),
        ("documentation_event_specific", cov["documentation_event_specific"], "仅事件名精确命中"),
        ("payload_fields（四字段齐全）", cov["payload_fields_all"], "envelope + handler/definition/docs"),
        ("payload_actor_attested", cov["payload_actor_attested"], "actor 仅能由 handler/definition/docs 证明（envelope 无 actor）"),
        ("payload_version_attested", cov["payload_version_attested"], "version 由 handler/definition/docs 证明（不含 envelope）"),
        ("idempotency_evidence", cov["idempotency_evidence"], "declared idempotent 且 handler/tests 有证据"),
        ("idempotency_declared", cov["idempotency_declared"], "EventDefinition.idempotent=True"),
        ("direct_state_write_without_event", cov["direct_state_write_without_event"], "AST 直接写文件且无 emit/audit 证据（越少越好）"),
        ("direct_state_write_any", cov["direct_state_write_any"], "AST 直接写文件（无论是否带 audit/emit）"),
        ("test_reference", cov["test_reference"], "tests/**/*.py 中出现事件名"),
    ]
    for label, n, note in rows:
        lines.append("| %s | %s | %s |" % (label, _pct(n, total), note))
    lines.append("")
    lines.append("## 缺口分布（全量事件，旧事件如实报告）")
    lines.append("")
    gap_counts = s["gap_kind_counts"]
    if gap_counts:
        lines.append("| 缺口 | 事件数 | 示例 |")
        lines.append("| --- | --- | --- |")
        for gap, n in sorted(gap_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            examples = report["top_old_gaps"]["examples_by_kind"].get(gap, [])[:8]
            lines.append("| `%s` | %d | %s |" % (gap, n, ", ".join(f"`{x}`" for x in examples) or "—"))
    else:
        lines.append("无缺口。")
    lines.append("")
    lines.append("有缺口事件：%d / %d；其中旧事件 %d / %d。" % (
        s["events_with_gaps"], total, s["old_events_with_gaps"], s["old_events"]))
    lines.append("")
    lines.append("## 旧事件 Top 缺口示例")
    lines.append("")
    top = report["top_old_gaps"]["top_events"]
    if top:
        lines.append("| 事件 | 缺口数 | 缺口 | producer 依据 |")
        lines.append("| --- | --- | --- | --- |")
        for row in top[:20]:
            lines.append("| `%s` | %d | %s | %s |" % (
                row["event_type"], len(row["gaps"]), ", ".join(row["gaps"]) or "—",
                row["producer_basis"]))
    else:
        lines.append("旧事件无缺口。")
    lines.append("")
    lines.append("## 按 series 汇总")
    lines.append("")
    lines.append("| series | 事件 | 新协议面 | 有缺口事件 | producer | schema | docs | payload | 幂等 | 直接写无事件 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for series, row in sorted(s["series"].items()):
        lines.append("| `%s` | %d | %s | %d | %d | %d | %d | %d | %d | %d |" % (
            series, row["total"], "是" if row["new_surface"] else "否", row["events_with_gaps"],
            row["producer"], row["schema"], row["documentation"], row["payload_fields"],
            row["idempotency"], row["direct_state_write_without_event"]))
    lines.append("")
    lines.append("## 方法学与局限")
    lines.append("")
    for key in ("producer", "consumer", "schema", "documentation", "payload_fields",
                "idempotency", "direct_state_write"):
        lines.append("- **%s**: %s" % (key, report["methodology"][key]))
    lines.append("")
    lines.append("## 严格模式（--strict）")
    lines.append("")
    lines.append("- 默认（不带 `--strict`）：只输出报告，退出码 0；旧事件缺口不会让 CI 失败。")
    lines.append("- `--strict`：只对 `review.*` / `review_` 新协议面做零缺口门禁；旧事件（含 `research.*` 未注册 series 等）缺口标记为 `legacy_gap`，非阻塞。")
    lines.append("  - 新协议面尚未注册（pending P2）→ exit 2；")
    lines.append("  - 新协议面已注册但有缺口 → exit 1（列出缺口事件）；")
    lines.append("  - 新协议面已注册且零缺口 → exit 0。")
    lines.append("- 新系列每条事件的必过项：producer、consumer、series_registered、schema、frozen_contract、documentation、payload 四字段（actor 需 envelope 外证据）、幂等证据（且声明为 idempotent）、无直接状态写而无事件。")
    lines.append("")
    lines.append("```bash")
    lines.append("PYTHONPATH=. python scripts/audit_event_protocol.py            # report-only")
    lines.append("PYTHONPATH=. python scripts/audit_event_protocol.py --json     # JSON to stdout")
    lines.append("PYTHONPATH=. python scripts/audit_event_protocol.py --strict   # review.* zero-gap gate")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# report IO / CLI
# ---------------------------------------------------------------------------

def evidence_dir(root: str | Path | None = None) -> Path:
    return (Path(root) if root else ROOT) / EVIDENCE_DIR_REL


def write_reports(report: dict[str, Any], out_dir: str | Path | None = None) -> dict[str, str]:
    target = Path(out_dir) if out_dir else evidence_dir()
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / REPORT_JSON_NAME
    md_path = target / REPORT_MD_NAME
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def run_audit(
    root: str | Path | None = None,
    *,
    strict: bool = False,
    write: bool = True,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Reusable entry point: audit, optionally enforce strict, optionally write."""
    report = audit_events(root)
    if strict:
        report["strict"]["enabled"] = True
        apply_strict(report)
    if write:
        paths = write_reports(report, out_dir)
        report["_written"] = paths
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P5 event protocol health audit")
    parser.add_argument("--json", action="store_true", help="print JSON report to stdout")
    parser.add_argument("--strict", action="store_true",
                        help="zero-gap gate for review.* / review_ events (exit 2 while pending P2)")
    parser.add_argument("--out-dir", default="", help="output directory for JSON/MD reports")
    parser.add_argument("--no-write", action="store_true", help="do not write report files")
    args = parser.parse_args(argv)

    try:
        report = run_audit(
            strict=args.strict,
            write=not args.no_write,
            out_dir=args.out_dir or None,
        )
    except Exception as exc:  # noqa: BLE001 - surface a useful CLI error
        print(f"audit_event_protocol failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.json:
        # Keep stdout pure JSON even when report files are written.
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        s = report["summary"]
        cov = s["coverage"]
        print("== event protocol audit ==")
        print(f"events: {s['total_events']} (new review surface: {s['new_surface_events']}, old: {s['old_events']})")
        print(f"producer: {cov['producer']}/{s['total_events']}  consumer: {cov['consumer_handler']}/{s['total_events']}  "
              f"schema: {cov['schema']}/{s['total_events']} (typed {cov['schema_typed']})  "
              f"docs: {cov['documentation_any']}/{s['total_events']} (event-specific {cov['documentation_event_specific']})")
        print(f"payload_fields: {cov['payload_fields_all']}/{s['total_events']}  "
              f"actor attested: {cov['payload_actor_attested']}/{s['total_events']}  "
              f"idempotency evidence: {cov['idempotency_evidence']}/{s['total_events']}  "
              f"direct-write-without-event: {cov['direct_state_write_without_event']}/{s['total_events']}")
        print("gap kinds:", ", ".join(f"{k}={v}" for k, v in sorted(s["gap_kind_counts"].items())) or "none")
        ns = report["new_surface"]
        print(f"review series: {ns['status']}" + (f" ({len(ns['event_types'])} events)" if ns["status"] == "present" else " (pending P2)"))
        if ns["status"] == "present":
            print(f"  zero_gap={ns['zero_gap']} events_with_gaps={sum(1 for row in ns['gaps'] if row['gaps'])} "
                  f"risk_only={sum(1 for row in ns['gaps'] if not row['gaps'])}")
        for row in ns["gaps"]:
            if row["gaps"]:
                print(f"  - {row['event_type']}: {', '.join(row['gaps'])}")
        legacy = s.get("legacy_gaps") or {}
        if legacy:
            print(f"legacy gaps (non-blocking): {legacy.get('events_with_gaps', 0)} old events; "
                  f"by kind: {legacy.get('by_kind', {})}")
            research = legacy.get("research_series") or []
            if research:
                print("  research.* unregistered series: " + ", ".join(
                    sorted({r['event_type'] for r in research})))
        if args.strict:
            st = report["strict"]
            print(f"strict: {st['status']} (exit {st['exit_code']}): {st['reason']}")
        written = report.get("_written")
        if written:
            print("reports:", written["json"], written["markdown"])

    if args.strict:
        return int(report["strict"]["exit_code"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
