# Marionette one-line installer (Windows x64 + ARM64).
#
#   irm https://professorpalmer.github.io/marionette/install.ps1 | iex
#   irm https://raw.githubusercontent.com/professorpalmer/marionette/main/scripts/install.ps1 | iex
#
# On Windows x64 it installs the desktop app of the newest release.
#
# On ARM64, or with MARIONETTE_FROM_SOURCE=1, it installs from source: it clones the repo, builds a
# per-machine Python venv with `uv`, installs node deps, builds the renderer, and drops `marionette`
# launchers on your PATH.
$ErrorActionPreference = "Stop"

function Say([string]$Msg) { Write-Host ""; Write-Host "== $Msg ==" }
function Step([string]$Msg) { Write-Host "  -> $Msg" }
function Warn([string]$Msg) { Write-Host "WARN: $Msg" -ForegroundColor Yellow }
# `exit` would close the window of a person who runs `irm | iex`. A script file still ends with 1.
function Die([string]$Msg) { throw $Msg }

# --- load version pins -------------------------------------------------------
$ScriptPath = $MyInvocation.MyCommand.Path
$VersionsFile = if ($ScriptPath) { Join-Path (Split-Path -Parent $ScriptPath) "versions.env" }
if ($VersionsFile -and (Test-Path $VersionsFile)) {
    Get-Content $VersionsFile | ForEach-Object {
        if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
            Set-Item -Path "env:$($Matches[1])" -Value $Matches[2].Trim()
        }
    }
}

$RepoUrl = if ($env:MARIONETTE_REPO_URL) { $env:MARIONETTE_REPO_URL } else { "https://github.com/professorpalmer/marionette.git" }
$MarionetteHome = if ($env:MARIONETTE_HOME) { $env:MARIONETTE_HOME } else { Join-Path $env:LOCALAPPDATA "marionette" }
$Dest = if ($env:MARIONETTE_DEST) { $env:MARIONETTE_DEST } else { Join-Path $MarionetteHome "marionette" }
$Branch = if ($env:MARIONETTE_BRANCH) { $env:MARIONETTE_BRANCH } else { "main" }
$BinDir = if ($env:MARIONETTE_BIN_DIR) { $env:MARIONETTE_BIN_DIR } else { Join-Path $MarionetteHome "bin" }
$NodeMinMajor = if ($env:MARIONETTE_NODE_MIN_MAJOR) { [int]$env:MARIONETTE_NODE_MIN_MAJOR } else { 20 }
$NodeVersion = if ($env:MARIONETTE_NODE_VERSION) { $env:MARIONETTE_NODE_VERSION } else { "22.14.0" }
$MinGitVersion = if ($env:MARIONETTE_MINGIT_VERSION) { $env:MARIONETTE_MINGIT_VERSION } else { "2.55.0" }

# Piped `irm | iex` never sees scripts/versions.env ($MyInvocation path is empty).
# Keep these identical to versions.env (enforced by test_version_consistency).
$NodeShaX64 = if ($env:MARIONETTE_NODE_SHA256_WIN_X64) { $env:MARIONETTE_NODE_SHA256_WIN_X64 } else { "55b639295920b219bb2acbcfa00f90393a2789095b7323f79475c9f34795f217" }
$NodeShaArm64 = if ($env:MARIONETTE_NODE_SHA256_WIN_ARM64) { $env:MARIONETTE_NODE_SHA256_WIN_ARM64 } else { "2d71f5f9b2fffa33baa108c07d74b0d24e0c3dd8f441d567772ae0e3dd4b1a22" }
$GitShaX64 = if ($env:MARIONETTE_MINGIT_SHA256_WIN_X64) { $env:MARIONETTE_MINGIT_SHA256_WIN_X64 } else { "31497e7968196332263459ee319d2524e3ebc5786ab895e2abad34ffdd4f4ebf" }
$GitShaArm64 = if ($env:MARIONETTE_MINGIT_SHA256_WIN_ARM64) { $env:MARIONETTE_MINGIT_SHA256_WIN_ARM64 } else { "377e283290e2de455cdd5cdbd99653bd911db752a8986d1ad914a5ac2fbd1192" }
if (-not $env:MARIONETTE_UV_VERSION) { $env:MARIONETTE_UV_VERSION = "0.12.16" }
if (-not $env:MARIONETTE_UV_SHA256_WIN_X64) { $env:MARIONETTE_UV_SHA256_WIN_X64 = "f730454bf09019754e5e5abd71a8aa18683cb739cba0d9c720bac2e7c901160f" }
if (-not $env:MARIONETTE_UV_SHA256_WIN_ARM64) { $env:MARIONETTE_UV_SHA256_WIN_ARM64 = "9977129f89c4036edfcb200d2484755571e51fa74517f02e478c1d7bcc353b2e" }

