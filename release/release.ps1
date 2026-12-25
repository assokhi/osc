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

function Get-Pinned($url, $sha) {  # download once, check every time
    $file = "$env:LOCALAPPDATA\osc-build\$(Split-Path $url -Leaf)"
    if (-not (Test-Path $file)) {
        New-Item -ItemType Directory -Force (Split-Path $file) | Out-Null
        Invoke-WebRequest $url -OutFile $file -UseBasicParsing
    }
    if ((Get-FileHash $file -Algorithm SHA256).Hash -ne $sha.ToUpper()) {
        Remove-Item $file
        throw "$(Split-Path $url -Leaf) failed its SHA-256 check: nothing built."
    }
    $file
}
Expand-Archive (Get-Pinned $PyUrl $PySha) "$stage\python"
# Where the bundled Python looks for code: its stdlib, itself, and ..\app (osc and Telethon).
Set-Content "$stage\python\python314._pth" "python314.zip`r`n.`r`n..\app" -Encoding ascii
robocopy "$Repo\osc" "$stage\app\osc" /E /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
# Telethon and what it needs: plain Python, no .exe or .dll that Smart App Control could block.
foreach ($m in Select-String -Path "$Repo\tools.lock" -Pattern '(https://files\.pythonhosted\.org/\S+)\s+([0-9a-f]{64})\s*$') {
    & "$env:SystemRoot\System32\tar.exe" -xf (Get-Pinned $m.Matches[0].Groups[1].Value $m.Matches[0].Groups[2].Value) -C "$stage\app"
    if ($LASTEXITCODE) { throw "Unpacking $($m.Line) failed: nothing built." }
}
Move-Item "$stage\app\pyaes-*\pyaes" "$stage\app\pyaes"  # the only one published as source; its licence stays beside it
Copy-Item "$PSScriptRoot\osc.cmd", "$PSScriptRoot\uninstall.ps1" $stage
Set-Content "$stage\VERSION" $version -Encoding ascii

& "$stage\python\python.exe" -c "import osc.app, osc.cli, osc.tg, pyaes, pyasn1, rsa, sqlite3, tomllib; print('bundle ok')"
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
