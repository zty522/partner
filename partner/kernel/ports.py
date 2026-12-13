"""Kernel ports: the kernel resolves higher-layer providers through bound ports.

The kernel (layer 0) must not import capability/product/flows layers. Every such
dependency is declared here as a semantic helper, bound at runtime by the
composition root (``partner/boot/composer.py``). Tests and alternative
deployments can replace a binding with ``bind(name, {...})``.
"""

from __future__ import annotations

from typing import Any

BINDINGS: "dict[str, dict[str, Any]]" = {}

_INSTALL_ATTEMPTED = False


class PortUnavailable(RuntimeError):
    """A kernel port has no bound provider (and no composition root available)."""


def bind(name: str, providers: "dict[str, Any]", *, replace: bool = True) -> None:
    if name in BINDINGS and not replace:
        raise PortUnavailable(f"kernel port {name!r} is already bound")
    BINDINGS[name] = dict(providers)


def unbind(name: "str | None" = None) -> None:
    if name is None:
        BINDINGS.clear()
    else:
        BINDINGS.pop(name, None)


def _ensure_defaults() -> None:
    """Ask the composition root to bind the real providers (once)."""
    global _INSTALL_ATTEMPTED
    if BINDINGS or _INSTALL_ATTEMPTED:
        return
    _INSTALL_ATTEMPTED = True
    # The composition root installs bindings from the process entry point;
    # the kernel never imports it (see docs/spec/kernel.md).


def provider(name: str) -> "dict[str, Any]":
    """Return the provider bundle bound to ``name``."""
    if name in BINDINGS:
        return BINDINGS[name]
    _ensure_defaults()
    if name in BINDINGS:
        return BINDINGS[name]
    raise PortUnavailable(
        f"kernel port {name!r} is not bound; call partner.boot.composer.install() "
        f"or bind it explicitly for this deployment"
    )


def _port(name: str) -> Any:
    return provider(name)


def job_task_bridge(workspace: Any) -> Any:
    """Return the Job -> task-graph bridge factory (task graph step 3)."""

    return _port("job_task_bridge")["factory"](workspace)


def task_scheduler_factory(workspace: Any, *, worker_id: str = "", lease_seconds: float = 120.0) -> Any:
    """Build a task-graph scheduler bound to ``workspace`` (task graph step 8)."""

    return _port("task_scheduler")["factory"](
        workspace, worker_id=worker_id, lease_seconds=lease_seconds
    )


# --------------------------------------------------------------------------
# Semantic helpers (the API kernel modules call).
# --------------------------------------------------------------------------

def create_adapter(backend: str, workspace_path: str, model: Any = None, provider: Any = None) -> Any:
    return _port("adapters")["create_adapter"](
        backend, workspace_path, model=model, provider=provider
    )


def direct_adapter_class() -> Any:
    return _port("adapters")["DirectAdapter"]


def direct_api() -> Any:
    return _port("adapters")["direct_api"]


def publish_gate(**kwargs: Any) -> dict:
    return _port("messaging")["publish_gate"](**kwargs)


def last_push_ts(workspace: Any) -> float:
    return _port("messaging")["last_push_ts"](workspace)


def active_controls(root: Any, *, persona_hint: str = "") -> list:
    return _port("messaging")["active_controls"](root, persona_hint=persona_hint)


def project_registry(workspace_root: Any) -> Any:
    return _port("projects")["registry_cls"](workspace_root=workspace_root)


def session_context(workspace_root: Any) -> Any:
    return _port("projects")["session_context_cls"](workspace_root=workspace_root)


def effective_max_active(root: Any) -> int:
    return _port("governance")["effective_max_active"](root)


def iteration_receipt_models() -> tuple:
    governance = _port("governance")
    return governance["IterationReceipt"], governance["NextAction"]


def load_candidate_skills(root: Any) -> list:
    return _port("governance")["load_candidate_skills"](root)


def submit_client() -> tuple:
    application = _port("application")
    return application["SubmitPayload"], application["submit"]


def memory_projector(workspace: Any) -> Any:
    return _port("memory")["MemoryProjector"](workspace)


def application_service(workspace: Any) -> Any:
    return _port("app_service")["service_cls"](workspace)


def events_interaction() -> Any:
    """Event-handler functions used by the application submit pipeline."""
    return _port("events_interaction")["module"]


def api_config_resolver() -> Any:
    """Return the api.json resolver (adapters capability)."""
    return _port("api_config")["resolve"]


def optional_adapters() -> dict:
    """Optional third-party adapters discovered by the composition root."""
    return dict(_port("optional_adapters"))


def benchmark_acceptance() -> Any:
    """Return the benchmark acceptance evaluator (legacy capability)."""
    return _port("benchmark")["evaluate_run"]


