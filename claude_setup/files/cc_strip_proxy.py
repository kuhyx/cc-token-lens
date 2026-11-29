#!/usr/bin/env python3
"""cc_strip_proxy: local TLS proxy that deletes context blocks Claude Code has no switch for.

Claude Code -> https://127.0.0.1:PORT (ANTHROPIC_BASE_URL) -> https://api.anthropic.com
On POST /v1/messages it removes, before forwarding:
  * the "# Environment" / "# Environment update" message (cwd, git, OS, model, date...)
  * the "# userEmail" section of the account-context <system-reminder>
  * the EndConversation tool definition (permissions.deny doesn't remove it)
  * the per-mode wording of the Bash/Monitor tools, so -p and interactive match
  * the -p (Agent SDK) identity line, replaced by the interactive Claude Code one
  * long tool texts (Bash), replaced piece by piece with shorter wording (TOOL_SPECS);
    pieces it doesn't know are sent as they are and listed in pending.json, which a
    UserPromptSubmit hook (~/.claude/hooks/cc_strip_pending.py) puts in front of the model
Everything else (headers incl. auth, system prompt, tools, other endpoints, the
streamed response) passes through untouched. If a body can't be parsed it is
forwarded as-is, so the proxy never blocks a request.

Both hops are TLS. The local hop uses ~/.claude/cc_strip_proxy/{cert,key}.pem, a
self-signed CA:FALSE certificate valid only for 127.0.0.1/localhost. Claude Code
trusts it through ~/.claude/cc_strip_proxy/trust.pem (NODE_EXTRA_CA_CERTS), which
also holds the successor cert during a renewal; see ~/.claude/scripts/cc_strip_cert.sh.

For cc-token-lens: every request this proxy changed is recorded as one line
"<response msg_id> env=N email=N tools=N text=N identity=N" in ~/.claude/cache/cc_strip_proxy/stripped.log.
The lens re-applies strip_messages()/strip_tools() (imported from this file) to those requests,
so what it shows is what was sent.

Runs as a systemd user service on Linux (Type=notify + watchdog), a launchd agent on
macOS, a Startup-folder entry on Windows, or on demand: `cc_strip_ctl.py ensure` (the
`claude` shell wrapper calls it) starts it when it isn't answering. On start it creates /
renews its cert through cc_strip_ctl.py, and checks again daily (a renewed cert is loaded
without a restart).
Reloads itself when this file changes (no manual restart): the new file must pass a
self-test in a separate interpreter first (else the old code keeps running and the error
is logged); then, once no request is in flight, the process re-execs in place and hands
its listening socket over, so no request is cut off or refused. (Windows can't hand a
socket over an exec: there the new process is started after the old one closes it.)
Env: CC_STRIP_PORT (47823), CC_STRIP_UPSTREAM (api.anthropic.com[:port]),
     CC_STRIP_UPSTREAM_CAFILE (extra CA for the upstream, for tests),
     CC_STRIP_CERT_DIR (~/.claude/cc_strip_proxy),
     CC_STRIP_KEEP_EMAIL=1 (don't strip userEmail), CC_STRIP_DUMP=<dir> (save bodies).
Logs go to stderr (journald under systemd), or to ~/.claude/cache/cc_strip_proxy/proxy.log
when there is no stderr (pythonw on Windows).
"""
import copy, hashlib, http.client, json, os, re, socket, socketserver, ssl, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("CC_STRIP_PORT", "47823"))
UPSTREAM = os.environ.get("CC_STRIP_UPSTREAM", "api.anthropic.com")
UPSTREAM_HOST, UPSTREAM_PORT = UPSTREAM, 443
if UPSTREAM.rpartition(":")[2].isdigit():  # host:port (tests use a local fake API)
    UPSTREAM_HOST, UPSTREAM_PORT = UPSTREAM.rpartition(":")[0], int(UPSTREAM.rpartition(":")[2])
UPSTREAM_CAFILE = os.environ.get("CC_STRIP_UPSTREAM_CAFILE")
KEEP_EMAIL = os.environ.get("CC_STRIP_KEEP_EMAIL") == "1"
DUMP = os.environ.get("CC_STRIP_DUMP")
CERT_DIR = os.environ.get("CC_STRIP_CERT_DIR") or os.path.expanduser("~/.claude/cc_strip_proxy")
CACHE_DIR = os.path.expanduser("~/.claude/cache/cc_strip_proxy")
STRIPPED_LOG = os.path.join(CACHE_DIR, "stripped.log")
HOP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding",
       "proxy-connection", "te", "trailer", "upgrade", "accept-encoding"}

