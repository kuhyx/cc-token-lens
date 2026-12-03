"""What a session started from a handoff inherits from the one before it (cc_continue_handoff.py):
its prompts, whole where the predecessor left its asks file, and how deep the chain is."""
from __future__ import annotations

import re
from pathlib import Path

from cc_continue_transcript import records, user_text

SECTION_PROMPTS = "## What the user asked (verbatim, oldest first)"
# Windows paths and paths with spaces too: C:\Users\A B\.claude\handoff\auto-x.md
IMPLEMENT_RE = re.compile(r"^Implement (.*[\\/]handoff[\\/][^\\/]+\.md)\s*$")


def tidy(text: str) -> str:
    """Runs of blank lines (a pasted terminal screen) as one blank line."""
    return re.sub(r"\n[ \t]*(?:\n[ \t]*){2,}", "\n\n", text)


def inherited_prompts(first_prompt: str) -> str:
    """The prompts section of the handoff this session was started from."""
    m = IMPLEMENT_RE.match(first_prompt.strip())
    if not m:
        return ""
    path = Path(m.group(1)).expanduser()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    start = text.find(SECTION_PROMPTS)
    if start < 0:
        return f"(started from {path}; read it for the original ask)"
    end = text.find("\n## ", start + len(SECTION_PROMPTS))
    body = text[start + len(SECTION_PROMPTS):end if end > 0 else None].strip()
    return f"(carried over from {path})\n{body}"


def inherited_text(first_prompt: str) -> str:
    """The handoff this session was started from, '' if it was not or the file is gone."""
    m = IMPLEMENT_RE.match(first_prompt.strip())
    try:
        return Path(m.group(1)).expanduser().read_text(encoding="utf-8") if m else ""
    except OSError:
        return ""


def full_asks(first_prompt: str, clipped: list) -> list:
    """The predecessor's asks whole, from its asks file; the clipped ones of its handoff if it left none."""
    m = IMPLEMENT_RE.match(first_prompt.strip())
    if not m:
        return clipped
    path = Path(m.group(1)).expanduser()
    try:  # auto-<session>.md, or the .followed.md a headless runner renamed it to
        text = (path.parent / f"{path.name.split('.')[0]}.asks.txt").read_text(encoding="utf-8")
    except OSError:
        return clipped
    return split_inherited(text)[1] or clipped


def split_inherited(inherited: str) -> tuple[str, list]:
    """The carried-over section as its lines naming earlier handoffs and its (title, prompt) pairs."""
    chunks = re.split(r"(?m)^### (?=Prompts? [\d-]+$)", inherited)
    asks = []
    for chunk in chunks[1:]:
        title, _nl, body = chunk.partition("\n")
        asks.append((title.strip(), tidy(body.strip())))
    return chunks[0].rstrip(), asks


def chain_depth(transcript: Path) -> int:
    """How many auto handoffs deep this session is (0 = a human started it)."""
    depth, seen = 0, set()
    for rec in records(transcript):
        text = user_text(rec)
        if text:
            m = IMPLEMENT_RE.match(text)
            while m and depth < 50:
                path = Path(m.group(1)).expanduser()
                if path in seen or not path.name.startswith("auto-"):
                    break
                seen.add(path)
                depth += 1
                try:
                    old = re.search(r"Previous transcript.*?`([^`]+)`", path.read_text(encoding="utf-8"))
                    first = next((user_text(r) for r in records(Path(old.group(1))) if user_text(r)), "") if old else ""
                except OSError:
                    break
                m = IMPLEMENT_RE.match(first)
            return depth
    return depth
