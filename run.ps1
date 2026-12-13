# Starts Oracle and restarts it when /dev restart is used (exit code 3).
$root = $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
do {
    & $py (Join-Path $root 'bot.py')
    $code = $LASTEXITCODE
} while ($code -eq 3)
exit $code
