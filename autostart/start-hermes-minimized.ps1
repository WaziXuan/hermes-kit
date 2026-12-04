# Launch the Hermes gateway and the Hermes Agent desktop app (Store/MSIX) at logon,
# with the app window minimized to the taskbar.
# Started hidden by "Hermes Agent (minimized).vbs" in the user's Startup folder (written by bootstrap.ps1).
$ErrorActionPreference = 'SilentlyContinue'
$log = Join-Path $env:LOCALAPPDATA 'hermes\logs\autostart.log'
Add-Type -Namespace W -Name U -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool ShowWindowAsync(System.IntPtr h, int n);
[DllImport("user32.dll")] public static extern bool IsWindowVisible(System.IntPtr h);
[DllImport("user32.dll")] public static extern bool IsIconic(System.IntPtr h);
'@

Start-Sleep -Seconds 5   # let the shell settle first

# Start the gateway (webapp for Hermex, messaging platforms) through the Store app-execution alias:
# the Hermes_Gateway scheduled task from `hermes gateway install` runs the packaged python outside
# the package and is denied, so it is not used.
"$(Get-Date -Format s) gateway start" | Out-File $log -Encoding utf8
& "$env:LOCALAPPDATA\Microsoft\WindowsApps\hermes.exe" -p default gateway start *>> $log

Start-Process 'explorer.exe' 'shell:AppsFolder\NousResearchInc.HermesAgent_sznbd6dv1j3v4!HermesBundled'

# Electron shows and re-shows its window while loading. Keep minimizing it until it has stayed
# minimized for 10 s in a row, or give up after 2 minutes.
$deadline = (Get-Date).AddSeconds(120)
$quietSince = $null
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 400
    $wins = @(Get-Process -Name 'Hermes Agent' | Where-Object { $_.MainWindowHandle -ne 0 })
    $shown = $false
    foreach ($p in $wins) {
        $h = $p.MainWindowHandle
        if ([W.U]::IsWindowVisible($h) -and -not [W.U]::IsIconic($h)) {
            [void][W.U]::ShowWindowAsync($h, 6)   # SW_MINIMIZE
            $shown = $true
        }
    }
    if ($wins.Count -eq 0 -or $shown) { $quietSince = $null; continue }
    if (-not $quietSince) { $quietSince = Get-Date }
    elseif (((Get-Date) - $quietSince).TotalSeconds -ge 10) { break }
}
"$(Get-Date -Format s) done (window minimized: $([bool]$quietSince))" | Out-File $log -Append -Encoding utf8
