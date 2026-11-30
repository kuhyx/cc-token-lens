"""Install / uninstall / status for our lean Claude Code setup (components: see profile.py).

Everything it changes is recorded in ~/.claude/cc-token-lens/install.json:
  * settings.json and ~/.claude.json keys: the value before and the value written.
    Uninstall restores the old value only where the key still holds what we wrote,
    so your own later edits are kept.
  * files written (scripts, hook, prompt file, autostart entry): a file that existed
    with other content is backed up to ~/.claude/cc-token-lens/backup/ and put back.
  * blocks added to shell profiles, between `# >>> cc-token-lens setup >>>` markers.

Before it changes anything, install stops (refguard.Blocked) when
  * cc-strip-proxy.service.d/ holds a drop-in the setup didn't write, or
  * a file it would replace (e.g. a copied script that becomes a symlink with --link) is
    still named by a systemd unit, settings.json, a zsh file or crontab it doesn't own.
A changed systemd unit is written but not loaded: install prints the daemon-reload and
restart to run, so a running proxy is never restarted under you.
"""

import copy
import json
import os
import shutil
import time
from . import profile, refguard, service

from .common import (BACKUP, BEGIN, CLAUDE, CLAUDE_JSON, CONTINUE_FILES, CTL, END, FILES, GUARD, HOME, HOOK,
    LOG, MIN_PROMPT, PROXY, PROXY_MODULES, SCRIPTS, SETTINGS, TRUST, _get, _load_json, _python, _read,
    _record_key, _save_json, _set, _write_file, load_manifest, replaces, save_manifest)
from .common import MANIFEST  # noqa: F401  (lens_cli prints inst.MANIFEST)
from .components import _ctl, _fill, _has_hook, _hook_script, resolve  # noqa: F401
from .shellrc import posix_block, ps_block, put_block, rc_targets
from .uninstall import status, uninstall  # noqa: F401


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
            lines.append(f"      files: {PROXY} (+ {', '.join(PROXY_MODULES)} beside it), {CTL}, {HOOK}, TLS cert in {os.path.dirname(TRUST)}")
            lines.append(f"      autostart: {service.path_for(k) if k else 'none (started on demand by the wrapper)'}")
        if c == "wrapper":
            lines.append(f"      file: {MIN_PROMPT} (empty system prompt)")
            for p, _k in rc_targets():
                lines.append(f"      shell function `claude` in {p}")
        if c == "guard":
            lines.append(f"      file: {GUARD}; off: env CC_GUARD=0 (size note only: CC_GUARD_SIZE=0)")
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
                    for n in PROXY_MODULES + ("cc_strip_proxy.py", "cc_strip_ctl.py")]
            out.append((HOOK, os.path.join(FILES, "cc_strip_pending.py"), link))
            if k:
                out.append((service.path_for(k), None, False))
        if c == "wrapper":
            out.append((MIN_PROMPT, None, False))
        if c == "guard":
            out.append((GUARD, os.path.join(FILES, "cc_guard.py"), link))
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


def _systemd_pending():
    """Commands that load a changed unit: install writes it but never reloads/restarts itself."""
    enabled, _active = service.systemd_state()
    return (["systemctl --user daemon-reload"]
            + ([] if enabled else [f"systemctl --user enable {service.UNIT}"])
            + [f"systemctl --user restart {service.UNIT}"])


def install(comps, port=47823, link=False, use_service=True, log=print):
    m = load_manifest()
    k = service.kind() if use_service else None
    preflight(comps, port, link, k, m)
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
            # modules first: the running proxy reloads when cc_strip_proxy.py changes
            parts = [(n, os.path.join(SCRIPTS, n)) for n in PROXY_MODULES]
            for name, dst in parts + [("cc_strip_proxy.py", PROXY), ("cc_strip_ctl.py", CTL), ("cc_strip_pending.py", HOOK)]:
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
                if k == "systemd" and changed:
                    pending = _systemd_pending()
                    log(f"  {sp} changed. It is NOT loaded yet; to load it, run:\n"
                        + "".join(f"      {x}\n" for x in pending).rstrip("\n"))
                else:
                    ok, msg = service.activate(k)
                    if k in ("systemd", "launchd") and ok:
                        service.restart(k)  # pick up new files if it was already running
                    if not ok:
                        log(f"  autostart ({k}) not active: {msg}; the wrapper will start the proxy on demand")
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
        if c == "wrapper":
            _write_file(m, MIN_PROMPT, content=spec["system_prompt"])
        if c == "guard":
            _write_file(m, GUARD, src=os.path.join(FILES, "cc_guard.py"), link=link, mode=0o755)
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
                                f"Add these flags to it: --system-prompt-file {MIN_PROMPT} --strict-mcp-config")

    _save_json(SETTINGS, settings, ind)
    if any(e["file"] == "claude_json" for e in m["keys"]):
        _save_json(CLAUDE_JSON, cj, cj_ind)
    save_manifest(m)
    return problems
