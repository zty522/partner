"""Protocol-evolve v2 review Event handlers (series ``review.*``).

Placement: this file owns the review/protocol-evolve event series (registered in
``partner/events/__init__.py``): ``review.signal``, ``review.item.created``,
``review.item.labeled``, ``review.item.reval_requested``, ``review.item.reval_done``,
``review.contract.requested``, ``review.verdict.recorded``, ``review.check.proposed``,
``review.check.approved``, ``review.check.saturated``, ``protocol.version.promoted``,
``review.curiosity.requested``, ``review.external.requested``.

Governance / invariants:
* Envelope: every payload carries ``event_id``, ``correlation_id``, ``actor``
  (``user|agent|runner``) and ``version`` (required in input_schema; derived
  deterministically when a direct caller omits them).  See P2.md for the table.
* Idempotent by ``event_id`` (append-only receipts under
  ``state/review/event_receipts.jsonl``, outside ``share/review`` so review-state
  hashes stay untouched; a flow's caller ``event_id`` is kept as an alias) and by
  ``item_id`` (existing item / confirmed label / current observed version).
* No LLM in the synchronous reply path.  Handlers call review state only through
  lazy command modules (``review_items`` / ``review_checks`` / ``review_curiosity``
  plus existing ``review_replay`` / ``review_loop`` / ``evidence_gate_adapter`` /
  ``protocol_approval`` / ``protocol_patch`` / ``user_signals``).  They never
  import ``partner.web`` and never write review state files directly.
* Optional modules are lazy: absent => ``skipped`` result (never an exception).
* User-only gates: ``review.item.labeled``, ``review.check.approved`` and
  ``protocol.version.promoted`` require ``actor=user``; agents only propose.
  ``protocol.version.promoted`` also refuses a non-``supported`` upstream verdict.
* Disable switch: ``review_events_enabled`` = env ``PARTNER_REVIEW_EVENTS`` >
  ``<ws>/config/review.json`` ``events_enabled`` > component manifest
  ``partner/components/review/manifest.json`` ``enabled`` (missing => off).
  Disabled: every handler is a no-op and ``enqueue_review_flow`` refuses.

Flow trigger mapping: there is no "event starts a flow" infra; the six
``review_*`` data flows are executed by the existing Job/EventFlow worker via
``enqueue_review_flow`` (one flow + one internal queued Job, like
``partner/evolution/lab.py``; no new process/timer/daemon).  Ordinary replies
never enqueue: the post-delivery hook (``delivery.verify``) and the background
finalize fallback call ``review_checks.detect_turn`` directly.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

from partner.event_fabric.catalog import EventDefinition

EVENT_VERSION = "1.0.0"
ACTORS = ("user", "agent", "runner")
DEFAULT_PROJECT = "partner_review"
RECEIPTS_REL = Path("state") / "review" / "event_receipts.jsonl"

REVIEW_FLOW_NAMES: tuple[str, ...] = (
    "review_candidate",
    "review_label_gate",
    "review_contract",
    "review_promote",
    "review_reval",
    "review_check_proposal",
)

EVENT_TYPES: tuple[str, ...] = (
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

_VALID_VERDICTS = ("supported", "refuted", "confounded", "inconclusive")
_SOURCES = ("user", "curiosity", "external", "residual")
_TRUE = {"1", "true", "yes", "on", "enabled"}
_FALSE = {"0", "false", "no", "off", "disabled"}
_TERMINAL_JOB_STATUSES = {"completed", "failed", "cancelled"}

#: Component manifest read by the disable switch.  Reading a JSON file keeps the
#: events layer free of any import from ``partner.components`` (components are
#: directory-loaded, not a Python package).
_COMPONENT_MANIFEST = (
    Path(__file__).resolve().parents[1] / "components" / "review" / "manifest.json"
)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _workspace(ctx: Any, params: Mapping[str, Any] | None = None) -> Path | None:
    raw = getattr(ctx, "workspace", "") if ctx is not None else ""
    if not raw and isinstance(params, Mapping):
        raw = params.get("workspace") or ""
    text = str(raw or "").strip()
    return Path(text).expanduser() if text else None


def _try_import(dotted: str) -> tuple[Any | None, str]:
    """Import an optional module without ever raising."""

    try:
        return importlib.import_module(dotted), ""
    except Exception as exc:  # noqa: BLE001 - optional dependencies are data
        return None, f"{type(exc).__name__}: {exc}"


@contextmanager
def _candidate_lock(workspace: Path) -> Iterator[None]:
    """Serialize post-delivery candidate writes across worker processes/threads.

    Two concurrent deliveries would otherwise read-modify-write ``items.jsonl``
    and the review audit hash-chain at the same time.  ``flock`` is advisory and
    best effort: if the lock file cannot be opened the hook proceeds unlocked.
    """

    handle = None
    try:
        import fcntl

        path = workspace / "state" / "review" / "candidate_hook.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except Exception:  # noqa: BLE001 - locking is best effort
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        handle = None
    try:
        yield
    finally:
        if handle is not None:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except Exception:  # noqa: BLE001
                pass
            try:
                handle.close()
            except OSError:
                pass


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _manifest_enabled(path: Path | None = None) -> bool:
    target = Path(path) if path is not None else _COMPONENT_MANIFEST
    data = _read_json(target)
    if not isinstance(data, dict):
        # Component not installed (or unreadable manifest) => feature switch off,
        # so removing partner/components/review/ leaves partner unchanged.
        return False
    return bool(data.get("enabled", True))


def review_events_enabled(
    workspace: str | Path | None = None,
    *,
    manifest_path: str | Path | None = None,
) -> bool:
    """Whether protocol-evolve v2 review events are active for a workspace.

    Precedence: ``PARTNER_REVIEW_EVENTS`` env override > workspace
    ``config/review.json`` ``events_enabled`` > component manifest ``enabled``.
    A missing component directory means the feature is not installed (False).
    """

    env = str(os.environ.get("PARTNER_REVIEW_EVENTS") or "").strip().lower()
    if env in _TRUE:
        return True
    if env in _FALSE:
        return False
    if workspace is not None:
        cfg = Path(str(workspace)).expanduser() / "config" / "review.json"
        data = _read_json(cfg)
        if isinstance(data, dict) and "events_enabled" in data:
            return bool(data["events_enabled"])
    target = Path(manifest_path) if manifest_path is not None else None
    return _manifest_enabled(target)


def _safe_audit(workspace: Path, event: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Append to the hash-chained review audit through the existing command."""

    try:
        from partner.evolution.review_store import append_audit

        return append_audit(workspace, event, dict(payload))
    except Exception:  # noqa: BLE001 - audit is best effort for event receipts
        return {}


def _payload(params: Mapping[str, Any]) -> dict[str, Any]:
    """Merge the review payload from job contract, run context and upstream nodes.

    ``review_payload`` lives in ``intent_contract`` for flows enqueued via
    :func:`enqueue_review_flow`; downstream nodes additionally receive
    ``previous`` / ``upstream`` / ``flow_outputs``.  Explicit top-level params
    win so a direct handler call behaves naturally.
    """

    merged: dict[str, Any] = {}

    def absorb(mapping: Any, *, override: bool = False) -> None:
        if not isinstance(mapping, Mapping):
            return
        for key, value in mapping.items():
            if key in {"flow_outputs", "upstream", "previous", "run_context", "intent_contract"}:
                continue
            if override or key not in merged or merged[key] in (None, "", [], {}):
                merged[key] = value

    contract = params.get("intent_contract")
    contract = contract if isinstance(contract, Mapping) else {}
    absorb(contract.get("review_payload"))
    absorb(contract.get("review"))
    absorb(params.get("review_payload"))
    absorb(params.get("review"))
    run_context = params.get("run_context")
    if isinstance(run_context, Mapping):
        absorb(run_context.get("review_payload"))

    downstream: list[Mapping[str, Any]] = []
    previous = params.get("previous")
    if isinstance(previous, Mapping):
        downstream.append(previous)
    upstream = params.get("upstream")
    if isinstance(upstream, Mapping):
        downstream.extend(value for value in upstream.values() if isinstance(value, Mapping))
    flow_outputs = params.get("flow_outputs")
    if isinstance(flow_outputs, Mapping):
        downstream.extend(value for value in flow_outputs.values() if isinstance(value, Mapping))
    for node in downstream:
        semantic = node.get("semantic_output")
        absorb(semantic if isinstance(semantic, Mapping) else node)

    absorb(params, override=True)
    return merged


def _run_context(params: Mapping[str, Any]) -> dict[str, Any]:
    value = params.get("run_context")
    return dict(value) if isinstance(value, Mapping) else {}


def _upstream_outputs(params: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    upstream = params.get("upstream")
    if isinstance(upstream, Mapping):
        rows.extend(dict(v) for v in upstream.values() if isinstance(v, Mapping))
    flow_outputs = params.get("flow_outputs")
    if isinstance(flow_outputs, Mapping):
        rows.extend(dict(v) for v in flow_outputs.values() if isinstance(v, Mapping))
    previous = params.get("previous")
    if isinstance(previous, Mapping):
        rows.append(dict(previous))
    return rows


def _envelope(event_type: str, ctx: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    payload = _payload(params)
    event_id = str(params.get("event_id") or payload.get("event_id") or "").strip()
    contract = params.get("intent_contract")
    contract = contract if isinstance(contract, Mapping) else {}
    correlation_id = str(
        payload.get("correlation_id")
        or params.get("correlation_id")
        or contract.get("correlation_id")
        or params.get("job_id")
        or getattr(ctx, "job_id", "")
        or params.get("flow_id")
        or ""
    ).strip()
    actor_raw = str(payload.get("actor") or params.get("actor") or "").strip().lower()
    actor_invalid = bool(actor_raw and actor_raw not in ACTORS)
    actor = actor_raw if actor_raw in ACTORS else "runner"
    version = str(payload.get("version") or params.get("version") or EVENT_VERSION).strip() or EVENT_VERSION
    if not event_id:
        seed = "|".join([
            event_type,
            correlation_id,
            str(payload.get("item_id") or payload.get("case_id") or ""),
            str(payload.get("check_id") or payload.get("class_id") or ""),
            str(payload.get("message_id") or payload.get("turn_id") or ""),
        ])
        event_id = "evt_review_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return {
        "event_id": event_id,
        "correlation_id": correlation_id,
        "actor": actor,
        "version": version,
        "actor_invalid": actor_invalid,
    }


def _actor_is_user(env: Mapping[str, Any]) -> bool:
    return bool(env.get("actor") == "user" and not env.get("actor_invalid"))


def _receipts_path(workspace: Path) -> Path:
    return workspace / RECEIPTS_REL


def _load_receipt(workspace: Path, key: str) -> dict[str, Any] | None:
    path = _receipts_path(workspace)
    if not path.is_file():
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("key") == key or key in (row.get("aliases") or []):
            return row
    return None


def _append_receipt(
    workspace: Path,
    key: str,
    event_type: str,
    env: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    aliases: Iterable[str] | None = None,
) -> None:
    path = _receipts_path(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "key": key,
        "aliases": sorted(str(item) for item in (aliases or [])),
        "event_type": event_type,
        "event_id": env["event_id"],
        "correlation_id": env["correlation_id"],
        "actor": env["actor"],
        "version": env["version"],
        "at": _now(),
        "ok": bool(result.get("ok")),
        "status": str(result.get("status") or ""),
        "summary": str(result.get("summary") or "")[:300],
        "result": dict(result),
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) + "\n")


