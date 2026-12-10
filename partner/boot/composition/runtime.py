"""Declarative composition runtime: profile + patch layers + plugin rows.

Cordis-style mechanics, reduced to what partner needs:

* a **profile** JSON lists plugin rows (see ``rows.PluginRow``);
* ordered **patch layers** insert/replace/remove/disable/group rows;
* rows declare ``provides`` (port entries), ``inject`` (dependencies) and
  ``isolate`` (a failure must not break the rest);
* lifecycle hooks ``start/stop/health/describe`` are optional and honoured;
* **HMR** (hot module reload) re-runs only rows whose implementation file or the
  profile/layers changed, via ``reload()`` or ``start_watch()``.

The runtime is deliberately small and synchronous; it is a declarative provider
layer, not a second process model.
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .layers import apply_layers
from .profiles import load_profile
from .rows import CompositionError, PluginRow

logger = logging.getLogger("partner.boot.composition.runtime")

ENV_COMPOSITION = "PARTNER_COMPOSITION"
ENV_PROFILE = "PARTNER_PROFILE"
ENV_PROFILE_PATCH = "PARTNER_COMPOSITION_PATCH"


def _resolve_symbol(spec: Any) -> Any:
    text = str(spec or "").strip()
    if ":" not in text:
        raise CompositionError(f"provider spec must look like 'module:attr', got {text!r}")
    module_name, _, attr = text.partition(":")
    module = importlib.import_module(module_name.strip())
    return getattr(module, attr.strip())


def _module_file(module_name: str) -> str:
    try:
        module = importlib.import_module(module_name)
    except Exception:  # noqa: BLE001 - report as missing, not crash
        return ""
    return str(getattr(module, "__file__", "") or "")


class Composition:
    """A loaded profile with lifecycle and HMR over its plugin rows."""

    def __init__(self, *, profile_path: str = "", rows: Optional[List[PluginRow]] = None,
                 groups: Optional[List[Dict[str, Any]]] = None,
                 applied_layers: Optional[List[Dict[str, Any]]] = None,
                 source_files: Optional[List[str]] = None) -> None:
        self.profile_path = str(profile_path or "")
        self.rows: List[PluginRow] = list(rows or [])
        self.groups = list(groups or [])
        self.applied_layers = list(applied_layers or [])
        self.source_files = list(source_files or [])
        self._instances: Dict[str, Any] = {}
        self._states: Dict[str, Dict[str, Any]] = {}
        self._provided: Dict[str, Dict[str, Any]] = {}
        self._mtimes: Dict[str, float] = {}
        self._watch_stop = threading.Event()
        self._watch_thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()

    # ── loading ────────────────────────────────────────────────────────
    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "Composition":
        profile_path = Path(path).expanduser().resolve()
        try:
            data = json.loads(profile_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CompositionError(f"cannot read composition profile {profile_path}: {exc}") from exc
        if not isinstance(data, dict):
            raise CompositionError("composition profile must be a JSON object")
        raw_plugins = data.get("plugins") or []
        if not isinstance(raw_plugins, list):
            raise CompositionError("profile field 'plugins' must be a list")
        rows = [PluginRow.from_dict(item, fallback_id=f"row_{index}")
                for index, item in enumerate(raw_plugins)]
        source_files = [str(profile_path)]
        layers: List[Dict[str, Any]] = []
        for index, layer_ref in enumerate(data.get("layers") or []):
            if isinstance(layer_ref, dict):
                layers.append(layer_ref)
                continue
            layer_path = (profile_path.parent / str(layer_ref)).resolve()
            try:
                layer = json.loads(layer_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise CompositionError(f"cannot read patch layer {layer_path}: {exc}") from exc
            layers.append(layer)
            source_files.append(str(layer_path))
        rows, applied = apply_layers(rows, layers)
        groups = [d for d in data.get("groups") or [] if isinstance(d, dict)]
        for step in applied:
            if step.get("op") == "group":
                groups.append({"name": step["name"], "ids": step.get("ids") or []})
        composition = cls(profile_path=str(profile_path), rows=rows, groups=groups,
                          applied_layers=applied, source_files=source_files)
        composition._capture_mtimes()
        return composition

    @classmethod
    def load_profile(cls, name: str, *, extra_layers: Optional[List[Dict[str, Any]]] = None) -> "Composition":
        rows, applied, bundles = load_profile(name, extra_layers=extra_layers or ())
        composition = cls(profile_path=f"profile:{name}", rows=rows,
                          groups=[{"name": f"profile.{name}", "ids": bundles}],
                          applied_layers=applied, source_files=[])
        composition._capture_mtimes()
        return composition

    @classmethod
    def default(cls, workspace: Optional[str] = None) -> Optional["Composition"]:
        profile = str(os.environ.get(ENV_PROFILE) or "").strip()
        path = str(os.environ.get(ENV_COMPOSITION) or "").strip()
        if profile:
            layers: List[Dict[str, Any]] = []
            for patch_path in str(os.environ.get(ENV_PROFILE_PATCH) or "").split(os.pathsep):
                patch_path = patch_path.strip()
                if not patch_path:
                    continue
                try:
                    layers.append(json.loads(Path(patch_path).read_text(encoding="utf-8")))
                except (OSError, ValueError) as exc:
                    raise CompositionError(f"cannot read profile patch {patch_path}: {exc}") from exc
            return cls.load_profile(profile, extra_layers=layers)
        if path:
            return cls.load(path)
        candidates = []
        if workspace:
            candidates.append(Path(workspace).expanduser() / "config" / "composition.json")
        candidates.append(Path(__file__).resolve().parents[3] / "config" / "composition.json")
        for candidate in candidates:
            if candidate.is_file():
                return cls.load(candidate)
        return None

    # ── lifecycle ─────────────────────────────────────────────────────
    def _capture_mtimes(self) -> None:
        for path in self.source_files:
            self._mtimes[path] = self._file_mtime(path)
        for row in self.rows:
            for path in self._row_source_files(row):
                self._mtimes[path] = self._file_mtime(path)

    @staticmethod
    def _file_mtime(path: str) -> float:
        try:
            return Path(path).stat().st_mtime
        except OSError:
            return 0.0

    def _row_source_files(self, row: PluginRow) -> List[str]:
        files = []
        if row.module:
            module_file = _module_file(row.module)
            if module_file:
                files.append(module_file)
        return files

    def _ordered_rows(self) -> List[PluginRow]:
        by_id = {row.id: row for row in self.rows}
        ordered: List[PluginRow] = []
        seen: set[str] = set()
        visiting: set[str] = set()

        def visit(row_id: str) -> None:
            if row_id in seen:
                return
            if row_id in visiting:
                raise CompositionError(f"cyclic inject dependency at row {row_id!r}")
            row = by_id.get(row_id)
            if row is None:
                raise CompositionError(f"inject references unknown row {row_id!r}")
            visiting.add(row_id)
            for dependency in row.inject:
                visit(dependency)
            visiting.discard(row_id)
            seen.add(row_id)
            ordered.append(row)

        for row in self.rows:
            visit(row.id)
        return ordered

    def start_row(self, row: PluginRow) -> Dict[str, Any]:
        state: Dict[str, Any] = {"id": row.id, "status": "disabled" if row.disabled else "starting",
                                 "error": "", "health": {}, "describe": {}}
        if row.disabled:
            self._states[row.id] = state
            return state
        try:
            module = importlib.import_module(row.module) if row.module else None
            instance: Any = None
            if module is not None:
                factory_name = str(row.factory or "build").strip()
                factory = getattr(module, factory_name, None)
                if callable(factory):
                    instance = factory(row.config) if row.config else _call_flexible(factory, row.config)
                else:
                    instance = module
            if instance is not None and row.id not in self._instances:
                self._instances[row.id] = instance
                hook = getattr(instance, "start", None)
                if callable(hook):
                    result = _call_flexible(hook, row.config)
                    state["start_result"] = result
            state["status"] = "started"
            instance = self._instances.get(row.id)
            if instance is not None:
                health = getattr(instance, "health", None)
                if callable(health):
                    state["health"] = health()
                describe = getattr(instance, "describe", None)
                if callable(describe):
                    state["describe"] = describe()
            for port, entries in row.provides.items():
                target = self._provided.setdefault(port, {})
                for key, spec in entries.items():
                    target[key] = _resolve_symbol(spec)
            state["provides"] = {port: sorted(entries) for port, entries in row.provides.items()}
        except Exception as exc:  # noqa: BLE001 - isolation boundary
            state["status"] = "failed"
            state["error"] = f"{type(exc).__name__}: {exc}"
            if not row.isolate:
                self._states[row.id] = state
                raise
        self._states[row.id] = state
        return state

    def start(self) -> Dict[str, Any]:
        with self._lock:
            self._provided = {}
            self._states = {}
            for row in self._ordered_rows():
                self.start_row(row)
        return self.snapshot()

    def stop(self) -> None:
        self._watch_stop.set()
        if self._watch_thread is not None:
            self._watch_thread.join(timeout=2)
            self._watch_thread = None
        with self._lock:
            for row_id, instance in list(self._instances.items()):
                hook = getattr(instance, "stop", None)
                if callable(hook):
                    try:
                        hook()
                    except Exception:  # noqa: BLE001 - stop is best effort
                        logger.debug("composition row stop failed: %s", row_id, exc_info=True)
            self._instances = {}
            for state in self._states.values():
                if state.get("status") == "started":
                    state["status"] = "stopped"

    # ── provides / binding ────────────────────────────────────────────
    def provided_entries(self) -> Dict[str, Dict[str, Any]]:
        return {port: dict(entries) for port, entries in self._provided.items()}

    def bind_into(self, providers: Dict[str, Any]) -> List[str]:
        bound = []
        for port, entries in self._provided.items():
            existing = providers.get(port)
            merged = dict(existing) if isinstance(existing, dict) else {}
            merged.update(entries)
            providers[port] = merged
            bound.append(port)
        return bound

    # ── HMR ───────────────────────────────────────────────────────────
    def _changed_rows(self) -> List[PluginRow]:
        changed = []
        if any(self._file_mtime(path) != self._mtimes.get(path, 0.0) for path in self.source_files):
            return list(self.rows)
        for row in self.rows:
            for path in self._row_source_files(row):
                if self._file_mtime(path) != self._mtimes.get(path, 0.0):
                    changed.append(row)
                    break
        return changed

    def reload(self) -> Dict[str, Any]:
        with self._lock:
            changed = self._changed_rows()
            reloaded: List[str] = []
            errors: List[Dict[str, str]] = []
            for row in changed:
                if row.module:
                    # HMR must defeat the bytecode cache: editing a module within
                    # the same second and same size leaves a "valid" stale .pyc.
                    for source_file in self._row_source_files(row):
                        try:
                            importlib.util.cache_from_source(source_file)
                            Path(importlib.util.cache_from_source(source_file)).unlink(missing_ok=True)
                        except (OSError, ValueError):
                            pass
                    importlib.invalidate_caches()
                    try:
                        importlib.reload(importlib.import_module(row.module))
                    except Exception:  # noqa: BLE001 - keep the previous module
                        pass
                instance = self._instances.pop(row.id, None)
                if instance is not None:
                    stop = getattr(instance, "stop", None)
                    if callable(stop):
                        try:
                            stop()
                        except Exception:  # noqa: BLE001
                            pass
                try:
                    self.start_row(row)
                    reloaded.append(row.id)
                except Exception as exc:  # noqa: BLE001
                    errors.append({"id": row.id, "error": f"{type(exc).__name__}: {exc}"})
                for path in self._row_source_files(row):
                    self._mtimes[path] = self._file_mtime(path)
            for path in self.source_files:
                self._mtimes[path] = self._file_mtime(path)
            return {"reloaded": reloaded, "errors": errors,
                    "rows": len(self.rows), "snapshot": self.snapshot()}

    def start_watch(self, interval: float = 2.0) -> None:
        if self._watch_thread is not None:
            return
        self._watch_stop.clear()

        def loop() -> None:
            while not self._watch_stop.wait(max(0.2, float(interval))):
                try:
                    self.reload()
                except Exception:  # noqa: BLE001 - watcher must keep running
                    logger.debug("composition HMR reload failed", exc_info=True)

        self._watch_thread = threading.Thread(target=loop, daemon=True,
                                              name="partner-composition-hmr")
        self._watch_thread.start()

    # ── introspection ─────────────────────────────────────────────────
    def snapshot(self) -> Dict[str, Any]:
        rows = []
        for row in self.rows:
            state = self._states.get(row.id, {})
            rows.append({
                "id": row.id, "name": row.name, "module": row.module,
                "inject": list(row.inject), "isolate": row.isolate,
                "disabled": row.disabled, "provides": row.provides,
                "status": state.get("status", "pending"),
                "error": state.get("error", ""),
                "health": state.get("health") or {},
                "describe": state.get("describe") or {},
            })
        return {
            "profile": self.profile_path,
            "rows": rows,
            "groups": self.groups,
            "applied_layers": self.applied_layers,
            "source_files": list(self.source_files),
            "bound_ports": sorted(self._provided),
            "hmr_watching": self._watch_thread is not None,
        }


def _call_flexible(fn: Any, config: Dict[str, Any]) -> Any:
    """Call a lifecycle hook that may take no args or one config dict."""

    try:
        signature = inspect.signature(fn)
        positional = [p for p in signature.parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        has_varargs = any(p.kind == p.VAR_POSITIONAL for p in signature.parameters.values())
        if positional and not has_varargs:
            result = fn(config)
        else:
            result = fn()
    except (TypeError, ValueError):
        result = fn()
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    return result


__all__ = ["Composition", "CompositionError", "ENV_COMPOSITION"]