$ToolRoot = Join-Path $MarionetteHome "tools"
$NodeDir = Join-Path $ToolRoot "node"
$GitDir = Join-Path $ToolRoot "git"

function Verify-Sha256([string]$File, [string]$Expected) {
    if (-not $Expected) { return }
    $hash = (Get-FileHash -Path $File -Algorithm SHA256).Hash.ToLower()
    if ($hash -ne $Expected.ToLower()) {
        Die "checksum mismatch for $(Split-Path -Leaf $File) (expected $Expected, got $hash)"
    }
    Step "checksum verified ($(Split-Path -Leaf $File))"
}

# A native command that fails does not throw.
function Assert-Native([string]$What) {
    if ($LASTEXITCODE -ne 0) { Die "$What failed (exit code $LASTEXITCODE)" }
}

# --- the desktop app ----------------------------------------------------------
# The folder that the person chose in the setup (desktop/tools/package/installer.nsi), or the default.
function Get-AppDir {
    $chosen = (Get-ItemProperty "HKCU:\Software\com.marionette.app" -ErrorAction SilentlyContinue).InstallDir
    if ($chosen) { return $chosen }
    return Join-Path $env:LOCALAPPDATA "Programs\Marionette"
}

# Puts the newest desktop app on this computer and returns its path. The app installs its own backend
# and updates itself. It returns nothing on ARM64 or when there is no release: the caller then installs
# from source. Each other failure stops all.
function Install-App {
    if ($env:MARIONETTE_FROM_SOURCE -eq "1" -or $env:PROCESSOR_ARCHITECTURE -ne "AMD64") { return }
    $releases = if ($env:MARIONETTE_RELEASES) { $env:MARIONETTE_RELEASES } else { "https://github.com/professorpalmer/marionette/releases/latest/download" }
    $dir = Get-AppDir
    # Only this app has version.txt. The Electron app has the same name and place.
    if (Test-Path (Join-Path $dir "version.txt")) { return Join-Path $dir "marionette.exe" }
    # The setup cannot replace an open app. The key is the one of the Electron installer.
    $old = @($dir) + @("HKCU:", "HKLM:" | ForEach-Object { (Get-ItemProperty "$_\Software\31b18f08-d651-528a-b344-a4abb5540f76" -ErrorAction SilentlyContinue).InstallLocation })
    if (Get-Process marionette -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $old -contains (Split-Path $_.Path) }) {
        if ($env:MARIONETTE_APP_ONLY -eq "1") { Warn "quit the old Marionette, then run this again"; exit 3 }
        Die "quit the old Marionette, then run this again"
    }
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $web = New-Object Net.WebClient
        $feed = $web.DownloadString("$releases/feed-windows-x64.json") | ConvertFrom-Json
    } catch {
        if ([int]$_.Exception.InnerException.Response.StatusCode -eq 404) { return }
        Die "could not download the desktop app: $($_.Exception.Message)"
    }
    if ($feed.url -notmatch '^[A-Za-z0-9._-]+\.exe$' -or $feed.sha256 -notmatch '^[0-9a-f]{64}$') { Die "the release has a bad feed-windows-x64.json" }
    $setup = Join-Path ([IO.Path]::GetTempPath()) $feed.url
    Say "Downloading $($feed.url)"
    $web.DownloadFile("$releases/$($feed.url)", $setup)
    Verify-Sha256 $setup $feed.sha256
    $p = Start-Process $setup -ArgumentList "/S" -PassThru -Wait
    Remove-Item $setup -Force -ErrorAction SilentlyContinue
    # The setup goes to the folder of an old Electron app.
    $dir = Get-AppDir
    $app = Join-Path $dir "marionette.exe"
    if ($p.ExitCode -ne 0 -or -not (Test-Path (Join-Path $dir "version.txt"))) { Die "the app was not installed (setup code $($p.ExitCode)). Close Marionette, then run this again." }
    Step "installed $app"
    return $app
}

