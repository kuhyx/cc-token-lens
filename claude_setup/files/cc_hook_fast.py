"""What a hook needs while it has nothing to say, without the slow imports.

A hook runs on every tool call and the session waits for it (kuhy, 2026-12-24: "make each hook run for at most
100 ms"). On his laptop a bare `python3 -S -s` takes 3 ms of CPU, `import json` 20 more (all of it `re`), `pathlib`
25, `subprocess` 25. So the hook scripts decide the common case with this module, `os` and `sys`, and import the
rest only when a rule may fire. Import nothing else at the top here.
"""
import os
import sys

TAIL_BYTES = 2_000_000  # the last usage line is near the end; never read a whole multi-MB transcript
FIRST_TAIL = 65_536
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf", ".ipynb"}  # no guard rule reads these
INPUT_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


class _Context:
    """The settings of json.JSONDecoder(), as json's own C scanner reads them."""
    strict, object_hook, object_pairs_hook, array_hook, memo = True, None, None, None, {}
    parse_float, parse_int, parse_constant = float, int, float


def _scanner():
    try:
        from _json import make_scanner
        scan = make_scanner(_Context)
        return scan if scan('{"a": [1, "b"]}', 0) == ({"a": [1, "b"]}, 15) else None
    except Exception:  # another Python: json itself, only slower
        return None


_scan = _scanner()


def loads(text):
    """json.loads for a str or bytes; ValueError when it is no JSON."""
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8", "replace")
    text = text.strip(" \t\r\n")
    if _scan is None:
        import json
        return json.loads(text)
    try:
        value, end = _scan(text, 0)
    except StopIteration:
        raise ValueError("not JSON") from None
    if end != len(text):
        raise ValueError("extra data after the JSON")
    return value


def read_event():
    """The hook's event from stdin."""
    return loads(sys.stdin.buffer.read())


def size(path):
    """Bytes of a file, -1 when there is none."""
    try:
        return os.stat(path).st_size
    except (OSError, ValueError):
        return -1


def context_tokens(usage):
    """Input-side tokens of the context actually re-sent. With several inner
    steps (`iterations`) the top-level sum over-counts; the last main step is it."""
    steps = usage.get("iterations")
    if isinstance(steps, list):
        main = [s for s in steps if isinstance(s, dict) and s.get("type") == "message"]
        if main:
            usage = main[-1]
    return sum(int(usage.get(k) or 0) for k in INPUT_KEYS)


def last_call(transcript, sidechain=False):
    """(context size, model) of the last main-thread assistant call; (0, '') if none.
    `sidechain`: the transcript is a subagent's own, whose records all carry isSidechain."""
    with open(transcript, "rb") as fh:
        whole = os.fstat(fh.fileno()).st_size
        for tail in (FIRST_TAIL, TAIL_BYTES):
            fh.seek(max(0, whole - tail))
            for raw in reversed(fh.read().splitlines()):
                if b'"usage"' not in raw:
                    continue
                try:
                    rec = loads(raw)
                except ValueError:
                    continue
                msg = rec.get("message") if isinstance(rec, dict) else None
                if not isinstance(msg, dict) or msg.get("role") != "assistant" or (
                        rec.get("isSidechain") and not sidechain):
                    continue
                usage = msg.get("usage")
                if isinstance(usage, dict) and msg.get("model") != "<synthetic>":
                    return context_tokens(usage), msg.get("model") or ""
            if whole <= tail:
                break
    return 0, ""
