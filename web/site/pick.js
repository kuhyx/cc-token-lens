// Turn a folder pick, a file pick or a drop into [{path, file, mtime}] of .jsonl logs.
const entry = (file, path) => ({ path: path.replace(/^\/+/, ""), file, mtime: file.lastModified });

export const fromInput = (list) =>
  [...list].filter((f) => f.name.endsWith(".jsonl")).map((f) => entry(f, f.webkitRelativePath || f.name));

async function walk(node, out) {
  if (node.isFile) {
    if (!node.name.endsWith(".jsonl")) return;
    const file = await new Promise((ok, no) => node.file(ok, no));
    out.push(entry(file, node.fullPath));
    return;
  }
  const reader = node.createReader();
  for (;;) { // readEntries gives at most 100 at a time
    const batch = await new Promise((ok, no) => reader.readEntries(ok, no));
    if (!batch.length) return;
    for (const child of batch) await walk(child, out);
  }
}

export async function fromDrop(dt) {
  // the entries must be taken before the first await, or the browser drops them
  const nodes = [...dt.items].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  if (!nodes.length) return fromInput(dt.files);
  const out = [];
  for (const n of nodes) await walk(n, out);
  return out;
}
