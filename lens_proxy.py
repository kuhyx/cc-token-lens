"""cc-token-lens: what cc_strip_proxy changed (its strip functions and its log)."""
from __future__ import annotations

import os


# --------------------------------------------------------------------------
# cc_strip_proxy: Claude Code writes each request to the transcript BEFORE the
# local proxy (~/.claude/scripts/cc_strip_proxy.py) removes the Environment
# message and the userEmail reminder. The proxy logs the response msg_id of
# every request it changed; for exactly those requests we re-apply the proxy's
# own strip_messages() so the lens shows what was really sent.
# --------------------------------------------------------------------------
PROXY_SCRIPT = os.path.expanduser("~/.claude/scripts/cc_strip_proxy.py")


PROXY_LOG = os.path.expanduser("~/.claude/cache/cc_strip_proxy/stripped.log")


_proxy = {"mod": None, "loaded": False, "sig": None, "ids": {}}


def _proxy_strip_fn():
    if not _proxy["loaded"]:
        _proxy["loaded"] = True
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("cc_strip_proxy", PROXY_SCRIPT)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _proxy["mod"] = mod
        except Exception:
            _proxy["mod"] = None
    return _proxy["mod"].strip_messages if _proxy["mod"] else None


def _proxy_strip_tools_fn():
    _proxy_strip_fn()  # loads the module
    return getattr(_proxy["mod"], "strip_tools", None) if _proxy["mod"] else None


def _proxy_defer_fn():
    _proxy_strip_fn()  # loads the module
    return getattr(_proxy["mod"], "defer_tools", None) if _proxy["mod"] else None


def _proxy_strip_system_fn():
    _proxy_strip_fn()  # loads the module
    return getattr(_proxy["mod"], "strip_system", None) if _proxy["mod"] else None


def proxy_stats(msg_id):
    """{'env': n, 'email': n} if cc_strip_proxy changed the request that produced msg_id."""
    if not msg_id:
        return None
    try:
        st = os.stat(PROXY_LOG)
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    if sig != _proxy["sig"]:
        ids = {}
        with open(PROXY_LOG, errors="replace") as f:
            for line in f:
                p = line.split()
                if len(p) >= 3 and p[0].startswith("msg_"):
                    try:
                        ids[p[0]] = {k: int(v) for k, v in (x.split("=", 1) for x in p[1:])}
                    except ValueError:
                        continue
        _proxy["ids"], _proxy["sig"] = ids, sig
    return _proxy["ids"].get(msg_id)
