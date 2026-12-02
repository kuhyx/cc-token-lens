import type { APIRoute } from "astro";
import os from "node:os";
import { recentFolders } from "../../lib/calibrate.mjs";
import { warmAtStart } from "../../lib/warm.mjs";

// The launcher polls this until the server is up: the first call starts the warm-up.
export const GET: APIRoute = () => {
  const folders = recentFolders();
  if (!folders.includes(os.homedir())) folders.push(os.homedir());
  warmAtStart(folders[0]);
  return Response.json({ folders, home: os.homedir() });
};
