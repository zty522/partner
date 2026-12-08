#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Architecture guard for partner (Phase 0).

Checks, in order:
  1. every top-level package under `partner/` is registered in `scripts/architecture_map.json`
     (either assigned to a layer or explicitly marked legacy);
  2. no *upward* package import (higher layer importing a lower layer is allowed;
     lower importing higher is a violation);
  3. legacy packages are only touched by an allowed, non-increasing number of importers;
  4. kernel share of the codebase stays under the configured budget;
  5. every `partner/components/<name>/` has a valid manifest + README.

The known-violation baseline lives in `scripts/architecture_baseline.json`
(regenerate with `--update-baseline` after intentionally reducing violations).
Exit code 0 = OK, 1 = new/regressed violations, 2 = setup error.

Usage:
    python scripts/check_architecture.py [--json] [--update-baseline]
"""
from __future__ import annotations

import ast
import json
import os
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(ROOT, "partner")
MAP_PATH = os.path.join(ROOT, "scripts", "architecture_map.json")
BASELINE_PATH = os.path.join(ROOT, "scripts", "architecture_baseline.json")

LAYERS = {"kernel": 0, "capability": 1, "domain": 2, "product": 3, "flows": 4, "web": 5}
LEGACY = "legacy"


def module_name(path: str) -> str:
    rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
    if rel.endswith("/__init__.py"):
        rel = rel[: -len("/__init__.py")]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    return rel.replace("/", ".")


def iter_modules():
    for dirpath, dirnames, filenames in os.walk(PKG_DIR):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "node_modules")]
        for fn in filenames:
            if fn.endswith(".py"):
                yield os.path.join(dirpath, fn), fn == "__init__.py"


def imports_of(path: str, mod: str, is_pkg: bool) -> set[str]:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        tree = ast.parse(f.read())
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] == "partner":
                    out.add(a.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = mod.split(".") if is_pkg else mod.split(".")[:-1]
                keep = base[: max(0, len(base) - (node.level - 1))]
                tail = (node.module or "").split(".") if node.module else []
                target = ".".join(keep + tail)
            elif node.module and node.module.split(".")[0] == "partner":
                target = node.module
            else:
                continue
            if target.startswith("partner"):
                out.add(target)
    return sorted(out)


def import_details(path: str, mod: str, is_pkg: bool) -> list[tuple[str, int, bool]]:
    """Return ``(target, lineno, is_module_level)`` for every partner import.

    Module-level imports are evaluated when the module is first imported and
    therefore shape the real import DAG; imports inside functions are deferred
    (lazy) and are tracked separately so the two can be ratcheted apart.
    """
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        tree = ast.parse(f.read())
    module_level_nodes = {id(node) for node in tree.body}
    details: list[tuple[str, int, bool]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] == "partner":
                    details.append((a.name, node.lineno, id(node) in module_level_nodes))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = mod.split(".") if is_pkg else mod.split(".")[:-1]
                keep = base[: max(0, len(base) - (node.level - 1))]
                tail = (node.module or "").split(".") if node.module else []
                target = ".".join(keep + tail)
            elif node.module and node.module.split(".")[0] == "partner":
                target = node.module
            else:
                continue
            if target.startswith("partner"):
                details.append((target, node.lineno, id(node) in module_level_nodes))
    return details


def find_package_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Enumerate simple package cycles (each cycle once, rotated to its min node)."""
    cycles: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    def walk(start: str, node: str, path: list[str]) -> None:
        for nxt in sorted(graph.get(node, ())):
            if nxt == start and len(path) >= 2:
                key = tuple(sorted(path))
                if key not in seen:
                    seen.add(key)
                    cycles.append(path + [start])
            elif nxt not in path and len(path) < 8:
                walk(start, nxt, path + [nxt])

    for node in sorted(graph):
        walk(node, node, [node])
    return cycles


def package_of(mod: str) -> str:
    parts = mod.split(".")
    return parts[1] if len(parts) >= 2 else "(root)"


