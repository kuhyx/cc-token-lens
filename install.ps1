# One command for a new Windows machine: Claude Code if missing, this repo, and the full lean
# setup with every component on its defaults (proxy + deferred tools, prompts, wrapper, lean,
# deny, guard, continue). Same as install.sh on Linux / macOS.
#
#   irm https://raw.githubusercontent.com/kuhyx/cc-token-lens/main/install.ps1 | iex
#
# Env: CC_TOKEN_LENS_DIR (checkout, default ~\src\cc-token-lens), CC_TOKEN_LENS_REPO,
#      CC_TOKEN_LENS_NO_SERVICE=1 (no Startup entry; the wrapper starts the proxy on demand).
$ErrorActionPreference = 'Stop'

$Repo = if ($env:CC_TOKEN_LENS_REPO) { $env:CC_TOKEN_LENS_REPO } else { 'https://github.com/kuhyx/cc-token-lens' }
$Dir = if ($env:CC_TOKEN_LENS_DIR) { $env:CC_TOKEN_LENS_DIR } else { Join-Path $HOME 'src\cc-token-lens' }

function Say($m) { Write-Host "cc-token-lens: $m" -ForegroundColor Cyan }
function Die($m) { Write-Host "cc-token-lens: $m" -ForegroundColor Red; exit 1 }

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Die 'git is required: winget install Git.Git (it also brings openssl)' }

# python with its leading args: the py launcher needs -3
$PyExe = $null; $PyPre = @()
foreach ($c in @('py -3', 'python')) {
    $exe, $pre = $c -split ' '
    if (Get-Command $exe -ErrorAction SilentlyContinue) {
        & $exe @(@($pre | Where-Object { $_ }) + @('-c', 'import sys; sys.exit(sys.version_info < (3, 9))')) 2>$null
        if ($LASTEXITCODE -eq 0) { $PyExe = $exe; $PyPre = @($pre | Where-Object { $_ }); break }
    }
}
if (-not $PyExe) { Die 'Python >= 3.9 is required: winget install Python.Python.3.13' }

if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Say 'installing Claude Code (official installer)'
    Invoke-RestMethod https://claude.ai/install.ps1 | Invoke-Expression
    $env:Path = (Join-Path $HOME '.local\bin') + ';' + $env:Path
}

if (Test-Path (Join-Path $Dir '.git')) {
    Say "updating $Dir"
    git -C $Dir pull --ff-only
    if ($LASTEXITCODE -ne 0) { Say "could not fast-forward $Dir (local changes?); using it as it is" }
} else {
    Say "cloning $Repo into $Dir"
    New-Item -ItemType Directory -Force (Split-Path $Dir) | Out-Null
    git clone $Repo $Dir
    if ($LASTEXITCODE -ne 0) { Die 'git clone failed' }
}

$Lens = Join-Path $Dir 'cc-token-lens'
$SetupArgs = @('setup', 'install', '--yes')
if ($env:CC_TOKEN_LENS_NO_SERVICE -eq '1') { $SetupArgs += '--no-service' }
if ($env:CC_TOKEN_LENS_PORT) { $SetupArgs += @('--port', $env:CC_TOKEN_LENS_PORT) }
Say 'applying the lean setup (all components)'
& $PyExe @($PyPre + @($Lens) + $SetupArgs)
if ($LASTEXITCODE -ne 0) { Die 'setup install failed (see above)' }

& $PyExe @($PyPre + @($Lens, 'setup', 'status'))
Say "done. Open a new terminal (the ``claude`` wrapper is in your PowerShell profile), then run: claude"
Say "the lens UI: $Dir\cc-token-lens.cmd"
