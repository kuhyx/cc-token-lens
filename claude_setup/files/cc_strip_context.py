"""cc_strip_proxy: Environment facts and remember memory files cut out of the combined system message."""

import re


# Newer Claude Code sends hook output, Environment, agent list and MCP instructions as ONE
# system-role message, so _is_env never sees a standalone Environment message. Cut the
# facts out of it in place (unknown bullets, e.g. the untrusted-download guidance, stay).
ENV_PARA_RE = re.compile(r"# Environment\n(.*?)\n\n(You are powered by the model named [^\n]*\n\n)?", re.S)
ENV_FACT_RE = re.compile(r"^(?:You have been invoked in the following environment: ?| - (?:Primary working directory"
                         r"|Is a git repository|Additional working directories|Platform|Shell|OS Version):.*|  +- .*)\n",
                         re.M)
# remember plugin's "=== MEMORY ===" file sections we don't want every session (no plugin switch);
# the files stay on disk and its header still names them, so the model can grep them.
MEMORY_DROP_RE = re.compile(r"--- (?:recent|archive)\.md ---\n.*?"
                            r"(?=\n--- [\w.-]+\.md ---\n|\n+SessionStart|\n+=== |\n+# Environment\n|\Z)\n?", re.S)


def strip_context(text):
    """Return (text, n_env, n_memory) with the Environment facts and dropped memory files removed."""
    def env(m):
        rest = ENV_FACT_RE.sub("", m.group(1) + "\n")
        return f"# Environment\n{rest}\n" if rest.strip() else ""
    text, n_env = ENV_PARA_RE.subn(env, text, count=1)
    text, n_mem = MEMORY_DROP_RE.subn("", text)
    return text, n_env, n_mem


def strip_context_message(m, stats):
    """m with strip_context() applied to its text blocks if it is a system-role message; counts into stats."""
    c = m.get("content")
    if m.get("role") != "system" or not isinstance(c, (str, list)):
        return m
    nc = []
    for b in [{"type": "text", "text": c}] if isinstance(c, str) else c:
        if isinstance(b, dict) and b.get("type") == "text":
            t, n_env, n_mem = strip_context(b.get("text", ""))
            stats["env"] += n_env
            stats["memory"] += n_mem
            b = {**b, "text": t}
        nc.append(b)
    return {**m, "content": nc[0]["text"] if isinstance(c, str) else nc}