$App = Install-App
# scripts/start.ps1 asks for the app alone.
if ($env:MARIONETTE_APP_ONLY -eq "1") {
    if (-not $App) { exit 1 }
    Start-Process $App
    exit 0
}
if ($App) {
    Write-Host ""
    Write-Host "Marionette is installed: $App"
    Write-Host "Start it from the Start menu. On its first start it sets up its backend. Then add an API key in Settings."
    return
}

function Ensure-Dir([string]$Path) {
    if (-not (Test-Path $Path)) { New-Item -ItemType Directory -Path $Path -Force | Out-Null }
}

function Add-SessionPath([string]$Dir) {
    if ($env:PATH -notlike "*$Dir*") {
        $env:PATH = "$Dir;$env:PATH"
    }
}

function Add-UserPath([string]$Dir) {
    # [Environment] expands the %VAR% entries of the user, and a write would then lose them.
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("Environment")
    $userPath = [string]$key.GetValue("PATH", "", [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    if ([Environment]::ExpandEnvironmentVariables($userPath) -notlike "*$Dir*") {
        $newPath = if ($userPath) { "$Dir;$userPath" } else { $Dir }
        $key.SetValue("PATH", $newPath, [Microsoft.Win32.RegistryValueKind]::ExpandString)
        # This removes a variable that does not exist: it tells Windows that the environment changed.
        [Environment]::SetEnvironmentVariable("MARIONETTE_PATH_CHANGED", $null, "User")
        Step "added $Dir to user PATH"
    } else {
        Step "$Dir already on user PATH"
    }
}

function Get-ArchLabel {
    if ([Environment]::Is64BitOperatingSystem) {
        $proc = $env:PROCESSOR_ARCHITECTURE
        if ($proc -eq "ARM64") { return "arm64" }
        return "x64"
    }
    return "x86"
}

function Test-NodeOk {
    $node = Get-Command node -ErrorAction SilentlyContinue
    if (-not $node) { return $false }
    $ver = (& node -v) -replace '^v', ''
    $major = [int]($ver.Split('.')[0])
    return ($major -ge $NodeMinMajor)
}

function Ensure-Node {
    if (Test-NodeOk) {
        Step "node $(node -v) meets minimum (>= v$NodeMinMajor)"
        return
    }
    # Try winget first (fast, system-wide).
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Say "Installing Node.js LTS via winget"
        try {
            & winget install OpenJS.NodeJS.LTS --accept-package-agreements --accept-source-agreements --silent
            # Refresh PATH for this session, and keep its own entries (uv, portable git).
            $machinePath = [Environment]::GetEnvironmentVariable("PATH", "Machine")
            $userPath = [Environment]::GetEnvironmentVariable("PATH", "User")
            $env:PATH = "$machinePath;$userPath;$env:PATH"
            if (Test-NodeOk) { Step "node $(node -v) ready (winget)"; return }
        } catch {
            Warn "winget Node install failed; falling back to portable zip"
        }
    }
    $arch = Get-ArchLabel
    if ($arch -eq "x86") { Die "32-bit Windows is not supported; use x64 or ARM64." }
    $zipName = "node-v$NodeVersion-win-$arch.zip"
    $url = "https://nodejs.org/dist/v$NodeVersion/$zipName"
    $expected = if ($arch -eq "arm64") { $NodeShaArm64 } else { $NodeShaX64 }
    Ensure-Dir $ToolRoot
    $zipPath = Join-Path $ToolRoot $zipName
    Say "Downloading Node v$NodeVersion ($arch)"
    if (-not (Test-Path (Join-Path $NodeDir "node.exe"))) {
        Invoke-WebRequest -Uri $url -OutFile $zipPath -UseBasicParsing
        Verify-Sha256 $zipPath $expected
        if (Test-Path $NodeDir) { Remove-Item -Recurse -Force $NodeDir }
        Expand-Archive -Path $zipPath -DestinationPath $ToolRoot -Force
        $extracted = Join-Path $ToolRoot "node-v$NodeVersion-win-$arch"
        if (Test-Path $extracted) { Rename-Item $extracted $NodeDir -Force }
        Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
    } else {
        Step "reusing portable Node at $NodeDir"
    }
    Add-SessionPath $NodeDir
    if (-not (Test-NodeOk)) { Die "Node >= v$NodeMinMajor is required but portable install failed." }
    Step "node $(node -v) ready (portable)"
}

function Ensure-Git {
    $git = Get-Command git -ErrorAction SilentlyContinue
    if ($git) { Step "git already on PATH ($(& git --version))"; return }
    $arch = Get-ArchLabel
    if ($arch -eq "x86") { Die "32-bit Windows is not supported; use x64 or ARM64." }
    $suffix = if ($arch -eq "arm64") { "arm64" } else { "64-bit" }
    $zipName = "MinGit-$MinGitVersion-$suffix.zip"
    $url = "https://github.com/git-for-windows/git/releases/download/v$MinGitVersion.windows.1/$zipName"
    $expected = if ($arch -eq "arm64") { $GitShaArm64 } else { $GitShaX64 }
    Ensure-Dir $ToolRoot
    $zipPath = Join-Path $ToolRoot $zipName
    Say "Downloading portable MinGit $MinGitVersion ($suffix)"
    if (-not (Test-Path (Join-Path $GitDir "cmd\git.exe"))) {
        Invoke-WebRequest -Uri $url -OutFile $zipPath -UseBasicParsing
        Verify-Sha256 $zipPath $expected
        if (Test-Path $GitDir) { Remove-Item -Recurse -Force $GitDir }
        Expand-Archive -Path $zipPath -DestinationPath $GitDir -Force
        Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
    } else {
        Step "reusing portable git at $GitDir"
    }
    Add-SessionPath (Join-Path $GitDir "cmd")
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Die "git is required but portable install failed." }
    Step "git ready ($(& git --version))"
}

