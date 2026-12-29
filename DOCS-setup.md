# The lean setup holds 7 parts

This file shows what each part of the lean setup does.
The file [README.md](README.md) shows how you install and run the tool.

## Each part trims one thing

### `proxy`

`cc_strip_proxy` runs a `TLS` proxy on `127.0.0.1:47823`.
It takes each request on its way from Claude Code to `api.anthropic.com`.
It cuts the `# Environment` block and your `userEmail`, and drops the `EndConversation` tool (until ToolSearch loads it).
It sends short text for the `Bash`, `Read`, `Edit`, `Write`, and `ToolSearch` tools.
The `claude` wrapper puts a mark on each session that it starts.
In those sessions, the proxy defers 7 tools with `defer_loading`.
It defers `Agent`, `AskUserQuestion`, `ListAgents`, `ReportFindings`, `ScheduleWakeup`, `Skill`, and `Workflow`.
Each costs just its name in the deferred list, until `ToolSearch` loads it.
The proxy moves the skill and agent lists into `Skill` and `Agent`.
So each tool brings its own list.
Turns of the pipeline pass the same `~/.claude/min-system-prompt.txt`, so they get this too.
Sessions without the mark keep the tools they had.
There, the proxy defers the tools that `deny` does not block now.
It leaves them out of the list, so they cost nothing.
Claude Code finds the proxy through `HTTPS_PROXY`, so Remote Control still works.
The proxy opens just the traffic to `api.anthropic.com`.
Each other host gets a plain tunnel that the proxy can't read.
The proxy makes its own certificates for `localhost` and `api.anthropic.com`.
Only Claude Code trusts them.
It does this through `NODE_EXTRA_CA_CERTS`, and puts nothing in your PC's trust store.
A program that Claude Code starts gets `HTTPS_PROXY` too.
Its first call to `api.anthropic.com` may fail, as it does not trust the certificate.
The next one goes straight through.
On Linux, `systemd` starts the proxy when you sign in.
On macOS, `launchd` starts it, and on Windows, the `Startup` folder does.
It also adds a hook that warns you about new builds of Claude Code.
A build may bring tool text that the proxy can't cut yet.

### `prompts`

It drops lines of the built-in prompt (`CLAUDE_CODE_REMOVE_PROMPT_STRINGS`).
It drops the git text and the `CLAUDE_CODE_ATTRIBUTION_HEADER` line.
It stops the load of `CLAUDE.md` that Claude Code does on its own.

### `wrapper`

It adds a `claude` shell function for `bash`, `zsh`, and PowerShell.
The function checks that the proxy runs.
Then it starts each session with the flags in `~/.claude/wrapper-flags`.
One flag, `--system-prompt-file`, names a file with just the mark `cctl:wrapper`.
The proxy finds wrapper sessions by that mark and then strips the mark.
So the proxy sends an empty system prompt.
The wrapper also adds `--strict-mcp-config`.
The function reads that file on each call.
So each terminal that you have up gets the new list too.
The dry run of the lens reads the same file.

### `lean`

It turns off parts that add to each request.
It turns off the skills that ship with Claude Code, and `autoMemoryEnabled`.
It stops the sync of links, plug-ins, and skills from `claude.ai`.
It turns off the `advisor` tool, the `Artifact` tool, and `awaySummaryEnabled`.
It keeps Claude in Chrome off by default.

### `deny`

It adds `permissions.deny` for 10 tools that no interactive session or pipeline run needs.
They span the `MCP resource` list, `McpTaskCheck`, `SendToProject`, and more.
It also blocks the `claude-code-guide` sub-agent, which only interactive sessions list.
So Claude Code does not send their full text.
Some tools cost 20 tokens or less in the deferred list.
The proxy defers those, and `deny` leaves them be.
They hold the `cron`, plan mode, `worktree`, and `notebook` tools, and more.
A new `install` drops its own block entries for tools now off the list.
With the setup in place, an interactive session sends no more than `claude -p`.
Its deferred list just adds three tools for interactive use.
It names `AskUserQuestion`, `EnterPlanMode`, and `ExitPlanMode`.
The `CCTL_PARITY=1` test checks this.
Each session gets the same list, and `--skip deny` turns it off.

### `guard`

