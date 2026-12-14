#!/usr/bin/env python3
"""Local Computer Use bridge (stdlib only; no DSH dependency).

Pair:
  python scripts/cua_bridge.py --server http://127.0.0.1:8765 \
      --pairing-token <one-time-token> --backend fake --apps fake,notepad

The bridge registers with a one-time pairing token, receives a bridge token,
then heartbeats and long-polls for approved actions.  It cannot approve its own
actions: the server only queues an action after a web-session approval.

Backends:
  fake   deterministic local backend for pairing/approval/audit verification
  real   adapter interface (subclass RealBackend or pass module:Class via
         --real-backend); this file does not ship OS automation libraries.
"""
from __future__ import annotations

import argparse
import base64
import importlib
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any


def _solid_png(width: int = 8, height: int = 8, color: tuple[int, int, int] = (240, 240, 240)) -> bytes:
    """Small valid PNG with no external dependency (for fake-backend evidence)."""
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _b64_png(width: int = 8, height: int = 8) -> str:
    return base64.b64encode(_solid_png(width, height)).decode("ascii")


class FakeBackend:
    """Deterministic fake backend: records executed actions and returns a screenshot."""

    def __init__(self, *, delay: float = 0.0, screenshot: bool = True,
                 size: int = 8) -> None:
        self.delay = float(delay)
        self.screenshot = bool(screenshot)
        self.size = int(size)
        self.executed: list[dict[str, Any]] = []

    def execute(self, app: str, action: str, params: dict[str, Any]) -> dict[str, Any]:
        started = time.time()
        self.executed.append({"app": app, "action": action, "params": params})
        if self.delay:
            time.sleep(self.delay)
        if action == "wait":
            time.sleep(min(float(params.get("seconds") or 0), 5.0))
        text = f"fake backend executed {action} on {app}"
        if action == "type":
            text += f": {params.get('text', '')}"
        result: dict[str, Any] = {
            "ok": True,
            "text": text,
            "elapsed_ms": int((time.time() - started) * 1000),
        }
        if self.screenshot:
            result["screenshot_base64"] = _b64_png(self.size, self.size)
            result["redact_regions"] = params.get("redact_regions") or []
        return result


