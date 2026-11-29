#!/usr/bin/env python3
"""cc-token-lens: see what every Claude Code API request contained and what it cost.

Fully offline. Reads the transcript files Claude Code already writes to
~/.claude/projects/**.jsonl. Makes no network calls and uses no tokens.

How it works
------------
Claude Code (2.1.3xx+) logs every API request in the session transcript:
  api-request-shape  -> system prompt blocks + tool definitions (by shapeHash)
  api-request-blob   -> injected messages (user prompt + reminders, system msgs)
  api-request        -> one per API call: base request, `keep` N msgs, `tail` hashes
Assistant/tool_result messages are matched by hash = sha256(json(sort_keys,
compact)) of {"role","content"} rebuilt from the normal transcript rows.
That reconstructs the exact message list sent on each call.

Token numbers
-------------
* Totals per request (input = uncached + cache write + cache read, and output)
  are EXACT: they come from the API's `usage` that Claude Code saved.
* Previous assistant turns are MEASURED: their size is the exact output_tokens
  (and thinking_tokens) the API reported when they were generated.
* Everything else (header, system sections, each tool definition, CLAUDE.md,
  reminders, your prompt, tool results) is ESTIMATED with a local heuristic,
  then scaled so all parts add up to the exact total. Claude's tokenizer is not
  public, so a per-part exact split is impossible without calling the API.
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I leaves it out

from lens_session import Session
import lens_util
from lens_util import SYSTEM_STRIP_RE, filter_system_blocks


# --------------------------------------------------------------------------
# CLI (for scripting / testing): cc_token_lens.py --dump <file.jsonl> [n]
# --------------------------------------------------------------------------
def dump(path, n=None):
    s = Session(path)
    s.refresh()
    rids = list(s.requests)
    if not rids:
        print("no api-request records")
        return
    rid = rids[int(n) - 1] if n else rids[-1]
    req = s.requests[rid]
    segs = s.segments(rid)
    groups = defaultdict(float)
    for sg in segs:
        groups[sg.group] += sg.tokens
    print(f"request {rids.index(rid)+1}/{len(rids)} {req.ts} {req.source} total_in={req.total_in} "
          f"out={req.out} msgs={len(req.messages or [])} missing={req.missing}")
    print(f"cc_strip_proxy: {req.proxy if req.proxy else 'not stripped (direct, or nothing to remove)'}")
    system = (s.shape_for(req) or {}).get("system") or []
    if isinstance(system, str):
        system = [{"type": "text", "text": system}]
    texts = [b.get("text", "") if isinstance(b, dict) else str(b) for b in system]
    hits = [len(m.group(0)) for m in SYSTEM_STRIP_RE.finditer("".join(texts))]
    if lens_util.STRIP_SYSTEM and hits:
        after = filter_system_blocks(texts)
        print("  chars per block before -> after: " +
              ", ".join(f"{len(a)}->{len(b)}" for a, b in zip(texts, after)))
    print(f"strip {'ON' if lens_util.STRIP_SYSTEM else 'OFF'}: regex matched {len(hits)} time(s) in "
          f"{len(texts)} system blocks, {sum(hits):,} chars")
    if not hits:
        for anchor in ("IMPORTANT: Assist with authorized security testing",
                       "use a generic client name or ask the user."):
            where = [f"block {i} @{t.find(anchor)}/{len(t)}" for i, t in enumerate(texts) if anchor in t]
            print(f"  anchor {anchor[:40]!r}: {', '.join(where) or 'NOT FOUND'}")
    for g, v in sorted(groups.items(), key=lambda kv: -kv[1]):
        print(f"{v:10.0f}  {g}")
    print(f"{sum(groups.values()):10.0f}  TOTAL")


if __name__ == "__main__":
    if "--no-strip" in sys.argv:
        sys.argv.remove("--no-strip")
        lens_util.STRIP_SYSTEM = False
    if len(sys.argv) > 1 and sys.argv[1] == "--dump":
        dump(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        from lens_gui import run_gui  # tkinter only for the GUI: --dump works without it
        run_gui()
