# Partner benchmark

This is the single evaluation tree for Partner. Pytest reliability checks are grouped by the subsystem they protect; causal/effect studies live separately under `studies/`.

| Directory | Purpose |
|---|---|
| `runtime/` | Event Runtime, budgets, workers, storage and execution truth. |
| `evolution/` | Self-evolution candidates, isolation, comparison and promotion gates. |
| `research/` | Scientific adapters, BDK/GEPA, TargetDiff and research protocols. |
| `projects/` | Project advancement, campaigns, iteration and long-horizon behavior. |
| `interaction/` | Web, QQ, identity, sessions, submission and delivery routes. |
| `cognition/` | Decision loops, cognition, experience and policy controls. |
| `presentation/` | PDF/report/dashboard quality contracts. |
| `indexing/` | Resource and job index contracts. |
| `social/` | Social-video and external-learning workflows. |
| `framework/` | Benchmark runner/schema/evaluator checks and cross-cutting audits. |
| `commitment/`, `core_v1/`, `integration/`, `operations/` | Existing bounded suites with their own fixtures. |
| `studies/` | Explicit effect studies, expected-run specifications and real-task fixtures; excluded from implicit pytest discovery. |

`conftest.py`, `__init__.py` and this index are the only files kept at the benchmark root.
