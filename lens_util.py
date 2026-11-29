"""cc-token-lens: token estimate, hashes, the system-block filter, session file listing."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re


PROJECTS = os.path.expanduser("~/.claude/projects")


# --------------------------------------------------------------------------
# token estimate (offline heuristic, only used for relative proportions)
# --------------------------------------------------------------------------
_PRETOK = re.compile(r"\s?[A-Za-z]+|\s?\d{1,3}|\s?[^\sA-Za-z\d]+|\s+")


def estimate_tokens(text: str) -> float:
    if not text:
        return 0.0
    n = 0.0
    for m in _PRETOK.finditer(text):
        s = m.group(0)
        core = s.strip()
        if not core:  # whitespace run
            n += 1 if len(s) < 8 else len(s) / 8
        elif core[0].isalpha():
            n += 1 + max(0, len(core) - 1) // 6
        elif core[0].isdigit():
            n += 1
        else:  # punctuation / symbols / non-latin
            ascii_part = sum(1 for c in core if ord(c) < 128)
            n += max(1, ascii_part / 2) + (len(core) - ascii_part) * 1.2
    return n


def msg_hash(role, content) -> str:
    s = json.dumps({"role": role, "content": content}, separators=(",", ":"),
                   sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(s.encode()).hexdigest()


def blob_hash(msg) -> str:
    s = json.dumps(msg, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(s.encode()).hexdigest()


# --------------------------------------------------------------------------
# system-block filter (applied before token counting; toggle with STRIP_SYSTEM)
# --------------------------------------------------------------------------
SYSTEM_STRIP_RE = re.compile(
    r"IMPORTANT: Assist with authorized security testing.*?"
    r"use a generic client name or ask the user\.\s*(?:-\s*)*",
    re.S)


STRIP_SYSTEM = True


def filter_system_blocks(texts: list) -> list:
    """Apply SYSTEM_STRIP_RE across all system blocks joined together (a match may
    span several blocks), then cut the matched characters out of each block."""
    if not STRIP_SYSTEM:
        return list(texts)
    joined = "".join(texts)
    spans = [m.span() for m in SYSTEM_STRIP_RE.finditer(joined)]
    out, pos = [], 0
    for t in texts:
        end = pos + len(t)
        pieces, cur = [], pos
        for s, e in spans:
            if e <= cur or s >= end:
                continue
            if s > cur:
                pieces.append(joined[cur:s])
            cur = max(cur, e)
        if cur < end:
            pieces.append(joined[cur:end])
        out.append("".join(pieces))
        pos = end
    return out


def list_session_files():
    out = []
    for f in glob.glob(os.path.join(PROJECTS, "*", "*.jsonl")):
        out.append((f, False))
    for f in glob.glob(os.path.join(PROJECTS, "*", "*", "subagents", "*.jsonl")):
        out.append((f, True))
    res = []
    for f, sub in out:
        try:
            st = os.stat(f)
        except OSError:
            continue
        res.append((st.st_mtime, st.st_size, f, sub))
    res.sort(reverse=True)
    return res


def quick_title(path):
    title = ""
    try:
        with open(path, "rb") as fh:
            for line in fh:
                if b'"ai-title"' in line:
                    try:
                        r = json.loads(line)
                        title = r.get("aiTitle") or r.get("title") or title
                    except Exception:
                        pass
                elif not title and b'"last-prompt"' in line:
                    try:
                        r = json.loads(line)
                        title = (r.get("lastPrompt") or "")[:80]
                    except Exception:
                        pass
    except OSError:
        pass
    return title


def fmt(n):
    return f"{int(round(n)):,}"
