"""The token budget: a fresh session's first request ("hello") must not cost more than BUDGET tokens,
in either mode (interactive, `claude -p`).

`cc-token-lens budget` measures both modes (free: dry run + count_tokens); exit 1 = over budget. With --here it
uses this checkout's strip code instead of the installed one: to check a change before it goes live.
`--auto` is what the timer runs every 5 minutes. It measures when something that shapes the request changed
(Claude Code, the strip code, settings, wrapper flags), and every HOUR anyway: Anthropic can change
tool text from its side. Over budget, it optimizes:
  1. no model needed: a tool that is new in the request, sent in full, is deferred (auto_defer.json, see
     cc_strip_defer.py). It stays usable through ToolSearch. Kept only if the count drops.
  2. still over: wording grew, and shortening it without losing a fact needs a reader. It files a task with the
     diff against the last request within budget on the board named in CONFIG ({"board": url, "repo": "owner/name"}).
     With no board, or while it is down, the cc_strip_pending.py hook tells your next interactive session instead.
"""

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

BUDGET = 2300
MODEL = "claude-opus-5-6"  # the tokenizer to count with; fixed, so that numbers stay comparable
HOUR = 3600
REFILE = 72 * HOUR  # an overrun already filed is filed again if it is still there after this long
REFILE_FIXED = 24 * HOUR  # ... and one that comes back after a fix; until then the hook tells a session
ERROR_AFTER = 24 * HOUR  # failing this long (not just offline for a while) makes the unit fail
ROOT = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.join(os.path.expanduser("~"), ".claude")
STATE = os.path.join(CLAUDE, "cache", "cc_strip_proxy", "budget.json")
CONFIG = os.path.join(CLAUDE, "cc-token-lens", "budget-config.json")
CORE = {"Bash", "Edit", "Read", "ToolSearch", "Write"}  # as cc_strip_defer.CORE
AUTO_DEFER = os.path.join(CLAUDE, "cache", "cc_strip_proxy", "auto_defer.json")
UNITS = ("cc-token-budget.service", "cc-token-budget.timer")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def fingerprint():
    """Changes when a local file that shapes the request does. Dates and sizes only: runs in milliseconds."""
    h = hashlib.sha256()
    scripts = os.path.join(CLAUDE, "scripts")
    names = sorted(n for n in (os.listdir(scripts) if os.path.isdir(scripts) else []) if n.startswith("cc_strip_"))
    versions = os.path.join(os.path.expanduser("~"), ".local", "share", "claude", "versions")
    for p in [shutil.which("claude") or "", versions, AUTO_DEFER, __file__] + [os.path.join(scripts, n) for n in names] + [
            os.path.join(CLAUDE, n) for n in ("settings.json", "wrapper-flags", "min-system-prompt.txt")]:
        try:
            st = os.stat(p)
            h.update(f"{os.path.realpath(p)} {st.st_mtime_ns} {st.st_size}\n".encode())
        except OSError:
            h.update(f"{p} -\n".encode())
    return h.hexdigest()[:16]


def measure(here=False):
    """{mode: {total, parts, body, ranAs, proxy}} from web/src/lib/budget.mjs."""
    from lens_web import _node
    # in the home folder: the one place where the capture may answer Claude Code's "do you trust this folder?"
    cmd = [_node(), os.path.join(ROOT, "web", "src", "lib", "budget.mjs"), os.path.expanduser("~"), MODEL, "--parts"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=240, stdin=subprocess.DEVNULL,
                       env={**os.environ, "CC_TOKEN_LENS_PYTHON": sys.executable,
                            **({"CC_STRIP_SCRIPT": os.path.join(ROOT, "claude_setup", "files", "cc_strip_proxy.py")} if here else {})})
    if r.returncode:
        raise RuntimeError((r.stderr.strip().splitlines() or ["budget.mjs failed"])[-1][:300])
    return json.loads(r.stdout)["modes"]


def totals(modes):
    return {m: v["total"] for m, v in modes.items()}


def over(modes):
    return max(totals(modes).values()) > BUDGET


def new_tools(modes):
    """Tools sent in full that need not be: not the core ones, not an MCP server's."""
    return sorted({t["name"] for v in modes.values() for t in v["body"].get("tools") or []
                   if not t.get("defer_loading") and t["name"] not in CORE and not t["name"].startswith("mcp__")})


