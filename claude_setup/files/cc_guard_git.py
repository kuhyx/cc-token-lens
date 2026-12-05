"""PreToolUse, Bash `git commit` / `git push`: deny while a file it would commit or push is over
CC_GUARD_MAX_CHARS (15000) bytes, code and prose alike, so every file can be Read whole.

Commit: staged files, plus what the same command stages (`-a`, `git add`). Push: files of
commits on no remote yet. Exempt like the size note: lock files, build output, binaries, and a
repo whose origin CC_GUARD_SIZE_REPOS (a regex) does not match; CC_GUARD_SIZE=0 lifts it.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

# the other cc_guard_*.py: here, else where a linked install's symlink points (one added since the last setup install)
sys.path[:0] = dict.fromkeys([os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.realpath(__file__))])
from cc_guard_common import CD_RE, env_int, size_exempt, text_stats, unquote  # noqa: E402

GIT_RE = re.compile(r"^\s*(?:\w+=\S*\s+)*git\s+((?:-C\s+\S+\s+|-c\s+\S+\s+|--[\w-]+(?:=\S+)?\s+)*)(commit|push)\b")
COMMIT_ALL_RE = re.compile(r"(?<!\S)(?:--all|-[A-Za-z]*a[A-Za-z]*)(?!\S)")


def git(top: str, *args: str, stdin: str | None = None) -> str:
    r = subprocess.run(["git", "-C", top, *args], input=stdin, capture_output=True, text=True, timeout=20)
    return r.stdout if r.returncode == 0 else ""


def blob_sizes(top: str, specs: list[str]) -> dict[str, int]:
    """{spec: bytes} for `:path` (index) or `HEAD:path` specs; missing ones are left out."""
    out = git(top, "cat-file", "--batch-check=%(objecttype) %(objectsize) %(rest)", stdin="".join(
        f"{s} {s}\n" for s in specs)) if specs else ""
    return {r[2]: int(r[1]) for r in (ln.split(" ", 2) for ln in out.splitlines()) if len(r) == 3 and r[0] == "blob"}


def git_targets(command: str, cwd: str) -> list[tuple[str, str, str]]:
    """(dir, "commit"|"push", rest of that command) for each git commit/push in a Bash command."""
    out, base = [], Path(cwd or ".")
    for piece in re.split(r"&&|\|\|?|;|\n", command):
        cd = CD_RE.match(piece)
        if cd:
            base = base / os.path.expanduser(unquote(cd.group(1)))
        m = GIT_RE.search(piece)
        if m:
            c = re.search(r"-C\s+(\S+)", m.group(1))
            out.append((str(base / os.path.expanduser(unquote(c.group(1)))) if c else str(base), m.group(2),
                        piece[m.end():]))
    return out


def pre_git(command: str, cwd: str) -> str:
    """Deny reason when a git commit/push would carry a file over the size cap, else ''."""
    if os.environ.get("CC_GUARD_SIZE") == "0" or "git" not in command:
        return ""
    cap, found = env_int("CC_GUARD_MAX_CHARS", 15000), {}
    for d, verb, rest in git_targets(command, cwd):
        top = git(d, "rev-parse", "--show-toplevel").strip()
        if not top:
            continue
        names = lambda *a: [n for n in git(top, *a).split("\0") if n]  # noqa: E731
        if verb == "push":
            sizes = blob_sizes(top, ["HEAD:" + n for n in set(names(
                "log", "-z", "--format=", "--name-only", "--diff-filter=ACMR", "HEAD", "--not", "--remotes"))])
            sizes = {k[5:]: v for k, v in sizes.items()}
        else:
            sizes = {k[1:]: v for k, v in blob_sizes(top, [":" + n for n in names(
                "diff", "--cached", "-z", "--name-only", "--diff-filter=ACMR")]).items()}
            staging = names("diff", "-z", "--name-only", "--diff-filter=ACMR") if COMMIT_ALL_RE.search(rest) else []
            if re.search(r"(?:^|&&|;|\n)\s*git\s+add\b", command):
                staging += names("diff", "-z", "--name-only", "--diff-filter=ACMR")
                staging += names("ls-files", "-z", "--others", "--exclude-standard")
            for n in staging:
                st = text_stats(Path(top) / n)
                sizes[n] = max(sizes.get(n, 0), st[1] if st else 0)
        for n, size in sizes.items():
            p = Path(top) / n
            text = text_stats(p) if p.is_file() else "\0" not in git(top, "cat-file", "-p", ":" + n)[:4096]
            if size > cap and text and not size_exempt(p):
                found[str(p)] = (verb, size)
    if not found:
        return ""
    verbs = " / ".join(sorted({v for v, _ in found.values()}))
    listed = ", ".join(f"{p} ({s} bytes)" for p, (_v, s) in sorted(found.items()))
    return (f"cc-guard: {verbs} blocked: every file (code and prose) must be at most {cap} bytes, so it can be "
            f"Read whole. Over the limit: {listed}. Split each into smaller modules/files, refactoring or reworking "
            f"whatever reads them so everything fits, then {verbs} again. Do not ask first: the user's standing answer "
            f"is yes.")
