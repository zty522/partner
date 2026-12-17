"""High-level data base facade used by the CLI and HTTP API."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import backup as backup_mod
from .importers import IMPORT_GROUPS, import_bundle, import_workspace as _import_workspace
from .models import (
    DATA_PLATFORM_SCHEMA_VERSION,
    ENTITY_TYPES,
    EXPORT_FORMAT,
    ImportReport,
    now_iso,
    to_epoch,
)
from .quality import run_quality
from .store import DataPlatformError, DataStore


def parse_bundle_jsonl(text: str) -> dict[str, Any]:
    """Parse the line-oriented export format into a bundle dict."""
    bundle: dict[str, Any] = {
        "records": [], "edges": [], "provenance": [], "artifacts": [], "versions": [],
    }
    problems: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            problems.append(f"line {line_no}: {exc}")
            continue
        if not isinstance(item, dict):
            problems.append(f"line {line_no}: not an object")
            continue
        kind = item.get("kind")
        if kind == "manifest":
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            bundle.update({k: v for k, v in data.items()
                           if k not in {"records", "edges", "provenance", "artifacts", "versions"}})
            continue
        if kind in {"records", "edges", "provenance", "artifacts", "versions"} and isinstance(item.get("data"), dict):
            # accept both singular/plural section names
            section = kind
            bundle[section].append(item["data"])
        elif kind in {"record", "edge", "provenance", "artifact", "version"}:
            section = {"record": "records", "edge": "edges", "provenance": "provenance",
                       "artifact": "artifacts", "version": "versions"}[kind]
            if isinstance(item.get("data"), dict):
                bundle[section].append(item["data"])
        elif isinstance(item.get("records"), list) or isinstance(item.get("entity_type"), str):
            # tolerate a flat line-delimited record list
            bundle["records"].append(item)
        else:
            problems.append(f"line {line_no}: unknown kind {kind!r}")
    if problems:
        bundle["_problems"] = problems[:50]
    return bundle


class DataPlatform:
    """Unified facade: import, search, lineage, quality, backup, redaction."""

    def __init__(self, workspace: str | Path, *, db_path: str | Path | None = None,
                 auto_migrate: bool = True) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.store = DataStore(self.workspace, db_path=db_path, auto_migrate=auto_migrate)

    # -- status / migration ----------------------------------------------
    def status(self) -> dict[str, Any]:
        schema = self.store.schema_state()
        db_exists = self.store.db_path.exists()
        counts = self.store.counts() if db_exists and schema["schema_version"] else {
            "records": 0, "edges": 0, "provenance": 0, "artifacts": 0, "by_entity": {},
        }
        last_import = None
        if db_exists and schema["schema_version"]:
            raw = self.store.last_import()
            if raw:
                last_import = {
                    "batch_id": raw["batch_id"],
                    "imported_at": raw["imported_at"],
                    "source": raw["source"],
                    "format": raw["format"],
                    "record_count": raw["record_count"],
                    "edge_count": raw["edge_count"],
                    "artifact_count": raw["artifact_count"],
                }
        backups = backup_mod.list_backups(self.workspace)
        return {
            "platform": "data_platform",
            "schema_version_expected": DATA_PLATFORM_SCHEMA_VERSION,
            "workspace": str(self.workspace),
            "db_path": str(self.store.db_path),
            "db_bytes": self.store.db_path.stat().st_size if db_exists else 0,
            "initialized": bool(db_exists and schema["schema_version"] >= 1),
            "schema": schema,
            "fts": self._fts_info(),
            "counts": counts,
            "last_import": last_import,
            "backups": {"count": len(backups), "latest": backups[-1] if backups else None},
            "entities": list(ENTITY_TYPES),
            "generated_at": now_iso(),
        }

    def _fts_info(self) -> dict[str, Any]:
        if not self.store.db_path.exists():
            return {"available": False, "mode": ""}
        try:
            with self.store.connect() as conn:
                mode = self.store._fts_mode(conn)
            return {"available": bool(mode), "mode": mode}
        except Exception:  # noqa: BLE001
            return {"available": False, "mode": ""}

    def migrate(self, target_version: int | None = None) -> dict[str, Any]:
        before = self.store.schema_state()
        result = self.store.migrate(target_version)
        result["schema_version_before"] = before["schema_version"]
        result["schema_version_after"] = self.store.schema_state()["schema_version"]
        return result

    # -- import -----------------------------------------------------------
    def import_workspace(
        self,
        *,
        redact: bool = True,
        groups: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        report = _import_workspace(self.store, redact=redact, groups=groups)
        return report.to_dict()

    def import_file(self, path: str | Path, *, redact: bool = True) -> dict[str, Any]:
        source = Path(path).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"import file not found: {source}")
        text = source.read_text(encoding="utf-8")
        suffix = source.suffix.lower()
        if suffix == ".jsonl":
            bundle = parse_bundle_jsonl(text)
            if not (bundle.get("records") or bundle.get("edges") or bundle.get("artifacts")):
                raise ValueError("no importable records found in JSONL file")
            report = import_bundle(self.store, bundle, redact=redact)
        else:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                # try JSONL even with a .json extension
                bundle = parse_bundle_jsonl(text)
                report = import_bundle(self.store, bundle, redact=redact)
            else:
                if isinstance(data, list):
                    bundle = {"format": "partner.data_platform.records/v1", "records": data}
                elif isinstance(data, dict) and isinstance(data.get("records"), list):
                    bundle = data
                    if isinstance(data.get("bundle_sha256"), str) and data.get("format") == EXPORT_FORMAT:
                        from .models import sha256_json

                        expected = data["bundle_sha256"]
                        actual = sha256_json({
                            "records": data.get("records") or [],
                            "edges": data.get("edges") or [],
                            "provenance": data.get("provenance") or [],
                            "artifacts": data.get("artifacts") or [],
                            "versions": data.get("versions") or [],
                        })
                        if actual != expected:
                            raise ValueError(
                                "bundle_sha256 mismatch: export bundle is corrupt or was modified"
                            )
                elif isinstance(data, dict) and isinstance(data.get("entity_type"), str):
                    bundle = {"format": "partner.data_platform.records/v1", "records": [data]}
                else:
                    raise ValueError("unsupported import payload; expected export bundle or record list")
                report = import_bundle(self.store, bundle, redact=redact)
        out = report.to_dict()
        out["input"] = str(source)
        return out

    # -- read / search / lineage ------------------------------------------
    def search(
        self,
        query: str = "",
        *,
        entity_types: Sequence[str] | None = None,
        limit: int = 20,
        offset: int = 0,
        since: Any = None,
        until: Any = None,
    ) -> dict[str, Any]:
        since_epoch = to_epoch(since) if since is not None else None
        until_epoch = to_epoch(until) if until is not None else None
        if since is not None and since_epoch is None:
            raise ValueError(f"invalid 'since' timestamp: {since!r}")
        if until is not None and until_epoch is None:
            raise ValueError(f"invalid 'until' timestamp: {until!r}")
        return self.store.search(
            query, entity_types=entity_types, limit=limit, offset=offset,
            since=since_epoch, until=until_epoch,
        )

    def list_records(self, *, entity_type: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        return self.store.list_records(entity_type=entity_type, limit=limit, offset=offset)

    def get_record(self, record_id: str) -> dict[str, Any] | None:
        raw = self.store.get_record(record_id)
        if raw is None:
            return None
        return {
            "record_id": raw["record_id"],
            "entity_type": raw["entity_type"],
            "canonical_id": raw["canonical_id"],
            "title": raw["title"],
            "content_text": raw["content_text"],
            "status": raw["status"],
            "source_system": raw["source_system"],
            "source_ref": raw["source_ref"],
            "source_version": raw["source_version"],
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
            "version": raw["version"],
            "sha256": raw["sha256"],
            "redacted": bool(raw["redacted"]),
            "payload": json.loads(raw["payload_json"] or "{}"),
            "provenance": self._provenance(raw["record_id"]),
        }

    def _provenance(self, record_id: str) -> list[dict[str, Any]]:
        with self.store.connect() as conn:
            rows = conn.execute(
                "SELECT ref_type, ref, sha256, version, detail_json, created_at, "
                "json_extract(detail_json, '$.path') AS target_path "
                "FROM provenance_refs WHERE record_id = ? ORDER BY ref_id", (record_id,)
            ).fetchall()
        return [
            {"ref_type": r["ref_type"], "ref": r["ref"], "sha256": r["sha256"],
             "version": r["version"], "detail": json.loads(r["detail_json"] or "{}"),
             "created_at": r["created_at"]}
            for r in rows
        ]

    def lineage(self, record_id: str, *, direction: str = "both", depth: int = 2) -> dict[str, Any] | None:
        try:
            return self.store.lineage(record_id, direction=direction, depth=depth)
        except DataPlatformError as exc:
            raise ValueError(str(exc)) from exc

    # -- export / import --------------------------------------------------
    def export(
        self,
        *,
        fmt: str = "json",
        entity_types: Sequence[str] | None = None,
        since: Any = None,
        until: Any = None,
        limit: int = 20000,
        redact: bool = True,
    ) -> Any:
        since_epoch = to_epoch(since) if since is not None else None
        until_epoch = to_epoch(until) if until is not None else None
        if since is not None and since_epoch is None:
            raise ValueError(f"invalid 'since' timestamp: {since!r}")
        if until is not None and until_epoch is None:
            raise ValueError(f"invalid 'until' timestamp: {until!r}")
        bundle = self.store.export_bundle(
            entity_types=entity_types, since=since_epoch, until=until_epoch,
            limit=limit, redact=redact,
        )
        if fmt in {"json"}:
            return bundle
        if fmt in {"jsonl", "ndjson"}:
            from .backup import _bundle_to_jsonl

            return _bundle_to_jsonl(bundle)
        raise ValueError(f"unsupported export format: {fmt!r}")

    # -- quality / backup / redaction / retention -------------------------
    def quality(
        self,
        *,
        retention_policy: Mapping[str, int | None] | None = None,
        strict: bool = False,
        check_file_hashes: bool = True,
    ) -> dict[str, Any]:
        if self.store.db_path.exists() and self.store.auto_migrate:
            self.store.ensure_ready()
        report = run_quality(
            self.store, retention_policy=retention_policy,
            check_file_hashes=check_file_hashes,
        )
        report["strict"] = strict
        if strict:
            report["ok"] = report["strict_ok"]
        return report

    def backup(
        self,
        *,
        out_dir: str | Path | None = None,
        label: str = "",
        include_artifacts: bool = True,
        redact: bool = True,
    ) -> dict[str, Any]:
        return backup_mod.create_backup(
            self.store, out_dir=out_dir, label=label,
            include_artifacts=include_artifacts, redact=redact,
        )

    def verify_backup(self, backup_dir: str | Path) -> dict[str, Any]:
        return backup_mod.verify_backup(backup_dir)

    def restore(
        self,
        backup_dir: str | Path,
        *,
        verify_only: bool = False,
        overwrite: bool = True,
    ) -> dict[str, Any]:
        return backup_mod.restore_backup(
            backup_dir, self.workspace, verify_only=verify_only, overwrite=overwrite,
        )

    def list_backups(self, root: str | Path | None = None) -> list[dict[str, Any]]:
        return backup_mod.list_backups(self.workspace, root=root)

    def redact(self, *, dry_run: bool = False, entity_types: Sequence[str] | None = None) -> dict[str, Any]:
        if self.store.db_path.exists() and self.store.auto_migrate:
            self.store.ensure_ready()
        return self.store.redact_existing(dry_run=dry_run, entity_types=entity_types)

    def retention(
        self,
        policy: Mapping[str, int | None] | None = None,
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        if self.store.db_path.exists() and self.store.auto_migrate:
            self.store.ensure_ready()
        return self.store.apply_retention(policy, dry_run=dry_run)

    def delete(self, record_ids: Sequence[str], *, reason: str = "manual") -> dict[str, Any]:
        return self.store.delete_records(record_ids, reason=reason)


__all__ = ["DataPlatform", "IMPORT_GROUPS", "parse_bundle_jsonl"]
