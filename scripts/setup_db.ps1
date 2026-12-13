# Creates the oracle database and its two roles (read-write and read-only).
# Run it yourself; psql will ask for YOUR postgres superuser password.
#   powershell -ExecutionPolicy Bypass -File scripts\setup_db.ps1
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) { throw ".env not found. Run: python scripts\init_env.py" }

$vals = @{}
Get-Content $envFile | ForEach-Object {
    if ($_ -match '^\s*([A-Z_]+)\s*=\s*(.*)$') { $vals[$Matches[1]] = $Matches[2].Trim() }
}

function Get-UrlPassword([string]$url) {
    $u = [Uri]$url
    return [Uri]::UnescapeDataString($u.UserInfo.Split(':', 2)[1])
}

$rwPw = Get-UrlPassword $vals['DATABASE_URL']
$roPw = Get-UrlPassword $vals['DATABASE_RO_URL']

$psql = 'C:\Program Files\PostgreSQL\18\bin\psql.exe'
& $psql -U postgres -h localhost -d postgres `
    -v "oracle_pw=$rwPw" -v "oracle_ro_pw=$roPw" `
    -f (Join-Path $root 'db\setup.sql')
if ($LASTEXITCODE -ne 0) { throw "psql failed (exit $LASTEXITCODE)" }
Write-Host "Database ready. The bot creates its tables on first start."
