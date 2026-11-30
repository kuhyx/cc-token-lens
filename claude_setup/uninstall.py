"""Setup uninstall (puts back what install.py recorded) and status."""

import os
import shutil
import time
from . import profile, refguard, service

from .common import (BEGIN, CLAUDE_JSON, HOME, MANIFEST, MIN_PROMPT, SETTINGS, TRUST, _drop_empty, _get,
    _load_json, _read, _save_json, _set, load_manifest)
from .components import _ctl, _fill, _has_hook, _hook_script
from .shellrc import rc_targets, remove_block


# --------------------------------------------------------------------------
# uninstall
# --------------------------------------------------------------------------
def uninstall(log=print):
    m = load_manifest()
    if not os.path.exists(MANIFEST):
        log("nothing to uninstall (no " + MANIFEST + ")")
        return []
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