def _finalize(event_type: str, env: Mapping[str, Any], body: Mapping[str, Any]) -> dict[str, Any]:
    fields = dict(body or {})
    ok = bool(fields.pop("ok", True))
    status = str(fields.pop("status", "completed" if ok else "failed"))
    summary = str(fields.pop("summary", "") or "")
    error = str(fields.pop("error", "") or "")
    skipped = bool(fields.pop("skipped", False))
    idempotent = bool(fields.pop("idempotent", False))
    semantic = fields.pop("semantic_output", None)
    evidence_refs = fields.pop("evidence_refs", None)
    files = fields.pop("files", None)
    semantic = dict(semantic) if isinstance(semantic, Mapping) else {}
    for key, value in fields.items():
        semantic.setdefault(key, value)
    semantic.update({
        "event": event_type,
        "event_id": env["event_id"],
        "correlation_id": env["correlation_id"],
        "actor": env["actor"],
        "version": env["version"],
        "model_calls": 0,
    })
    if error:
        semantic.setdefault("error", error)
    if skipped:
        semantic.setdefault("skipped", True)
    if idempotent:
        semantic.setdefault("idempotent", True)
    result: dict[str, Any] = {
        "ok": ok,
        "status": status,
        "summary": summary or f"{event_type} {status}",
        "event_id": env["event_id"],
        "correlation_id": env["correlation_id"],
        "actor": env["actor"],
        "version": env["version"],
        "semantic_output": semantic,
        "evidence_refs": [str(item) for item in (evidence_refs or [])],
        "files": [str(item) for item in (files or [])],
        "model_calls": 0,
    }
    if error:
        result["error"] = error
    if skipped:
        result["skipped"] = True
    if idempotent:
        result["idempotent"] = True
    return result


def _handle(
    event_type: str,
    ctx: Any,
    params: Mapping[str, Any],
    body: Callable[[Path, dict[str, Any], dict[str, Any], Mapping[str, Any], Any], dict[str, Any]],
) -> dict[str, Any]:
    """Run one handler: envelope → disable switch → idempotency → body → receipt."""

    params = params if isinstance(params, Mapping) else {}
    env = _envelope(event_type, ctx, params)
    workspace = _workspace(ctx, params)
    if workspace is None:
        return _finalize(event_type, env, {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "missing_workspace",
            "summary": f"{event_type} skipped: workspace is required",
        })
    if not review_events_enabled(workspace):
        return _finalize(event_type, env, {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "review_events_disabled",
            "summary": f"{event_type} skipped: review events disabled",
        })
    payload = _payload(params)
    key = f"{event_type}:{env['event_id']}"
    # When a flow carries the caller's event_id in review_payload, the runner
    # still injects its own per-node event_id (which wins in the merged payload).
    # Read the caller id from the payload sources so re-enqueueing the same
    # payload event is idempotent too.
    caller_event = ""
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), Mapping) else {}
    run_context = params.get("run_context") if isinstance(params.get("run_context"), Mapping) else {}
    for source in (contract.get("review_payload"), contract.get("review"),
                   params.get("review_payload"), params.get("review"),
                   run_context.get("review_payload")):
        if isinstance(source, Mapping) and source.get("event_id"):
            caller_event = str(source["event_id"]).strip()
            break
    if not caller_event:
        caller_event = str(payload.get("event_id") or "").strip()
    alias = f"{event_type}:caller:{caller_event}" if caller_event and caller_event != env["event_id"] else ""
    receipt = _load_receipt(workspace, key)
    if receipt is None and alias:
        receipt = _load_receipt(workspace, alias)
    if receipt is not None:
        stored = receipt.get("result")
        result = dict(stored) if isinstance(stored, Mapping) else {}
        if not result:
            result = {
                "ok": bool(receipt.get("ok")),
                "status": str(receipt.get("status") or "completed"),
                "summary": str(receipt.get("summary") or ""),
                "semantic_output": {},
            }
        result["idempotent"] = True
        result["duplicate"] = True
        result.setdefault("event_id", env["event_id"])
        result.setdefault("correlation_id", env["correlation_id"])
        result.setdefault("actor", env["actor"])
        result.setdefault("version", env["version"])
        semantic = result.get("semantic_output")
        if isinstance(semantic, dict):
            semantic["idempotent"] = True
            semantic["duplicate"] = True
        return result
    try:
        body_result = body(workspace, env, payload, params, ctx)
    except Exception as exc:  # noqa: BLE001 - an event must never crash a turn
        body_result = {
            "ok": False,
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}",
            "summary": f"{event_type} failed: {type(exc).__name__}",
        }
    body_result = dict(body_result or {})
    skip_receipt = bool(body_result.pop("skip_receipt", False))
    result = _finalize(event_type, env, body_result)
    if not skip_receipt:
        try:
            _append_receipt(workspace, key, event_type, env, result,
                            aliases=[alias] if alias else None)
        except OSError:
            # Receipt storage failure must not turn a completed command into an error.
            result["semantic_output"]["receipt_error"] = "receipt_write_failed"
    return result


def _missing_module(event_type: str, module: str, error: str) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "completed",
        "skipped": True,
        "skip_receipt": True,
        "reason": f"{module}_unavailable",
        "error": error,
        "summary": f"{event_type} skipped: {module} unavailable",
        "semantic_output": {"skipped": True, "reason": f"{module}_unavailable", "error": error},
    }


# ---------------------------------------------------------------------------
# event bodies
# ---------------------------------------------------------------------------
def _review_signal_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                        params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    signal = payload.get("signal") if isinstance(payload.get("signal"), Mapping) else None
    recorded: dict[str, Any] = {}
    if signal is not None:
        mod, err = _try_import("partner.evolution.user_signals")
        if mod is None:
            recorded = {"recorded": False, "reason": "user_signals_unavailable", "error": err}
        else:
            try:
                out = mod.record_signal(
                    ws,
                    str(signal.get("kind") or "outcome_feedback"),
                    str(signal.get("summary") or ""),
                    user_scope=str(signal.get("user_scope") or payload.get("user_scope") or "workspace"),
                    consent=str(signal.get("consent") or payload.get("consent") or "none"),
                    privacy=str(signal.get("privacy") or payload.get("privacy") or "private"),
                    source=str(signal.get("source") or payload.get("source") or env["actor"]),
                    evidence_refs=list(signal.get("evidence_refs") or payload.get("evidence_refs") or []),
                    metadata=dict(signal.get("metadata") or payload.get("metadata") or {}),
                )
                row = out.get("signal") if isinstance(out.get("signal"), Mapping) else {}
                recorded = {"recorded": bool(out.get("ok")), "signal_id": row.get("id") or "",
                            "hash": row.get("hash") or "", "reason": out.get("reason") or ""}
            except Exception as exc:  # noqa: BLE001 - recording failure is reported, not raised
                recorded = {"recorded": False, "error": f"{type(exc).__name__}: {exc}"}

    turn = {
        "user_msg": str(payload.get("user_msg") or params.get("request") or ""),
        "reply": str(payload.get("reply") or ""),
        "artifacts": list(payload.get("artifacts") or params.get("attachments") or []),
        "conversation_id": str(payload.get("conversation_id") or ""),
        "message_id": str(payload.get("message_id") or ""),
        "turn_id": str(payload.get("turn_id") or payload.get("message_id") or ""),
        "recent_messages": payload.get("recent_messages") if isinstance(payload.get("recent_messages"), list) else [],
        "context_ref": str(payload.get("context_ref") or params.get("flow_id")
                           or getattr(ctx, "job_id", "") or ""),
        "check_id": str(payload.get("check_id") or ""),
    }
    if not recorded and not (turn["user_msg"] and turn["reply"]):
        return {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "no_signal_or_turn_text",
            "summary": "review.signal skipped: no signal or turn text",
            "semantic_output": {"recorded": recorded, "skipped": True,
                                "reason": "no_signal_or_turn_text", **turn},
        }
    if recorded.get("recorded"):
        _safe_audit(ws, "review.signal", {
            "event_id": env["event_id"], "correlation_id": env["correlation_id"],
            "actor": env["actor"], "signal_id": recorded.get("signal_id"),
            "kind": str((signal or {}).get("kind") or ""),
        })
    return {
        "ok": True,
        "status": "completed",
        "summary": ("review signal recorded" if recorded.get("recorded")
                    else "review signal normalized for candidate detection"),
        "semantic_output": {"recorded": recorded, **turn},
    }


def _review_item_created_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                              params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    items_mod, err = _try_import("partner.evolution.review_items")
    if items_mod is None:
        return _missing_module("review.item.created", "review_items", err)
    item = payload.get("item") if isinstance(payload.get("item"), Mapping) else None
    if item is not None:
        item_id = str(item.get("item_id") or item.get("case_id") or "")
        if not item_id:
            return {"ok": False, "status": "failed", "error": "item_id is required for explicit item",
                    "summary": "review.item.created: explicit item requires item_id"}
        try:
            existing = items_mod.get_item(ws, item_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "failed", "error": f"item lookup failed: {type(exc).__name__}: {exc}"}
        if existing is not None:
            same_check = str(existing.get("check_id") or "") == str(item.get("check_id") or existing.get("check_id") or "")
            same_hash = (str(existing.get("snapshot_hash") or "") == str(item.get("snapshot_hash") or "")
                         or not item.get("snapshot_hash"))
            if existing.get("user_label") not in (None, "") or (same_check and same_hash):
                return {
                    "ok": True, "status": "completed", "idempotent": True,
                    "summary": "review item already exists",
                    "semantic_output": {"created": [], "existing": [item_id], "item": existing,
                                        "idempotent": True, "created_count": 0},
                }
        saved = items_mod.append_or_update_item(ws, dict(item))
        return {
            "ok": True, "status": "completed",
            "summary": "review item persisted",
            "semantic_output": {"created": [saved.get("item_id")], "item": saved, "created_count": 1},
        }

    user_msg = str(payload.get("user_msg") or params.get("request") or "")
    reply = str(payload.get("reply") or "")
    if not user_msg or not reply:
        return {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "item_or_turn_required",
            "summary": "review.item.created skipped: explicit item or turn text required",
            "semantic_output": {"created": [], "skipped": True, "reason": "item_or_turn_required"},
        }
    checks_mod, checks_err = _try_import("partner.evolution.review_checks")
    if checks_mod is None:
        return _missing_module("review.item.created", "review_checks", checks_err)
    recent = payload.get("recent_messages") if isinstance(payload.get("recent_messages"), list) else None
    out = checks_mod.detect_turn(
        ws,
        user_msg=user_msg,
        reply=reply,
        artifacts=list(payload.get("artifacts") or params.get("attachments") or []),
        context_ref=str(payload.get("context_ref") or params.get("flow_id")
                        or getattr(ctx, "job_id", "") or ""),
        conversation_id=str(payload.get("conversation_id") or ""),
        message_id=str(payload.get("message_id") or ""),
        turn_id=str(payload.get("turn_id") or payload.get("message_id")
                    or getattr(ctx, "job_id", "") or ""),
        recent_messages=recent,
        persist=True,
    )
    created = list(out.get("created") or [])
    hits = [row for row in (out.get("results") or []) if isinstance(row, Mapping) and row.get("hit")]
    deduped = [row for row in (out.get("results") or []) if isinstance(row, Mapping) and row.get("deduped")]
    return {
        "ok": True,
        "status": "completed",
        "summary": f"review candidate detection: {len(created)} created, {len(hits)} hit",
        "semantic_output": {
            "created": created,
            "created_count": len(created),
            "checks": int(out.get("checks") or 0),
            "hits": hits,
            "deduped": deduped,
            "idempotent": not created and bool(deduped),
            "source": "review_checks.detect_turn",
        },
    }


def _refresh_lifecycle(ws: Path, checks_mod: Any | None) -> dict[str, Any]:
    if checks_mod is None:
        return {"error": "review_checks_unavailable"}
    try:
        return dict(checks_mod.refresh_lifecycle(ws) or {})
    except Exception as exc:  # noqa: BLE001 - lifecycle refresh is best effort
        return {"error": f"{type(exc).__name__}: {exc}"}


def _check_summary(checks_mod: Any | None, ws: Path, check_id: str) -> dict[str, Any]:
    if checks_mod is None or not check_id:
        return {}
    try:
        row = checks_mod.check_by_id(ws, check_id)
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(row, Mapping):
        return {}
    return {
        "check_id": row.get("check_id"),
        "name": row.get("name"),
        "status": row.get("status"),
        "trial": row.get("trial") or {},
        "approved_by": row.get("approved_by") or "",
        "approved_at": row.get("approved_at") or "",
    }


