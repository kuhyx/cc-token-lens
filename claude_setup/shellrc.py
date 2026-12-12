"""The `claude` wrapper block in shell profiles (bash/zsh rc files, PowerShell profiles)."""

import os
import re
import shutil
import subprocess
import sys
from . import profile

from .common import BEGIN, CTL, END, HOME, WINDOWS, WRAPPER_FLAGS, _p, _python, _read


# --------------------------------------------------------------------------
# shell wrapper
# --------------------------------------------------------------------------
def _sq(s):
    return "'" + s.replace("'", "'\\''") + "'"


def _psq(s):
    return "'" + s.replace("'", "''") + "'"


INPLACE_DIR = os.path.join(HOME, ".claude", "cache", "cc-continue", "inplace")


def posix_block(with_proxy, port):
    subs = "|".join(profile.SUBCOMMANDS)
    port_env = f"CC_STRIP_PORT={port} " if port != 47823 else ""
    ensure = f"  {port_env}{_sq(_p(_python()))} -I {_sq(_p(CTL))} ensure || return 1\n" if with_proxy else ""
    return (f"{BEGIN}\n"
            "# Added by `cc-token-lens setup install`; `cc-token-lens setup uninstall` removes it.\n"
            "# Every session: cc_strip_proxy running, then the flags in ~/.claude/wrapper-flags (empty system prompt file, no global MCP servers, ...).\n"
            "# At the context cap, cc_continue_launch.py writes the next session (cwd, then one arg per line) to\n"
            "# $CC_CONTINUE_INPLACE and ends this one: the loop starts it here, as if you had typed /clear.\n"
            "claude() {\n"
            f"  case \"${{1:-}}\" in\n    {subs}) command claude \"$@\"; return ;;\n  esac\n"
            "  local _n _f _rc _req _l _cwd\n"
            "  while :; do\n"
            f"{ensure}"
            # the flags are read now, not baked in: a changed list reaches shells that are already open
            f"  if [ -r {_sq(_p(WRAPPER_FLAGS))} ]; then\n"
            "    _n=$#\n"
            f"    while IFS= read -r _f || [ -n \"$_f\" ]; do [ -z \"$_f\" ] || set -- \"$@\" \"$_f\"; done < {_sq(_p(WRAPPER_FLAGS))}\n"
            "    while [ \"$_n\" -gt 0 ]; do set -- \"$@\" \"$1\"; shift; _n=$((_n - 1)); done\n"
            "  fi\n"
            f"  _req={_sq(_p(INPLACE_DIR))}/$$-$RANDOM$RANDOM\n"
            "  mkdir -p \"${_req%/*}\" 2>/dev/null\n"
            "  CC_CONTINUE_INPLACE=\"$_req\" command claude \"$@\"\n"
            "  _rc=$?\n"
            # rename: atomic, and fails once the launcher gave the route up, so a session never starts twice
            "  command mv -f -- \"$_req\" \"$_req.taken\" 2>/dev/null || return $_rc\n"
            "  set --; _cwd=\n"
            "  while IFS= read -r _l || [ -n \"$_l\" ]; do\n"
            "    if [ -z \"$_cwd\" ]; then _cwd=$_l; else set -- \"$@\" \"$_l\"; fi\n"
            "  done < \"$_req.taken\"\n"
            "  command rm -f -- \"$_req.taken\"\n"
            "  cd -- \"$_cwd\" 2>/dev/null\n"
            "  printf 'claude: context cap, continuing in place: %s\\n' \"$_cwd\"\n"
            "  done\n"
            "}\n"
            f"{END}\n")


def ps_block(with_proxy, port):
    subs = ",".join(_psq(s) for s in profile.SUBCOMMANDS)
    ensure = ""
    if with_proxy:
        setp = f"  $env:CC_STRIP_PORT = '{port}'\n" if port != 47823 else ""
        ensure = (f"{setp}  & {_psq(_python())} -I {_psq(CTL)} ensure\n"
                  "  if ($LASTEXITCODE -ne 0) { return }\n")
    return (f"{BEGIN}\n"
            "# Added by `cc-token-lens setup install`; `cc-token-lens setup uninstall` removes it.\n"
            "function claude {\n"
            "  $exe = Get-Command claude -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1\n"
            "  if (-not $exe) { Write-Error 'claude is not on PATH'; return }\n"
            f"  $sub = @({subs})\n"
            "  if ($args.Count -gt 0 -and $sub -contains $args[0]) { & $exe.Source @args; return }\n"
            f"{ensure}"
            # the flags are read now, not baked in: a changed list reaches shells that are already open
            "  $flags = @()\n"
            f"  if (Test-Path -LiteralPath {_psq(WRAPPER_FLAGS)}) {{ $flags = @(Get-Content -LiteralPath {_psq(WRAPPER_FLAGS)} | Where-Object {{ $_ -ne '' }}) }}\n"
            "  & $exe.Source @flags @args\n"
            "}\n"
            f"{END}\n")


_BLOCK_RE = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)


_OWN_CLAUDE_FN = re.compile(r"^\s*(function\s+claude\b|claude\s*\(\s*\))", re.M)


_PROFILE_DIR = {"pwsh": "PowerShell", "powershell": "WindowsPowerShell"}  # under Documents


def _powershell_profiles():
    """$PROFILE.CurrentUserAllHosts of each installed PowerShell. Windows PowerShell 5.1 answers
    a bare `WindowsPowerShell\\profile.ps1` while Documents doesn't exist yet (pwsh creates it), so a
    path without a drive is placed under the Documents the other one reports, else HOME\\Documents:
    the same files on a first and a repeat install."""
    found = {}
    for exe in _PROFILE_DIR:
        if not shutil.which(exe):
            continue
        try:
            r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", "$PROFILE.CurrentUserAllHosts"],
                               capture_output=True, text=True, timeout=30)
            p = r.stdout.strip() if r.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            p = ""
        found[exe] = p if os.path.splitdrive(p)[0] and os.path.isabs(p) else ""
    docs = next((os.path.dirname(os.path.dirname(p)) for p in found.values() if p), os.path.join(HOME, "Documents"))
    out = []
    for exe, p in found.items():
        p = p or os.path.join(docs, _PROFILE_DIR[exe], "profile.ps1")
        if p not in out:
            out.append(p)
    return out


def rc_targets():
    """[(path, kind)] of shell startup files to put the wrapper in."""
    out = []
    shell = os.path.basename(os.environ.get("SHELL", ""))
    for name, sh in ((".bashrc", "bash"), (".zshrc", "zsh")):
        p = os.path.join(HOME, name)
        if os.path.exists(p) or shell == sh:
            out.append((p, "posix"))
    if not WINDOWS and not out:
        out.append((os.path.join(HOME, ".zshrc" if sys.platform == "darwin" else ".bashrc"), "posix"))
    if WINDOWS:
        out += [(p, "ps") for p in _powershell_profiles()]
    return out


def put_block(path, block):
    """Insert or replace our block. Returns False if the file defines its own `claude` already."""
    txt = _read(path) or ""
    outside = _BLOCK_RE.sub("", txt)
    if _OWN_CLAUDE_FN.search(outside):
        return False
    new = _BLOCK_RE.sub(lambda _m: block, txt) if BEGIN in txt else (txt + ("\n" if txt and not txt.endswith("\n") else "") + block)
    if new != txt:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(new)
    return True


def remove_block(path):
    txt = _read(path)
    if txt is None or BEGIN not in txt:
        return False
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(_BLOCK_RE.sub("", txt))
    return True
