"""review — protocol-evolve v2 review Event/Flow capability component.

This component is the installable/removable switch and discovery surface for
the ``review.*`` event series (``partner/events/review.py``) and the six
``review_*`` Event Flows (``partner/event_flows/definitions/review_*``).

It owns no review state itself: every mutation goes through the product-layer
command functions exposed by ``partner.events.review``.  Because components sit
in the capability layer (``scripts/architecture_map.json``), that product
module is resolved lazily at call time (and can be injected through
``ctx.services["review_events"]``), never statically imported at module level.
Read-only flow/event listings use the kernel ports (``flow_registry`` and the
Event catalog), which are lower layers.

Disable switch (leaves partner behaviour unchanged):
* ``partner/components/review/manifest.json`` ``"enabled": false`` (or removing
  this directory) — the component is listed as ``disabled`` by
  ``ComponentRegistry``, ``review_events_enabled()`` returns False, the
  post-delivery hook becomes a no-op and ``enqueue_flow`` refuses;
* ``PARTNER_REVIEW_EVENTS=0`` environment override;
* ``<workspace>/config/review.json`` ``{"events_enabled": false}``.
"""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

COMPONENT_NAME = "review"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "capability"
COMPONENT_SUMMARY = (
    "协议自进化 v2 review 事件/Flow 能力组件：提供 review.* 事件与 6 条 review Flow 的"
    "探测、状态、候选检测与入队开关。"
)

REVIEW_FLOW_NAMES: tuple[str, ...] = (
    "review_candidate",
    "review_label_gate",
    "review_contract",
    "review_promote",
    "review_reval",
    "review_check_proposal",
)

REVIEW_EVENT_TYPES: tuple[str, ...] = (
    "review.signal",
    "review.item.created",
    "review.item.labeled",
    "review.item.reval_requested",
    "review.item.reval_done",
    "review.contract.requested",
    "review.verdict.recorded",
    "review.check.proposed",
    "review.check.approved",
    "review.check.saturated",
    "protocol.version.promoted",
    "review.curiosity.requested",
    "review.external.requested",
)

_MANIFEST_PATH = Path(__file__).with_name("manifest.json")
_ACTIONS = ("status", "flow_names", "event_names", "detect", "enqueue_flow")


def _manifest_flag() -> bool:
    try:
        data = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(data.get("enabled", True)) if isinstance(data, dict) else False


def _env_flag() -> Optional[bool]:
    raw = str(os.environ.get("PARTNER_REVIEW_EVENTS") or "").strip().lower()
    if raw in {"1", "true", "yes", "on", "enabled"}:
        return True
    if raw in {"0", "false", "no", "off", "disabled"}:
        return False
    return None


def _resolve_review_module() -> Any:
    """Deferred product-layer resolution (capability -> product is not a static import)."""

    try:
        return importlib.import_module("partner.events.review")
    except Exception:  # noqa: BLE001 - missing module is a disabled capability
        return None


class ReviewComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name, "enabled": self.enabled()}

    def stop(self) -> None:
        self.started = False

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "enabled": self.enabled(),
            "events": len(self.event_names()),
            "flows": len(self.flow_names()),
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "provides": ["review_events:review.events@1", "review_flows:review.flows@1"],
            "api": ["status", "flow_names", "event_names", "detect", "enqueue_flow", "run"],
            "events": list(self.event_names()),
            "flows": list(self.flow_names()),
            "started": self.started,
            "enabled": self.enabled(),
        }

    # ── helpers ────────────────────────────────────────────────────────
    def _workspace(self) -> Path:
        raw = getattr(self.ctx, "workspace", "") if self.ctx is not None else ""
        return Path(str(raw or os.environ.get("PARTNER_WORKSPACE") or ".")).expanduser()

    def _api(self) -> Any:
        if self.ctx is not None:
            services = getattr(self.ctx, "services", None)
            if isinstance(services, Mapping) and services.get("review_events") is not None:
                return services["review_events"]
        return _resolve_review_module()

    def enabled(self) -> bool:
        """Resolve the switch: env override > workspace config > manifest enabled."""

        env = _env_flag()
        if env is not None:
            return env
        cfg = self._workspace() / "config" / "review.json"
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "events_enabled" in data:
                return bool(data["events_enabled"])
        except (OSError, ValueError):
            pass
        flag = _manifest_flag()
        # If the component directory was removed, this file no longer exists and
        # the static reviewer of the switch sees False; within this installed
        # copy the manifest flag is authoritative.
        return flag

    # ── read-only discovery ────────────────────────────────────────────
    def event_names(self) -> List[str]:
        api = self._api()
        events = getattr(api, "EVENT_TYPES", None) if api is not None else None
        if events:
            return [str(item) for item in events]
        return list(REVIEW_EVENT_TYPES)

    def flow_names(self) -> List[str]:
        try:
            from partner.kernel.ports import flow_registry as build_flow_registry

            registry = build_flow_registry(workspace=str(self._workspace()))
            names = set(registry.names())
            return [name for name in REVIEW_FLOW_NAMES if name in names]
        except Exception:  # noqa: BLE001 - discovery must answer
            return []

    def status(self) -> Dict[str, Any]:
        api = self._api()
        if api is not None:
            try:
                return dict(api.review_status(self._workspace()))
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "enabled": self.enabled(), "error": f"{type(exc).__name__}: {exc}"}
        return {
            "ok": True,
            "enabled": self.enabled(),
            "workspace": str(self._workspace()),
            "events": self.event_names(),
            "flows": self.flow_names(),
            "review_health": {},
        }

    # ── actions ────────────────────────────────────────────────────────
    def detect(self, payload: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Dict[str, Any]:
        """Cheap pure-rule candidate detection (no LLM, no Job)."""

        body = dict(payload or {})
        body.update({key: value for key, value in kwargs.items() if value is not None})
        if not self.enabled():
            return {"ran": False, "skipped": True, "reason": "review_events_disabled"}
        api = self._api()
        if api is None:
            return {"ran": False, "skipped": True, "reason": "review_events_unavailable"}
        params = {
            "request": str(body.get("user_msg") or ""),
            "intent_contract": {
                "original_request": str(body.get("user_msg") or ""),
                "review_payload": body,
            },
        }
        ctx = type("ReviewCtx", (), {"workspace": str(self._workspace()), "job_id": str(body.get("job_id") or "")})()
        try:
            return dict(api.review_after_delivery(ctx, params, delivered=True))
        except Exception as exc:  # noqa: BLE001 - detection never raises to callers
            return {"ran": False, "skipped": True,
                    "reason": "detect_failed", "error": f"{type(exc).__name__}: {exc}"}

    def enqueue_flow(
        self,
        flow_name: str,
        payload: Optional[Mapping[str, Any]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Queue one review_* flow through the existing Job/EventFlow mechanism."""

        if not self.enabled():
            return {"ok": True, "enqueued": False, "skipped": True,
                    "reason": "review_events_disabled", "flow_name": str(flow_name)}
        api = self._api()
        if api is None:
            return {"ok": False, "enqueued": False,
                    "error": "review events module unavailable", "flow_name": str(flow_name)}
        body = dict(payload or {})
        allowed = {"correlation_id", "actor", "instance_id", "project_id",
                   "request", "title", "dedupe_key"}
        options = {key: value for key, value in kwargs.items() if key in allowed and value is not None}
        try:
            return dict(api.enqueue_review_flow(
                self._workspace(), str(flow_name), payload=body, **options,
            ))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "enqueued": False,
                    "error": f"{type(exc).__name__}: {exc}", "flow_name": str(flow_name)}

    def run(self, action: str = "status", **kwargs: Any) -> Dict[str, Any]:
        """Single entry for tool-style callers; every action is read-only or delegate."""

        name = str(action or "status")
        if name not in _ACTIONS:
            return {"ok": False, "error": f"unknown action: {name}", "actions": list(_ACTIONS)}
        if name == "status":
            return self.status()
        if name == "flow_names":
            return {"ok": True, "flows": self.flow_names(), "enabled": self.enabled()}
        if name == "event_names":
            return {"ok": True, "events": self.event_names(), "enabled": self.enabled()}
        if name == "detect":
            return self.detect(kwargs)
        return self.enqueue_flow(str(kwargs.get("flow_name") or ""),
                                 kwargs.get("payload") if isinstance(kwargs.get("payload"), Mapping) else None,
                                 **{key: value for key, value in kwargs.items()
                                    if key not in {"flow_name", "payload"}})


def build(ctx: Optional[Any] = None) -> ReviewComponent:
    return ReviewComponent(ctx)