REMINDER_HEAD = "<system-reminder>\nAs you answer the user's questions, you can use the following context:\n"
EMAIL_RE = re.compile(r"# userEmail\n.*?(?=\n# |\n\nClaude Code attached this context)", re.S)
EMPTY_REMINDER_RE = re.compile(re.escape(REMINDER_HEAD) + r"\s*\n*Claude Code attached this context.*?</system-reminder>\n?", re.S)
MSG_ID_RE = re.compile(rb'"id"\s*:\s*"(msg_[A-Za-z0-9_-]+)"')


# --------------------------------------------------------------------------
# stripping (also imported by cc-token-lens: keep it a pure function)
# --------------------------------------------------------------------------
def _texts(content):
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]


def _is_env(msg):
    t = _texts(msg.get("content", []))
    return bool(t) and all(x.startswith(("# Environment\n", "# Environment update")) for x in t)


def _strip_email(text):
    if "# userEmail\n" not in text:
        return text
    text = EMAIL_RE.sub("", text, count=1)
    text = re.sub(r"(following context:\n)\n+", r"\1", text)
    return EMPTY_REMINDER_RE.sub("", text)  # nothing else left in the reminder -> drop it


def strip_messages(messages, keep_email=KEEP_EMAIL):
    """Return (new_messages, stats). Does not modify the input."""
    stats = {"env": 0, "email": 0}
    out = []
    for m in messages:
        if _is_env(m):
            stats["env"] += 1
            continue
        c = m.get("content")
        if not keep_email and isinstance(c, list):
            nc = []
            for b in c:
                if isinstance(b, dict) and b.get("type") == "text" and "# userEmail\n" in b.get("text", ""):
                    t = _strip_email(b["text"])
                    stats["email"] += 1
                    if not t.strip():
                        continue
                    b = {**b, "text": t}
                nc.append(b)
            if not nc:
                continue
            m = {**m, "content": nc}
        out.append(m)
    # dropping a message can leave two user turns in a row; merge them like the API does
    merged = []
    for m in out:
        if merged and merged[-1].get("role") == m.get("role") == "user":
            a, b = merged[-1]["content"], m["content"]
            a = [{"type": "text", "text": a}] if isinstance(a, str) else list(a)
            b = [{"type": "text", "text": b}] if isinstance(b, str) else list(b)
            merged[-1] = {**merged[-1], "content": a + b}
        else:
            merged.append(m)
    return merged, stats


# --------------------------------------------------------------------------
# tool definitions (also imported by cc-token-lens: keep it a pure function)
# --------------------------------------------------------------------------
# permissions.deny does not remove EndConversation from the request, so drop it here.
DROP_TOOLS = frozenset({"EndConversation"})
# Claude Code words Bash and Monitor differently in `claude -p` and interactive mode.
# Rewrite both to the same, shorter wording: Bash as in interactive mode, Monitor as in
# -p mode (interactive adds a PushNotification paragraph; that tool is denied anyway,
# and states a 30 min cap instead of 10).
# (Bash is handled by TOOL_SPECS below, which also makes both modes identical.)
TOOL_TEXT_SUBS = {
    "Monitor": [
        ("\n\nWhen an event lands that the user would want to act on now — an error appeared, "
         "the status they were waiting on flipped — send a PushNotification. Not every event "
         "is worth a push; the ones that change what they'd do next are.", ""),
        # cap wording: use the shorter -p text (10 min) in every mode. Interactive really
        # allows 30 min; the model just re-arms a little more often there.
        ("(default 5 minutes, at most 30 minutes)", "(default 5 minutes, at most 10 minutes)"),
        ("Deadlines above 1800000ms are capped to 1800000ms.",
         "Deadlines above 600000ms are capped to 600000ms."),
    ],
}


# Identity line (system block 0): `claude -p` sends the Agent SDK one. Send the
# interactive one in every mode. Only an exact whole-block match is replaced.
IDENTITY_SUBS = {
    "You are a Claude agent, built on Anthropic's Claude Agent SDK.":
        "You are Claude Code, Anthropic's official CLI for Claude.",
}


