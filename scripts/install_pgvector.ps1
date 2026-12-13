# Builds pgvector from the official repo (github.com/pgvector/pgvector) and installs it
# into PostgreSQL 18. Needs VS 2022 Build Tools (C++). The install step asks for admin.
#   powershell -ExecutionPolicy Bypass -File scripts\install_pgvector.ps1 [-BuildDir <path>]
param([string]$BuildDir = (Join-Path $env:TEMP 'pgvector-build'))
$ErrorActionPreference = 'Stop'

$pgRoot = 'C:\Program Files\PostgreSQL\18'
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vsPath = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vsPath) { throw 'VS C++ Build Tools not found.' }
$vcvars = Join-Path $vsPath 'VC\Auxiliary\Build\vcvars64.bat'

# Latest release tag (vX.Y.Z), not the development branch.
$tag = git ls-remote --tags --refs https://github.com/pgvector/pgvector.git |
    ForEach-Object { ($_ -split 'refs/tags/')[1] } |
    Where-Object { $_ -match '^v\d+\.\d+\.\d+$' } |
    Sort-Object { [version]$_.TrimStart('v') } | Select-Object -Last 1
Write-Host "pgvector $tag"

if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
git clone --quiet --depth 1 --branch $tag https://github.com/pgvector/pgvector.git $BuildDir
if ($LASTEXITCODE -ne 0) { throw 'git clone failed' }

$build = "call `"$vcvars`" >nul && set `"PGROOT=$pgRoot`" && cd /d `"$BuildDir`" && nmake /nologo /F Makefile.win"
cmd /c $build
if ($LASTEXITCODE -ne 0) { throw 'build failed' }

Write-Host 'Installing into PostgreSQL (admin prompt)...'
$install = "$build install"
$p = Start-Process cmd -ArgumentList "/c $install" -Verb RunAs -Wait -PassThru
if ($p.ExitCode -ne 0) { throw "install failed (exit $($p.ExitCode))" }

if (-not (Test-Path "$pgRoot\share\extension\vector.control")) { throw 'vector.control not found after install' }
Write-Host "pgvector $tag installed. Now re-run scripts\setup_db.ps1 to enable it in the oracle database."
