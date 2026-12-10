"""Local Host API + Python SDK (G10).

A stable, token-authenticated surface for external programs to drive Partner
without the browser UI:

* ``GET  /api/host/health``              — liveness/version (no token)
* ``GET  /api/host/capabilities``        — endpoints, modes, features (token)
* ``POST /api/host/jobs``                — submit one work Job (token)
* ``GET  /api/host/jobs/<job_id>``       — status/result (token)
* ``GET  /api/host/jobs/<job_id>/events``— bounded JSON event list (token)
* ``GET  /api/host/jobs/<job_id>/events/stream`` — SSE replay (token)

Token: ``PARTNER_HOST_TOKEN`` or ``<workspace>/state/host/token`` (0600).
Missing token = 503 (fail closed), wrong token = 401.  The browser session/CSRF
mechanism is intentionally not used here; ``partner.web.auth`` exempts
``/api/host/`` from CSRF but Origin checks still apply.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    from flask import jsonify, request
    _HAVE_FLASK = True
except Exception:  # pragma: no cover - Flask is a web dependency
    _HAVE_FLASK = False

JOB_ID_RE = re.compile(r"^job_[A-Za-z0-9_]+$")
TOKEN_ENV = "PARTNER_HOST_TOKEN"
TOKEN_REL = Path("state") / "host" / "token"
MAX_EVENT_LIMIT = 500
HOST_API_VERSION = 1
CAPABILITIES = {
    "api_version": HOST_API_VERSION,
    "submit_modes": ["project_iteration", "direct_answer"],
    "endpoints": {
        "health": "GET /api/host/health",
        "capabilities": "GET /api/host/capabilities",
        "submit": "POST /api/host/jobs",
        "status": "GET /api/host/jobs/<job_id>",
        "events": "GET /api/host/jobs/<job_id>/events",
        "events_stream": "GET /api/host/jobs/<job_id>/events/stream",
    },
    "supports": ["job_submit", "job_status", "event_replay", "sse_replay"],
}


class HostAuthError(RuntimeError):
    def __init__(self, message: str, *, status: int = 401) -> None:
        super().__init__(message)
        self.status = status


def token_path(workspace: str | Path) -> Path:
    return Path(workspace).expanduser() / TOKEN_REL


def read_host_token(workspace: str | Path) -> str:
    env = str(os.environ.get(TOKEN_ENV) or "").strip()
    if env:
        return env
    path = token_path(workspace)
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_host_token(workspace: str | Path) -> str:
    """Create a 0600 host token under the workspace when none exists."""

    existing = read_host_token(workspace)
    if existing:
        return existing
    path = token_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = "host_" + secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


def _presented_token() -> str:
    auth = str(request.headers.get("Authorization") or "")
    if auth.startswith("Bearer "):
        return auth[len("Bearer "):].strip()
    return str(request.headers.get("X-Host-Token") or "").strip()


def _require_token(workspace: str | Path) -> None:
    expected = read_host_token(workspace)
    if not expected:
        raise HostAuthError(
            f"host API token is not configured ({TOKEN_ENV} or {TOKEN_REL}); "
            "run `python -m partner.web.host_api --init-token --workspace <ws>`",
            status=503)
    presented = _presented_token()
    if not presented or not hmac.compare_digest(presented, expected):
        raise HostAuthError("invalid or missing host token", status=401)


def _workspace(app: Any) -> Path:
    return Path(str(app.config.get("PARTNER_WORKSPACE") or "")).expanduser().resolve()


def _read_job(workspace: Path, job_id: str) -> Optional[Dict[str, Any]]:
    if not JOB_ID_RE.match(job_id):
        return None
    path = workspace / "state" / "application" / "jobs" / f"{job_id}.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _event_rows(workspace: Path, job_id: str, *, since: int = 0,
                limit: int = MAX_EVENT_LIMIT) -> List[Dict[str, Any]]:
    if not JOB_ID_RE.match(job_id):
        return []
    path = workspace / "state" / "run_logs" / job_id / "events.jsonl"
    if not path.is_file():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            seq = int(event.get("seq") or (len(rows) + 1))
            if seq <= since:
                continue
            rows.append({
                "seq": seq,
                "at": str(event.get("at") or event.get("ts") or ""),
                "event_type": str(event.get("event_type") or event.get("kind") or ""),
                "status": str(event.get("status") or ""),
                "node_id": str(event.get("node_id") or ""),
                "summary": str(event.get("summary") or "")[:500],
            })
    except OSError:
        return []
    return rows[-max(1, min(int(limit), MAX_EVENT_LIMIT)):]


def register_host_routes(app: Any) -> None:
    if not _HAVE_FLASK:
        return
    workspace_getter: Callable[[], Path] = lambda: _workspace(app)

    @app.errorhandler(HostAuthError)
    def _host_auth_error(exc: HostAuthError):  # noqa: ANN202
        return jsonify({"error": str(exc), "auth": "host-token"}), exc.status

    @app.get("/api/host/health")
    def host_health():  # noqa: ANN202
        from partner import __version__

        return jsonify({"ok": True, "service": "partner-host",
                        "api_version": HOST_API_VERSION, "version": __version__})

    @app.get("/api/host/capabilities")
    def host_capabilities():  # noqa: ANN202
        _require_token(workspace_getter())
        from partner import __version__

        return jsonify({"ok": True, "version": __version__,
                        "workspace": str(workspace_getter()), **CAPABILITIES})

    @app.post("/api/host/jobs")
    def host_submit_job():  # noqa: ANN202
        ws = workspace_getter()
        _require_token(ws)
        body = request.get_json(silent=True) or {}
        text = str(body.get("message") or body.get("text") or "").strip()
        if not text:
            return jsonify({"error": "message is required"}), 400
        mode = str(body.get("mode") or "project_iteration").strip()
        if mode not in CAPABILITIES["submit_modes"]:
            return jsonify({"error": f"unsupported mode: {mode}"}), 400
        from partner.application.orchestrator import orchestrate_submit
        from partner.web.api import _intent_contract_for_mode

        contract = dict(_intent_contract_for_mode(mode, text) or {})
        contract["entry"] = "turn"
        contract["channel"] = "host"
        contract["report_policy"] = "none"
        contract["host_api"] = {"api_version": HOST_API_VERSION,
                                "client": str(body.get("client") or "")[:80]}
        try:
            result = orchestrate_submit(
                workspace_root=str(ws), text=text, channel="host",
                sender_id="host-api", sender_name="Host API",
                persona_hint="01", project_id="", mode=mode, scope="",
                execution_constraints=dict(contract.get("execution_constraints") or {}),
                attachments=None, report_policy="none",
                request_id="host_" + secrets.token_hex(8),
                subject_allowed_instances=["01"], subject_id="host-api",
                attachments_signature=None, intent_contract=contract,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced as a host error
            return jsonify({"error": f"submit failed: {type(exc).__name__}: {exc}"}), 500
        job_id = str(getattr(result, "job_id", "") or "")
        if not job_id:
            answer = str(getattr(result, "message", "") or "")
            if mode == "direct_answer" and answer:
                return jsonify({"ok": True, "status": "completed",
                                "answer": answer, "job_id": ""}), 200
            return jsonify({"error": str(getattr(result, "message", "") or "submit rejected"),
                            "status": str(getattr(result, "status", "") or ""),
                            "job_id": ""}), 409
        return jsonify({"ok": True, "job_id": job_id,
                        "status": "queued", "api_version": HOST_API_VERSION,
                        "links": {"status": f"/api/host/jobs/{job_id}",
                                  "events": f"/api/host/jobs/{job_id}/events"}}), 202

    @app.get("/api/host/jobs/<job_id>")
    def host_job_status(job_id: str):  # noqa: ANN202
        ws = workspace_getter()
        _require_token(ws)
        job = _read_job(ws, job_id)
        if job is None:
            return jsonify({"error": "job not found"}), 404
        return jsonify({
            "ok": True, "job_id": job_id,
            "status": str(job.get("status") or ""),
            "flow_type": str(job.get("flow_type") or ""),
            "created_at": str(job.get("created_at") or ""),
            "updated_at": str(job.get("updated_at") or ""),
            "error": str(job.get("error") or ""),
            "turn_reply": str((job.get("metadata") or {}).get("turn_reply") or "")[:4000],
            "goal": list((job.get("intent_contract") or {}).get("goal") or [])[:8],
        })

    @app.get("/api/host/jobs/<job_id>/events")
    def host_job_events(job_id: str):  # noqa: ANN202
        ws = workspace_getter()
        _require_token(ws)
        if _read_job(ws, job_id) is None:
            return jsonify({"error": "job not found"}), 404
        try:
            since = int(request.args.get("since_seq") or 0)
            limit = int(request.args.get("limit") or MAX_EVENT_LIMIT)
        except ValueError:
            return jsonify({"error": "since_seq/limit must be integers"}), 400
        rows = _event_rows(ws, job_id, since=since, limit=limit)
        return jsonify({"ok": True, "job_id": job_id, "events": rows,
                        "next_since_seq": (rows[-1]["seq"] if rows else since)})

    @app.get("/api/host/jobs/<job_id>/events/stream")
    def host_job_events_stream(job_id: str):  # noqa: ANN202
        ws = workspace_getter()
        _require_token(ws)
        if _read_job(ws, job_id) is None:
            return jsonify({"error": "job not found"}), 404
        rows = _event_rows(ws, job_id, since=0, limit=MAX_EVENT_LIMIT)

        def generate():  # noqa: ANN202
            for row in rows:
                yield f"id: {row['seq']}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
            yield "event: end\ndata: {}\n\n"

        return app.response_class(generate(), mimetype="text/event-stream")


class PartnerHostClient:
    """Minimal Python SDK for the local Host API (stdlib only)."""

    def __init__(self, base_url: str = "http://127.0.0.1:8765", *,
                 token: str = "", timeout: float = 30.0,
                 transport: Optional[Callable[[str, str, Optional[dict]], tuple[int, Any]]] = None) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.token = str(token or "")
        self.timeout = float(timeout)
        self._transport = transport

    def _request(self, method: str, path: str, payload: Optional[dict] = None) -> Any:
        if self._transport is not None:
            status, body = self._transport(method, path, payload)
            return body if status < 400 else {"error": body, "_status": status}
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:  # noqa: PERF203
            try:
                body = json.loads(exc.read().decode("utf-8"))
            except Exception:  # noqa: BLE001
                body = {"error": str(exc)}
            body["_status"] = exc.code
            return body
        except urllib.error.URLError as exc:
            raise ConnectionError(f"host API unreachable: {exc}") from exc

    def health(self) -> Dict[str, Any]:
        return self._request("GET", "/api/host/health")

    def capabilities(self) -> Dict[str, Any]:
        return self._request("GET", "/api/host/capabilities")

    def submit_job(self, message: str, *, mode: str = "project_iteration",
                   client: str = "partner-host-sdk") -> Dict[str, Any]:
        return self._request("POST", "/api/host/jobs",
                             {"message": message, "mode": mode, "client": client})

    def job(self, job_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/api/host/jobs/{job_id}")

    def events(self, job_id: str, *, since_seq: int = 0, limit: int = 200) -> Dict[str, Any]:
        return self._request("GET", f"/api/host/jobs/{job_id}/events"
                             f"?since_seq={int(since_seq)}&limit={int(limit)}")

    def wait(self, job_id: str, *, timeout: float = 600.0,
             interval: float = 2.0) -> Dict[str, Any]:
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            value = self.job(job_id)
            if str(value.get("status") or "") in {"completed", "failed", "cancelled"}:
                return value
            time.sleep(max(0.2, float(interval)))
        return {**self.job(job_id), "timeout": True}


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Partner Host API token helper")
    parser.add_argument("--init-token", action="store_true")
    parser.add_argument("--workspace", default=os.environ.get("PARTNER_WORKSPACE", ""))
    args = parser.parse_args(argv)
    if not args.workspace:
        raise SystemExit("--workspace or PARTNER_WORKSPACE is required")
    if args.init_token:
        token = ensure_host_token(args.workspace)
        print(f"host token ready at {token_path(args.workspace)} (len={len(token)})")
        return 0
    print(token_path(args.workspace))
    return 0


__all__ = ["CAPABILITIES", "HostAuthError", "PartnerHostClient", "ensure_host_token",
           "read_host_token", "register_host_routes", "token_path"]

if __name__ == "__main__":
    raise SystemExit(main())
