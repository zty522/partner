"""Thin host adapter from partner to the independent ``cf-gate`` protocol.

The verdict logic lives in the standalone cf-gate package (``cf/verdict.py``),
never in partner.  This module only locates it, maps partner receipts into
arm receipts, and writes counterfactual labels into partner's existing ledger
and negative-knowledge stores.

Location precedence (first valid wins; never inlined):

1. ``PARTNER_CFGATE_ROOT`` — partner-specific explicit root; **strict** (a bad
   value is reported as unavailable instead of silently falling back);
2. ``CFGATE_ROOT`` — legacy explicit root (skipped with a diagnostic if invalid);
3. config ``root``/``cf_root``/``path``: ``PARTNER_CFGATE_CONFIG`` file (strict),
   else ``<workspace>/config/cfgate.json`` (``PARTNER_WORKSPACE`` or
   ``~/partner_workspace``);
4. installed package: ``import cf`` in this interpreter;
5. installed CLI: ``cf`` on ``PATH`` (or ``PARTNER_CFGATE_CLI``) whose sibling
   interpreter can import ``cf``;
6. legacy development fallbacks: ``~/cf-gate``, ``<repo>/cf-gate``,
   ``<repo>/release/cf-gate``.

A missing/broken package never silently succeeds: ``cf_available()`` is false,
``evaluate_verdict()`` returns ``inconclusive`` with an explicit reason, and
``validate_contract()`` raises ``cf-gate package unavailable``.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping

CFGATE_ROOT_ENV = "CFGATE_ROOT"
PARTNER_CFGATE_ROOT_ENV = "PARTNER_CFGATE_ROOT"
PARTNER_CFGATE_CONFIG_ENV = "PARTNER_CFGATE_CONFIG"
PARTNER_CFGATE_CLI_ENV = "PARTNER_CFGATE_CLI"
CFGATE_CONFIG_RELPATH = "config/cfgate.json"
UNAVAILABLE_PREFIX = "cf-gate package unavailable"


def _home_dir() -> Path:
    return Path.home()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _default_workspace() -> Path | None:
    raw = os.environ.get("PARTNER_WORKSPACE", "").strip()
    if raw:
        return Path(raw).expanduser()
    candidate = _home_dir() / "partner_workspace"
    return candidate if candidate.is_dir() else None


def _valid_root(candidate: str | Path) -> Path | None:
    try:
        resolved = Path(candidate).expanduser().resolve()
    except OSError:
        return None
    return resolved if (resolved / "cf" / "verdict.py").is_file() else None


def _read_cf_version(root: Path) -> str:
    try:
        text = (root / "cf" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        if line.startswith("__version__") and "=" in line:
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


# Roots this process injected into sys.path for cf-gate.  They are not
# "installed packages"; when resolving from a different source we must ignore
# them so a previously selected temporary/dev root cannot masquerade as an
# installed package (2026-12-17: fake-root tests + config reload).
_INJECTED_ROOTS: list[str] = []
# Roots that were resolved as a genuine installed package ("installed" source).
# They must stay visible to the installed probe so a second resolution in the
# same process does not lose them (the env/config/fake roots are hidden).
_INSTALLED_ROOTS: list[str] = []


def _probe_importable_cf() -> dict[str, Any] | None:
    """Return the root of an already-importable ``cf`` package (installed)."""

    # Hide roots this adapter injected earlier in the process; a real installed
    # package (site-packages) is unaffected.
    for injected in list(_INJECTED_ROOTS):
        if injected in _INSTALLED_ROOTS:
            continue
        while injected in sys.path:
            sys.path.remove(injected)
        existing = sys.modules.get("cf")
        module_file = getattr(existing, "__file__", None) if existing is not None else None
        if module_file:
            try:
                loaded_root = str(Path(module_file).resolve().parents[1])
            except OSError:
                loaded_root = ""
            if loaded_root == injected:
                for name in [n for n in list(sys.modules) if n == "cf" or n.startswith("cf.")]:
                    sys.modules.pop(name, None)
    try:
        import cf as cf_package  # type: ignore
        import cf.verdict  # noqa: F401
    except Exception:  # noqa: BLE001 - missing/broken package is data
        return None
    file = getattr(cf_package, "__file__", None)
    if not file:
        return None
    root = _valid_root(Path(file).resolve().parents[1])
    if root is None:
        return None
    return {"root": root, "version": str(getattr(cf_package, "__version__", "") or "")}


def find_cf_cli() -> Path | None:
    """Locate the ``cf`` console script (``PARTNER_CFGATE_CLI`` overrides PATH)."""

    raw = os.environ.get(PARTNER_CFGATE_CLI_ENV, "").strip()
    if raw:
        direct = Path(raw).expanduser()
        if direct.is_file():
            return direct.resolve()
        found = shutil.which(raw)
        return Path(found).resolve() if found else None
    found = shutil.which("cf")
    return Path(found).resolve() if found else None


def _probe_cli_package(cli: Path) -> dict[str, Any] | None:
    """Ask the CLI's sibling interpreter for the importable ``cf`` package root."""

    python = cli.parent / ("python.exe" if os.name == "nt" else "python")
    if not python.is_file():
        return None
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    code = (
        "import cf, pathlib; "
        "print(getattr(cf, '__version__', '') or ''); "
        "print(pathlib.Path(cf.__file__).resolve().parents[1])"
    )
    try:
        proc = subprocess.run(
            [str(python), "-c", code], cwd=str(cli.parent), env=env,
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    root = _valid_root(lines[-1])
    if root is None:
        return None
    return {"root": root, "version": lines[-2]}


def _config_root(workspace: str | Path | None) -> tuple[Path | None, str, str | None, bool]:
    """Read a configured root.  Returns ``(root, source, error, strict)``."""

    explicit = os.environ.get(PARTNER_CFGATE_CONFIG_ENV, "").strip()
    paths: list[tuple[Path, bool]] = []
    if explicit:
        paths.append((Path(explicit).expanduser(), True))
    else:
        ws = Path(workspace).expanduser() if workspace else _default_workspace()
        if ws is not None:
            paths.append((ws / CFGATE_CONFIG_RELPATH, False))
    for path, strict in paths:
        label = f"config:{path}"
        if not path.is_file():
            if strict:
                return None, label, f"config file not found: {path}", True
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            if strict:
                return None, label, f"invalid config {path}: {exc}", True
            continue
        raw = ""
        if isinstance(data, Mapping):
            raw = str(data.get("root") or data.get("cf_root") or data.get("path") or "").strip()
        if not raw:
            if strict:
                return None, label, f"config {path} has no root/cf_root/path", True
            continue
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = path.parent / candidate
        root = _valid_root(candidate)
        if root is None:
            if strict:
                return None, label, f"config root {candidate} has no cf/verdict.py", True
            continue
        return root, label, None, strict
    return None, "", None, False


def _source_row(label: str, root: Path, version: str = "", *, ok: bool = True, detail: str = "") -> dict[str, Any]:
    return {"source": label, "root": str(root), "version": version, "ok": bool(ok), "detail": detail}


def resolve_cf_source(workspace: str | Path | None = None) -> dict[str, Any]:
    """Resolve where partner should load ``cf`` from and record why.

    Returns a diagnostics dict with ``available``, ``source``, ``root``,
    ``version``, ``cli``, ``candidates`` and ``reason``.  Never raises for a
    missing/broken package.
    """

    candidates: list[dict[str, Any]] = []
    diagnostics: list[str] = []

    def _available(label: str, root: Path, version: str = "", cli: Path | None = None) -> dict[str, Any]:
        return {
            "available": True,
            "source": label,
            "root": str(root),
            "version": version or _read_cf_version(root),
            "module_file": str(root / "cf" / "verdict.py"),
            "cli": str(cli) if cli else "",
            "candidates": candidates,
            "diagnostics": diagnostics,
            "reason": "",
        }

    def _unavailable(reason: str, cli: Path | None = None) -> dict[str, Any]:
        return {
            "available": False,
            "source": "unavailable",
            "root": "",
            "version": "",
            "module_file": "",
            "cli": str(cli) if cli else "",
            "candidates": candidates,
            "diagnostics": diagnostics,
            "reason": reason,
        }

    # 1) PARTNER_CFGATE_ROOT: explicit partner override, strict.
    raw = os.environ.get(PARTNER_CFGATE_ROOT_ENV, "").strip()
    if raw:
        root = _valid_root(raw)
        if root is not None:
            candidates.append(_source_row(f"env:{PARTNER_CFGATE_ROOT_ENV}", root))
            return _available(f"env:{PARTNER_CFGATE_ROOT_ENV}", root)
        candidates.append(_source_row(f"env:{PARTNER_CFGATE_ROOT_ENV}", Path(raw), ok=False,
                                      detail="no cf/verdict.py"))
        diagnostics.append(f"{PARTNER_CFGATE_ROOT_ENV}={raw} has no cf/verdict.py")
        return _unavailable("; ".join(diagnostics) + " (strict explicit override; no fallback)")

    # 2) CFGATE_ROOT: legacy explicit override; invalid value falls through with a diagnostic.
    raw = os.environ.get(CFGATE_ROOT_ENV, "").strip()
    if raw:
        root = _valid_root(raw)
        if root is not None:
            candidates.append(_source_row(f"env:{CFGATE_ROOT_ENV}", root))
            return _available(f"env:{CFGATE_ROOT_ENV}", root)
        candidates.append(_source_row(f"env:{CFGATE_ROOT_ENV}", Path(raw), ok=False,
                                      detail="no cf/verdict.py"))
        diagnostics.append(f"{CFGATE_ROOT_ENV}={raw} has no cf/verdict.py (ignored)")

    # 3) Config file (explicit env config is strict; workspace config is optional).
    configured, label, error, strict = _config_root(workspace)
    if configured is not None:
        candidates.append(_source_row(label, configured))
        return _available(label, configured)
    if error:
        diagnostics.append(error)
        if strict:
            return _unavailable("; ".join(diagnostics) + " (strict explicit config; no fallback)")

    # 4) Installed package importable by this interpreter.
    installed = _probe_importable_cf()
    if installed is not None:
        root = installed["root"]
        candidates.append(_source_row("installed", root, installed.get("version", "")))
        return _available("installed", root, installed.get("version", ""))

    # 5) Installed `cf` CLI on PATH (or PARTNER_CFGATE_CLI) with a sibling interpreter.
    cli = find_cf_cli()
    if cli is not None:
        probed = _probe_cli_package(cli)
        if probed is not None:
            root = probed["root"]
            candidates.append(_source_row("installed-cli", root, probed.get("version", "")))
            return _available("installed-cli", root, probed.get("version", ""), cli=cli)
        candidates.append(_source_row("installed-cli", cli.parent, ok=False,
                                      detail="cf CLI found but sibling python cannot import cf"))
        diagnostics.append(f"cf CLI at {cli} could not resolve an importable cf package")

    # 6) Legacy development fallbacks (last resort; never preferred over installed/configured).
    repo = _repo_root()
    for label, candidate in (
        ("legacy-home", _home_dir() / "cf-gate"),
        ("repo:cf-gate", repo / "cf-gate"),
        ("repo:release/cf-gate", repo / "release" / "cf-gate"),
    ):
        root = _valid_root(candidate)
        if root is not None:
            candidates.append(_source_row(label, root))
            return _available(label, root)
        candidates.append(_source_row(label, candidate, ok=False, detail="not present"))
        diagnostics.append(f"{label} {candidate} not found")

    reason = (
        "no importable cf-gate package or configured root (install cf-gate into this interpreter, "
        "set PARTNER_CFGATE_ROOT/CFGATE_ROOT, or configure " + CFGATE_CONFIG_RELPATH + "); tried: "
        + "; ".join(diagnostics)
    )
    return _unavailable(reason, cli=cli)


def find_cf_root(workspace: str | Path | None = None) -> Path | None:
    """Return the resolved cf-gate root (path only; see :func:`resolve_cf_source`)."""

    source = resolve_cf_source(workspace)
    return Path(source["root"]) if source.get("available") and source.get("root") else None


def cf_source(workspace: str | Path | None = None) -> dict[str, Any]:
    """Public diagnostics: where cf-gate would be loaded from and why."""

    return resolve_cf_source(workspace)


def _ensure_cf_package(root: Path, *, installed: bool = False) -> Any:
    """Import ``cf`` from ``root`` even if a test/previous root left a stale module.

    In-process roots can change (tests, config reload).  A stale ``cf`` package
    from another root would otherwise shadow the resolved root and make
    ``cf.contract``/``cf.verdict`` appear missing; evict it before importing.
    """
    text = str(root)
    if text not in sys.path:
        sys.path.insert(0, text)
    if text not in _INJECTED_ROOTS:
        _INJECTED_ROOTS.append(text)
    if installed and text not in _INSTALLED_ROOTS:
        _INSTALLED_ROOTS.append(text)
    existing = sys.modules.get("cf")
    module_file = getattr(existing, "__file__", None) if existing is not None else None
    loaded_root = Path(module_file).resolve().parents[1] if module_file else None
    if existing is not None and loaded_root != root.resolve():
        for name in [n for n in list(sys.modules) if n == "cf" or n.startswith("cf.")]:
            sys.modules.pop(name, None)
    # Ensure the resolved root is the first path entry so a stale path entry
    # from an earlier source cannot win the import.
    try:
        if sys.path and sys.path[0] != text:
            if text in sys.path:
                sys.path.remove(text)
            sys.path.insert(0, text)
    except ValueError:
        pass
    return importlib.import_module("cf")


def _load_verdict_module(workspace: str | Path | None = None, source: Mapping[str, Any] | None = None):
    resolved = dict(source) if isinstance(source, Mapping) else resolve_cf_source(workspace)
    if not resolved.get("available") or not resolved.get("root"):
        return None
    root = Path(str(resolved["root"]))
    try:
        _ensure_cf_package(root, installed=str(resolved.get("source") or "").startswith("installed"))
        return importlib.import_module("cf.verdict")
    except Exception:  # noqa: BLE001 - missing/broken external package is data
        return None


def cf_available(workspace: str | Path | None = None) -> bool:
    return _load_verdict_module(workspace) is not None


def evaluate_verdict(contract: Mapping[str, Any], arm_results: Mapping[str, Any]) -> dict[str, Any]:
    source = resolve_cf_source()
    module = _load_verdict_module(source=source)
    if module is None:
        reason = UNAVAILABLE_PREFIX
        if not source.get("available") and source.get("reason"):
            reason = f"{UNAVAILABLE_PREFIX}: {source['reason']}"
        return {"verdict": "inconclusive", "reason": reason, "effect": {},
                "dirty_arm": False, "dirty_arms": {}, "checks": {}}
    try:
        return dict(module.evaluate(contract, arm_results))
    except Exception as exc:  # noqa: BLE001 - gate failure must fail closed
        return {"verdict": "inconclusive", "reason": f"cf-gate evaluation error: {type(exc).__name__}: {exc}",
                "effect": {}, "dirty_arm": False, "dirty_arms": {}, "checks": {}}


def dirty_arm_details(contract: Mapping[str, Any], arm_results: Mapping[str, Any]) -> dict[str, Any]:
    module = _load_verdict_module()
    if module is None:
        return {}
    try:
        return dict(module.dirty_arm_details(contract, arm_results))
    except Exception:  # noqa: BLE001
        return {}


def validate_contract(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Validate via the independent cf-gate schema; fail closed when unavailable."""
    source = resolve_cf_source()
    if not source.get("available"):
        raise RuntimeError(f"{UNAVAILABLE_PREFIX}: {source.get('reason') or 'cf-gate package unavailable'}")
    module = _load_verdict_module(source=source)
    if module is None:
        raise RuntimeError(f"{UNAVAILABLE_PREFIX}: cf.verdict could not be imported")
    root = Path(str(source["root"]))
    try:
        _ensure_cf_package(root, installed=str(source.get("source") or "").startswith("installed"))
        contract_module = importlib.import_module("cf.contract")
        require_valid = getattr(contract_module, "require_valid")
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"{UNAVAILABLE_PREFIX}: cf.contract import failed: {type(exc).__name__}: {exc}") from exc
    return require_valid(contract)


def contract_sha256(contract: Mapping[str, Any]) -> str:
    body = json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _safe_id(value: Any) -> str:
    raw = "".join(ch if (ch.isalnum() or ch in "_.:-") else "-" for ch in str(value or "claim"))
    return raw.strip("-")[:80] or "claim"


def _issue_id(design: Mapping[str, Any]) -> str:
    issue = design.get("issue") if isinstance(design.get("issue"), Mapping) else {}
    return str(issue.get("id") or design.get("issue_id") or "claim")


def build_intervention_contract(design: Mapping[str, Any], expectations: list[Any] | None = None,
                                *, tests: Mapping[str, Any] | None = None,
                                replay: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the frozen pre-registered contract from a design and test plan."""

    design = design if isinstance(design, Mapping) else {}
    expectations = list(expectations or [])
    tests = tests if isinstance(tests, Mapping) else {}
    target_files = [str(item) for item in (design.get("target_files") or []) if str(item)]
    rival = design.get("rival") if isinstance(design.get("rival"), Mapping) else {}
    rival_scope = [str(item) for item in (
        rival.get("scope") or rival.get("target_files") or design.get("rival_scope") or []) if str(item)]
    change_scope = sorted(dict.fromkeys(target_files + rival_scope)) or target_files or ["partner/"]
    replay_cfg = dict(replay or (design.get("replay") if isinstance(design.get("replay"), Mapping) else {}))
    n = replay_cfg.get("n")
    if not isinstance(n, int) or n < 1:
        n = max(1, len(expectations))
    seed = replay_cfg.get("seed")
    if not isinstance(seed, int) or seed < 0:
        seed = 20261215
    epsilon = float(replay_cfg.get("epsilon", 0.05))
    min_effect = float(replay_cfg.get("min_effect", 0.05))
    claim_id = _safe_id(design.get("claim_id") or f"{_issue_id(design)}-claim")
    hypothesis = str(design.get("causal_hypothesis") or design.get("change_design") or "claim")[:2000]
    rival_hypothesis = str(rival.get("hypothesis") or "")[:2000]
    expected_direction = str(rival.get("expected_direction") or "lower").lower()
    if expected_direction not in {"lower", "higher"}:
        expected_direction = "lower"
    evidence_traces = [str(item) for item in (design.get("evidence_traces") or []) if str(item)]
    if not evidence_traces:
        # Trace refs point to the frozen tests / issue evidence when design has no explicit ids.
        evidence_traces = [str(item) for item in (tests.get("reproducer_names") or []) if str(item)] or [
            f"trace://{_issue_id(design)}/1"]
    contract = {
        "schema_version": 1,
        "claim_id": claim_id,
        "failure_class": str(design.get("failure_class") or _issue_id(design))[:160],
        "evidence_traces": evidence_traces[:80],
        "claim": {
            "name": str(design.get("claim_name") or "claim")[:160],
            "arm": "A",
            "hypothesis": hypothesis,
            "expected_direction": "lower",
        },
        "rival": {
            "name": str(rival.get("name") or "rival")[:160],
            "arm": "B",
            "hypothesis": rival_hypothesis,
            "expected_direction": expected_direction,
            "scope": rival_scope,
        },
        "metric": {"name": "failure_rate", "direction": "lower_is_better", "unit": "ratio"},
        "arms": {
            "A": {"role": "claim", "change": str(design.get("change_design") or hypothesis)[:1000],
                  "diff": "", "scope": target_files},
            "B": {"role": "rival", "change": rival_hypothesis or "rival hypothesis",
                  "diff": str(rival.get("diff") or ""), "scope": rival_scope},
            "C": {"role": "control", "change": "unchanged baseline", "diff": "", "scope": []},
        },
        "replay": {"seed": seed, "n": int(n), "epsilon": epsilon, "min_effect": min_effect,
                   "task_digest": str(replay_cfg.get("task_digest") or "")},
        "change_scope": change_scope,
        "cost": {"budget_seconds": float(replay_cfg.get("budget_seconds", 600.0)),
                 "max_model_calls": int(replay_cfg.get("max_model_calls", 12))},
        "notes": "Frozen before three-arm execution by partner autonomous_evolution.freeze; "
                 "verdict is computed by cf.verdict.evaluate and never stored here.",
    }
    return contract


def arm_result_from_receipt(receipt: Mapping[str, Any], arm: str, metric_name: str,
                            changed_files: list[str] | None = None) -> dict[str, Any]:
    """Map a partner isolated receipt to a cf-gate arm result."""

    receipt = receipt if isinstance(receipt, Mapping) else {}
    cases = receipt.get("cases") if isinstance(receipt.get("cases"), list) else []
    total = len(cases)
    passed = sum(1 for c in cases
                 if isinstance(c, Mapping) and not c.get("failed") and not c.get("error") and not c.get("skipped"))
    failed = total - passed
    metric_value = (failed / total) if total else None
    started = receipt.get("started_at")
    finished = receipt.get("finished_at")
    duration = None
    if isinstance(started, (int, float)) and isinstance(finished, (int, float)):
        duration = round(float(finished) - float(started), 3)
    pytest_code = receipt.get("exit_code")
    # pytest returns 1 when selected tests fail: that is measurement data, not
    # a runner failure.  Exit codes >=2 (usage/collection/interrupt) stay invalid.
    runner_valid = bool(receipt.get("executed")) and total > 0 and pytest_code in (0, 1)
    return {
        "arm": arm,
        "executed": bool(receipt.get("executed")),
        "exit_code": 0 if runner_valid else pytest_code,
        "pytest_exit_code": pytest_code,
        "tests_total": total,
        "tests_selected": total,
        "tests_passed": passed,
        "samples": total,
        "metrics": {metric_name: metric_value} if metric_value is not None else {},
        "changed_files": sorted(str(p) for p in (changed_files or []) if str(p)),
        "dirty_arm": bool(receipt.get("dirty_arm")),
        "duration_seconds": duration,
        "model_calls": int(receipt.get("model_calls") or 0),
        "artifacts": list(receipt.get("artifacts") or []),
        "evidence_refs": [str(receipt.get("receipt_path") or "")] if receipt.get("receipt_path") else [],
        "timed_out": bool(receipt.get("timed_out")),
        "case_names": [str(c.get("name") or "") for c in cases if isinstance(c, Mapping)],
    }


def counterfactual_label(contract: Mapping[str, Any], arm_results: Mapping[str, Any],
                         verdict: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the lean JSONL-exportable label for one claim."""

    result = dict(verdict or evaluate_verdict(contract, arm_results))
    metric = contract.get("metric") if isinstance(contract.get("metric"), Mapping) else {}
    arms = {}
    for arm in ("A", "B", "C"):
        row = arm_results.get(arm) if isinstance(arm_results, Mapping) else {}
        if isinstance(row, Mapping):
            arms[arm] = {
                "metric": (row.get("metrics") or {}).get(str(metric.get("name") or "")),
                "tests_total": row.get("tests_total"),
                "tests_passed": row.get("tests_passed"),
                "duration_seconds": row.get("duration_seconds"),
                "model_calls": row.get("model_calls"),
                "changed_files": row.get("changed_files") or [],
            }
    return {
        "claim_id": str(contract.get("claim_id") or ""),
        "failure_class": str(contract.get("failure_class") or ""),
        "evidence_traces": list(contract.get("evidence_traces") or []),
        "claim": contract.get("claim") or {},
        "rival": contract.get("rival") or {},
        "metric": contract.get("metric") or {},
        "arms": arms,
        "verdict": str(result.get("verdict") or "inconclusive"),
        "reason": str(result.get("reason") or ""),
        "effect": result.get("effect") or {},
        "dirty_arm": bool(result.get("dirty_arm")),
        "dirty_arms": result.get("dirty_arms") or {},
        "contract_sha256": contract_sha256(contract),
        "cost": {"duration_seconds": sum(float(a.get("duration_seconds") or 0) for a in arms.values()),
                 "model_calls": sum(int(a.get("model_calls") or 0) for a in arms.values()),
                 "budget_seconds": (contract.get("cost") or {}).get("budget_seconds")},
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def record_counterfactual(workspace: str | Path, contract: Mapping[str, Any],
                          arm_results: Mapping[str, Any], *,
                          verdict: Mapping[str, Any] | None = None,
                          evidence_refs: list[str] | None = None) -> dict[str, Any]:
    """Append the label to the existing evolution ledger and negative knowledge."""

    label = counterfactual_label(contract, arm_results, verdict)
    label["evidence_refs"] = [str(item) for item in (evidence_refs or []) if str(item)]
    from partner.evolution.ledger import append_event

    record = append_event(
        workspace, event_type="evolution.counterfactual", subject_id=label["claim_id"],
        project_id="agent_self_evolution", actor="cf-gate",
        payload=label,
        evidence_refs=tuple(label.get("evidence_refs") or ()),
    )
    label["ledger_event_hash"] = record.get("event_hash", "")
    if label["verdict"] in {"refuted", "confounded", "inconclusive"}:
        row = {**label, "kind": "counterfactual", "negative": label["verdict"] != "confounded"}
        path = Path(workspace).expanduser() / "state/evolution/negative_knowledge.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return label


def export_labels_jsonl(workspace: str | Path, out: str | Path) -> int:
    """Export prior counterfactual labels from the ledger into a JSONL file."""

    from partner.evolution.ledger import read_events

    rows = [row for row in read_events(workspace, event_type_prefix="evolution.counterfactual")]
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for event in rows:
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            handle.write(json.dumps({
                "claim_id": payload.get("claim_id"),
                "verdict": payload.get("verdict"),
                "effect": payload.get("effect"),
                "arms": payload.get("arms"),
                "cost": payload.get("cost"),
                "failure_class": payload.get("failure_class"),
                "contract_sha256": payload.get("contract_sha256"),
            }, ensure_ascii=False) + "\n")
    return len(rows)


__all__ = [
    "CFGATE_ROOT_ENV", "PARTNER_CFGATE_ROOT_ENV", "PARTNER_CFGATE_CONFIG_ENV",
    "PARTNER_CFGATE_CLI_ENV", "UNAVAILABLE_PREFIX", "find_cf_root", "resolve_cf_source",
    "cf_source", "find_cf_cli", "cf_available", "evaluate_verdict",
    "dirty_arm_details", "contract_sha256", "build_intervention_contract",
    "arm_result_from_receipt", "counterfactual_label", "record_counterfactual", "validate_contract",
    "export_labels_jsonl",
]
