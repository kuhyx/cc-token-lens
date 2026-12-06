# cc-token-lens

See what every Claude Code API request contains and what it costs. Optionally, install a
lean Claude Code setup that sends less of it.

Runs on **Linux (Arch, Ubuntu, …), macOS and Windows**. MIT licensed.

## What it does

**Token lens (read-only, offline).** Claude Code writes every API request into its session
transcripts (`~/.claude/projects/**.jsonl`). The lens rebuilds each request from them and
splits it into parts: system prompt sections, each tool definition, CLAUDE.md, reminders,
your prompt, tool results and earlier turns. For each part it shows the token count.
- Totals per request are **exact** (the API's own `usage`).
- Earlier assistant turns are **measured** (their reported `output_tokens`).
- The other parts are **estimated**, then scaled so they add up to the exact total.
  Claude's tokenizer isn't public, so an exact split per part isn't possible offline.
- **Dry run:** the web UI can start Claude Code against a local fake API to see what a
  fresh session in any folder *would* send. Nothing reaches Anthropic and no tokens
  are spent. Optionally it asks the free `count_tokens` endpoint for the exact size.
  A capture takes seconds (Claude Code starts and runs your hooks), so the UI shows the
  last one at once, even if your setup changed since (it says so), and refreshes it in the
  background. When the server starts it captures your most recent folders in both modes,
  and after each capture it captures the other mode too, so switching modes is instant.

**Lean setup (`cc-token-lens setup`, opt-in).** This is the setup we use to make every
request smaller. Each component can be picked on its own:

| component | what it does |
|---|---|
| `proxy` | `cc_strip_proxy`: a TLS proxy on `127.0.0.1:47823`, between Claude Code and `api.anthropic.com`. It removes the `# Environment` block and your `userEmail` from requests, drops the `EndConversation` tool, and sends shorter wording for the Bash/Read/Edit tool descriptions. In sessions the `claude` wrapper starts it defers Agent, AskUserQuestion, ListAgents, ReportFindings, ScheduleWakeup, Skill and Workflow (`defer_loading`): each costs only its name in the deferred-tools list until the model loads it with ToolSearch, and the skills and agent lists move into the Skill/Agent descriptions so they arrive with the tool. Release-pipeline turns pass the same `~/.claude/min-system-prompt.txt`, so they get this too. Sessions without the marker keep the tools they had; the ones `deny` no longer blocks are deferred and left out of the list there, so they cost nothing. It makes its own localhost-only certificate, which only Claude Code trusts (`NODE_EXTRA_CA_CERTS`; nothing goes into the system trust store). It starts at login via systemd (Linux), launchd (macOS) or the Startup folder (Windows). It also adds a hook that tells you when a Claude Code update brings tool text the proxy can't shorten yet. |
| `prompts` | removes built-in prompt sentences (`CLAUDE_CODE_REMOVE_PROMPT_STRINGS`), the git instructions, the attribution header and automatic CLAUDE.md loading |
| `wrapper` | adds a `claude` shell function (bash/zsh, PowerShell). It makes sure the proxy is running, then starts every session with the flags in `~/.claude/wrapper-flags`: a `--system-prompt-file` holding only the marker `cctl:wrapper` (the proxy recognises wrapper sessions by it and takes it out, so the system prompt sent is empty) and `--strict-mcp-config`. It reads that file on every call, so a changed list reaches open terminals too, and the lens's dry run reads the same file |
| `lean` | turns off optional features that add to every request: bundled skills, auto memory, claude.ai connector/plugin/skill sync, advisor tool, artifacts, away summaries, Claude in Chrome by default |
| `deny` | adds `permissions.deny` for 10 tools that neither interactive sessions nor release-pipeline runs use (MCP resource listing, McpTaskCheck, SendToProject…), plus the `claude-code-guide` subagent that only interactive sessions list, so their definitions aren't sent. A tool whose line in the deferred-tools list costs 20 tokens or less is not denied but deferred by the proxy (cron, plan mode, worktrees, notebooks, …). Re-running install takes out deny entries it added that are no longer on the list. With the profile, an interactive session sends no more than `claude -p` except the names of three interactive-only tools in the deferred-tools list: AskUserQuestion, EnterPlanMode, ExitPlanMode (`CCTL_PARITY=1` test). Every session gets the same list: `--skip deny` turns it off |
| `guard` | a PreToolUse + PostToolUse hook that prints nothing unless a rule fires, so normal requests carry no extra tokens. It **denies** a Read without `limit` of a text file over 15,000 bytes (~5k tokens; bytes, not lines, since a Read costs tokens by characters), or of a session transcript (`*.jsonl`) or persisted tool output over 8 KB, and says how to read a slice instead (passing `limit` always reads); for a file the size rule covers it first tells Claude to ask you whether to optimize the file below the cap. It **notes**, once per file per session, a heredoc that rewrote an existing file to change under half its lines (Edit is cheaper), and an Edit or heredoc that grew a file past **15,000 bytes**. It **denies** a `git commit` or `git push` while a file it would commit or push is over 15,000 bytes, code and prose alike (commit: staged files plus what the same command stages, `-a` or `git add`; push: files of commits on no remote yet; lock files, build output and binaries are exempt). It also sets `bashOutputMaxChars` to 8000: longer Bash output is saved to a file and Claude gets a preview plus the path. Off: `CC_GUARD=0`; size note and commit/push rule off: `CC_GUARD_SIZE=0`, or only in repos whose `origin` the regex `CC_GUARD_SIZE_REPOS` does not match (your own repos' URLs, so other teams' big files are not yours to split; a repo with no origin keeps the rule); limits: `CC_GUARD_READ_BYTES`, `CC_GUARD_QUERY_BYTES`, `CC_GUARD_MAX_CHARS` |
| `continue` | a context cap: at **150k tokens** the session stops, and work continues in a fresh session **without spending a token** (details below) |

These are strong choices. With an empty system prompt and fewer tools, Claude behaves
differently from stock Claude Code. Run `plan` first and read it.

### `continue`: automatic fresh session at the context cap

A `UserPromptSubmit` + `PreToolUse` hook reads the context size from the transcript. Under
80% of the cap it does nothing and the model never sees it. At 80% (`CC_CONTINUE_WARN`
tokens, `0` = never) it tells the model once, in about 90 tokens, to finish if the rest fits
and otherwise to keep what a successor needs (facts and numbers found, decisions, files
written, what is left) in `~/.claude/handoff/auto-<session>.notes.md`. At the cap it:
1. writes `~/.claude/handoff/auto-<session>.md` straight from the transcript, with no
   model call: the session's notes file first (up to 4 KB; if the call the cap stopped was
   an update of those notes, the hook makes that update itself), every prompt you typed (word
   for word), the session's own progress narration, a one-line list of tool calls, the tool
   call the cap stopped (full input, taken from the hook's own event, so the new session
   can redo it), the last todo list, the files the work wrote that are on disk (with sizes,
   carried along a chain) and `git status`. The file always stays under 14 KB, below the
   guard's 15 KB Read cap, so the new session reads it in one call: long prompts and logs
   are clipped harder until it fits. Nothing clipped is lost: `auto-<session>.asks.txt`
   beside it holds every prompt of the chain in full, and a clipped or dropped prompt names
   its line range there;
