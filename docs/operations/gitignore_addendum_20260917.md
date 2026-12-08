# gitignore handling for new M0—M3 additions (2026-09-17)

## What was added

This pass added 50+ files.  None of them are gitignored by default;
all should be committed in the next ``git add -A``.

## New files explicitly outside the partner tree

The following files live under ``partner_workspace/`` (the user data
directory) and are NOT meant for the partner source tree:

* ``partner_workspace/state/application/jobs/<job_id>.json`` — JSON
  projection of each row in ``jobs.db``.  Already in
  ``.gitignore`` (under ``/state/**``).
* ``partner_workspace/share/mind/memory/lessons.jsonl`` — append-only
  memory.  Already in ``.gitignore``.
* ``partner_workspace/external/<source_id>/<version>/`` — cloned or
  downloaded external artefacts.  Already in ``.gitignore`` (under
  ``/external/**``).

## New files inside the partner tree

* All ``partner/web/frontend_src/*`` files (commit them).
* All ``partner/research/**`` files including
  ``partner/research/figures/``.
* All ``partner/benchmark/{schemas,runs,suites,fixtures,protocol_registry}.py``.
* New ``scripts/benchmark/fetch_external.py``.

## What NOT to add

* No lockfile (``package-lock.json``, ``yarn.lock``) until
  ``npm install`` has been run.
* No real artefact under /data/external/.
* No real benchmark ``runs/<run_id>/run.json``.

## Verification command

```bash
git -C ~/partner status --short | head -100
# Confirm every new file in the matrix appears as a working-tree
# modification or untracked file.
```
