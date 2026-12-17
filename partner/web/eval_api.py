"""Evaluation base HTTP API (``/api/eval/*``).

Additive module: the app factory wires :func:`register_eval_routes`; this file
never edits ``partner/web/app.py``.  Every route requires a browser session;
non-GET requests are protected by the global ``install_auth`` CSRF gate.
Suites can be registered at runtime (immutable per suite/version), runs are
executed synchronously (deterministic checks are fast), and gates return the
decision plus a persisted evidence JSON.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

try:
    from flask import Response, current_app, jsonify, request, session
    _HAVE_FLASK = True
except Exception:  # pragma: no cover
    _HAVE_FLASK = False

_log = logging.getLogger("partner.web.eval_api")


def _workspace() -> Path:
    raw = (current_app.config.get("PARTNER_WORKSPACE")
           or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    return Path(str(raw)).expanduser().resolve()


def _require_session() -> None:
    if not session.get("subject"):
        raise PermissionError("not authenticated")


def _platform() -> Any:
    from partner.eval_platform.service import EvalPlatform

    return EvalPlatform(_workspace())


def _validate_run_id(run_id: str) -> str:
    from partner.eval_platform.service import _validate_run_id as validate

    return validate(run_id)


def register_eval_routes(app: Any) -> None:
    if not _HAVE_FLASK:
        return

    @app.errorhandler(PermissionError)
    def _unauth(exc: PermissionError):  # noqa: ANN202
        return jsonify({"error": str(exc)}), 401

    def _handle(exc: Exception):  # noqa: ANN202
        from partner.eval_platform.models import SuiteValidationError
        from partner.eval_platform.registry import SuiteNotFoundError

        if isinstance(exc, SuiteNotFoundError):
            return jsonify({"error": str(exc)}), 404
        if isinstance(exc, FileNotFoundError):
            return jsonify({"error": str(exc)}), 404
        if isinstance(exc, (ValueError, SuiteValidationError)):
            return jsonify({"error": str(exc)}), 400
        raise exc

    # -- suites -----------------------------------------------------------
    @app.get("/api/eval/suites")
    def eval_suites():  # noqa: ANN202
        _require_session()
        platform = _platform()
        suite_id = request.args.get("suite_id") or ""
        rows = platform.list_suites(suite_id=suite_id)
        return jsonify({"suites": rows, "count": len(rows)})

    @app.get("/api/eval/suites/<suite_id>")
    def eval_suite_detail(suite_id: str):  # noqa: ANN202
        _require_session()
        platform = _platform()
        try:
            versions = platform.registry.versions(suite_id)
            suite = platform.get_suite(suite_id, request.args.get("version") or None)
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        return jsonify({"suite_id": suite_id, "versions": versions, "suite": suite})

    @app.post("/api/eval/suites")
    def eval_suite_register():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        suite = body.get("suite")
        if not isinstance(suite, dict):
            return jsonify({"error": "suite object is required"}), 400
        try:
            result = _platform().register_suite(suite, overwrite=bool(body.get("overwrite")))
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        return jsonify(result), 201 if result.get("registered") else 200

    # -- runs -------------------------------------------------------------
    @app.get("/api/eval/runs")
    def eval_runs():  # noqa: ANN202
        _require_session()
        try:
            limit = int(request.args.get("limit") or 20)
        except ValueError:
            return jsonify({"error": "limit must be an integer"}), 400
        rows = _platform().list_runs(limit=limit, suite_id=request.args.get("suite_id") or "")
        return jsonify({"runs": rows, "count": len(rows)})

    @app.post("/api/eval/runs")
    def eval_run_create():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        suite_id = str(body.get("suite_id") or "").strip()
        if not suite_id:
            return jsonify({"error": "suite_id is required"}), 400
        version = body.get("version")
        seed = body.get("seed", 0)
        config = body.get("config") if isinstance(body.get("config"), dict) else None
        try:
            seed_int = int(seed)
        except (TypeError, ValueError):
            return jsonify({"error": "seed must be an integer"}), 400
        try:
            import time as _time

            run_id = str(body.get("run_id") or "").strip()
            if run_id:
                run_id = _validate_run_id(run_id)
            result = _platform().run(suite_id, version, seed=seed_int, config=config,
                                     run_id=run_id or None)
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        _ = _time
        return jsonify(result), 201

    @app.get("/api/eval/runs/<run_id>")
    def eval_run_get(run_id: str):  # noqa: ANN202
        _require_session()
        try:
            run = _platform().get_run(run_id)
        except ValueError as exc:
            return _handle(exc)
        if run is None:
            return jsonify({"error": f"run not found: {run_id}"}), 404
        return jsonify(run)

    @app.get("/api/eval/runs/<run_id>/report")
    def eval_run_report(run_id: str):  # noqa: ANN202
        _require_session()
        fmt = (request.args.get("format") or "markdown").lower()
        if fmt in {"md", "markdown"}:
            fmt = "md"
        elif fmt == "json":
            pass
        else:
            return jsonify({"error": "format must be md or json"}), 400
        try:
            result = _platform().report(run_id, fmt=fmt)
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        if fmt == "md":
            return Response(result["markdown"], mimetype="text/markdown; charset=utf-8")
        return jsonify(result["json"])

    @app.post("/api/eval/runs/<run_id>/replay")
    def eval_run_replay(run_id: str):  # noqa: ANN202
        _require_session()
        try:
            report = _platform().replay(run_id)
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        return jsonify(report), 200 if report.get("matched") else 409

    @app.post("/api/eval/replay")
    def eval_replay():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        run_id = str(body.get("run_id") or "").strip()
        if not run_id:
            return jsonify({"error": "run_id is required"}), 400
        try:
            report = _platform().replay(run_id)
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        return jsonify(report), 200 if report.get("matched") else 409

    # -- compare ----------------------------------------------------------
    @app.post("/api/eval/compare")
    def eval_compare():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        base = str(body.get("base_run_id") or "").strip()
        candidate = str(body.get("candidate_run_id") or "").strip()
        if not base or not candidate:
            return jsonify({"error": "base_run_id and candidate_run_id are required"}), 400
        try:
            result = _platform().compare_runs(base, candidate)
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        return jsonify(result)

    # -- gate -------------------------------------------------------------
    @app.post("/api/eval/gate")
    def eval_gate():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        run_id = str(body.get("run_id") or "").strip()
        if not run_id:
            return jsonify({"error": "run_id is required"}), 400
        base = str(body.get("base_run_id") or "").strip() or None
        thresholds = body.get("thresholds")
        if thresholds is not None and not isinstance(thresholds, dict):
            return jsonify({"error": "thresholds must be an object"}), 400
        try:
            result = _platform().gate(run_id, base_run_id=base, thresholds=thresholds)
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        decision = result["decision"]
        status = 200 if decision.get("verdict") == "pass" else 422 if decision.get("verdict") == "fail" else 500
        return jsonify(result), status

    @app.post("/api/eval/run-and-gate")
    def eval_run_and_gate():  # noqa: ANN202
        _require_session()
        body = request.get_json(silent=True) or {}
        suite_id = str(body.get("suite_id") or "").strip()
        if not suite_id:
            return jsonify({"error": "suite_id is required"}), 400
        try:
            seed = int(body.get("seed") or 0)
        except (TypeError, ValueError):
            return jsonify({"error": "seed must be an integer"}), 400
        base = str(body.get("base_run_id") or "").strip() or None
        thresholds = body.get("thresholds") if isinstance(body.get("thresholds"), dict) else None
        try:
            result = _platform().run_and_gate(
                suite_id, body.get("version"), seed=seed, base_run_id=base,
                thresholds=thresholds,
            )
        except Exception as exc:  # noqa: BLE001
            return _handle(exc)
        decision = result["decision"]
        status = 200 if decision.get("verdict") == "pass" else 422 if decision.get("verdict") == "fail" else 500
        return jsonify(result), status

    # -- evidence ---------------------------------------------------------
    @app.get("/api/eval/evidence")
    def eval_evidence_list():  # noqa: ANN202
        _require_session()
        try:
            limit = int(request.args.get("limit") or 20)
        except ValueError:
            return jsonify({"error": "limit must be an integer"}), 400
        rows = _platform().list_evidence(limit=limit)
        return jsonify({"evidence": rows, "count": len(rows)})

    @app.get("/api/eval/evidence/<evidence_id>")
    def eval_evidence_get(evidence_id: str):  # noqa: ANN202
        _require_session()
        try:
            evidence = _platform().get_evidence(evidence_id)
        except ValueError as exc:
            return _handle(exc)
        if evidence is None:
            return jsonify({"error": f"evidence not found: {evidence_id}"}), 404
        return jsonify(evidence)


__all__ = ["register_eval_routes"]