It adds a `PreToolUse` and `PostToolUse` hook that prints nothing unless a rule fires.
So the hook adds no tokens to plain requests.
It blocks a `Read` with no `limit` on a text file past 15,000 bytes.
That size costs about 5,000 tokens.
The rule counts bytes, not lines, since bytes set the cost of a `Read`.
It caps a session log (`*.jsonl`) or saved tool output at 8 KB.
Then it tells Claude how to read a slice.
A `limit` lets each `Read` through.
If the size rule hits a file, it first tells Claude to ask you.
Claude asks you if it should trim the file to fit the cap.

It writes a note, once per file per session, for two kinds of change.

- A `heredoc` wrote a whole file to change less than half its lines.
  In that case, `Edit` saves tokens.
- An `Edit` or a `heredoc` grew a file past 15,000 bytes.

It blocks a `git commit` or `git push` that holds a file past 15,000 bytes.
This rule counts code and text the same.
For a commit, it checks staged files and those that `-a` or `git add` stage.
For a push, it checks the files of commits that no server has yet.
It skips lock files, build output, and files that are not text.

It also sets `bashOutputMaxChars` to 8000.
Claude Code saves `Bash` output past that size to a file.
Claude then gets a short look and the path.

`CC_GUARD=0` turns the hook off.
`CC_GUARD_SIZE=0` turns off the size note and the rule for commit and push.
You can set `CC_GUARD_SIZE_REPOS` to a rule that fits the URLs of your repos.
Then the size rule skips each repo whose `origin` does not match it.
So you do not have to split the big files of other teams.
A repo with no `origin` keeps the rule.
You can set the caps with `CC_GUARD_READ_BYTES`, `CC_GUARD_QUERY_BYTES`, and `CC_GUARD_MAX_CHARS`.

### `continue`

It caps the context: at 150,000 tokens, the hook stops the session.
A new session then picks up the work at no cost in tokens.

## A new session sends 2300 tokens at most

We hold the first request to this cap, with `hello` as the prompt.
You get the same cap in interactive sessions and in `claude -p`.
`cc-token-lens budget` makes a dry run of both and asks `count_tokens` for the size.
It spends no tokens and takes some seconds.
It gives exit code 1 if a mode sends more than 2300.
`cc-token-lens budget --timer on` makes `systemd` run the check each 5 minutes.
The check counts tokens when it sees a new Claude Code, proxy, or setup.
It also counts them once each hour.
Anthropic can change tool text on its side.
When it finds more than 2300, it takes these steps with no help.

1. It counts the tokens once more.
2. It defers each new tool that Claude Code sends in full.
   `ToolSearch` can still load that tool.
   If this does not cut the count, it puts the tool back.
3. If you still send more than 2300, a tool has more text now.
   A model has to read that text to cut words but keep each fact.
   So the check files a task on your `todoImplementer` board.
   The board starts an agent on it.
   The task shows the count per tool and the text that changed.

You name the board in `~/.claude/cc-token-lens/budget-config.json`:

```json
{"board": "http://127.0.0.1:8786", "repo": "owner/name"}
```

With no board, a hook tells your next interactive session to fix it first.
You get one task per case, not one per check.
You get a new one if the count grows more.
You also get one if no one fixed the case in 3 days.
`journalctl --user -u cc-token-budget` shows each count.

## `continue` starts a new session at the context cap

A `UserPromptSubmit` and `PreToolUse` hook reads the size of the context from the log.
The hook adds no text till the context fills 80% of the cap.
So the model never sees the hook.
At 80%, it sends the model one note of about 90 tokens.
You set that point with `CC_CONTINUE_WARN` (in tokens; `0` turns the note off).
The note tells the model to wrap up if the rest fits.
Else the model keeps what the next session needs in `~/.claude/handoff/auto-<session>.notes.md`.
Those notes hold the facts and counts it found.
They hold what it chose and what it wrote.
They also hold the work that still waits.
The new session also gets each text you send while the model works.
A hook (`cc_asks.py`) puts each of your prompts in `.claude/asks.md` in the repo.
Git skips that file.
When the model ends the work, it drops the prompt with `cc_asks.py done <id>`.
The new session sees the prompts that still wait.
`CC_ASKS=0` turns the file off.
At the cap, the hook takes three steps.