def strip_system(system):
    """Return (new_system, stats). Does not modify the input."""
    stats = {"identity": 0}
    if isinstance(system, str):
        if system in IDENTITY_SUBS:
            stats["identity"] = 1
            return IDENTITY_SUBS[system], stats
        return system, stats
    out = []
    for b in system or []:
        if isinstance(b, dict) and b.get("type") == "text" and b.get("text") in IDENTITY_SUBS:
            b = {**b, "text": IDENTITY_SUBS[b["text"]]}
            stats["identity"] += 1
        out.append(b)
    return out, stats


def _sub_strings(x, subs, hits):
    if isinstance(x, str):
        for old, new in subs:
            if old in x:
                x = x.replace(old, new)
                hits[0] += 1
        return x
    if isinstance(x, dict):
        return {k: _sub_strings(v, subs, hits) for k, v in x.items()}
    if isinstance(x, list):
        return [_sub_strings(v, subs, hits) for v in x]
    return x


# --------------------------------------------------------------------------
# Shorter tool definitions, piece by piece (written against Claude Code 2.1.332).
# The description is handled line by line and every parameter description on its
# own: each piece whose original text is known gets its short version; anything
# else (a new line, a reworded line, a new parameter) is sent VERBATIM, so an update
# never loses information. Only the reworded part costs its full size, and the
# proxy lists it in pending.json; the cc_strip_pending.py hook makes the model tell the
# user, so the table below gets extended.
#   "lines":      {exact original line: short line | "" (drop) | fn(ctx) -> str|None}
#   "line_res":   [(regex, fn(match, ctx) -> short line | "")]   full-line match
#   "params":     {param: {exact original description: short | DROP}}
#   "param_res":  {param: [(regex, fn(match, ctx) -> short | DROP)]}
# A fn returning KEEP sends the original on purpose. ctx = {"names": set of tool names
# in this request, "vars": values captured from earlier pieces}.
# --------------------------------------------------------------------------
DROP = object()  # remove the parameter's description (the parameter itself stays)
KEEP = object()  # known text, deliberately sent as it is (not reported)

_BASH_BG = ("- `run_in_background`: runs detached; you're notified when it exits (don't poll its "
            "output). No `&` needed. Foreground `sleep` is blocked: to wait on a condition, "
            "background an until-loop.")


def _bash_timeout_line(m, ctx):
    ctx["vars"]["bash_timeout_default"] = m.group(1)
    return ""  # folded into the `timeout` parameter description


def _bash_timeout_param(m, ctx):
    d = ctx["vars"].get("bash_timeout_default")
    return f"Milliseconds (default {d}, max {m.group(1)} in the foreground)" if d else \
        f"Milliseconds (max {m.group(1)} in the foreground)"


