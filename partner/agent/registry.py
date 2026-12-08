"""Component registry v1: discovery, validation, lifecycle, health report.

The registry owns the hard constraints from ``docs/spec/component_protocol.md``:

1. ``api_version != 1`` → ``ERR_COMPONENT_API_VERSION`` (raised by
   :func:`partner.agent.component.load_manifest`).
2. duplicate ``name`` → ``ERR_COMPONENT_DUPLICATE``.
3. unsatisfiable ``requires`` → ``ERR_COMPONENT_DEPENDENCY``.
4. broken ``entrypoint`` → ``ERR_COMPONENT_ENTRYPOINT``.
5. invalid manifest → ``ERR_COMPONENT_MANIFEST`` with a field path.

A failing component never breaks the process: it is marked ``failed`` and the
error is carried in :meth:`ComponentRegistry.report` / :meth:`describe`.

Lifecycle methods are synchronous to call (``reg.start_all()``) because
components may implement sync **or** async hooks; internally the registry
awaits what is awaitable.  For callers inside an event loop the returned value
is also awaitable, so both ``reg.start_all()`` and ``await reg.start_all()``
work and execute exactly once.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .component import (
    ComponentContext,
    ComponentManifest,
    _maybe_await,
    _noop_emit,
    load_manifest,
    resolve_entrypoint,
)
from .errors import (
    ERR_COMPONENT_DEPENDENCY,
    ERR_COMPONENT_DUPLICATE,
    ERR_COMPONENT_ENTRYPOINT,
    ERR_COMPONENT_START,
    ComponentError,
)

DEFAULT_COMPONENT_ROOT = Path(__file__).resolve().parent.parent / "components"
"""Default discovery root: ``partner/components``."""

ALLOWED_REQUIRE_KEYS = frozenset(
    {
        "tool",
        "llm",
        "flow",
        "projection",
        "capability",
        "policy",
        "storage",
        "fs",
        "shell",
        "session",
    }
)
"""Requirement keys the v1 registry can resolve.

