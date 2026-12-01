"""Does the lens show what really leaves the machine?

Runs a REAL Claude Code session (through your `claude` shell wrapper, like you start it) against a
private instance of the installed cc_strip_proxy that saves every body it forwards
(CC_STRIP_DUMP), then runs the lens's dry-run capture (capture.mjs + applyProxyStrip, what the
web UI shows) with the same prompt and model, and diffs the two bodies.

Spends a few Haiku tokens per mode. Usage:
    python3 tests/wire_parity.py [interactive|print ...] [--model haiku] [--keep]
Exit status 0 = identical in every mode asked for.
"""
from __future__ import annotations

import difflib
import glob
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = os.path.expanduser("~")
PROXY = os.path.join(HOME, ".claude", "scripts", "cc_strip_proxy.py")
CERT_DIR = os.path.join(HOME, ".claude", "cc_strip_proxy")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_proxy(tmp):
    """The installed proxy, on its own port, HOME in tmp (its pid file, logs and pending.json
    stay out of the real ones), saving each forwarded body to tmp/dump."""
    port = free_port()
    phome = os.path.join(tmp, "home")
    os.makedirs(phome)
    env = dict(os.environ, HOME=phome, CC_STRIP_PORT=str(port), CC_STRIP_DUMP=os.path.join(tmp, "dump"),
               CC_STRIP_CERT_DIR=CERT_DIR)
    env.pop("NOTIFY_SOCKET", None)
    env.pop("WATCHDOG_USEC", None)
    p = subprocess.Popen([sys.executable, "-I", PROXY], env=env, stdout=subprocess.DEVNULL,
                         stderr=open(os.path.join(tmp, "proxy.log"), "w"), start_new_session=True)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return p, port
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("private proxy did not start: " + open(os.path.join(tmp, "proxy.log")).read())


def dumped(tmp, marker):
    """Forwarded (-out) bodies of the main request: has the marker in its messages and tools."""
    out = []
    for f in sorted(glob.glob(os.path.join(tmp, "dump", "*-out.json"))):
        try:
            b = json.load(open(f))
        except ValueError:
            continue
        if marker in json.dumps(b.get("messages", [])) and b.get("tools"):
            out.append(b)
    return out


def real_session(tmp, port, mode, prompt, model, cwd, marker, timeout=90):
    """Start claude the way the user does: an interactive zsh, so the wrapper function applies."""
    settings = json.dumps({"env": {"ANTHROPIC_BASE_URL": f"https://127.0.0.1:{port}"}})
    args = ["claude"] + (["-p"] if mode == "print" else []) + ["--model", model, "--settings", settings, prompt]
    line = " ".join(shlex.quote(a) for a in args)
    shell = os.environ.get("SHELL", "/bin/zsh")
    if mode == "print":
        cmd = [shell, "-ic", line]
        env = dict(os.environ)
    else:
        cmd = ["script", "-qfec", f"{shlex.quote(shell)} -ic {shlex.quote(line)}", "/dev/null"]
        env = dict(os.environ, TERM="xterm-256color", COLUMNS="120", LINES="40")
    for k in list(env):  # not a child of this (possibly Claude Code) process
        if re.match(r"^CLAUDE_CODE_(SESSION_ID|CHILD_SESSION|CHILD_NOTES_DIR|MESSAGING_SOCKET|MESSAGING_TOKEN|"
                    r"SESSION_ATTENDED|EXECPATH|ENTRYPOINT)$", k) or k in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT"):
            del env[k]
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    t0 = time.time()
    try:
        while time.time() - t0 < timeout:
            got = dumped(tmp, marker)
            if got and transcript_of(marker, answered=True):
                return got[0]
            if p.poll() is not None and mode == "print":
                break
            time.sleep(0.3)
        got = dumped(tmp, marker)
        if got:
            return got[0]
        raise RuntimeError(f"{mode}: no request reached the proxy")
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass


def transcript_of(marker, answered=False):
    """The session transcript (~/.claude/projects) holding the marker; with answered=True only once
    the response to it is written too (the lens needs its msg id to find the proxy's log line)."""
    for f in sorted(glob.glob(os.path.join(HOME, ".claude", "projects", "*", "*.jsonl")),
                    key=os.path.getmtime, reverse=True)[:40]:
        try:
            txt = open(f, encoding="utf-8").read()
        except OSError:
            continue
        i = txt.find(marker)
        if i >= 0 and (not answered or '"requestRef"' in txt[i:]):
            return f
    return None


