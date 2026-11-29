"""Install / uninstall / status for our lean Claude Code setup (components: see profile.py).

Everything it changes is recorded in ~/.claude/cc-token-lens/install.json:
  * settings.json and ~/.claude.json keys: the value before and the value written.
    Uninstall restores the old value only where the key still holds what we wrote,
    so your own later edits are kept.
  * files written (scripts, hook, prompt file, autostart entry): a file that existed
    with other content is backed up to ~/.claude/cc-token-lens/backup/ and put back.
  * blocks added to shell profiles, between `# >>> cc-token-lens setup >>>` markers.
"""
import copy
import filecmp
import json
import os
import re
import shutil
import subprocess
import sys
import time

from . import profile, service

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = os.path.join(HERE, "files")
HOME = os.path.expanduser("~")
CLAUDE = os.path.join(HOME, ".claude")
SETTINGS = os.path.join(CLAUDE, "settings.json")
CLAUDE_JSON = os.path.join(HOME, ".claude.json")
STATE = os.path.join(CLAUDE, "cc-token-lens")
MANIFEST = os.path.join(STATE, "install.json")
BACKUP = os.path.join(STATE, "backup")
SCRIPTS = os.path.join(CLAUDE, "scripts")
PROXY = os.path.join(SCRIPTS, "cc_strip_proxy.py")
CTL = os.path.join(SCRIPTS, "cc_strip_ctl.py")
HOOK = os.path.join(CLAUDE, "hooks", "cc_strip_pending.py")
CONTINUE_FILES = ("cc_continue_gate.py", "cc_continue_handoff.py", "cc_continue_launch.py")
GATE = os.path.join(SCRIPTS, "cc_continue_gate.py")
MIN_PROMPT = os.path.join(CLAUDE, "min-system-prompt.txt")
TRUST = os.path.join(CLAUDE, "cc_strip_proxy", "trust.pem")
LOG = os.path.join(CLAUDE, "cache", "cc_strip_proxy", "proxy.log")
ABSENT = {"__cc_token_lens_absent__": True}
BEGIN, END = "# >>> cc-token-lens setup >>>", "# <<< cc-token-lens setup <<<"
WINDOWS = os.name == "nt"


def _p(path):
    """Path as written into configs: forward slashes on Windows (work in Git Bash and cmd)."""
    return path.replace("\\", "/") if WINDOWS else path


def _python():
    """The interpreter running the setup. Not resolved through symlinks: /usr/bin/python3
    survives a distro Python upgrade, /usr/bin/python3.14 would not."""
    return os.path.abspath(sys.executable)


# --------------------------------------------------------------------------
# json files
# --------------------------------------------------------------------------
def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            txt = f.read()
    except FileNotFoundError:
        return {}, 2
    m = re.search(r"\n( +)\S", txt)
    return (json.loads(txt) if txt.strip() else {}), (len(m.group(1)) if m else 2)


def _save_json(path, data, indent=2):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".cc-token-lens.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=indent, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def _get(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return ABSENT
        d = d[k]
    return d


def _set(d, path, value):
    for k in path[:-1]:
        d = d.setdefault(k, {})
    if value == ABSENT:
        d.pop(path[-1], None)
    else:
        d[path[-1]] = value


def _drop_empty(d, path):
    """Remove now-empty parent dicts along path (e.g. an `env` we created)."""
    for i in range(len(path) - 1, 0, -1):
        parent = _get(d, path[:i - 1]) if i > 1 else d
        key = path[i - 1]
        if isinstance(parent, dict) and parent.get(key) == {}:
            del parent[key]


# --------------------------------------------------------------------------
# manifest
# --------------------------------------------------------------------------
def load_manifest():
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"version": 1, "components": [], "keys": [], "deny_added": [], "hooks_added": [],
                "files": [], "rc": [], "service": None, "port": 47823}


def save_manifest(m):
    _save_json(MANIFEST, m)


