"""CLI for the data base: ``python -m partner.data_platform ...``.

Exit codes
----------
0   success / quality clean
1   quality issues (``quality``) or --strict warnings
2   usage / operational error
3   backup verification or restore corruption (nothing restored)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from .backup import BackupCorruptionError, BackupError
from .service import DataPlatform
from .store import DataPlatformError

EXIT_OK = 0
EXIT_QUALITY = 1
EXIT_ERROR = 2
EXIT_CORRUPT = 3


def _default_workspace() -> str:
    return os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace"


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False, default=str))


def _common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace", "-w", default=argparse.SUPPRESS,
                        help="workspace root (default: $PARTNER_WORKSPACE or ~/partner_workspace)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="machine-readable JSON output")
    return common


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m partner.data_platform",
        description="Partner data base: unified projection, search, lineage, quality, backup/restore.",
    )
    parser.add_argument("--workspace", "-w", default=_default_workspace())
    parser.add_argument("--json", action="store_true", default=False)
    common = _common_parser()
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", parents=[common], help="projection status and counts")
    p_mig = sub.add_parser("migrate", parents=[common], help="apply pending schema migrations")
    p_mig.add_argument("--target", type=int, default=None, help="target schema version (default latest)")

    p_imp = sub.add_parser("import", parents=[common], help="import workspace stores or a bundle file")
    p_imp.add_argument("--source", choices=("workspace", "jsonl", "json"), default="workspace")
    p_imp.add_argument("--input", default="", help="bundle file for --source jsonl/json")
    p_imp.add_argument("--only", default="", help="comma-separated import groups")
    p_imp.add_argument("--no-redact", action="store_true", help="store raw values (not recommended)")

    p_exp = sub.add_parser("export", parents=[common], help="export records/edges/provenance")
    p_exp.add_argument("--format", choices=("json", "jsonl"), default="json")
    p_exp.add_argument("--out", default="", help="write to file instead of stdout")
    p_exp.add_argument("--types", default="", help="comma-separated entity types")
    p_exp.add_argument("--since", default="")
    p_exp.add_argument("--until", default="")
    p_exp.add_argument("--limit", type=int, default=20000)
    p_exp.add_argument("--no-redact", action="store_true")

    p_search = sub.add_parser("search", parents=[common], help="bounded full-text search")
    p_search.add_argument("query", nargs="?", default="")
    p_search.add_argument("--type", action="append", default=[], dest="types")
    p_search.add_argument("--limit", type=int, default=20)
    p_search.add_argument("--offset", type=int, default=0)
    p_search.add_argument("--since", default="")
    p_search.add_argument("--until", default="")

    p_lin = sub.add_parser("lineage", parents=[common], help="walk entity lineage / provenance")
    p_lin.add_argument("--record-id", "-r", required=True)
    p_lin.add_argument("--direction", choices=("up", "down", "both"), default="both")
    p_lin.add_argument("--depth", type=int, default=2)

    p_show = sub.add_parser("show", parents=[common], help="show one record")
    p_show.add_argument("--record-id", "-r", required=True)

    p_qual = sub.add_parser("quality", parents=[common], help="run data quality checks")
    p_qual.add_argument("--strict", action="store_true", help="warnings also fail")
    p_qual.add_argument("--no-file-hashes", action="store_true")
    p_qual.add_argument("--policy", default="", help="JSON retention policy override")

    p_bk = sub.add_parser("backup", parents=[common], help="create a consistent backup")
    p_bk.add_argument("--out", default="", help="backup root dir (default state/data_platform/backups)")
    p_bk.add_argument("--label", default="")
    p_bk.add_argument("--no-artifacts", action="store_true")
    p_bk.add_argument("--no-redact", action="store_true")

    p_rest = sub.add_parser("restore", parents=[common], help="verify + restore a backup")
    p_rest.add_argument("--backup", required=True, help="backup directory (must contain manifest.json)")
    p_rest.add_argument("--verify-only", action="store_true")
    p_rest.add_argument("--no-overwrite", action="store_true")

    p_verify = sub.add_parser("verify-backup", parents=[common], help="verify backup checksums only")
    p_verify.add_argument("--backup", required=True)

    sub.add_parser("backups", parents=[common], help="list backups")

    p_red = sub.add_parser("redact", parents=[common], help="scrub secret/PII patterns in the projection")
    p_red.add_argument("--dry-run", action="store_true")
    p_red.add_argument("--types", default="", help="comma-separated entity types")

    p_ret = sub.add_parser("retention", parents=[common], help="apply retention policy")
    p_ret.add_argument("--dry-run", action="store_true")
    p_ret.add_argument("--days", type=int, default=None, help="override all entity retention to N days")
    p_ret.add_argument("--policy", default="", help="JSON policy override, e.g. '{\"tool_call\": 30}'")

    p_del = sub.add_parser("delete", parents=[common], help="explicitly delete records")
    p_del.add_argument("--record-id", "-r", action="append", required=True)
    p_del.add_argument("--reason", default="manual")
    return parser


def _parse_csv(value: str) -> list[str]:
    return [item.strip() for item in str(value or "").split(",") if item.strip()]


def _parse_policy(raw: str, days: int | None) -> dict[str, int | None] | None:
    if raw:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DataPlatformError(f"--policy is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise DataPlatformError("--policy must be a JSON object")
        return data
    if days is not None:
        from .models import ENTITY_TYPES

        return {entity: days for entity in ENTITY_TYPES}
    return None


def _human_status(payload: dict[str, Any]) -> str:
    counts = payload.get("counts") or {}
    schema = payload.get("schema") or {}
    lines = [
        f"data_platform workspace={payload['workspace']}",
        f"  initialized={payload['initialized']} schema=v{payload.get('schema_version_expected')} "
        f"current=v{schema.get('schema_version')} pending={schema.get('pending_migrations')}",
        f"  db={payload['db_path']} ({payload.get('db_bytes', 0)} bytes) fts={payload.get('fts')}",
        f"  records={counts.get('records', 0)} edges={counts.get('edges', 0)} "
        f"provenance={counts.get('provenance', 0)} artifacts={counts.get('artifacts', 0)}",
        f"  by_entity={json.dumps(counts.get('by_entity') or {}, ensure_ascii=False)}",
        f"  backups={payload['backups']['count']}",
    ]
    if payload.get("last_import"):
        li = payload["last_import"]
        lines.append(f"  last_import={li['batch_id']} at={li['imported_at']} records={li['record_count']}")
    return "\n".join(lines)


def _human_quality(report: dict[str, Any]) -> str:
    lines = [
        f"data_platform quality ok={report['ok']} strict_ok={report.get('strict_ok')} "
        f"schema=v{report.get('schema_version')} records={report.get('counts', {}).get('records', 0)}",
        f"  severity={json.dumps(report.get('severity_counts'), ensure_ascii=False)}",
    ]
    for issue in (report.get("issues") or [])[:30]:
        target = issue.get("record_id") or issue.get("artifact_id") or issue.get("edge_id") or ""
        lines.append(f"  [{issue['severity']}] {issue['code']} {target}: {issue['message']}")
    if report.get("issues_truncated"):
        lines.append(f"  … {sum(report['issue_counts'].values())} issues total (list capped)")
    return "\n".join(lines)


def _human_search(result: dict[str, Any]) -> str:
    lines = [f"search q={result.get('query')!r} mode={result.get('mode')} "
             f"total={result.get('total')} shown={result.get('count')}"]
    for item in result.get("items") or []:
        lines.append(f"  {item['record_id']} [{item['entity_type']}] {item['title'][:90]}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    workspace = args.workspace
    as_json = bool(args.json)
    platform = DataPlatform(workspace)
    try:
        cmd = args.command
        if cmd == "status":
            payload = platform.status()
            if as_json:
                _print_json(payload)
            else:
                print(_human_status(payload))
            return EXIT_OK
        if cmd == "migrate":
            result = platform.migrate(args.target)
            if as_json:
                _print_json(result)
            else:
                print(f"migrated {result.get('from_version')} -> {result.get('to_version')} "
                      f"applied={result.get('applied')}")
            return EXIT_OK
        if cmd == "import":
            if args.source == "workspace":
                payload = platform.import_workspace(redact=not args.no_redact,
                                                    groups=_parse_csv(args.only) or None)
            else:
                if not args.input:
                    raise DataPlatformError("--input is required for --source jsonl/json")
                payload = platform.import_file(args.input, redact=not args.no_redact)
            if as_json:
                _print_json(payload)
            else:
                print(f"imported source={payload['source']} created={payload['records_created']} "
                      f"updated={payload['records_updated']} unchanged={payload['records_unchanged']} "
                      f"edges={payload['edges_added']} artifacts={payload['artifacts_added']} "
                      f"skipped={len(payload.get('skipped') or [])} redacted={payload.get('redacted_fields', 0)}")
                for item in (payload.get("skipped") or [])[:10]:
                    print(f"  skipped: {item.get('group')} {item.get('reason')} {item.get('path', '')}")
            return EXIT_OK
        if cmd == "export":
            fmt = args.format
            if fmt == "json":
                payload = platform.export(
                    fmt="json", entity_types=_parse_csv(args.types) or None,
                    since=args.since or None, until=args.until or None,
                    limit=args.limit, redact=not args.no_redact,
                )
                text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False, default=str)
            else:
                text = platform.export(
                    fmt="jsonl", entity_types=_parse_csv(args.types) or None,
                    since=args.since or None, until=args.until or None,
                    limit=args.limit, redact=not args.no_redact,
                )
            if args.out:
                out = Path(args.out).expanduser().resolve()
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text + ("\n" if not text.endswith("\n") else ""), encoding="utf-8")
                if as_json:
                    _print_json({"ok": True, "out": str(out), "bytes": out.stat().st_size})
                else:
                    print(f"exported {out} ({out.stat().st_size} bytes)")
            else:
                print(text)
            return EXIT_OK
        if cmd == "search":
            payload = platform.search(
                args.query, entity_types=args.types or None, limit=args.limit,
                offset=args.offset, since=args.since or None, until=args.until or None,
            )
            if as_json:
                _print_json(payload)
            else:
                print(_human_search(payload))
            return EXIT_OK
        if cmd == "lineage":
            payload = platform.lineage(args.record_id, direction=args.direction, depth=args.depth)
            if payload is None:
                print(f"record not found: {args.record_id}", file=sys.stderr)
                return EXIT_ERROR
            if as_json:
                _print_json(payload)
            else:
                print(f"lineage root={payload['root']} direction={payload['direction']} depth={payload['depth']}")
                for node in payload["nodes"]:
                    mark = "*" if node["record_id"] == payload["root"] else " "
                    print(f" {mark} {node['record_id']} [{node['entity_type']}] {node['title'][:80]}")
                for edge in payload["edges"]:
                    print(f"   {edge['from']} -[{edge['relation']}]-> {edge['to']}")
            return EXIT_OK
        if cmd == "show":
            payload = platform.get_record(args.record_id)
            if payload is None:
                print(f"record not found: {args.record_id}", file=sys.stderr)
                return EXIT_ERROR
            _print_json(payload)
            return EXIT_OK
        if cmd == "quality":
            policy = _parse_policy(args.policy, None)
            report = platform.quality(retention_policy=policy, strict=args.strict,
                                      check_file_hashes=not args.no_file_hashes)
            if as_json:
                _print_json(report)
            else:
                print(_human_quality(report))
            return EXIT_OK if report["ok"] else EXIT_QUALITY
        if cmd == "backup":
            manifest = platform.backup(
                out_dir=args.out or None, label=args.label,
                include_artifacts=not args.no_artifacts, redact=not args.no_redact,
            )
            if as_json:
                _print_json(manifest)
            else:
                print(f"backup created: {manifest['backup_dir']}")
                print(f"  backup_id={manifest['backup_id']} files={len(manifest['files'])} "
                      f"records={manifest['counts']['records']} artifacts={len(manifest['artifacts'])}")
                print(f"  db_sha256={manifest['db']['sha256']}")
            return EXIT_OK
        if cmd == "restore":
            report = platform.restore(args.backup, verify_only=args.verify_only,
                                      overwrite=not args.no_overwrite)
            if as_json:
                _print_json(report)
            else:
                if report.get("verified") and not report.get("restored"):
                    print(f"backup verified: {report['backup_dir']} files={report.get('files_verified')}")
                else:
                    print(f"restored {report['backup_id']} -> {report['target_db']}")
                    print(f"  counts={json.dumps(report['counts'], ensure_ascii=False)}")
                    print(f"  post_restore={json.dumps(report['post_restore'], ensure_ascii=False)}")
            return EXIT_OK
        if cmd == "verify-backup":
            report = platform.verify_backup(args.backup)
            if as_json:
                _print_json(report)
            else:
                print(f"verify-backup ok={report['ok']} files={report.get('verified_files', 0)} "
                      f"problems={len(report.get('problems') or [])}")
                for problem in (report.get("problems") or [])[:20]:
                    print(f"  ! {problem}")
            return EXIT_OK if report["ok"] else EXIT_CORRUPT
        if cmd == "backups":
            rows = platform.list_backups()
            if as_json:
                _print_json({"backups": rows, "count": len(rows)})
            else:
                for row in rows:
                    print(f"{row['backup_id']} {row['created_at']} records={row['counts'].get('records')} "
                          f"dir={row['dir']}")
                if not rows:
                    print("no backups")
            return EXIT_OK
        if cmd == "redact":
            payload = platform.redact(dry_run=args.dry_run, entity_types=_parse_csv(args.types) or None)
            if as_json:
                _print_json(payload)
            else:
                print(f"redact dry_run={payload['dry_run']} scanned={payload['scanned']} "
                      f"records_with_hits={payload['redacted_count']}")
                for row in (payload.get("records") or [])[:20]:
                    print(f"  {row['record_id']} rules={row['rules']} fields={row['fields']}")
            return EXIT_OK
        if cmd == "retention":
            policy = _parse_policy(args.policy, args.days)
            payload = platform.retention(policy, dry_run=args.dry_run)
            if as_json:
                _print_json(payload)
            else:
                print(f"retention dry_run={payload['dry_run']} selected={payload['selected_count']} "
                      f"by_entity={json.dumps(payload['by_entity'])} deleted={payload['deleted']}")
            return EXIT_OK
        if cmd == "delete":
            payload = platform.delete(args.record_id, reason=args.reason)
            if as_json:
                _print_json(payload)
            else:
                print(f"deleted {payload['deleted']}")
            return EXIT_OK
        parser.print_help()
        return EXIT_ERROR
    except BackupCorruptionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CORRUPT
    except (BackupError, DataPlatformError, ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