def _review_item_labeled_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                              params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    items_mod, err = _try_import("partner.evolution.review_items")
    if items_mod is None:
        return _missing_module("review.item.labeled", "review_items", err)
    checks_mod, _ = _try_import("partner.evolution.review_checks")
    item_id = str(payload.get("item_id") or payload.get("case_id") or "").strip()
    label = str(payload.get("label") or "").strip()
    source = str(payload.get("source") or "user").strip().lower()
    note = str(payload.get("note") or "")
    if not item_id or not label:
        return {"ok": False, "status": "failed", "error": "item_id and label are required",
                "summary": "review.item.labeled: item_id and label are required"}
    try:
        item = items_mod.get_item(ws, item_id)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed", "error": f"item lookup failed: {type(exc).__name__}: {exc}"}
    if item is None:
        return {"ok": False, "status": "failed", "error": f"unknown item: {item_id}",
                "semantic_output": {"item_id": item_id, "known": False}}
    check_id = str(item.get("check_id") or item.get("class_id") or "")
    current_label = item.get("user_label")
    if current_label not in (None, ""):
        lifecycle = _refresh_lifecycle(ws, checks_mod)
        if str(current_label) == label:
            return {
                "ok": True, "status": "completed", "idempotent": True,
                "summary": "item label already confirmed (read-only)",
                "semantic_output": {
                    "item_id": item_id, "check_id": check_id, "label": label,
                    "idempotent": True, "item": item, "lifecycle": lifecycle,
                    "check": _check_summary(checks_mod, ws, check_id),
                },
            }
        return {
            "ok": False, "status": "conflict",
            "error": "user_label is read-only after confirmation",
            "summary": "review.item.labeled conflict: label already confirmed",
            "semantic_output": {
                "item_id": item_id, "check_id": check_id, "conflict": True,
                "existing_label": current_label, "requested_label": label,
                "item": item,
            },
        }
    if not _actor_is_user(env) or source != "user":
        return {
            "ok": False, "status": "denied",
            "error": "user_only_label: actor=user and source=user are required",
            "summary": "review.item.labeled denied: user-only",
            "semantic_output": {
                "item_id": item_id, "check_id": check_id, "denied": True,
                "reason": "user_only_label", "actor": env["actor"], "source": source,
            },
        }
    try:
        updated = items_mod.label_item_once(ws, item_id, label, source="user", note=note)
    except PermissionError:
        fresh = items_mod.get_item(ws, item_id) or {}
        if str(fresh.get("user_label") or "") == label:
            return {"ok": True, "status": "completed", "idempotent": True,
                    "summary": "item label already confirmed (read-only)",
                    "semantic_output": {"item_id": item_id, "check_id": check_id, "label": label,
                                        "idempotent": True, "item": fresh}}
        return {"ok": False, "status": "conflict", "error": "user_label is read-only after confirmation"}
    except (KeyError, ValueError) as exc:
        return {"ok": False, "status": "failed", "error": f"label_rejected: {type(exc).__name__}: {exc}"}
    lifecycle = _refresh_lifecycle(ws, checks_mod)
    return {
        "ok": True,
        "status": "completed",
        "summary": f"item {item_id} labeled once by user",
        "semantic_output": {
            "item_id": item_id, "check_id": check_id, "label": label,
            "label_source": "user", "item": updated, "lifecycle": lifecycle,
            "check": _check_summary(checks_mod, ws, check_id),
            "idempotent": False,
        },
    }


def _requested_item_ids(payload: Mapping[str, Any], params: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for key in ("item_id", "case_id"):
        if payload.get(key):
            ids.append(str(payload[key]))
    for key in ("item_ids", "case_ids"):
        value = payload.get(key)
        if isinstance(value, (list, tuple)):
            ids.extend(str(item) for item in value if str(item))
    upstream = params.get("upstream") if isinstance(params.get("upstream"), Mapping) else {}
    for key in ("reval_requested",):
        node = upstream.get(key)
        if isinstance(node, Mapping):
            semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), Mapping) else {}
            for item in semantic.get("item_ids") or []:
                ids.append(str(item))
    previous = params.get("previous")
    if isinstance(previous, Mapping):
        semantic = previous.get("semantic_output") if isinstance(previous.get("semantic_output"), Mapping) else {}
        for item in semantic.get("item_ids") or []:
            ids.append(str(item))
    return list(dict.fromkeys(ids))


def _review_item_reval_requested_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                      params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    items_mod, err = _try_import("partner.evolution.review_items")
    if items_mod is None:
        return _missing_module("review.item.reval_requested", "review_items", err)
    item_ids = _requested_item_ids(payload, params)
    check_id = str(payload.get("check_id") or payload.get("class_id") or "")
    reason = str(payload.get("reason") or "reval_requested")[:300]
    requested: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    setter = getattr(items_mod, "set_item_status", None)
    if item_ids:
        for item_id in item_ids:
            try:
                item = items_mod.get_item(ws, item_id)
            except Exception as exc:  # noqa: BLE001
                skipped.append({"item_id": item_id, "reason": f"lookup_failed: {type(exc).__name__}"})
                continue
            if item is None:
                skipped.append({"item_id": item_id, "reason": "unknown_item"})
                continue
            if item.get("needs_review") is True or item.get("reval_requested_at"):
                requested.append({"item_id": item_id, "idempotent": True})
                continue
            if callable(setter):
                try:
                    setter(ws, item_id, "needs_review")
                except TypeError:
                    setter(ws, item_id, status="needs_review")
                requested.append({"item_id": item_id, "idempotent": False})
            else:
                updated = dict(item)
                updated["needs_review"] = True
                updated["status"] = "needs_review"
                updated["reval_requested_at"] = _now()
                updated["reval_reason"] = reason
                items_mod.append_or_update_item(ws, updated)
                requested.append({"item_id": item_id, "idempotent": False})
    elif check_id:
        labeled_rows = [row for row in items_mod.load_items(ws, class_id=check_id)
                        if row.get("user_label") not in (None, "")]
        if not labeled_rows:
            skipped.append({"check_id": check_id, "reason": "no_labeled_items_to_reval"})
        else:
            already = all(bool(row.get("needs_review")) for row in labeled_rows)
            if not already:
                items_mod.mark_needs_review(ws, [check_id])
            for row in items_mod.load_items(ws, class_id=check_id):
                if row.get("needs_review") is True or str(row.get("status") or "") == "needs_review":
                    requested.append({"item_id": row.get("item_id"), "idempotent": bool(already)})
    else:
        labeled_rows = [row for row in items_mod.load_items(ws)
                        if row.get("user_label") not in (None, "")]
        if not labeled_rows:
            skipped.append({"reason": "no_labeled_items_to_reval"})
        else:
            already = all(bool(row.get("needs_review")) for row in labeled_rows)
            if not already:
                items_mod.mark_needs_review(ws)
            for row in items_mod.load_items(ws):
                if row.get("needs_review") is True or str(row.get("status") or "") == "needs_review":
                    requested.append({"item_id": row.get("item_id"), "idempotent": bool(already)})
    requested_ids = [row["item_id"] for row in requested if row.get("item_id")]
    idempotent = bool(requested) and all(row.get("idempotent") for row in requested)
    if requested:
        _safe_audit(ws, "review.item.reval_requested", {
            "event_id": env["event_id"], "correlation_id": env["correlation_id"],
            "actor": env["actor"], "check_id": check_id, "item_ids": requested_ids,
            "reason": reason,
        })
    return {
        "ok": True,
        "status": "completed",
        "skipped": not bool(requested),
        "idempotent": idempotent,
        "reason": "no_items_to_reval" if not requested else "",
        "summary": f"review reval requested for {len(requested_ids)} item(s)",
        "semantic_output": {
            "requested": requested, "item_ids": requested_ids, "check_id": check_id,
            "reason": reason, "skipped_items": skipped, "idempotent": idempotent,
        },
    }


def _entry_for_observed(value: Any, *, observed: Mapping[str, Any] | None,
                        fingerprint: Mapping[str, Any]) -> dict[str, Any]:
    entry = dict(observed or {})
    if "value" in entry and value is not None and entry.get("value") is None:
        entry["value"] = value
    if "value" not in entry or entry.get("value") is None:
        entry["value"] = value
    entry.setdefault("protocol_version", int(fingerprint.get("protocol_version") or 0))
    entry.setdefault("protocol_fingerprint", str(fingerprint.get("protocol_fingerprint") or ""))
    entry.setdefault("code_fingerprint", str(fingerprint.get("code_fingerprint") or ""))
    entry.setdefault("at", _now())
    entry.setdefault("policy", "event")
    return entry


def _same_fingerprint(entry: Mapping[str, Any], fingerprint: Mapping[str, Any]) -> bool:
    # ``current_observed_fingerprint`` returns protocol_version as a string while
    # observed entries store an int; compare string forms so re-runs are stable.
    return (
        str(entry.get("protocol_version")) == str(fingerprint.get("protocol_version"))
        and str(entry.get("protocol_fingerprint") or "") == str(fingerprint.get("protocol_fingerprint") or "")
        and str(entry.get("code_fingerprint") or "") == str(fingerprint.get("code_fingerprint") or "")
    )


def _is_current_observed(item: Mapping[str, Any], fingerprint: Mapping[str, Any]) -> bool:
    observed = item.get("observed") if isinstance(item.get("observed"), list) else []
    for entry in observed:
        if isinstance(entry, Mapping) and _same_fingerprint(entry, fingerprint):
            return True
    return False


def _clear_needs_review_flag(ws: Path, items_mod: Any, item_id: str) -> dict[str, Any] | None:
    """Drop a stale ``needs_review`` marker once current observed exists.

    ``mark_needs_review`` sets the marker until replayed; ``apply_observed``
    recomputes ``status`` from the current fingerprint but leaves the marker.
    Clearing it through the item command keeps the flag and status consistent.
    """

    item = items_mod.get_item(ws, item_id)
    if item is None or not item.get("needs_review"):
        return item
    if str(item.get("status") or "") in {"needs_review", "unreplayable", "pending_label"}:
        return item
    updated = dict(item)
    updated.pop("needs_review", None)
    try:
        return items_mod.append_or_update_item(ws, updated)
    except Exception:  # noqa: BLE001 - cleanup is best effort, status is authoritative
        return item


