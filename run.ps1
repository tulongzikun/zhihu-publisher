# Run the project with its Windows virtual environment from any directory.
$ErrorActionPreference = 'Stop'
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $ProjectDir '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $Python)) {
    Write-Error "Virtual environment not found: $Python. Run: py -3 -m venv .venv"
    exit 1
}

if ($env:PYTHONPATH) {
    $env:PYTHONPATH = "$ProjectDir$([IO.Path]::PathSeparator)$env:PYTHONPATH"
} else {
    $env:PYTHONPATH = $ProjectDir
}

& $Python -m zhihu_publisher @args
exit $LASTEXITCODE
