"""Audit CLI for evidence_gate verdicts and ledgers.

Usage::

    python -m partner.components.evidence_gate.audit <verdict.json|dir|ledger.jsonl> \
        [--format markdown|text] [--out PATH]

It renders deterministic, human-readable audit output from files only; it never
calls a model and never writes to the production ledger.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Iterable


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                rows.append(value)
    return rows


def _verdict_rows(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict) and isinstance(value.get("verdict"), str):
        return [value]
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict) and isinstance(row.get("verdict"), str)]
    return []


def _md_escape(value: Any) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def render_verdict_markdown(verdict: dict[str, Any]) -> str:
    lines = [
        f"# Evidence Gate Verdict — {verdict.get('candidate_id', '')}",
        "",
        f"- **verdict**: `{verdict.get('verdict', '')}`",
        f"- **mode**: `{verdict.get('mode', '')}` · **effect**: `{verdict.get('effect', '')}` "
        f"· **blocked**: `{verdict.get('blocked', False)}` · **enforced**: `{verdict.get('enforced', False)}`",
        f"- **subject**: `{verdict.get('subject_id', '')}` · **candidate**: `{verdict.get('candidate_id', '')}`",
        f"- **contract_sha256**: `{verdict.get('contract_sha256', '')}`",
        f"- **generated_at**: {verdict.get('generated_at', '')}",
    ]
    divergence = verdict.get("divergence")
    if isinstance(divergence, dict):
        lines.append(
            f"- **divergence**: existing=`{divergence.get('existing_promotion', '')}` "
            f"gate=`{divergence.get('gate_verdict', '')}` differs=`{divergence.get('differs', False)}`"
        )
    reviewer = verdict.get("reviewer_source")
    if isinstance(reviewer, dict):
        lines.append(
            "- **reviewer**: " + "/".join(str(reviewer.get(key, "")) for key in ("kind", "provider", "model"))
        )
    lines += ["", "## Checks", "", "| check | status | reason |", "|---|---|---|"]
    for check in verdict.get("checks") or []:
        if isinstance(check, dict):
            lines.append(
                f"| {_md_escape(check.get('name'))} | {_md_escape(check.get('status'))} | "
                f"{_md_escape(check.get('reason'))} |"
            )
    lines += ["", "## Reasons", ""]
    reasons = verdict.get("reasons") or []
    lines += [f"- {_md_escape(reason)}" for reason in reasons] or ["- （无）"]
    gate_ledger = verdict.get("gate_ledger")
    if isinstance(gate_ledger, dict):
        lines += [
            "", "## Gate Ledger", "",
            f"- path: `{gate_ledger.get('path', '')}`",
            f"- chain_ok: `{gate_ledger.get('chain_ok', False)}` · anchor_ok: `{gate_ledger.get('anchor_ok', False)}`",
            f"- anchor_path: `{gate_ledger.get('anchor_path', '')}`",
            f"- entries: {_md_escape(', '.join(str(x) for x in gate_ledger.get('entries') or [])) or '（无）'}",
        ]
        if gate_ledger.get("error"):
            lines.append(f"- error: `{_md_escape(gate_ledger.get('error'))}`")
    auxiliary = verdict.get("auxiliary")
    if isinstance(auxiliary, dict) and auxiliary.get("llm_notes"):
        lines += ["", "## Auxiliary LLM Notes (non-binding)", ""]
        lines += [f"- {_md_escape(note)}" for note in auxiliary.get("llm_notes") or []]
    evidence = verdict.get("evidence_refs") or []
    if evidence:
        lines += ["", "## Evidence", ""] + [f"- `{_md_escape(ref)}`" for ref in evidence]
    return "\n".join(lines) + "\n"


def render_verdict_text(verdict: dict[str, Any]) -> str:
    lines = [
        f"EVIDENCE GATE VERDICT: {verdict.get('verdict', '')}",
        f"candidate={verdict.get('candidate_id', '')} subject={verdict.get('subject_id', '')}",
        f"mode={verdict.get('mode', '')} effect={verdict.get('effect', '')} "
        f"blocked={verdict.get('blocked', False)} enforced={verdict.get('enforced', False)}",
        f"contract_sha256={verdict.get('contract_sha256', '')}",
    ]
    divergence = verdict.get("divergence")
    if isinstance(divergence, dict):
        lines.append(
            "divergence: existing={} gate={} differs={}".format(
                divergence.get("existing_promotion", ""), divergence.get("gate_verdict", ""),
                divergence.get("differs", False))
        )
    for check in verdict.get("checks") or []:
        if isinstance(check, dict):
            lines.append(f"  [{check.get('status', '')}] {check.get('name', '')}: {check.get('reason', '')}")
    for reason in verdict.get("reasons") or []:
        lines.append(f"  reason: {reason}")
    gate_ledger = verdict.get("gate_ledger")
    if isinstance(gate_ledger, dict):
        lines.append(
            "gate_ledger: chain_ok={} anchor_ok={} path={}".format(
                gate_ledger.get("chain_ok", False), gate_ledger.get("anchor_ok", False),
                gate_ledger.get("path", ""))
        )
    return "\n".join(lines) + "\n"


def render_ledger_markdown(entries: Iterable[dict[str, Any]]) -> str:
    rows = list(entries)
    lines = ["# Evidence Gate Ledger", "",
             f"- records: {len(rows)}", ""]
    if rows:
        lines += ["| entry | kind | recorded_at | mode | verdict | candidate | anchor_ok |",
                  "|---|---|---|---|---|---|---|"]
        for row in rows:
            lines.append(
                "| {entry} | {kind} | {when} | {mode} | {verdict} | {candidate} | {anchor} |".format(
                    entry=_md_escape(row.get("entry_id")),
                    kind=_md_escape(row.get("kind")),
                    when=_md_escape(row.get("recorded_at")),
                    mode=_md_escape(row.get("mode")),
                    verdict=_md_escape(row.get("verdict")),
                    candidate=_md_escape(row.get("candidate_id")),
                    anchor=_md_escape(row.get("anchor_ok", "")),
                )
            )
    return "\n".join(lines) + "\n"


def render_ledger_text(entries: Iterable[dict[str, Any]]) -> str:
    rows = list(entries)
    lines = [f"EVIDENCE GATE LEDGER: {len(rows)} records"]
    for row in rows:
        lines.append(
            f"  {row.get('entry_id', '')} {row.get('kind', '')} verdict={row.get('verdict', '')} "
            f"mode={row.get('mode', '')} candidate={row.get('candidate_id', '')} "
            f"hash={str(row.get('entry_hash', ''))[:12]}"
        )
    return "\n".join(lines) + "\n"


def load_inputs(target: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(verdicts, ledger_entries)`` for a file or directory."""

    verdicts: list[dict[str, Any]] = []
    ledger: list[dict[str, Any]] = []
    if target.is_dir():
        for path in sorted(target.glob("*.json")):
            try:
                value = _load_json(path)
            except (OSError, ValueError):
                continue
            verdicts.extend(_verdict_rows(value))
        for path in sorted(target.glob("*.jsonl")):
            try:
                rows = _load_jsonl(path)
            except OSError:
                continue
            if rows and all("entry_id" in row or "entry_hash" in row for row in rows):
                ledger.extend(rows)
            else:
                verdicts.extend(_verdict_rows(rows))
        return verdicts, ledger
    suffix = target.suffix.lower()
    if suffix == ".jsonl":
        ledger = _load_jsonl(target)
    elif suffix == ".json":
        verdicts = _verdict_rows(_load_json(target))
        if not verdicts:
            rows = _load_jsonl(target)
            if rows and all("entry_id" in row or "entry_hash" in row for row in rows):
                ledger = rows
    return verdicts, ledger


def render(target: Path, fmt: str = "markdown") -> str:
    verdicts, ledger = load_inputs(target)
    parts: list[str] = []
    if fmt == "markdown":
        parts.extend(render_verdict_markdown(v) for v in verdicts)
        if ledger:
            parts.append(render_ledger_markdown(ledger))
        if not parts:
            parts.append("# Evidence Gate Audit\n\nNo verdict or ledger records found.\n")
    else:
        parts.extend(render_verdict_text(v) for v in verdicts)
        if ledger:
            parts.append(render_ledger_text(ledger))
        if not parts:
            parts.append("No verdict or ledger records found.\n")
    return "\n".join(part if part.endswith("\n") else part + "\n" for part in parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m partner.components.evidence_gate.audit",
        description="Render evidence gate verdicts/ledgers as Markdown or text")
    parser.add_argument("path", help="verdict JSON, ledger JSONL, or a directory")
    parser.add_argument("--format", choices=("markdown", "text"), default="markdown")
    parser.add_argument("--out", default="", help="optional output file")
    args = parser.parse_args(argv)
    target = Path(args.path)
    if not target.exists():
        print(f"audit path not found: {target}", file=sys.stderr)
        return 2
    output = render(target, args.format)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
