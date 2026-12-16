#!/usr/bin/env bash
# Pre-push leak scan (outgoing commits only).
#
# Patterns are NEVER stored in this repository. Keep them in
# $PARTNER_PRIVATE_PATTERNS (default: ~/.partner_private_patterns), one
# literal string per line.
#
# Scope: every commit that is not yet reachable from any remote-tracking ref
# (i.e. exactly what this push would publish), plus the ref names being
# pushed. History that is already public is reported separately as
# "pre-existing" and does not fail the check.
set -u
PAT="${PARTNER_PRIVATE_PATTERNS:-$HOME/.partner_private_patterns}"
if [ ! -f "$PAT" ]; then
  echo "prepush_check: pattern file not found: $PAT" >&2
  echo "prepush_check: refusing to bless a push without a pattern list" >&2
  exit 2
fi
cd "$(git rev-parse --show-toplevel)" || exit 1

newrevs=$(git rev-list HEAD --not --remotes 2>/dev/null)
rc=0
if [ -z "$newrevs" ]; then
  echo "prepush_check: no new commits (nothing to publish)"
else
  echo "== outgoing commits: $(printf '%s\n' "$newrevs" | wc -l)"
  echo "== scan trees of outgoing commits"
  hits=0
  # Fast path: deduplicated blob scan (same tree coverage as the per-commit
  # `git grep` loop below, but 230+ outgoing commits do not re-scan unchanged
  # files).  Falls back to the original loop if Python is unavailable or the
  # helper fails for infrastructure reasons (exit >= 2).
  scan_rc=2
  pyscan=""
  for cand in "${PY_SCAN:-}" "$HOME/miniconda3/envs/partner/bin/python" python3 python; do
    [ -n "$cand" ] || continue
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info[0] >= 3 else 1)' >/dev/null 2>&1; then
      pyscan="$cand"; break
    fi
  done
  if [ -n "$pyscan" ] && [ -f scripts/security/prepush_scan.py ]; then
    "$pyscan" scripts/security/prepush_scan.py "$PAT" $newrevs
    scan_rc=$?
  fi
  if [ "$scan_rc" -eq 1 ]; then
    rc=1
  elif [ "$scan_rc" -ne 0 ]; then
    for c in $newrevs; do
      if git grep -l -I -F -f "$PAT" "$c" -- . 2>/dev/null | grep -vq '^$'; then
        git grep -n -I -F -f "$PAT" "$c" -- .
        hits=$((hits + 1))
      fi
    done
    if [ "$hits" -ne 0 ]; then
      echo "prepush_check: FAILED: private patterns in $hits outgoing commit tree(s)" >&2
      rc=1
    fi
  fi
  echo "== scan outgoing commit messages"
  if git log --format='%h %B' HEAD --not --remotes | grep -F -f "$PAT"; then
    echo "prepush_check: FAILED: private patterns in outgoing commit messages" >&2
    rc=1
  fi
fi

echo "== scan ref names"
if git for-each-ref --format='%(refname)' | grep -F -f "$PAT"; then
  echo "prepush_check: FAILED: private patterns in ref names" >&2
  rc=1
fi

echo "== pre-existing public history (informational, does not fail)"
count=$(git log --format='%h %B' | grep -F -f "$PAT" | wc -l)
[ "$count" -gt 0 ] && echo "pre-existing matches: $count line(s) in already-published history"

if [ "$rc" -eq 0 ]; then
  echo "prepush_check: OK: no private patterns in outgoing content"
fi
exit $rc
