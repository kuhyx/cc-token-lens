#!/usr/bin/env python3
"""kuhy's prompts, each kept in a file of the repo the session works in until the work is done.

kuhy (2026-12-17, cs2-guard 561c743d): a request typed while a session was busy fell through two handoffs
(a message sent mid-turn is a `queued_command` attachment; the handoff read `user` records only). His ask:
"every single prompt user asks for should be saved to a file in a repo session is working on, the 'are we
done?' hook should then ask the session did it implement all the things from the file, all the prompts;
if it did it should remove the ones it implemented, if it did not it should implement it".

So `<repo>/.claude/asks.md` (out of git: .git/info/exclude) holds every prompt of his verbatim under
`## <id> · session <sid8> · <time>`. The UserPromptSubmit hook (`cc_asks.py hook`) adds it at once; sync()
reads on in the transcript (queued messages) from the Stop hook and the handoff; a recorded prompt is never
added twice (~/.claude/cache/asks/<session>.json). hooks/done_ask_stop.py lists the open asks of this session
and those it continues; the session removes one when done (`cc_asks.py done <id>`) or marks one only kuhy
can unblock (`cc_asks.py wait <id> "why"`). The handoff lists them too.
Not recorded: task notifications, Stop hook feedback, a handoff's "Implement <file>". Board sessions
(TODOIMPL_RUN_DIR), headless runs and CC_ASKS=0 are left alone; every error fails open.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cc_continue_transcript import NOISE  # noqa: E402

try:
    import fcntl
except ImportError:  # Windows: no lock
    fcntl = None

CACHE = Path(os.environ.get("CC_ASKS_CACHE") or Path.home() / ".claude/cache/asks")
NAME = ".claude/asks.md"
MAX_TEXT = 8000
HEAD_RE = re.compile(r"^## ([0-9a-f]{6}) · session (\S+) · ([^·\n]+?)(?: · waiting: (.*))?$")
TITLE = ("# kuhy's prompts not done yet (a hook adds each; remove one only when it is done: "
         "python3 ~/.claude/scripts/cc_asks.py done <id>)")
IMPLEMENT_RE = re.compile(r"^Implement (.*[\\/]handoff[\\/][^\\/]+\.md)\s*$")
SKIP = ("<task-notification>", "Stop hook feedback:", "Are we done now?") + NOISE


def active(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("CC_ASKS") != "0" and not env.get("TODOIMPL_RUN_DIR")
            and env.get("CLAUDE_CODE_ENTRYPOINT", "cli") == "cli")


def root(cwd: str | Path) -> Path:
    """The git top level of `cwd`, else `cwd` itself."""
    try:
        out = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=5, check=False)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(cwd)


def asks_file(cwd: str | Path) -> Path:
    return root(cwd) / NAME


def _exclude(top: Path) -> None:
    """Keep the file out of git without touching the repo's .gitignore."""
    try:
        out = subprocess.run(["git", "-C", str(top), "rev-parse", "--git-common-dir"], capture_output=True,
                             text=True, timeout=5, check=False)
        if out.returncode != 0:
            return
        ex = (top / out.stdout.strip()) / "info" / "exclude"
        have = ex.read_text() if ex.exists() else ""
        if f"/{NAME}*" not in have.split("\n"):  # the file and its .tmp
            ex.parent.mkdir(parents=True, exist_ok=True)
            ex.write_text(have + ("" if have.endswith("\n") or not have else "\n") + f"/{NAME}*\n")
    except (OSError, subprocess.SubprocessError):
        pass


def clean(text: str) -> str:
    """The prompt as he typed it; '' when it is no ask of his."""
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text or "", flags=re.S).strip()
    if not text or IMPLEMENT_RE.match(text) or any(m in text[:300] for m in SKIP):
        return ""
    return text


def key(session: str, text: str) -> str:
    return hashlib.sha1(f"{session}\n{' '.join(text.split())}".encode()).hexdigest()


def _content_text(content) -> str:
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return ""
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return content if isinstance(content, str) else ""


def prompt_of(rec: dict) -> str:
    """His text in a record: typed, or queued while the session worked."""
    if rec.get("isSidechain") or rec.get("isMeta"):
        return ""
    if rec.get("type") == "user":
        return clean(_content_text((rec.get("message") or {}).get("content")))
    att = rec.get("attachment") or {}
    if rec.get("type") == "attachment" and att.get("type") == "queued_command":
        return clean(_content_text(att.get("prompt")))
    return ""


