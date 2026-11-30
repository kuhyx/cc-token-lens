"""cc_strip_doctor: would cc_strip_proxy start, and does any unit run a file that is gone? (read-only)

Loaded by `cc_strip_ctl.py doctor` / `status` from its own folder. Linux: parses
`systemctl --user cat cc-strip-proxy.service` (drop-ins applied in order) and checks that every
Exec*= program and absolute-path argument exists and is executable/readable (%h resolved).
Then the same for every other user unit that is named cc-strip-* or runs a cc_strip_* file
(2026-11-30: cc-strip-cert.timer still ran a deleted cc_strip_cert.sh every day). Everywhere:
the proxy, run as `python3 -I`, must load cc_strip_ctl.py and cc_strip_tls.py from its folder.
"""
import glob, os, shlex, shutil, subprocess, sys


EXEC_KEYS = ("ExecCondition", "ExecStartPre", "ExecStart", "ExecStartPost", "ExecReload", "ExecStop", "ExecStopPost")


def _unit_exec_lines(text):
    """[(key, value, file)] for the Exec*= lines of `systemctl cat` output, drop-ins applied in order."""
    out, src, section, buf = [], "?", None, ""
    for raw in text.splitlines():
        if raw.startswith("# /"):
            src = raw[2:].strip()
            continue
        line = (buf + raw.strip()) if buf else raw.strip()
        if line.endswith("\\"):
            buf = line[:-1] + " "
            continue
        buf = ""
        if not line or line[0] in "#;":
            continue
        if line.startswith("["):
            section = line
            continue
        key, eq, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if section != "[Service]" or not eq or key not in EXEC_KEYS:
            continue
        if not val:  # `ExecStartPre=` empties the list
            out = [e for e in out if e[0] != key]
            continue
        out.append((key, val, src))
    return out


def _specifiers(s, home):
    return s.replace("%%", "\0").replace("%h", home).replace("\0", "%")


def _check_exec(key, val, src, home):
    """Problems with one Exec line: its program and every absolute-path argument must exist."""
    where = f"{key}= in {src}"
    cmd = val.lstrip("@-:+!")
    try:
        argv = [_specifiers(a, home) for a in shlex.split(cmd)]
    except ValueError as e:
        return [f"{where}: can't parse {val!r}: {e}"], None
    if not argv:
        return [f"{where}: empty command"], None
    if val.lstrip("-:+!").startswith("@"):
        argv = argv[:1] + argv[2:]  # @: the second word is argv[0], not a file
    probs = []
    exe = argv[0] if os.path.isabs(argv[0]) else shutil.which(argv[0])
    if not exe:
        probs.append(f"{where}: {argv[0]} is not on PATH")
    elif not os.path.exists(exe):
        probs.append(f"{where}: {exe} does not exist" + (" (dangling symlink)" if os.path.islink(exe) else ""))
    elif not os.access(exe, os.X_OK):
        probs.append(f"{where}: {exe} is not executable")
    for a in argv[1:]:
        if "%" in a and "/" in a:
            probs.append(f"{where}: unresolved specifier in {a}")
        elif os.path.isabs(a):
            if not os.path.exists(a):
                probs.append(f"{where}: {a} does not exist" + (" (dangling symlink)" if os.path.islink(a) else ""))
            elif not os.access(a, os.R_OK):
                probs.append(f"{where}: {a} is not readable")
    return probs, argv


CTL_PROBE = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);"
             "p=importlib.util.module_from_spec(s);s.loader.exec_module(p);c=p._ctl();"
             "t=getattr(c,'_tls',None);"  # an older single-file ctl has the cert code itself
             "print('ok' if c is not None and (t() if t else callable(getattr(c,'ensure_cert',None))) else 'none')")


