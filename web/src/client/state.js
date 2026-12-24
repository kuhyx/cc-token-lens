
// Shared page state and small DOM helpers.

export const $ = (id) => document.getElementById(id);
export const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
export const fmt = (n) => Math.round(n).toLocaleString("en-US");
export const S = { parts: [], k: 1, calib: null, raw: null, mode: "interactive", prompt: "", data: null,
  cwd: null, setup: null, busy: false, pending: null, lastTotal: null };
export const clock = (t = Date.now()) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
export function watchMsg(txt, cls = "") { $("watchtxt").innerHTML = txt; $("watch").className = "watch pill " + ({ busy: "is-warning", fresh: "is-success", bad: "is-danger" }[cls] || ""); }