2. opens `claude "Implement <handoff>"` in a new tab or window, in the same folder and on
   the same model, once the old session's background agents end (their calls are refused; after
   `CC_CONTINUE_SUBAGENT_WAIT`=900 s the old claude is killed). The handoff lists each;
3. ends the old turn. A prompt you type into the old session afterwards is told where
   the work continues.

Where the new session opens: the first of these that applies and starts.

| you are in | it opens |
|---|---|
| tmux / GNU screen / zellij | a new window / window / pane in your session |
| WezTerm, kitty (with remote control) | a new tab |
| iTerm2 / any other macOS terminal | a new iTerm2 tab / a Terminal.app window |
| Windows Terminal / cmd or PowerShell | a new tab / a new console window |
| Linux/BSD desktop | a window of the terminal you're in (detected from its variables), else `$TERMINAL`, `x-terminal-emulator` or the first installed of gnome-terminal, konsole, ptyxis, xfce4-terminal, terminator, tilix, alacritty, kitty, wezterm, foot, ghostty, xterm and others |
| nothing of the above (ssh, no display) | a background `claude -p` session logging to `<handoff>.log`, with a notification and the `claude --resume <id>` command to pick it up |

Anything else: set a command template, e.g.
`CC_CONTINUE_TERMINAL='footclient -D {cwd} sh -c {script}'` (`{script}` is the shell-quoted
command line, `{cwd}` the folder). `CC_CONTINUE_ROUTE=tmux` (or any route name) forces
one route. A route counts only once its new tab has started: the tab first deletes a
one-shot ticket file next to the handoff. If that hasn't happened within
`CC_CONTINUE_VERIFY` seconds (default 30, `0` trusts the route), the launcher deletes the
ticket and tries the next route. A tab that opens later finds no ticket and starts
nothing, so there is never a second session. `CC_CONTINUE_CAP=200000` moves the cap, and `CC_CONTINUE=0` keeps the cap but
never opens a new session. A chain of automatic handoffs stops after 10
(`CC_CONTINUE_MAX_DEPTH`).

## Install