TOOL_SPECS = {
    "Bash": {
        "lines": {
            "Executes a bash command and returns its output.":
                "Run a bash command and return its output.",
            "- `cd` carries to the next call only in the main session, if the command succeeds and "
            "ends inside the working directories. Outside them the shell returns to the start folder; "
            "otherwise it stays where it was. Prefer absolute paths — `cd` in a compound command can "
            "trigger a permission prompt. Shell state (env vars, functions) does not persist; the shell "
            "is initialized from the user's profile.":
                "- `cd` carries to the next call if the command succeeds and ends inside the working "
                "directories (outside them: back to the start folder; on failure: unchanged). Prefer "
                "absolute paths: `cd` in a compound command can trigger a permission prompt. Env vars "
                "and functions don't persist.",
            "- IMPORTANT: Avoid using this tool to run `cat`, `head`, `tail`, `sed`, `awk`, or `echo` "
            "commands, unless explicitly instructed or after you have verified that a dedicated tool "
            "cannot accomplish your task. Instead, use the appropriate dedicated tool as this will "
            "provide a much better experience for the user.":
                # only true while Read and Edit exist; otherwise keep the original
                lambda ctx: "- View and edit files with Read/Edit, not cat/head/tail/sed/awk."
                if {"Read", "Edit"} <= ctx["names"] else KEEP,
            "- Command output is displayed to you, not reliably to the user.":
                "- The user may not see command output.",
            # interactive wording
            "- `run_in_background` runs the command detached: it keeps running across turns and "
            "re-invokes you when it exits. No `&` needed. You will be notified when it exits — do not "
            "poll its output file while waiting. Foreground `sleep` is blocked; use Monitor with an "
            "until-loop to wait on a condition.": _BASH_BG,
            # `claude -p` wording (same short text, so both modes send the same request)
            "- `run_in_background` runs the command detached: it keeps running across turns and "
            "re-invokes you when it exits. With it, `timeout` is how long the command may run in the "
            "background (default 600000, max 7200000); at that limit it is stopped and you are "
            "re-invoked. No `&` needed. Foreground `sleep` is blocked; use Monitor with an until-loop "
            "to wait on a condition.": _BASH_BG,
        },
        "line_res": [
            (re.compile(r"- `timeout` is in milliseconds: default (\d+), max (\d+) for a foreground command\."),
             _bash_timeout_line),
        ],
        "params": {
            "command": {"The command to execute": "Command to run"},
            "description": {
                "Clear, concise description of what this command does in active voice. Never use words "
                "like \"complex\" or \"risk\" in the description - just describe what it does.\n\nSay what "
                "the command does in plain words: do not echo the command's text, its flags, or file paths "
                "- the user reads this description, often without seeing the command.\n\nFor simple "
                "commands (git, npm, standard CLI tools), keep it brief (5-10 words):\n- ls → \"List files "
                "in current directory\"\n- git status → \"Show working tree status\"\n- npm install → "
                "\"Install package dependencies\"\n\nFor commands that are harder to parse at a glance "
                "(piped commands, obscure flags, etc.), add enough context to clarify what it does:\n- "
                "find . -name \"*.tmp\" -exec rm {} \\; → \"Find and delete all .tmp files recursively\"\n- "
                "git reset --hard origin/main → \"Discard all local changes and match remote main\"\n- "
                "curl -s url | jq '.data[]' → \"Fetch JSON from URL and extract data array elements\"":
                    "Shown to the user, who often doesn't see the command: what it does in plain "
                    "active-voice words, ~5-10 words (more for pipelines or obscure flags). Don't echo the "
                    "command, flags or paths; avoid words like \"complex\" or \"risk\".",
            },
            "run_in_background": {  # covered by the tool description
                "Set to true to run this command in the background.": DROP,
                "Set to true to run this command in the background. With it, `timeout` limits how long "
                "the command may run in the background before it is stopped (default 600000 ms, max "
                "7200000 ms).": DROP,
            },
            # the parameter always stays (a sandbox may be on); its name says what it does
            "dangerouslyDisableSandbox": {
                "Set this to true to dangerously override sandbox mode and run commands without "
                "sandboxing.": DROP,
            },
        },
        "param_res": {
            "timeout": [(re.compile(r"Optional timeout in milliseconds \(max (\d+) for a foreground command\)"),
                         _bash_timeout_param)],
        },
    },
    "Read": {
        "lines": {
            "Reads a file from the local filesystem.": "Reads a local file.",
            # the file_path parameter says it
            "- `file_path` must be an absolute path.": "",
            "- When you already know which part of the file you need, only read that part. This can "
            "be important for larger files.":
                "- If you know which part you need, read only that part (offset/limit).",
            # line numbers start at 1 also tells the model how `offset` counts (checked: 1 = first line)
            "- Results are returned using cat -n format, with line numbers starting at 1":
                "- Output is cat -n format (line numbers start at 1).",
            # PDF range examples and the 20-page max are in the `pages` parameter
            "- Reads images (PNG, JPG, …) and presents them visually. Reads PDFs via the `pages` "
            "parameter (e.g. \"1-5\", max 20 pages/request; required for PDFs over 10 pages). Reads "
            "Jupyter notebooks (.ipynb) as cells with outputs.":
                "- Images (PNG, JPG, …) are shown visually; Jupyter notebooks (.ipynb) return cells "
                "with outputs; PDFs over 10 pages require `pages`.",
            # a missing file giving an error is obvious; what helps is: no directories, empty is not a failure
            "- Reading a directory, a missing file, or an empty file returns an error or system "
            "reminder rather than content.":
                "- Directories can't be read (use ls); an empty file returns a notice instead of content.",
            # name only the edit tools this request has (Write is often denied/deferred)
            "- Do NOT re-read a file you just edited to verify — Edit/Write would have errored if the "
            "change failed, and the harness tracks file state for you.":
                lambda ctx: "- Don't re-read a file to verify an edit: "
                + ("Edit/Write error" if "Write" in ctx["names"] else "Edit errors")
                + " if it fails, and the file stays tracked for further edits.",
        },
        "line_res": [
            (re.compile(r"- Reads up to (\d+) lines by default\."),
             lambda m, ctx: f"- Returns the first {m.group(1)} lines by default."),
        ],
        "params": {
            "file_path": {"The absolute path to the file to read": "Absolute path to the file."},
            # "Only provide if the file is too large" contradicted the read-only-what-you-need line
            "offset": {
                "The line number to start reading from. Only provide if the file is too large to read at once":
                    "Line number to start from (1 = first line).",
            },
            "limit": {
                "The number of lines to read. Only provide if the file is too large to read at once.":
                    "Max lines to read.",
            },
            "pages": {
                "Page range for PDF files (e.g., \"1-5\", \"3\", \"10-20\"). Only applicable to PDF files. "
                "Maximum 20 pages per request.":
                    "PDF page range, e.g. \"1-5\" or \"3\". Max 20 pages per call.",
            },
            "allow_large": {
                "Set to true to read a text file, or a line range of one, that is over the usual size "
                "limits, up to what still fits in your context. Only use this when you genuinely need all "
                "of it or the user asked for the whole file; otherwise read it in parts with offset and "
                "limit, or search it.":
                    "Bypass the size limit for a text file or line range (still capped by remaining "
                    "context). Use only if you need all of it or the user asked; otherwise page with "
                    "offset/limit or search.",
            },
        },
    },
    "Edit": {
        "lines": {
            "Performs exact string replacement in a file.": KEEP,  # already minimal
            "- You must Read the file in this conversation before editing, or the call will fail.":
                "- Read the file in this conversation first, or the edit fails.",
            # replace_all is folded in here, so its own line and parameter description go
            "- `old_string` must match the file exactly, including indentation, and be unique — the "
            "edit fails otherwise. Strip the Read line prefix (line number + tab) before matching.":
                "- The edit fails unless `old_string` matches exactly (including indentation) and is "
                "unique (`replace_all` replaces every occurrence instead). Strip the Read line prefix "
                "(line number + tab).",
            "- `replace_all: true` replaces every occurrence instead.": "",
        },
        "params": {
            "file_path": {"The absolute path to the file to modify": "Absolute path to the file."},
            "old_string": {"The text to replace": DROP},  # the name says it
            "new_string": {
                "The text to replace it with (must be different from old_string)":
                    "Must differ from old_string.",
            },
            # covered by the description line; "default": false stays in the schema
            "replace_all": {"Replace all occurrences of old_string (default false)": DROP},
        },
    },
}

