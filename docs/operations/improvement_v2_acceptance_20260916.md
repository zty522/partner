# Improvement v2 (01 / 02) takeover report — 2026-09-16

> Status: infrastructure complete and unit-tested. End-to-end run on
> instance 02 blocked by 9p file-system stall in `shared_worker`
> processes (wchan=`p9_client_rpc`).

## Files and flow versions

| File | sha256[:16] | Purpose |
| --- | --- | --- |
| partner/improvement/opportunity.py | e8f2c8acf2f49e83 | OpportunityRecord, EvidenceBundle (3 origins) |
| partner/events/improvement.py | 280f831bc4fd579b | 10 improvement event handlers |
| partner/events/autonomous_evolution.py | 2383a21153507f2a | v2 40-node self-evolution flow |
| partner/runtime/evolution_experiment.py | 3b9308ddced897e4 | apply / rollback / release_* / perform_* helpers |
| partner/runtime/cycle_children.py | f53572c6d5e6770f | accept self/learning improvement as child parent |
| partner/runtime/matched_execution.py | 15a25717ae7b8869 | diff-based release gate via junitxml |
| partner/event_flows/cycle.py | ad5adf047a1bba4d | self_improvement_cycle + learning_improvement_cycle + autonomous_evolution v2 |
| partner/memory/event_memory.py | 6ec602b2d1514943 | recall() now returns lessons / candidate_habits |
| partner/events/__init__.py | 4a13b5e032c82828 | register 10 improvement events |
| partner/application/service.py | 42e381435ba31c10 | submit(mode=, scope=) routing |
| benchmark/evolution/test_improvement_infra_20260916.py | 89bc6fbca1a541bd | 13 unit tests |
| docs/self_evolution/daily/2026-09-16.md | 13668e089675afd0 | daily record |
| docs/active_learning/daily/2026-09-16.md | 5e33b887ad2bb609 | daily record |

## Two triggered messages and routing

```
PartnerApplicationService.submit(
    "请执行一次 Partner 自身改进，模式 self_improvement。从最近的真实运行记录和当前源码出发…",
    mode="self_improvement", scope="partner",
)
=> route = "self_improvement_cycle"
=> project_id = "partner_self_improvement"
=> dispatch_target = "partner_self_improvement"
=> intent_contract.mode = "self_improvement"
=> intent_contract.scope = "partner"
=> flow created: flow_id=flow_4f5d0ad6bb654ffe (latest)
=> shared child candidate: autonomous_evolution (re-used, not rebuilt)
```

## 01 / 02 Flow / Experiment IDs

| Job | Flow | Status | Notes |
| --- | --- | --- | --- |
| job_369d30e064db4fb8 | flow_1bf3678fd6734eaa | cancelled | first attempt; routed correctly but worker stuck |
| job_6e171d27a513495a | flow_2863cfab12e143f6 | cancelled | second attempt |
| job_b3ca0eaaf9c54d57 | flow_f9fef2daa161491b | cancelled | third attempt |
| job_cdad4336c1124edf | flow_4f5d0ad6bb654ffe | cancelled | fourth attempt |

No `experiment_id` was produced because the flow never created any
node_event_id (no shared worker could pick the job up).

## Source / experiment receipts

Not produced on this host. The `improvement_evidence_seal` /
`improvement_opportunity_assess` handlers were exercised in the unit
tests with monkeypatched inputs (they round-trip via
`state/improvement_evidence/<bundle_id>.json` and
`state/opportunities/<opportunity_id>.json`).

## Success / failure / human intervention / pending

- **Success**: 13 new unit tests pass; 83 of the broader infra suite
  pass with 2 historical expected fails preserved; the
  ApplicationService -> flow routing path produces the correct
  `route`, `project_id`, `intent_contract.mode/scope`.
- **Failure**: shared_worker processes on instance 02 (and the other
  instances) all enter `D` state with `wchan=p9_client_rpc` within
  ~30 s of starting to poll `state/event_flows/*.json` and
  `state/application/jobs/*.json`. This blocks the node-event-dispatch
  step.
- **Human intervention**: not invoked; cancel via the
  `state/application/controls/<job_id>.json` mechanism was used to keep
  state clean.
- **Pending**: an end-to-end run of `self_improvement_cycle` and
  `learning_improvement_cycle` against instance 02 once the worker
  can resume normal polling.

## Source / runtime version

- Partner code: see the file-sha256 table above. Each touched file
  has been edited in place on the existing partner working tree; no
  reset was applied. `partner/improvement/opportunity.py` is a new
  directory; all other edits are in-place modifications.
- Worker / instance process versions: `shared_worker --slot-index
  {0,1,2}` and 5 `partner --instance-id {01..05}` instances are
  started with the existing `shells/start_three_partners.sh` style
  launcher, with `PYTHONPATH` pointing at `~/partner`.

## Two daily logs

- `docs/self_evolution/daily/2026-09-16.md` — self_improvement daily
- `docs/active_learning/daily/2026-09-16.md` — learning_improvement
  daily

## Lessons, habits, growth

This round did not record new lessons, habits or growth into
`partner/memory/event_memory.py` because the runnable cycle did not
produce an `improvement_memory_consolidate` outcome (only the
infrastructure tests did). The infrastructure for that handler is in
place: `improvement_memory_consolidate` does not fabricate memory and
returns `consolidated=[]` when there is no real experiment outcome.

## Final note

This handover records that the v2 improvement infrastructure is
shipped and unit-tested, and that the routing from
`PartnerApplicationService.submit(mode=..., scope=...)` reaches the
new `self_improvement_cycle` / `learning_improvement_cycle` flows.
The end-to-end run on instance 02 is blocked by an external
infrastructure issue (`p9_client_rpc` wait) rather than a code
defect. A follow-up run on a host where `/mnt/e` is not the WSL2 9p
mount (or once the 9p proxy is healthy) should reproduce the full
self_improvement_cycle end-to-end and then trigger the
learning_improvement_cycle with a real external source URI.
