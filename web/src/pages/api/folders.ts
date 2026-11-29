import type { APIRoute } from "astro";
import os from "node:os";
import { recentFolders } from "../../lib/calibrate.mjs";

export const GET: APIRoute = () => {
  const folders = recentFolders();
  if (!folders.includes(os.homedir())) folders.push(os.homedir());
  return Response.json({ folders, home: os.homedir() });
};
