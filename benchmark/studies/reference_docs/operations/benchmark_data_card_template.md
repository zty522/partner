# Benchmark Data Card — Template (M3 / Section 8.1)

A *data card* describes one benchmark family. Fill one in for every
materialised benchmark task family. Synthetic fixtures use this template
with the ``synthetic`` flag set.

## Required sections

1. **Identification**
   * `family`: short slug, matches ``Task.family``.
   * `domain`: ``software_data_pipeline`` / ``scientific_analysis_planning`` / ``research_reporting`` / custom.
   * `version`: semver.
   * `synthetic`: true|false.
2. **Provenance**
   * `source_ids`: list of ``Source.source_id`` entries from
     ``docs/dependencies/external_sources.yaml``.
   * `captured_at`: ISO-8601 UTC timestamp.
3. **Inputs / Outputs**
   * File-level list with checksums.
   * Generator script path.
4. **Oracle / Expected Conditions**
   * ``Oracle`` contract path.
   * Per-stage expected outputs.
5. **Splits**
   * `train / dev / held_out` partitions with explicit file lists.
   * ``held_out`` items must not appear in any developer-visible sample.
6. **Annotation Status**
   * List of annotations (id, label, evidence_refs, ``annotation_pending``).
   * Note any item that has not been expert-reviewed.
7. **Contact / Annotators**
   * Role-based identifiers (e.g. ``expert_a``, ``expert_b``) — never a
     real name unless the operator has explicit approval.
8. **Known limitations**
   * Anything that would mislead an outside reader if omitted.
9. **Provenance of "not materialised"**
   * If the family is declared but the data is not in the repo, mark
     ``materialised: false`` and add a clear ``acquire_command`` plus
     ``licence_note``.

## Anti-patterns the data card must avoid

* Pasting the full task body into the data card.
* Claiming expert annotation that has not happened.
* Listing ``captured_at`` timestamps that are not real.
* Listing annotations that are LLM-generated pseudo-expert signatures.

## How to add a new family

1. Drop the task definition + inputs under
   ``partner/benchmark/fixtures/<family>.py`` following the existing
   template.
2. Add the corresponding ``Source`` entries to
   ``docs/dependencies/external_sources.yaml`` if the data comes from
   outside this repo.
3. Fill in this data card with the file path in
   ``docs/research/data_cards/<family>.md``.
4. Add an ``Annotation`` entry per item; mark ``needs_human`` if no
   expert has reviewed it.
5. Run ``python scripts/benchmark/validate.py --suite
   partner/benchmark/suites/pci_v1.json`` to confirm the fixture is
   discovered.

## Synthetic fixture short form

If the family is synthetic (clearly labelled):

```yaml
synthetic: true
materialised: true
warning: |
  Synthetic fixture. Numbers / sources / citations are placeholders.
  Real scientific data must replace this family before any pilot run.
```
