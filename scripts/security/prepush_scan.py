#!/usr/bin/env python3
"""Fast, semantics-preserving tree scan for the pre-push leak check.

Scans every blob present in the trees of the outgoing commits (deduplicated blobs,
so 230+ commits do not re-scan unchanged files 230 times), plus reports the
paths/commits where a pattern hits.  Literal patterns come from the private
pattern file (never stored in the repository); binary blobs are skipped the
same way ``git grep -I`` skips them.

Usage: prepush_scan.py PATTERN_FILE [rev ...]
Exit: 0 no hits, 1 hits, 2 usage/infrastructure error.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections import defaultdict


def _git(*args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("prepush_scan: usage: prepush_scan.py PATTERN_FILE [rev ...]", file=sys.stderr)
        return 2
    pat_file = argv[1]
    revs = argv[2:]
    try:
        raw_patterns = open(pat_file, "r", encoding="utf-8", errors="replace").read().splitlines()
    except OSError as exc:
        print(f"prepush_scan: cannot read pattern file: {exc}", file=sys.stderr)
        return 2
    patterns = [line.encode("utf-8", errors="replace") for line in raw_patterns if line.strip()]
    if not patterns:
        print("prepush_scan: no patterns configured")
        return 0
    if not revs:
        listed = _git("rev-list", "HEAD", "--not", "--remotes")
        if listed.returncode != 0:
            print("prepush_scan: cannot list outgoing commits", file=sys.stderr)
            return 2
        revs = [line for line in listed.stdout.decode().splitlines() if line.strip()]
    if not revs:
        return 0
    # 0) A commit rewrite (e.g. a message-only history rewrite) makes old
    #    commits look "outgoing" even though their tree content is already
    #    public.  A tree that is byte-identical to a tree reachable from a
    #    remote-tracking ref introduces no new content, so skip re-scanning it.
    public_trees: set[str] = set()
    # (2026-12-22) Resolve remote-tracking refs explicitly: on old git
    # (1.8.x, the deployment host) `git log --remotes` falls back to HEAD when
    # no remote exists, which would mark every tree as "already public" and
    # skip all commits (prepush then reports 0 hits).  Only treat trees as
    # public when there are real remote-tracking refs.
    refs = _git("for-each-ref", "--format=%(refname)", "refs/remotes")
    remote_refs = ([line.strip() for line in refs.stdout.decode().splitlines() if line.strip()]
                   if refs.returncode == 0 else [])
    if remote_refs:
        pub = _git("log", "--format=%T", *remote_refs)
        if pub.returncode == 0:
            public_trees = {line for line in pub.stdout.decode().splitlines() if line.strip()}
    skipped_public = 0
    if public_trees:
        kept = []
        for rev in revs:
            tree_proc = _git("rev-parse", rev + "^{tree}")
            tree_sha = tree_proc.stdout.decode().strip() if tree_proc.returncode == 0 else ""
            if tree_sha and tree_sha in public_trees:
                skipped_public += 1
                continue
            kept.append(rev)
        if skipped_public:
            print(f"prepush_scan: skipped {skipped_public} outgoing commit tree(s) byte-identical to already-published history")
        revs = kept
        if not revs:
            return 0
    # 1) blobs actually present in the trees of the outgoing commits (exact
    # same scope as the old per-commit `git grep <commit>` loop).  Do NOT use
    # rev-list --objects: that also walks already-public ancestor history.
    paths: dict[str, list[str]] = defaultdict(list)
    seen: set[str] = set()
    blobs: list[str] = []
    for rev in revs:
        tree = _git("ls-tree", "-r", "-z", rev)
        if tree.returncode != 0:
            print(f"prepush_scan: git ls-tree failed for {rev}", file=sys.stderr)
            return 2
        for entry in tree.stdout.split(b"\x00"):
            if not entry:
                continue
            meta, _, raw_path = entry.partition(b"\t")
            parts = meta.split()
            if len(parts) < 3 or parts[1] != b"blob":
                continue
            sha = parts[2].decode()
            rel = raw_path.decode("utf-8", errors="replace")
            if sha not in seen:
                seen.add(sha)
                blobs.append(sha)
            if rel not in paths[sha]:
                paths[sha].append(rel)
    # 3) stream blob contents once; skip binary like git grep -I
    hits: list[tuple[str, str]] = []
    # Feed object ids from a temp file: writing ~300KB to a pipe while the
    # child streams ~200MB of blob data can deadlock (64KB pipe buffers).
    with tempfile.NamedTemporaryFile("w", delete=False, prefix="prepush_ids_") as ids_file:
        ids_file.write("\n".join(blobs) + "\n")
        ids_path = ids_file.name
    try:
        with open(ids_path, "rb") as ids_in:
            batch = subprocess.Popen(["git", "cat-file", "--batch"], stdin=ids_in,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            assert batch.stdout is not None
            for sha in blobs:
                header = batch.stdout.readline()
                parts = header.decode("utf-8", errors="replace").strip().split()
                if len(parts) < 3 or parts[1] != "blob":
                    continue
                size = int(parts[2])
                data = batch.stdout.read(size)
                batch.stdout.read(1)  # trailing newline
                if b"\x00" in data[:8000]:
                    continue
                for pat in patterns:
                    if pat in data:
                        rel = ", ".join(sorted(paths.get(sha) or ["?"]))
                        hits.append((sha, f"{rel}: matches private pattern ({len(pat)} bytes)"))
                        break
            batch.wait()
    finally:
        try:
            os.unlink(ids_path)
        except OSError:
            pass
    if hits:
        # Preserve the original output/count semantics: identify the outgoing
        # commits whose trees contain a hit blob, then emit the same
        # `git grep -n -I -F` lines and "N outgoing commit tree(s)" count that
        # the per-commit loop produced.  This path only runs when a pattern is
        # actually found, so the slow per-hit-commit grep is acceptable.
        hit_shas = {sha for sha, _ in hits}
        hit_revs: list[str] = []
        for rev in revs:
            tree = _git("ls-tree", "-r", "-z", rev)
            if tree.returncode != 0:
                continue
            found = False
            for entry in tree.stdout.split(b"\x00"):
                if not entry:
                    continue
                meta = entry.partition(b"\t")[0].split()
                if len(meta) >= 3 and meta[1] == b"blob" and meta[2].decode() in hit_shas:
                    found = True
                    break
            if found:
                hit_revs.append(rev)
        for rev in hit_revs:
            grep = _git("grep", "-n", "-I", "-F", "-f", pat_file, rev, "--", ".")
            out = grep.stdout.decode("utf-8", errors="replace")
            if out:
                sys.stdout.write(out)
        print(f"prepush_check: FAILED: private patterns in {len(hit_revs)} outgoing commit tree(s)", file=sys.stderr)
        return 1
    # No match: stay silent like the original per-commit loop (the caller
    # already printed the section header).  Set PREPUSH_SCAN_VERBOSE=1 for a
    # one-line scan summary on stderr.
    if os.environ.get("PREPUSH_SCAN_VERBOSE"):
        print(f"prepush_scan: {len(blobs)} unique outgoing blobs scanned, no matches", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
