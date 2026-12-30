// Runs the repo's own Python lens in Pyodide, away from the page, so a big log does not freeze it.
// The log files stay File objects; only the one being looked at is copied into Python's memory.
// a module worker: the shared Pyodide no longer runs in a classic one
import { loadPyodide } from "/apps/shared/pyodide/pyodide.mjs";

const PYODIDE = "/apps/shared/pyodide/";

const PY = ["lens_site.py", "lens_session.py", "lens_breakdown.py", "lens_segments.py",
  "lens_util.py", "lens_proxy.py", "lens_gui_view.py"];
const files = new Map(); // path -> {file, mtime}

const ready = (async () => {
  const py = await loadPyodide({ indexURL: PYODIDE });
  py.FS.mkdirTree("/app");
  for (const name of PY) {
    const r = await fetch("py/" + name);
    if (!r.ok) throw new Error(name + ": " + r.status);
    py.FS.writeFile("/app/" + name, await r.text());
  }
  py.runPython("import sys; sys.path.insert(0, '/app')");
  return { py, lens: py.pyimport("lens_site") };
})();

const folderOf = (p) => p.slice(0, p.lastIndexOf("/") + 1);
const projectOf = (p) => folderOf(p).replace(/[^/]+\/subagents\/$/, "").replace(/subagents\/$/, "");

function put(py, path, data, mtime) {
  const full = "/logs/" + path;
  py.FS.mkdirTree(folderOf(full));
  py.FS.writeFile(full, data);
  py.FS.utime(full, mtime, mtime);
  return full;
}

// A resumed session can point at a system prompt + tools block logged in a sibling file.
async function fetchShapes(py, path, wanted) {
  const need = new Set(wanted), found = [];
  const siblings = [...files.keys()].filter((p) => p !== path && p.startsWith(projectOf(path)));
  siblings.sort((a, b) => files.get(b).mtime - files.get(a).mtime);
  for (const p of siblings) {
    if (!need.size) break;
    for (const line of (await files.get(p).file.text()).split("\n")) {
      if (!line.includes('"api-request-shape"')) continue;
      for (const h of need) if (line.includes(h)) { found.push(line); need.delete(h); }
    }
  }
  if (found.length) put(py, folderOf(path) + "shapes-from-siblings.jsonl", found.join("\n") + "\n", 0);
}

const commands = {
  async list({ entries }) {
    const { py, lens } = await ready;
    files.clear();
    const out = [];
    for (const e of entries) {
      files.set(e.path, e);
      // the title is near the start or the end; a whole big log is not needed for the list
      const f = e.file, cut = 128 * 1024;
      const slice = f.size > 2 * cut ? new Blob([f.slice(0, cut), "\n", f.slice(f.size - cut)]) : f;
      py.FS.writeFile("/title.jsonl", new Uint8Array(await slice.arrayBuffer()));
      out.push({ path: e.path, size: f.size, mtime: e.mtime, title: lens.title("/title.jsonl") });
      if (out.length % 100 === 0) postMessage({ progress: `⏳ ${out.length}/${entries.length}` });
    }
    return out;
  },
  async open({ path }) {
    const { py, lens } = await ready;
    lens.forget("/logs");
    const e = files.get(path);
    const full = put(py, path, new Uint8Array(await e.file.arrayBuffer()), e.mtime);
    const missing = JSON.parse(lens.open_log(full));
    if (missing.length) await fetchShapes(py, path, missing);
    return JSON.parse(lens.requests());
  },
  async show({ rid, strip }) {
    const { lens } = await ready;
    return JSON.parse(lens.breakdown(rid, strip));
  },
  async text({ i }) {
    const { lens } = await ready;
    return lens.part_text(i);
  },
};

let queue = Promise.resolve();
onmessage = ({ data: { id, cmd, args } }) => {
  queue = queue.then(async () => {
    try { postMessage({ id, ok: await commands[cmd](args) }); }
    catch (err) { postMessage({ id, error: String(err && err.message || err).slice(-600) }); }
  });
};