MAX_SAFE_INTEGER =9007199254740991  # zod's default integer bound: no meaning for the model


def _apply(value, ctx):
    return value(ctx) if callable(value) else value


def _apply_spec(t, spec, ctx, unmatched):
    """Return (new_tool, n_replaced). Unknown pieces are kept as they are and listed in unmatched."""
    name, n = t.get("name"), 0
    pieces = []  # (text, known)
    for line in (t.get("description") or "").split("\n"):
        new = None
        if line in spec.get("lines", {}):
            new = _apply(spec["lines"][line], ctx)
        else:
            for rx, fn in spec.get("line_res", []):
                m = rx.fullmatch(line)
                if m:
                    new = fn(m, ctx)
                    break
        if new is None or new is KEEP:
            pieces.append((line, new is KEEP or not line.strip()))
            if new is None and line.strip():
                unmatched.append((name, f"description line: {line}"))
        else:
            n += 1
            if new:
                pieces.append((new, True))
    # blank lines only survive next to text that was kept as it is (keeps its layout)
    out_lines = []
    for i, (txt, known) in enumerate(pieces):
        if not txt.strip():
            near = [k for _, k in pieces[max(0, i - 1):i] + pieces[i + 1:i + 2] if _.strip()]
            if all(near):
                continue
        out_lines.append(txt)
    schema = copy.deepcopy(t.get("input_schema") or {})
    schema.pop("$schema", None)  # JSON-schema dialect URL: no meaning for the model
    for pname, prop in (schema.get("properties") or {}).items():
        if isinstance(prop, dict) and prop.get("maximum") == MAX_SAFE_INTEGER:
            del prop["maximum"]
        if not isinstance(prop, dict) or "description" not in prop:
            continue
        d, new = prop["description"], None
        known = spec.get("params", {}).get(pname, {})
        if d in known:
            new = _apply(known[d], ctx)
        else:
            for rx, fn in spec.get("param_res", {}).get(pname, []):
                m = rx.fullmatch(d)
                if m:
                    new = fn(m, ctx)
                    break
        if new is None or new is KEEP:
            if new is None:
                unmatched.append((name, f"parameter {pname}: {d}"))
            continue
        n += 1
        if new is DROP:
            del prop["description"]
        else:
            prop["description"] = new
    return {**t, "description": "\n".join(out_lines).strip("\n"), "input_schema": schema}, n


