#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase-0 architecture inventory for partner.

Outputs:
  /tmp/arch.json   machine-readable summary
  /tmp/arch_report.md  human-readable report
"""
import ast
import json
import os
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "partner")
OUT_JSON = "/tmp/arch.json"
OUT_MD = "/tmp/arch_report.md"


def module_name_from_path(path):
    rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
    if rel.endswith("/__init__.py"):
        rel = rel[: -len("/__init__.py")]
    elif rel.endswith(".py"):
        rel = rel[:-3]
    return rel.replace("/", ".")


def package_of(mod):
    parts = mod.split(".")
    if len(parts) >= 2:
        return parts[1]
    return "(root)"


def subpackage_of(mod):
    parts = mod.split(".")
    if len(parts) >= 3:
        return parts[1] + "/" + parts[2]
    if len(parts) >= 2:
        return parts[1]
    return "(root)"


def resolve_relative(mod, level, node_module, is_pkg=False):
    # Same rule as scripts/check_architecture.py: for a package
    # __init__.py, level=1 means the package itself; for a regular
    # module it means the containing package.
    base = mod.split(".") if is_pkg else mod.split(".")[:-1]
    keep = base[: max(0, len(base) - (level - 1))]
    if node_module:
        keep += node_module.split(".")
    return ".".join(keep)


def main():
    files = []
    for dirpath, dirnames, filenames in os.walk(PKG):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "node_modules")]
        for fn in filenames:
            if fn.endswith(".py"):
                files.append(os.path.join(dirpath, fn))

    modules = {}
    parse_errors = []
    for path in sorted(files):
        mod = module_name_from_path(path)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                src = f.read()
            tree = ast.parse(src)
        except Exception as exc:  # noqa: BLE001
            parse_errors.append({"path": os.path.relpath(path, ROOT), "error": str(exc)})
            continue
        is_pkg = os.path.basename(path) == "__init__.py"
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.split(".")[0] == "partner":
                        imports.add(a.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    target = resolve_relative(mod, node.level, node.module or "", is_pkg)
                elif node.module and node.module.split(".")[0] == "partner":
                    target = node.module
                else:
                    continue
                if target.startswith("partner"):
                    imports.add(target)
                    for a in node.names:
                        if a.name != "*":
                            imports.add(target + "." + a.name)
        lines = src.count("\n") + 1
        modules[mod] = {
            "path": os.path.relpath(path, ROOT).replace(os.sep, "/"),
            "lines": lines,
            "imports": sorted(imports),
            "pkg": package_of(mod),
            "subpkg": subpackage_of(mod),
        }

    # module-level reverse edges
    imported_by = defaultdict(set)
    for mod, info in modules.items():
        for imp in info["imports"]:
            # attribute an import edge to the most specific known module
            target = imp
            while target and target not in modules:
                target = target.rpartition(".")[0]
            if target and target != mod:
                imported_by[imp].add(mod)

    # package-level graph (top-level partner.<pkg>)
    pkg_stats = defaultdict(lambda: {"files": 0, "lines": 0})
    edges = Counter()
    for mod, info in modules.items():
        pkg_stats[info["pkg"]]["files"] += 1
        pkg_stats[info["pkg"]]["lines"] += info["lines"]
        for imp in info["imports"]:
            tpkg = package_of(imp)
            if tpkg != info["pkg"]:
                edges[(info["pkg"], tpkg)] += 1

    # fan-in / fan-out per package
    fan_out = Counter()
    fan_in = Counter()
    for (src, dst), n in edges.items():
        fan_out[src] += n
        fan_in[dst] += n

    # cycles among top-level packages (simple DFS over aggregated graph, ignoring self)
    graph = defaultdict(set)
    for (src, dst) in edges:
        graph[src].add(dst)

    def find_cycle(start):
        seen = {start: []}
        stack = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in sorted(graph.get(node, ())):
                if nxt == start:
                    return path + [start]
                if nxt in path:
                    continue
                stack.append((nxt, path + [nxt]))
        return None

    cycles = []
    for start in sorted(pkg_stats):
        cyc = find_cycle(start)
        if cyc:
            cycles.append(" -> ".join(cyc))

    # subpackage stats for big packages
    sub_stats = defaultdict(lambda: {"files": 0, "lines": 0, "imports_out": Counter()})
    for mod, info in modules.items():
        s = sub_stats[info["subpkg"]]
        s["files"] += 1
        s["lines"] += info["lines"]
        for imp in info["imports"]:
            other = subpackage_of(imp)
            if other != info["subpkg"]:
                s["imports_out"][other] += 1

    # files with no imports at all (pure constants etc)
    isolated = sorted(m for m, i in modules.items() if not i["imports"])
    # files nobody imports (excluding package __init__ and entry points)
    unimported = sorted(
        m for m in modules
        if m not in imported_by and not m.endswith("__init__") and m.count(".") >= 2
    )

    summary = {
        "total_modules": len(modules),
        "total_lines": sum(i["lines"] for i in modules.values()),
        "parse_errors": parse_errors,
        "packages": {
            p: {
                "files": v["files"],
                "lines": v["lines"],
                "fan_in": fan_in[p],
                "fan_out": fan_out[p],
                "depends_on": dict(sorted(((d, n) for (s, d), n in edges.items() if s == p), key=lambda kv: -kv[1])),
                "depended_by": dict(sorted(((s, n) for (s, d), n in edges.items() if d == p), key=lambda kv: -kv[1])),
            }
            for p, v in sorted(pkg_stats.items(), key=lambda kv: -kv[1]["lines"])
        },
        "cycles": cycles,
        "top_edges": [
            {"from": s, "to": d, "imports": n} for (s, d), n in edges.most_common(40)
        ],
        "big_subpackages": {
            k: {"files": v["files"], "lines": v["lines"],
                "imports_out": dict(sorted(v["imports_out"].items(), key=lambda kv: -kv[1])[:6])}
            for k, v in sorted(sub_stats.items(), key=lambda kv: -kv[1]["lines"])[:40]
        },
        "isolated": isolated[:50],
        "unimported": unimported[:80],
    }

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    lines = []
    lines.append("# Partner architecture inventory (Phase 0)\n")
    lines.append("Generated by `tools/arch_inventory.py`.\n")
    lines.append(f"- modules: **{summary['total_modules']}**")
    lines.append(f"- lines: **{summary['total_lines']}**")
    lines.append(f"- top-level packages: **{len(summary['packages'])}**")
    lines.append(f"- package-level cycles: **{len(cycles)}**\n")
    lines.append("## Top-level packages (by lines)\n")
    lines.append("| package | files | lines | fan-in | fan-out | depends on (top) |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for p, v in list(summary["packages"].items())[:45]:
        dep = ", ".join(f"{d}({n})" for d, n in list(v["depends_on"].items())[:5])
        lines.append(f"| `partner/{p}` | {v['files']} | {v['lines']} | {v['fan_in']} | {v['fan_out']} | {dep} |")
    lines.append("\n## Package-level cycles\n")
    if cycles:
        for c in cycles:
            lines.append(f"- {c}")
    else:
        lines.append("- none")
    lines.append("\n## Biggest subpackages\n")
    lines.append("| subpackage | files | lines | imports out (top) |")
    lines.append("|---|---:|---:|---|")
    for k, v in summary["big_subpackages"].items():
        out = ", ".join(f"{o}({n})" for o, n in list(v["imports_out"].items())[:4])
        lines.append(f"| `partner/{k}` | {v['files']} | {v['lines']} | {out} |")
    lines.append("\n## Top import edges\n")
    for e in summary["top_edges"][:30]:
        lines.append(f"- `{e['from']}` -> `{e['to']}`: {e['imports']}")
    lines.append("\n## Parse errors\n")
    lines.append("\n".join(f"- {p['path']}: {p['error']}" for p in parse_errors) or "- none")
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("modules", summary["total_modules"], "lines", summary["total_lines"],
          "packages", len(summary["packages"]), "cycles", len(cycles))
    print("wrote", OUT_JSON, OUT_MD)


if __name__ == "__main__":
    sys.exit(main())
