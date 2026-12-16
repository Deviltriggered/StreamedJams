$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
Set-Location -LiteralPath $PSScriptRoot

$checkOnly = '--check' -in $args
$pythonOnly = '--python-only' -in $args
$withBrowser = '--with-browser' -in $args
foreach ($option in $args) {
    if ($option -notin '--check', '--python-only', '--with-browser') {
        Write-Host "Unknown option: $option" -ForegroundColor Red
        Write-Host 'Usage: Install-StreamedJams.cmd [--check] [--python-only] [--with-browser]'
        exit 2
    }
}

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$requirements = Join-Path $PSScriptRoot 'requirements.txt'
$pythonMinimum = 'import sys; print(sys.version.split()[0]); sys.exit(sys.version_info < (3, 10))'
$toolCache = Join-Path $PSScriptRoot '.venv\tool-bin'

function Show-Status {
    param([string]$State, [string]$Message)
    $color = switch ($State) { 'OK' { 'Green' } 'FAIL' { 'Red' } 'WARN' { 'Yellow' } default { 'Cyan' } }
    Write-Host "[$State] $Message" -ForegroundColor $color
}

function Update-ToolPath {
    $parts = @($toolCache, $env:Path)
    if ($env:LOCALAPPDATA) { $parts += Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links' }
    $parts += [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $parts += [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (($parts -split ';' | Where-Object { $_ } | Select-Object -Unique) -join ';')
}

function Invoke-Probe {
    param([string]$Program, [string[]]$Arguments)
    $ErrorActionPreference = 'Continue'
    $command = Get-Command $Program -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $command) {
        return [pscustomobject]@{ Passed = $false; Text = "$Program was not found on PATH." }
    }
    $output = & $command.Source @Arguments 2>&1
    [pscustomobject]@{ Passed = $LASTEXITCODE -eq 0; Text = ($output -join [Environment]::NewLine); Path = $command.Source }
}

function Test-Tool {
    param([string]$Name)
    if ($Name -eq 'deno') {
        $version = Invoke-Probe $Name @('--version')
        if (-not $version.Passed -or $version.Text -notmatch '(?m)^deno (\d+\.\d+\.\d+)' -or [version]$Matches[1] -lt [version]'2.3.0') {
            return [pscustomobject]@{ Passed = $false; Text = 'Deno 2.3.0 or newer is required for YouTube.' }
        }
        $runtime = Invoke-Probe $Name @('eval', '--no-config', 'console.log(6 * 7)')
        $runtime.Passed = $runtime.Passed -and $runtime.Text.Trim() -eq '42'
        if ($runtime.Passed) { $runtime.Text = ($version.Text -split '\r?\n')[0] + " ($($version.Path))" }
        return $runtime
    }

    $version = Invoke-Probe $Name @('-version')
    if (-not $version.Passed) { return $version }
    $probeVersion = Invoke-Probe 'ffprobe' @('-version')
    if (-not $probeVersion.Passed) { return $probeVersion }
    $encoders = Invoke-Probe $Name @('-hide_banner', '-encoders')
    if (-not $encoders.Passed) { return $encoders }
    $required = @('libx264', 'libvpx-vp9', 'libmp3lame', 'libopus', 'aac', 'flac', 'pcm_s16le', 'pcm_s24le', 'png')
    $missing = @($required | Where-Object { $encoders.Text -notmatch "(?m)^\s*\S{6}\s+$([regex]::Escape($_))\s" })
    if ($missing.Count) {
        return [pscustomobject]@{ Passed = $false; Text = "Missing FFmpeg encoders: $($missing -join ', ')." }
    }

    $sample = [IO.Path]::GetTempFileName()
    try {
        $samples = @(
            @{ Input = 'sine=frequency=440:duration=0.15'; Arguments = @('-c:a','libmp3lame','-f','mp3'); Codec = 'mp3' },
            @{ Input = 'color=blue:s=64x64:r=12:d=0.2'; Arguments = @('-c:v','libvpx-vp9','-row-mt','1','-fps_mode','passthrough','-f','webm'); Codec = 'vp9' }
        )
        foreach ($test in $samples) {
            $encodeArgs = @('-nostdin','-v','error','-y','-f','lavfi','-i',$test.Input) + $test.Arguments + @($sample)
            $encoded = Invoke-Probe $Name $encodeArgs
            if (-not $encoded.Passed) { return $encoded }
            $decoded = Invoke-Probe 'ffprobe' @('-v','error','-show_entries','stream=codec_name','-of','csv=p=0',$sample)
            if (-not $decoded.Passed -or $decoded.Text.Trim() -ne $test.Codec) {
                return [pscustomobject]@{ Passed = $false; Text = "FFprobe could not verify the $($test.Codec) test file. $($decoded.Text)" }
            }
        }
        $build = ($version.Text -split ' Copyright')[0]
        return [pscustomobject]@{ Passed = $true; Text = "$build; MP3 and VP9 encoded and read by FFprobe ($($probeVersion.Path))" }
    } finally {
        Remove-Item -LiteralPath $sample -ErrorAction SilentlyContinue
    }
}

try {
    Update-ToolPath
    Show-Status 'INFO' $(if ($checkOnly) { 'Checking dependencies without installing.' } else { 'Preparing StreamedJams dependencies.' })
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        if ($checkOnly) { throw 'The .venv is missing. Run Install-StreamedJams.cmd to install dependencies.' }
        $launcher = 'py'
        $launcherArgs = @('-3')
        $detected = Invoke-Probe $launcher ($launcherArgs + @('-c', $pythonMinimum))
        if (-not $detected.Passed) {
            $launcher = 'python'
            $launcherArgs = @()
            $detected = Invoke-Probe $launcher @('-c', $pythonMinimum)
        }
        if (-not $detected.Passed) { throw 'Python 3.10+ is required. Install it and reopen the terminal.' }
        Show-Status 'INFO' "Creating .venv with Python $($detected.Text)"
        & $detected.Path @launcherArgs -m venv (Join-Path $PSScriptRoot '.venv')
        if ($LASTEXITCODE) { throw 'Could not create .venv.' }
    }

    $detected = Invoke-Probe $python @('-c', $pythonMinimum)
    if (-not $detected.Passed) { throw "Invalid Python environment at $python. Python 3.10+ is required." }
    Show-Status 'OK' "Python $($detected.Text) ($python)"

    $resolveArgs = @('-m', 'pip', '--disable-pip-version-check', 'install', '--dry-run', '--no-index', '-q', '-r', $requirements)
    $packages = Invoke-Probe $python $resolveArgs
    if (-not $packages.Passed -and -not $checkOnly) {
        Show-Status 'INFO' 'Installing Python packages from requirements.txt.'
        & $python -m pip --disable-pip-version-check install --no-input -r $requirements
        if ($LASTEXITCODE) { throw 'Python packages could not be installed.' }
        $packages = Invoke-Probe $python $resolveArgs
    }
    if (-not $packages.Passed) { throw "Requirements are missing or incompatible.`n$($packages.Text)" }
    $integrity = Invoke-Probe $python @('-m', 'pip', '--disable-pip-version-check', 'check')
    if (-not $integrity.Passed) { throw "Python dependency conflicts.`n$($integrity.Text)" }
    $imports = Invoke-Probe $python @('-c', 'import app, yt_dlp_ejs, tkinter; print(app.YTDLP_VERSION)')
    if (-not $imports.Passed) { throw "App imports failed.`n$($imports.Text)" }
    Show-Status 'OK' "Python requirements, app imports, Tk and yt-dlp-ejs (yt-dlp $($imports.Text))."

    $failed = $false
    if (-not $pythonOnly) {
        $tools = @(Select-String -LiteralPath $requirements -Pattern '^# winget (\S+) (\S+)$')
        if (-not $tools.Count) { throw 'No WinGet tool entries were found in requirements.txt.' }
        foreach ($entry in $tools) {
            $name = $entry.Matches[0].Groups[1].Value
            $id = $entry.Matches[0].Groups[2].Value
            Show-Status 'INFO' "Checking $name."
            $result = Test-Tool $name
            if (-not $result.Passed -and -not $checkOnly) {
                if (Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue) {
                    Show-Status 'WARN' "$($result.Text) Running WinGet for $id."
                    winget.exe install --id $id --exact --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity
                    $wingetExit = $LASTEXITCODE
                    Update-ToolPath
                    $result = Test-Tool $name
                    if (-not $result.Passed) {
                        Show-Status 'WARN' "WinGet returned $wingetExit. Check its output and which $name executable is first on PATH."
                    }
                } else {
                    Show-Status 'WARN' "WinGet was not found. Install $id manually or add the executable to PATH."
                }
            }
            if ($result.Passed) { Show-Status 'OK' $result.Text }
            else { Show-Status 'FAIL' $result.Text; $failed = $true }
        }
    } else {
        Show-Status 'INFO' 'Python-only mode. System tool checks skipped.'
    }

    if ($withBrowser) {
        $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PSScriptRoot '.venv\pw-browsers'
        $browserCheck = 'from playwright.sync_api import sync_playwright; p = sync_playwright().start(); b = p.chromium.launch(); print(b.version); b.close(); p.stop()'
        $browser = Invoke-Probe $python @('-c', $browserCheck)
        if (-not $browser.Passed -and -not $checkOnly) {
            Show-Status 'INFO' 'Installing Chromium for Playwright.'
            & $python -m playwright install chromium
            $browser = Invoke-Probe $python @('-c', $browserCheck)
        }
        if ($browser.Passed) { Show-Status 'OK' "Chromium $($browser.Text) launched with Playwright." }
        else { Show-Status 'FAIL' "Chromium could not launch.`n$($browser.Text)"; $failed = $true }
    }

    if (-not $pythonOnly) {
        foreach ($optional in @('aria2c', 'fpcalc')) {
            $found = Get-Command $optional -CommandType Application -ErrorAction SilentlyContinue
            if ($found) { Show-Status 'INFO' "Optional $optional is available." }
            else { Show-Status 'INFO' "Optional $optional is not on PATH." }
        }
    }
    if ($failed) { throw 'One or more requested dependency checks failed.' }
    Show-Status 'OK' 'All requested dependency checks passed.'
    exit 0
} catch {
    Show-Status 'FAIL' $_.Exception.Message
    exit 1
}