def _review_item_reval_done_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                 params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    items_mod, err = _try_import("partner.evolution.review_items")
    if items_mod is None:
        return _missing_module("review.item.reval_done", "review_items", err)
    store_mod, _ = _try_import("partner.evolution.review_store")
    if store_mod is None:
        return _missing_module("review.item.reval_done", "review_store", "review_store unavailable")
    item_ids = _requested_item_ids(payload, params)
    check_id = str(payload.get("check_id") or payload.get("class_id") or "")
    reason = str(payload.get("reason") or "")
    force = bool(payload.get("force"))
    observed = payload.get("observed") if isinstance(payload.get("observed"), Mapping) else None
    observed_value = payload.get("observed_value", payload.get("value"))
    unreplayable = bool(payload.get("unreplayable"))
    replay_flag = payload.get("replay")
    fingerprint = dict(store_mod.current_observed_fingerprint(ws) or {})
    applied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    replay_out: dict[str, Any] = {}

    if not item_ids and check_id:
        for row in items_mod.load_items(ws, class_id=check_id):
            if row.get("user_label") not in (None, ""):
                item_ids.append(str(row.get("item_id")))
    if not item_ids and not check_id:
        return {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "no_item_or_check",
            "summary": "review.item.reval_done skipped: item_id/item_ids or check_id required",
            "semantic_output": {"applied": [], "skipped": True, "reason": "no_item_or_check"},
        }

    def _apply_one(item_id: str, entry: Mapping[str, Any] | None, *, is_unreplayable: bool) -> None:
        item = items_mod.get_item(ws, item_id)
        if item is None:
            skipped.append({"item_id": item_id, "reason": "unknown_item"})
            return
        if _is_current_observed(item, fingerprint) and not force:
            if is_unreplayable and item.get("unreplayable"):
                skipped.append({"item_id": item_id, "reason": "already_current", "idempotent": True})
                return
            if not is_unreplayable and entry is not None:
                observed_rows = item.get("observed") if isinstance(item.get("observed"), list) else []
                current_values = [
                    str(row.get("value")) for row in observed_rows
                    if isinstance(row, Mapping) and _same_fingerprint(row, fingerprint)
                ]
                if str(entry.get("value")) in current_values:
                    skipped.append({"item_id": item_id, "reason": "already_current", "idempotent": True})
                    return
        try:
            updated = items_mod.apply_observed(
                ws, item_id, dict(entry or {}), unreplayable=is_unreplayable,
                reason=reason or "reval_event",
            )
        except (KeyError, ValueError) as exc:
            skipped.append({"item_id": item_id, "reason": f"apply_failed: {type(exc).__name__}: {exc}"})
            return
        except Exception as exc:  # noqa: BLE001
            skipped.append({"item_id": item_id, "reason": f"apply_failed: {type(exc).__name__}: {exc}"})
            return
        updated = _clear_needs_review_flag(ws, items_mod, item_id) or updated
        applied.append({
            "item_id": item_id,
            "check_id": updated.get("check_id") or updated.get("class_id") or "",
            "status": updated.get("status") or "",
            "value": None if is_unreplayable else (entry or {}).get("value"),
            "unreplayable": is_unreplayable,
        })

    if observed is not None or observed_value is not None or unreplayable:
        entry = _entry_for_observed(observed_value, observed=observed, fingerprint=fingerprint)
        for item_id in item_ids:
            _apply_one(item_id, entry, is_unreplayable=unreplayable)
    else:
        # Default: run the existing deterministic replay for the requested items.
        if replay_flag is False:
            return {
                "ok": True, "status": "completed", "skipped": True,
                "reason": "no_observed_and_replay_disabled",
                "summary": "review.item.reval_done skipped: replay disabled and no observed payload",
                "semantic_output": {"applied": [], "skipped": True,
                                    "reason": "no_observed_and_replay_disabled", "item_ids": item_ids},
            }
        replay_mod, replay_err = _try_import("partner.evolution.review_replay")
        if replay_mod is None:
            return _missing_module("review.item.reval_done", "review_replay", replay_err)
        pending: list[str] = []
        for item_id in item_ids:
            item = items_mod.get_item(ws, item_id)
            if item is None:
                skipped.append({"item_id": item_id, "reason": "unknown_item"})
                continue
            if _is_current_observed(item, fingerprint) and not force:
                skipped.append({"item_id": item_id, "reason": "already_current", "idempotent": True})
                continue
            pending.append(item_id)
        if not pending:
            return {
                "ok": True, "status": "completed", "skipped": True, "idempotent": True,
                "reason": "already_current",
                "summary": "review.item.reval_done: observed already current for all items",
                "semantic_output": {"applied": [], "skipped": skipped, "idempotent": True,
                                    "item_ids": item_ids, "fingerprint": fingerprint},
            }
        try:
            replay_out = dict(replay_mod.replay_cases(
                ws, class_id=check_id or None, case_ids=pending,
            ) or {})
        except Exception as exc:  # noqa: BLE001 - deterministic replay failure is reported
            return {
                "ok": False, "status": "failed",
                "error": f"replay_failed: {type(exc).__name__}: {exc}",
                "summary": "review.item.reval_done: deterministic replay failed",
                "semantic_output": {"applied": [], "skipped": skipped, "item_ids": item_ids,
                                    "replay": replay_out, "replay_error": str(exc)},
            }
        for item_id in pending:
            fresh = _clear_needs_review_flag(ws, items_mod, item_id)
            if fresh is None:
                continue
            latest: dict[str, Any] = {}
            for row in reversed(fresh.get("observed") or []):
                if isinstance(row, Mapping):
                    latest = dict(row)
                    break
            applied.append({
                "item_id": item_id,
                "check_id": fresh.get("check_id") or fresh.get("class_id") or "",
                "status": fresh.get("status") or "",
                "value": latest.get("value"),
                "unreplayable": bool(fresh.get("unreplayable")),
            })

    idempotent = bool(skipped) and not applied and all(row.get("idempotent") for row in skipped)
    return {
        "ok": True,
        "status": "completed",
        "skipped": not bool(applied),
        "idempotent": idempotent,
        "reason": "no_new_observed" if not applied else "",
        "summary": f"review reval done: {len(applied)} updated, {len(skipped)} skipped",
        "semantic_output": {
            "applied": applied, "item_ids": item_ids, "check_id": check_id,
            "skipped": skipped, "replay": replay_out, "fingerprint": fingerprint,
            "idempotent": idempotent,
        },
    }


def _review_contract_requested_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                    params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    checks_mod, _ = _try_import("partner.evolution.review_checks")
    check_id = str(payload.get("check_id") or payload.get("class_id") or "")
    check = None
    if check_id and checks_mod is not None:
        try:
            check = checks_mod.check_by_id(ws, check_id)
        except Exception:  # noqa: BLE001
            check = None
        if check is None:
            return {"ok": False, "status": "failed", "error": f"unknown check: {check_id}",
                    "summary": f"review.contract.requested: unknown check {check_id}"}
    contract = payload.get("contract") if isinstance(payload.get("contract"), Mapping) else None
    design = payload.get("design") if isinstance(payload.get("design"), Mapping) else None
    validation_error = ""
    if contract is None and design is not None:
        adapter, err = _try_import("partner.evolution.evidence_gate_adapter")
        if adapter is None:
            return {
                "ok": True, "status": "completed", "skipped": True,
                "reason": "gate_adapter_unavailable",
                "summary": "review.contract.requested skipped: evidence_gate_adapter unavailable",
                "semantic_output": {"contract": None, "check_id": check_id, "check": check,
                                    "skipped": True, "error": err},
            }
        try:
            contract = adapter.build_intervention_contract(
                design,
                payload.get("expectations") if isinstance(payload.get("expectations"), list) else [],
                tests=payload.get("tests") if isinstance(payload.get("tests"), Mapping) else None,
                replay=payload.get("replay") if isinstance(payload.get("replay"), Mapping) else None,
            )
        except Exception as exc:  # noqa: BLE001 - invalid design is reported, not raised
            return {"ok": False, "status": "failed",
                    "error": f"contract_build_failed: {type(exc).__name__}: {exc}",
                    "summary": "review.contract.requested: contract build failed"}
    if contract is None:
        items_mod, _ = _try_import("partner.evolution.review_items")
        items: list[dict[str, Any]] = []
        if items_mod is not None:
            try:
                items = items_mod.load_items(ws, class_id=check_id or None)
            except Exception:  # noqa: BLE001
                items = []
        labeled = [row for row in items if row.get("user_label") not in (None, "")]
        required = int((check or {}).get("trial", {}).get("required") or 20) if check else 20
        return {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "no_contract_or_design",
            "summary": "review.contract.requested skipped: design or frozen contract required",
            "semantic_output": {
                "contract": None, "check_id": check_id, "check": check,
                "labeled_items": len(labeled), "required_labels": required,
                "ready_for_contract": bool(check and check.get("status") == "active"
                                           and len(labeled) >= required),
            },
        }
    contract = dict(contract)
    adapter, _ = _try_import("partner.evolution.evidence_gate_adapter")
    contract_sha = ""
    validated = False
    if adapter is not None:
        try:
            contract_sha = str(adapter.contract_sha256(contract) or "")
        except Exception:  # noqa: BLE001
            contract_sha = ""
        try:
            adapter.validate_contract(contract)
            validated = True
        except Exception as exc:  # noqa: BLE001
            validation_error = f"{type(exc).__name__}: {exc}"
            unavailable_marker = str(getattr(adapter, "UNAVAILABLE_PREFIX", "") or "")
            if not unavailable_marker or unavailable_marker not in validation_error:
                return {
                    "ok": False, "status": "failed",
                    "error": f"contract_invalid: {validation_error}",
                    "summary": "review.contract.requested: frozen contract rejected by evidence gate",
                    "semantic_output": {"contract": contract, "check_id": check_id,
                                        "validated": False, "validation_error": validation_error},
                }
    claim_id = str(contract.get("claim_id") or payload.get("claim_id") or "")
    _safe_audit(ws, "review.contract.requested", {
        "event_id": env["event_id"], "correlation_id": env["correlation_id"],
        "actor": env["actor"], "check_id": check_id, "claim_id": claim_id,
        "contract_sha256": contract_sha, "validated": validated,
    })
    return {
        "ok": True,
        "status": "completed",
        "summary": f"review contract requested: {claim_id or 'contract'}",
        "semantic_output": {
            "contract": contract, "contract_sha256": contract_sha, "claim_id": claim_id,
            "check_id": check_id, "check": check, "validated": validated,
            "validation_error": validation_error, "auto_promoted": False,
        },
    }


def _review_verdict_recorded_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                  params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    raw_verdict = payload.get("verdict")
    verdict_value = ""
    if isinstance(raw_verdict, Mapping):
        verdict_value = str(raw_verdict.get("verdict") or "").strip().lower()
    elif raw_verdict is not None:
        verdict_value = str(raw_verdict).strip().lower()
    contract = payload.get("contract") if isinstance(payload.get("contract"), Mapping) else None
    if contract is None:
        for node in _upstream_outputs(params):
            semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), Mapping) else {}
            candidate = semantic.get("contract")
            if isinstance(candidate, Mapping):
                contract = candidate
                break
    arms = payload.get("arms") if isinstance(payload.get("arms"), Mapping) else None
    if arms is None and isinstance(payload.get("arm_results"), Mapping):
        arms = payload.get("arm_results")
    check_id = str(payload.get("check_id") or payload.get("class_id") or "")
    claim_id = str(payload.get("claim_id") or (contract or {}).get("claim_id") or "")
    counterfactual: dict[str, Any] | None = None
    gate_error = ""
    verdict_source = "caller_recorded"
    if contract is not None and isinstance(arms, Mapping):
        adapter, err = _try_import("partner.evolution.evidence_gate_adapter")
        if adapter is None:
            gate_error = err or "evidence_gate_adapter unavailable"
        else:
            try:
                counterfactual = dict(adapter.record_counterfactual(
                    ws, contract, arms,
                    verdict=raw_verdict if isinstance(raw_verdict, Mapping) else None,
                    evidence_refs=list(payload.get("evidence_refs") or []),
                ) or {})
                verdict_value = str(counterfactual.get("verdict") or "inconclusive").strip().lower()
                verdict_source = "evidence_gate_counterfactual"
                claim_id = claim_id or str(counterfactual.get("claim_id") or "")
            except Exception as exc:  # noqa: BLE001
                gate_error = f"{type(exc).__name__}: {exc}"
    if not verdict_value and counterfactual is None:
        # A flow may run the node before an external verdict exists; skip cleanly.
        return {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "no_verdict_supplied",
            "summary": "review.verdict.recorded skipped: no verdict payload",
            "semantic_output": {
                "verdict": "", "skipped": True, "reason": "no_verdict_supplied",
                "check_id": check_id, "claim_id": claim_id,
                "contract_received": contract is not None, "arms_received": isinstance(arms, Mapping),
            },
        }
    if verdict_value not in _VALID_VERDICTS:
        return {
            "ok": False, "status": "failed",
            "error": f"invalid verdict: {verdict_value!r} (expected one of {list(_VALID_VERDICTS)})",
            "summary": f"review.verdict.recorded: invalid verdict {verdict_value!r}",
        }
    target = check_id or claim_id or "review"
    loop_mod, loop_err = _try_import("partner.evolution.review_loop")
    state: dict[str, Any] = {}
    loop_error = ""
    if loop_mod is None:
        loop_error = loop_err or "review_loop unavailable"
    else:
        try:
            minutes = float(payload.get("minutes") or 0.0)
        except (TypeError, ValueError):
            minutes = 0.0
        try:
            model_calls = int(payload.get("model_calls") or 0)
        except (TypeError, ValueError):
            model_calls = 0
        try:
            state = dict(loop_mod.record_round(
                ws, verdicts={target: verdict_value},
                classes=[target] if check_id else [], minutes=minutes,
                model_calls=model_calls,
            ) or {})
        except Exception as exc:  # noqa: BLE001
            loop_error = f"{type(exc).__name__}: {exc}"
    _safe_audit(ws, "review.verdict.recorded", {
        "event_id": env["event_id"], "correlation_id": env["correlation_id"],
        "actor": env["actor"], "verdict": verdict_value, "target": target,
        "check_id": check_id, "claim_id": claim_id,
        "verdict_source": verdict_source, "counterfactual": bool(counterfactual),
        "gate_error": gate_error, "loop_error": loop_error,
    })
    return {
        "ok": True,
        "status": "completed",
        "summary": f"review verdict recorded: {verdict_value} ({verdict_source})",
        "semantic_output": {
            "verdict": verdict_value, "verdict_source": verdict_source,
            "target": target, "check_id": check_id, "claim_id": claim_id,
            "supported": verdict_value == "supported",
            "counterfactual": counterfactual, "gate_error": gate_error,
            "rounds_today": state.get("rounds_today"),
            "consecutive_no_supported": state.get("consecutive_no_supported"),
            "loop_error": loop_error, "auto_promoted": False,
        },
    }


