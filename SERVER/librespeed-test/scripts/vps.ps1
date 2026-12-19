# Examples: .\scripts\vps.ps1 deploy | status | check | test | stop | start | logs
# SSH prompts for a password; no credential is stored in this project.
param(
    [ValidateSet('deploy', 'start', 'stop', 'status', 'logs', 'check', 'test')]
    [string]$Action = 'status'
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$vpsAddress = '103.116.52.113'
$remoteProject = '/opt/librespeed-test'
$target = "root@$vpsAddress"
$knownHostsFile = Join-Path ([System.IO.Path]::GetTempPath()) 'codex-librespeed-vps-known-hosts'
$sshOptions = @('-o', 'KexAlgorithms=curve25519-sha256', '-o', 'StrictHostKeyChecking=accept-new', '-o', "UserKnownHostsFile=$knownHostsFile", '-o', 'ConnectTimeout=15')

function Invoke-Remote([string]$Command) {
    & ssh @sshOptions $target $Command
    if ($LASTEXITCODE -ne 0) { throw "SSH failed with exit code $LASTEXITCODE" }
}

if ($Action -eq 'deploy') {
    $archiveName = 'librespeed-test-' + [guid]::NewGuid().ToString('N') + '.tar.gz'
    $archive = Join-Path ([System.IO.Path]::GetTempPath()) $archiveName
    try {
        Push-Location -LiteralPath $projectRoot
        try {
            & tar --exclude=.venv --exclude=__pycache__ --exclude=*.pyc -czf $archive compose.yaml config scripts web vendor server .env.example .gitignore .gitattributes
            if ($LASTEXITCODE -ne 0) { throw 'Could not package project.' }
        }
        finally { Pop-Location }
        & scp @sshOptions $archive "${target}:/tmp/$archiveName"
        if ($LASTEXITCODE -ne 0) { throw 'Could not upload project.' }
        $command = @'
set -eu
stage_dir=$(mktemp -d /tmp/librespeed-deploy.XXXXXX)
cleanup() {
  case "$stage_dir" in /tmp/librespeed-deploy.*) rm -rf -- "$stage_dir" ;; esac
}
trap cleanup EXIT
tar -xzf /tmp/ARCHIVE_NAME -C "$stage_dir"
rm /tmp/ARCHIVE_NAME
bash "$stage_dir/scripts/deploy-vps.sh"
'@
        Invoke-Remote ($command.Replace('ARCHIVE_NAME', $archiveName).Replace("`r", ''))
    }
    finally {
        if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive }
    }
    Write-Host "Demo: http://$vpsAddress"
    return
}

$commands = @{
    start = 'docker compose up -d --quiet-pull --wait --wait-timeout 180'
    stop = 'docker compose down'
    status = 'docker compose ps'
    logs = 'docker compose logs --tail=80'
    check = 'python3 scripts/check.py'
    test = 'docker compose exec -T api python -m unittest discover -s tests -v'
}
Invoke-Remote "cd $remoteProject && $($commands[$Action])"
