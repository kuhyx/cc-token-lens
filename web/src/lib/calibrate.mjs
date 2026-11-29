// Fit the offline estimator to EXACT usage numbers already recorded in your
// transcripts (first request of each recent session). Pure file reading.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { segmentRequest } from "./segment.mjs";

const PROJECTS = path.join(os.homedir(), ".claude", "projects");

export function recentTranscripts(limit = 400) {
  const files = [];
  for (const d of safeReaddir(PROJECTS)) {
    const dir = path.join(PROJECTS, d);
    for (const f of safeReaddir(dir)) if (f.endsWith(".jsonl")) {
      const p = path.join(dir, f);
      try { files.push([fs.statSync(p).mtimeMs, p]); } catch {}
    }
  }
  return files.sort((a, b) => b[0] - a[0]).slice(0, limit).map((x) => x[1]);
}
function safeReaddir(d) { try { return fs.readdirSync(d); } catch { return []; } }

function firstRequests(file) {
  const shapes = {}, blobs = {}, reqs = [], usage = {};
  let text;
  try { text = fs.readFileSync(file, "utf8"); } catch { return []; }
  for (const line of text.split("\n")) {
    if (!line || !(line.includes('"api-request') || line.includes('"requestRef"'))) continue;
    let r; try { r = JSON.parse(line); } catch { continue; }
    if (r.type === "api-request-shape") shapes[r.shapeHash] = r.shape;
    else if (r.type === "api-request-blob") blobs[r.hash] = r.message;
    else if (r.type === "api-request" && !r.base && r.thread?.type === "create") reqs.push(r);
    else if (r.type === "assistant" && r.requestRef && r.message?.usage) usage[r.requestRef] = r.message.usage;
  }
  const out = [];
  for (const r of reqs) {
    const u = usage[r.id], shape = shapes[r.shapeHash];
    if (!u || !shape || !r.tail.every((h) => blobs[h])) continue;
    const total = (u.input_tokens || 0) + (u.cache_creation_input_tokens || 0) + (u.cache_read_input_tokens || 0);
    if (total < 1000) continue;
    const body = { system: shape.system, tools: shape.tools, messages: r.tail.map((h) => blobs[h]) };
    const est = segmentRequest(body).reduce((a, p) => a + p.est, 0);
    out.push({ total, est, source: r.querySource, ts: r.timestamp, file });
  }
  return out;
}

let cache = null;
export function calibration({ maxSamples = 80, force = false } = {}) {
  if (cache && !force && Date.now() - cache.at < 10 * 60e3) return cache;
  const samples = [];
  for (const f of recentTranscripts(500)) {
    samples.push(...firstRequests(f));
    if (samples.length >= maxSamples) break;
  }
  const ratios = samples.map((s) => s.total / s.est).sort((a, b) => a - b);
  const q = (p) => ratios[Math.min(ratios.length - 1, Math.floor(p * ratios.length))];
  const k = ratios.length ? q(0.5) : 1.0;
  const errs = samples.map((s) => Math.abs(s.est * k - s.total) / s.total).sort((a, b) => a - b);
  cache = {
    at: Date.now(), k, n: samples.length,
    medianErr: errs.length ? errs[Math.floor(errs.length / 2)] : null,
    p90Err: errs.length ? errs[Math.floor(errs.length * 0.9)] : null,
    lastReal: samples[0] ? { total: samples[0].total, ts: samples[0].ts, source: samples[0].source } : null,
  };
  return cache;
}

/** Recent working directories, most recent first. */
export function recentFolders(limit = 25) {
  const seen = new Map();
  for (const f of recentTranscripts(300)) {
    let fd; try { fd = fs.openSync(f, "r"); } catch { continue; }
    const buf = Buffer.alloc(65536);
    const n = fs.readSync(fd, buf, 0, buf.length, 0); fs.closeSync(fd);
    const m = buf.subarray(0, n).toString("utf8").match(/"cwd":"([^"]+)"/);
    if (!m) continue;
    const cwd = m[1];
    if (/[\\/]\.cache[\\/]|[\\/]te?mp[\\/]|scratch|-wt$|[\\/]wt[\\/]/i.test(cwd)) continue;
    if (!seen.has(cwd) && fs.existsSync(cwd)) seen.set(cwd, fs.statSync(f).mtimeMs);
    if (seen.size >= limit) break;
  }
  return [...seen.keys()];
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const t = Date.now();
  console.log(calibration(), Date.now() - t, "ms");
  console.log(recentFolders().slice(0, 8));
}