def parse(text: str) -> list[dict]:
    """The entries of an asks file: [{id, session, when, waiting, text}]."""
    out: list[dict] = []
    for line in text.split("\n"):
        m = HEAD_RE.match(line)
        if m:
            out.append({"id": m[1], "session": m[2], "when": m[3], "waiting": m[4] or "", "body": []})
        elif out:
            out[-1]["body"].append(line)
    for e in out:
        e["text"] = "\n".join(e.pop("body")).strip()
    return out


def render(entries: list[dict]) -> str:
    parts = [TITLE, ""]
    for e in entries:
        head = f"## {e['id']} · session {e['session']} · {e['when']}" + (f" · waiting: {e['waiting']}" if e["waiting"] else "")
        parts += [head, "", e["text"], ""]
    return "\n".join(parts)


class _Locked:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        CACHE.mkdir(parents=True, exist_ok=True)  # no lock file in his repo
        self.fh = open(CACHE / f"{hashlib.sha1(str(self.path).encode()).hexdigest()[:16]}.lock", "w")
        if fcntl:
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self.fh.close()


def load(path: Path) -> list[dict]:
    try:
        return parse(path.read_text(encoding="utf-8"))
    except OSError:
        return []


def save(path: Path, entries: list[dict]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(render(entries), encoding="utf-8")
    tmp.replace(path)


def _state_file(session: str) -> Path:
    return CACHE / f"{re.sub(r'[^A-Za-z0-9_-]', '_', session or 'none')}.json"


def _state(session: str) -> dict:
    try:
        s = json.loads(_state_file(session).read_text())
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def _index(path: Path) -> None:
    idx = CACHE / "files.txt"
    try:
        have = idx.read_text().split("\n") if idx.exists() else []
        if str(path) not in have:
            idx.parent.mkdir(parents=True, exist_ok=True)
            with open(idx, "a") as f:
                f.write(f"{path}\n")
    except OSError:
        pass


def add(session: str, cwd: str | Path, texts: list[str], when: float | None = None) -> list[str]:
    """Record the prompts not recorded before for this session; their ids."""
    texts = [t for t in (clean(x) for x in texts) if t]
    if not texts:
        return []
    path = asks_file(cwd)
    with _Locked(_state_file(session)):
        st = _state(session)
        seen = set(st.get("keys") or [])
        new = [(key(session, t), t) for t in texts]
        new = [(k, t) for i, (k, t) in enumerate(new) if k not in seen and k not in {x for x, _ in new[:i]}]
        if not new:
            return []
        with _Locked(path):
            entries = load(path)
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(when or time.time()))
            for k, t in new:
                body = t if len(t) <= MAX_TEXT else t[:MAX_TEXT] + f"\n[... {len(t) - MAX_TEXT} chars cut: the whole text is in the session's transcript]"
                entries.append({"id": k[:6], "session": session[:8], "when": stamp, "waiting": "", "text": body})
            save(path, entries)
        st["keys"] = sorted(seen | {k for k, _ in new})
        _state_file(session).write_text(json.dumps(st))
    _exclude(root(cwd))
    _index(path)
    return [k[:6] for k, _ in new]


def sync(session: str, transcript: str | Path, cwd: str | Path) -> list[str]:
    """Record what the transcript holds that was not recorded yet, reading on from where the last call stopped."""
    p = Path(transcript)
    st = _state(session)
    start = int(st.get("offset") or 0)
    texts: list[str] = []
    try:
        size = p.stat().st_size
        start = start if start <= size else 0
        with open(p, "rb") as f:
            f.seek(start)
            data = f.read()
    except OSError:
        return []
    end = start + data.rfind(b"\n") + 1  # a half-written last line is read next time
    for line in data[:end - start].decode("utf-8", "replace").split("\n"):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and (t := prompt_of(rec)):
            texts.append(t)
    ids = add(session, cwd, texts)
    with _Locked(_state_file(session)):
        st = _state(session)
        st["offset"] = end
        _state_file(session).parent.mkdir(parents=True, exist_ok=True)
        _state_file(session).write_text(json.dumps(st))
    return ids


