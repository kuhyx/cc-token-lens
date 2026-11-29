"""Component helpers: resolve --only/--skip, fill {placeholders} in profile values, find hooks, load cc_strip_ctl."""

import json
import os
from . import profile

from .common import CTL, FILES, GATE, GUARD, HOOK, MIN_PROMPT, TRUST, _get, _p, _python


# --------------------------------------------------------------------------
# proxy control (through the installed cc_strip_ctl.py)
# --------------------------------------------------------------------------
def _ctl(port):
    os.environ["CC_STRIP_PORT"] = str(port)
    import importlib.util
    spec = importlib.util.spec_from_file_location("cc_strip_ctl_installed", CTL if os.path.exists(CTL) else
                                                  os.path.join(FILES, "cc_strip_ctl.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------
# install
# --------------------------------------------------------------------------
def resolve(only=None, skip=None):
    comps = list(profile.ORDER)
    if only:
        bad = set(only) - set(comps)
        if bad:
            raise SystemExit(f"unknown component(s): {', '.join(sorted(bad))} (have: {', '.join(comps)})")
        comps = [c for c in comps if c in only]
    if skip:
        comps = [c for c in comps if c not in skip]
    return comps


def _fill(v, port):
    return (v.replace("{port}", str(port)).replace("{trust_pem}", TRUST)
             .replace("{remove_prompt_strings}", json.dumps(profile.REMOVE_PROMPT_STRINGS))
             .replace("{min_prompt}", MIN_PROMPT)
             .replace("{python}", '"' + _p(_python()) + '"').replace("{hook}", '"' + _p(HOOK) + '"')
             .replace("{gate}", '"' + _p(GATE) + '"').replace("{guard}", '"' + _p(GUARD) + '"'))


def _hook_script(cmd):
    """The script a hook command runs (its last quoted path): how we spot our own hooks."""
    return os.path.basename(cmd.rstrip().rstrip('"').rpartition('"')[2] or cmd.split()[-1])


def _has_hook(settings, event, script):
    groups = _get(settings, ["hooks", event])
    return isinstance(groups, list) and any(
        script in (h.get("command") or "") for g in groups if isinstance(g, dict) for h in g.get("hooks", []))