def as_text(body):
    """The request as lines to diff: only what costs tokens (a deferred tool is just its name in the list)."""
    out = ["system: " + json.dumps(body.get("system"), ensure_ascii=False)]
    for t in body.get("tools") or []:
        if not t.get("defer_loading"):
            out += [f"tool {t['name']}: {ln}" for ln in t.get("description", "").split("\n")]
            out += [f"tool {t['name']} param {k}: {json.dumps(v, ensure_ascii=False)}"
                    for k, v in (t.get("input_schema", {}).get("properties") or {}).items()]
    text = "\n".join(c.get("text", "") for m in body.get("messages") or []
                     for c in ([{"text": m["content"]}] if isinstance(m["content"], str) else m["content"]))
    return out + ["message: " + ln for ln in re.sub(r"\d{4}-\d\d-\d\d", "<date>", text).split("\n")]


def report(modes, good):
    """The task text: numbers per mode and part, then what changed since the last request within budget."""
    lines = [f"cc-token-lens measured a fresh session's first request over its budget of {BUDGET} tokens "
             f"({MODEL}, prompt \"hello\"). kuhy's rule (2026-12-23): when that happens, optimize it automatically.", ""]
    for m, v in modes.items():
        old = good.get(m) or {}
        lines.append(f"- {m}: {v['total']} tokens (last within budget: {old.get('total', 'unknown')}); per tool: "
                     + ", ".join(f"{k} {n} (was {(old.get('parts') or {}).get(k, 'absent')})" for k, n in v.get("parts", {}).items()))
    for m, v in modes.items():
        if v["total"] > BUDGET and good.get(m):
            d = difflib.unified_diff(as_text(good[m]["body"]), as_text(v["body"]), "within budget", "now", n=0, lineterm="")
            d = "\n".join(d)
            lines += ["", f"Changed text, {m}:", "```diff", d[:4500] + ("\n[... cut]" if len(d) > 4500 else ""), "```"]
    lines += ["", "What to do:",
              "1. `./cc-token-lens budget` shows the live numbers. Already within budget: say so and stop. "
              "`./cc-token-lens budget --here` measures with the strip code of the checkout you run it in: use it on your changes.",
              "2. Shorten what grew in claude_setup/files/cc_strip_specs*.py (tool text), cc_strip_defer.py (a tool that "
              "can load on demand) or cc_strip_context.py (messages). Keep every fact and usage hint; cut only wording. "
              "If one of our own hooks or settings added the text, fix it there.",
              "3. Add the new text to tests/test_tool_specs.py and run `python -m unittest discover -s tests`.",
              "4. Live test each changed tool with claude-opus-5-6 and claude-haiku-5-5 through a second proxy "
              "(cc_strip_proxy.py with its own CC_STRIP_PORT and HOME, CC_STRIP_CERT_DIR=~/.claude/cc_strip_proxy; then "
              "`claude -p --settings '{\"env\":{\"ANTHROPIC_BASE_URL\":\"https://127.0.0.1:<port>\"}}'`). Never restart the live one.",
              "5. Commit and push. The checkout that ~/.claude/scripts links to must have the change; the proxy reloads itself.",
              f"6. If it can't get to {BUDGET} without losing a hint or a tool, don't cut it: tell kuhy the lowest lossless number."]
    return "\n".join(lines)


def file_task(cfg, title, body):
    """Create and start a task on the todoImplementer board; returns its note id."""
    base = cfg["board"].rstrip("/")
    with urllib.request.urlopen(base + "/", timeout=15) as r:
        m = re.search(r'name="todoimpl-csrf" content="([^"]+)"', r.read().decode())
    if not m:
        raise RuntimeError("the board's page has no csrf token")
    req = urllib.request.Request(base + "/api/new-task", method="POST",
                                 data=json.dumps({"repo": cfg["repo"], "title": title, "body": body}).encode(),
                                 headers={"Content-Type": "application/json", "Origin": base, "X-Todoimpl-Token": m.group(1)})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["note"]