function Ensure-Uv {
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) { Step "uv already on PATH ($(& uv --version))"; return }
    if (-not $Arch) { $Arch = Get-ArchLabel }
    $target = if ($Arch -eq "arm64") { "aarch64-pc-windows-msvc" } else { "x86_64-pc-windows-msvc" }
    $sha = if ($Arch -eq "arm64") { $env:MARIONETTE_UV_SHA256_WIN_ARM64 } else { $env:MARIONETTE_UV_SHA256_WIN_X64 }
    $version = $env:MARIONETTE_UV_VERSION
    # Same rule as install.sh: a pinned, immutable release asset verified against
    # the SHA256 in scripts/versions.env -- never `Invoke-RestMethod ... | iex`,
    # whose bytes come from a mutable URL and cannot be pinned.
    if (-not $version -or -not $sha) {
        if ($env:MARIONETTE_UV_ALLOW_UNVERIFIED -eq "1") {
            Warn "no pinned uv build for Windows/$Arch with MARIONETTE_UV_ALLOW_UNVERIFIED=1 -- using the UNVERIFIED astral.sh installer"
            try {
                Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
            } catch {
                Die "uv install failed: $_"
            }
            $uvLocalOverride = Join-Path $env:USERPROFILE ".local\bin"
            Add-SessionPath $uvLocalOverride
            $cargo = Join-Path $env:USERPROFILE ".cargo\bin"
            Add-SessionPath $cargo
            if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
                Die "uv installed but not on PATH. Add ~/.local/bin to PATH and re-run."
            }
            Step "uv ready ($(& uv --version))"
            return
        }
        Die "no pinned uv build for Windows/$Arch. Install uv yourself (https://docs.astral.sh/uv/) and re-run, or set MARIONETTE_UV_ALLOW_UNVERIFIED=1 to accept an unverified installer."
    }
    Say "Installing uv $version (Python toolchain manager)"
    $uvLocal = Join-Path $env:USERPROFILE ".local\bin"
    Ensure-Dir $uvLocal
    $stamp = [guid]::NewGuid().ToString("N")
    $zip = Join-Path $env:TEMP "marionette-uv-$stamp.zip"
    $extract = Join-Path $env:TEMP "marionette-uv-$stamp"
    try {
        Step "downloading uv $version ($target)"
        Invoke-WebRequest -Uri "https://github.com/astral-sh/uv/releases/download/$version/uv-$target.zip" -OutFile $zip -UseBasicParsing
        Verify-Sha256 $zip $sha
        Expand-Archive -Path $zip -DestinationPath $extract -Force
        # Layout-tolerant: the archive may or may not nest the binaries.
        $uvExe = Get-ChildItem -Path $extract -Recurse -Filter "uv.exe" | Select-Object -First 1
        if (-not $uvExe) { Die "uv.exe not found inside the verified archive" }
        Copy-Item $uvExe.FullName (Join-Path $uvLocal "uv.exe") -Force
        $uvxExe = Get-ChildItem -Path $extract -Recurse -Filter "uvx.exe" | Select-Object -First 1
        if ($uvxExe) { Copy-Item $uvxExe.FullName (Join-Path $uvLocal "uvx.exe") -Force }
    } catch {
        Die "uv install failed: $_"
    } finally {
        Remove-Item -Recurse -Force $zip, $extract -ErrorAction SilentlyContinue
    }
    Add-SessionPath $uvLocal
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Die "uv installed but not on PATH. Add $uvLocal to PATH and re-run."
    }
    Step "uv ready ($(& uv --version))"
}