1. The hook writes `~/.claude/handoff/auto-<session>.md` from just the log, with no model call.
   The file starts with the notes file of the session, up to 4 KB.
   The cap may stop a call that writes those notes.
   Then the hook makes that change to the notes.
   Next it adds each prompt you typed, word for word.
   It adds what the session wrote on how its work went.
   It adds a list of the tool calls on one line.
   It adds the call the cap stopped in full, from the hook's own event.
   So the new session can run it once more.
   It adds the last to-do list and `git status`.
   It lists files the work wrote that sit on disk, with their size.
   It keeps that list down the whole chain.
   The hook keeps it less than 14 KB, which fits the 15 KB `Read` cap.
   So the new session reads it in one call.
   The hook cuts long prompts and logs in each new pass, till it fits.
   The hook keeps all clipped text in its `auto-<session>.asks.txt` file.
   That file holds each prompt of the chain in full.
   A clipped or dropped prompt gives its range of lines there.
2. The hook lets the old session's agents end first.
   It turns down each call that those agents make.
   After `CC_CONTINUE_SUBAGENT_WAIT` seconds (900 by default), it kills the old `claude`.
   Then it starts the command `claude "Implement <handoff>"` in a new tab or window.
   It keeps the same folder and the same model.
   In a folder that Claude Code does not trust yet, it would ask you first, and wait.
   So the hook then picks the folder where the old session began, and never grants trust.
   The hand-off file tells how each agent came to an end.
   While it waits, a pop-up tells you so.
   A second pop-up tells you where the new session opened.
3. It ends the old turn.
   Its note tells you when the new session opens: in a few seconds, or once the agents end.
   So you do not start the same work by hand.
   You may type a prompt into the old session after that.
   Then the hook tells you where the work goes on.

The hook picks the first route in this list that fits and starts.

- In `tmux` or `GNU screen`, it starts a new window in your session.
- In `zellij`, it starts a new `pane` in your session.
- In `WezTerm`, or `kitty` with `allow_remote_control`, it starts a new tab.
- In `iTerm2` or `Windows Terminal`, it starts a new tab.
- In each other macOS terminal, it starts a `Terminal.app` window.
- In `cmd` or PowerShell, it starts a new shell window.
- In Terminator, it starts a tab next to the old session, or a new window.
  With `i3`, a tab only opens when the old window sits on the workspace you see.
  Else a new window opens on that workspace and takes the focus.
- On a Linux or `BSD` desktop, it starts a window of your terminal.
  It finds that terminal through the shell's `env`.
  Else it tries `$TERMINAL`, then `x-terminal-emulator`.
  Else it picks the first that you have from a list of terminals.
  The list puts `gnome-terminal`, `konsole`, `ptyxis`, `xfce4-terminal`, `terminator`, and `tilix` first.
  It then holds `alacritty`, `kitty`, `wezterm`, `foot`, `ghostty`, `xterm`, and more.
- With none of these (`ssh`, no screen), it runs `claude -p` in the back.
  That session writes its log to `<handoff>.log`.
  `claude --resume <id>` picks it up; the launcher log holds the id.

For each other case, you can set your own command in `CC_CONTINUE_TERMINAL`.
One such value reads `CC_CONTINUE_TERMINAL='footclient -D {cwd} sh -c {script}'`.
`{script}` holds the command line in shell quotes, and `{cwd}` holds the folder.
You can force one route with `CC_CONTINUE_ROUTE=tmux` or the name of any route.
The hook counts a route as good once its new tab starts.
The new tab first wipes a one-shot stamp file by the hand-off.
The hook waits `CC_CONTINUE_VERIFY` seconds for that (30 by default).
With `0`, the hook trusts the route.
The hook may still find the stamp file after that.
Then the hook wipes it and tries the next route.
A tab that starts late finds no stamp and starts nothing.
So the hook never starts two new sessions.
The hook shows no pop-ups.
`CC_CONTINUE_NOTIFY=1` turns them on: where the new session opened, a wait for agents, a failed start.
`CC_CONTINUE_CAP=200000` moves the cap.
`CC_CONTINUE=0` keeps the cap but never starts a new session.
The hook stops a chain of hand-offs at 100 (`CC_CONTINUE_MAX_DEPTH`).
