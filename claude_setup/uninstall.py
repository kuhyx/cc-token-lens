"""Setup uninstall (puts back what install.py recorded) and status."""

import copy
import os
import shutil
import time
from . import profile, refguard, service

from .common import (ABSENT, BEGIN, CLAUDE_JSON, HOME, MANIFEST, MIN_PROMPT, SETTINGS, TRUST, _drop_empty, _get,
    _load_json, _read, _save_json, _set, load_manifest)
from .components import _ctl, _fill, _has_hook, _hook_script
from .shellrc import rc_targets, remove_block

ROUTE = ["env", "HTTPS_PROXY"]
BASE_URL = ["env", "ANTHROPIC_BASE_URL"]  # the route of installs before 2026-12-24; sessions started then keep it
ANTHROPIC_URL = "https://api.anthropic.com"
HANDOFF_WAIT_SECONDS = 5  # a running session picked a settings change up within ~3 s when measured


def old_route(port):
    return f"https://127.0.0.1:{port}"


def drop_old_route(m, settings, port):
    """An older install pointed ANTHROPIC_BASE_URL at the proxy: put back what was there before it."""
    old = [e for e in m["keys"] if e["path"] == BASE_URL]
    if _get(settings, BASE_URL) in [old_route(port)] + [e["set"] for e in old]:
        prev = old[0]["prev"] if old else ABSENT
        _set(settings, BASE_URL, ABSENT if prev == old_route(port) else prev)
    m["keys"] = [e for e in m["keys"] if e not in old]


def handoff(environ, port):
    """[(settings path, value)]: how running sessions reach the API once the proxy stops: by the shell's own
    HTTPS_PROXY and ANTHROPIC_BASE_URL, else straight (an empty HTTPS_PROXY means none)."""
    proxy, url = environ.get("HTTPS_PROXY", ""), environ.get("ANTHROPIC_BASE_URL")
    return [(ROUTE, "" if proxy == f"http://127.0.0.1:{port}" else proxy),
            (BASE_URL, url if url and url != old_route(port) else ANTHROPIC_URL)]


def _hand_off(settings, ind, port):
    """A running Claude Code session takes a changed settings env value but keeps a deleted one,
    so write the new route and let sessions pick it up before the keys go and the proxy stops."""
    bridge = copy.deepcopy(settings)
    for path, value in handoff(os.environ, port):
        if _get(settings, path) == ABSENT:
            _set(bridge, path, value)
    _save_json(SETTINGS, bridge, ind)
    time.sleep(float(os.environ.get("CC_STRIP_HANDOFF_WAIT", HANDOFF_WAIT_SECONDS)))


# --------------------------------------------------------------------------
# uninstall
# --------------------------------------------------------------------------
def uninstall(log=print):
    m = load_manifest()
    if not os.path.exists(MANIFEST):
        log("nothing to uninstall (no " + MANIFEST + ")")
        return []
    if "proxy" in m["components"] and os.environ.get("CLAUDECODE"):
        raise refguard.Blocked("refusing to uninstall from inside Claude Code: stopping the proxy cuts off "
                               "the sessions that send through it, this one included.",
                               ["run `cc-token-lens setup uninstall` from a plain terminal"])
    # Nothing is changed when a file we'd delete (or swap for its backup) is still named elsewhere.
    from .install import owned_lines
    changes = {}
    for e in m["files"]:
        p = e["path"]
        if e["preexisting"] or not os.path.lexists(p):
            continue
        if not (e["backup"] and os.path.exists(e["backup"])):
            changes[p] = "deleted"
        elif os.path.islink(p):
            changes[p] = f"replaced by its backup {e['backup']} (now a symlink to {os.readlink(p)})"
    if changes:
        unit = service.path_for(m["service"]) if m.get("service") else None
        refguard.check(changes, HOME, owned_lines(m, (), unit, m["rc"]))
    kept = []
    settings, ind = _load_json(SETTINGS)
    cj, cj_ind = _load_json(CLAUDE_JSON)
    routed = any(e["path"] in (ROUTE, BASE_URL) and _get(settings, e["path"]) == e["set"] for e in m["keys"])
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
    if routed:
        _hand_off(settings, ind, m.get("port", 47823))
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
