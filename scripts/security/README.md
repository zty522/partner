# Public-release hygiene

This repository is public. Never commit hostnames, internal paths, usernames,
API keys or workspace data.

Before **every** push:

```bash
scripts/security/prepush_check.sh
```

The checker reads literal patterns from `$PARTNER_PRIVATE_PATTERNS`
(default `~/.partner_private_patterns`, which is outside the repository and
must never be committed) and fails if any of them appear in `HEAD`, in the
last commit messages, or in ref names.

If it fails, sanitize with `sanitize_public_snapshot.py`, recommit (or rewrite
history if the leak is already committed) and rerun the check.
