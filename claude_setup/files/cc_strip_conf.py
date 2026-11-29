"""cc_strip_proxy settings, from the CC_STRIP_* environment variables."""

import os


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
