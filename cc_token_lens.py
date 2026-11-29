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

import glob
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field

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


# --------------------------------------------------------------------------
# cc_strip_proxy: Claude Code writes each request to the transcript BEFORE the
# local proxy (~/.claude/scripts/cc_strip_proxy.py) removes the Environment
# message and the userEmail reminder. The proxy logs the response msg_id of
# every request it changed; for exactly those requests we re-apply the proxy's
# own strip_messages() so the lens shows what was really sent.
# --------------------------------------------------------------------------
PROXY_SCRIPT = os.path.expanduser("~/.claude/scripts/cc_strip_proxy.py")
PROXY_LOG = os.path.expanduser("~/.claude/cache/cc_strip_proxy/stripped.log")
_proxy = {"mod": None, "loaded": False, "sig": None, "ids": {}}


def _proxy_strip_fn():
    if not _proxy["loaded"]:
        _proxy["loaded"] = True
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("cc_strip_proxy", PROXY_SCRIPT)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _proxy["mod"] = mod
        except Exception:
            _proxy["mod"] = None
    return _proxy["mod"].strip_messages if _proxy["mod"] else None


def _proxy_strip_tools_fn():
    _proxy_strip_fn()  # loads the module
    return getattr(_proxy["mod"], "strip_tools", None) if _proxy["mod"] else None


def _proxy_strip_system_fn():
    _proxy_strip_fn()  # loads the module
    return getattr(_proxy["mod"], "strip_system", None) if _proxy["mod"] else None


def proxy_stats(msg_id):
    """{'env': n, 'email': n} if cc_strip_proxy changed the request that produced msg_id."""
    if not msg_id:
        return None
    try:
        st = os.stat(PROXY_LOG)
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    if sig != _proxy["sig"]:
        ids = {}
        with open(PROXY_LOG, errors="replace") as f:
            for line in f:
                p = line.split()
                if len(p) >= 3 and p[0].startswith("msg_"):
                    try:
                        ids[p[0]] = {k: int(v) for k, v in (x.split("=", 1) for x in p[1:])}
                    except ValueError:
                        continue
        _proxy["ids"], _proxy["sig"] = ids, sig
    return _proxy["ids"].get(msg_id)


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
    kind: str = "est"   # "est" | "measured"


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


