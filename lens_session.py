"""cc-token-lens: one transcript (.jsonl) rebuilt into the API requests it produced."""
from __future__ import annotations

import json
import os
from collections import OrderedDict

from lens_breakdown import SegmentsMixin
from lens_segments import Request, find_shape_elsewhere
from lens_util import msg_hash


class Session(SegmentsMixin):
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
