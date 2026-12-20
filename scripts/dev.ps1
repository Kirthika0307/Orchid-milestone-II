# Windows equivalent of the Makefile.  Usage:  .\scripts\dev.ps1 <task>
param(
    [Parameter(Position = 0)]
    [ValidateSet("help", "install", "up", "down", "logs", "migrate", "test", "test-unit",
                 "test-integration", "lint", "format", "typecheck", "ingest", "evals", "ui")]
    [string]$Task = "help"
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

function Invoke-Step([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

switch ($Task) {
    "help"             { Get-Content (Join-Path $PSScriptRoot "..\Makefile") | Select-String '@echo' | ForEach-Object { ($_ -replace '.*@echo "', '') -replace '"$', '' } }
    "install"          { Invoke-Step python @("-m", "pip", "install", "-e", ".[api,ingestion,ui,dev]") }
    "up"               { Invoke-Step docker @("compose", "up", "-d", "--build") }
    "down"             { Invoke-Step docker @("compose", "down") }
    "logs"             { Invoke-Step docker @("compose", "logs", "-f") }
    "migrate"          { Invoke-Step docker @("compose", "run", "--rm", "api", "alembic", "upgrade", "head") }
    "test"             { Invoke-Step python @("-m", "pytest", "tests/unit"); Invoke-Step python @("-m", "pytest", "tests/integration") }
    "test-unit"        { Invoke-Step python @("-m", "pytest", "tests/unit") }
    "test-integration" { Invoke-Step python @("-m", "pytest", "tests/integration") }
    "lint"             { Invoke-Step python @("-m", "ruff", "check", "."); Invoke-Step python @("-m", "black", "--check", ".") }
    "format"           { Invoke-Step python @("-m", "ruff", "check", "--fix", "."); Invoke-Step python @("-m", "black", ".") }
    "typecheck"        { Invoke-Step python @("-m", "mypy") }
    "ingest"           { Invoke-Step docker @("compose", "run", "--rm", "worker", "python", "-m", "ingestion.pipeline") }
    "evals"            { Invoke-Step python @("evals/run_evals.py", "all", "--offline") }
    "ui"               { Invoke-Step python @("-m", "streamlit", "run", "app/ui/streamlit_app.py") }
}
