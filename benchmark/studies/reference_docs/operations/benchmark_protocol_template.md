# Benchmark Protocol — Template (M3 / Section 8.2)

Use this template to write a new ``Protocol`` JSON. Save under
``partner/research/example_protocols/<protocol_id>.json``; the
``partner.research.protocol_schema`` module validates it on load.

## Sections

1. **Identification**
   * `protocol_id`, `version`, `title`.
2. **Hypotheses**
   * List of `H1`-style hypotheses. Each carries
     `claim`, `falsification_condition`, `required_evidence`,
     `minimum_sample_size`, `expected_effect_size`.
3. **Metrics**
   * At least one **primary** metric with `direction` and
     `minimum_meaningful_effect`.
   * Optional **secondary** metrics (regression, calibration, cost,
     human-intervention count).
4. **Allowed Modification Objects**
   * For each: `object` (e.g. `policy_prompt`), `scope`, `must_record`,
     `forbidden`.
5. **Evaluator Boundaries**
   * Each evaluator carries `name`, `isolation`, optional `input` /
     `output` / `blind`.
6. **Budget**
   * `wallclock_seconds`, `llm_calls`, `candidate_attempts`,
     `external_actions`, `cost_usd_ceiling`. The schema enforces a
     hard ceiling per field (see `DEFAULT_BUDGET_CEILINGS`).
7. **Stop Rules**
   * When / action / max_revisions.
8. **Human Intervention Taxonomy**
   * `label`, optional `trigger`, optional `expected_response`,
     `default` ∈ {allow, block, defer}.

## Worked example

See `partner/research/example_protocols/pci_h1h4_v1.json`. It is a
version-1 protocol covering hypotheses H1-H4 with the four
modification objects (policy_prompt, skill_yaml, flow_yaml, agent_yaml).

## How to load it

```python
from partner.research.protocol_schema import load_protocol
proto = load_protocol("partner/research/example_protocols/pci_h1h4_v1.json")
print(proto.fingerprint())
```

The fingerprint is the SHA-256 of the canonical JSON; bind it to
``RunManifest.code_sha`` so the verification pass can detect silent
edits to the protocol.
