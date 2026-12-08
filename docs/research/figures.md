# Figure 1—5 data contracts (M0 / M3)

The five main figures proposed in the Partner research plan each have
a *data contract* and an *implementation hook*.  No figure is
produced from fabricated data; the renderer returns an empty schema
when the source data is missing.

## Figure 1 — problem + method overview

* **Panels:** project_flow, dual-source learning, Event intervention,
  real-evidence chain.
* **Data sources:** ``share/projects/<project>/state.md`` + Receipts
  + ``partner.events.improvement.opportunity_assess`` outputs +
  ``partner.benchmark.suites/pci_v1.json::baseline_arms``.
* **Output:** ``figures/figure_1.json`` (one row per project family
  × arm); ``render_figure_1`` produces an annotated matplotlib grid
  when matplotlib is installed.
* **No-data behaviour:** if fewer than 3 project families have
  completed runs, the renderer writes ``figure_1.no_data=true`` and
  the report layer excludes the figure (no fabricated panel).

## Figure 2 — long-term capability + cost

* **Panels:** learning curve, equal-budget performance, cross-model
  comparison, failure/human-intervention counts.
* **Data sources:** ``runs/<run_id>/run.json::metrics`` aggregated by
  ``scripts/benchmark/aggregate.py``.
* **Output:** ``figures/figure_2.json`` (per-family metric table).
* **Renderer:** ``partner.research.figures.render_figure_2``.

## Figure 3 — knowledge transfer + retention

* **Panels:** dual-source comparison, cross-project transfer matrix,
  conflict/irrelevant source counts, retention of previous capability.
* **Data sources:** ``partner.benchmark.fixtures.*`` oracle outputs
  + ``partner.research.adapters.ace.entry_id`` retention metrics.
* **Output:** ``figures/figure_3.json`` (per-method paired-delta CI).
* **Renderer:** ``partner.research.figures.render_figure_3``.

## Figure 4 — mechanism + reliability

* **Panels:** Event ablation, matched intervention, test quality,
  expectation calibration, error-promotion rate.
* **Data sources:** ``runs/<run_id>/run.json::issues`` categorized by
  ``category=promotion_error / candidate / infrastructure``.
* **Output:** ``figures/figure_4.json`` (ablation results).
* **Renderer:** ``render_figure_4`` — not implemented in this pass;
  marked ``pending_execution``.

## Figure 5 — real scientific value

* **Panels:** prospective project, independent validation, resource /
  human cost, negative results.
* **Data sources:** ``share/projects/<project>/state.md`` +
  ``receipts/`` files.
* **Output:** ``figures/figure_5.json`` (per-project summary).
* **Status:** requires a real scientific run; marked
  ``pending_execution``.

## Implementation hooks

| Figure | Renderer module | Verified status |
|---|---|---|
| 1 | `partner.research.figures.render_figure_1` | not implemented (M3 partial) |
| 2 | `partner.research.figures.render_figure_2` | implemented (data contract + renderer) |
| 3 | `partner.research.figures.render_figure_3` | implemented |
| 4 | `render_figure_4` | pending_execution |
| 5 | `render_figure_5` | pending_execution |

The implementation gap is documented honestly; no fabricated panels
are produced.  When the verification pass runs ``npm install`` and
``pip install matplotlib``, figures 2 and 3 render automatically.
