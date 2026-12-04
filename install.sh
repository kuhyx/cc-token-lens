#!/bin/sh
# One command for a new machine (Linux / macOS): Claude Code if missing, this repo, and the
# full lean setup with every component on its defaults, i.e. exactly what `setup status`
# shows as installed everywhere else (proxy + deferred tools, prompts, wrapper, lean, deny,
# guard, continue).
#
#   curl -fsSL https://raw.githubusercontent.com/kuhyx/cc-token-lens/main/install.sh | sh
#
# Re-running it updates the checkout and re-applies the setup (install is idempotent).
# Env: CC_TOKEN_LENS_DIR (checkout, default ~/src/cc-token-lens), CC_TOKEN_LENS_REPO,
#      CC_TOKEN_LENS_NO_SERVICE=1 (no autostart; the wrapper starts the proxy on demand),
#      CC_TOKEN_LENS_PORT (proxy port, default 47823; only if that port is taken).
set -eu

REPO=${CC_TOKEN_LENS_REPO:-https://github.com/kuhyx/cc-token-lens}
DIR=${CC_TOKEN_LENS_DIR:-$HOME/src/cc-token-lens}
BIN=$HOME/.local/bin

say() { printf '\033[1mcc-token-lens:\033[0m %s\n' "$*"; }
die() { printf 'cc-token-lens: %s\n' "$*" >&2; exit 1; }

command -v git >/dev/null 2>&1 || die "git is required (Ubuntu: apt install git, Arch: pacman -S git, macOS: xcode-select --install)"

PY=
for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
        PY=$(command -v "$c"); break
    fi
done
[ -n "$PY" ] || die "Python >= 3.9 is required (Ubuntu: apt install python3, Arch: pacman -S python, macOS: brew install python)"
# the TLS cert for the proxy needs openssl or the `cryptography` package
command -v openssl >/dev/null 2>&1 || "$PY" -c 'import cryptography' 2>/dev/null \
    || die "openssl is required for the proxy's local certificate (apt install openssl / pacman -S openssl)"

case ":$PATH:" in *":$BIN:"*) ;; *) PATH=$BIN:$PATH; export PATH ;; esac
if ! command -v claude >/dev/null 2>&1; then
    say "installing Claude Code (official installer)"
    curl -fsSL https://claude.ai/install.sh | bash
fi

if [ -d "$DIR/.git" ]; then
    say "updating $DIR"
    git -C "$DIR" pull --ff-only || say "could not fast-forward $DIR (local changes?); using it as it is"
else
    say "cloning $REPO into $DIR"
    mkdir -p "$(dirname "$DIR")"
    git clone "$REPO" "$DIR"
fi

mkdir -p "$BIN"
if [ ! -e "$BIN/cc-token-lens" ] || [ -L "$BIN/cc-token-lens" ]; then
    ln -sf "$DIR/cc-token-lens" "$BIN/cc-token-lens"
fi

set -- setup install --yes
[ "${CC_TOKEN_LENS_NO_SERVICE:-}" = 1 ] && set -- "$@" --no-service
[ -n "${CC_TOKEN_LENS_PORT:-}" ] && set -- "$@" --port "$CC_TOKEN_LENS_PORT"
say "applying the lean setup (all components)"
rc=0
"$PY" "$DIR/cc-token-lens" "$@" || rc=$?
[ "$rc" -le 1 ] || exit "$rc"  # 3 = blocked before anything was written (it says why)

# `setup install` only prints the systemd commands and, while the proxy isn't answering, does not
# point Claude Code at it (no ANTHROPIC_BASE_URL = no stripping, no deferred tools). This script is
# the explicit opt-in: run them, then install again so it finds the proxy up and finishes.
if [ "${CC_TOKEN_LENS_NO_SERVICE:-}" != 1 ] && [ -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/cc-strip-proxy.service" ] \
        && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    say "starting the proxy service"
    systemctl --user daemon-reload
    systemctl --user enable cc-strip-proxy.service >/dev/null 2>&1
    systemctl --user restart cc-strip-proxy.service
    say "applying again now that the proxy answers"
    rc=0
    "$PY" "$DIR/cc-token-lens" "$@" || rc=$?
fi
[ "$rc" = 0 ] || die "setup install reported a PROBLEM (see above)"

"$PY" "$DIR/cc-token-lens" setup status
say "done. Open a new terminal (the \`claude\` wrapper is in your shell profile), then run: claude"
