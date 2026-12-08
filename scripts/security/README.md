# Public-release hygiene

This repository is public. Never commit hostnames, internal paths, usernames,
API keys or workspace data.

## Before every push

```bash
scripts/security/prepush_check.sh
```

The checker reads literal patterns from `$PARTNER_PRIVATE_PATTERNS`
(default `~/.partner_private_patterns`, outside the repository, never
committed) and scans **only what the push would publish**: trees and messages
of commits not yet reachable from any remote-tracking ref, plus ref names.
Already-published history is reported separately as informational.

It is installed as a tracked hook; enable it once per clone with:

```bash
git config core.hooksPath .githooks
```

## If a leak is found

For new, unpushed commits: fix the files, commit, rerun the check.

If the leak is already in published history: sanitize with
`scripts/security/sanitize_public_snapshot.py` (same pattern file), rewrite with
`git filter-branch --tree-filter` / `--msg-filter`, re-point branches and tags,
rerun the check and force-push.