def defer_new_tools(modes, log):
    """Step 1. Returns the modes as they are afterwards."""
    before, names = load(AUTO_DEFER, []), new_tools(modes)
    if not names:
        return modes
    save(AUTO_DEFER, sorted({*before, *names}))
    after = measure()
    if max(totals(after).values()) >= max(totals(modes).values()):
        save(AUTO_DEFER, before)
        log(f"deferring {', '.join(names)} did not help: undone")
        return modes
    log(f"deferred {', '.join(names)}: {totals(modes)} -> {totals(after)}")
    return after


def remeasure(st, now, log):
    """The state after a new measurement and step 1."""
    fp = fingerprint()
    modes = measure()
    if over(modes):
        modes = measure()  # not a file caught half-written, or a script mid-update
    if over(modes):
        modes = defer_new_tools(modes, log)
    st = {k: v for k, v in st.items() if k not in ("error", "failing_since", "report")}
    st.update(fp=fp, at=now, budget=BUDGET, totals=totals(modes), over=over(modes))
    log(f"first request: {st['totals']}, budget {BUDGET}" + (" -> OVER" if st["over"] else ""))
    if st["over"]:
        st["report"] = report(modes, st.get("good") or {})
    else:
        st["good"] = modes
        if st.get("task"):
            st["task"] = {**st["task"], "fixed": True}
    return st


def to_file(st, now):
    """Does this overrun need a task of its own? Not when one is out already, unless it grew or was left alone."""
    task = st.get("task")
    return st.get("over") and (not task or max(st["totals"].values()) > task["total"]
                               or now - task["at"] > (REFILE_FIXED if task.get("fixed") else REFILE))


def auto(log=print, now=None):
    now, st = now or time.time(), load(STATE, {})
    if st.get("fp") != fingerprint() or now - st.get("at", 0) >= HOUR:
        try:
            st = remeasure(st, now, log)
        except (Exception, SystemExit) as e:  # offline, logged out, rate-limited, no Node: try again next time
            since = st.get("failing_since", now)
            log(f"could not measure: {e}")
            save(STATE, {**st, "error": str(e)[:300], "failing_since": since})
            return 2 if now - since > ERROR_AFTER else 0
    cfg = load(CONFIG, {})
    if to_file(st, now) and cfg.get("board") and cfg.get("repo"):
        title = f"First request is over the {BUDGET}-token budget: " + ", ".join(f"{m} {n}" for m, n in st["totals"].items())
        try:
            note = file_task(cfg, title, st["report"])
            st["task"] = {"at": now, "total": max(st["totals"].values()), "note": note}
            log(f"filed task {note}")
        except Exception as e:
            log(f"could not file a task (next run tries again): {e}")
    # nobody is on it: the hook tells the next interactive session
    st["tell"] = bool(st.get("over") and (not st.get("task") or st["task"].get("fixed")))
    save(STATE, st)
    return 0


def timer(on):
    d = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "systemd", "user")
    ctl = lambda *a: subprocess.run(["systemctl", "--user", *a]).returncode
    if not on:
        ctl("disable", "--now", UNITS[1])
    for n in UNITS:
        if on:
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(ROOT, "claude_setup", "files", n), encoding="utf-8") as f:
                text = f.read().replace("{python}", os.path.abspath(sys.executable)).replace("{lens}", os.path.join(ROOT, "cc-token-lens"))
            with open(os.path.join(d, n), "w", encoding="utf-8") as f:
                f.write(text)
        elif os.path.exists(os.path.join(d, n)):
            os.remove(os.path.join(d, n))
    ctl("daemon-reload")
    return ctl("enable", "--now", UNITS[1]) if on else 0


def main(a):
    if a.timer:
        return timer(a.timer == "on")
    if a.auto:
        return auto()
    modes = measure(a.here)
    for m, v in modes.items():
        print(f"{m:12} {v['total']:5} of {BUDGET}  " + "  ".join(f"{k} {n}" for k, n in v["parts"].items())
              + ("" if v["ranAs"] == m else f"  (measured as {v['ranAs']})") + ("" if v["proxy"] else "  (proxy not in use)"))
    if load(AUTO_DEFER, []):
        print("deferred automatically:", ", ".join(load(AUTO_DEFER, [])))
    print("OVER BUDGET" if over(modes) else "within budget")
    return int(over(modes))