# --- main install ------------------------------------------------------------
$Arch = Get-ArchLabel
Say "Installing Marionette for Windows/$Arch"

Ensure-Uv
Ensure-Git

# Clone or update (git must be on PATH now).
Ensure-Dir $MarionetteHome
if (Test-Path (Join-Path $Dest ".git")) {
    Say "Existing checkout at $Dest -- fetching $Branch"
    & git -C $Dest fetch --no-tags origin $Branch
    & git -C $Dest checkout $Branch
    try { & git -C $Dest merge --ff-only "origin/$Branch" } catch { Warn "local changes present; skipped fast-forward" }
} else {
    Say "Cloning $RepoUrl -> $Dest"
    & git clone --branch $Branch $RepoUrl $Dest
}

Set-Location $Dest
Ensure-Node

Say "Provisioning Python via uv (reads .python-version)"
& uv python install
if (Test-Path ".venv") {
    Step "reusing existing .venv"
} else {
    & uv venv .venv
}

Say "Installing Marionette (editable) + Puppetmaster into .venv"
# The pinned runtime spec, mirrored on every operational surface so a version
# bump must touch them all. The default path below does not need this string:
# uv.lock carries the same pin WITH SHA256 hashes and `uv sync --frozen` refuses
# to run if the lock drifts from pyproject. The literal stays declared so the pin
# remains visible and greppable.
$puppetSpec = if ($env:MARIONETTE_PUPPETMASTER_SPEC) { $env:MARIONETTE_PUPPETMASTER_SPEC } else { "puppetmaster-ai==1.62.0" }
if ($env:MARIONETTE_PUPPETMASTER_SPEC) {
    # Developer escape hatch: an arbitrary spec cannot be hash-verified.
    Warn "MARIONETTE_PUPPETMASTER_SPEC override in use -- installing WITHOUT lock hash verification"
    & uv pip install --python .venv -e .
    Assert-Native "uv pip install"
    & uv pip install --python .venv $puppetSpec
    Assert-Native "uv pip install"
} else {
    # Hash-verified install: uv.lock pins a SHA256 for every artifact (including
    # puppetmaster-ai), so the whole graph is checked against recorded hashes.
    # --frozen never rewrites the lock; --inexact keeps extra local packages.
    & uv sync --frozen --inexact
    Assert-Native "uv sync"
}

