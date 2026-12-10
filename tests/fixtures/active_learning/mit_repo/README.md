# Agent Memory Pattern

## Reusable pattern

A long-term memory contract should separate write intents from reads. The pattern
uses an append-only session log and a projection seam so the agent must not write
project state directly. Every projection must be rebuildable from the log.

## Failure lesson

If retrieval is injected into the execution context without provenance, test-time
behavior drifts. The contract should carry source refs and a verification gate.
