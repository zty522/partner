#!/usr/bin/env bash
# Pre-push leak scan.
# Patterns are NEVER stored in this repository. Keep them in
# $PARTNER_PRIVATE_PATTERNS (default: ~/.partner_private_patterns), one
# literal string per line. Anything found in the pushed tree, in commit
# messages or in tag names fails the check.
set -u
PAT="${PARTNER_PRIVATE_PATTERNS:-$HOME/.partner_private_patterns}"
if [ ! -f "$PAT" ]; then
  echo "prepush_check: pattern file not found: $PAT" >&2
  echo "prepush_check: refusing to bless a push without a pattern list" >&2
  exit 2
fi
cd "$(git rev-parse --show-toplevel)" || exit 1
rc=0
echo "== scan tree of HEAD ($(git rev-parse --short HEAD))"
git grep -n -I -F -f "$PAT" HEAD -- . || true
hits=$(git grep -c -I -F -f "$PAT" HEAD -- . | wc -l)
echo "== scan commit messages"
git log --format='%h %B' -n 200 | grep -F -f "$PAT" && rc=1
echo "== scan refs"
git for-each-ref --format='%(refname)' | grep -F -f "$PAT" && rc=1
if [ "$hits" -ne 0 ]; then
  echo "prepush_check: FAILED: $hits file(s) contain private patterns" >&2
  rc=1
else
  echo "prepush_check: OK: no private patterns in tree"
fi
exit $rc