def transcript_body(tmp, marker):
    """What the lens's session view shows for the main request: Session.wire_body(), with the
    private proxy's stripped.log standing in for the real one."""
    sys.path.insert(0, ROOT)
    import lens_proxy
    from lens_session import Session
    lens_proxy.PROXY_LOG = os.path.join(tmp, "home", ".claude", "cache", "cc_strip_proxy", "stripped.log")
    path = transcript_of(marker, answered=True)
    if not path:
        raise RuntimeError("no transcript holds the prompt")
    s = Session(path)
    s.refresh()
    for rid in s.requests:
        system, tools, msgs = s.wire_body(rid)
        if tools and marker in json.dumps(msgs):
            clean = [{k: v for k, v in m.items() if not k.startswith("_")} for m in msgs]
            return {"system": system, "tools": tools, "messages": clean}, path
    raise RuntimeError(f"no request with the prompt in {path}")


LENS = r"""
import {capture} from '%s/web/src/lib/capture.mjs';
import {applyProxyStrip} from '%s/web/src/lib/proxy.mjs';
const [cwd, mode, prompt, extra] = process.argv.slice(1);
const r = await capture({cwd, mode, prompt, extraFlags: JSON.parse(extra)});
if (!r.main) { console.error('no main request'); process.exit(1); }
process.stdout.write(JSON.stringify(applyProxyStrip(r.main.body).body));
"""


def lens_capture(mode, prompt, model, cwd):
    js = LENS % (ROOT, ROOT)
    r = subprocess.run(["node", "--input-type=module", "-e", js, cwd, mode, prompt, json.dumps(["--model", model])],
                       capture_output=True, text=True, timeout=180, cwd=ROOT)
    if r.returncode:
        raise RuntimeError(f"lens capture ({mode}) failed: {r.stderr[-2000:]}")
    return json.loads(r.stdout)


VOLATILE = [
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<uuid>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), "<date>"),
    (re.compile(r"\b\d{1,2}:\d{2}(:\d{2})?\b"), "<time>"),
]


def normal(body):
    b = {k: v for k, v in body.items() if k != "metadata"}
    # safeguards = the auto-mode classifier's context, not model input. Its git_state is a race:
    # "pending" or filled in, depending on whether `git status` finished before the request.
    for g in b.get("safeguards") or []:
        (g.get("classifier_context") or {}).pop("git_state", None)
    s = json.dumps(b, indent=1, ensure_ascii=False, sort_keys=True)
    for rx, rep in VOLATILE:
        s = rx.sub(rep, s)
    return s


def summary(body):
    tools = [t.get("name") + ("(deferred)" if t.get("defer_loading") else "") for t in body.get("tools", [])]
    return f"tools={tools}"


def no_cache_marks(o):
    """Without cache_control: the transcript doesn't record where Claude Code put the cache
    breakpoints, and they aren't tokens."""
    if isinstance(o, dict):
        return {k: no_cache_marks(v) for k, v in o.items() if k != "cache_control"}
    return [no_cache_marks(v) for v in o] if isinstance(o, list) else o


def report(what, sent, shown, cache_marks=True):
    if not cache_marks:
        sent, shown = no_cache_marks(sent), no_cache_marks(shown)
    a, b = normal(sent), normal(shown)
    if a == b:
        print(f"[{what}] IDENTICAL  ({summary(sent)})")
        return 0
    print(f"[{what}] DIFFERENT")
    print("  sent: " + summary(sent))
    print("  lens: " + summary(shown))
    for l in list(difflib.unified_diff(a.splitlines(), b.splitlines(), "sent", "lens", n=1, lineterm=""))[:200]:
        print("  " + l[:300])
    return 1


def main(argv):
    modes = [a for a in argv if a in ("interactive", "print")] or ["interactive", "print"]
    model = argv[argv.index("--model") + 1] if "--model" in argv else "haiku"
    keep = "--keep" in argv
    cwd = ROOT
    tmp = tempfile.mkdtemp(prefix="cctl-wire-")
    proxy, port = start_proxy(tmp)
    bad = 0
    try:
        for mode in modes:
            marker = "WIRE" + uuid.uuid4().hex[:8]
            prompt = f"Reply with the single word ok. {marker}"
            sent = real_session(tmp, port, mode, prompt, model, cwd, marker)
            shown = lens_capture(mode, prompt, model, cwd)
            json.dump(sent, open(os.path.join(tmp, f"{mode}-sent.json"), "w"), indent=1)
            json.dump(shown, open(os.path.join(tmp, f"{mode}-lens.json"), "w"), indent=1)
            bad += report(f"{mode} dry run", sent, shown)
            tr, path = transcript_body(tmp, marker)
            json.dump(tr, open(os.path.join(tmp, f"{mode}-transcript.json"), "w"), indent=1)
            bad += report(f"{mode} session view", {k: sent.get(k) for k in tr}, tr, cache_marks=False)
            if not keep:  # the probe's own transcript: not a session of yours
                os.remove(path)
    finally:
        os.killpg(proxy.pid, signal.SIGKILL)
        if keep or bad:
            print("bodies kept in", tmp)
        else:
            shutil.rmtree(tmp, True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