def strip_tools(tools, unmatched=None):
    """Return (new_tools, stats). Does not modify the input. Pieces of a TOOL_SPECS tool that
    were sent unshortened (unknown text) are appended to `unmatched` as (tool, text) if given."""
    stats = {"tools": 0, "text": 0, "rewrite": 0, "kept": 0}
    unmatched = [] if unmatched is None else unmatched
    names = {t.get("name") for t in tools or [] if isinstance(t, dict)} - DROP_TOOLS
    ctx = {"names": names, "vars": {}}
    out = []
    for t in tools or []:
        name = t.get("name") if isinstance(t, dict) else None
        if name in DROP_TOOLS:
            stats["tools"] += 1
            continue
        subs = TOOL_TEXT_SUBS.get(name)
        if subs:
            hits = [0]
            t = _sub_strings(t, subs, hits)
            stats["text"] += hits[0]
        spec = TOOL_SPECS.get(name)
        if spec:
            before = len(unmatched)
            t, n = _apply_spec(t, spec, ctx, unmatched)
            stats["rewrite"] += n
            stats["kept"] += len(unmatched) - before
        out.append(t)
    return out, stats


# --------------------------------------------------------------------------
# proxy
# --------------------------------------------------------------------------
_tls = threading.local()
_up_ctx = ssl.create_default_context()
if UPSTREAM_CAFILE:
    _up_ctx.load_verify_locations(UPSTREAM_CAFILE)
_log_lock = threading.Lock()


