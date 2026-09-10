# Copy the record database out of the local PostgreSQL service and into the
# containerised one from docker-compose.yml.
#
#   docker compose up -d
#   pwsh scripts/migrate_to_docker.ps1
#
# Data only. The schema in the container was created by
# docker/initdb/10-uzi-image-analysis.sh out of scripts/postgres_init.sql, and
# that file stays the one definition of it -- a --schema-only dump restored on
# top would be a second, silently diverging copy.
#
# Reads both sets of credentials from .env. The database name is the same at each
# end; the port and the login are not. The source is read as uzi_image_ana
# (RECORD_DB_OWNER_PASSWORD) because that is the only role the older server has,
# and the target is written as uzi_app (RECORD_DB_USER/RECORD_DB_PASSWORD), the
# login this project now uses. Ports differ because the local service still owns
# 5432 and keeps owning it until this has been verified.
#
# Nothing here writes to the source. It is a read, a restore and a comparison;
# the local server is left running and intact, and is what to fall back to if
# the counts disagree.
#
# The bash equivalent, if you would rather not run this:
#
#   export PGPASSWORD=...
#   pg_dump -h localhost -p 5432 -U uzi_image_ana -d uzi_image_analysis \
#     --data-only --no-owner --no-privileges \
#     -t image_urls -t image_matches -t image_scenes -t image_vectors \
#     | psql -h localhost -p 5433 -U uzi_image_ana -d uzi_image_analysis -v ON_ERROR_STOP=1

