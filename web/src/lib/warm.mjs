// Captures run ahead of the page: a capture takes seconds (Claude Code starts and runs the
// user's own hooks), so the page must almost never wait for one. Each folder and mode
// has at most one capture in flight; asking again joins it. The page's own requests start
// at once. Warm-ups run in the background, two at a time: the other mode of each captured
// folder (so switching modes is instant) and, at server start, the most recent folders.
import fs from "node:fs";
import path from "node:path";
import { buildResponse } from "./respond.mjs";
import { setupFingerprint } from "./setup.mjs";
import { isFresh, recentCaptureFolders, rememberCapture } from "./cache.mjs";

const MAX_BACKGROUND = 2;
const inflight = new Map(); // key -> {promise, start, started}
const queue = []; // keys waiting for a background slot
let running = 0;

const key = (cwd, mode) => `${mode}\0${path.resolve(cwd)}`;
const other = (mode) => (mode === "print" ? "interactive" : "print");

function pump() {
  while (running < MAX_BACKGROUND && queue.length) {
    const job = inflight.get(queue.shift());
    if (job && !job.started) job.start();
  }
}

/** Capture `cwd` in `mode` (or join the capture already running): {setup, response, body, req}.
 *  now: start at once (the page waits for it) instead of waiting for a background slot. */
export function ensure(cwd, mode, { now = false } = {}) {
  const k = key(cwd, mode);
  let job = inflight.get(k);
  if (!job) {
    let resolve, reject;
    const promise = new Promise((a, b) => { resolve = a; reject = b; });
    promise.catch(() => {}); // a warm-up nobody waits for must not crash the server
    job = { promise, started: false };
    job.start = () => {
      job.started = true; running++;
      // before the capture: a change made while it runs must count as a change
      const setup = setupFingerprint(cwd).hash;
      buildResponse(cwd, mode, setup).then(({ response, body, req }) => {
        rememberCapture(cwd, mode, setup, response, body, req);
        resolve({ setup, response, body, req });
        warm(cwd, other(mode));
      }, reject).finally(() => {
        running--;
        if (inflight.get(k) === job) inflight.delete(k);
        pump();
      });
    };
    inflight.set(k, job);
    if (!now) { queue.push(k); pump(); }
  }
  if (now && !job.started) job.start();
  return job.promise;
}

/** Capture in the background unless memory already holds an up-to-date one. */
export function warm(cwd, mode) {
  try {
    if (inflight.has(key(cwd, mode)) || !fs.statSync(cwd).isDirectory()) return;
    if (!isFresh(cwd, mode, setupFingerprint(cwd).hash)) ensure(cwd, mode);
  } catch {}
}

let booted = false;
/** Once per server: warm both modes of the folders the page is likely to open first. */
export function warmAtStart(fallback) {
  if (booted) return;
  booted = true;
  const folders = recentCaptureFolders(2);
  if (!folders.length && fallback) folders.push(fallback);
  for (const cwd of folders) for (const mode of ["interactive", "print"]) warm(cwd, mode);
}
