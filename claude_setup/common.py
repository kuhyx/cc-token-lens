"""Setup paths, JSON and manifest helpers, recorded file writes (used by install.py and uninstall.py)."""

import filecmp
import json
import os
import re
import shutil
import sys
import time


HERE = os.path.dirname(os.path.abspath(__file__))


FILES = os.path.join(HERE, "files")


HOME = os.path.expanduser("~")


CLAUDE = os.path.join(HOME, ".claude")


SETTINGS = os.path.join(CLAUDE, "settings.json")


def _state_file():
    """Claude Code's state file, picked like Claude Code picks it: ~/.claude/.config.json
    when that is a file that isn't empty or is writable, else the legacy ~/.claude.json."""
    cfg = os.path.join(CLAUDE, ".config.json")
    try:
        st = os.stat(cfg)
    except OSError:
        return os.path.join(HOME, ".claude.json")
    return cfg if os.path.isfile(cfg) and (st.st_size > 0 or st.st_mode & 0o222) else os.path.join(HOME, ".claude.json")


CLAUDE_JSON = _state_file()


STATE = os.path.join(CLAUDE, "cc-token-lens")


MANIFEST = os.path.join(STATE, "install.json")


BACKUP = os.path.join(STATE, "backup")


SCRIPTS = os.path.join(CLAUDE, "scripts")


PROXY = os.path.join(SCRIPTS, "cc_strip_proxy.py")


PROXY_MODULES = ("cc_strip_conf.py", "cc_strip_connect.py", "cc_strip_context.py", "cc_strip_defer.py", "cc_strip_rules.py", "cc_strip_specs.py", "cc_strip_specs_files.py", "cc_strip_server.py")


CTL = os.path.join(SCRIPTS, "cc_strip_ctl.py")
CTL_MODULES = ("cc_strip_tls.py", "cc_strip_doctor.py")  # beside CTL, which loads them on first use


HOOK = os.path.join(CLAUDE, "hooks", "cc_strip_pending.py")


CONTINUE_FILES = ("cc_continue_gate.py", "cc_continue_cap.py", "cc_hook_fast.py", "cc_continue_handoff.py", "cc_continue_files.py", "cc_continue_chain.py",
                  "cc_continue_notes.py", "cc_continue_fit.py", "cc_continue_transcript.py", "cc_continue_launch.py",
                  "cc_continue_routes.py", "cc_continue_takeover.py", "cc_continue_linux.py", "cc_continue_agents.py", "cc_continue_settle.py",
                  "cc_continue_status.py", "cc_reboot_notice.py", "cc_asks.py", "cc_asks_after.py", "cc_asks_repo.py")


GATE = os.path.join(SCRIPTS, "cc_continue_gate.py")


GUARD = os.path.join(SCRIPTS, "cc_guard.py")
GUARD_MODULES = ("cc_hook_fast.py", "cc_guard_common.py", "cc_guard_read.py", "cc_guard_git.py", "cc_guard_writes.py")  # beside GUARD


MIN_PROMPT = os.path.join(CLAUDE, "min-system-prompt.txt")

WRAPPER_FLAGS = os.path.join(CLAUDE, "wrapper-flags")  # one flag per line, read per call (shellrc.py)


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
    if os.path.exists(path):  # keep the file's mode (Claude Code keeps .config.json read-only)
        mode = os.stat(path).st_mode & 0o777
        os.chmod(tmp, mode)
        os.chmod(path, mode | 0o200)  # Windows can't replace a read-only file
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


def replaces(dst, src=None, link=False):
    """How _write_file would replace dst, or None when it only creates it, rewrites it in place
    or leaves it as it is. A replacement is what breaks a reference: the path stops being the
    file it was (a file becomes a symlink, a symlink points elsewhere or becomes a copy)."""
    if not os.path.lexists(dst):
        return None
    if os.path.islink(dst):
        if src and link and os.readlink(dst) == src:
            return None
        return f"replaced by {'a symlink to ' + src if src and link else 'a regular file'} (now a symlink to {os.readlink(dst)})"
    if src and link:
        return f"replaced by a symlink to {src} (now a regular file)"
    return None


def _is_current(dst, content=None, src=None, link=False, mode=None):
    """dst already is what _write_file would make it (same link target, or same bytes and mode)."""
    if src and link and os.path.islink(dst):
        return os.readlink(dst) == src
    if os.path.islink(dst) or not os.path.isfile(dst):
        return False
    if mode and os.name != "nt" and (os.stat(dst).st_mode & 0o777) != mode:
        return False
    if src:
        return not link and filecmp.cmp(src, dst, shallow=False)
    return _read(dst) == content


def _write_file(m, dst, content=None, src=None, link=False, mode=None):
    """Write dst (from text `content` or file `src`), backing up a different existing file."""
    entry = next((e for e in m["files"] if e["path"] == dst), None)
    if entry is not None and _is_current(dst, content, src, link, mode):
        return  # ours and already as wanted: a repeated install writes nothing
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
