#!/bin/bash
# Build the browser version for https://kuhy.duckdns.org/apps/cc-token-lens/.
# A static page: the lens's own Python runs in Pyodide in a worker, on logs the visitor picks.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
out=build/site
# The shared parts' one stylesheet, from the version web/pnpm-lock.yaml pins.
ui=web/node_modules/@kuhyx/web-ui/dist/ui.css
[[ -f $ui ]] || (cd web && CI=true pnpm install --frozen-lockfile)
rm -rf "$out"
mkdir -p "$out/py"
cp web/site/{index.html,site.css,app.js,pick.js,store.js,worker.js} web/src/styles/app.css \
  web/src/lib/squarify.js "$out/"
cp "$ui" "$out/"
cp web/node_modules/@kuhyx/web-ui/dist/{progress,tips,tip-demos}.js "$out/"
cp web/site/lens_site.py lens_{session,breakdown,segments,util,proxy,gui_view}.py "$out/py/"
python3 web/site/sample.py "$out/sample"
