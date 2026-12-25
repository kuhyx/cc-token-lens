# `cc-token-lens` shows what each Claude Code request holds

It shows what each Claude Code API request holds and what it costs.
You may also install a lean setup of Claude Code that sends less.
Linux (Arch, Ubuntu, and more), macOS, and Windows all run it.
The MIT terms let you use and share it.

## The tool does two things

### The token lens reads your logs

The lens reads your logs offline and never writes to them.
Claude Code writes each API request to its session log (`~/.claude/projects/**.jsonl`).
The lens builds each request back from these logs and splits it into parts.
Parts hold blocks of the system prompt, the text of each tool, and `CLAUDE.md`.
Some hold notes from Claude Code, your prompt, tool output, and past turns.
For each part, the lens shows the count of tokens.

- The API's own `usage` gives the exact sum for each request.
- Each past turn of Claude takes its count from its own `output_tokens`.
- The lens makes a guess for each other part.
  Then it scales them all to fit the sum.
  Anthropic does not share the code that splits text into tokens.
  So the lens can't split the sum per part in an exact way offline.
- The web app can also make a dry run.
  That dry run sends the request to a fake API on this PC.
  It shows what a new session in any folder would send.
  Anthropic gets nothing, and you spend no tokens.
  You may let it ask the free `count_tokens` call for the exact size.
  A dry run takes some seconds, since Claude Code starts and runs your hooks.
  So the app shows the last dry run at once.
  Then it makes a new one in the back.
  It tells you if your setup has changed since then.
  At start, the server makes dry runs of your last folders in both modes.
  Each dry run then makes one in the other mode.
  So you can switch modes at once.

### The lean setup trims each request

The lean setup (`cc-token-lens setup`) needs you to opt in.
We use it to cut each request.
You can pick each part on its own.
Its strong cuts send an empty system prompt and few tools.
Such strong cuts change how Claude acts.
You should run `plan` first and read what it says.

The setup holds 7 parts.

- The `proxy` part trims each request on its way to the API.
- The `prompts` part drops lines of the built-in prompt.
- The `wrapper` part adds a `claude` shell function with lean flags.
- The `lean` part turns off parts that add to each request.
- The `deny` part blocks 10 tools that no session needs.
- The `guard` part adds a hook that caps big reads and commits.
- The `continue` part starts a new session at the context cap.

The file [DOCS-setup.md](DOCS-setup.md) shows what each part does in full.

### A new session sends 2300 tokens at most

