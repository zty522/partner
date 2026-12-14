# Evidence Gate Fixtures

Each fixture is a self-contained workspace directory: run
`EvidenceGateComponent.evaluate(contract, workspace=<copied fixture dir>)`.

| fixture | expected | purpose |
|---|---|---|
| `valid` | `promoted` | all checks pass; schema-valid artifact/ledger/anchor; emits both events |
| `missing_evidence` | `inconclusive` | schema-valid but evidence and outcome artifact are absent |
| `fingerprint_mismatch` | `rejected` | candidate model fingerprint differs from baseline |
| `same_source_review` | `rejected` | reviewer is the same model/provider as the candidate generator |

Use `write_ledger=False` to avoid writing `state/evidence_gate` into the fixture;
tests copy each fixture into a temporary workspace and use a temporary anchor dir.