def _log(line):
    if sys.stderr is not None:
        print(line, file=sys.stderr, flush=True)  # -> journald / terminal / log file of the spawner
        return
    try:  # pythonw: no stderr
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(os.path.join(CACHE_DIR, "proxy.log"), "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def _record(msg_id, st):
    with _log_lock:
        os.makedirs(os.path.dirname(STRIPPED_LOG), exist_ok=True)
        with open(STRIPPED_LOG, "a") as f:
            f.write(f"{msg_id} " + " ".join(f"{k}={v}" for k, v in st.items()) + "\n")


PENDING_FILE = os.path.join(CACHE_DIR, "pending.json")


def _update_pending(present, unmatched):
    """pending.json = {tool: [texts sent unshortened]} for the TOOL_SPECS tools of the latest
    request that carried them. Read by ~/.claude/hooks/cc_strip_pending.py, which tells the
    model (and so the user) about it. Tools fixed in TOOL_SPECS drop out on the next request."""
    by_tool = {t: sorted({x for n, x in unmatched if n == t}) for t in present}
    with _log_lock:
        try:
            with open(PENDING_FILE) as f:
                cur = json.load(f)
        except (OSError, ValueError):
            cur = {}
        new = {**cur, **by_tool}
        new = {k: v for k, v in new.items() if v}
        if new == cur:
            return
        os.makedirs(os.path.dirname(PENDING_FILE), exist_ok=True)
        tmp = PENDING_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(new, f, ensure_ascii=False, indent=1)
        os.replace(tmp, PENDING_FILE)
    if new:
        _log(f"tool text sent unshortened: {sum(map(len, new.values()))} piece(s), see {PENDING_FILE}")


def _conn():
    c = getattr(_tls, "c", None)
    if c is None:
        c = _tls.c = http.client.HTTPSConnection(UPSTREAM_HOST, UPSTREAM_PORT, context=_up_ctx, timeout=600)
    return c


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _proxy(self):
        if self.path == "/__cc_strip_health":  # answered locally (wrapper + watchdog)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else b""
        st = None
        if self.command == "POST" and self.path.split("?")[0].endswith("/v1/messages") and data:
            try:
                body = json.loads(data)
                body["messages"], st = strip_messages(body.get("messages", []))
                if "tools" in body:
                    unmatched = []
                    body["tools"], tst = strip_tools(body["tools"], unmatched)
                    st.update(tst)
                    present = {t.get("name") for t in body["tools"] if isinstance(t, dict)} & TOOL_SPECS.keys()
                    _update_pending(present, unmatched)
                if "system" in body:
                    body["system"], sst = strip_system(body["system"])
                    st.update(sst)
                new = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
                if DUMP:
                    os.makedirs(DUMP, exist_ok=True)
                    ts = time.time_ns()
                    open(f"{DUMP}/{ts}-in.json", "wb").write(data)
                    open(f"{DUMP}/{ts}-out.json", "wb").write(new)
                data = new
                if not any(st.values()):
                    st = None
            except Exception as e:  # never block a request
                st = None
                _log(f"passthrough ({type(e).__name__}: {e})")
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        hdrs["Host"] = UPSTREAM if UPSTREAM_PORT != 443 else UPSTREAM_HOST
        hdrs["Content-Length"] = str(len(data))
        hdrs["Accept-Encoding"] = "identity"  # so the response msg_id can be read
        for attempt in (0, 1):
            try:
                c = _conn()
                c.request(self.command, self.path, body=data, headers=hdrs)
                r = c.getresponse()
                break
            except (http.client.HTTPException, OSError) as e:
                _tls.c = None  # stale keep-alive connection: reconnect once
                if attempt:
                    _log(f"upstream error: {type(e).__name__}: {e}")
                    self.send_error(502, "cc_strip_proxy: upstream unreachable")
                    return
        try:
            self.send_response(r.status, r.reason)
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            head = b""
            while True:
                chunk = r.read1(65536)
                if not chunk:
                    break
                if st is not None and len(head) < 8192:
                    head += chunk
                    m = MSG_ID_RE.search(head)
                    if m:
                        _record(m.group(1).decode(), st)
                        st = None
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            _tls.c = None  # client went away mid-stream: drop the half-read upstream conn
            try:
                c.close()
            except Exception:
                pass

    def _counted(self):
        with _inflight_lock:
            _inflight[0] += 1
        try:
            self._proxy()
        finally:
            with _inflight_lock:
                _inflight[0] -= 1

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _counted


_inflight = [0]  # requests being handled; the reloader waits for 0
_inflight_lock = threading.Lock()


class TLSServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler, ctx, listen_fd=None):
        self._ctx = ctx
        if listen_fd is None:
            super().__init__(addr, handler)
        else:  # socket handed over by the previous process (reload)
            super().__init__(addr, handler, bind_and_activate=False)
            self.socket.close()
            self.socket = socket.socket(fileno=listen_fd)
            os.set_inheritable(listen_fd, False)
            self.server_address = self.socket.getsockname()

    def server_bind(self):
        # HTTPServer.server_bind resolves socket.getfqdn(host): a reverse DNS lookup of
        # 127.0.0.1 that hangs for a long time on macOS. The name is never used here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", self.server_address[1]

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(30)  # handshake timeout
        try:
            s = self._ctx.wrap_socket(sock, server_side=True)
        except Exception:
            sock.close()
            raise
        s.settimeout(None)
        return s, addr

    def handle_error(self, request, client_address):  # bad handshakes etc.: log one line, keep serving
        _log(f"client error from {client_address}: {sys.exc_info()[1]!r}")


def _sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect(addr)
        s.sendall(msg.encode())


def _watchdog():
    """Ping our own health endpoint over TLS; only tell systemd we're alive if it answers."""
    usec = int(os.environ.get("WATCHDOG_USEC") or 0)
    if not usec:
        return
    ctx = ssl.create_default_context(cafile=os.path.join(CERT_DIR, "cert.pem"))
    while True:
        time.sleep(usec / 1e6 / 3)
        try:
            c = http.client.HTTPSConnection("127.0.0.1", PORT, context=ctx, timeout=5)
            c.request("GET", "/__cc_strip_health")
            if c.getresponse().read() == b"ok":
                _sd_notify("WATCHDOG=1")
            c.close()
        except Exception as e:
            _log(f"watchdog ping failed: {e!r}")


