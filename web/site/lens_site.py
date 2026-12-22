"""The browser version's glue: the desktop lens's own view code, drawn into plain data.

Runs in Pyodide inside worker.js. The Tk widgets of lens_gui_view.ViewMixin are replaced by
recorders, so requests, parts and the summary text are exactly what the desktop lens shows.
"""
from __future__ import annotations

import json
import os

import lens_segments
import lens_util
from lens_gui_view import ViewMixin
from lens_session import Session


class Tree:
    """Records the rows a ttk.Treeview would show."""

    def __init__(self):
        self.rows: list = []

    def insert(self, parent, index, iid=None, text="", values=()):
        row = {"id": iid if iid is not None else f"row{len(self.rows)}", "parent": parent,
               "text": text, "values": [str(v) for v in values]}
        if index == 0:
            self.rows.insert(0, row)
        else:
            self.rows.append(row)
        return row["id"]

    def delete(self, *_ids):
        self.rows = []

    def get_children(self):
        return [r["id"] for r in self.rows]

    def exists(self, iid):
        return any(r["id"] == iid for r in self.rows)

    def selection(self):
        return ()

    def selection_set(self, _iid):
        pass

    def see(self, _iid):
        pass


class Text:
    """Records the (text, tag) pieces a tk.Text would show."""

    def __init__(self):
        self.pieces: list = []

    def insert(self, _index, text, tags=()):
        self.pieces.append((text, tags[0] if tags else ""))

    def delete(self, *_a):
        self.pieces = []

    def _ignore(self, *_a, **_k):
        pass

    configure = tag_configure = mark_set = mark_gravity = _ignore


class View(ViewMixin):
    def __init__(self, session):
        self.state = {"session": session, "rid": None, "segs": None}
        self.rtree, self.btree = Tree(), Tree()
        self.summary, self.content = Text(), Text()

    def write_content(self, segs, req, note=""):
        """The page asks for one part's text at a time, so only keep the parts."""
        self.state["segs"] = segs
        self.content.insert("end", note)


_view: View | None = None


def title(path: str) -> str:
    return lens_util.quick_title(path)


def open_log(path: str) -> str:
    """Load one transcript; return the shape hashes it needs from other files."""
    global _view
    lens_segments._shape_cache.clear()
    s = Session(path)
    s.refresh()
    _view = View(s)
    return json.dumps(sorted({r.shape_hash for r in s.requests.values()
                              if r.shape_hash and r.shape_hash not in s.shapes}))


def requests() -> str:
    _view.rtree.delete()
    if _view.state["session"].requests:
        _view.fill_requests()
    return json.dumps(_view.rtree.rows)


def breakdown(rid: str, strip: bool) -> str:
    lens_util.STRIP_SYSTEM = bool(strip)
    _view.state["rid"] = rid
    _view.show_request(rid)
    note = "".join(t for t, _ in _view.content.pieces).strip()
    return json.dumps({
        "rows": _view.btree.rows,
        "summary": _view.summary.pieces,
        "note": note,
        "params": _view.state["session"].requests[rid].params if rid in _view.state["session"].requests else None,
        "parts": [{"group": p.group, "label": p.label, "tokens": p.tokens, "kind": p.kind}
                  for p in _view.state["segs"]],
    })


def part_text(i: int) -> str:
    return _view.state["segs"][i].text


def forget(directory: str) -> None:
    """Drop the files of the last opened log from the in-memory file system."""
    for root, dirs, files in os.walk(directory, topdown=False):
        for f in files:
            os.remove(os.path.join(root, f))
        for d in dirs:
            os.rmdir(os.path.join(root, d))
