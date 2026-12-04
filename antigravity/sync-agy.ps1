# Keeps the agy that Hermes runs (~\.local\bin\agy.exe) up to date without flashing windows.
# Inside Hermes agy's own updater is off (AGY_CLI_DISABLE_AUTO_UPDATE): it ran detached and its `agy --version`
# popped a console on every chat turn. This script runs hidden (sync-agy.vbs, scheduled task
# "Hermes hermes-kit agy sync", registered by bootstrap.ps1) and either
#   - copies Google's install (%LOCALAPPDATA%\agy\bin\agy.exe, which the Store Hermes cannot see) when it differs, or
#   - when there is no such install, runs `agy update` on the copy itself.
# On switch (default off): Hermes Desktop -> Plugins -> hermes-kit -> "Keep agy up to date" (plugins.entries.hermes-kit.settings.agy_sync).
$ErrorActionPreference = 'Stop'
$hhome = Join-Path $env:LOCALAPPDATA 'hermes'
$log = Join-Path $hhome 'logs\agy-sync.log'
function Write-Log($msg) {
    New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg" | Out-File $log -Append -Encoding utf8
}
$taskName = 'Hermes hermes-kit agy sync'

try {
    # plugin removed -> remove this task too
    if (-not (Test-Path (Join-Path $hhome 'plugins\hermes-kit\plugin.yaml'))) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Log 'hermes-kit is gone; task removed'
        return
    }

    # setting agy_sync (default off): plugins: / entries: / hermes-kit: / settings: / agy_sync: true
    $cfg = Join-Path $hhome 'config.yaml'
    $on = $false
    if (Test-Path $cfg) {
        $m = [regex]::Match([IO.File]::ReadAllText($cfg), '(?ms)^plugins:.*?^(?<ind>\s+)hermes-kit:\s*\r?\n(?<body>.*?)(?=^\k<ind>\S|^\S|\z)')
        $on = $m.Success -and $m.Groups['body'].Value -match '(?m)^\s+agy_sync:\s*(true|yes|on)\s*$'
    }
    if (-not $on) { Write-Log 'agy_sync is off; skipped'; return }

    $dst = Join-Path $HOME '.local\bin\agy.exe'
    $src = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    $dir = Split-Path $dst

    # leftovers of earlier swaps (agy.exe.<n>.old from agy itself, agy.exe.old-<ts> from us), once nothing holds them
    Get-ChildItem $dir -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'agy.exe.*old*' } |
        ForEach-Object { try { Remove-Item $_.FullName -Force } catch {} }

    $before = if (Test-Path $dst) { (Get-FileHash $dst).Hash } else { $null }
    if (Test-Path $src) {
        if ($before -eq (Get-FileHash $src).Hash) { return }
        New-Item -ItemType Directory -Force $dir | Out-Null
        Copy-Item $src "$dst.new" -Force
        if (Test-Path $dst) {
            try { Remove-Item $dst -Force }
            catch { Rename-Item $dst "agy.exe.old-$(Get-Date -Format yyyyMMddHHmmss)" }   # a running exe can be renamed, not deleted
        }
        Move-Item "$dst.new" $dst -Force
        Write-Log "agy copied from $src"
    } elseif (Test-Path $dst) {
        # attached to this hidden console, so agy's own helpers (agy --version) stay hidden too
        $out = & $dst update 2>&1 | Out-String
        if ((Get-FileHash $dst).Hash -ne $before) { Write-Log "agy updated: $($out.Trim() -replace '\s+', ' ')" }
        elseif ($LASTEXITCODE) { Write-Log "agy update failed ($LASTEXITCODE): $($out.Trim() -replace '\s+', ' ')" }
    } else {
        Write-Log "no agy at $dst or $src; skipped"
    }
} catch {
    Write-Log "failed: $($_.Exception.Message)"
}
