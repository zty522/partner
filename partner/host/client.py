"""Minimal Python SDK for the Partner Host API (stdlib only).

Shared by the web host routes' clients and the desktop remote extension.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional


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
