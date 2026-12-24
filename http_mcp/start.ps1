# NiOwl Streamable HTTP MCP launcher for Windows (PowerShell 5.1+). Zero external dependencies.
#
#   powershell -ExecutionPolicy Bypass -File http_mcp\start.ps1
#   powershell -ExecutionPolicy Bypass -File http_mcp\start.ps1 --client agy --tunnel tailscale
#
# Python is found in this order: $env:NIOWL_PYTHON, py -3, python3, python.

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
    Write-Host 'NiOwl HTTP MCP: Python 3.8+ not found. Install Python or set NIOWL_PYTHON to python.exe.'
    exit 1
}

$script = Join-Path $PSScriptRoot 'niowl_http_mcp.py'
& $python @pre -I -B $script @args
exit $LASTEXITCODE
