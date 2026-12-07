"""cc-token-lens: Session.segments() -- one request split into the parts the breakdown shows."""
from __future__ import annotations

import json

from lens_proxy import _proxy_defer_fn, _proxy_strip_fn, _proxy_strip_system_fn, _proxy_strip_tools_fn, proxy_stats
from lens_segments import DEFER_OVERHEAD, Segment, attribute, classify_user_text, flatten_content, split_headings, spread
from lens_util import estimate_tokens, filter_system_blocks


class SegmentsMixin:
    """Session.segments(): split one request into the parts the breakdown shows."""

    # ---- segmentation -----------------------------------------------------
    def wire_body(self, rid):
        """(system, tools, messages) of request rid as they left the machine: the transcript's
        copy, with cc_strip_proxy's changes re-applied when its log says it changed this request.
        system is None when the request's shape isn't in the transcript."""
        req = self.requests[rid]
        shape = self.shape_for(req) or {}
        system = shape.get("system")
        req.proxy = proxy_stats(req.response_id)
        sfn = _proxy_strip_system_fn() if req.proxy and (req.proxy.get("identity") or req.proxy.get("wrapper")) else None
        if sfn and system is not None:  # proxy swapped the identity line / took out the wrapper's mark
            system, _ = sfn(system)
        tools = shape.get("tools") or []
        # a proxy that logs "lists" also cut the skills/agent lists of tools the request lacked
        names = {t.get("name") for t in tools} if req.proxy and "lists" in req.proxy else None
        tfn = _proxy_strip_tools_fn() if req.proxy and ("tools" in req.proxy or "text" in req.proxy) else None
        if tfn:  # logged by a proxy that also rewrites tools -> show them as sent
            tools, _ = tfn(tools)
        msgs = self.messages_for(rid) or []
        fn = _proxy_strip_fn() if req.proxy else None
        if fn:  # same function, same inputs as the proxy -> same messages as on the wire
            msgs, _ = fn(msgs, keep_email=not req.proxy.get("email"), tool_names=names)
        dfn = _proxy_defer_fn() if req.proxy and "defer" in req.proxy else None
        if dfn and tools:  # logged by a proxy that defers tools -> same step, same inputs
            tools, msgs, _ = dfn(tools, msgs, req.proxy.get("wrapper"))
        return system, tools, msgs

    def segments(self, rid):
        req = self.requests[rid]
        segs: list[Segment] = []
        system, tools, msgs = self.wire_body(rid)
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
        for tool in tools:
            name = tool.get("name", "?")
            txt = json.dumps(tool, ensure_ascii=False, indent=1)
            if tool.get("defer_loading"):
                s = Segment("Tool definitions (deferred: sent, not in context)", name, txt)
                s.est = 0.0
                s.kind = "deferred"
                segs.append(s)
            else:
                segs.append(Segment(f"Tool definition: {name}", f"{name} (definition)", txt))
        deferred = [t.get("name", "?") for t in tools if t.get("defer_loading")]
        if deferred:  # the API's own block: kept like a measured part, not scaled
            s = Segment("Deferred-loading overhead (added by the API)", "flat overhead",
                        "Not in the request body: the API adds this while at least one tool has "
                        f"defer_loading: true ({', '.join(deferred)}).\n"
                        f"{DEFER_OVERHEAD} tokens, measured with count_tokens on 2026-11-29; the same "
                        "whatever tools are deferred and however many. The deferred definitions "
                        "themselves cost 0.")
            s.measured = float(DEFER_OVERHEAD)
            s.kind = "overhead"
            segs.append(s)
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