[CmdletBinding()]
param(
  [string]$SourceHost = 'localhost',
  [int]$SourcePort = 5432,
  [string]$TargetHost = 'localhost',
  [int]$TargetPort = 5433,
  # Blank means "work it out from .env": the owner role for the source, the
  # application login for the target. See the block that resolves them.
  [string]$SourceUser = '',
  [string]$SourcePassword = '',
  [string]$TargetUser = '',
  [string]$TargetPassword = '',
  # Empty the target tables before restoring. Needed for a second run: the
  # restore is a COPY, so rows already there come back as a duplicate-key error
  # rather than as an upsert.
  [switch]$Force,
  # Dump and compare, restore nothing.
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $repoRoot '.env'

# The four tables this service owns. Named explicitly rather than dumping the
# whole database so that anything else living in it -- someone else's table, a
# scratch copy -- is left behind rather than quietly carried across.
$tables = @('image_urls', 'image_matches', 'image_scenes', 'image_vectors')

# --- Where the tools are ------------------------------------------------------
# The client has to be at least as new as the server it reads: pg_dump refuses a
# server newer than itself. Take the highest version installed rather than
# whatever happens to be first on PATH, which on this machine is nothing.

function Find-PgBin([string]$exe) {
  $onPath = Get-Command $exe -ErrorAction SilentlyContinue
  if ($null -ne $onPath) { return $onPath.Source }
  $candidates = Get-ChildItem "C:\Program Files\PostgreSQL\*\bin\$exe" -ErrorAction SilentlyContinue |
    Sort-Object { [int]($_.Directory.Parent.Name) } -Descending
  if ($candidates.Count -eq 0) {
    throw "$exe not found on PATH or under C:\Program Files\PostgreSQL"
  }
  return $candidates[0].FullName
}

$pgDump = Find-PgBin 'pg_dump.exe'
$psql = Find-PgBin 'psql.exe'

# --- Credentials --------------------------------------------------------------

function Read-EnvValue([string]$key) {
  if (-not (Test-Path $envFile)) { throw "no .env at $envFile" }
  foreach ($line in Get-Content $envFile) {
    if ($line -match "^\s*$key\s*=\s*(.*)$") {
      return $Matches[1].Trim().Trim('"').Trim("'")
    }
  }
  return ''
}

$dbName = Read-EnvValue 'RECORD_DB_NAME'
if ([string]::IsNullOrWhiteSpace($dbName)) { $dbName = 'uzi_image_analysis' }

# The two ends do NOT share a login. The container has uzi_app, created by
# scripts/postgres_app_role.sql and a member of the schema owner; the server
# being migrated from predates that role and has only uzi_image_ana. So the
# source is read as the owner and the target is written as the application
# login -- one set of credentials would fail at one end or the other.
#
# Override either pair on the command line when migrating between two servers
# that are arranged differently.
$srcUser = if ($SourceUser) { $SourceUser } else { 'uzi_image_ana' }
$srcPass = if ($SourcePassword) { $SourcePassword } else { Read-EnvValue 'RECORD_DB_OWNER_PASSWORD' }
$tgtUser = if ($TargetUser) { $TargetUser } else { Read-EnvValue 'RECORD_DB_USER' }
$tgtPass = if ($TargetPassword) { $TargetPassword } else { Read-EnvValue 'RECORD_DB_PASSWORD' }
if ([string]::IsNullOrWhiteSpace($tgtUser)) { $tgtUser = 'uzi_app' }
if ([string]::IsNullOrWhiteSpace($srcPass)) {
  throw 'no source password: set RECORD_DB_OWNER_PASSWORD in .env or pass -SourcePassword'
}
if ([string]::IsNullOrWhiteSpace($tgtPass)) {
  throw 'no target password: set RECORD_DB_PASSWORD in .env or pass -TargetPassword'
}

# PGPASSWORD is process-wide, so it is set immediately before each call rather
# than once at the top -- the two ends have different passwords now, and a stale
# one shows up as an authentication failure that reads like the wrong host.
function Invoke-Psql([string]$hostName, [int]$port, [string]$user, [string]$password, [string]$sql) {
  $env:PGPASSWORD = $password
  $out = & $psql -h $hostName -p $port -U $user -d $dbName `
    -v ON_ERROR_STOP=1 --no-psqlrc -At -c $sql
  if ($LASTEXITCODE -ne 0) { throw "psql failed as $user on ${hostName}:${port}: $sql" }
  return $out
}

function Get-Counts([string]$hostName, [int]$port, [string]$user, [string]$password) {
  $counts = [ordered]@{}
  foreach ($t in $tables) {
    $out = Invoke-Psql $hostName $port $user $password "SELECT COUNT(*) FROM $t"
    $counts[$t] = [int]$out
  }
  return $counts
}

# --- Look at both ends before touching either ---------------------------------

Write-Host "source  ${srcUser}@${SourceHost}:${SourcePort}/$dbName"
$before = Get-Counts $SourceHost $SourcePort $srcUser $srcPass
$before.GetEnumerator() | ForEach-Object { Write-Host ("  {0,-14} {1,8}" -f $_.Key, $_.Value) }

Write-Host "target  ${tgtUser}@${TargetHost}:${TargetPort}/$dbName"
$targetBefore = Get-Counts $TargetHost $TargetPort $tgtUser $tgtPass
$targetBefore.GetEnumerator() | ForEach-Object { Write-Host ("  {0,-14} {1,8}" -f $_.Key, $_.Value) }

$occupied = @($targetBefore.GetEnumerator() | Where-Object { $_.Value -gt 0 })
if ($occupied.Count -gt 0 -and -not $Force -and -not $DryRun) {
  throw ("target already holds rows ({0}). Re-run with -Force to empty those tables first." -f
    (($occupied | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join ', '))
}

# --- Dump ---------------------------------------------------------------------

$dumpDir = Join-Path $repoRoot 'image_data'
New-Item -ItemType Directory -Force -Path $dumpDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$dumpPath = Join-Path $dumpDir "record_db_$stamp.sql"

# --no-owner/--no-privileges: the two servers do not have the same role list --
# the target has uzi_app, the source does not -- so the dump must not carry a
# SET SESSION AUTHORIZATION or a GRANT naming roles the other end lacks.
$env:PGPASSWORD = $srcPass
$dumpArgs = @('-h', $SourceHost, '-p', $SourcePort, '-U', $srcUser, '-d', $dbName,
  '--data-only', '--no-owner', '--no-privileges')
foreach ($t in $tables) { $dumpArgs += @('-t', $t) }
$dumpArgs += @('-f', $dumpPath)

& $pgDump @dumpArgs
if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed' }
$dumpSize = [math]::Round((Get-Item $dumpPath).Length / 1MB, 2)
Write-Host "dumped  $dumpPath ($dumpSize MB)"

if ($DryRun) {
  Write-Host 'dry run -- nothing restored'
  exit 0
}

# --- Restore ------------------------------------------------------------------

if ($occupied.Count -gt 0) {
  $list = ($tables -join ', ')
  Write-Host "emptying $list on the target"
  Invoke-Psql $TargetHost $TargetPort $tgtUser $tgtPass "TRUNCATE $list" | Out-Null
}

# --single-transaction: the COPYs either all land or none do, so a failure
# leaves the target as it was instead of half migrated.
$env:PGPASSWORD = $tgtPass
& $psql -h $TargetHost -p $TargetPort -U $tgtUser -d $dbName `
  -v ON_ERROR_STOP=1 --no-psqlrc --single-transaction -f $dumpPath
if ($LASTEXITCODE -ne 0) { throw 'restore failed -- the target was rolled back, the source is untouched' }

# --- Verify -------------------------------------------------------------------

$after = Get-Counts $TargetHost $TargetPort $tgtUser $tgtPass
$bad = @()
Write-Host ''
Write-Host ("{0,-14} {1,8} {2,8}" -f 'table', 'source', 'target')
foreach ($t in $tables) {
  $matched = $before[$t] -eq $after[$t]
  if ($matched) { $note = '' } else { $note = '  MISMATCH'; $bad += $t }
  Write-Host ("{0,-14} {1,8} {2,8}{3}" -f $t, $before[$t], $after[$t], $note)
}

if ($bad.Count -gt 0) {
  throw ("row counts disagree on: {0}. The local server on {1} is unchanged -- keep using it." -f
    ($bad -join ', '), $SourcePort)
}

Write-Host ''
Write-Host "OK. Set RECORD_DB_PORT=$TargetPort in .env to point the app at the container."
Write-Host "The local server on $SourcePort still holds the same rows; drop it only once the app has run against the container."
