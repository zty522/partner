"""Data base HTTP API (``/api/data/*``).

Additive module: the app factory wires :func:`register_data_routes`; this file
never edits ``partner/web/app.py``.

Security posture
----------------
* Every route requires a browser session (``install_auth`` provides the
  session and rejects non-GET requests without ``X-CSRF``; the CSRF gate is
  global and is asserted in tests).
* The API never accepts arbitrary filesystem paths: imports are either the
  workspace projection (``source="workspace"``) or an inline bundle; backups
  are written under the workspace backup root; restores only accept a backup
  directory inside that root.  The CLI keeps arbitrary paths for local ops.
* Exports are always redacted; ``redact=false`` is rejected (fail closed).
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

try:
    from flask import current_app, jsonify, request, session
    _HAVE_FLASK = True
except Exception:  # pragma: no cover
    _HAVE_FLASK = False

_log = logging.getLogger("partner.web.data_api")

MAX_INLINE_BODY_BYTES = 8 * 1024 * 1024


def _workspace() -> Path:
    raw = (current_app.config.get("PARTNER_WORKSPACE")
           or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    return Path(str(raw)).expanduser().resolve()


def _require_session() -> None:
    if not session.get("subject"):
        raise PermissionError("not authenticated")


def _platform() -> Any:
    from partner.data_platform.service import DataPlatform

    return DataPlatform(_workspace())


def _backup_root() -> Path:
    from partner.data_platform.backup import backup_root

    return backup_root(_workspace())


def _safe_backup_dir(backup_id: str = "", backup_dir: str = "") -> Path:
    """Resolve a backup directory strictly inside the workspace backup root."""
    root = _backup_root().resolve()
    if backup_dir:
        candidate = Path(str(backup_dir)).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve()
    elif backup_id:
        if "/" in backup_id or "\\" in backup_id or backup_id in {".", ".."}:
            raise ValueError("invalid backup_id")
        resolved = (root / backup_id).resolve()
    else:
        raise ValueError("backup_id or backup_dir is required")
    if resolved != root and root not in resolved.parents:
        raise ValueError("backup path must stay inside the workspace backup root")
    if not resolved.is_dir():
        raise FileNotFoundError(f"backup not found: {resolved.name}")
    return resolved


def register_data_routes(app: Any) -> None:
    if not _HAVE_FLASK:
        return

    @app.errorhandler(PermissionError)
    def _unauth(exc: PermissionError):  # noqa: ANN202
        return jsonify({"error": str(exc)}), 401

    def _bad_request(exc: Exception):  # noqa: ANN202
        return jsonify({"error": str(exc)}), 400

    @app.get("/api/data/status")
    def data_status():  # noqa: ANN202
        _require_session()
        return jsonify(_platform().status())

    @app.get("/api/data/quality")
    def data_quality():  # noqa: ANN202
        _require_session()
        strict = str(request.args.get("strict") or "").lower() in {"1", "true", "yes"}
        no_hash = str(request.args.get("no_file_hashes") or "").lower() in {"1", "true", "yes"}
        return jsonify(_platform().quality(strict=strict, check_file_hashes=not no_hash))

    @app.get("/api/data/search")
    def data_search():  # noqa: ANN202
        _require_session()
        q = request.args.get("q") or ""
        types = [t.strip() for t in (request.args.get("type") or "").split(",") if t.strip()]
        types += [t.strip() for t in request.args.getlist("types") if t.strip()]
        try:
            limit = int(request.args.get("limit") or 20)
            offset = int(request.args.get("offset") or 0)
        except ValueError:
            return _bad_request(ValueError("limit/offset must be integers"))
        try:
            result = _platform().search(
                q, entity_types=types or None, limit=limit, offset=offset,
                since=request.args.get("since") or None,
                until=request.args.get("until") or None,
            )
        except (ValueError, Exception) as exc:  # noqa: BLE001
            from partner.data_platform.store import DataPlatformError

            if isinstance(exc, (ValueError, DataPlatformError)):
                return _bad_request(exc)
            raise
        return jsonify(result)

    @app.get("/api/data/records/<path:record_id>")
    def data_record(record_id: str):  # noqa: ANN202
        _require_session()
        record = _platform().get_record(record_id)
        if record is None:
            return jsonify({"error": f"record not found: {record_id}"}), 404
        return jsonify(record)

    @app.get("/api/data/lineage/<path:record_id>")
    def data_lineage(record_id: str):  # noqa: ANN202
        _require_session()
        direction = request.args.get("direction") or "both"
        try:
            depth = int(request.args.get("depth") or 2)
        except ValueError:
            return _bad_request(ValueError("depth must be an integer"))
        try:
            result = _platform().lineage(record_id, direction=direction, depth=depth)
        except ValueError as exc:
            return _bad_request(exc)
        if result is None:
            return jsonify({"error": f"record not found: {record_id}"}), 404
        return jsonify(result)

    @app.get("/api/data/export")
    def data_export():  # noqa: ANN202
        _require_session()
        fmt = (request.args.get("format") or "json").lower()
        if fmt not in {"json", "jsonl"}:
            return _bad_request(ValueError("format must be json or jsonl"))
        raw_redact = request.args.get("redact")
        if raw_redact is not None and str(raw_redact).lower() in {"0", "false", "no"}:
            return jsonify({"error": "API export is always redacted; use the local CLI for raw exports"}), 400
        types = [t.strip() for t in (request.args.get("types") or "").split(",") if t.strip()]
        try:
            limit = int(request.args.get("limit") or 20000)
        except ValueError:
            return _bad_request(ValueError("limit must be an integer"))
        try:
            payload = _platform().export(
                fmt=fmt, entity_types=types or None,
                since=request.args.get("since") or None,
                until=request.args.get("until") or None,
                limit=limit, redact=True,
            )
        except ValueError as exc:
            return _bad_request(exc)
        if fmt == "jsonl":
            from flask import Response

            return Response(payload, mimetype="application/x-ndjson; charset=utf-8")
        return jsonify(payload)

    @app.post("/api/data/import")
    def data_import():  # noqa: ANN202
        _require_session()
        if request.content_length and request.content_length > MAX_INLINE_BODY_BYTES:
            return jsonify({"error": "request body too large"}), 413
        body = request.get_json(silent=True) or {}
        source = str(body.get("source") or "workspace")
        redact = body.get("redact", True)
        if redact is False:
            return jsonify({"error": "API import always redacts; use the local CLI for raw import"}), 400
        try:
            platform = _platform()
            if source == "workspace":
                groups = body.get("groups")
                if groups is not None and not isinstance(groups, list):
                    return _bad_request(ValueError("groups must be a list"))
                result = platform.import_workspace(redact=True, groups=groups)
            elif source == "bundle":
                bundle = body.get("bundle")
                if not isinstance(bundle, dict):
                    return _bad_request(ValueError("bundle object is required for source=bundle"))
                import json as _json

                from partner.data_platform.importers import import_bundle

                report = import_bundle(platform.store, bundle, redact=True)
                result = report.to_dict()
                result["input"] = "inline"
                _ = _json
            else:
                return _bad_request(ValueError("source must be 'workspace' or 'bundle'"))
        except (ValueError, Exception) as exc:  # noqa: BLE001
            from partner.data_platform.store import DataPlatformError

            if isinstance(exc, (ValueError, DataPlatformError)):
                return _bad_request(exc)
            raise
        return jsonify(result), 202

    @app.get("/api/data/backups")
    def data_backups():  # noqa: ANN202
        _require_session()
        rows = _platform().list_backups()
        return jsonify({"backups": rows, "count": len(rows), "backup_root": str(_backup_root())})

    @app.post("/api/data/backup")
    def data_backup():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        root = _backup_root()
        out_dir = None
        if body.get("out_dir"):
            candidate = Path(str(body["out_dir"])).expanduser()
            if candidate.is_absolute():
                return _bad_request(ValueError("out_dir must be relative to the workspace backup root"))
            resolved = (root / candidate).resolve()
            ws = _workspace()
            if resolved != ws and ws not in resolved.parents:
                return _bad_request(ValueError("out_dir must stay inside the workspace"))
            out_dir = resolved
        try:
            manifest = _platform().backup(
                out_dir=out_dir, label=str(body.get("label") or ""),
                include_artifacts=body.get("include_artifacts", True) is not False,
                redact=True,
            )
        except Exception as exc:  # noqa: BLE001
            from partner.data_platform.backup import BackupError

            if isinstance(exc, BackupError):
                return jsonify({"error": str(exc)}), 409
            raise
        return jsonify(manifest), 201

    @app.get("/api/data/backups/<backup_id>/verify")
    def data_backup_verify(backup_id: str):  # noqa: ANN202
        _require_session()
        try:
            directory = _safe_backup_dir(backup_id=backup_id)
        except (ValueError, FileNotFoundError) as exc:
            return jsonify({"error": str(exc)}), 400 if isinstance(exc, ValueError) else 404
        report = _platform().verify_backup(directory)
        report["backup_dir"] = str(directory)
        return jsonify(report), 200 if report["ok"] else 422

    @app.post("/api/data/restore")
    def data_restore():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        try:
            directory = _safe_backup_dir(
                backup_id=str(body.get("backup_id") or ""),
                backup_dir=str(body.get("backup_dir") or ""),
            )
        except (ValueError, FileNotFoundError) as exc:
            return jsonify({"error": str(exc)}), 400 if isinstance(exc, ValueError) else 404
        verify_only = bool(body.get("verify_only"))
        overwrite = body.get("overwrite", True) is not False
        try:
            report = _platform().restore(directory, verify_only=verify_only, overwrite=overwrite)
        except Exception as exc:  # noqa: BLE001
            from partner.data_platform.backup import BackupCorruptionError

            if isinstance(exc, BackupCorruptionError):
                return jsonify({"error": str(exc), "corruption": True}), 422
            raise
        return jsonify(report)

    @app.post("/api/data/redact")
    def data_redact():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        types = body.get("entity_types") or None
        if types is not None and not isinstance(types, list):
            return _bad_request(ValueError("entity_types must be a list"))
        try:
            result = _platform().redact(dry_run=bool(body.get("dry_run")), entity_types=types)
        except ValueError as exc:
            return _bad_request(exc)
        return jsonify(result)

    @app.post("/api/data/retention")
    def data_retention():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        policy = body.get("policy")
        if policy is not None and not isinstance(policy, dict):
            return _bad_request(ValueError("policy must be an object"))
        if policy is None and body.get("days") is not None:
            from partner.data_platform.models import ENTITY_TYPES

            policy = {entity: int(body["days"]) for entity in ENTITY_TYPES}
        try:
            result = _platform().retention(policy, dry_run=bool(body.get("dry_run")))
        except (ValueError, Exception) as exc:  # noqa: BLE001
            from partner.data_platform.store import DataPlatformError

            if isinstance(exc, (ValueError, DataPlatformError, TypeError)):
                return _bad_request(exc)
            raise
        return jsonify(result)

    @app.post("/api/data/delete")
    def data_delete():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        ids = body.get("record_ids")
        if not isinstance(ids, list) or not ids:
            return _bad_request(ValueError("record_ids list is required"))
        ids = [str(item) for item in ids][:200]
        result = _platform().delete(ids, reason=str(body.get("reason") or "api"))
        return jsonify(result)

    @app.post("/api/data/migrate")
    def data_migrate():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        target = body.get("target")
        if target is not None and not isinstance(target, int):
            return _bad_request(ValueError("target must be an integer"))
        try:
            result = _platform().migrate(target)
        except Exception as exc:  # noqa: BLE001
            from partner.data_platform.store import DataPlatformError

            if isinstance(exc, (DataPlatformError, ValueError)):
                return _bad_request(exc)
            raise
        return jsonify(result)


__all__ = ["register_data_routes"]
