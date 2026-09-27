# Build an osc release into .\dist (docs/plan 08). You publish it; this script only does that with -Publish.
#   .\release\release.ps1            build + print the publish command
#   .\release\release.ps1 -Publish   build + upload to github.com/assokhi/osc-releases (needs gh login)
# Test before publishing:  $env:OSC_RELEASE_DIR = "$PWD\dist"; .\dist\install.ps1
param([switch]$Publish)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Repo = Split-Path $PSScriptRoot
$PyUrl = 'https://www.python.org/ftp/python/3.14.7/python-3.14.7-embed-amd64.zip'
$PySha = 'd297e5ff019966817ad8502465176139f2d3d840fa4ed84b13bed399a6ab1f15'  # = tools.lock, python.org
$version = (Select-String -Path "$Repo\pyproject.toml" -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
$dist = "$Repo\dist"
$stage = "$dist\stage"

Push-Location $Repo
$ErrorActionPreference = 'Continue'  # unittest reports on stderr; PowerShell 5.1 would turn that into an error
try {
    python -m ruff check .
    if ($LASTEXITCODE) { throw 'Lint failed: nothing built.' }
    python -m unittest discover -s tests -t .
    if ($LASTEXITCODE) { throw 'Tests failed: nothing built.' }
} finally { Pop-Location; $ErrorActionPreference = 'Stop' }

if (Test-Path $dist) { Remove-Item -Recurse -Force $dist }
New-Item -ItemType Directory "$stage\python", "$stage\app" | Out-Null

$cache = "$env:LOCALAPPDATA\osc-build\$(Split-Path $PyUrl -Leaf)"
if (-not (Test-Path $cache)) {
    New-Item -ItemType Directory -Force (Split-Path $cache) | Out-Null
    Invoke-WebRequest $PyUrl -OutFile $cache -UseBasicParsing
}
if ((Get-FileHash $cache -Algorithm SHA256).Hash -ne $PySha.ToUpper()) {
    Remove-Item $cache
    throw 'The Python download failed its SHA-256 check: nothing built.'
}
Expand-Archive $cache "$stage\python"
# Where the bundled Python looks for code: its stdlib, itself, and ..\app (the osc package).
Set-Content "$stage\python\python314._pth" "python314.zip`r`n.`r`n..\app" -Encoding ascii
robocopy "$Repo\osc" "$stage\app\osc" /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
# osc's tdl extension (delete on Telegram), built from ext\tdl-osc against the pinned tdl version.
if (-not (Get-Command go -ErrorAction SilentlyContinue)) { throw 'Go is needed to build ext\tdl-osc (winget install GoLang.Go): nothing built.' }
New-Item -ItemType Directory "$stage\extension" | Out-Null
Push-Location "$Repo\ext\tdl-osc"
try {
    # -buildvcs=false: no commit stamp, so the binary changes only when ext\tdl-osc changes. Smart App Control
    # judges each new unsigned binary afresh (it once blocked a rebuild of unchanged code), so fewer new ones is safer.
    go build -trimpath -buildvcs=false -ldflags '-s -w' -o "$stage\extension\tdl-osc.exe" .
    if ($LASTEXITCODE) { throw 'Building ext\tdl-osc failed: nothing built.' }
} finally { Pop-Location }
Copy-Item "$PSScriptRoot\osc.cmd", "$PSScriptRoot\uninstall.ps1" $stage
Set-Content "$stage\VERSION" $version -Encoding ascii

& "$stage\python\python.exe" -c "import osc.app, osc.cli, sqlite3, tomllib; print('bundle ok')"
if ($LASTEXITCODE) { throw 'The bundled Python cannot import osc: nothing built.' }
Get-ChildItem $stage -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

$zip = "osc-$version.zip"
Compress-Archive "$stage\*" "$dist\$zip"
Remove-Item -Recurse -Force $stage
Copy-Item "$PSScriptRoot\install.ps1" $dist
Set-Content "$dist\SHA256SUMS" "$((Get-FileHash "$dist\$zip" -Algorithm SHA256).Hash.ToLower()) *$zip" -Encoding ascii

$notes = 'Install or update: irm https://github.com/assokhi/osc-releases/releases/latest/download/install.ps1 | iex'
$files = "$dist\$zip", "$dist\SHA256SUMS", "$dist\install.ps1"
if ($Publish) {
    gh release create "v$version" -R assokhi/osc-releases --title "osc $version" --notes $notes @files
    if ($LASTEXITCODE) { throw 'gh release create failed. If it said "Repository is empty": add a README to osc-releases on GitHub first.' }
} else {
    Write-Host "Built osc $version in $dist"
    Write-Host 'Publish with: .\release\release.ps1 -Publish'
}
