import type { APIRoute } from "astro";
import fs from "node:fs";
import { setupFingerprint } from "../../lib/setup.mjs";

// Cheap fingerprint of the Claude Code setup for a folder; the page polls this
// and re-captures by itself when it changes.
export const GET: APIRoute = ({ url }) => {
  const cwd = url.searchParams.get("cwd") || "";
  if (!cwd || !fs.existsSync(cwd)) return Response.json({ error: "no such folder" }, { status: 400 });
  return Response.json(setupFingerprint(cwd), { headers: { "cache-control": "no-store" } });
};