def _upstream_proposal_ids(params: Mapping[str, Any], payload: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for key in ("proposal_ids", "proposal_id"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            ids.append(value)
        elif isinstance(value, (list, tuple)):
            ids.extend(str(item) for item in value if str(item))
    for node in _upstream_outputs(params):
        semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), Mapping) else node
        if not isinstance(semantic, Mapping):
            continue
        value = semantic.get("proposal_ids")
        if isinstance(value, (list, tuple)):
            ids.extend(str(item) for item in value if str(item))
        elif isinstance(value, str) and value:
            ids.append(value)
        for row in semantic.get("proposed") or []:
            if isinstance(row, Mapping) and row.get("proposal_id"):
                ids.append(str(row["proposal_id"]))
    return list(dict.fromkeys(ids))


def _review_check_proposed_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    checks_mod, err = _try_import("partner.evolution.review_checks")
    if checks_mod is None:
        return _missing_module("review.check.proposed", "review_checks", err)
    spec = payload.get("spec") if isinstance(payload.get("spec"), Mapping) else None
    if spec is None:
        proposal_ids = _upstream_proposal_ids(params, payload)
        if proposal_ids:
            try:
                rows = checks_mod.list_proposals(ws)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "status": "failed",
                        "error": f"proposal lookup failed: {type(exc).__name__}: {exc}"}
            by_id = {str(row.get("proposal_id")): row for row in rows if isinstance(row, Mapping)}
            confirmed: list[dict[str, Any]] = []
            missing: list[str] = []
            for proposal_id in proposal_ids:
                row = by_id.get(proposal_id)
                if row is None:
                    missing.append(proposal_id)
                    continue
                confirmed.append({
                    "proposal_id": proposal_id,
                    "check_id": row.get("check_id"),
                    "name": row.get("name"),
                    "source": row.get("source"),
                    "status": row.get("status"),
                    "auto_approved": False,
                })
            return {
                "ok": True,
                "status": "completed",
                "skipped": not bool(confirmed),
                "idempotent": not confirmed and bool(missing),
                "summary": f"review check proposals confirmed: {len(confirmed)} proposed, {len(missing)} missing",
                "semantic_output": {
                    "proposed": confirmed, "missing": missing,
                    "proposal_ids": [row["proposal_id"] for row in confirmed],
                    "proposed_count": len(confirmed), "auto_approved": False,
                    "requires_user_approval": True,
                    "source": str(payload.get("source") or "upstream"),
                },
            }
        return {
            "ok": True, "status": "completed", "skipped": True,
            "reason": "no_check_spec",
            "summary": "review.check.proposed skipped: no spec or upstream proposals",
            "semantic_output": {"proposed": [], "missing": [], "proposal_ids": [],
                                "skipped": True, "reason": "no_check_spec",
                                "auto_approved": False, "requires_user_approval": True},
        }
    source = str(payload.get("source") or "residual").strip().lower()
    if source not in _SOURCES:
        source = "residual"
    actor = env["actor"] if env["actor"] in ACTORS else "agent"
    try:
        out = checks_mod.propose_check(ws, dict(spec), source=source, actor=actor)
    except (TypeError, ValueError) as exc:
        return {"ok": False, "status": "failed",
                "error": f"invalid_check_spec: {type(exc).__name__}: {exc}",
                "summary": "review.check.proposed: invalid spec"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed",
                "error": f"propose_failed: {type(exc).__name__}: {exc}",
                "summary": "review.check.proposed failed"}
    status = str(out.get("status") or "")
    proposed = status == "proposed"
    return {
        "ok": True,
        "status": "completed",
        "skipped": not proposed,
        "idempotent": status == "duplicate",
        "reason": "" if proposed else str(out.get("reason") or status),
        "summary": f"review.check.proposed: {status}",
        "semantic_output": {
            "proposal_status": status,
            "proposed": [out] if proposed else [],
            "proposal_ids": [str(out.get("proposal_id"))] if proposed and out.get("proposal_id") else [],
            "check_id": out.get("check_id") or "",
            "proposal_id": out.get("proposal_id") or "",
            "reason": out.get("reason") or "",
            "source": source,
            "auto_approved": False,
            "requires_user_approval": True,
            "idempotent": status == "duplicate",
        },
    }


def _record_proposal_outcome(ws: Path, proposal_id: str, outcome: str) -> dict[str, Any]:
    if not proposal_id:
        return {}
    mod, err = _try_import("partner.evolution.review_curiosity")
    if mod is None or not callable(getattr(mod, "record_outcome", None)):
        return {"recorded": False, "reason": "review_curiosity_unavailable", "error": err}
    try:
        out = mod.record_outcome(ws, proposal_id, outcome=outcome)
        return {"recorded": bool(isinstance(out, Mapping) and out.get("ok", True)), "outcome": outcome,
                "result": dict(out) if isinstance(out, Mapping) else {}}
    except Exception as exc:  # noqa: BLE001 - source weighting is best effort
        return {"recorded": False, "outcome": outcome, "error": f"{type(exc).__name__}: {exc}"}


def _review_check_approved_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    checks_mod, err = _try_import("partner.evolution.review_checks")
    if checks_mod is None:
        return _missing_module("review.check.approved", "review_checks", err)
    target_id = str(payload.get("check_id") or payload.get("proposal_id")
                    or payload.get("target_id") or "").strip()
    note = str(payload.get("note") or "")
    if not target_id:
        return {"ok": False, "status": "failed",
                "error": "check_id or proposal_id is required",
                "summary": "review.check.approved: check_id/proposal_id required"}
    if not _actor_is_user(env):
        return {
            "ok": False, "status": "denied",
            "error": "user_only_approval: actor=user is required",
            "summary": "review.check.approved denied: user-only",
            "semantic_output": {"denied": True, "reason": "user_only_approval",
                                "target_id": target_id, "actor": env["actor"]},
        }
    try:
        out = checks_mod.approve_check(ws, target_id, approver="user", note=note)
    except KeyError as exc:
        return {"ok": False, "status": "failed",
                "error": f"unknown check/proposal: {target_id}",
                "summary": "review.check.approved: unknown target"}
    except ValueError as exc:
        return {"ok": False, "status": "failed",
                "error": f"approval_rejected: {exc}",
                "summary": "review.check.approved rejected"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed",
                "error": f"approval_failed: {type(exc).__name__}: {exc}",
                "summary": "review.check.approved failed"}
    approved = bool(out.get("ok"))
    check_id = str(out.get("check_id") or target_id)
    reason = str(out.get("reason") or "")
    already = (not approved) and reason in {"already approved", "already active", "check already exists"}
    outcome: dict[str, Any] = {}
    trial_check = _check_summary(checks_mod, ws, check_id)
    if approved:
        # review_checks.approve_check records the P4 outcome itself when the
        # module supports it; only call record_outcome when the command did not
        # (older review_checks), so the stats update stays single-sourced.
        if isinstance(out.get("outcome"), Mapping):
            outcome = dict(out["outcome"])
        proposal_id = str(payload.get("proposal_id") or "")
        if not proposal_id:
            try:
                row = next((p for p in checks_mod.list_proposals(ws)
                            if str(p.get("check_id")) == check_id
                            and str(p.get("status") or "") == "approved"), None)
                if isinstance(row, Mapping):
                    proposal_id = str(row.get("proposal_id") or "")
            except Exception:  # noqa: BLE001
                proposal_id = ""
        if not outcome and proposal_id:
            outcome = _record_proposal_outcome(ws, proposal_id, "approved")
        return {
            "ok": True,
            "status": "completed",
            "summary": f"review check approved: {check_id} (trial required)",
            "semantic_output": {
                "approved": True, "check_id": check_id, "proposal_id": proposal_id,
                "check": out.get("check") or trial_check, "trial": trial_check.get("trial") or {},
                "ledger": out.get("ledger") or {}, "proposal_outcome": outcome,
                "idempotent": False,
            },
        }
    if already:
        return {
            "ok": True,
            "status": "completed",
            "skipped": True,
            "idempotent": True,
            "reason": reason,
            "summary": f"review check already approved/active: {check_id}",
            "semantic_output": {
                "approved": False, "idempotent": True, "check_id": check_id,
                "reason": reason, "check": trial_check,
                "trial": trial_check.get("trial") or {},
            },
        }
    return {
        "ok": False,
        "status": "failed",
        "error": f"approval_refused: {reason or 'unknown reason'}",
        "summary": f"review.check.approved refused: {reason or 'unknown reason'}",
        "semantic_output": {"approved": False, "check_id": check_id, "reason": reason},
    }


def _review_check_saturated_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                 params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    checks_mod, err = _try_import("partner.evolution.review_checks")
    if checks_mod is None:
        return _missing_module("review.check.saturated", "review_checks", err)
    check_id = str(payload.get("check_id") or payload.get("class_id") or "")
    check = None
    if check_id:
        try:
            check = checks_mod.check_by_id(ws, check_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "failed",
                    "error": f"check lookup failed: {type(exc).__name__}: {exc}"}
        if check is None:
            return {"ok": False, "status": "failed", "error": f"unknown check: {check_id}",
                    "summary": f"review.check.saturated: unknown check {check_id}"}
        if str(check.get("status") or "") == "saturated":
            return {
                "ok": True, "status": "completed", "idempotent": True,
                "summary": f"check {check_id} already saturated",
                "semantic_output": {"check_id": check_id, "saturated": True,
                                    "idempotent": True, "check": check},
            }
    try:
        out = dict(checks_mod.refresh_lifecycle(ws) or {})
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed",
                "error": f"refresh_lifecycle failed: {type(exc).__name__}: {exc}",
                "summary": "review.check.saturated: lifecycle refresh failed"}
    changed = list(out.get("changed") or [])
    if check_id:
        fresh = checks_mod.check_by_id(ws, check_id) or check
        is_saturated = str((fresh or {}).get("status") or "") == "saturated"
        return {
            "ok": True,
            "status": "completed",
            "skipped": not is_saturated,
            "reason": "" if is_saturated else "saturation_precondition_not_met",
            "summary": f"check {check_id} saturated={is_saturated}",
            "semantic_output": {
                "check_id": check_id, "saturated": is_saturated,
                "changed": changed, "check": fresh, "lifecycle": out,
                "reason": "" if is_saturated else "saturation_precondition_not_met",
            },
        }
    saturated_ids: list[str] = []
    try:
        for row in checks_mod.load_checks(ws):
            if str(row.get("status") or "") == "saturated":
                saturated_ids.append(str(row.get("check_id") or ""))
    except Exception:  # noqa: BLE001
        pass
    return {
        "ok": True,
        "status": "completed",
        "skipped": not bool(changed),
        "reason": "" if changed else "no_lifecycle_change",
        "summary": f"review lifecycle refreshed: {len(changed)} change(s)",
        "semantic_output": {"saturated": saturated_ids, "changed": changed, "lifecycle": out},
    }


def _upstream_verdict(params: Mapping[str, Any]) -> str:
    for node in _upstream_outputs(params):
        semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), Mapping) else {}
        value = semantic.get("verdict") if isinstance(semantic, Mapping) else ""
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return ""