**One command for a new machine.** It installs Claude Code if it's missing, clones this repo
to `~/src/cc-token-lens`, puts `cc-token-lens` on PATH and applies the whole lean setup (all
components, defaults: proxy with deferred tools, prompts, wrapper, lean, deny, guard,
continue). On Linux it then starts the proxy's systemd unit and applies once more, so Claude
Code is pointed at the proxy. Re-running it updates the checkout and re-applies.

```sh
curl -fsSL https://raw.githubusercontent.com/kuhyx/cc-token-lens/main/install.sh | sh                 # Linux / macOS
irm https://raw.githubusercontent.com/kuhyx/cc-token-lens/main/install.ps1 | iex                      # Windows PowerShell
```

It needs git and Python ≥ 3.9 (and `openssl`, or `cryptography`, for the proxy's certificate).
Node is only needed for the web UI. Options via env: `CC_TOKEN_LENS_DIR`, `CC_TOKEN_LENS_NO_SERVICE=1`,
`CC_TOKEN_LENS_PORT`. It only touches what `setup install` records, so `cc-token-lens setup uninstall`
still reverts all of it.

By hand:

You need **Python ≥ 3.9**. The web UI also needs **Node.js ≥ 22.23.4**. If the `node`
on PATH is older, the launcher uses the newest nvm-installed one that is new enough. Without Node,
`cc-token-lens classic` gives you a Tk UI that needs Python only.

```sh
git clone https://github.com/kuhyx/cc-token-lens
cd cc-token-lens
./cc-token-lens              # Linux / macOS
cc-token-lens.cmd            # Windows (cmd or PowerShell)
```

The first start runs `npm ci` and builds the UI. After that it starts at once and opens
an app window (Chrome/Chromium/Edge/Brave `--app` if one is installed, else your
default browser). To put it on your PATH: `ln -s "$PWD/cc-token-lens" ~/.local/bin/`.

Linux packages for the Tk UI: Arch `pacman -S python tk`, Ubuntu `apt install python3-tk`.
For the setup's TLS certificate you need either the `cryptography` Python package or the
`openssl` command. Linux and macOS ship `openssl`; on Windows it comes with Git for Windows.

## Usage

```
cc-token-lens                       web UI (production build)
cc-token-lens --dev                 web UI through `astro dev`, reloads on source changes
cc-token-lens --no-window           only start the server, print its URL
cc-token-lens classic [file.jsonl]  Tk UI
cc-token-lens dump <file.jsonl> [n] one request's breakdown, on stdout

cc-token-lens setup plan            show exactly what install would change
cc-token-lens setup install         apply it (asks first; --yes to skip the question)
cc-token-lens setup status          what is applied, is the proxy answering
cc-token-lens setup uninstall       revert everything install did
    --only proxy,prompts   --skip deny,continue   --port N   --no-service   --link
```

### How uninstall stays safe

`install` records every change in `~/.claude/cc-token-lens/install.json`:
- **Settings keys:** the value before and the value written.
- **Files:** a different file that was already there is backed up first.
- **Shell profiles:** the wrapper sits between `# >>> cc-token-lens setup >>>` markers.

`uninstall` puts back the old value only where the key still holds what `install` wrote.
Anything you changed afterwards is kept and reported. If your shell profile already
defines its own `claude` function, the setup leaves it alone and tells you which flags
to add.

Claude Code sessions that are already running keep sending through the proxy after
`ANTHROPIC_BASE_URL` is deleted. Running sessions pick up a changed value, so before the
proxy stops, `uninstall` points them at your shell's `ANTHROPIC_BASE_URL`, or at Anthropic if
you have none. Then it removes the key, so new sessions follow your shell again.
`uninstall` refuses to run from inside Claude Code; run it from a plain terminal.

## Development

```sh
python -m unittest discover -s tests -v   # stdlib only; uses a throw-away HOME
CCTL_PARITY=1 python -m unittest tests.test_parity   # needs Claude Code + node; no tokens
python tests/wire_parity.py                          # real Haiku sessions: a few tokens
```

`wire_parity.py` checks that the lens shows what really leaves the machine. It starts a real
session in each mode through your `claude` wrapper and a private copy of cc_strip_proxy that
saves every body it forwards. It then compares those bodies with the dry run and with the
session view rebuilt from the transcript. Exit status 0 means all four are identical.

`test_parity` checks that, with the setup's profile, an interactive session and `claude -p`
send the same request after the proxy's rewrites (it needs the `deny` component: without
it interactive adds AskUserQuestion and words the Agent tool differently).

The tests include a full `install` → `uninstall` round trip and a request sent through
the real proxy to a fake TLS upstream. CI runs them on Ubuntu, macOS, Windows and an
Arch Linux container, and builds and starts the web UI on each.

Every tracked file, code and prose, stays at most 15,000 bytes, so any file can be Read
whole: `test_file_sizes` fails otherwise, and the `guard` hook refuses the commit or push.

## License

MIT, see [LICENSE](LICENSE).