class Session:
    def __init__(self, path: str):
        self.path = path
        self.offset = 0
        self.partial = b""
        self.shapes: dict = {}
        self.msgs: dict = {}          # hash -> wire message
        self.requests: "OrderedDict[str, Request]" = OrderedDict()
        self.asst_groups: "OrderedDict[str, list]" = OrderedDict()  # msg id -> rows
        self.asst_hashed: dict = {}   # msg id -> hash (last computed)
        self.usage_by_req: dict = {}
        self.respid_by_req: dict = {}
        self.usage_by_msgid: dict = {}
        self.tool_names: dict = {}    # tool_use_id -> name
        self.title = ""
        self.mtime = 0
        self._built: dict = {}
        self._run: list = []           # consecutive tool_result blocks (parallel tools)
        self._run_mid = None

    # ---- incremental load -------------------------------------------------
    def refresh(self) -> bool:
        try:
            st = os.stat(self.path)
        except OSError:
            return False
        if st.st_size < self.offset:  # rewritten
            self.__init__(self.path)
        if st.st_size == self.offset:
            return False
        with open(self.path, "rb") as fh:
            fh.seek(self.offset)
            data = fh.read()
        self.offset += len(data)
        self.mtime = st.st_mtime
        data = self.partial + data
        lines = data.split(b"\n")
        self.partial = lines.pop()
        touched_asst = set()
        for line in lines:
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            self._ingest(r, touched_asst)
        for mid in touched_asst:
            self._hash_assistant(mid)
        self._attach_usage()
        self._built.clear()
        return True

    def _ingest(self, r, touched_asst):
        t = r.get("type")
        if t == "api-request-shape":
            self.shapes[r.get("shapeHash")] = r.get("shape") or {}
        elif t == "api-request-blob":
            self.msgs[r.get("hash")] = r.get("message")
        elif t == "api-request":
            p = r.get("params") or {}
            self.requests[r["id"]] = Request(
                id=r["id"], ts=r.get("timestamp", ""), source=r.get("querySource", ""),
                model=p.get("model", ""), params=p, shape_hash=r.get("shapeHash"),
                base=r.get("base"), keep=r.get("keep") or 0, tail=r.get("tail") or [],
                thread=r.get("thread") or {})
        elif t == "assistant":
            m = r.get("message") or {}
            mid = m.get("id") or r.get("uuid")
            if mid != self._run_mid:
                self._run, self._run_mid = [], mid
            self.asst_groups.setdefault(mid, []).append(r)
            touched_asst.add(mid)
            ref = r.get("requestRef")
            if m.get("usage"):
                self.usage_by_msgid[mid] = m["usage"]
                if ref:
                    self.usage_by_req[ref] = m["usage"]
                    self.respid_by_req[ref] = mid
            for c in m.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    self.tool_names[c.get("id")] = c.get("name")
        elif t == "user":
            m = r.get("message") or {}
            if "role" in m and "content" in m:
                self.msgs[msg_hash(m["role"], m["content"])] = m
                if isinstance(m["content"], str):  # wire form wraps plain prompts in a text block
                    lst = [{"type": "text", "text": m["content"]}]
                    self.msgs[msg_hash(m["role"], lst)] = {"role": m["role"], "content": lst}
                c = m["content"]
                if isinstance(c, list) and c and all(isinstance(x, dict) and x.get("type") == "tool_result"
                                                     for x in c):
                    self._run = self._run + c
                    if len(self._run) > len(c):  # merged form, as sent on the wire
                        self.msgs[msg_hash("user", self._run)] = {"role": "user", "content": list(self._run)}
                else:
                    self._run = []
        elif t == "ai-title":
            self.title = r.get("aiTitle") or r.get("title") or self.title

    def _hash_assistant(self, mid):
        rows = self.asst_groups[mid]
        blocks = [c for r in rows for c in (r.get("message") or {}).get("content") or []]
        msg = {"role": "assistant", "content": blocks, "_msgid": mid}
        h = msg_hash("assistant", blocks)
        old = self.asst_hashed.get(mid)
        if old and old != h:
            self.msgs.pop(old, None)
        self.asst_hashed[mid] = h
        self.msgs[h] = msg

    def _attach_usage(self):
        for rid, req in self.requests.items():
            if rid in self.usage_by_req:
                req.usage = self.usage_by_req[rid]
                req.response_id = self.respid_by_req.get(rid)

    # ---- reconstruction ---------------------------------------------------
    def messages_for(self, rid):
        req = self.requests.get(rid)
        if req is None:
            return None
        if rid in self._built:
            return req.messages
        # build unbuilt ancestors first (iteratively, chains can be thousands long)
        chain, cur, seen = [], req, set()
        while cur is not None and cur.id not in self._built and cur.id not in seen:
            seen.add(cur.id)
            chain.append(cur)
            cur = self.requests.get(cur.base) if cur.base else None
        for r in reversed(chain):
            self._build_one(r)
        return req.messages

    def _build_one(self, req):
        msgs = []
        if req.base:
            base = self.requests.get(req.base)
            bm = base.messages if base is not None and req.base in self._built else None
            if bm is None:
                msgs = [{"role": "?", "content": f"[{req.keep} earlier messages from request "
                         f"{req.base} not in this file]", "_missing": True}] if req.keep else []
            else:
                msgs = list(bm[:req.keep])
        missing = 0
        for h in req.tail:
            m = self.msgs.get(h)
            if m is None:
                missing += 1
                m = {"role": "?", "content": f"[message {h[:12]} not found in transcript]",
                     "_missing": True}
            msgs.append(m)
        req.messages = msgs
        req.missing = missing
        self._built[req.id] = True

    def shape_for(self, req):
        s = self.shapes.get(req.shape_hash)
        if s is None and req.shape_hash:
            s = find_shape_elsewhere(os.path.dirname(self.path), req.shape_hash)
            if s is not None:
                self.shapes[req.shape_hash] = s
        return s

    # ---- segmentation -----------------------------------------------------
    def segments(self, rid):
        req = self.requests[rid]
        segs: list[Segment] = []
        shape = self.shape_for(req) or {}
        system = shape.get("system")
        req.proxy = proxy_stats(req.response_id)
        sfn = _proxy_strip_system_fn() if req.proxy and req.proxy.get("identity") else None
        if sfn and system is not None:  # proxy swapped the identity line -> show it as sent
            system, _ = sfn(system)
        if system is None:
            segs.append(Segment("Missing", "System prompt + tools", "[shape not found]"))
        else:
            if isinstance(system, str):
                system = [{"type": "text", "text": system}]
            texts = filter_system_blocks(
                [b.get("text", "") if isinstance(b, dict) else str(b) for b in system])
            for i, txt in enumerate(texts):
                if not txt.strip():
                    continue
                if i == 0 and len(txt) < 400:
                    segs.append(Segment("Header", "System block 0 (identity header)", txt))
                    continue
                for title, part in split_headings(txt):
                    segs.append(Segment("System prompt", f"Block {i}: {title}", part))
        tools = shape.get("tools") or []
        tfn = _proxy_strip_tools_fn() if req.proxy and ("tools" in req.proxy or "text" in req.proxy) else None
        if tfn:  # logged by a proxy that also rewrites tools -> show them as sent
            tools, _ = tfn(tools)
        for tool in tools:
            name = tool.get("name", "?")
            txt = json.dumps(tool, ensure_ascii=False, indent=1)
            if tool.get("defer_loading"):
                s = Segment("Tool definitions (deferred, not loaded)", name, txt)
                s.est = 0.0
                s.kind = "deferred"
                segs.append(s)
            else:
                segs.append(Segment(f"Tool definition: {name}", f"{name} (definition)", txt))
        msgs = self.messages_for(rid) or []
        fn =_proxy_strip_fn() if req.proxy else None
        if fn:  # same function, same inputs as the proxy -> same messages as on the wire
            msgs, _ = fn(msgs, keep_email=not req.proxy.get("email"))
        for idx, m in enumerate(msgs):
            segs.extend(self._msg_segments(idx, m))
        for s in segs:
            if s.kind == "est" and not s.est:
                s.est = estimate_tokens(s.text)
        attribute(segs, req.total_in)
        return segs

    def _msg_segments(self, idx, m):
        role = m.get("role", "?")
        content = m.get("content")
        out = []
        tag = f"#{idx} {role}"
        if m.get("_missing"):
            return [Segment("Missing", f"{tag}: not reconstructable", str(content))]
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        if role == "assistant":
            mid = m.get("_msgid")
            u = self.usage_by_msgid.get(mid) or {}
            out_tok = u.get("output_tokens")
            think_tok = ((u.get("output_tokens_details") or {}).get("thinking_tokens"))
            parts = []
            for c in content or []:
                ct = c.get("type")
                if ct == "thinking":
                    parts.append(Segment("Assistant thinking (earlier turns)", f"{tag} thinking",
                                         c.get("thinking") or "[thinking content is encrypted; "
                                         "only its signature is stored locally]"))
                    parts[-1].is_thinking = True
                elif ct == "redacted_thinking":
                    parts.append(Segment("Assistant thinking (earlier turns)", f"{tag} redacted thinking",
                                         "[redacted thinking]"))
                    parts[-1].is_thinking = True
                elif ct == "text":
                    parts.append(Segment("Assistant text (earlier turns)", f"{tag} text", c.get("text", "")))
                elif ct == "tool_use":
                    nm = c.get("name", "?")
                    parts.append(Segment(f"Tool call: {nm}", f"{tag} call {nm}",
                                         json.dumps(c.get("input"), ensure_ascii=False, indent=1)))
                else:
                    parts.append(Segment("Assistant other", f"{tag} {ct}",
                                         json.dumps(c, ensure_ascii=False)[:20000]))
            for p in parts:
                p.est = estimate_tokens(p.text)
            if out_tok:
                thinking = [p for p in parts if getattr(p, "is_thinking", False)]
                rest = [p for p in parts if not getattr(p, "is_thinking", False)]
                t_total = think_tok if think_tok is not None else (0 if not thinking else None)
                if t_total is None:  # split unknown: proportional
                    spread(parts, out_tok)
                else:
                    if thinking:
                        spread(thinking, t_total, equal=True)
                    spread(rest, max(0, out_tok - t_total))
                for p in parts:
                    p.kind = "measured"
            return parts
        for c in content or []:
            ct = c.get("type") if isinstance(c, dict) else "text"
            if ct == "text":
                out.extend(classify_user_text(role, tag, c.get("text", "")))
            elif ct == "tool_result":
                nm = self.tool_names.get(c.get("tool_use_id"), "?")
                out.append(Segment(f"Tool result: {nm}", f"{tag} result of {nm}",
                                   flatten_content(c.get("content"))))
            elif ct == "image":
                s = Segment("Images", f"{tag} image", "[image]")
                s.est = 1500
                out.append(s)
            elif ct == "document":
                out.append(Segment("Documents", f"{tag} document", flatten_content(c)))
            else:
                out.append(Segment(f"Other ({ct})", f"{tag} {ct}", json.dumps(c, ensure_ascii=False)))
        return out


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


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
def run_gui():
    import tkinter as tk
    from tkinter import ttk, font as tkfont

    root = tk.Tk()
    root.title("cc-token-lens — Claude Code request inspector (offline)")
    root.geometry("1600x950")
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    mono = tkfont.Font(family="DejaVu Sans Mono", size=10)

    state = {"session": None, "rid": None, "files": [], "segs": [], "sessions": {}}

    # ---- layout ------------------------------------------------------------
    outer = ttk.PanedWindow(root, orient="horizontal")
    outer.pack(fill="both", expand=True)

    # left: sessions
    left = ttk.Frame(outer)
    outer.add(left, weight=1)
    sf = ttk.Frame(left)
    sf.pack(fill="x")
    ttk.Label(sf, text="Filter:").pack(side="left")
    filt = tk.StringVar()
    ttk.Entry(sf, textvariable=filt).pack(side="left", fill="x", expand=True)
    show_sub = tk.BooleanVar(value=False)
    ttk.Checkbutton(sf, text="subagents", variable=show_sub, command=lambda: fill_sessions()).pack(side="left")
    stree = ttk.Treeview(left, columns=("when", "size", "title"), show="headings", selectmode="browse")
    for c, w, t in (("when", 120, "Modified"), ("size", 70, "Size"), ("title", 330, "Session")):
        stree.heading(c, text=t)
        stree.column(c, width=w, stretch=(c == "title"))
    ssb = ttk.Scrollbar(left, command=stree.yview)
    stree.configure(yscrollcommand=ssb.set)
    ssb.pack(side="right", fill="y")
    stree.pack(fill="both", expand=True)

    # middle: requests
    mid = ttk.Frame(outer)
    outer.add(mid, weight=1)
    rtree = ttk.Treeview(mid, columns=("n", "time", "src", "in", "cr", "cw", "unc", "out"),
                         show="headings", selectmode="browse")
    for c, w, t in (("n", 40, "#"), ("time", 70, "Time"), ("src", 150, "Source"), ("in", 80, "Input"),
                    ("cr", 75, "Cache rd"), ("cw", 70, "Cache wr"), ("unc", 55, "Uncached"),
                    ("out", 60, "Output")):
        rtree.heading(c, text=t)
        rtree.column(c, width=w, anchor="e" if c not in ("src", "time") else "w", stretch=(c == "src"))
    rsb = ttk.Scrollbar(mid, command=rtree.yview)
    rtree.configure(yscrollcommand=rsb.set)
    rsb.pack(side="right", fill="y")
    rtree.pack(fill="both", expand=True)

    # right: breakdown + content
    right = ttk.PanedWindow(outer, orient="vertical")
    outer.add(right, weight=3)
    top = ttk.Frame(right)
    right.add(top, weight=2)
    summary = tk.Text(top, height=7, wrap="word", font=("DejaVu Sans", 10), relief="flat",
                      background="#f4f4f4")
    summary.pack(fill="x")
    btree = ttk.Treeview(top, columns=("tok", "pct", "bar", "src"), show="tree headings")
    btree.heading("#0", text="Where the input tokens went")
    btree.column("#0", width=420)
    for c, w, t in (("tok", 90, "Tokens"), ("pct", 60, "%"), ("bar", 220, ""), ("src", 90, "Basis")):
        btree.heading(c, text=t)
        btree.column(c, width=w, anchor="e" if c in ("tok", "pct") else "w", stretch=(c == "bar"))
    bsb = ttk.Scrollbar(top, command=btree.yview)
    btree.configure(yscrollcommand=bsb.set)
    bsb.pack(side="right", fill="y")
    btree.pack(fill="both", expand=True)

    bottom = ttk.Frame(right)
    right.add(bottom, weight=3)
    bar = ttk.Frame(bottom)
    bar.pack(fill="x")
    ttk.Label(bar, text="Exact content sent in this request (click a row above to jump):").pack(side="left")
    find_var = tk.StringVar()
    ttk.Button(bar, text="Copy all", command=lambda: (root.clipboard_clear(),
                                                      root.clipboard_append(content.get("1.0", "end")))).pack(side="right")
    fe = ttk.Entry(bar, textvariable=find_var, width=24)
    fe.pack(side="right")
    ttk.Label(bar, text="Find:").pack(side="right")
    strip_var = tk.BooleanVar(value=STRIP_SYSTEM)

    def on_strip_toggle():
        global STRIP_SYSTEM
        STRIP_SYSTEM = strip_var.get()
        if state["session"] is not None and state["rid"]:
            show_request(state["rid"])

    ttk.Checkbutton(bar, text="Strip system regex", variable=strip_var,
                    command=on_strip_toggle).pack(side="right", padx=8)
    content = tk.Text(bottom, wrap="word", font=mono, undo=False)
    csb = ttk.Scrollbar(bottom, command=content.yview)
    content.configure(yscrollcommand=csb.set)
    csb.pack(side="right", fill="y")
    content.pack(fill="both", expand=True)
    content.tag_configure("hdr", background="#24364d", foreground="white",
                          font=(mono.actual("family"), 10, "bold"), spacing1=6)
    content.tag_configure("hit", background="yellow")

    status = ttk.Label(root, text="", anchor="w")
    status.pack(fill="x")

    # ---- session list --------------------------------------------------------
    titles = {}

    def fill_sessions():
        stree.delete(*stree.get_children())
        q = filt.get().lower()
        n = 0
        for mt, size, f, sub in state["files"]:
            if sub and not show_sub.get():
                continue
            proj = os.path.basename(os.path.dirname(f if not sub else os.path.dirname(os.path.dirname(f))))
            t = titles.get(f, "")
            label = f"{'↳ ' if sub else ''}{t or os.path.basename(f)[:13]}  [{proj}]"
            if q and q not in label.lower() and q not in f.lower():
                continue
            stree.insert("", "end", iid=f, values=(time.strftime("%m-%d %H:%M", time.localtime(mt)),
                                                   f"{size/1024:.0f}K", label))
            n += 1
            if n >= 1500:
                break
        status.config(text=f"{len(state['files'])} transcript files • 0 tokens used, everything is read locally")

    def load_titles():
        for mt, size, f, sub in state["files"][:400]:
            if f not in titles:
                titles[f] = quick_title(f)
        root.after(0, fill_sessions)

    def rescan():
        state["files"] = list_session_files()
        fill_sessions()
        threading.Thread(target=load_titles, daemon=True).start()

    filt.trace_add("write", lambda *a: fill_sessions())

    # ---- requests ------------------------------------------------------------
    def open_session(path):
        s = state["sessions"].get(path)
        if s is None:
            s = Session(path)
            state["sessions"][path] = s
        s.refresh()
        state["session"] = s
        fill_requests()

    def fill_requests(keep_sel=False):
        s = state["session"]
        sel = rtree.selection()
        rtree.delete(*rtree.get_children())
        if s is None:
            return
        tin = tout = 0
        tcr = tcw = tunc = 0
        for i, (rid, r) in enumerate(s.requests.items(), 1):
            u = r.usage or {}
            tin += r.total_in
            tout += r.out
            tcr += u.get("cache_read_input_tokens") or 0
            tcw += u.get("cache_creation_input_tokens") or 0
            tunc += u.get("input_tokens") or 0
            rtree.insert("", "end", iid=rid, values=(
                i, r.ts[11:19], r.source.split(":")[0] + (f" ({r.model})" if r.model else ""),
                fmt(r.total_in) if r.usage else "?", fmt(u.get("cache_read_input_tokens") or 0),
                fmt(u.get("cache_creation_input_tokens") or 0), fmt(u.get("input_tokens") or 0),
                fmt(r.out) if r.usage else "?"))
        rtree.insert("", 0, iid="__ALL__", values=("Σ", "", f"ALL {len(s.requests)} requests",
                                                   fmt(tin), fmt(tcr), fmt(tcw), fmt(tunc), fmt(tout)))
        if not s.requests:
            show_message(f"No api-request records in this transcript.\n\n{s.path}\n\nOnly sessions "
                         "from Claude Code versions that log request shapes can be inspected.")
            return
        if keep_sel and sel and rtree.exists(sel[0]):
            rtree.selection_set(sel[0])
            rtree.see(sel[0])
        else:
            last = list(s.requests)[-1]
            rtree.selection_set(last)
            rtree.see(last)

    def show_message(msg):
        btree.delete(*btree.get_children())
        summary.delete("1.0", "end")
        content.delete("1.0", "end")
        content.insert("end", msg)

    # ---- breakdown -----------------------------------------------------------
    def show_request(rid):
        s = state["session"]
        state["rid"] = rid
        btree.delete(*btree.get_children())
        summary.delete("1.0", "end")
        content.delete("1.0", "end")
        if rid == "__ALL__":
            groups = defaultdict(float)
            items = defaultdict(lambda: defaultdict(float))
            total = out = 0
            for r in s.requests.values():
                for sg in s.segments(r.id):
                    groups[sg.group] += sg.tokens
                    key = re.sub(r"^#\d+ ", "", sg.label)
                    items[sg.group][key] += sg.tokens
                total += r.total_in
                out += r.out
            fill_breakdown(groups, items, total, None)
            write_summary(groups, total, out, None, all_mode=True)
            last = list(s.requests)[-1]
            segs = s.segments(last)
            write_content(segs, s.requests[last], note="(showing content of the LAST request; Σ row "
                          "sums every request — the same CLAUDE.md/tools are re-sent each time, mostly "
                          "from cache)\n\n")
            return
        req = s.requests[rid]
        segs = s.segments(rid)
        groups = defaultdict(float)
        items = defaultdict(lambda: defaultdict(float))
        for sg in segs:
            groups[sg.group] += sg.tokens
            items[sg.group][sg.label] += sg.tokens
        fill_breakdown(groups, items, req.total_in, segs)
        write_summary(groups, req.total_in, req.out, req)
        write_content(segs, req)

    def fill_breakdown(groups, items, total, segs):
        denom = total or sum(groups.values()) or 1
        kinds = defaultdict(set)
        for sg in segs or []:
            kinds[sg.group].add(sg.kind)
        for g, v in sorted(groups.items(), key=lambda kv: -kv[1]):
            basis = "measured" if kinds.get(g) == {"measured"} else ("deferred" if kinds.get(g) == {"deferred"} else "≈ estimate")
            gid = btree.insert("", "end", text=g, values=(fmt(v), f"{100*v/denom:.1f}",
                                                          "█" * int(40 * v / denom), basis))
            for lab, tv in sorted(items[g].items(), key=lambda kv: -kv[1]):
                btree.insert(gid, "end", iid=f"{gid}|{lab}", text=lab,
                             values=(fmt(tv), f"{100*tv/denom:.1f}", "▏" + "▇" * int(40 * tv / denom), ""))

    def write_summary(groups, total, out, req, all_mode=False):
        top = sorted(groups.items(), key=lambda kv: -kv[1])
        if all_mode:
            head = (f"Whole session: {fmt(total)} input tokens across {len(state['session'].requests)} API calls "
                    f"+ {fmt(out)} output tokens.\n")
        else:
            u = req.usage or {}
            head = (f"This API call: {fmt(total)} input tokens (EXACT, from API usage: "
                    f"{fmt(u.get('cache_read_input_tokens') or 0)} cache read + "
                    f"{fmt(u.get('cache_creation_input_tokens') or 0)} cache write + "
                    f"{fmt(u.get('input_tokens') or 0)} uncached) → {fmt(out)} output tokens. "
                    f"Model {req.model}, source {req.source}.\n")
            if not req.usage:
                head = "No usage recorded for this call (aborted / side query); numbers below are raw estimates.\n"
            if req.missing:
                head += f"⚠ {req.missing} message(s) could not be reconstructed.\n"
            if req.proxy:
                head += (f"Sent via cc_strip_proxy, shown as sent: removed {req.proxy.get('env', 0)} "
                         f"Environment message(s), {req.proxy.get('email', 0)} userEmail reminder(s), "
                         f"{req.proxy.get('tools', 0)} tool definition(s), and reworded "
                         f"{req.proxy.get('text', 0)} tool text(s) and "
                         f"{req.proxy.get('identity', 0)} identity line(s).\n")
        parts = [f"{fmt(v)} on {g}" for g, v in top[:8]]
        body = ("Your session spends " if all_mode else "This request spends ") + ", ".join(parts)
        if len(top) > 8:
            body += f", {fmt(sum(v for _, v in top[8:]))} on {len(top)-8} other things"
        body += f" — in total {fmt(sum(groups.values()))} tokens.\n"
        note = ("Totals are exact. Earlier assistant turns use the exact output_tokens the API reported for them. "
                "Other parts are a local estimate scaled to the exact total (Claude's tokenizer isn't public).")
        summary.insert("end", head, ("b",))
        summary.insert("end", body)
        summary.insert("end", note, ("dim",))
        summary.tag_configure("b", font=("DejaVu Sans", 10, "bold"))
        summary.tag_configure("dim", foreground="#666")

    def write_content(segs, req, note=""):
        content.configure(state="normal")
        if note:
            content.insert("end", note)
        cur_group = None
        sec = 0
        content.insert("end", f" ━━ API PARAMS ━━ {json.dumps(req.params, ensure_ascii=False)}\n", ("hdr",))
        for sg in segs:
            if sg.label.startswith("#") or sg.group != cur_group:
                pass
            sec += 1
            mark = f"seg{sec}"
            content.mark_set(mark, "end-1c")
            content.mark_gravity(mark, "left")
            sg._mark = mark
            basis = {"measured": "measured", "deferred": "deferred, not in context"}.get(sg.kind, "≈")
            content.insert("end", f" ━━ [{sg.group}] {sg.label} — {fmt(sg.tokens)} tok ({basis}) ━━\n", ("hdr",))
            content.insert("end", sg.text if sg.text.endswith("\n") else sg.text + "\n")
        state["segs"] = segs

    def on_break_select(_e):
        sel = btree.selection()
        if not sel or not state["segs"]:
            return
        iid = sel[0]
        if "|" in iid:
            gid, lab = iid.split("|", 1)
            grp = btree.item(gid, "text")
        else:
            grp, lab = btree.item(iid, "text"), None
        for sg in state["segs"]:
            if sg.group == grp and (lab is None or sg.label == lab or re.sub(r"^#\d+ ", "", sg.label) == lab):
                m = getattr(sg, "_mark", None)
                if m:
                    content.see("end")
                    content.see(m)
                return

    def do_find(*_):
        content.tag_remove("hit", "1.0", "end")
        q = find_var.get()
        if not q:
            return
        start = content.index("insert")
        idx = content.search(q, start + "+1c", nocase=True) or content.search(q, "1.0", nocase=True)
        if idx:
            end = f"{idx}+{len(q)}c"
            content.tag_add("hit", idx, end)
            content.mark_set("insert", idx)
            content.see(idx)

    fe.bind("<Return>", do_find)

    stree.bind("<<TreeviewSelect>>", lambda e: stree.selection() and open_session(stree.selection()[0]))
    rtree.bind("<<TreeviewSelect>>", lambda e: rtree.selection() and show_request(rtree.selection()[0]))
    btree.bind("<<TreeviewSelect>>", on_break_select)

    # ---- live refresh ----------------------------------------------------------
    def tick():
        s = state["session"]
        if s is not None:
            try:
                changed = s.refresh()
            except Exception as ex:  # keep GUI alive
                changed = False
                status.config(text=f"refresh error: {ex}")
            if changed:
                was_last = state["rid"] in (None, list(s.requests)[-1] if s.requests else None)
                fill_requests(keep_sel=not was_last)
        root.after(2000, tick)

    def rescan_tick():
        rescan_keep = stree.selection()
        state["files"] = list_session_files()
        fill_sessions()
        if rescan_keep and stree.exists(rescan_keep[0]):
            stree.selection_set(rescan_keep[0])
        root.after(30000, rescan_tick)

    rescan()
    root.after(2000, tick)
    root.after(30000, rescan_tick)
    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
        p = os.path.abspath(sys.argv[1])
        if stree.exists(p):
            stree.selection_set(p)
            stree.see(p)
        else:
            open_session(p)
    elif stree.get_children():
        first = stree.get_children()[0]
        stree.selection_set(first)
    root.mainloop()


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
    if STRIP_SYSTEM and hits:
        after = filter_system_blocks(texts)
        print("  chars per block before -> after: " +
              ", ".join(f"{len(a)}->{len(b)}" for a, b in zip(texts, after)))
    print(f"strip {'ON' if STRIP_SYSTEM else 'OFF'}: regex matched {len(hits)} time(s) in "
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
        STRIP_SYSTEM = False
    if len(sys.argv) > 1 and sys.argv[1] == "--dump":
        dump(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        run_gui()
