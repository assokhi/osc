# osc installer (docs/plan 08). Install or update with one line in PowerShell:
#   irm https://github.com/assokhi/osc-releases/releases/latest/download/install.ps1 | iex
# Everything goes to %LOCALAPPDATA%\Programs\osc (no admin). Every download is checked against a SHA-256.
# Your settings (%APPDATA%\osc) and Telegram login (%USERPROFILE%\.tdl) are never touched here.
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'  # Windows PowerShell downloads ~10x slower with the progress bar
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

    # OSC_RELEASE_DIR: install from a local release folder (testing release.ps1 output before publishing).
    $Base = if ($env:OSC_RELEASE_DIR) { $env:OSC_RELEASE_DIR } else { 'https://github.com/assokhi/osc-releases/releases/latest/download' }
    $TdlUrl = 'https://github.com/iyear/tdl/releases/download/v0.20.4/tdl_Windows_64bit.zip'
    $TdlSha = '3f219779c07a4be628c34491b9910c18a3b0a0ca0b0aa4f283bb83ab33b007c8'  # = tools.lock
    $Root = Join-Path $env:LOCALAPPDATA 'Programs\osc'

    function Get-File($src, $dst) {
        if ($src -match '^https?://') { Invoke-WebRequest $src -OutFile $dst -UseBasicParsing } else { Copy-Item $src $dst }
    }
    function Assert-Sha($file, $want) {
        $got = (Get-FileHash $file -Algorithm SHA256).Hash
        if ($got -ne $want.ToUpper()) {
            throw "Safety check failed for $(Split-Path $file -Leaf) (its SHA-256 doesn't match). Nothing was installed."
        }
    }

    if (-not [Environment]::Is64BitOperatingSystem -or [Environment]::OSVersion.Version.Major -lt 10) {
        throw 'osc needs 64-bit Windows 10 or 11.'
    }
    if (Get-Process pythonw, python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$Root\*" }) {
        throw 'osc is open. Close the osc window (and let any sync finish), then run this line again.'
    }

    Write-Host 'Installing osc...'
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ('osc-install-' + [guid]::NewGuid())
    New-Item -ItemType Directory $tmp | Out-Null
    try {
        Get-File "$Base/SHA256SUMS" "$tmp\SHA256SUMS"
        if ((Get-Content "$tmp\SHA256SUMS" -Raw) -notmatch '(?m)^([0-9a-fA-F]{64}) \*?(osc-[0-9A-Za-z.]+\.zip)\s*$') {
            throw 'This release has no osc zip listed in SHA256SUMS.'
        }
        $sha, $zip = $Matches[1], $Matches[2]
        Write-Host "  downloading $zip"
        Get-File "$Base/$zip" "$tmp\$zip"
        Assert-Sha "$tmp\$zip" $sha
        Write-Host '  downloading tdl (the Telegram helper)'
        Get-File $TdlUrl "$tmp\tdl.zip"
        Assert-Sha "$tmp\tdl.zip" $TdlSha
        Expand-Archive "$tmp\$zip" "$tmp\osc"
        Expand-Archive "$tmp\tdl.zip" "$tmp\tdl"

        New-Item -ItemType Directory -Force "$Root\tools" | Out-Null
        # Move the old version aside first: a folder move is all-or-nothing, a delete can stop halfway.
        $aside = Join-Path $Root ('.old-' + [guid]::NewGuid())
        New-Item -ItemType Directory $aside | Out-Null
        $moved = @()
        foreach ($old in 'python', 'app', 'extension') {
            if (-not (Test-Path "$Root\$old")) { continue }
            try {
                Move-Item "$Root\$old" "$aside\$old"
                $moved += $old
            } catch {
                foreach ($m in $moved) { Move-Item "$aside\$m" "$Root\$m" }
                throw 'A file of the installed osc is still in use. Close osc, wait a minute, then run the line again. Nothing was changed.'
            }
        }
        Copy-Item -Recurse -Force "$tmp\osc\*" $Root
        Get-ChildItem $Root -Directory -Force -Filter '.old-*' | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        Copy-Item -Force (Get-ChildItem "$tmp\tdl" -Recurse -Filter tdl.exe | Select-Object -First 1).FullName "$Root\tools\tdl.exe"
    } finally {
        Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    }

    # osc's tdl extension: lets osc delete from Telegram with the same login (tdl itself can't delete).
    & "$Root\tools\tdl.exe" extension install --force "$Root\extension\tdl-osc.exe" *> $null
    if ($LASTEXITCODE) { Write-Host '  ! Deleting from Telegram inside osc will not work until you run this line again.' }

    # Start Menu entry: typing "osc" in Start opens the app.
    $lnk = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Programs')) 'osc.lnk'))
    $lnk.TargetPath = "$Root\python\pythonw.exe"
    $lnk.Arguments = '-m osc.app'
    $lnk.WorkingDirectory = $Root
    $lnk.IconLocation = "$Root\app\osc\osc.ico"
    $lnk.Description = 'osc: your files, kept safe in your own Telegram group'
    $lnk.Save()

    # `osc` command for terminals (new terminal windows pick it up).
    $userPath = "$([Environment]::GetEnvironmentVariable('Path', 'User'))"
    if (($userPath -split ';') -notcontains $Root) {
        [Environment]::SetEnvironmentVariable('Path', (($userPath -split ';' | Where-Object { $_ }) + $Root) -join ';', 'User')
    }

    Write-Host "osc $((Get-Content "$Root\VERSION").Trim()) is installed. Opening it now. Next time, type osc in the Start menu."
    Start-Process "$Root\python\pythonw.exe" -ArgumentList '-m', 'osc.app' -WorkingDirectory $Root
}
