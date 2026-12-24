"""Install / uninstall / status for our lean Claude Code setup (components: see profile.py).

Everything it changes is recorded in ~/.claude/cc-token-lens/install.json:
  * settings.json and ~/.claude.json keys: the value before and the value written.
    Uninstall restores the old value only where the key still holds what we wrote,
    so your own later edits are kept.
  * files written (scripts, hook, prompt file, autostart entry): a file that existed
    with other content is backed up to ~/.claude/cc-token-lens/backup/ and put back.
  * blocks added to shell profiles, between `# >>> cc-token-lens setup >>>` markers.

Before it changes anything, install stops (refguard.Blocked) when cc-strip-proxy.service.d/
holds a drop-in the setup didn't write, or a file it would replace (a copy that --link turns
into a symlink) is still named by something it doesn't own (refguard.sources()).
It never runs systemctl reload/enable/start/restart: it prints those still needed. A repeat
install with nothing changed writes nothing (no backup, no rewrite) and restarts nothing.
"""

import copy
import json
import os
import shutil
import time
from . import profile, refguard, service

from .common import (BACKUP, BEGIN, CLAUDE, CLAUDE_JSON, CONTINUE_FILES, CTL, CTL_MODULES, END, FILES, GUARD, GUARD_MODULES, HOME, HOOK,
    LOG, MIN_PROMPT, WRAPPER_FLAGS, PROXY, PROXY_MODULES, SCRIPTS, SETTINGS, TRUST, _get, _load_json, _p, _python, _read,
    _record_key, _save_json, _set, _write_file, load_manifest, replaces, save_manifest)
from .common import MANIFEST  # (also lens_cli prints inst.MANIFEST)
from .components import _ctl, _fill, _has_hook, _hook_script, resolve  # noqa: F401
from .shellrc import posix_block, ps_block, put_block, rc_targets
from .uninstall import drop_old_route, status, uninstall  # noqa: F401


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
            lines.append(f"      {_p(CLAUDE_JSON)} {k} = {json.dumps(v)}")
        if "deny" in spec:
            lines.append(f"      settings.json permissions.deny += {', '.join(spec['deny'])}")
        for ev, cmd in spec.get("hooks", {}).items():
            lines.append(f"      settings.json hooks.{ev} += {_fill(cmd, port)}")
        if c == "proxy":
            k = service.kind()
            lines.append(f"      files: {PROXY} (+ {', '.join(PROXY_MODULES)} beside it), {CTL} (+ {', '.join(CTL_MODULES)}), {HOOK}, TLS cert in {os.path.dirname(TRUST)}")
            lines.append(f"      autostart: {service.path_for(k) if k else 'none (started on demand by the wrapper)'}")
        if c == "wrapper":
            lines.append(f"      file: {MIN_PROMPT} (system prompt: only the marker cc_strip_proxy takes out)")
            lines.append(f"      file: {WRAPPER_FLAGS} ({' '.join(_fill(f, port) for f in spec['flags'])})")
            for p, _k in rc_targets():
                lines.append(f"      shell function `claude` in {p}")
        if c == "guard":
            lines.append(f"      files: {GUARD}, {', '.join(GUARD_MODULES)} beside it; off: env CC_GUARD=0 (size note and commit/push rule only: CC_GUARD_SIZE=0)")
        if c == "continue":
            lines.append(f"      files: {', '.join(os.path.join(SCRIPTS, n) for n in CONTINUE_FILES)}")
            lines.append("      handoffs in " + os.path.join(CLAUDE, "handoff") + "; cap: env CC_CONTINUE_CAP, off: CC_CONTINUE=0")
    return "\n".join(lines)


def _planned_files(comps, link, k):
    """[(dst, src, link)] of the files install would write; src None = generated content."""
    out = []
    for c in comps:
        if c == "proxy":
            out += [(os.path.join(SCRIPTS, n), os.path.join(FILES, n), link)
                    for n in PROXY_MODULES + CTL_MODULES + ("cc_strip_ctl.py", "cc_strip_proxy.py")]
            out.append((HOOK, os.path.join(FILES, "cc_strip_pending.py"), link))
            if k:
                out.append((service.path_for(k), None, False))
        if c == "wrapper":
            out += [(MIN_PROMPT, None, False), (WRAPPER_FLAGS, None, False)]
        if c == "guard":
            out.append((GUARD, os.path.join(FILES, "cc_guard.py"), link))
            out += [(os.path.join(SCRIPTS, n), os.path.join(FILES, n), link) for n in GUARD_MODULES]
        if c == "continue":
            out += [(os.path.join(SCRIPTS, n), os.path.join(FILES, n), link) for n in CONTINUE_FILES]
    return out