def _record_key(m, file, path, prev, new):
    for e in m["keys"]:
        if e["file"] == file and e["path"] == path:
            e["set"] = new  # keep the ORIGINAL previous value from the first install
            return
    m["keys"].append({"file": file, "path": path, "prev": prev, "set": new})


def _write_file(m, dst, content=None, src=None, link=False, mode=None):
    """Write dst (from text `content` or file `src`), backing up a different existing file."""
    entry = next((e for e in m["files"] if e["path"] == dst), None)
    if entry is None:
        entry = {"path": dst, "backup": None, "preexisting": False}
        if os.path.lexists(dst):
            same = (src and not os.path.islink(dst) and filecmp.cmp(src, dst, shallow=False)) or \
                   (content is not None and _read(dst) == content)
            if same:
                entry["preexisting"] = True
            else:
                rel = os.path.relpath(dst, HOME).replace(os.sep, "__")
                bak = os.path.join(BACKUP, f"{rel}.{int(time.time())}")
                os.makedirs(BACKUP, exist_ok=True)
                shutil.copy2(dst, bak, follow_symlinks=False) if not os.path.islink(dst) else \
                    shutil.copy2(os.path.realpath(dst), bak)
                entry["backup"] = bak
        m["files"].append(entry)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst) and (link or os.path.islink(dst)):
        os.remove(dst)
    if src and link:
        try:
            os.symlink(src, dst)
            return
        except OSError:
            pass  # Windows without symlink rights: copy
    if src:
        shutil.copyfile(src, dst)
    else:
        with open(dst, "w", encoding="utf-8", newline="") as f:
            f.write(content)
    if mode:
        os.chmod(dst, mode)


def _read(p):
    try:
        with open(p, encoding="utf-8", newline="") as f:
            return f.read()
    except OSError:
        return None


# --------------------------------------------------------------------------
# shell wrapper
# --------------------------------------------------------------------------
def _sq(s):
    return "'" + s.replace("'", "'\\''") + "'"


def _psq(s):
    return "'" + s.replace("'", "''") + "'"


def posix_block(with_proxy, port):
    subs = "|".join(profile.SUBCOMMANDS)
    port_env = f"CC_STRIP_PORT={port} " if port != 47823 else ""
    ensure = f"  {port_env}{_sq(_p(_python()))} -I {_sq(_p(CTL))} ensure || return 1\n" if with_proxy else ""
    return (f"{BEGIN}\n"
            "# Added by `cc-token-lens setup install`; `cc-token-lens setup uninstall` removes it.\n"
            "# Every interactive session: cc_strip_proxy running, empty system prompt file, no global MCP servers.\n"
            "claude() {\n"
            f"  case \"${{1:-}}\" in\n    {subs}) command claude \"$@\"; return ;;\n  esac\n"
            f"{ensure}"
            f"  command claude --system-prompt-file {_sq(_p(MIN_PROMPT))} --strict-mcp-config \"$@\"\n"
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
            f"  & $exe.Source --system-prompt-file {_psq(MIN_PROMPT)} --strict-mcp-config @args\n"
            "}\n"
            f"{END}\n")


_BLOCK_RE = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)
_OWN_CLAUDE_FN = re.compile(r"^\s*(function\s+claude\b|claude\s*\(\s*\))", re.M)


def _powershell_profiles():
    out = []
    for exe in ("pwsh", "powershell"):
        if not shutil.which(exe):
            continue
        try:
            r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", "$PROFILE.CurrentUserAllHosts"],
                               capture_output=True, text=True, timeout=30)
            p = r.stdout.strip()
            if r.returncode == 0 and p and p not in out:
                out.append(p)
        except (OSError, subprocess.TimeoutExpired):
            pass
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