The real dependency graph (``capability@1`` providers, services, …) arrives
later; v1 only guarantees that a component does not require an unknown slot.
"""

# component statuses
STATUS_DISCOVERED = "discovered"
STATUS_STARTED = "started"
STATUS_STOPPED = "stopped"
STATUS_FAILED = "failed"
STATUS_DISABLED = "disabled"


@dataclass
class ComponentInfo:
    """Machine-readable one-line summary of a discovered component."""

    name: str
    version: str = ""
    kind: str = ""
    summary: str = ""
    status: str = STATUS_DISCOVERED
    path: Optional[Path] = None
    docs: Optional[str] = None
    error: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """JSON-serializable view (used by ``list()`` consumers and reports)."""

        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": self.summary,
            "status": self.status,
            "path": str(self.path) if self.path is not None else None,
            "docs": self.docs,
            "error": self.error,
        }


@dataclass
class LoadedComponent:
    """A manifest plus (once built) its runtime instance and context.

    Attribute access falls back to the instance, so
    ``registry.get("demo_echo").execute(...)`` works while
    ``registry.get("demo_echo").manifest`` / ``.info`` stay available.
    """

    manifest: Optional[ComponentManifest] = None
    instance: Any = None
    context: Optional[ComponentContext] = None
    info: Optional[ComponentInfo] = None

    def __getattr__(self, item: str) -> Any:
        if item.startswith("__"):
            raise AttributeError(item)
        instance = self.__dict__.get("instance")
        if instance is not None:
            try:
                return getattr(instance, item)
            except AttributeError:
                pass
        raise AttributeError(f"LoadedComponent has no attribute {item!r}")

    @property
    def name(self) -> str:
        if self.manifest is not None:
            return self.manifest.name
        return self.info.name if self.info is not None else ""

    @property
    def version(self) -> str:
        if self.manifest is not None:
            return self.manifest.version
        return self.info.version if self.info is not None else ""

    @property
    def kind(self) -> str:
        if self.manifest is not None:
            return self.manifest.kind
        return self.info.kind if self.info is not None else ""

    @property
    def status(self) -> str:
        return self.info.status if self.info is not None else STATUS_DISCOVERED


class _ImmediateResult:
    """An already-computed result that may also be awaited.

    Lets ``reg.start_all()`` serve both a synchronous caller and
    ``await reg.start_all()`` in an async caller without running the work twice.
    """

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __await__(self):  # type: ignore[override]
        if False:  # pragma: no cover - makes this a generator
            yield None
        return self.value

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"_ImmediateResult({self.value!r})"


def _await_blocking(coro: Any) -> Any:
    """Run ``coro`` to completion from synchronous code.

    When an event loop is already running in this thread (async caller that
    ignored the awaitable wrapper) the coroutine is executed on a private
    loop in a helper thread instead of raising ``RuntimeError``.
    """

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    values: List[Any] = []
    failures: List[BaseException] = []

    def _runner() -> None:
        try:
            values.append(asyncio.run(coro))
        except BaseException as exc:  # pragma: no cover - defensive
            failures.append(exc)

    thread = threading.Thread(
        target=_runner, name="partner-component-lifecycle", daemon=True
    )
    thread.start()
    thread.join()
    if failures:
        raise failures[0]
    return values[0]


class ComponentRegistry:
    """Discover, verify and run component-protocol-v1 components."""

    def __init__(
        self,
        workspace: Optional[Path] = None,
        root: Optional[Path] = None,
        *,
        settings: Optional[Dict[str, Any]] = None,
        services: Optional[Dict[str, Any]] = None,
        log: Any = None,
        session_id: Optional[str] = None,
        emit: Any = None,
    ) -> None:
        self.workspace = Path(workspace) if workspace is not None else Path.cwd()
        self.default_root = Path(root) if root is not None else DEFAULT_COMPONENT_ROOT
        self._settings = dict(settings or {})
        self._services = dict(services or {})
        self._log = log
        self._session_id = session_id
        self._emit = emit

        self._infos: Dict[str, ComponentInfo] = {}
        self._manifests: Dict[str, ComponentManifest] = {}
        self._dirs: Dict[str, Path] = {}
        self._instances: Dict[str, Any] = {}
        self._contexts: Dict[str, ComponentContext] = {}

    # ── discovery ───────────────────────────────────────────────────────
    def discover(
        self,
        root: Optional[Path] = None,
        *,
        roots: Optional[Iterable[Path]] = None,
    ) -> List[ComponentInfo]:
        """Scan ``<root>/*/manifest.json`` and validate every component.

        ``root`` defaults to :data:`DEFAULT_COMPONENT_ROOT`
        (``partner/components``).  ``roots=[...]`` is accepted as well (the
        plural form used in the protocol document).  Discovery is idempotent:
        it resets previous state first.
        """

        targets = self._resolve_roots(root, roots)
        self._reset()
        for target in targets:
            try:
                manifest_paths = sorted(target.glob("*/manifest.json"))
            except OSError:  # pragma: no cover - defensive
                continue
            for manifest_path in manifest_paths:
                self._register_component_dir(manifest_path.parent)
        return self.list()

    def _resolve_roots(
        self,
        root: Optional[Path],
        roots: Optional[Iterable[Path]],
    ) -> List[Path]:
        if roots is not None:
            if isinstance(roots, (str, Path)):
                return [Path(roots)]
            return [Path(item) for item in roots]
        if root is not None:
            if isinstance(root, (str, Path)):
                return [Path(root)]
            return [Path(item) for item in root]  # sequence of roots
        return [self.default_root]

    def _register_component_dir(self, component_dir: Path) -> Optional[ComponentInfo]:
        """Load one component directory and record its info (never raises)."""

        try:
            manifest = load_manifest(component_dir / "manifest.json")
        except ComponentError as exc:
            info = ComponentInfo(
                name=component_dir.name,
                status=STATUS_FAILED,
                path=component_dir,
                error=exc.to_dict(),
            )
            key = self._unique_key(info.name)
            self._infos[key] = info
            self._dirs[key] = component_dir
            return info

        # Hard constraint 2: unique name.
        if manifest.name in self._infos:
            duplicate = ComponentError(
                ERR_COMPONENT_DUPLICATE,
                message=f"duplicate component name: {manifest.name}",
                field="name",
            )
            info = ComponentInfo(
                name=manifest.name,
                version=manifest.version,
                kind=manifest.kind,
                summary=manifest.summary,
                status=STATUS_FAILED,
                path=component_dir,
                docs=manifest.docs,
                error=duplicate.to_dict(),
            )
            key = self._unique_key(manifest.name)
            self._infos[key] = info
            self._dirs[key] = component_dir
            return info

        info = ComponentInfo(
            name=manifest.name,
            version=manifest.version,
            kind=manifest.kind,
            summary=manifest.summary,
            status=STATUS_DISCOVERED,
            path=component_dir,
            docs=manifest.docs,
        )
        self._infos[manifest.name] = info
        self._manifests[manifest.name] = manifest
        self._dirs[manifest.name] = component_dir

        # Hard constraint 3: satisfiable requirements.
        dependency_error = self._check_requires(manifest)
        if dependency_error is not None:
            self._mark_failed(info, dependency_error)
            return info

        # Hard constraint 4: usable entrypoint (file existence checked here;
        # the import/factory is resolved at start time).
        entrypoint_error = self._check_entrypoint(manifest, component_dir)
        if entrypoint_error is not None:
            self._mark_failed(info, entrypoint_error)
            return info

        # ``enabled: false`` components are listed but not started.
        if not manifest.enabled:
            info.status = STATUS_DISABLED
        return info

    def _unique_key(self, base: str) -> str:
        if base not in self._infos:
            return base
        index = 2
        while f"{base}~{index}" in self._infos:
            index += 1
        return f"{base}~{index}"

    def _check_requires(self, manifest: ComponentManifest) -> Optional[ComponentError]:
        for key, version in manifest.requires.items():
            if key not in ALLOWED_REQUIRE_KEYS:
                return ComponentError(
                    ERR_COMPONENT_DEPENDENCY,
                    message=f"unsupported requirement: {key}@{version}",
                    field=f"requires.{key}",
                )
        return None

    def _check_entrypoint(
        self, manifest: ComponentManifest, component_dir: Path
    ) -> Optional[ComponentError]:
        try:
            relative_file, factory_name = manifest.entrypoint.rsplit(":", 1)
        except ValueError:
            return ComponentError(
                ERR_COMPONENT_ENTRYPOINT,
                message=f"entrypoint must look like 'component.py:build': {manifest.entrypoint!r}",
                field="entrypoint",
            )
        target = (Path(component_dir).resolve() / relative_file).resolve()
        try:
            target.relative_to(Path(component_dir).resolve())
        except ValueError:
            return ComponentError(
                ERR_COMPONENT_ENTRYPOINT,
                message=f"entrypoint escapes the component directory: {relative_file}",
                field="entrypoint",
            )
        if not target.is_file():
            return ComponentError(
                ERR_COMPONENT_ENTRYPOINT,
                message=f"entrypoint file not found: {relative_file}",
                field="entrypoint",
            )
        if not factory_name.isidentifier():
            return ComponentError(
                ERR_COMPONENT_ENTRYPOINT,
                message=f"invalid factory name: {factory_name}",
                field="entrypoint",
            )
        return None

    # ── read surface ────────────────────────────────────────────────────
    def list(self, kind: Optional[str] = None) -> List[ComponentInfo]:
        """Return component infos, optionally filtered by ``kind``."""

        infos = sorted(
            self._infos.values(),
            key=lambda info: (info.name, str(info.path or "")),
        )
        if kind is not None:
            infos = [info for info in infos if info.kind == kind]
        return infos

    def get(self, name: str) -> LoadedComponent:
        """Return the loaded component record (instance is present if started)."""

        info = self._infos.get(name)
        if info is None:
            raise KeyError(name)
        return LoadedComponent(
            manifest=self._manifests.get(name),
            instance=self._instances.get(name),
            context=self._contexts.get(name),
            info=info,
        )

    def describe(self, name: str) -> Dict[str, Any]:
        """Self-evolution view: manifest + README prose + runtime status.

        README text is truncated to the first 4000 characters.  The result is
        always JSON-serializable.
        """

        loaded = self.get(name)
        info = loaded.info
        manifest = loaded.manifest
        data: Dict[str, Any] = manifest.to_dict() if manifest is not None else {
            "name": info.name
        }

        docs_text = ""
        component_dir = info.path
        if component_dir is not None:
            docs_rel = manifest.docs if manifest is not None else None
            docs_rel = docs_rel or "README.md"
            docs_path = Path(component_dir) / docs_rel
            try:
                if docs_path.is_file():
                    docs_text = docs_path.read_text(
                        encoding="utf-8", errors="replace"
                    )[:4000]
            except OSError:  # pragma: no cover - defensive
                docs_text = ""

        data["status"] = info.status
        data["docs_text"] = docs_text
        data["path"] = str(component_dir) if component_dir is not None else None
        data["error"] = info.error
        return data

    def report(self) -> Dict[str, Any]:
        """Global health report (JSON-serializable)."""

        infos = self.list()
        counts = {
            STATUS_DISCOVERED: 0,
            STATUS_STARTED: 0,
            STATUS_STOPPED: 0,
            STATUS_FAILED: 0,
            STATUS_DISABLED: 0,
        }
        for info in infos:
            counts[info.status] = counts.get(info.status, 0) + 1
        return {
            "ok": counts[STATUS_FAILED] == 0,
            "workspace": str(self.workspace),
            "root": str(self.default_root),
            "total": len(infos),
            "started": counts[STATUS_STARTED],
            "stopped": counts[STATUS_STOPPED],
            "failed": counts[STATUS_FAILED],
            "disabled": counts[STATUS_DISABLED],
            "discovered": counts[STATUS_DISCOVERED],
            "components": [info.to_dict() for info in infos],
        }

    # ── lifecycle ───────────────────────────────────────────────────────
    def start_all(self, ctx: Optional[ComponentContext] = None) -> Any:
        """Build and ``start()`` every discovered component.

        Failures are contained: the component becomes ``failed`` with the error
        recorded, and the remaining components still start.  Returns an
        awaitable health report (already computed).
        """

        return _ImmediateResult(_await_blocking(self._start_all(ctx)))

    async def _start_all(self, ctx: Optional[ComponentContext]) -> Dict[str, Any]:
        for key, info in list(self._infos.items()):
            if info.status != STATUS_DISCOVERED:
                continue
            manifest = self._manifests.get(key)
            if manifest is None:  # pragma: no cover - defensive
                continue
            await self._start_one(key, manifest, info, ctx)
        return self.report()

    async def _start_one(
        self,
        key: str,
        manifest: ComponentManifest,
        info: ComponentInfo,
        ctx: Optional[ComponentContext],
    ) -> bool:
        try:
            component_ctx = ctx or self._make_context(manifest)
            factory = resolve_entrypoint(manifest, self._dirs[key])
            built = factory(component_ctx)
            built = await _maybe_await(built)
            if built is None:
                raise ComponentError(
                    ERR_COMPONENT_START,
                    message="build(ctx) returned None",
                    field="build",
                )
            try:
                setattr(built, "manifest", manifest)
            except Exception:  # pragma: no cover - slots/frozen objects
                pass
            missing = [
                method
                for method in ("start", "stop", "health", "describe")
                if not callable(getattr(built, method, None))
            ]
            if missing:
                raise ComponentError(
                    ERR_COMPONENT_START,
                    message=f"component is missing methods: {', '.join(missing)}",
                    field="build",
                )
            await _maybe_await(built.start())
        except ComponentError as exc:
            self._mark_failed(info, exc)
            self._safe_emit(
                "component/error",
                {"component": manifest.name, "code": exc.code, "message": str(exc)},
            )
            return False
        except Exception as exc:
            wrapped = ComponentError(
                ERR_COMPONENT_START,
                message=f"start failed: {exc}",
                field="start",
                details={"exception": type(exc).__name__},
            )
            self._mark_failed(info, wrapped)
            self._safe_emit(
                "component/error",
                {
                    "component": manifest.name,
                    "code": ERR_COMPONENT_START,
                    "message": str(exc),
                },
            )
            return False

        self._instances[key] = built
        self._contexts[key] = component_ctx
        info.status = STATUS_STARTED
        info.error = None
        self._safe_emit(
            "component/registered",
            {
                "component": manifest.name,
                "version": manifest.version,
                "kind": manifest.kind,
            },
        )
        return True

    def stop_all(self) -> Any:
        """Call ``stop()`` on every started component (failures contained)."""

        return _ImmediateResult(_await_blocking(self._stop_all()))

    async def _stop_all(self) -> Dict[str, Any]:
        for key, instance in list(self._instances.items()):
            info = self._infos.get(key)
            if info is None or info.status != STATUS_STARTED:
                continue
            try:
                await _maybe_await(instance.stop())
            except Exception as exc:
                self._mark_failed(
                    info,
                    ComponentError(
                        ERR_COMPONENT_START,
                        message=f"stop failed: {exc}",
                        field="stop",
                        details={"exception": type(exc).__name__},
                    ),
                )
                continue
            info.status = STATUS_STOPPED
        return self.report()

    # ── internals ───────────────────────────────────────────────────────
    def _make_context(self, manifest: ComponentManifest) -> ComponentContext:
        return ComponentContext(
            workspace=self.workspace,
            settings=dict(self._settings),
            log=self._log,
            emit=self._emit if self._emit is not None else _noop_emit,
            services=dict(self._services),
            session_id=self._session_id,
            registry=self,
        )

    @staticmethod
    def _mark_failed(info: ComponentInfo, error: ComponentError) -> None:
        info.status = STATUS_FAILED
        info.error = error.to_dict()

    def _safe_emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._emit is None:
            return
        try:
            self._emit(event_type, payload)
        except Exception:  # pragma: no cover - never break the registry
            pass

    def _reset(self) -> None:
        self._infos.clear()
        self._manifests.clear()
        self._dirs.clear()
        self._instances.clear()
        self._contexts.clear()


__all__ = [
    "ALLOWED_REQUIRE_KEYS",
    "ComponentInfo",
    "ComponentRegistry",
    "DEFAULT_COMPONENT_ROOT",
    "LoadedComponent",
]