def owned_lines(m, hook_cmds=(), unit=None, rcs=()):
    """skip() for refguard: references the setup itself writes (and so keeps up to date)."""
    cmds = [json.dumps(c)[1:-1] for c in list(hook_cmds) + [h["command"] for h in m["hooks_added"]]]
    rc_lines = set()
    for p in rcs:
        text = _read(p) or ""
        if BEGIN in text and END in text:
            rc_lines |= {(p, x) for x in text.split(BEGIN, 1)[1].split(END, 1)[0].splitlines()}

    def skip(src, line):
        if unit and os.path.abspath(src) == os.path.abspath(unit):
            return True
        if os.path.abspath(src) == os.path.abspath(SETTINGS) and any(c in line for c in cmds):
            return True
        return (src, line) in rc_lines
    return skip


def preflight(comps, port, link, k, m):
    """Raise refguard.Blocked, before anything is written, if install would break something."""
    if k == "systemd" and "proxy" in comps:
        bad = service.foreign_dropins({e["path"] for e in m["files"]})
        if bad:
            lines = []
            for p in bad:
                lines.append(p + ":")
                lines += [f"  {p}:{n}: {x.strip()}" for n, x in enumerate((_read(p) or "").splitlines(), 1) if x.strip()]
            raise refguard.Blocked(
                f"ABORTED before changing anything: {service.dropin_dir()} holds drop-ins this setup does not "
                f"own. systemd applies them on top of the unit it installs (2026-11-29 one ran a deleted script "
                f"in ExecStartPre= and the proxy never started). Put what you need into "
                f"claude_setup/files/{service.UNIT} instead, move the drop-in out of that directory, then run "
                f"`systemctl --user daemon-reload` and this install again.", lines)
    changes = {}
    for dst, src, ln in _planned_files(comps, link, k):
        why = replaces(dst, src, ln)
        if why:
            changes[dst] = why
    if changes:
        hooks = [_fill(cmd, port) for c in comps for cmd in profile.COMPONENTS[c].get("hooks", {}).values()]
        refguard.check(changes, HOME, owned_lines(m, hooks, service.path_for(k) if k else None,
                                                  [p for p, _k in rc_targets()]))


def _systemd_pending(changed):
    """systemctl commands still needed to run the unit on disk; [] when it already runs it.
    Install only prints them: it never reloads, enables, starts or restarts anything itself."""
    enabled, active, stale = service.systemd_state()
    cmds = ["systemctl --user daemon-reload"] if changed or stale else []
    cmds += [] if enabled else [f"systemctl --user enable {service.UNIT}"]
    return cmds + ([f"systemctl --user restart {service.UNIT}"] if cmds or not active else [])


def _activate(k, sp, changed, port, ctl, log):
    """Bring autostart up to date. Returns the systemd commands the user must run ([] = none)."""
    if k == "systemd":
        pending = _systemd_pending(changed)
        if pending:
            log(f"  {sp} {'changed' if changed else 'is unchanged but not loaded or not running'}. "
                "It is NOT loaded yet; to load it, run:\n" + "\n".join(f"      {x}" for x in pending))
        return pending
    if changed or not ctl.health(port):  # launchd/startup: (re)load only what changed or is down
        ok, msg = service.activate(k)
        if not ok:
            log(f"  autostart ({k}) not active: {msg}; the wrapper will start the proxy on demand")
    return []


