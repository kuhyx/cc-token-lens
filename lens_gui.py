"""cc-token-lens Tk UI: the window, the session list, live refresh."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, font as tkfont

from lens_gui_view import ViewMixin
from lens_session import Session
import lens_util
from lens_util import list_session_files, quick_title


class LensApp(ViewMixin):
    """The Tk window: sessions (left), requests (middle), breakdown + content (right)."""

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("cc-token-lens")
        self.root.geometry("1600x950")
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        mono = tkfont.Font(family="DejaVu Sans Mono", size=10)

        self.state = {"session": None, "rid": None, "files": [], "segs": [], "sessions": {}}

        # ---- layout ------------------------------------------------------------
        outer = ttk.PanedWindow(self.root, orient="horizontal")
        outer.pack(fill="both", expand=True)

        # left: sessions
        left = ttk.Frame(outer)
        outer.add(left, weight=1)
        sf = ttk.Frame(left)
        sf.pack(fill="x")
        ttk.Label(sf, text="⌕ Filter ").pack(side="left")
        self.filt = tk.StringVar()
        ttk.Entry(sf, textvariable=self.filt).pack(side="left", fill="x", expand=True)
        self.show_sub = tk.BooleanVar(value=False)
        ttk.Checkbutton(sf, text="↳ Subagents", variable=self.show_sub, command=lambda: self.fill_sessions()).pack(side="left")
        self.stree = ttk.Treeview(left, columns=("when", "size", "title"), show="headings", selectmode="browse")
        for c, w, t in (("when", 120, "Modified"), ("size", 70, "Size"), ("title", 330, "Session")):
            self.stree.heading(c, text=t)
            self.stree.column(c, width=w, stretch=(c == "title"))
        ssb = ttk.Scrollbar(left, command=self.stree.yview)
        self.stree.configure(yscrollcommand=ssb.set)
        ssb.pack(side="right", fill="y")
        self.stree.pack(fill="both", expand=True)

        # middle: requests
        mid = ttk.Frame(outer)
        outer.add(mid, weight=1)
        self.rtree = ttk.Treeview(mid, columns=("n", "time", "src", "in", "cr", "cw", "unc", "out"),
                             show="headings", selectmode="browse")
        for c, w, t in (("n", 40, "#"), ("time", 70, "Time"), ("src", 150, "Source"), ("in", 80, "Input"),
                        ("cr", 75, "↺ Read"), ("cw", 70, "✎ Write"), ("unc", 55, "Uncached"),
                        ("out", 60, "Output")):
            self.rtree.heading(c, text=t)
            self.rtree.column(c, width=w, anchor="e" if c not in ("src", "time") else "w", stretch=(c == "src"))
        rsb = ttk.Scrollbar(mid, command=self.rtree.yview)
        self.rtree.configure(yscrollcommand=rsb.set)
        rsb.pack(side="right", fill="y")
        self.rtree.pack(fill="both", expand=True)

        # right: breakdown + content
        right = ttk.PanedWindow(outer, orient="vertical")
        outer.add(right, weight=3)
        top = ttk.Frame(right)
        right.add(top, weight=2)
        self.summary = tk.Text(top, height=3, wrap="word", font=("DejaVu Sans", 10), relief="flat",
                          background="#f4f4f4")
        self.summary.pack(fill="x")
        self.btree = ttk.Treeview(top, columns=("tok", "pct", "bar", "src"), show="tree headings")
        self.btree.heading("#0", text="▤ Part")
        self.btree.column("#0", width=420)
        for c, w, t in (("tok", 90, "Tokens"), ("pct", 60, "%"), ("bar", 220, ""), ("src", 90, "Basis")):
            self.btree.heading(c, text=t)
            self.btree.column(c, width=w, anchor="e" if c in ("tok", "pct") else "w", stretch=(c == "bar"))
        bsb = ttk.Scrollbar(top, command=self.btree.yview)
        self.btree.configure(yscrollcommand=bsb.set)
        bsb.pack(side="right", fill="y")
        self.btree.pack(fill="both", expand=True)

        bottom = ttk.Frame(right)
        right.add(bottom, weight=3)
        bar = ttk.Frame(bottom)
        bar.pack(fill="x")
        ttk.Label(bar, text="▤ Content").pack(side="left")
        self.find_var = tk.StringVar()
        ttk.Button(bar, text="⧉ Copy", command=lambda: (self.root.clipboard_clear(),
                                                          self.root.clipboard_append(self.content.get("1.0", "end")))).pack(side="right")
        fe = ttk.Entry(bar, textvariable=self.find_var, width=24)
        fe.pack(side="right")
        ttk.Label(bar, text="⌕ Find ").pack(side="right")
        self.strip_var = tk.BooleanVar(value=lens_util.STRIP_SYSTEM)

        ttk.Checkbutton(bar, text="✂ Strip", variable=self.strip_var,
                        command=self.on_strip_toggle).pack(side="right", padx=8)
        self.content = tk.Text(bottom, wrap="word", font=mono, undo=False)
        csb = ttk.Scrollbar(bottom, command=self.content.yview)
        self.content.configure(yscrollcommand=csb.set)
        csb.pack(side="right", fill="y")
        self.content.pack(fill="both", expand=True)
        self.content.tag_configure("hdr", background="#24364d", foreground="white",
                              font=(mono.actual("family"), 10, "bold"), spacing1=6)
        self.content.tag_configure("hit", background="yellow")

        self.status = ttk.Label(self.root, text="", anchor="w")
        self.status.pack(fill="x")

        # ---- session list --------------------------------------------------------
        self.titles = {}

        self.filt.trace_add("write", lambda *a: self.fill_sessions())

        fe.bind("<Return>", self.do_find)

        self.stree.bind("<<TreeviewSelect>>", lambda e: self.stree.selection() and self.open_session(self.stree.selection()[0]))
        self.rtree.bind("<<TreeviewSelect>>", lambda e: self.rtree.selection() and self.show_request(self.rtree.selection()[0]))
        self.btree.bind("<<TreeviewSelect>>", self.on_break_select)

        self.rescan()
        self.root.after(2000, self.tick)
        self.root.after(30000, self.rescan_tick)
        if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
            p = os.path.abspath(sys.argv[1])
            if self.stree.exists(p):
                self.stree.selection_set(p)
                self.stree.see(p)
            else:
                self.open_session(p)
        elif self.stree.get_children():
            first = self.stree.get_children()[0]
            self.stree.selection_set(first)

    def on_strip_toggle(self):
        lens_util.STRIP_SYSTEM = self.strip_var.get()
        if self.state["session"] is not None and self.state["rid"]:
            self.show_request(self.state["rid"])

    def fill_sessions(self):
        self.stree.delete(*self.stree.get_children())
        q = self.filt.get().lower()
        n = 0
        for mt, size, f, sub in self.state["files"]:
            if sub and not self.show_sub.get():
                continue
            proj = os.path.basename(os.path.dirname(f if not sub else os.path.dirname(os.path.dirname(f))))
            t = self.titles.get(f, "")
            label = f"{'↳ ' if sub else ''}{t or os.path.basename(f)[:13]}  [{proj}]"
            if q and q not in label.lower() and q not in f.lower():
                continue
            self.stree.insert("", "end", iid=f, values=(time.strftime("%m-%d %H:%M", time.localtime(mt)),
                                                   f"{size/1024:.0f}K", label))
            n += 1
            if n >= 1500:
                break
        self.status.config(text=f"▤ {len(self.state['files'])} · ⌂ Local")

    def load_titles(self):
        for mt, size, f, sub in self.state["files"][:400]:
            if f not in self.titles:
                self.titles[f] = quick_title(f)
        self.root.after(0, self.fill_sessions)

    def rescan(self):
        self.state["files"] = list_session_files()
        self.fill_sessions()
        threading.Thread(target=self.load_titles, daemon=True).start()

    # ---- requests ------------------------------------------------------------
    def open_session(self, path):
        s = self.state["sessions"].get(path)
        if s is None:
            s = Session(path)
            self.state["sessions"][path] = s
        s.refresh()
        self.state["session"] = s
        self.fill_requests()

    # ---- live refresh ----------------------------------------------------------
    def tick(self):
        s = self.state["session"]
        if s is not None:
            try:
                changed = s.refresh()
            except Exception as ex:  # keep GUI alive
                changed = False
                self.status.config(text=f"⚠ Refresh: {ex}")
            if changed:
                was_last = self.state["rid"] in (None, list(s.requests)[-1] if s.requests else None)
                self.fill_requests(keep_sel=not was_last)
        self.root.after(2000, self.tick)

    def rescan_tick(self):
        rescan_keep = self.stree.selection()
        self.state["files"] = list_session_files()
        self.fill_sessions()
        if rescan_keep and self.stree.exists(rescan_keep[0]):
            self.stree.selection_set(rescan_keep[0])
        self.root.after(30000, self.rescan_tick)


SYSTEM_PYTHON = "/usr/bin/python3"


def use_icon_fonts():
    """A Python whose Tk lacks Xft (pyenv) draws the icons as blanks: restart in the system one."""
    if os.path.realpath(sys.executable) == os.path.realpath(SYSTEM_PYTHON) or not os.path.exists(SYSTEM_PYTHON):
        return
    probe = tk.Tk()
    fonts = probe.tk.call("tk::pkgconfig", "get", "fontsystem")
    probe.destroy()
    if str(fonts) == "x11" and not subprocess.run([SYSTEM_PYTHON, "-c", "import tkinter"], check=False).returncode:
        os.execv(SYSTEM_PYTHON, [SYSTEM_PYTHON, os.path.abspath(sys.argv[0]), *sys.argv[1:]])


def run_gui():
    use_icon_fonts()
    LensApp().root.mainloop()