We hold each new session to this rule: interactive and `claude -p`.
`cc-token-lens budget` counts both and checks them.
It can also run the check all the time and cut what grew.
The file [DOCS-setup.md](DOCS-setup.md#a-new-session-sends-2300-tokens-at-most) shows each step.

## You can install it in two ways

One command sets up a new PC.
It installs Claude Code if you lack it.
It runs `git clone` to put this repo in `~/src/cc-token-lens`.
It puts `cc-token-lens` on your `PATH`.
By default, it puts the whole lean setup in place, with all parts.
It takes the proxy with deferred tools, `prompts`, `wrapper`, `lean`, `deny`, `guard`, and `continue`.
On Linux, it starts the proxy's `systemd` job, then runs the setup once more.
So Claude Code sends its requests to the proxy.
A new run pulls the new code and runs the setup again.

```sh
curl -fsSL https://raw.githubusercontent.com/kuhyx/cc-token-lens/main/install.sh | sh  # this line serves Linux and macOS
irm https://raw.githubusercontent.com/kuhyx/cc-token-lens/main/install.ps1 | iex       # this line serves Windows PowerShell
```

It needs git and Python ≥ 3.9.
The proxy also needs `openssl` or `cryptography` for its certificate.
Only the web app needs Node.
You can set `CC_TOKEN_LENS_DIR`, `CC_TOKEN_LENS_NO_SERVICE=1`, and `CC_TOKEN_LENS_PORT` to change how it runs.
It edits only what `setup install` logs.
So `cc-token-lens setup uninstall` can still take all of it back.

You can also set it up by hand.
You need Python ≥ 3.9, and the web app also needs Node.js ≥ 22.23.4.
Your `PATH` may hold a `node` that is too old.
Then the start script picks the top `nvm` version, if that one fits.
Without Node, `cc-token-lens classic` gives you a `Tk` app that needs Python only.

```sh
git clone https://github.com/kuhyx/cc-token-lens
cd cc-token-lens
./cc-token-lens              # this line serves Linux and macOS
cc-token-lens.cmd            # this line serves Windows, in `cmd` or PowerShell
```

The first start runs `pnpm install` and builds the web app.
If you have no `pnpm`, `npm` fetches it for that one step.
After that, it starts at once and shows the app in its own window.
It picks Chrome, Chromium, Edge, or Brave with `--app` if you have one.
Else it starts your default browser.
You can put it on your `PATH` with `ln -s "$PWD/cc-token-lens" ~/.local/bin/`.

On Arch, `pacman -S python tk` adds what the `Tk` app needs.
On Ubuntu, `apt install python3-tk` does the same.
The setup needs the `cryptography` Python package or `openssl` for its certificate.
Each Linux and macOS PC has `openssl`.
On Windows, Git for Windows brings it.

## These commands drive the tool

```
cc-token-lens                       web UI (production build)
cc-token-lens --dev                 web UI through `astro dev`, reloads on source changes
cc-token-lens --no-window           only start the server, print its URL
cc-token-lens classic [file.jsonl]  Tk UI
cc-token-lens dump <file.jsonl> [n] one request's breakdown, on stdout

cc-token-lens budget                is a new session's first request at 2300 tokens or less?
    --here   count with the strip code of this checkout, not the installed one
    --timer on|off   check it all the time (Linux, systemd) and cut what grew

cc-token-lens setup plan            show exactly what install would change
cc-token-lens setup install         apply it (asks first; --yes to skip the question)
cc-token-lens setup status          what is applied, is the proxy answering
cc-token-lens setup uninstall       revert everything install did
    --only proxy,prompts   --skip deny,continue   --port N   --no-service   --link
```

### These logs keep `uninstall` safe

`install` logs each change in `~/.claude/cc-token-lens/install.json`.

- For each config key, it logs the old value and the value it wrote.
- For files, it first backs up a file that sat there with other text.
- In shell start files, it puts the wrapper between `# >>> cc-token-lens setup >>>` marks.

`uninstall` puts back an old value only if the key holds what `install` wrote.
It keeps each change you made later and tells you.
Your shell start file may have its own `claude` function.
Then the setup leaves it as it is.
It tells you which flags to add.

Claude Code reaches the proxy through `HTTPS_PROXY` in its settings, so Remote Control works.
Installs before 2026-12-24 used `ANTHROPIC_BASE_URL`, and Remote Control refuses that.
Run `setup install` once more to move over, then restart your sessions.
A session you do not restart keeps the old way, and the proxy still serves it.

Live sessions still send their requests to the proxy once you drop `HTTPS_PROXY`.
Each live session picks up a changed value.
So before the proxy stops, `uninstall` gives them your shell's `HTTPS_PROXY` and `ANTHROPIC_BASE_URL`.
If your shell has none, they go straight to Anthropic.
Then it drops the keys, so new sessions take your shell's values again.
`uninstall` blocks each run from a Claude Code session.
You should run it from a plain terminal.

## These steps test the code

```sh
python -m unittest discover -s tests -v   # it needs just the `stdlib` and takes a scratch `HOME`
CCTL_PARITY=1 python -m unittest tests.test_parity   # it needs Claude Code and `node`, and it spends no tokens
python tests/wire_parity.py                          # it runs real `Haiku` sessions and spends a few tokens
```

`wire_parity.py` checks that the lens shows what in fact leaves the PC.
It starts a real session in each mode through your `claude` wrapper.
It also starts a private copy of `cc_strip_proxy` that saves each request.
Then it checks those requests with the dry run and the lens view.
Exit code `0` means that all four match.

With the setup in place, `test_parity` runs an interactive session and `claude -p`.
It checks that both send the same request once the proxy has trimmed it.
It needs the `deny` part.
Without it, an interactive run adds `AskUserQuestion` and new text for `Agent`.

The tests run a full round trip from `install` to `uninstall`.
They also send a request through the real proxy to a fake `TLS` server.
A night run on the PC runs them on Linux.
Nothing tests macOS or Windows, and nothing checks that the web app starts.

No file that git tracks holds more than 15,000 bytes, code or text.
So Claude can read each file in one call.
`test_file_sizes` fails the run if a file grows past that.
The `guard` hook also turns down the commit or push.

## The MIT terms let you use this code

[`LICENSE`](LICENSE) holds the full text.