def chain(transcript: str | Path, limit: int = 50) -> list[str]:
    """This session's id (8 chars) and those of the sessions it continues, through "Implement <handoff>"."""
    p = Path(transcript)
    out: list[str] = []
    while p and len(out) < limit:
        out.append(p.stem[:8])
        first = ""
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and rec.get("type") == "user" and not rec.get("isMeta"):
                        first = _content_text((rec.get("message") or {}).get("content")).strip()
                        if first:
                            break
        except OSError:
            break
        m = IMPLEMENT_RE.match(first)
        if not m or not Path(m[1]).name.startswith("auto-"):
            break
        try:
            old = re.search(r"Previous transcript.*?`([^`]+)`", Path(m[1]).expanduser().read_text(encoding="utf-8"))
        except OSError:
            break
        nxt = Path(old[1]) if old else None
        if not nxt or nxt.stem[:8] in out:
            break
        p = nxt
    return out


def open_asks(transcript: str | Path, cwd: str | Path) -> tuple[Path, list[dict], list[dict]]:
    """(the file, this chain's open asks, other sessions' open asks)."""
    path = asks_file(cwd)
    ours = set(chain(transcript))
    entries = load(path)
    return path, [e for e in entries if e["session"] in ours], [e for e in entries if e["session"] not in ours]


def _files(cwd: str | Path) -> list[Path]:
    here = asks_file(cwd)
    try:
        rest = [Path(x) for x in (CACHE / "files.txt").read_text().split("\n") if x]
    except OSError:
        rest = []
    return [here] + [p for p in rest if p != here]


def change(ids: list[str], cwd: str | Path, waiting: str | None = None) -> list[str]:
    """Remove (waiting None) or mark asks `ids`, in the cwd's repo file else any known one; the ids found."""
    found: list[str] = []
    for path in _files(cwd):
        if not path.exists():
            continue
        with _Locked(path):
            entries = load(path)
            hit = [e for e in entries if e["id"] in ids and e["id"] not in found]
            if not hit:
                continue
            if waiting is None:
                entries = [e for e in entries if e not in hit]
            else:
                for e in hit:
                    e["waiting"] = " ".join(waiting.split())[:300] or "kuhy"
            save(path, entries)
            found += [e["id"] for e in hit]
    return found


def summary(entries: list[dict], limit: int = 400) -> str:
    out = []
    for e in entries:
        t = " ".join(e["text"].split())
        out.append(f"- [{e['id']}] ({e['when']}{', waiting: ' + e['waiting'] if e['waiting'] else ''}) "
                   + (t if len(t) <= limit else t[:limit] + " ..."))
    return "\n".join(out)


def handoff_asks(transcript: Path, cwd: Path) -> str:
    """The handoff's section of this chain's open asks, recorded first; '' if none or on any error."""
    try:
        if not active():
            return ""
        sync(Path(transcript).stem, transcript, cwd)
        path, ours, _rest = open_asks(transcript, cwd)
    except Exception:  # noqa: BLE001  a handoff is written anyway
        return ""
    if not ours:
        return ""
    return ("## kuhy's prompts still open (do each; they stay in the repo file until done)\n\n"
            f"File: `{path}`; once one is done: `python3 ~/.claude/scripts/cc_asks.py done <id>`.\n"
            + summary(ours, 600))


def hook() -> int:
    """UserPromptSubmit: record the prompt (and anything queued earlier) at once; prints nothing."""
    try:
        if not active():
            return 0
        ev = json.load(sys.stdin)
        sid, cwd = str(ev.get("session_id") or ""), ev.get("cwd") or os.getcwd()
        if ev.get("transcript_path"):
            sync(sid, ev["transcript_path"], cwd)
        add(sid, cwd, [str(ev.get("prompt") or "")])
    except Exception:  # noqa: BLE001  fail open
        return 0
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: cc_asks.py done <id>... | wait <id> <why> | list | hook")
        return 0 if argv else 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "hook":
        return hook()
    if cmd == "list":
        path = asks_file(os.getcwd())
        print(f"{path}:\n{summary(load(path)) or '(none open)'}")
        return 0
    if cmd == "done" and rest:
        found = change(rest, os.getcwd())
    elif cmd == "wait" and len(rest) >= 2:
        found = change(rest[:1], os.getcwd(), " ".join(rest[1:]))
    else:
        print("usage: cc_asks.py done <id>... | wait <id> <why> | list | hook", file=sys.stderr)
        return 2
    missing = [i for i in (rest if cmd == "done" else rest[:1]) if i not in found]
    print(f"{cmd}: {' '.join(found) or '-'}" + (f"; not found: {' '.join(missing)}" if missing else ""))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
