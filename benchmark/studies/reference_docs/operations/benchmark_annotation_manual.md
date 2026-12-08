# Benchmark Annotation Manual (M3 / Section 8.1)

This manual describes how to label a benchmark item, how the
``Annotation`` schema enforces shape, and how to escalate
``annotation_pending`` items.

## Annotation labels

| Label | Meaning |
|---|---|
| `accepted` | The item is fit for use in the published benchmark. |
| `rejected` | The item must not be used; record the reason in `notes`. |
| `pending` | Awaiting first-pass review. |
| `needs_human` | Awaiting expert review (cannot be auto-decided). |
| `not_applicable` | The item is intentionally excluded (e.g. known-synthetic placeholder). |

## Required fields

Every `Annotation` MUST carry:

* `annotation_id`
* `task_id`
* `label`
* `evidence_refs` (list of file paths or `Source.source_id`)
* `annotation_pending` (boolean)

## Two-annotator agreement

For any ``annotation_pending=false`` and ``label=accepted`` item:

* Two distinct `Annotation` records from distinct roles must agree.
* Disagreements produce a third `Annotation` with the role
  ``adjudicator`` and `label` chosen by the adjudicator.
* `causal_improvement_verified=true` requires adjudication completion.

## Where annotations live

Annotations are stored in the same JSONL stream as benchmark items
(see `partner/benchmark/fixtures/`). Each fixture module returns a
`TASK_DEFINITION` whose `annotations` list is read by the runner.

## Anti-patterns

* Recording an `Annotation` whose `evidence_refs` is empty.
* Using a free-form `label` (only the five allowed values above).
* Self-annotation (one annotator signs both as ``author`` and
  ``expert``). Partner refuses to consider such items ``expert_verified``.
* "Adjudicated by LLM" — adjudication requires a human role tag.