def install(comps, port=47823, link=False, use_service=True, log=print):
    m = load_manifest()
    k = service.kind() if use_service else None
    preflight(comps, port, link, k, m)
    m0 = copy.deepcopy(m)
    m["port"] = port
    settings, ind = _load_json(SETTINGS)
    cj, cj_ind = _load_json(CLAUDE_JSON) if os.path.exists(CLAUDE_JSON) else ({}, 2)
    settings0, cj0 = copy.deepcopy(settings), copy.deepcopy(cj)
    problems = []

    def set_key(file, path, value):
        target = settings if file == "settings" else cj
        prev = _get(target, path)
        _record_key(m, file, path, copy.deepcopy(prev), value)
        _set(target, path, value)

    for c in comps:
        spec = profile.COMPONENTS[c]
        if c == "proxy":
            # modules and ctl first: the running proxy reloads (and loads ctl) when cc_strip_proxy.py changes
            parts = [(n, os.path.join(SCRIPTS, n)) for n in PROXY_MODULES + CTL_MODULES]
            for name, dst in parts + [("cc_strip_ctl.py", CTL), ("cc_strip_proxy.py", PROXY), ("cc_strip_pending.py", HOOK)]:
                _write_file(m, dst, src=os.path.join(FILES, name), link=link, mode=0o755)
            ctl = _ctl(port)
            ctl.ensure_cert(log=log)
            pending = None
            if k:
                sp = service.path_for(k)
                unit = service.render(k, _python(), PROXY, port, LOG)
                changed = _read(sp) != unit
                _write_file(m, sp, content=unit)
                m["service"] = k
                # no restart for new code: the proxy reloads itself when its files change
                pending = _activate(k, sp, changed, port, ctl, log)
            if pending and not ctl.health(port):
                problems.append("cc_strip_proxy does not answer, so Claude Code was NOT pointed at it: run the "
                                "systemctl commands above, then this install again")
                m["components"] = sorted(set(m["components"]) | {c})
                continue
            if not (pending or ctl.health(port) or ctl.ensure() == 0):
                problems.append("cc_strip_proxy does not answer, so Claude Code was NOT pointed at it "
                                f"(log: {LOG if not m['service'] == 'systemd' else 'journalctl --user -u cc-strip-proxy'})")
                m["components"] = sorted(set(m["components"]) | {c})
                continue
            log(f"  cc_strip_proxy answers on https://127.0.0.1:{port}")
            drop_old_route(m, settings, port)
        if c == "wrapper":
            _write_file(m, MIN_PROMPT, content=spec["system_prompt"])
            _write_file(m, WRAPPER_FLAGS, content="".join(_fill(f, port) + "\n" for f in spec["flags"]))
        if c == "guard":
            _write_file(m, GUARD, src=os.path.join(FILES, "cc_guard.py"), link=link, mode=0o755)
            for name in GUARD_MODULES:
                _write_file(m, os.path.join(SCRIPTS, name), src=os.path.join(FILES, name), link=link, mode=0o644)
        if c == "continue":
            for name in CONTINUE_FILES:
                _write_file(m, os.path.join(SCRIPTS, name), src=os.path.join(FILES, name), link=link,
                            mode=0o644 if name in GUARD_MODULES else 0o755)  # the guard's shared file: one mode
        for k, v in spec.get("env", {}).items():
            set_key("settings", ["env", k], _fill(v, port))
        for k, v in spec.get("settings", {}).items():
            set_key("settings", [k], v)
        for k, v in spec.get("claude_json", {}).items():
            set_key("claude_json", [k], v)
        if "deny" in spec:
            deny = settings.setdefault("permissions", {}).setdefault("deny", [])
            for t in [t for t in m["deny_added"] if t not in spec["deny"]]:  # dropped from the list since
                m["deny_added"].remove(t)
                if t in deny:
                    deny.remove(t)
            for t in spec["deny"]:
                if t not in deny:
                    deny.append(t)
                    if t not in m["deny_added"]:
                        m["deny_added"].append(t)
        for ev, cmd in spec.get("hooks", {}).items():
            cmd = _fill(cmd, port)
            groups = settings.setdefault("hooks", {}).setdefault(ev, [])
            for old in m["hooks_added"]:  # an earlier version's command for the same script: put this one's in its place
                if old["event"] == ev and old["command"] != cmd and _hook_script(old["command"]) == _hook_script(cmd):
                    for h in (h for g in groups for h in g.get("hooks", []) if h.get("command") == old["command"]):
                        h["command"] = cmd
                    old["command"] = cmd
            if not _has_hook(settings, ev, _hook_script(cmd)):
                group = {"hooks": [{"type": "command", "command": cmd}]}
                if ev in ("PreToolUse", "PostToolUse"):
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
                                f"Make it pass the flags in {WRAPPER_FLAGS} (one per line) to claude")

    if settings != settings0 or not os.path.exists(SETTINGS):  # unchanged: no write, no backup
        if os.path.exists(SETTINGS):
            os.makedirs(BACKUP, exist_ok=True)
            shutil.copy2(SETTINGS, os.path.join(BACKUP, f"settings.json.{int(time.time())}"))
        _save_json(SETTINGS, settings, ind)
    if cj != cj0 and any(e["file"] == "claude_json" for e in m["keys"]):
        _save_json(CLAUDE_JSON, cj, cj_ind)
    if m != m0 or not os.path.exists(MANIFEST):
        save_manifest(m)
    return problems
