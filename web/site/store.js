// The picked logs, kept in this browser's IndexedDB so a reload shows them again.
export const KEEP_MAX = 200 * 1024 * 1024;

function tx(mode, run) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("logs", 1); // sandbox.js prefixes the name with app:cc-token-lens:
    open.onupgradeneeded = () => open.result.createObjectStore("files", { keyPath: "path" });
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const t = open.result.transaction("files", mode), req = run(t.objectStore("files"));
      t.oncomplete = () => { open.result.close(); resolve(req && req.result); };
      t.onerror = t.onabort = () => { open.result.close(); reject(t.error); };
    };
  });
}

export async function load() {
  const kept = await tx("readonly", (s) => s.getAll());
  return kept.map(({ bytes, ...e }) => (bytes ? { ...e, file: new Blob([bytes]) } : e));
}
export const clear = () => tx("readwrite", (s) => s.clear());
export async function save(entries) {
  await clear();
  if (entries.reduce((a, e) => a + e.file.size, 0) > KEEP_MAX) return false;
  const put = (list) => tx("readwrite", (s) => { for (const e of list) s.put(e); });
  try {
    await put(entries);
  } catch {
    // A private Safari tab refuses to store a File, but takes its bytes.
    await put(await Promise.all(entries.map(async ({ file, ...e }) => ({ ...e, bytes: await file.arrayBuffer() }))));
  }
  return true;
}
