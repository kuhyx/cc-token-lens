"""cc-token-lens Tk UI: request list, breakdown tree, content pane."""
from __future__ import annotations

import json
import re
from collections import defaultdict

from lens_util import fmt

# breakdown tree's basis column for a group whose segments are all one kind
GROUP_BASIS = {"measured": "measured", "deferred": "sent, not in context",
               "overhead": "API overhead, measured once"}


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

class ViewMixin:
    """Request list, breakdown tree and content pane of LensApp."""

    def fill_requests(self, keep_sel=False):
        s = self.state["session"]
        sel = self.rtree.selection()
        self.rtree.delete(*self.rtree.get_children())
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
            self.rtree.insert("", "end", iid=rid, values=(
                i, r.ts[11:19], r.source.split(":")[0] + (f" ({r.model})" if r.model else ""),
                fmt(r.total_in) if r.usage else "?", fmt(u.get("cache_read_input_tokens") or 0),
                fmt(u.get("cache_creation_input_tokens") or 0), fmt(u.get("input_tokens") or 0),
                fmt(r.out) if r.usage else "?"))
        self.rtree.insert("", 0, iid="__ALL__", values=("Σ", "", f"ALL {len(s.requests)} requests",
                                                   fmt(tin), fmt(tcr), fmt(tcw), fmt(tunc), fmt(tout)))
        if not s.requests:
            self.show_message(f"No api-request records in this transcript.\n\n{s.path}\n\nOnly sessions "
                         "from Claude Code versions that log request shapes can be inspected.")
            return
        if keep_sel and sel and self.rtree.exists(sel[0]):
            self.rtree.selection_set(sel[0])
            self.rtree.see(sel[0])
        else:
            last = list(s.requests)[-1]
            self.rtree.selection_set(last)
            self.rtree.see(last)

    def show_message(self, msg):
        self.btree.delete(*self.btree.get_children())
        self.summary.delete("1.0", "end")
        self.content.delete("1.0", "end")
        self.content.insert("end", msg)

    # ---- breakdown -----------------------------------------------------------
    def show_request(self, rid):
        s = self.state["session"]
        self.state["rid"] = rid
        self.btree.delete(*self.btree.get_children())
        self.summary.delete("1.0", "end")
        self.content.delete("1.0", "end")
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
            self.fill_breakdown(groups, items, total, None)
            self.write_summary(groups, total, out, None, all_mode=True)
            last = list(s.requests)[-1]
            segs = s.segments(last)
            self.write_content(segs, s.requests[last], note="(showing content of the LAST request; Σ row "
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
        self.fill_breakdown(groups, items, req.total_in, segs)
        self.write_summary(groups, req.total_in, req.out, req)
        self.write_content(segs, req)

    def fill_breakdown(self, groups, items, total, segs):
        denom = total or sum(groups.values()) or 1
        kinds = defaultdict(set)
        for sg in segs or []:
            kinds[sg.group].add(sg.kind)
        for g, v in sorted(groups.items(), key=lambda kv: -kv[1]):
            only = next(iter(kinds[g])) if len(kinds.get(g) or ()) == 1 else None
            basis = GROUP_BASIS.get(only, "≈ estimate")
            gid = self.btree.insert("", "end", text=g, values=(fmt(v), f"{100*v/denom:.1f}",
                                                          "█" * int(40 * v / denom), basis))
            for lab, tv in sorted(items[g].items(), key=lambda kv: -kv[1]):
                self.btree.insert(gid, "end", iid=f"{gid}|{lab}", text=lab,
                             values=(fmt(tv), f"{100*tv/denom:.1f}", "▏" + "▇" * int(40 * tv / denom), ""))

    def write_summary(self, groups, total, out, req, all_mode=False):
        top = sorted(groups.items(), key=lambda kv: -kv[1])
        if all_mode:
            head = (f"Whole session: {fmt(total)} input tokens across {len(self.state['session'].requests)} API calls "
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
        self.summary.insert("end", head, ("b",))
        self.summary.insert("end", body)
        self.summary.insert("end", note, ("dim",))
        self.summary.tag_configure("b", font=("DejaVu Sans", 10, "bold"))
        self.summary.tag_configure("dim", foreground="#666")

    def write_content(self, segs, req, note=""):
        self.content.configure(state="normal")
        if note:
            self.content.insert("end", note)
        cur_group = None
        sec = 0
        self.content.insert("end", f" ━━ API PARAMS ━━ {json.dumps(req.params, ensure_ascii=False)}\n", ("hdr",))
        for sg in segs:
            if sg.label.startswith("#") or sg.group != cur_group:
                pass
            sec += 1
            mark = f"seg{sec}"
            self.content.mark_set(mark, "end-1c")
            self.content.mark_gravity(mark, "left")
            sg._mark = mark
            basis = {"measured": "measured", "deferred": "deferred: sent, not in context (0 tokens)",
                     "overhead": "added by the API, measured once"}.get(sg.kind, "≈")
            self.content.insert("end", f" ━━ [{sg.group}] {sg.label} — {fmt(sg.tokens)} tok ({basis}) ━━\n", ("hdr",))
            self.content.insert("end", sg.text if sg.text.endswith("\n") else sg.text + "\n")
        self.state["segs"] = segs

    def on_break_select(self, _e):
        sel = self.btree.selection()
        if not sel or not self.state["segs"]:
            return
        iid = sel[0]
        if "|" in iid:
            gid, lab = iid.split("|", 1)
            grp = self.btree.item(gid, "text")
        else:
            grp, lab = self.btree.item(iid, "text"), None
        for sg in self.state["segs"]:
            if sg.group == grp and (lab is None or sg.label == lab or re.sub(r"^#\d+ ", "", sg.label) == lab):
                m = getattr(sg, "_mark", None)
                if m:
                    self.content.see("end")
                    self.content.see(m)
                return

    def do_find(self, *_):
        self.content.tag_remove("hit", "1.0", "end")
        q = self.find_var.get()
        if not q:
            return
        start = self.content.index("insert")
        idx = self.content.search(q, start + "+1c", nocase=True) or self.content.search(q, "1.0", nocase=True)
        if idx:
            end = f"{idx}+{len(q)}c"
            self.content.tag_add("hit", idx, end)
            self.content.mark_set("insert", idx)
            self.content.see(idx)
