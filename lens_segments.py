"""cc-token-lens: Segment/Request records and how message text is classified."""
from __future__ import annotations

import glob
import json
import os
import re
from dataclasses import dataclass


# --------------------------------------------------------------------------
# data model
# --------------------------------------------------------------------------
@dataclass
class Segment:
    group: str          # aggregation bucket, e.g. "Tool definition: Bash"
    label: str          # item label
    text: str           # exact text sent
    est: float = 0.0    # heuristic weight
    measured: float | None = None  # from API usage (assistant turns)
    tokens: float = 0.0  # final attributed tokens (sums to exact total)
    kind: str = "est"   # "est" | "measured" | "deferred" | "overhead"


# Flat tokens the API adds while at least one tool has defer_loading: true. Not in the request
# body, the same whatever tools are deferred and however many. The web lens measures it per
# capture with count_tokens; this offline view uses the number it measured
# (2026-11-29, claude-cli 2.1.332: 1555 without a deferred tool, 1648 with one or more).
DEFER_OVERHEAD = 93


@dataclass
class Request:
    id: str
    ts: str
    source: str
    model: str
    params: dict
    shape_hash: str
    base: str | None
    keep: int
    tail: list
    thread: dict
    usage: dict | None = None
    response_id: str | None = None
    messages: list | None = None
    missing: int = 0
    proxy: dict | None = None  # what cc_strip_proxy removed from this request, if anything

    @property
    def total_in(self):
        u = self.usage or {}
        return (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0) + \
            (u.get("cache_read_input_tokens") or 0)

    @property
    def out(self):
        return (self.usage or {}).get("output_tokens") or 0


def spread(parts, total, equal=False):
    if not parts:
        return
    w = [1.0 if equal else max(p.est, 0.01) for p in parts]
    sw = sum(w)
    for p, x in zip(parts, w):
        p.measured = total * x / sw


def attribute(segs, total):
    """Measured parts keep their numbers, estimated parts share the remainder."""
    measured = sum(s.measured for s in segs if s.measured is not None)
    est = [s for s in segs if s.measured is None and s.kind != "deferred"]
    est_sum = sum(s.est for s in est)
    if not total:  # no usage recorded -> raw estimate
        for s in segs:
            s.tokens = s.measured if s.measured is not None else s.est
        return
    remain = total - measured
    if remain < 0.05 * total or est_sum == 0:  # measured looks off -> scale everything
        all_w = sum((s.measured if s.measured is not None else s.est) for s in segs) or 1
        for s in segs:
            s.tokens = total * (s.measured if s.measured is not None else s.est) / all_w
        return
    for s in segs:
        if s.measured is not None:
            s.tokens = s.measured
        elif s.kind == "deferred":
            s.tokens = 0
        else:
            s.tokens = remain * s.est / est_sum


def flatten_content(c):
    if c is None:
        return ""
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        out = []
        for x in c:
            if isinstance(x, dict):
                if x.get("type") == "text":
                    out.append(x.get("text", ""))
                elif x.get("type") == "image":
                    out.append("[image]")
                else:
                    out.append(json.dumps(x, ensure_ascii=False))
            else:
                out.append(str(x))
        return "\n".join(out)
    if isinstance(c, dict):
        return json.dumps(c, ensure_ascii=False, indent=1)
    return str(c)


_HEAD = re.compile(r"^# (.+)$", re.M)


def split_headings(txt):
    heads = list(_HEAD.finditer(txt))
    if not heads:
        first = txt.strip().split("\n", 1)[0][:60]
        return [(first or "(text)", txt)]
    out = []
    if heads[0].start() > 0 and txt[:heads[0].start()].strip():
        pre = txt[:heads[0].start()]
        out.append((pre.strip().split("\n", 1)[0][:60], pre))
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(txt)
        out.append(("# " + h.group(1)[:60], txt[h.start():end]))
    return out


_CLAUDEMD = re.compile(r"^Contents of (\S+?)(?: \(([^)]*)\))?:\s*$", re.M)


_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def classify_user_text(role, tag, text):
    if role == "system":
        first = text.strip().split("\n", 1)[0].lstrip("# ")[:60]
        return [Segment("System messages (mid-conversation)", f"{tag}: {first}", text)]
    out = []
    pos = 0
    for m in _REMINDER.finditer(text):
        before = text[pos:m.start()]
        if before.strip():
            out.append(Segment("Your prompts", f"{tag} your text", before))
        out.extend(classify_reminder(tag, m.group(0)))
        pos = m.end()
    rest = text[pos:]
    if rest.strip() or not out:
        if rest.lstrip().startswith("<command-") or rest.lstrip().startswith("<local-command"):
            out.append(Segment("Slash commands / local output", f"{tag} command", rest))
        else:
            out.append(Segment("Your prompts", f"{tag} your text", rest))
    return out


def classify_reminder(tag, rem):
    heads = list(_CLAUDEMD.finditer(rem))
    if heads:
        out = []
        pre = rem[:heads[0].start()]
        out.append(Segment("CLAUDE.md / memory", f"{tag} CLAUDE.md preamble", pre))
        for i, h in enumerate(heads):
            end = heads[i + 1].start() if i + 1 < len(heads) else len(rem)
            out.append(Segment("CLAUDE.md / memory", f"{tag} {h.group(1)}", rem[h.start():end]))
        return out
    body = rem[len("<system-reminder>"):].strip()
    first = ""
    for line in body.split("\n"):
        line = line.strip()
        if line.startswith("# "):
            first = line[2:]
            break
    if not first:
        first = body.split("\n", 1)[0][:60]
    low = body[:400].lower()
    if "skill" in low and ("available" in low or "following skills" in low):
        grp = "Skills listing"
    elif "deferred tool" in low or "available via toolsearch" in low:
        grp = "Deferred tools listing"
    elif "mcp" in low and "instructions" in low:
        grp = "MCP server instructions"
    else:
        grp = "System reminders / context"
    return [Segment(grp, f"{tag} reminder: {first[:60]}", rem)]


_shape_cache: dict = {}


def find_shape_elsewhere(directory, shape_hash):
    if shape_hash in _shape_cache:
        return _shape_cache[shape_hash]
    needle = shape_hash.encode()
    files = sorted(glob.glob(os.path.join(directory, "*.jsonl")) +
                   glob.glob(os.path.join(directory, "*", "subagents", "*.jsonl")) +
                   glob.glob(os.path.join(os.path.dirname(directory), "*.jsonl")),
                   key=lambda p: -os.path.getmtime(p))
    for f in files[:400]:
        try:
            with open(f, "rb") as fh:
                for line in fh:
                    if b'"api-request-shape"' in line and needle in line:
                        r = json.loads(line)
                        if r.get("shapeHash") == shape_hash:
                            _shape_cache[shape_hash] = r.get("shape")
                            return r.get("shape")
        except OSError:
            pass
    _shape_cache[shape_hash] = None
    return None