# --------------------------------------------------------------------------
# proxy control (through the installed cc_strip_ctl.py)
# --------------------------------------------------------------------------
def _ctl(port):
    os.environ["CC_STRIP_PORT"] = str(port)
    import importlib.util
    spec = importlib.util.spec_from_file_location("cc_strip_ctl_installed", CTL if os.path.exists(CTL) else
                                                  os.path.join(FILES, "cc_strip_ctl.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------
# install
# --------------------------------------------------------------------------
def resolve(only=None, skip=None):
    comps = list(profile.ORDER)
    if only:
        bad = set(only) - set(comps)
        if bad:
            raise SystemExit(f"unknown component(s): {', '.join(sorted(bad))} (have: {', '.join(comps)})")
        comps = [c for c in comps if c in only]
    if skip:
        comps = [c for c in comps if c not in skip]
    return comps


def _fill(v, port):
    return (v.replace("{port}", str(port)).replace("{trust_pem}", TRUST)
             .replace("{remove_prompt_strings}", json.dumps(profile.REMOVE_PROMPT_STRINGS))
             .replace("{min_prompt}", MIN_PROMPT)
             .replace("{python}", '"' + _p(_python()) + '"').replace("{hook}", '"' + _p(HOOK) + '"')
             .replace("{gate}", '"' + _p(GATE) + '"'))


def _hook_script(cmd):
    """The script a hook command runs (its last quoted path): how we spot our own hooks."""
    return os.path.basename(cmd.rstrip().rstrip('"').rpartition('"')[2] or cmd.split()[-1])


def _has_hook(settings, event, script):
    groups = _get(settings, ["hooks", event])
    return isinstance(groups, list) and any(
        script in (h.get("command") or "") for g in groups if isinstance(g, dict) for h in g.get("hooks", []))


def describe(comps, port):
    lines = []
    for c in comps:
        spec = profile.COMPONENTS[c]
        lines.append(f"  [{c}] {spec['summary']}")
        for k, v in spec.get("env", {}).items():
            v = _fill(v, port)
            lines.append(f"      settings.json env.{k} = {v if len(v) < 70 else v[:60] + '… (' + str(len(v)) + ' chars)'}")
        for k, v in spec.get("settings", {}).items():
            lines.append(f"      settings.json {k} = {json.dumps(v)}")
        for k, v in spec.get("claude_json", {}).items():
            lines.append(f"      ~/.claude.json {k} = {json.dumps(v)}")
        if "deny" in spec:
            lines.append(f"      settings.json permissions.deny += {', '.join(spec['deny'])}")
        for ev, cmd in spec.get("hooks", {}).items():
            lines.append(f"      settings.json hooks.{ev} += {_fill(cmd, port)}")
        if c == "proxy":
            k = service.kind()
            lines.append(f"      files: {PROXY}, {CTL}, {HOOK}, TLS cert in {os.path.dirname(TRUST)}")
            lines.append(f"      autostart: {service.path_for(k) if k else 'none (started on demand by the wrapper)'}")
        if c == "wrapper":
            lines.append(f"      file: {MIN_PROMPT} (empty system prompt)")
            for p, _k in rc_targets():
                lines.append(f"      shell function `claude` in {p}")
        if c == "continue":
            lines.append(f"      files: {', '.join(os.path.join(SCRIPTS, n) for n in CONTINUE_FILES)}")
            lines.append("      handoffs in " + os.path.join(CLAUDE, "handoff") + "; cap: env CC_CONTINUE_CAP, off: CC_CONTINUE=0")
    return "\n".join(lines)


def install(comps, port=47823, link=False, use_service=True, log=print):
    m = load_manifest()
    m["port"] = port
    settings, ind = _load_json(SETTINGS)
    cj, cj_ind = _load_json(CLAUDE_JSON) if os.path.exists(CLAUDE_JSON) else ({}, 2)
    if os.path.exists(SETTINGS):
        os.makedirs(BACKUP, exist_ok=True)
        shutil.copy2(SETTINGS, os.path.join(BACKUP, f"settings.json.{int(time.time())}"))
    problems = []

    def set_key(file, path, value):
        target = settings if file == "settings" else cj
        prev = _get(target, path)
        _record_key(m, file, path, copy.deepcopy(prev), value)
        _set(target, path, value)

    for c in comps:
        spec = profile.COMPONENTS[c]
        if c == "proxy":
            for name, dst in (("cc_strip_proxy.py", PROXY), ("cc_strip_ctl.py", CTL), ("cc_strip_pending.py", HOOK)):
                _write_file(m, dst, src=os.path.join(FILES, name), link=link, mode=0o755)
            ctl = _ctl(port)
            ctl.ensure_cert(log=log)
            k = service.kind() if use_service else None
            if k:
                sp = service.path_for(k)
                _write_file(m, sp, content=service.render(k, _python(), PROXY, port, LOG))
                ok, msg = service.activate(k)
                if k in ("systemd", "launchd") and ok:
                    service.restart(k)  # pick up new files if it was already running
                m["service"] = k
                if not ok:
                    log(f"  autostart ({k}) not active: {msg}; the wrapper will start the proxy on demand")
            if not (ctl.health(port) or ctl.ensure() == 0):
                problems.append("cc_strip_proxy does not answer, so Claude Code was NOT pointed at it "
                                f"(log: {LOG if not m['service'] == 'systemd' else 'journalctl --user -u cc-strip-proxy'})")
                m["components"] = sorted(set(m["components"]) | {c})
                continue
            log(f"  cc_strip_proxy answers on https://127.0.0.1:{port}")
        if c == "wrapper":
            _write_file(m, MIN_PROMPT, content=spec["system_prompt"])
        if c == "continue":
            for name in CONTINUE_FILES:
                _write_file(m, os.path.join(SCRIPTS, name), src=os.path.join(FILES, name), link=link, mode=0o755)
        for k, v in spec.get("env", {}).items():
            set_key("settings", ["env", k], _fill(v, port))
        for k, v in spec.get("settings", {}).items():
            set_key("settings", [k], v)
        for k, v in spec.get("claude_json", {}).items():
            set_key("claude_json", [k], v)
        if "deny" in spec:
            deny = settings.setdefault("permissions", {}).setdefault("deny", [])
            for t in spec["deny"]:
                if t not in deny:
                    deny.append(t)
                    if t not in m["deny_added"]:
                        m["deny_added"].append(t)
        for ev, cmd in spec.get("hooks", {}).items():
            cmd = _fill(cmd, port)
            groups = settings.setdefault("hooks", {}).setdefault(ev, [])
            if not _has_hook(settings, ev, _hook_script(cmd)):
                group = {"hooks": [{"type": "command", "command": cmd}]}
                if ev == "PreToolUse":
                    group = {"matcher": "*", **group}
                groups.append(group)
                m["hooks_added"].append({"event": ev, "command": cmd})
        m["components"] = sorted(set(m["components"]) | {c}, key=profile.ORDER.index)

    if "wrapper" in comps:
        with_proxy = "proxy" in m["components"]
        for path, kind in rc_targets():
            block = posix_block(with_proxy, port) if kind == "posix" else ps_block(with_proxy, port)
            if put_block(path, block):
                if path not in m["rc"]:
                    m["rc"].append(path)
                log(f"  `claude` wrapper in {path} (open a new terminal to use it)")
            else:
                problems.append(f"{path} already defines its own `claude` function; not changed. "
                                f"Add these flags to it: --system-prompt-file {MIN_PROMPT} --strict-mcp-config")

    _save_json(SETTINGS, settings, ind)
    if any(e["file"] == "claude_json" for e in m["keys"]):
        _save_json(CLAUDE_JSON, cj, cj_ind)
    save_manifest(m)
    return problems


# --------------------------------------------------------------------------
# uninstall
# --------------------------------------------------------------------------
def uninstall(log=print):
    m = load_manifest()
    if not os.path.exists(MANIFEST):
        log("nothing to uninstall (no " + MANIFEST + ")")
        return []
    kept = []
    settings, ind = _load_json(SETTINGS)
    cj, cj_ind = _load_json(CLAUDE_JSON)
    for e in reversed(m["keys"]):
        target = settings if e["file"] == "settings" else cj
        cur = _get(target, e["path"])
        if cur == e["set"]:
            _set(target, e["path"], e["prev"])
            _drop_empty(target, e["path"])
        else:
            kept.append(f"{'.'.join(e['path'])} (changed since install, left as it is)")
    deny = _get(settings, ["permissions", "deny"])
    if isinstance(deny, list):
        settings["permissions"]["deny"] = [t for t in deny if t not in m["deny_added"]]
    for h in m["hooks_added"]:
        groups = _get(settings, ["hooks", h["event"]])
        if isinstance(groups, list):
            for g in groups:
                g["hooks"] = [x for x in g.get("hooks", []) if x.get("command") != h["command"]]
            settings["hooks"][h["event"]] = [g for g in groups if g.get("hooks")]
            if not settings["hooks"][h["event"]]:
                del settings["hooks"][h["event"]]
            if not settings["hooks"]:
                del settings["hooks"]
    _save_json(SETTINGS, settings, ind)
    if any(e["file"] == "claude_json" for e in m["keys"]) and os.path.exists(CLAUDE_JSON):
        _save_json(CLAUDE_JSON, cj, cj_ind)
    for p in m["rc"]:
        if remove_block(p):
            log(f"  removed the `claude` wrapper from {p}")
    if m.get("service"):
        service.deactivate(m["service"])
    try:
        _ctl(m.get("port", 47823)).stop()
    except Exception:
        pass
    for e in reversed(m["files"]):
        p = e["path"]
        if e["preexisting"]:
            continue
        if e["backup"] and os.path.exists(e["backup"]):
            if os.path.lexists(p):
                os.remove(p)
            shutil.copy2(e["backup"], p)
            log(f"  restored {p} from {e['backup']}")
        elif os.path.lexists(p):
            os.remove(p)
    if m.get("service"):
        service.after_remove(m["service"])
    os.replace(MANIFEST, MANIFEST + f".uninstalled.{int(time.time())}")
    log("  the TLS cert in " + os.path.dirname(TRUST) + " was kept (delete it by hand if you like)")
    return kept


# --------------------------------------------------------------------------
# status
# --------------------------------------------------------------------------
def status(port=None):
    m = load_manifest()
    port = port or m.get("port", 47823)
    settings, _ = _load_json(SETTINGS)
    cj, _ = _load_json(CLAUDE_JSON)
    out = {}
    for c in profile.ORDER:
        spec = profile.COMPONENTS[c]
        want = []
        want += [(settings, ["env", k], _fill(v, port)) for k, v in spec.get("env", {}).items()]
        want += [(settings, [k], v) for k, v in spec.get("settings", {}).items()]
        want += [(cj, [k], v) for k, v in spec.get("claude_json", {}).items()]
        have = sum(1 for d, p, v in want if _get(d, p) == v)
        extra = ""
        if "deny" in spec:
            deny = _get(settings, ["permissions", "deny"])
            deny = deny if isinstance(deny, list) else []
            n = sum(t in deny for t in spec["deny"])
            want.append(None)
            have += n == len(spec["deny"])
            extra = f"{n}/{len(spec['deny'])} tools denied"
        if c == "proxy":
            ctl = _ctl(port)
            extra = "answering" if ctl.health(port) else "NOT answering"
        if "hooks" in spec:
            for ev, cmd in spec["hooks"].items():
                want.append(None)
                have += _has_hook(settings, ev, _hook_script(_fill(cmd, port)))
        if c == "continue":
            extra = "context cap " + os.environ.get("CC_CONTINUE_CAP", "150000") + (
                ", auto-continue off (CC_CONTINUE=0)" if os.environ.get("CC_CONTINUE") == "0" else "")
        if c == "wrapper":
            rcs = [p for p, _k in rc_targets() if BEGIN in (_read(p) or "") or "min-system-prompt" in (_read(p) or "")]
            extra = f"wrapper in {', '.join(rcs) or 'no shell profile'}; prompt file {'present' if os.path.exists(MIN_PROMPT) else 'missing'}"
        out[c] = {"settings_applied": f"{have}/{len(want)}" if want else "-", "detail": extra,
                  "installed_by_lens": c in m["components"]}
    return out
