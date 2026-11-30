"""Reference guard: before a deploy deletes or replaces a file, find what still points at it.

A script in ~/.claude/scripts can be named by things the deploy doesn't own: a systemd user
unit or drop-in (ExecStartPre=%h/.claude/scripts/x.sh), a settings.json hook, a zsh file,
a crontab line. Deleting the script, or turning it into something else, breaks them silently
until they next run (2026-11-29: a deleted cc_strip_cert.sh, still named by a drop-in, kept
cc-strip-proxy from starting at the next boot). install/uninstall call check() for every path
they are about to delete or replace, before changing anything, and stop when something
outside the deploy still names one.

Scanned: $XDG_CONFIG_HOME/systemd/user/**/*.{service,timer} and */*.d/*.conf,
~/.claude/settings*.json, ~/.oh-my-zsh/custom/*.zsh, ~/.zshrc, `crontab -l`.
A reference is the path spelled absolute, ~/..., $HOME/..., ${HOME}/... or %h/... (systemd).
Not caught: a path built at run time, or a relative name after a cd.
"""

import glob
import os
import re
import subprocess


class Blocked(Exception):
    """Raised before any change; .lines lists every reference (file:line: text)."""

    def __init__(self, title, lines):
        super().__init__(title + "\n" + "\n".join("    " + x for x in lines))
        self.title, self.lines = title, list(lines)


def sources(home):
    """Config files that may name a script, deduplicated (a .wants/ link is its unit)."""
    cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    units = os.path.join(cfg, "systemd", "user")
    found = []
    for pat in ("**/*.service", "**/*.timer", "*.d/*.conf"):
        found += sorted(glob.glob(os.path.join(units, pat), recursive=True))
    found += sorted(glob.glob(os.path.join(home, ".claude", "settings*.json")))
    found += sorted(glob.glob(os.path.join(home, ".oh-my-zsh", "custom", "*.zsh")))
    found.append(os.path.join(home, ".zshrc"))
    out, seen = [], set()
    for p in sorted((p for p in found if os.path.isfile(p)), key=lambda p: ("wants" in p, p)):
        real = os.path.realpath(p)
        if real not in seen:
            seen.add(real)
            out.append(p)
    return out


def crontab():
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def spellings(path, home):
    """How a config file may write `path`."""
    path = os.path.abspath(path)
    out = {path, os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))}
    for base in {home, os.path.realpath(home)}:
        rel = os.path.relpath(path, base)
        if not rel.startswith(".."):
            rel = rel.replace(os.sep, "/")
            out |= {f"~/{rel}", f"$HOME/{rel}", f"${{HOME}}/{rel}", f"%h/{rel}"}
    return sorted(out, key=len, reverse=True)


def _pattern(path, home):
    alts = "|".join(re.escape(s) for s in spellings(path, home))
    return re.compile(rf"(?<![\w.~%$/-])(?:{alts})(?![\w.-])")


def find(paths, home=None, skip=None):
    """[(path, "file:line: text")] for every reference to one of `paths`.
    skip(source, line_text) -> True drops a reference the caller owns (it rewrites that line)."""
    home = home or os.path.expanduser("~")
    pats = [(p, _pattern(p, home)) for p in paths]
    texts = []
    for src in sources(home):
        try:
            with open(src, encoding="utf-8", errors="replace") as f:
                texts.append((src, f.read()))
        except OSError:
            continue
    texts.append(("crontab -l", crontab()))
    refs = []
    for src, text in texts:
        for n, line in enumerate(text.splitlines(), 1):
            for p, pat in pats:
                if pat.search(line) and not (skip and skip(src, line)):
                    refs.append((p, f"{src}:{n}: {line.strip()[:200]}"))
    return refs


def check(changes, home=None, skip=None):
    """changes: {path: "deleted" | "replaced by a symlink" | ...}. Raise Blocked if any is referenced."""
    refs = find(sorted(changes), home, skip)
    if refs:
        lines = []
        for p in sorted({p for p, _ in refs}):
            lines.append(f"{p} would be {changes[p]}, but it is referenced by:")
            lines += ["  " + r for q, r in refs if q == p]
        raise Blocked("ABORTED before changing anything: files this deploy would delete or replace "
                      "are still referenced. Remove or update those references first (or restore the "
                      "file), then run it again.", lines)