SELF = os.path.abspath(__file__)
LISTEN_FD_ENV = "CC_STRIP_LISTEN_FD"
SELFTEST = ("import importlib.util,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);"
            "p=importlib.util.module_from_spec(s);s.loader.exec_module(p);"
            "p.strip_tools([{'name':'Bash','description':'x\\ny','input_schema':{'properties':"
            "{'command':{'type':'string','description':'z'}}}}],[]);"
            "p.strip_messages([{'role':'user','content':'hi'}]);p.strip_system('x')")


def _digest():
    try:
        with open(SELF, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def _reloader(srv, cur):
    """Re-exec this process when SELF changes and the new file passes SELFTEST."""
    bad = None
    while True:
        time.sleep(2)
        d = _digest()
        if d in (None, cur, bad):
            continue
        time.sleep(1)
        if _digest() != d:
            continue  # still being written
        try:
            r = subprocess.run([sys.executable, "-I", "-c", SELFTEST, SELF],
                               capture_output=True, text=True, timeout=60)
            err = None if r.returncode == 0 else (r.stderr.strip().splitlines() or ["exit %d" % r.returncode])[-1]
        except Exception as e:
            err = repr(e)
        if err:
            bad = d
            _log(f"reload skipped, new file fails self-test (old code keeps running): {err}")
            continue
        t0 = time.time()
        while _inflight[0] and time.time() - t0 < 1800:  # still serving: wait for a gap
            time.sleep(0.2)
        srv.shutdown()  # stop accepting; new connections wait in the listen backlog
        t1 = time.time()
        while _inflight[0] and time.time() - t1 < 10:
            time.sleep(0.05)
        _log(f"reloading: {SELF} changed")
        if os.name == "nt":  # no socket hand-over across processes here: close, then start the new one
            srv.server_close()
            subprocess.Popen([sys.executable] + sys.orig_argv[1:], close_fds=True,
                             creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
            os._exit(0)
        fd = srv.socket.fileno()
        os.set_inheritable(fd, True)
        os.environ[LISTEN_FD_ENV] = str(fd)
        os.execv(sys.executable, sys.orig_argv)


def _ctl():
    """cc_strip_ctl.py from the same folder (cert handling), or None if it isn't there."""
    p = os.path.join(os.path.dirname(SELF), "cc_strip_ctl.py")
    if not os.path.isfile(p):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("cc_strip_ctl", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_cert(ctx):
    ctx.load_cert_chain(os.path.join(CERT_DIR, "cert.pem"), os.path.join(CERT_DIR, "key.pem"))


def _cert_renewer(ctl, ctx):
    """Daily: renew the cert if due; a switched cert is loaded for new connections at once."""
    while True:
        time.sleep(86400)
        try:
            if ctl.ensure_cert(CERT_DIR, log=_log):
                _load_cert(ctx)
                _log("cert renewed and loaded")
        except Exception as e:
            _log(f"cert renewal failed: {e!r}")


def _write_pid():
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(os.path.join(CACHE_DIR, "proxy.pid"), "w") as f:
            f.write(f"{os.getpid()} {PORT}\n")
    except OSError:
        pass


if __name__ == "__main__":
    started_from = _digest()
    ctl = _ctl()
    if ctl:
        ctl.ensure_cert(CERT_DIR, log=_log)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    _load_cert(ctx)
    fd = os.environ.pop(LISTEN_FD_ENV, None)
    srv = TLSServer(("127.0.0.1", PORT), H, ctx, listen_fd=int(fd) if fd else None)
    _write_pid()
    threading.Thread(target=_watchdog, daemon=True).start()
    threading.Thread(target=_reloader, args=(srv, started_from), daemon=True).start()
    if ctl:
        threading.Thread(target=_cert_renewer, args=(ctl, ctx), daemon=True).start()
    _log(f"cc_strip_proxy on https://127.0.0.1:{PORT} -> https://{UPSTREAM}" + (" (reloaded)" if fd else ""))
    _sd_notify("READY=1")
    srv.serve_forever()
    while True:  # serve_forever only returns for a reload; the reloader execs us
        time.sleep(60)