def load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    update = "--update-baseline" in argv

    cfg = load_json(MAP_PATH, None)
    if not cfg:
        print("ERROR: missing %s" % MAP_PATH)
        return 2
    layers_cfg = cfg.get("layers", LAYERS)
    package_layer: dict[str, str | None] = {}
    for layer, pkgs in cfg.get("packages", {}).items():
        for p in pkgs:
            package_layer[p] = layer if layer != LEGACY else None
    legacy = set(cfg.get("packages", {}).get(LEGACY, []))

    modules: dict[str, dict] = {}
    parse_errors = []
    for path, is_pkg in iter_modules():
        mod = module_name(path)
        try:
            deps = imports_of(path, mod, is_pkg)
            details = import_details(path, mod, is_pkg)
        except Exception as exc:  # noqa: BLE001
            parse_errors.append((mod, str(exc)))
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().count("\n") + 1
        modules[mod] = {"pkg": package_of(mod), "deps": deps, "lines": lines,
                        "import_details": details}

    unmapped = sorted({m["pkg"] for m in modules.values() if m["pkg"] not in package_layer and m["pkg"] not in legacy})
    edges: Counter = Counter()
    for mod, info in modules.items():
        for dep in info["deps"]:
            dpkg = package_of(dep)
            if dpkg == info["pkg"]:
                continue
            edges[(info["pkg"], dpkg)] += 1

    # Import-time package graph: module-level imports only.
    module_level_edges: Counter = Counter()
    for mod, info in modules.items():
        for target, _lineno, is_module_level in info["import_details"]:
            if not is_module_level:
                continue
            dpkg = package_of(target)
            if dpkg == info["pkg"]:
                continue
            module_level_edges[(info["pkg"], dpkg)] += 1
    import_graph: dict[str, set[str]] = defaultdict(set)
    for (src, dst) in module_level_edges:
        import_graph[src].add(dst)
    import_time_cycles = find_package_cycles(import_graph)

    # Full package graph (module-level + deferred imports): the Phase-3 cycle
    # budget. Deferred cycles cannot deadlock an import, but they still blur
    # package ownership and block later package extraction.
    full_graph: dict[str, set[str]] = defaultdict(set)
    for (src, dst) in edges:
        full_graph[src].add(dst)
    package_cycles = find_package_cycles(full_graph)

    violations: Counter = Counter()
    legacy_edges: Counter = Counter()
    for (src, dst), n in edges.items():
        s_layer = package_layer.get(src)
        d_layer = package_layer.get(dst)
        legacy_touch = (src in legacy) or (dst in legacy) or s_layer is None or d_layer is None
        if legacy_touch:
            if dst in legacy or src in legacy:
                legacy_edges[(src, dst)] += n
            continue
        if layers_cfg[s_layer] < layers_cfg[d_layer]:
            violations[(src, dst)] += n

    kernel_upward = sum(n for (src, _dst), n in violations.items() if package_layer.get(src) == "kernel")
    kernel_upward_module_level = 0
    kernel_upward_deferred = 0
    for mod, info in modules.items():
        if package_layer.get(info["pkg"]) != "kernel":
            continue
        for target, _lineno, is_module_level in info["import_details"]:
            dpkg = package_of(target)
            if dpkg == info["pkg"]:
                continue
            d_layer = package_layer.get(dpkg)
            if d_layer is None:
                continue
            if layers_cfg["kernel"] < layers_cfg[d_layer]:
                if is_module_level:
                    kernel_upward_module_level += 1
                else:
                    kernel_upward_deferred += 1
    kernel_lines = sum(m["lines"] for m in modules.values() if package_layer.get(m["pkg"]) == "kernel")
    total_lines = sum(m["lines"] for m in modules.values())
    kernel_share = kernel_lines / total_lines if total_lines else 0.0
    budget = cfg.get("kernel_share_budget", 0.20)

    # component manifests
    comp_root = os.path.join(PKG_DIR, "components")
    comp_issues = []
    if os.path.isdir(comp_root):
        for name in sorted(os.listdir(comp_root)):
            d = os.path.join(comp_root, name)
            if not os.path.isdir(d) or name.startswith("__"):
                continue
            mpath = os.path.join(d, "manifest.json")
            if not os.path.isfile(mpath):
                comp_issues.append(f"{name}: missing manifest.json")
                continue
            try:
                manifest = load_json(mpath, {})
            except json.JSONDecodeError as exc:
                comp_issues.append(f"{name}: invalid manifest.json ({exc})")
                continue
            for key in ("name", "version", "kind", "summary", "api_version", "entrypoint"):
                if key not in manifest:
                    comp_issues.append(f"{name}: manifest missing '{key}'")
            if not os.path.isfile(os.path.join(d, "README.md")):
                comp_issues.append(f"{name}: missing README.md")

    baseline = load_json(BASELINE_PATH, {})
    result = {
        "modules": len(modules),
        "lines": total_lines,
        "kernel_lines": kernel_lines,
        "kernel_share": round(kernel_share, 4),
        "kernel_budget": budget,
        "parse_errors": [{"module": m, "error": e} for m, e in parse_errors],
        "unmapped_packages": unmapped,
        "violations_total": sum(violations.values()),
        "kernel_upward": kernel_upward,
        "kernel_upward_module_level": kernel_upward_module_level,
        "kernel_upward_deferred": kernel_upward_deferred,
        "kernel_upward_budget": cfg.get("kernel_upward_budget"),
        "kernel_upward_module_level_budget": cfg.get("kernel_upward_module_level_budget", 0),
        "kernel_upward_deferred_budget": cfg.get("kernel_upward_deferred_budget"),
        "violations": [{"from": s, "to": d, "n": n} for (s, d), n in violations.most_common()],
        "import_time_edges": [{"from": s, "to": d, "n": n} for (s, d), n in module_level_edges.most_common()],
        "import_time_cycles": len(import_time_cycles),
        "import_time_cycle_list": [" -> ".join(c) for c in import_time_cycles],
        "import_time_cycles_budget": cfg.get("import_time_cycles_budget"),
        "package_cycles": len(package_cycles),
        "package_cycle_list": [" -> ".join(c) for c in package_cycles],
        "package_cycles_budget": cfg.get("package_cycles_budget"),
        "legacy_edges_total": sum(legacy_edges.values()),
        "legacy_edges": [{"from": s, "to": d, "n": n} for (s, d), n in legacy_edges.most_common(30)],
        "component_issues": comp_issues,
        "baseline": baseline,
    }

    errors = []
    if unmapped:
        errors.append("unmapped packages: %s" % ", ".join(unmapped))
    if parse_errors:
        errors.append("parse errors: %s" % ", ".join(m for m, _ in parse_errors))
    if comp_issues:
        errors.append("component issues: %s" % "; ".join(comp_issues))

    if update or not baseline:
        new_baseline = {
            "violations_total": result["violations_total"],
            "kernel_upward": kernel_upward,
            "kernel_upward_module_level": kernel_upward_module_level,
            "kernel_upward_deferred": kernel_upward_deferred,
            "violations": {f"{v['from']}->{v['to']}": v["n"] for v in result["violations"]},
            "legacy_edges_total": result["legacy_edges_total"],
            "kernel_share": result["kernel_share"],
            "import_time_cycles": result["import_time_cycles"],
            "package_cycles": result["package_cycles"],
        }
        if update:
            with open(BASELINE_PATH, "w", encoding="utf-8") as f:
                json.dump(new_baseline, f, ensure_ascii=False, indent=2, sort_keys=True)
            print("baseline updated: violations=%s kernel_upward=%s (module-level=%s deferred=%s) legacy=%s kernel_share=%s"
                  % (new_baseline["violations_total"], kernel_upward, kernel_upward_module_level,
                     kernel_upward_deferred, new_baseline["legacy_edges_total"], new_baseline["kernel_share"]))
    else:
        base_by_edge = baseline.get("violations", {})
        regressions = []
        for v in result["violations"]:
            key = f"{v['from']}->{v['to']}"
            if v["n"] > base_by_edge.get(key, 0):
                regressions.append(f"{key}: {base_by_edge.get(key, 0)} -> {v['n']}")
        if result["violations_total"] > baseline.get("violations_total", 0):
            errors.append("upward-import violations increased: %s -> %s"
                          % (baseline.get("violations_total", 0), result["violations_total"]))
        kernel_budget = cfg.get("kernel_upward_budget")
        if kernel_budget is not None and kernel_upward > int(kernel_budget):
            errors.append("kernel upward imports %s over budget %s (Phase 1 must ratchet down)"
                          % (kernel_upward, kernel_budget))
        module_budget = cfg.get("kernel_upward_module_level_budget", 0)
        if kernel_upward_module_level > int(module_budget):
            errors.append("kernel module-level upward imports %s over budget %s (must be zero: the "
                          "imported DAG itself is wrong, use lazy imports or dependency inversion)"
                          % (kernel_upward_module_level, module_budget))
        deferred_budget = cfg.get("kernel_upward_deferred_budget")
        if deferred_budget is not None and kernel_upward_deferred > int(deferred_budget):
            errors.append("kernel deferred (lazy) upward imports %s over budget %s (Phase 1 ratchet)"
                          % (kernel_upward_deferred, deferred_budget))
        if "kernel_upward" in baseline and kernel_upward > baseline.get("kernel_upward", 0):
            errors.append("kernel upward imports increased: %s -> %s"
                          % (baseline.get("kernel_upward", 0), kernel_upward))
        if regressions:
            errors.append("new/regressed upward edges: %s" % "; ".join(regressions[:10]))
        if result["legacy_edges_total"] > baseline.get("legacy_edges_total", 0):
            errors.append("legacy importers increased: %s -> %s"
                          % (baseline.get("legacy_edges_total", 0), result["legacy_edges_total"]))
        import_time_budget = cfg.get("import_time_cycles_budget")
        if import_time_budget is not None and result["import_time_cycles"] > int(import_time_budget):
            errors.append("import-time package cycles %s over budget %s (Phase 3 must break them)"
                          % (result["import_time_cycles"], import_time_budget))
        if "import_time_cycles" in baseline and result["import_time_cycles"] > baseline["import_time_cycles"]:
            errors.append("import-time package cycles increased: %s -> %s"
                          % (baseline["import_time_cycles"], result["import_time_cycles"]))
        package_cycles_budget = cfg.get("package_cycles_budget")
        if package_cycles_budget is not None and result["package_cycles"] > int(package_cycles_budget):
            errors.append("package cycles %s over budget %s (Phase 3 must break them)"
                          % (result["package_cycles"], package_cycles_budget))
        if "package_cycles" in baseline and result["package_cycles"] > baseline["package_cycles"]:
            errors.append("package cycles increased: %s -> %s"
                          % (baseline["package_cycles"], result["package_cycles"]))
        if kernel_share > budget:
            errors.append("kernel share %.1f%% over budget %.1f%%" % (kernel_share * 100, budget * 100))

    result["ok"] = not errors
    result["errors"] = errors

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("== architecture check ==")
        print(f"modules={result['modules']} lines={result['lines']}")
        print(f"kernel: {kernel_lines} lines ({kernel_share*100:.1f}%, budget {budget*100:.0f}%)")
        print(f"upward violations: {result['violations_total']} (baseline {baseline.get('violations_total', 'n/a')})")
        print(f"kernel upward: {result['kernel_upward']} (budget {result['kernel_upward_budget']}); "
              f"module-level {result['kernel_upward_module_level']} "
              f"(budget {result['kernel_upward_module_level_budget']}), "
              f"deferred {result['kernel_upward_deferred']} "
              f"(budget {result['kernel_upward_deferred_budget']})")
        for v in result["violations"][:20]:
            print(f"  - {v['from']} -> {v['to']} ({v['n']})")
        print(f"legacy edges: {result['legacy_edges_total']} (baseline {baseline.get('legacy_edges_total', 'n/a')})")
        print(f"import-time package cycles: {result['import_time_cycles']}"
              f" (budget {result['import_time_cycles_budget']})")
        print(f"package cycles (all imports): {result['package_cycles']}"
              f" (budget {result['package_cycles_budget']})")
        for cyc in result["import_time_cycle_list"][:10]:
            print(f"  - {cyc}")
        for cyc in result["package_cycle_list"][:10]:
            print(f"  - cycle {cyc}")
        if comp_issues:
            print("component issues:")
            for i in comp_issues:
                print("  -", i)
        if errors:
            print("\nFAILED:")
            for e in errors:
                print("  -", e)
        else:
            print("\nOK: architecture within baseline")

    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