class RealBackend:
    """Interface for a real local OS automation backend.

    Implement ``execute(app, action, params)`` and return a dict with ``ok``,
    ``text``, optional ``error`` and optional ``screenshot_base64``.  Keep
    secrets out of ``text``; the server redacts/records them anyway.
    """

    def execute(self, app: str, action: str, params: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError(
            "RealBackend is an adapter interface: supply a platform implementation "
            "(e.g. pyautogui/mss/UIAutomation) with --real-backend module:Class"
        )


class BridgeClient:
    def __init__(self, server: str, *, bridge_token: str = "", pairing_token: str = "",
                 apps: list[str] | None = None, name: str = "local-bridge",
                 platform: str = "", backend: Any = None, poll_wait: float = 20.0,
                 heartbeat_interval: float = 5.0, state_file: str = "",
                 bridge_id: str = "") -> None:
        self.server = str(server).rstrip("/")
        self.bridge_token = bridge_token
        self.pairing_token = pairing_token
        self.apps = list(apps or [])
        self.name = name
        self.platform = platform or sys.platform
        self.backend = backend or FakeBackend()
        self.poll_wait = float(poll_wait)
        self.heartbeat_interval = float(heartbeat_interval)
        self.state_file = Path(state_file).expanduser() if state_file else None
        self.bridge_id = bridge_id
        self._stop = False
        self._cancel_ids: set[str] = set()

    # -- HTTP --------------------------------------------------------------
    def _request(self, method: str, path: str, *, body: Any = None,
                 token: str = "", auth: bool = True) -> tuple[int, dict[str, Any]]:
        url = self.server + path
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if auth and token:
            headers["X-CUA-Bridge-Token"] = token
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=max(5.0, self.poll_wait + 10.0)) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw else {}
            except ValueError:
                payload = {"error": raw[:300]}
            return exc.code, payload

    def register(self) -> dict[str, Any]:
        if not self.pairing_token:
            raise RuntimeError("pairing_token is required to register")
        status, payload = self._request("POST", "/api/cua/bridge/register", body={
            "pairing_token": self.pairing_token,
            "name": self.name,
            "platform": self.platform,
            "apps": self.apps,
        }, auth=False)
        if status not in (200, 201):
            raise RuntimeError(f"bridge register failed: HTTP {status} {payload}")
        self.bridge_token = str(payload.get("bridge_token") or "")
        self.bridge_id = str(payload.get("bridge_id") or "")
        self.poll_wait = float(payload.get("poll_timeout_seconds") or self.poll_wait)
        self.heartbeat_interval = float(payload.get("heartbeat_interval_seconds") or self.heartbeat_interval)
        if self.state_file:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps({
                "server": self.server, "bridge_id": self.bridge_id,
                "bridge_token": self.bridge_token,
            }), encoding="utf-8")
            try:
                os.chmod(self.state_file, 0o600)
            except OSError:
                pass
        return payload

    def heartbeat(self) -> dict[str, Any]:
        status, payload = self._request("POST", "/api/cua/bridge/heartbeat", body={
            "apps": self.apps, "platform": self.platform,
        }, token=self.bridge_token)
        if status != 200:
            raise RuntimeError(f"heartbeat failed: HTTP {status} {payload}")
        for action_id in payload.get("cancel_requested") or []:
            self._cancel_ids.add(str(action_id))
        return payload

    def poll(self) -> dict[str, Any] | None:
        status, payload = self._request(
            "GET", "/api/cua/bridge/poll?wait=" + urllib.parse.quote(str(self.poll_wait)),
            token=self.bridge_token)
        if status != 200:
            raise RuntimeError(f"poll failed: HTTP {status} {payload}")
        action = payload.get("action")
        return action if isinstance(action, dict) else None

    def post_result(self, action_id: str, result: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self._request("POST", f"/api/cua/bridge/actions/{action_id}/result",
                             body=result, token=self.bridge_token)

    # -- loop --------------------------------------------------------------
    def run(self, *, max_actions: int = 0, timeout: float = 0.0,
            on_action=None) -> dict[str, Any]:
        """Run heartbeat + long-poll loop until max_actions or timeout."""
        if not self.bridge_token:
            self.register()
        started = time.time()
        last_heartbeat = 0.0
        handled = 0
        while not self._stop:
            if timeout and time.time() - started >= timeout:
                break
            try:
                now = time.time()
                if now - last_heartbeat >= self.heartbeat_interval:
                    self.heartbeat()
                    last_heartbeat = now
                action = self.poll()
                if action is None:
                    continue
                action_id = str(action.get("action_id") or "")
                if action_id in self._cancel_ids:
                    self.post_result(action_id, {"ok": False, "error": "cancelled"})
                    handled += 1
                    if max_actions and handled >= max_actions:
                        break
                    continue
                try:
                    result = self.backend.execute(str(action.get("app") or ""),
                                                  str(action.get("action") or ""),
                                                  dict(action.get("params") or {}))
                    if not isinstance(result, dict):
                        result = {"ok": False, "error": "backend returned non-object"}
                except Exception as exc:  # noqa: BLE001 - backend failure becomes evidence
                    result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                if on_action is not None:
                    try:
                        on_action(action, result)
                    except Exception:  # noqa: BLE001
                        pass
                status, payload = self.post_result(action_id, result)
                if status not in (200, 201) and status != 409:
                    print(f"result post failed for {action_id}: HTTP {status} {payload}", file=sys.stderr)
                handled += 1
                if max_actions and handled >= max_actions:
                    break
            except Exception as exc:  # noqa: BLE001 - bridge keeps retrying transient failures
                print(f"bridge loop error: {type(exc).__name__}: {exc}", file=sys.stderr)
                time.sleep(0.5)
        return {"bridge_id": self.bridge_id, "handled": handled,
                "executed": len(getattr(self.backend, "executed", []) or [])}


def _load_real_backend(spec: str) -> Any:
    module_name, _, class_name = spec.partition(":")
    if not module_name or not class_name:
        raise SystemExit("--real-backend must be module:Class")
    module = importlib.import_module(module_name)
    cls = getattr(module, class_name)
    return cls()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Partner CUA local bridge (stdlib only)")
    parser.add_argument("--server", default="http://127.0.0.1:8765")
    parser.add_argument("--pairing-token", default="", help="one-time token from POST /api/cua/pairing-token")
    parser.add_argument("--bridge-token", default="", help="reuse an existing bridge token")
    parser.add_argument("--state-file", default="", help="save/reuse bridge token (mode 0600)")
    parser.add_argument("--bridge-id", default="")
    parser.add_argument("--apps", default="fake", help="comma-separated app ids reported by this bridge")
    parser.add_argument("--name", default="local-bridge")
    parser.add_argument("--backend", choices=("fake", "real"), default="fake")
    parser.add_argument("--real-backend", default="", help="module:Class implementing execute(app, action, params)")
    parser.add_argument("--delay", type=float, default=0.0, help="fake backend delay in seconds")
    parser.add_argument("--no-screenshot", action="store_true")
    parser.add_argument("--poll-wait", type=float, default=20.0)
    parser.add_argument("--heartbeat-interval", type=float, default=5.0)
    parser.add_argument("--max-actions", type=int, default=0)
    parser.add_argument("--timeout", type=float, default=0.0)
    args = parser.parse_args(argv)
    if args.backend == "fake":
        backend: Any = FakeBackend(delay=args.delay, screenshot=not args.no_screenshot)
    elif args.real_backend:
        backend = _load_real_backend(args.real_backend)
    else:
        backend = RealBackend()
    bridge_token = args.bridge_token
    if not bridge_token and args.state_file:
        try:
            saved = json.loads(Path(args.state_file).expanduser().read_text(encoding="utf-8"))
            if saved.get("server") == args.server.rstrip("/"):
                bridge_token = str(saved.get("bridge_token") or "")
                args.bridge_id = args.bridge_id or str(saved.get("bridge_id") or "")
        except (OSError, ValueError):
            pass
    if not bridge_token and not args.pairing_token:
        parser.error("provide --pairing-token or --bridge-token/--state-file")
    client = BridgeClient(
        args.server, bridge_token=bridge_token, pairing_token=args.pairing_token,
        apps=[app.strip() for app in args.apps.split(",") if app.strip()],
        name=args.name, backend=backend, poll_wait=args.poll_wait,
        heartbeat_interval=args.heartbeat_interval, state_file=args.state_file,
        bridge_id=args.bridge_id,
    )
    if not bridge_token:
        receipt = client.register()
        print(json.dumps({"bridge_id": receipt.get("bridge_id"),
                          "heartbeat_interval_seconds": receipt.get("heartbeat_interval_seconds"),
                          "poll_timeout_seconds": receipt.get("poll_timeout_seconds")}, ensure_ascii=False))
    try:
        result = client.run(max_actions=args.max_actions, timeout=args.timeout)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
