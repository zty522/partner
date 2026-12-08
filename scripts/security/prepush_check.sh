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