def events_llm_utils() -> Any:
    """Low-level event LLM helpers (legacy benchmark capability)."""
    return _port("events_llm_utils")["module"]


def event_run_log(root: Any, task_id: Any) -> Any:
    """Return the run-log recorder for one task (runtime capability)."""
    return _port("run_log")["cls"](root, task_id)


def governance_tools() -> dict:
    """Governance helpers used by the evolution product domain."""
    return dict(_port("governance_tools"))


def decision_handoff() -> dict:
    """Mind decision-loop hooks used by governance."""
    return dict(_port("decision_handoff"))


def bdk_promotion_guard() -> dict:
    """BDK promotion guard hooks used by governance/learn flows."""
    return dict(_port("bdk_promotion_guard"))


def project_dir(workspace: Any, project_name: Any) -> Any:
    return _port("projects")["project_dir"](workspace, project_name)


def eval_task_runner() -> Any:
    """Return the deterministic eval-task runner (product eval capability)."""

    return _port("eval_task")["run"]


def node_step_executor() -> Any:
    """Return the task-graph node step executor (P2b, bound by the composition root).

    The runtime (kernel layer) must not import the orchestration capability, so
    graph-node execution is reached through this port.
    """

    return _port("node_step_executor")["run"]


def graph_run_recorder() -> Any:
    """Return the scheduler-dispatched workflow run recorder (P3b port)."""

    return _port("graph_run_recorder")["record"]


def workflow_runner() -> Any:
    """Return the workflow document runner (capability layer, bound at boot)."""

    return _port("workflow_runner")["run_document"]


def flow_registry(workspace: Any = None) -> Any:
    return _port("flows")["build_flow_registry"](workspace)


def flow_candidate_validate(document: Any, *, repo_root: Any = None) -> Any:
    return _port("flow_candidates")["validate"](repo_root=repo_root, document=document)


def flow_candidate_stage(document: Any, *, repo_root: Any = None, stage_dir: Any = None) -> Any:
    return _port("flow_candidates")["stage"](repo_root=repo_root, document=document,
                                             stage_dir=stage_dir)


def flow_candidate_files(document: Any, *, repo_root: Any = None) -> Any:
    return _port("flow_candidates")["files"](repo_root=repo_root, document=document)


def flow_definitions() -> Any:
    return _port("flow_catalog")["definitions"]()


def event_llm_call_model(ctx: Any, **kwargs: Any) -> Any:
    return _port("event_llm")["call_model"](ctx, **kwargs)


def submit_self_improvement() -> Any:
    return _port("self_improvement_submit")["submit"]


def resource_catalog() -> Any:
    return _port("resource_catalog")["ResourceCatalog"]()


def auto_lab_runtime() -> Any:
    return _port("auto_lab")["maybe_trigger_runtime_auto_lab"]


def event_builtin_definitions() -> Any:
    return _port("events_definitions")["builtin_definitions"]()


def event_orchestration_assess(ctx: Any, params: Any) -> Any:
    return _port("events_definitions")["orchestration_assess"](ctx, params)


def runtime_action_execute_inline(ctx: Any, params: Any) -> Any:
    return _port("runtime_events")["action_execute_inline"](ctx, params)


def runtime_cycle_enrich(ctx: Any, initial: Any, outputs: Any) -> Any:
    return _port("runtime_events")["cycle_enrich"](ctx, initial, outputs)


def supervision_monitors() -> tuple:
    events = _port("runtime_events")
    return events["monitor_judge"], events["monitor_compose"]


def resolve_foresight(*args: Any, **kwargs: Any) -> Any:
    return _port("evolution_runtime")["resolve_foresight"](*args, **kwargs)


def code_patch_helpers() -> tuple:
    return tuple(_port("evolution_runtime")["code_patch_helpers"])


__all__ = [
    "BINDINGS",
    "PortUnavailable",
    "bind",
    "unbind",
    "provider",
    "create_adapter",
    "direct_adapter_class",
    "direct_api",
    "publish_gate",
    "last_push_ts",
    "active_controls",
    "project_registry",
    "session_context",
    "effective_max_active",
    "iteration_receipt_models",
    "load_candidate_skills",
    "submit_client",
    "memory_projector",
    "application_service",
    "project_dir",
    "flow_registry",
    "auto_lab_runtime",
    "resource_catalog",
    "submit_self_improvement",
    "event_llm_call_model",
    "event_builtin_definitions",
    "flow_candidate_files",
    "flow_candidate_stage",
    "flow_candidate_validate",
    "flow_definitions",
    "event_orchestration_assess",
    "runtime_action_execute_inline",
    "runtime_cycle_enrich",
    "supervision_monitors",
    "resolve_foresight",
    "code_patch_helpers",
    "job_task_bridge",
    "task_scheduler_factory",
]
