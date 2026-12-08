#!/usr/bin/env python3
"""Replace private literals in a worktree with placeholders.

Patterns are read from $PARTNER_PRIVATE_PATTERNS (one
`literal<TAB>placeholder` pair per line) so that the replacement list itself
is never committed. Files are treated as text unless they contain NUL bytes
in the first 8 KiB or have a known binary extension.
"""
import os
import sys

BINARY_EXT = {
    ".pyc", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".zip",
    ".tgz", ".gz", ".bz2", ".xz", ".so", ".dylib", ".dll", ".exe", ".woff",
    ".woff2", ".ttf", ".otf", ".mp4", ".mp3", ".wav", ".sqlite", ".db",
}


def load_patterns(path):
    pairs = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            if "\t" in line:
                lit, ph = line.split("\t", 1)
            elif "=>" in line:
                lit, ph = line.split("=>", 1)
            else:
                lit, ph = line, "<private>"
            pairs.append((lit, ph))
    return pairs


def is_text(path):
    if os.path.splitext(path)[1].lower() in BINARY_EXT:
        return False
    with open(path, "rb") as fh:
        return b"\x00" not in fh.read(8192)


def main(root, patterns):
    changed = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__pycache__")]
        for name in filenames:
            path = os.path.join(dirpath, name)
            if not is_text(path):
                continue
            try:
                text = open(path, "rb").read().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            new = text
            for lit, ph in patterns:
                new = new.replace(lit, ph)
            if new != text:
                open(path, "wb").write(new.encode("utf-8"))
                changed += 1
    print(f"sanitized files: {changed}")


if __name__ == "__main__":
    import sys as _sys
    pat = os.environ.get("PARTNER_PRIVATE_PATTERNS", os.path.expanduser("~/.partner_private_patterns"))
    _sys.exit(main(_sys.argv[1] if len(_sys.argv) > 1 else ".", load_patterns(pat)))