def _protocol_version_promoted_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                    params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    rules_mod, err = _try_import("partner.protocol.rules")
    if rules_mod is None:
        return _missing_module("protocol.version.promoted", "protocol.rules", err)
    try:
        rules_dir = rules_mod.rules_dir(ws)
        state = rules_mod.protocol_state(rules_dir)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed",
                "error": f"protocol_state failed: {type(exc).__name__}: {exc}"}
    current = int(state.get("protocol_version") or 0)
    from_version = payload.get("from_version")
    desired = payload.get("to_version", payload.get("target_version", payload.get("expected_version")))
    try:
        desired_version = int(desired) if desired is not None and str(desired) != "" else None
    except (TypeError, ValueError):
        desired_version = None
    rule_ids = payload.get("rule_ids") or payload.get("rules") or []
    if isinstance(rule_ids, str):
        rule_ids = [rule_ids]
    rule_ids = [str(item) for item in rule_ids if str(item)]
    patch_id = str(payload.get("patch_id") or "")
    note = str(payload.get("note") or "")
    upstream_verdict = _upstream_verdict(params)
    if upstream_verdict and upstream_verdict != "supported" and (rule_ids or patch_id):
        return {
            "ok": False, "status": "denied",
            "error": f"verdict_not_supported: upstream verdict is {upstream_verdict}",
            "summary": "protocol.version.promoted denied: verdict is not supported",
            "semantic_output": {"promoted": False, "denied": True,
                                "reason": "verdict_not_supported",
                                "verdict": upstream_verdict,
                                "upstream_verdict": upstream_verdict,
                                "protocol_version": current},
        }
    if rule_ids or patch_id:
        if not _actor_is_user(env):
            return {
                "ok": False, "status": "denied",
                "error": "user_only_promotion: actor=user is required",
                "summary": "protocol.version.promoted denied: user-only",
                "semantic_output": {"promoted": False, "denied": True,
                                    "reason": "user_only_promotion",
                                    "protocol_version": current},
            }
        if rule_ids:
            approval, approval_err = _try_import("partner.evolution.protocol_approval")
            if approval is None:
                return _missing_module("protocol.version.promoted", "protocol_approval", approval_err)
            try:
                out = dict(approval.approve_rules(
                    ws, rule_ids, approver="user", note=note, directory=rules_dir,
                ) or {})
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "status": "failed",
                        "error": f"rule_approval_failed: {type(exc).__name__}: {exc}",
                        "summary": "protocol.version.promoted: rule approval failed",
                        "semantic_output": {"promoted": False, "protocol_version": current,
                                            "rule_ids": rule_ids}}
            if not out.get("ok"):
                if str(out.get("reason") or "") == "already approved":
                    return {
                        "ok": True, "status": "completed", "skipped": True, "idempotent": True,
                        "summary": "protocol already at the requested approved rules",
                        "semantic_output": {
                            "promoted": False, "idempotent": True,
                            "protocol_version": int(out.get("protocol_version") or current),
                            "rule_ids": rule_ids, "reason": "already approved",
                        },
                    }
                return {"ok": False, "status": "failed",
                        "error": f"rule_approval_refused: {out.get('reason') or 'unknown'}",
                        "summary": "protocol.version.promoted: rule approval refused"}
            new_version = int(out.get("protocol_version") or current)
            _safe_audit(ws, "protocol.version.promoted", {
                "event_id": env["event_id"], "correlation_id": env["correlation_id"],
                "actor": env["actor"], "from_version": current, "protocol_version": new_version,
                "rule_ids": list(out.get("changed") or rule_ids), "patch_id": "",
                "ledger": out.get("ledger") or {},
            })
            return {
                "ok": True,
                "status": "completed",
                "summary": f"protocol promoted to v{new_version} (user approval)",
                "semantic_output": {
                    "promoted": True, "from_version": current,
                    "protocol_version": new_version,
                    "rule_ids": list(out.get("changed") or rule_ids),
                    "approved_rules": out.get("approved_rules") or [],
                    "anchor_regression": out.get("anchor_regression") or {},
                    "ledger": out.get("ledger") or {},
                    "idempotent": False,
                },
            }
        patch_mod, patch_err = _try_import("partner.evolution.protocol_patch")
        if patch_mod is None:
            return _missing_module("protocol.version.promoted", "protocol_patch", patch_err)
        try:
            out = dict(patch_mod.approve_patch(ws, patch_id, approver="user", note=note) or {})
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "failed",
                    "error": f"patch_approval_failed: {type(exc).__name__}: {exc}",
                    "summary": "protocol.version.promoted: patch approval failed"}
        if not out.get("ok"):
            return {"ok": False, "status": "failed",
                    "error": f"patch_approval_refused: {out.get('reason') or 'unknown'}",
                    "summary": "protocol.version.promoted: patch approval refused"}
        new_version = int(out.get("protocol_version") or current)
        _safe_audit(ws, "protocol.version.promoted", {
            "event_id": env["event_id"], "correlation_id": env["correlation_id"],
            "actor": env["actor"], "from_version": current, "protocol_version": new_version,
            "patch_id": patch_id, "ledger": out.get("ledger") or {},
        })
        return {
            "ok": True,
            "status": "completed",
            "summary": f"protocol promoted to v{new_version} via patch {patch_id}",
            "semantic_output": {
                "promoted": True, "from_version": current,
                "protocol_version": new_version, "patch_id": patch_id,
                "target": out.get("target") or "",
                "ledger": out.get("ledger") or {}, "idempotent": False,
            },
        }
    if desired_version is not None and current >= desired_version:
        return {
            "ok": True, "status": "completed", "idempotent": True,
            "summary": f"protocol version already promoted to v{current}",
            "semantic_output": {
                "promoted": False, "idempotent": True,
                "from_version": int(from_version) if str(from_version or "").isdigit() else current,
                "protocol_version": current, "expected_version": desired_version,
                "reason": "already_at_or_above_expected_version",
            },
        }
    reason = "no_user_approval_payload" if desired_version is None else "promotion_not_applied"
    return {
        "ok": True,
        "status": "completed",
        "skipped": True,
        "reason": reason,
        "summary": f"protocol.version.promoted skipped: {reason} (current v{current})",
        "semantic_output": {
            "promoted": False, "protocol_version": current,
            "expected_version": desired_version,
            "from_version": int(from_version) if str(from_version or "").isdigit() else current,
            "reason": reason,
            "hint": "provide rule_ids or patch_id with actor=user, or confirm an already-applied target_version",
        },
    }