Say "Installing node deps + building the renderer"
Push-Location webapp
try {
    # Not `npm`: PowerShell takes npm.ps1 first, and the default policy of Windows refuses it.
    & npm.cmd ci
    Assert-Native "npm ci"
    & npm.cmd run build
    Assert-Native "npm run build"
} finally {
    Pop-Location
}

Say "Installing launchers into $BinDir"
Ensure-Dir $BinDir

# PowerShell takes marionette.ps1 before marionette.cmd, and the default policy of Windows refuses it.
Remove-Item (Join-Path $BinDir "marionette.ps1") -Force -ErrorAction SilentlyContinue

# The user name can hold a letter that the code page of cmd does not have, so cmd expands that part.
function Format-CmdPath([string]$Path) {
    if ($Path.StartsWith("$env:LOCALAPPDATA\", [StringComparison]::OrdinalIgnoreCase)) {
        return "%LOCALAPPDATA%" + $Path.Substring($env:LOCALAPPDATA.Length)
    }
    return $Path
}

$CmdLauncher = Join-Path $BinDir "marionette.cmd"
@(
"@echo off",
"setlocal",
"set ""MARIONETTE_DEST=$(Format-CmdPath $Dest)""",
"rem The portable Node and Git of the installer, when it needed them.",
"set ""PATH=$(Format-CmdPath $NodeDir);$(Format-CmdPath $GitDir)\cmd;%PATH%""",
"if ""%~1""==""doctor"" goto doctor",
"if ""%~1""==""dev"" goto dev",
"if ""%~1""==""update"" goto update",
"if ""%~1""==""desktop"" goto desktop",
"if ""%~1""=="""" goto desktop",
"echo usage: marionette [desktop^|dev^|doctor^|update] 1>&2",
"exit /b 2",
":doctor",
"powershell -NoProfile -ExecutionPolicy Bypass -File ""%MARIONETTE_DEST%\scripts\doctor.ps1""",
"exit /b %ERRORLEVEL%",
":dev",
"powershell -NoProfile -ExecutionPolicy Bypass -File ""%MARIONETTE_DEST%\scripts\dev.ps1""",
"exit /b %ERRORLEVEL%",
":update",
"git -C ""%MARIONETTE_DEST%"" pull --ff-only",
"if errorlevel 1 exit /b 1",
"pushd ""%MARIONETTE_DEST%\webapp""",
"call npm run build",
"set BUILD=%ERRORLEVEL%",
"popd",
"exit /b %BUILD%",
":desktop",
"powershell -NoProfile -ExecutionPolicy Bypass -File ""%MARIONETTE_DEST%\scripts\start.ps1""",
"exit /b %ERRORLEVEL%"
) | Set-Content -Path $CmdLauncher -Encoding Oem

Add-UserPath $BinDir
Add-SessionPath $BinDir

Say "Verifying the install"
& powershell -NoProfile -ExecutionPolicy Bypass -File "$Dest\scripts\doctor.ps1"
if ($LASTEXITCODE -ne 0) {
    Warn "doctor reported problems above -- Marionette may not run correctly until they are fixed."
}

Write-Host @"

Marionette is installed at: $Dest

Launch it:
  marionette            # daily use (built renderer, in-app updates)
  marionette dev        # contributor hot-reload (Vite HMR)
  marionette doctor     # re-check the environment
  marionette update     # git pull + rebuild

If 'marionette' is not found, open a new terminal (PATH was updated) or run:
  $CmdLauncher

Open Marionette, then Settings: paste any Full stack API key (OpenRouter,
Anthropic, OpenAI, Gemini, ...) or sign in with Codex / OpenCode Go. That one
credential runs the chat pilot and agentic workers. Cursor / Claude / Codex
CLI installs are optional — not required.
"@
