# Deploy the President Watch API (watch-be) to the production server.
#
# Run:  double-click scripts\deploy.bat   (or: powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1)
#
# You will be asked for the server password twice (once to upload, once to run the update).
# The password is typed by you into ssh; it is never stored by this script.
#
# What it does:
#   1. Packs the committed code of `main` (origin/main once a GitHub remote "origin" exists, else
#      the local main branch). Never .env, databases, .venv or untracked files.
#   2. Uploads it to the server.
#   3. On the server: backs up the folder (without .venv), unpacks, updates the Python packages,
#      restarts only the pm2 app watch-be, checks it is online and answering.
#   4. Checks https://watch.milgpt.com/api from this PC (401 = up and asking for sign-in).
#
# The server's own .env in /var/www/watch-be is never uploaded, overwritten or printed.
# First time: use LAUNCH.bat in the president-watch folder instead (it creates the .env).

param(
  [string]$Branch = 'main',
  [string]$ServerHost = '46.202.173.12',
  [string]$User = 'root'
)

$ErrorActionPreference = 'Stop'
$RemoteDir = '/var/www/watch-be'
$Pm2Name = 'watch-be'
$HealthUrl = 'https://watch.milgpt.com/api/president/profile'
$Target = "$User@$ServerHost"
$RemoteArchive = '/tmp/watch-be-deploy.tgz'

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }
function Fail($text) {
  Write-Host "`nDEPLOY FAILED: $text" -ForegroundColor Red
  Read-Host 'Press Enter to close'
  exit 1
}

foreach ($tool in 'git', 'ssh', 'scp') {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { Fail "$tool is not installed or not on PATH." }
}

$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

# 1. Which commit
$ref = $Branch
git remote get-url origin 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) {
  Step "Fetching origin/$Branch"
  git fetch origin $Branch
  if ($LASTEXITCODE -ne 0) { Fail 'git fetch failed. Check your internet connection and GitHub access.' }
  $ref = "origin/$Branch"
} else {
  Step "No GitHub remote yet: deploying the committed local branch $Branch"
}
$commit = (git log -1 --format='%h %s' $ref)
if ($LASTEXITCODE -ne 0 -or -not $commit) { Fail "$ref not found." }
Write-Host "Deploying: $commit"

# 2. Pack only committed code
Step 'Packing the code'
$archive = Join-Path $env:TEMP 'watch-be-deploy.tgz'
if (Test-Path $archive) { Remove-Item $archive -Force }
git archive --format=tar.gz -o $archive $ref
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $archive)) { Fail 'git archive failed.' }
Write-Host ('Package size: {0:N0} KB' -f ((Get-Item $archive).Length / 1KB))

# 3. Upload
Step 'Uploading (enter the server password when asked)'
scp $archive "${Target}:$RemoteArchive"
if ($LASTEXITCODE -ne 0) { Fail 'Upload failed. Wrong password, or the server is unreachable.' }

# 4. One ssh command, sent base64-encoded so no quoting can break it.
Step 'Updating the server (enter the server password again)'
$bash = @"
set -e
APP=$Pm2Name
DIR=$RemoteDir
ARCHIVE=$RemoteArchive
if [ ! -f "`$DIR/.env" ]; then
  echo "`$DIR/.env does not exist yet. Run LAUNCH.bat once first."
  exit 1
fi
cd "`$DIR"
TS=`$(date +%Y%m%d-%H%M%S)
tar czf "`$DIR-backup-`$TS.tgz" --exclude=.venv --exclude=__pycache__ .
echo "Backup saved to `$DIR-backup-`$TS.tgz"
tar xzf "`$ARCHIVE" -C "`$DIR"
rm -f "`$ARCHIVE"
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
.venv/bin/pip install --quiet --disable-pip-version-check -r requirements.txt
pm2 startOrReload scripts/ecosystem.config.js --update-env
sleep 10
pm2 describe "`$APP" | grep -E 'status|restarts' | head -3
pm2 describe "`$APP" | grep -q online
PORT=`$(grep -E '^WATCH_BE_PORT=' .env | head -1 | cut -d= -f2 | tr -d '[:space:]')
PORT=`${PORT:-5013}
CODE=`$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "http://127.0.0.1:`$PORT/api/president/profile" || true)
echo "API on port `$PORT answered HTTP `$CODE (401 = up, sign-in required)"
pm2 logs "`$APP" --lines 15 --nostream
"@
$bash = $bash -replace "`r`n", "`n"
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($bash))
ssh $Target "echo $b64 | base64 -d | bash"
if ($LASTEXITCODE -ne 0) {
  Fail 'The server update did not finish. Nothing after the failing step ran. The backup above can restore the old version.'
}

# 5. Health check from this PC (through the website, which proxies /api)
Step "Checking $HealthUrl (can take up to 2 minutes)"
$status = 0
for ($try = 1; $try -le 12; $try++) {
  try {
    Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 20 | Out-Null
    $status = 200
  } catch {
    $status = 0
    if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
  }
  if ($status -eq 200 -or $status -eq 401) { break }
  Write-Host "  not ready yet (HTTP $status), retrying in 10s... ($try/12)"
  Start-Sleep -Seconds 10
}
if ($status -ne 200 -and $status -ne 401) {
  Fail "$HealthUrl answered HTTP $status. Check: ssh $Target, then pm2 logs $Pm2Name"
}
Write-Host "API is answering (HTTP $status)." -ForegroundColor Green

# 6. Done
Write-Host "`nDEPLOYED: $commit" -ForegroundColor Green
Read-Host 'Press Enter to close'