def _curiosity_source(params: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    return str(_run_context(params).get("review_source")
               or payload.get("flow_source") or "").strip().lower()


def _proposal_budget(payload: Mapping[str, Any]) -> int:
    try:
        budget = int(payload.get("budget") or 3)
    except (TypeError, ValueError):
        budget = 3
    return max(1, min(budget, 3))


def _source_skip(reason: str, event_type: str, text: str) -> dict[str, Any]:
    return {"ok": True, "status": "completed", "skipped": True, "reason": reason,
            "summary": f"{event_type} skipped: {text}",
            "semantic_output": {"skipped": True, "reason": reason,
                                "proposed": [], "proposal_ids": []}}


def _proposal_result(event_type: str, source: str, reason: str, budget: int, out: Any, *,
                     scope: str = "", extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    out = dict(out) if isinstance(out, Mapping) else {}
    proposed = [
        {"proposal_id": str(row.get("proposal_id") or ""), "check_id": str(row.get("check_id") or ""),
         "name": str(row.get("name") or ""), "source": str(row.get("source") or source),
         "status": str(row.get("status") or "proposed")}
        for row in (out.get("proposed") or []) if isinstance(row, Mapping)
    ]
    proposal_ids = [str(item) for item in (out.get("proposal_ids") or []) if str(item)]
    if not proposal_ids:
        proposal_ids = [row["proposal_id"] for row in proposed if row["proposal_id"]]
    ok = bool(out.get("ok", bool(proposed)))
    error = str(out.get("error") or "")
    semantic = {
        "source": source, "reason": reason, "budget": budget,
        "effective_budget": out.get("effective_budget"),
        "source_weight": out.get("source_weight"),
        "proposed": proposed, "proposal_ids": proposal_ids,
        "dropped": out.get("dropped") or [], "skipped": out.get("skipped") or [],
        "attempt_id": out.get("attempt_id") or "", "auto_approved": False,
        "proposal_ok": ok, "error": error,
        **({"scope": scope} if scope else {}),
        **dict(extra or {}),
    }
    if not ok and not proposed:
        semantic["error"] = error or f"{source} proposal failed"
        return {"ok": False, "status": "failed", "error": semantic["error"],
                "summary": f"{event_type} failed (no proposal recorded)",
                "semantic_output": semantic}
    return {"ok": True, "status": "completed", "skipped": not bool(proposed),
            "reason": "" if proposed else "no_proposal",
            "summary": f"{source} proposed {len(proposed)} check(s); user approval required",
            "semantic_output": semantic}


def _review_curiosity_requested_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                     params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    requested = str(payload.get("source") or "").strip().lower()
    flow_source = _curiosity_source(params, payload)
    if requested == "external" or flow_source == "external":
        return _source_skip("flow_source_external", "review.curiosity.requested",
                            "flow source is external")
    mod, err = _try_import("partner.evolution.review_curiosity")
    fn = getattr(mod, "propose_from_curiosity", None) if mod is not None else None
    if not callable(fn):
        return _missing_module("review.curiosity.requested", "review_curiosity", err)
    reason = str(payload.get("reason") or "saturated")
    if reason not in {"saturated", "residual_backlog", "user_ask"}:
        reason = "saturated"
    scope = str(payload.get("scope") or "")
    budget = _proposal_budget(payload)
    kwargs: dict[str, Any] = {"reason": reason, "scope": scope, "budget": budget}
    if payload.get("provider") is not None:
        kwargs["provider"] = payload["provider"]
    try:
        out = fn(ws, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed",
                "error": f"curiosity_proposal_failed: {type(exc).__name__}: {exc}",
                "summary": "review.curiosity.requested failed",
                "semantic_output": {"source": "curiosity", "reason": reason, "budget": budget,
                                    "proposed": [], "proposal_ids": [], "auto_approved": False}}
    return _proposal_result("review.curiosity.requested", "curiosity", reason, budget, out, scope=scope)


def _review_external_requested_body(ws: Path, env: dict[str, Any], payload: dict[str, Any],
                                    params: Mapping[str, Any], ctx: Any) -> dict[str, Any]:
    requested = str(payload.get("source") or "").strip().lower()
    flow_source = _curiosity_source(params, payload)
    explicit_external = any(key in payload for key in ("sources", "fetcher", "references"))
    if (requested == "curiosity" or flow_source == "curiosity") and not explicit_external:
        return _source_skip("flow_source_curiosity", "review.external.requested",
                            "flow source is curiosity")
    mod, err = _try_import("partner.evolution.review_curiosity")
    fn = getattr(mod, "propose_from_external", None) if mod is not None else None
    if not callable(fn):
        return _missing_module("review.external.requested", "review_curiosity", err)
    reason = str(payload.get("reason") or "internal_exhausted")
    if reason not in {"internal_exhausted", "user_ask"}:
        reason = "internal_exhausted"
    budget = _proposal_budget(payload)
    kwargs: dict[str, Any] = {"reason": reason, "budget": budget}
    if payload.get("sources") is not None:
        kwargs["sources"] = payload["sources"]
    if callable(payload.get("fetcher")):
        kwargs["fetcher"] = payload["fetcher"]
    if payload.get("provider") is not None:
        kwargs["provider"] = payload["provider"]
    try:
        out = fn(ws, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": "failed",
                "error": f"external_proposal_failed: {type(exc).__name__}: {exc}",
                "summary": "review.external.requested failed",
                "semantic_output": {"source": "external", "reason": reason, "budget": budget,
                                    "proposed": [], "proposal_ids": [], "auto_approved": False}}
    extra = {"dropped_sources": (out.get("dropped_sources") or []) if isinstance(out, Mapping) else [],
             "references": (out.get("references") or []) if isinstance(out, Mapping) else []}
    return _proposal_result("review.external.requested", "external", reason, budget, out, extra=extra)


# ---------------------------------------------------------------------------
# public handlers (EventDefinition.handler signature: (ctx, params) -> dict)
# ---------------------------------------------------------------------------
def signal(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Capture an explicit user signal and/or normalize turn text."""
    return _handle("review.signal", ctx, params, _review_signal_body)


def item_created(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Persist candidate improvement item(s) from an explicit payload or pure-rule detect."""
    return _handle("review.item.created", ctx, params, _review_item_created_body)


def item_labeled(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """User-only one-shot label on an item."""
    return _handle("review.item.labeled", ctx, params, _review_item_labeled_body)


def item_reval_requested(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Mark item(s)/check(s) needs_review."""
    return _handle("review.item.reval_requested", ctx, params, _review_item_reval_requested_body)


def item_reval_done(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Record observed re-evaluation result or run deterministic replay."""
    return _handle("review.item.reval_done", ctx, params, _review_item_reval_done_body)


def contract_requested(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Pre-register/validate a review experiment contract (no experiment start)."""
    return _handle("review.contract.requested", ctx, params, _review_contract_requested_body)


def verdict_recorded(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Record an evidence-gate verdict and round accounting (no promotion)."""
    return _handle("review.verdict.recorded", ctx, params, _review_verdict_recorded_body)


def check_proposed(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Agent-only check proposal (or reconcile upstream source proposals)."""
    return _handle("review.check.proposed", ctx, params, _review_check_proposed_body)


def check_approved(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """User-only approval of a proposed check (activates with trial=20)."""
    return _handle("review.check.approved", ctx, params, _review_check_approved_body)


def check_saturated(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Read-time lifecycle refresh / saturation confirmation."""
    return _handle("review.check.saturated", ctx, params, _review_check_saturated_body)


def version_promoted(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """User-only protocol version promotion via existing approval commands."""
    return _handle("protocol.version.promoted", ctx, params, _protocol_version_promoted_body)


def curiosity_requested(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Curiosity-source (inward) check proposal request."""
    return _handle("review.curiosity.requested", ctx, params, _review_curiosity_requested_body)


def external_requested(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    """External-source (outward) check proposal request."""
    return _handle("review.external.requested", ctx, params, _review_external_requested_body)


# ---------------------------------------------------------------------------
# post-delivery hook + flow enqueue helper
# ---------------------------------------------------------------------------
def _delivery_reply(params: Mapping[str, Any]) -> str:
    previous = params.get("previous") if isinstance(params.get("previous"), Mapping) else {}
    semantic = previous.get("semantic_output") if isinstance(previous.get("semantic_output"), Mapping) else {}
    for key in ("message", "text", "answer", "reply"):
        for source in (previous, semantic):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), Mapping) else {}
    for node_id in ("compose", "final_compose", "final_critic", "message_critic", "critic", "narrative"):
        node = flow_outputs.get(node_id)
        if not isinstance(node, Mapping):
            continue
        node_semantic = node.get("semantic_output") if isinstance(node.get("semantic_output"), Mapping) else {}
        for key in ("message", "answer", "text", "reply"):
            for source in (node, node_semantic):
                value = source.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return str(params.get("message") or "")


def review_after_delivery(
    ctx: Any,
    params: Mapping[str, Any],
    *,
    delivered: bool = True,
) -> dict[str, Any]:
    """Cheap, non-blocking pure-rule candidate detection after a reply is delivered.

    Called from ``partner/events/delivery.py::verify`` after ``delivery.send_text``
    confirmed the channel accepted the reply.  It never calls a model, never
    enqueues a Job, and never raises: all failures become a small metadata dict
    that is attached to the verify output.  Items are deduped by
    ``(check_id, message_id/turn_id)`` inside ``review_checks.detect_turn``.
    """

    started = time.perf_counter()

    def _ms() -> float:
        return round((time.perf_counter() - started) * 1000.0, 3)

    if not delivered:
        return {"ran": False, "skipped": True, "reason": "not_delivered", "ms": _ms()}
    workspace = _workspace(ctx, params)
    if workspace is None:
        return {"ran": False, "skipped": True, "reason": "missing_workspace", "ms": _ms()}
    if not review_events_enabled(workspace):
        return {"ran": False, "skipped": True, "reason": "review_events_disabled", "ms": _ms()}
    checks_mod, err = _try_import("partner.evolution.review_checks")
    if checks_mod is None:
        return {"ran": False, "skipped": True, "reason": "review_checks_unavailable",
                "error": err, "ms": _ms()}
    merged = _payload(params)
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), Mapping) else {}
    user_msg = str(merged.get("user_msg") or contract.get("original_request")
                   or params.get("request") or "")
    reply = str(merged.get("reply") or _delivery_reply(params) or "")
    if not user_msg or not reply:
        return {"ran": False, "skipped": True, "reason": "missing_turn_text", "ms": _ms()}
    conversation_id = str(merged.get("conversation_id") or contract.get("web_conversation_id") or "")
    message_id = str(merged.get("message_id") or contract.get("web_message_id") or "")
    turn_id = str(merged.get("turn_id") or message_id or getattr(ctx, "job_id", "")
                  or params.get("flow_id") or "")
    if not turn_id:
        # No stable turn key: signalling only (an item without a dedupe key could
        # duplicate on retry).  The flow handler can still dedupe by event_id.
        return {"ran": True, "skipped": False, "signal_only": True,
                "reason": "no_turn_key", "checks": 0, "created": [], "hits": [],
                "ms": _ms()}
    artifacts = merged.get("artifacts")
    if not isinstance(artifacts, list):
        previous = params.get("previous") if isinstance(params.get("previous"), Mapping) else {}
        previous_semantic = previous.get("semantic_output") if isinstance(previous.get("semantic_output"), Mapping) else {}
        artifacts = list(previous.get("files") or previous_semantic.get("files")
                         or params.get("attachments") or [])
    recent = merged.get("recent_messages")
    if not isinstance(recent, list):
        recent = contract.get("recent_messages")
    context_ref = str(merged.get("context_ref") or params.get("flow_id")
                      or getattr(ctx, "job_id", "") or "")
    try:
        with _candidate_lock(workspace):
            out = checks_mod.detect_turn(
                workspace,
                user_msg=user_msg,
                reply=reply,
                artifacts=artifacts,
                context_ref=context_ref,
                conversation_id=conversation_id,
                message_id=message_id,
                turn_id=turn_id,
                recent_messages=recent if isinstance(recent, list) else None,
                persist=True,
            )
    except Exception as exc:  # noqa: BLE001 - detection must never block delivery
        return {"ran": False, "skipped": True, "reason": "detect_failed",
                "error": f"{type(exc).__name__}: {exc}", "ms": _ms()}
    hits = [row for row in (out.get("results") or [])
            if isinstance(row, Mapping) and row.get("hit")]
    created = [str(item) for item in (out.get("created") or [])]
    return {
        "ran": True,
        "checks": int(out.get("checks") or 0),
        "created": created,
        "created_count": len(created),
        "hits": hits,
        "detected": len(hits),
        "message_id": message_id,
        "turn_id": turn_id,
        "conversation_id": conversation_id,
        "event_type": "review.item.created",
        "ms": _ms(),
    }


def review_after_finalize(
    workspace: str | Path,
    *,
    user_msg: str,
    reply: str,
    artifacts: Iterable[Any] | None = None,
    conversation_id: str = "",
    message_id: str = "",
    job_id: str = "",
    recent_messages: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fallback hook for bubble finalization (covers flows without delivery.verify).

    Runs in the web monitor / lazy-finalize background path (never the user
    request thread).  If ``delivery.verify`` already produced a candidate for
    this turn, it returns ``already_detected`` so the verify hook stays the
    single detection point for verify-bearing flows; legacy flows
    (``research_explain``, ``project_cycle``, ``active_learning`` …) still get
    candidates from the finalized delivered text.
    """

    started = time.perf_counter()

    def _ms() -> float:
        return round((time.perf_counter() - started) * 1000.0, 3)

    ws = Path(str(workspace)).expanduser()
    if not review_events_enabled(ws):
        return {"ran": False, "skipped": True, "reason": "review_events_disabled", "ms": _ms()}
    turn_key = str(message_id or job_id or "")
    items_mod, _ = _try_import("partner.evolution.review_items")
    if items_mod is not None and turn_key:
        try:
            existing = items_mod.load_items(ws)
            if any(str(item.get("message_id") or item.get("turn_id") or "") == turn_key
                   for item in existing):
                return {"ran": False, "skipped": True, "reason": "already_detected",
                        "turn_key": turn_key, "ms": _ms()}
        except Exception:  # noqa: BLE001 - fallback check is best effort
            pass
    paths: list[str] = []
    for row in artifacts or []:
        if isinstance(row, Mapping):
            path = row.get("path")
            if path:
                paths.append(str(path))
        elif isinstance(row, str) and row:
            paths.append(row)
    params = {
        "request": str(user_msg or ""),
        "intent_contract": {
            "original_request": str(user_msg or ""),
            "web_conversation_id": str(conversation_id or ""),
            "web_message_id": str(message_id or ""),
            "correlation_id": str(message_id or job_id or ""),
            "recent_messages": [dict(row) for row in (recent_messages or [])
                                if isinstance(row, Mapping)],
        },
        "previous": {"message": str(reply or ""), "files": paths},
    }
    ctx = type("ReviewCtx", (), {"workspace": str(ws), "job_id": str(job_id or "")})()
    return review_after_delivery(ctx, params, delivered=True)


def review_status(workspace: str | Path, *, manifest_path: str | Path | None = None) -> dict[str, Any]:
    """Read-only status for the component/API surface (no state writes)."""

    ws = Path(str(workspace)).expanduser()
    enabled = review_events_enabled(ws, manifest_path=manifest_path)
    flows: list[str] = []
    try:
        from partner.kernel.ports import flow_registry as build_flow_registry

        registry = build_flow_registry(workspace=str(ws) if ws.exists() else None)
        names = set(registry.names())
        flows = [name for name in REVIEW_FLOW_NAMES if name in names]
    except Exception:  # noqa: BLE001 - status is read-only and must answer
        flows = []
    review_health: dict[str, Any] = {}
    if enabled:
        checks_mod, err = _try_import("partner.evolution.review_checks")
        if checks_mod is None:
            review_health = {"error": err}
        else:
            try:
                review_health = dict(checks_mod.check_health(ws) or {})
            except Exception as exc:  # noqa: BLE001
                review_health = {"error": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "enabled": enabled,
        "workspace": str(ws),
        "events": list(EVENT_TYPES),
        "flows": flows,
        "missing_flows": [name for name in REVIEW_FLOW_NAMES if name not in flows],
        "review_health": review_health,
        "receipts_path": str(ws / RECEIPTS_REL),
    }


def _find_active_review_job(jobs_dir: Path, flow_name: str, key: str) -> dict[str, Any] | None:
    if not key or not jobs_dir.is_dir():
        return None
    try:
        paths = sorted(jobs_dir.glob("job_*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for path in paths:
        row = _read_json(path)
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "") in _TERMINAL_JOB_STATUSES:
            continue
        if str(row.get("flow_type") or "") != flow_name:
            continue
        contract = row.get("intent_contract") if isinstance(row.get("intent_contract"), Mapping) else {}
        payload = contract.get("review_payload") if isinstance(contract.get("review_payload"), Mapping) else {}
        candidate = str(contract.get("review_dedupe_key")
                        or payload.get("event_id") or payload.get("item_id")
                        or contract.get("correlation_id") or "")
        if candidate and candidate == key:
            return row
    return None


def enqueue_review_flow(
    workspace: str | Path,
    flow_name: str,
    *,
    payload: Mapping[str, Any] | None = None,
    correlation_id: str = "",
    actor: str = "runner",
    instance_id: str = "01",
    project_id: str = DEFAULT_PROJECT,
    request: str = "",
    title: str = "",
    dedupe_key: str = "",
) -> dict[str, Any]:
    """Queue one review flow through the existing Job/EventFlow worker mechanism.

    This is the runtime bridge for ``review_*`` flow definitions: there is no
    generic "event triggers a flow" loop, so a user/API action that wants a
    review flow executed creates one internal Job pinned to that flow (the same
    pattern as ``partner/evolution/lab.py``).  No new process, timer or daemon is
    started; the existing shared worker claims the Job on its next poll.  Ordinary
    replies never call this helper.
    """

    ws = Path(str(workspace)).expanduser()
    flow_name = str(flow_name or "")
    if flow_name not in REVIEW_FLOW_NAMES:
        return {"ok": False, "enqueued": False,
                "error": f"not a review flow: {flow_name}",
                "flow_names": list(REVIEW_FLOW_NAMES)}
    if not review_events_enabled(ws):
        return {"ok": True, "enqueued": False, "skipped": True,
                "reason": "review_events_disabled", "flow_name": flow_name,
                "flow_id": "", "job_id": ""}
    body = dict(payload or {})
    actor = actor if actor in ACTORS else "runner"
    try:
        json.dumps(body, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        # Callables (provider/fetcher) belong to direct handler calls or a
        # service injection path; a queued Job payload must be JSON data.
        return {"ok": False, "enqueued": False,
                "error": f"payload_not_json_serializable: {type(exc).__name__}: {exc}",
                "flow_name": flow_name}
    try:
        from datetime import datetime, timezone

        from partner.event_fabric import EventFlowController, EventFlowStore
        from partner.event_fabric.catalog import build_catalog
        from partner.index.job_repository import init as init_jobs
        from partner.kernel.jobs import JobRecord
        from partner.kernel.ports import flow_registry as build_flow_registry

        registry = build_flow_registry(workspace=str(ws))
        try:
            definition = registry.get(flow_name)
        except KeyError:
            return {"ok": False, "enqueued": False,
                    "error": f"flow not registered: {flow_name}",
                    "flow_name": flow_name}
        jobs_dir = ws / "state/application/jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        review_source = str(body.get("source") or "")
        if flow_name == "review_check_proposal" and not review_source:
            review_source = "curiosity"
        key = str(dedupe_key or body.get("event_id") or body.get("item_id")
                  or body.get("check_id") or correlation_id or "")
        existing = _find_active_review_job(jobs_dir, flow_name, key)
        if existing is not None:
            return {
                "ok": True, "enqueued": False, "duplicate": True,
                "job_id": str(existing.get("job_id") or ""),
                "flow_id": str(existing.get("flow_id") or ""),
                "flow_type": flow_name, "flow_version": definition.version,
                "reason": "active_review_job_exists",
            }
        job_id = f"job_{uuid.uuid4().hex[:16]}"
        now = datetime.now(timezone.utc).isoformat()
        correlation = str(correlation_id or body.get("correlation_id") or job_id)
        contract = {
            "original_request": str(request or f"review flow {flow_name}"),
            "mode": "review",
            "entry": "review",
            "actor": actor,
            "correlation_id": correlation,
            "review_flow": flow_name,
            "review_dedupe_key": key,
            "review_payload": body,
        }
        catalog = build_catalog(workspace=str(ws))
        try:
            catalog.snapshot(ws / "state/event_catalog" / f"catalog_{catalog.version}.json")
        except Exception:  # noqa: BLE001 - catalog snapshot is an audit projection
            pass
        store = EventFlowStore(str(ws))
        controller = EventFlowController(store)
        run_context = {
            "correlation_id": correlation,
            "actor": actor,
            "review_flow": flow_name,
            "review_source": review_source,
            "review_payload": body,
        }
        flow_state = controller.start(
            definition,
            catalog_version=catalog.version,
            builtin_catalog_version=catalog.builtin_version,
            task_id=job_id,
            project_id=project_id,
            instance_id=instance_id,
            run_context=run_context,
        )
        flow_state.root_event_id = f"root_{uuid.uuid4().hex[:16]}"
        store.save(flow_state)
        job = JobRecord(
            job_id=job_id,
            project_id=project_id,
            title=str(title or f"review flow: {flow_name}"),
            request=str(request or f"review flow {flow_name}"),
            route="review",
            channel="internal",
            sender_id=f"review:{actor}",
            sender_name="Review Event",
            origin_instance=instance_id,
            assigned_instance=instance_id,
            intake_instance_id=instance_id,
            status="queued",
            created_at=now,
            updated_at=now,
            report_policy="none",
            root_event_id=flow_state.root_event_id,
            intent_contract=contract,
            event_catalog_version=catalog.version,
            flow_id=flow_state.flow_id,
            flow_type=flow_state.flow_type,
            ready_event_ids=list(flow_state.ready_node_ids),
        )
        repo = init_jobs(ws)
        repo.upsert_from_record(
            job.to_dict(), actor="events.review.enqueue_review_flow",
            projection_path=jobs_dir / f"{job.job_id}.json",
        )
        (jobs_dir / f"{job.job_id}.json").write_text(
            json.dumps(job.to_dict(), ensure_ascii=False), encoding="utf-8")
        return {
            "ok": True, "enqueued": True, "job_id": job_id,
            "flow_id": flow_state.flow_id, "flow_type": flow_state.flow_type,
            "flow_version": definition.version, "dedupe_key": key,
            "correlation_id": correlation, "actor": actor,
        }
    except Exception as exc:  # noqa: BLE001 - enqueue failure is returned, not raised
        return {"ok": False, "enqueued": False,
                "error": f"{type(exc).__name__}: {exc}",
                "flow_name": flow_name}


# ---------------------------------------------------------------------------
# EventDefinitions
# ---------------------------------------------------------------------------
_ENVELOPE_PROPERTIES: dict[str, Any] = {
    "event_id": {"type": "string", "description": "Unique event id (idempotency key)"},
    "correlation_id": {"type": "string", "description": "Turn/job/flow correlation id"},
    "actor": {"type": "string", "enum": ["user", "agent", "runner"],
              "description": "Who caused the event; user-only actions require user"},
    "version": {"type": "string", "description": "Event payload version (1.0.0)"},
}
_ENVELOPE_REQUIRED = ["event_id", "correlation_id", "actor", "version"]


def _input_schema(properties: dict[str, Any] | None = None,
                  required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {**_ENVELOPE_PROPERTIES, **(properties or {})},
        "required": [*_ENVELOPE_REQUIRED, *(required or [])],
        "additionalProperties": True,
    }


_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "status": {"type": "string"},
        "event_id": {"type": "string"},
        "correlation_id": {"type": "string"},
        "actor": {"type": "string", "enum": ["user", "agent", "runner"]},
        "version": {"type": "string"},
        "summary": {"type": "string"},
        "semantic_output": {"type": "object"},
    },
    "required": ["ok", "status", "event_id", "correlation_id", "actor", "version",
                 "semantic_output"],
    "additionalProperties": True,
}

_ITEM_ID_PROP = {"item_id": {"type": "string", "description": "Improvement item id"}}
_CHECK_ID_PROP = {"check_id": {"type": "string", "description": "Check id"}}
_USER_MSG_PROP = {
    "user_msg": {"type": "string"},
    "reply": {"type": "string"},
    "artifacts": {"type": "array"},
    "conversation_id": {"type": "string"},
    "message_id": {"type": "string"},
    "turn_id": {"type": "string"},
}


def _definition(name: str, description: str, handler: Callable[[Any, dict[str, Any]], dict[str, Any]],
                *, properties: dict[str, Any] | None = None, required: list[str] | None = None,
                timeout_seconds: int = 60, external_call: bool = False) -> EventDefinition:
    return EventDefinition(
        name,
        "review",
        description,
        handler,
        version=EVENT_VERSION,
        source="builtin",
        execution_method="local",
        input_schema=_input_schema(properties, required),
        output_schema=_OUTPUT_SCHEMA,
        external_call=external_call,
        idempotent=True,
        timeout_seconds=timeout_seconds,
        max_attempts=1,
        concurrency_scope="project",
        permission_class="local",
        granularity="semantic",
        checkpoint_policy="after_terminal",
    )


DEFINITIONS: list[EventDefinition] = [
    _definition(
        "review.signal",
        "Captures an explicit user signal and/or normalizes turn text for candidate detection (no LLM).",
        signal,
        properties={
            "signal": {"type": "object", "description": "Governed signal payload"},
            **_USER_MSG_PROP,
            "check_id": _CHECK_ID_PROP["check_id"],
        },
    ),
    _definition(
        "review.item.created",
        "Persists candidate improvement item(s) from an explicit item or pure-rule detection (idempotent by item/turn key).",
        item_created,
        properties={
            "item": {"type": "object"},
            **_USER_MSG_PROP,
            "check_id": _CHECK_ID_PROP["check_id"],
        },
    ),
    _definition(
        "review.item.labeled",
        "User-only one-shot label on an improvement item (read-only afterwards) + trial refresh.",
        item_labeled,
        properties={
            **_ITEM_ID_PROP,
            "label": {"type": "string"},
            "source": {"type": "string", "enum": ["user"]},
            "note": {"type": "string"},
        },
        required=["item_id", "label"],
    ),
    _definition(
        "review.item.reval_requested",
        "Marks item(s)/check(s) as needing re-evaluation on the current protocol version.",
        item_reval_requested,
        properties={
            **_ITEM_ID_PROP,
            "item_ids": {"type": "array", "items": {"type": "string"}},
            "check_id": _CHECK_ID_PROP["check_id"],
            "reason": {"type": "string"},
        },
    ),
    _definition(
        "review.item.reval_done",
        "Records observed re-evaluation result (or runs deterministic replay) via review command functions.",
        item_reval_done,
        properties={
            **_ITEM_ID_PROP,
            "item_ids": {"type": "array", "items": {"type": "string"}},
            "check_id": _CHECK_ID_PROP["check_id"],
            "observed": {"type": "object"},
            "observed_value": {"type": "string"},
            "unreplayable": {"type": "boolean"},
            "replay": {"type": "boolean"},
            "force": {"type": "boolean"},
            "reason": {"type": "string"},
        },
    ),
    _definition(
        "review.contract.requested",
        "Pre-registers or validates a review experiment contract (no experiment start, no auto-promotion).",
        contract_requested,
        properties={
            "check_id": _CHECK_ID_PROP["check_id"],
            "claim_id": {"type": "string"},
            "design": {"type": "object"},
            "expectations": {"type": "array"},
            "tests": {"type": "object"},
            "replay": {"type": "object"},
            "contract": {"type": "object"},
        },
    ),
    _definition(
        "review.verdict.recorded",
        "Records an evidence-gate verdict and review round accounting (never auto-promotes).",
        verdict_recorded,
        properties={
            "verdict": {"oneOf": [{"type": "string"}, {"type": "object"}]},
            "check_id": _CHECK_ID_PROP["check_id"],
            "claim_id": {"type": "string"},
            "contract": {"type": "object"},
            "arms": {"type": "object"},
            "arm_results": {"type": "object"},
            "minutes": {"type": "number"},
            "model_calls": {"type": "integer"},
            "evidence_refs": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _definition(
        "review.check.proposed",
        "Agent-only capability: proposes a new check (or reconciles proposals from curiosity/external sources); never approves.",
        check_proposed,
        properties={
            "spec": {"type": "object"},
            "source": {"type": "string", "enum": list(_SOURCES)},
            "proposal_ids": {"type": "array", "items": {"type": "string"}},
        },
    ),
    _definition(
        "review.check.approved",
        "User-only approval of a proposed check (activates it with trial=20); records proposal outcome.",
        check_approved,
        properties={
            "check_id": _CHECK_ID_PROP["check_id"],
            "proposal_id": {"type": "string"},
            "target_id": {"type": "string"},
            "note": {"type": "string"},
        },
    ),
    _definition(
        "review.check.saturated",
        "Read-time lifecycle refresh / saturation confirmation (no calendar scheduler, no direct status write).",
        check_saturated,
        properties={"check_id": _CHECK_ID_PROP["check_id"]},
    ),
    _definition(
        "protocol.version.promoted",
        "User-only protocol version promotion through protocol_approval/protocol_patch commands (never agent-driven).",
        version_promoted,
        properties={
            "rule_ids": {"type": "array", "items": {"type": "string"}},
            "patch_id": {"type": "string"},
            "from_version": {"type": "integer"},
            "to_version": {"type": "integer"},
            "target_version": {"type": "integer"},
            "expected_version": {"type": "integer"},
            "note": {"type": "string"},
        },
    ),
    _definition(
        "review.curiosity.requested",
        "Curiosity-source (inward) check proposal request; proposals only, user approval required.",
        curiosity_requested,
        properties={
            "reason": {"type": "string", "enum": ["saturated", "residual_backlog", "user_ask"]},
            "scope": {"type": "string"},
            "budget": {"type": "integer", "minimum": 1, "maximum": 3},
            "source": {"type": "string"},
        },
        timeout_seconds=300,
        external_call=True,
    ),
    _definition(
        "review.external.requested",
        "External-source (outward) check proposal request; untrusted content isolated, user approval required.",
        external_requested,
        properties={
            "reason": {"type": "string", "enum": ["internal_exhausted", "user_ask"]},
            "sources": {"type": "array"},
            "budget": {"type": "integer", "minimum": 1, "maximum": 3},
            "source": {"type": "string"},
        },
        timeout_seconds=300,
        external_call=True,
    ),
]

__all__ = [
    "EVENT_VERSION", "ACTORS", "DEFAULT_PROJECT", "REVIEW_FLOW_NAMES", "EVENT_TYPES",
    "DEFINITIONS", "review_events_enabled", "review_after_delivery", "review_after_finalize",
    "review_status", "enqueue_review_flow",
    "signal", "item_created", "item_labeled", "item_reval_requested", "item_reval_done",
    "contract_requested", "verdict_recorded", "check_proposed", "check_approved",
    "check_saturated", "version_promoted", "curiosity_requested", "external_requested",
]