def _ctl_loads(python, proxy):
    """Does `python -I proxy` find cc_strip_ctl (its cert handling)? None if yes, else the problem."""
    try:
        r = subprocess.run([python, "-I", "-c", CTL_PROBE, proxy], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"could not run {python} -I {proxy}: {e!r}"
    if r.returncode or r.stdout.strip() != "ok":
        err = (r.stderr.strip().splitlines() or [r.stdout.strip() or f"exit {r.returncode}"])[-1]
        return (f"{proxy} run as `{python} -I` does not load cc_strip_ctl.py from its folder ({err}): "
                f"the TLS cert would never be created or renewed")
    return None


def _cat(unit):
    """`systemctl --user cat unit`: (text or None, error)."""
    try:
        r = subprocess.run(["systemctl", "--user", "cat", unit], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, repr(e)
    return (r.stdout, "") if r.returncode == 0 else (None, (r.stderr or "").strip()[:120])


def _unit_dirs(home):
    cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return [os.path.join(cfg, "systemd", "user"), os.path.join(home, ".local", "share", "systemd", "user")]


def related_units(home, main_unit):
    """{service: [timers/paths that start it]} for user services other than main_unit that are
    named cc-strip-* or run a cc_strip_* file (unit text, top-level unit dirs only)."""
    found, triggers = set(), {}
    for d in _unit_dirs(home):
        for p in sorted(glob.glob(os.path.join(d, "*.*"))):
            name, ext = os.path.basename(p), os.path.splitext(p)[1]
            if not os.path.isfile(p) or ext not in (".service", ".timer", ".path", ".socket"):
                continue
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            if ext == ".service":
                if name != main_unit and (name.startswith("cc-strip-") or "cc_strip_" in text):
                    found.add(name)
                continue
            unit = next((x.split("=", 1)[1].strip() for x in text.splitlines()
                         if x.strip().startswith("Unit=")), os.path.splitext(name)[0] + ".service")
            triggers.setdefault(unit, []).append(name)
    return {s: sorted(triggers.get(s, [])) for s in sorted(found)}


def _state(unit):
    try:
        r = subprocess.run(["systemctl", "--user", "is-enabled", unit], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def check_related(home, main_unit):
    """Problems: another unit (and what starts it) would run a missing file."""
    probs = []
    for svc, trig in related_units(home, main_unit).items():
        text, err = _cat(svc)
        if text is None:
            continue
        bad = [p for key, val, src in _unit_exec_lines(text) for p in _check_exec(key, val, src, home)[0]]
        if bad:
            by = ", ".join(f"{t}, {_state(t)}" for t in trig) or f"no timer/path unit; it is {_state(svc)}"
            probs += [f"{svc} ({by}) will fail: {b}" for b in bad]
            probs.append(f"{svc}: if it is obsolete, retire it: systemctl --user disable --now "
                         f"{' '.join(trig + [svc])}, move its unit files out of "
                         f"{_unit_dirs(home)[0]}, then systemctl --user daemon-reload")
    return probs


def doctor(proxy, unit):
    """(problems, notes). Linux: checks `systemctl --user cat` of the unit and related units;
    elsewhere just the ctl load."""
    home, probs, notes = os.path.expanduser("~"), [], []
    python = sys.executable
    text = None
    if sys.platform.startswith("linux") and shutil.which("systemctl"):
        text, err = _cat(unit)
        if text is None:
            notes.append(f"systemd: {unit} not installed ({err})")
        probs += check_related(home, unit)
    if text is not None:
        lines = _unit_exec_lines(text)
        files = [x[2:].strip() for x in text.splitlines() if x.startswith("# /")]
        notes.append("unit files: " + ", ".join(files))
        if not any(k == "ExecStart" for k, _v, _s in lines):
            probs.append(f"{unit} has no ExecStart=")
        for key, val, src in lines:
            p, argv = _check_exec(key, val, src, home)
            probs += p
            if key == "ExecStart" and argv:
                hit = [a for a in argv[1:] if a.endswith("cc_strip_proxy.py")]
                if hit:
                    python, proxy = argv[0] if os.path.isabs(argv[0]) else (shutil.which(argv[0]) or argv[0]), hit[0]
    if os.path.exists(python) and os.path.exists(proxy):
        p = _ctl_loads(python, proxy)
        probs += [p] if p else []
        if not p:
            notes.append(f"{proxy} loads cc_strip_ctl when run as {python} -I")
    return probs, notes
