# NiOwl plugin installer for Windows (PowerShell 5.1+). No admin rights needed: skills are linked with junctions.
#
#   install.ps1 claude              prepare the Claude Code plugin (then /plugin marketplace add + /plugin install)
#   install.ps1 agy                 Antigravity CLI: native plugin in ~/.gemini/config/plugins/niowl (MCP, skills, hooks, rules)
#   install.ps1 all
#   install.ps1 uninstall agy       (also: -Uninstall agy)   undo exactly what install did
#   install.ps1 update              (also: -Update)          refresh the installed copy
#   install.ps1 status
#   install.ps1 pair claude [--url URL] [--kb]               ask the owner for access (approve in NIRINA Konsol)
#
# Options: --user-home DIR, --niowl-home DIR, --python PATH, --force. The work is done by installer\niowl_install.py
# (standard library Python). Python is found in this order: $env:NIOWL_PYTHON, py -3, python3, python.

$ErrorActionPreference = 'Stop'

function Test-NiowlPython([string]$Exe, [string[]]$Pre) {
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $Exe @Pre -c "import sys; print(1 if sys.version_info >= (3, 8) else 0)" 2>$null
        return ($LASTEXITCODE -eq 0 -and "$out".Trim() -eq '1')
    } catch {
        return $false
    }
}

$candidates = @()
if ($env:NIOWL_PYTHON) { $candidates += ,@($env:NIOWL_PYTHON, @()) }
if (Get-Command py -ErrorAction SilentlyContinue) { $candidates += ,@('py', @('-3')) }
foreach ($name in @('python3', 'python')) {
    if (Get-Command $name -ErrorAction SilentlyContinue) { $candidates += ,@($name, @()) }
}

$python = $null
$pre = @()
foreach ($c in $candidates) {
    if (Test-NiowlPython $c[0] $c[1]) { $python = $c[0]; $pre = $c[1]; break }
}
if (-not $python) {
    Write-Host 'NiOwl installer: Python 3.8+ not found. Install Python or set NIOWL_PYTHON to python.exe.'
    exit 1
}

$script = Join-Path $PSScriptRoot 'installer\niowl_install.py'
& $python @pre -I -B $script @args
exit $LASTEXITCODE
