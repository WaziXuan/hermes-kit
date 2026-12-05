# hermes-kit bootstrap: run once per PC (and again after updates) AFTER
#   hermes plugins install WaziXuan/hermes-kit --enable
# Idempotent; backs up config.yaml first; never writes secrets. Without switches it only wires what this PC
# already has:
#   always            model-provider links (codebuddy, workbuddy, agy-vision; inert until you sign in / add a key),
#                     delegation.backend pick-model (subagents on a model you name)
#   CodeBuddy CLI     per-model effort levels, Desktop effort-menu filter, credits chip
#   session-finder    the session-finder skill's stdio MCP server
#   antigravity-oauth agy copy for the Store build, env fixes, Desktop chips (see README: unofficial)
#   hermex-push       Windows fcntl fix
#   a vision provider auxiliary.vision (WorkBuddy key -> Hy4 Flash, else Antigravity -> agy-vision)
# Opt-in switches:
#   -SmartApprovals [-PolicyFile <md>]  approvals.mode smart + policy + deny globs + a cheap guardian model
#   -FakeIpRange <cidr,...>             proxy fake-IP ranges Hermes' URL guard should allow (Clash TUN: 198.18.0.0/15)
#   -WorkBuddyPool <url>                your WorkBuddy account pool (pool/wb_pool.py)
#   -AgySync                            hidden task keeping agy current (Antigravity only)
#   -WebappUrl <https url>              gateway webapp (Hermex native mode) behind your tunnel
#   -Autostart                          gateway + app minimized at logon (Startup folder)
#   -KeepCdpUrl                         keep a fixed browser.cdp_url
#   -MemoryBridge / -NoMemoryBridge     memory.provider memory-bridge on / off (recall Claude Code, Codex,
#                                       WorkBuddy, Antigravity memories; read-only). Without either, the first
#                                       interactive run asks once
[CmdletBinding()]
param(
    [switch]$SmartApprovals,
    [string]$PolicyFile,
    [string[]]$FakeIpRange,
    [string]$WorkBuddyPool,
    [switch]$AgySync,
    [string]$WebappUrl,
    [switch]$Autostart,
    [switch]$KeepCdpUrl,
    [switch]$MemoryBridge,
    [switch]$NoMemoryBridge
)
$ErrorActionPreference = 'Stop'

function Invoke-Hermes { $out = & hermes @args 2>&1; if ($LASTEXITCODE) { throw "hermes $($args -join ' ') failed:`n$out" }; $out }
# Set each key of $map under $prefix as its own leaf: `config set <section> <mapping>` is refused for an existing
# section, and leaf writes leave the section's other keys alone. Lists/mappings go as JSON, booleans as true/false.
function Set-HermesKeys([string]$prefix, $map) {
    foreach ($k in $map.Keys) {
        $v = $map[$k]
        $text = if ($v -is [bool]) { "$v".ToLower() }
                elseif ($v -is [Collections.IDictionary] -or ($v -is [Collections.IEnumerable] -and $v -isnot [string])) { ConvertTo-Json @($v) -Compress -Depth 5 }
                else { "$v" }
        Invoke-Hermes config set "$prefix.$k" $text | Out-Null
    }
}
function Set-KitSetting([string]$key, $value) { Set-HermesKeys 'plugins.entries.hermes-kit.settings' ([ordered]@{ $key = $value }) }
# a config value as text, '' when unset (`config get` exits 1 for a missing key)
function Get-HermesValue([string]$key) { $v = & hermes config get $key 2>$null; if ($LASTEXITCODE) { return '' }; "$($v | Where-Object { $_ -notmatch 'out of sync' } | Select-Object -Last 1)".Trim() }

$cfg = (Invoke-Hermes config path | Select-Object -Last 1).ToString().Trim()
$hhome = Split-Path $cfg
$plugin = Join-Path $hhome 'plugins\hermes-kit'
if (-not (Test-Path (Join-Path $plugin 'plugin.yaml'))) {
    throw "hermes-kit is not installed in $hhome. Run: hermes plugins install WaziXuan/hermes-kit --enable"
}

# 1. backup
$bk = Join-Path $hhome 'backups\config'
New-Item -ItemType Directory -Force $bk | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
Copy-Item $cfg (Join-Path $bk "config.yaml.hermes-kit-$stamp")
Write-Host "backup: $bk\config.yaml.hermes-kit-$stamp"

# 2. model providers: Hermes only loads them from plugins\model-providers\<name>, so link those folders to the
#    copies in this plugin (updates arrive with `hermes plugins update hermes-kit`)
$mp = Join-Path $hhome 'plugins\model-providers'
New-Item -ItemType Directory -Force $mp | Out-Null
function Set-ProviderLink([string]$name, [string]$target) {
    $link = Join-Path $mp $name
    $item = Get-Item $link -ErrorAction SilentlyContinue
    if ($item -and $item.LinkType -ne 'Junction') {
        Write-Warning "$link exists and is not a junction; leaving it alone"
    } elseif (-not $item -or $item.Target -ne $target) {
        if ($item) { $item.Delete() }
        New-Item -ItemType Junction -Path $link -Target $target | Out-Null
        Write-Host "$name provider -> $target"
    }
}
$cbDir = Join-Path $plugin 'providers\codebuddy'
Set-ProviderLink 'codebuddy' $cbDir
Set-ProviderLink 'agy-vision' (Join-Path $plugin 'providers\agy_vision')
Set-ProviderLink 'workbuddy' (Join-Path $plugin 'providers\workbuddy')
# one WorkBuddy account at a time: the gateway's prompt cache is per account (a cached prompt costs ~1/30)
Set-HermesKeys credential_pool_strategies ([ordered]@{ workbuddy = 'fill_first' })
if ($WorkBuddyPool) {
    Set-KitSetting workbuddy_pool_url $WorkBuddyPool.TrimEnd('/')
    Write-Host "workbuddy pool -> $WorkBuddyPool (key: Desktop -> Plugins -> hermes-kit -> WorkBuddy key)"
}
$authList = Invoke-Hermes auth list | Out-String
$envFile = Join-Path $hhome '.env'
$hasWb = ($authList -match '(?m)^workbuddy \(\d+ credential') -or
         ((Test-Path $envFile) -and ([IO.File]::ReadAllText($envFile) -match '(?m)^WORKBUDDY_API_KEY=\S'))
$hasCb = [bool](Get-Command codebuddy -ErrorAction SilentlyContinue)
$hasAg = Test-Path (Join-Path $hhome 'plugins\antigravity-oauth\plugin.yaml')

# 3. CodeBuddy CLI: real per-model effort levels (config + Desktop effort menu) and the credits chip
if ($hasCb) {
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    $json = if ($py) { & $py (Join-Path $cbDir 'sync_efforts.py') 2>&1 | Out-String } else { '' }
    $sync = try { $json | ConvertFrom-Json -AsHashtable } catch { $null }
    if ($sync -and $sync.models.Count) {
        Invoke-Hermes config set providers.codebuddy.models ($sync.models | ConvertTo-Json -Depth 5 -Compress) | Out-Null
        $tpl = Get-Content -Raw -Encoding utf8 (Join-Path $plugin 'desktop-plugins\codebuddy-effort-filter\plugin.template.js')
        $js = $tpl.Replace('/*__TABLE__*/{}', ($sync.desktop | ConvertTo-Json -Depth 5 -Compress))
        $dp = Join-Path $hhome 'desktop-plugins\codebuddy-effort-filter'
        New-Item -ItemType Directory -Force $dp | Out-Null
        [IO.File]::WriteAllText((Join-Path $dp 'plugin.js'), $js, [Text.UTF8Encoding]::new($false))
        $cu = Join-Path $hhome 'desktop-plugins\codebuddy-usage'
        New-Item -ItemType Directory -Force $cu | Out-Null
        Copy-Item (Join-Path $plugin 'desktop-plugins\codebuddy-usage\plugin.js') (Join-Path $cu 'plugin.js') -Force
        Write-Host "codebuddy: effort levels for $($sync.models.Count) models + credits chip"
    } else {
        Write-Warning "could not read CodeBuddy's models (signed in? run codebuddy once); effort lists not synced:`n$json"
    }
} else {
    Write-Host "CodeBuddy CLI not found (optional) -> install it, sign in once with: codebuddy, then rerun"
}

# 3a. setting codebuddy_cli off: also hide the providers.codebuddy block (effort lists synced above), or the
#     picker keeps a "codebuddy" row; on: show it again
$cliOff = [IO.File]::ReadAllText($cfg) -match '(?m)^\s+codebuddy_cli:\s*false\s*$'
if ($cliOff -or [IO.File]::ReadAllText($cfg) -match '(?m)^  codebuddy:\s*$') {
    Invoke-Hermes config set providers.codebuddy.enabled $(if ($cliOff) { 'false' } else { 'true' }) | Out-Null
    if ($cliOff) { Write-Host "codebuddy: CLI provider off (setting codebuddy_cli), hidden from the model picker" }
}

# 3b. credit-rate badges in Desktop's model picker, from the WorkBuddy catalog the provider cached from your pool
#     (the provider rewrites them on each catalog refresh)
$wbCatalog = Join-Path $hhome 'cache\workbuddy-models.json'
$pyExe = (Get-Command python -ErrorAction SilentlyContinue).Source
if ((Test-Path $wbCatalog) -and $pyExe) {
    $env:HERMES_HOME = $hhome
    $code = "import sys; sys.path.insert(0, sys.argv[1]); import wb_util; print(wb_util.write_rates_plugin(wb_util.load_models()))"
    $out = & $pyExe -c $code (Join-Path $plugin 'providers\workbuddy') 2>&1 | Out-String
    Write-Host "model picker credit rates: $(if ($out -match 'True') { 'written' } else { 'unchanged' })"
}

# 3c. memory-bridge: a memory provider that recalls what Claude Code / Codex / WorkBuddy / Antigravity remember on
#     this PC (read-only, local). Hermes finds memory providers in plugins\<name>, so link it there; it does
#     nothing until memory.provider names it. Only one external memory provider can be active at a time.
$mbLink = Join-Path $hhome 'plugins\memory-bridge'
$mbTarget = Join-Path $plugin 'memory\memory_bridge'
$mbItem = Get-Item $mbLink -ErrorAction SilentlyContinue
if ($mbItem -and $mbItem.LinkType -ne 'Junction') { Write-Warning "$mbLink exists and is not a junction; leaving it alone" }
elseif (-not $mbItem -or $mbItem.Target -ne $mbTarget) {
    if ($mbItem) { $mbItem.Delete() }
    New-Item -ItemType Junction -Path $mbLink -Target $mbTarget | Out-Null
}
$memProvider = (Get-HermesValue 'memory.provider')
if ($memProvider -in @('None', 'null', 'builtin')) { $memProvider = '' }
$mbAsked = (Get-HermesValue 'plugins.entries.hermes-kit.settings.memory_bridge_asked')
$turnOn = $null
if ($MemoryBridge) { $turnOn = $true }
elseif ($NoMemoryBridge) { $turnOn = $false }
elseif (-not $memProvider -and $mbAsked -ne 'True' -and $mbAsked -ne 'true' -and [Environment]::UserInteractive -and
        -not ([Environment]::GetCommandLineArgs() -match '^-NonI')) {
    Write-Host ""
    Write-Host "memory-bridge: Hermes can recall what your other agents on this PC remember (read-only, local):"
    if ($pyExe) {
        $sv = & $pyExe (Join-Path $mbTarget 'index.py') survey 2>$null | Out-String
        try { $sv = $sv | ConvertFrom-Json } catch { $sv = $null }
        if ($sv) { foreach ($n in 'claude', 'codex', 'workbuddy', 'antigravity') {
            $r = $sv.$n; Write-Host ("  {0,-12} {1,4} files  {2,8:N0} KB" -f $n, $r.files, ($r.bytes / 1KB)) } }
    }
    $ans = Read-Host "Turn it on? (each app can be switched off later in the plugin settings) [y/N]"
    $turnOn = $ans -match '^(y|yes)$'
    Set-KitSetting 'memory_bridge_asked' $true
}
if ($turnOn -eq $true) {
    if ($memProvider -and $memProvider -ne 'memory-bridge') {
        Write-Warning "memory.provider is '$memProvider'; only one memory provider can be active. Switch with: hermes config set memory.provider memory-bridge"
    } elseif ($memProvider -ne 'memory-bridge') {
        Invoke-Hermes config set memory.provider memory-bridge | Out-Null
    }
    Set-KitSetting 'memory_bridge_asked' $true
} elseif ($turnOn -eq $false -and $memProvider -eq 'memory-bridge') {
    Invoke-Hermes config set memory.provider '' | Out-Null
    Set-KitSetting 'memory_bridge_asked' $true
}
$memNow = (Get-HermesValue 'memory.provider')
Write-Host "memory-bridge: $(if ($memNow -eq 'memory-bridge') { 'on (memory.provider)' } else { 'off' })"

# 4. subagents on a model the user names; without a name it routes like Hermes' default backend
Set-HermesKeys delegation ([ordered]@{ backend = 'pick-model' })

# 5. session-finder MCP (only when the session-finder skill with its venv is installed)
$sfHomes = '.workbuddy', '.claude', '.codex', '.codebuddy', '.qoder-cn', '.hermes' |
    ForEach-Object { Join-Path $HOME "$_\skills\session-finder" }
$sf = (@($env:SF_DIR) + @($sfHomes)) |
    Where-Object { $_ -and (Test-Path -LiteralPath (Join-Path $_ '.venv\Scripts\python.exe') -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $_ 'scripts\find_session.py') -PathType Leaf) } |
    Select-Object -First 1
if ($sf) {
    Invoke-Hermes config set mcp_servers.session-finder.command (Join-Path $sf '.venv\Scripts\python.exe') | Out-Null
    $sfServer = (Join-Path $plugin 'servers\session_finder_stdio.py').Replace("'", "''")
    Invoke-Hermes config set mcp_servers.session-finder.args "['$sfServer']" | Out-Null
    Invoke-Hermes config set mcp_servers.session-finder.env.SF_DIR $sf | Out-Null
    Invoke-Hermes config set mcp_servers.session-finder.timeout 200 | Out-Null
    Write-Host "session-finder MCP -> skill $sf"
}

# 6. browser: the plugin follows Chrome's DevToolsActivePort when live_chrome is on; a fixed cdp_url only goes stale
if (-not $KeepCdpUrl -and ([IO.File]::ReadAllText($cfg) -match '(?m)^\s+cdp_url:')) {
    Invoke-Hermes config unset browser.cdp_url | Out-Null
    Write-Host "removed browser.cdp_url"
}

# 7. approvals (opt-in): smart mode, a policy, deny globs and a cheap guardian model
if ($SmartApprovals) {
    $pf = if ($PolicyFile) { $PolicyFile } else { Join-Path $plugin 'settings\smart_policy.md' }
    $policy = [IO.File]::ReadAllText($pf) -replace "`r`n", "`n"
    $deny = @(Get-Content -Encoding utf8 (Join-Path $plugin 'settings\approvals-deny.txt') |
        ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
    Set-HermesKeys approvals ([ordered]@{ mode = 'smart'; smart_policy = $policy; deny = $deny })
    Write-Host "approvals: smart, policy $pf, $($deny.Count) deny globs"
    $agAux = [ordered]@{ provider = 'antigravity-oauth'; model = 'gemini-4-hydrogen-low' }
    $aux = $null
    if ($hasWb -or $hasCb) {
        $aux = [ordered]@{ provider = $(if ($hasWb) { 'workbuddy' } else { 'codebuddy' }); model = 'deepseek-v4.1-flash'; reasoning_effort = 'low'; timeout = 30 }
        if ($hasAg) { $aux.fallback_chain = @($agAux) }
    } elseif ($hasAg) { $aux = $agAux; $aux.timeout = 30 }
    if ($aux) {
        Set-HermesKeys auxiliary.approval $aux
        if (-not $aux.Contains('fallback_chain')) { & hermes config unset auxiliary.approval.fallback_chain 2>&1 | Out-Null }
        if (-not $aux.Contains('reasoning_effort')) { & hermes config unset auxiliary.approval.reasoning_effort 2>&1 | Out-Null }
        Write-Host "approval model: $($aux.provider) / $($aux.model)"
    } else {
        Write-Host "approval model left as it was (none of WorkBuddy, CodeBuddy, Antigravity set up)"
    }
}

# 8. proxy fake-IP ranges (opt-in): with a TUN proxy in fake-IP mode every public name resolves into e.g.
#    198.18.0.0/15, which Hermes' SSRF guard blocks; LAN, loopback and metadata stay blocked
if ($FakeIpRange) {
    Set-HermesKeys security ([ordered]@{ fake_ip_ranges = @($FakeIpRange) })
    Write-Host "security.fake_ip_ranges = $($FakeIpRange -join ', ')"
}

# 9. vision_analyze: Hy4 Flash Free on WorkBuddy without thinking (~3 s, 0 credits per image; a promotional
#    model, so paid Hy4 Flash, ~0.04 credits, follows), then Gemini through agy-vision; or agy-vision alone.
#    Left alone when neither is set up.
$agVision = [ordered]@{ provider = 'agy-vision'; model = 'gemini-4-hydrogen-low' }
if ($hasWb) {
    # low still thinks 1-2k tokens on Hermes' describe-everything prompt, so no thinking at all
    $v = [ordered]@{ provider = 'workbuddy'; model = 'hy4flash-free'; reasoning_effort = 'none' }
    $chain = @([ordered]@{ provider = 'workbuddy'; model = 'hy4flash'; reasoning_effort = 'none' })
    if ($hasAg) { $chain += $agVision }
    $v.fallback_chain = $chain
    Set-HermesKeys auxiliary.vision $v
    Write-Host "vision model: workbuddy / hy4flash-free (fallback hy4flash$(if ($hasAg) { ', agy-vision' }))"
} elseif ($hasAg) {
    Set-HermesKeys auxiliary.vision $agVision
    Write-Host "vision model: agy-vision / gemini-4-hydrogen-low"
}

# 10. hermex-push (installed by the Hermex iPhone app) imports Unix-only fcntl -> its pairing API 404s on Windows.
$keys = Join-Path $hhome 'plugins\hermex-push\hermex_push\keys.py'
if (Test-Path $keys) {
    $t = [IO.File]::ReadAllText($keys)
    if ($t -match '(?m)^import fcntl\r?$') {
        $shim = @'
try:
    import fcntl
except ImportError:  # Windows: no fcntl; best-effort lock via msvcrt (hermes-kit bootstrap)
    import msvcrt

    class _FcntlShim:
        LOCK_EX, LOCK_UN = 1, 2

        @staticmethod
        def flock(f, op):
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if op == 1 else msvcrt.LK_UNLCK, 1)
            except OSError:
                pass

    fcntl = _FcntlShim()
'@ -replace "`r`n", "`n"
        $t = [regex]::Replace($t, '(?m)^import fcntl\r?$', { param($m) $shim.TrimEnd() }, 1)
        [IO.File]::WriteAllText($keys, $t, [Text.UTF8Encoding]::new($false))
        Write-Host "hermex-push: patched fcntl for Windows (restart the gateway)"
    }
}

# 11. gateway webapp (opt-in) on 127.0.0.1:9120, no idle exit
if ($WebappUrl) {
    Set-HermesKeys webapp ([ordered]@{ enabled = $true; host = '127.0.0.1'; port = 9120; public_url = $WebappUrl })
    Invoke-Hermes config set gateway.unmanaged_idle_exit_seconds 0 | Out-Null
    Write-Host "webapp: 127.0.0.1:9120 as $WebappUrl"
    if ([IO.File]::ReadAllText($cfg) -notmatch '(?m)^\s+basic_auth:') {
        Write-Host "webapp sign-in not set -> run: hermes dashboard password --username <name>"
    }
}

# 12. autostart (opt-in): gateway + desktop app minimized at logon (Startup folder; the scheduled task Hermes offers
#     is broken for the Store build because the packaged python is denied outside the package)
if ($Autostart) {
    $vbs = Join-Path ([Environment]::GetFolderPath('Startup')) 'Hermes Agent (minimized).vbs'
    $ps1 = Join-Path $plugin 'autostart\start-hermes-minimized.ps1'
    $line = "CreateObject(""WScript.Shell"").Run ""powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """"$ps1"""""", 0, False"
    $body = "' hermes-kit: start the Hermes gateway and the Hermes Agent app minimized at logon (no window).`r`n$line`r`n"
    if (-not (Test-Path $vbs) -or [IO.File]::ReadAllText($vbs) -ne $body) {
        [IO.File]::WriteAllText($vbs, $body, [Text.Encoding]::ASCII)
        Write-Host "autostart: $vbs -> $ps1"
    }
}
if (Get-ScheduledTask -TaskName 'Hermes_Gateway' -ErrorAction SilentlyContinue) {
    Write-Warning "scheduled task Hermes_Gateway exists and breaks the Store build's startup; remove it: hermes -p default gateway uninstall"
}

# 13. Antigravity extras (only when the antigravity-oauth plugin is installed)
if ($hasAg) {
    $ag = Join-Path $hhome 'plugins\antigravity-oauth'
    $patch = Join-Path $plugin 'antigravity\variant-families.patch'
    git -C $ag apply --check $patch 2>$null
    if ($LASTEXITCODE -eq 0) { git -C $ag apply $patch; Write-Host "antigravity-oauth: variant-families patch applied" }
    else {
        git -C $ag apply -R --check $patch 2>$null
        if ($LASTEXITCODE) { Write-Warning "antigravity-oauth: variant-families patch does not apply (plugin changed?); skipped" }
    }
    Invoke-Hermes config set ANTIGRAVITY_WORKSPACE_RULES 0 | Out-Null          # avoids false 429s
    Invoke-Hermes config set ANTIGRAVITY_VARIANT_FAMILIES gemini-4-hydrogen | Out-Null
    # agy's detached background updater pops a console on every chat turn; -AgySync keeps the copy current instead
    Invoke-Hermes config set AGY_CLI_DISABLE_AUTO_UPDATE true | Out-Null
    # The Store (MSIX) Hermes cannot see %LOCALAPPDATA%\agy, so run a copy of agy.exe from ~\.local\bin
    $src = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    $dst = Join-Path $HOME '.local\bin\agy.exe'
    if ((Test-Path $src) -and (-not (Test-Path $dst) -or (Get-FileHash $src).Hash -ne (Get-FileHash $dst).Hash)) {
        New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
        Copy-Item $src $dst -Force
        Write-Host "agy.exe copied to $dst"
    }
    if ($AgySync) {
        $vbs = Join-Path $plugin 'antigravity\sync-agy.vbs'
        $action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument "`"$vbs`""
        $triggers = @(
            (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"),
            (New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddHours(3) -RepetitionInterval (New-TimeSpan -Hours 6))
        )
        $tset = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
        try {
            Register-ScheduledTask -TaskName 'Hermes hermes-kit agy sync' -Action $action -Trigger $triggers -Settings $tset `
                -Description 'hermes-kit: copy a newer agy into Hermes (hidden)' -Force -ErrorAction Stop | Out-Null
            Set-KitSetting agy_sync $true
            Write-Host "agy sync task registered (at sign-in + every 6 h; switch: plugin setting agy_sync)"
        } catch { Write-Warning "agy sync task not registered: $($_.Exception.Message)" }
    }
    if (Test-Path $dst) {
        # ANTIGRAVITY_COMMAND is on Hermes' env-writer denylist (it picks a program to run), so edit .env directly
        $envText = if (Test-Path $envFile) { [IO.File]::ReadAllText($envFile) } else { '' }
        $want = "ANTIGRAVITY_COMMAND=$dst"
        if ($envText -notmatch "(?m)^$([regex]::Escape($want))\r?$") {
            $envText = if ($envText -match '(?m)^ANTIGRAVITY_COMMAND=') {
                [regex]::Replace($envText, '(?m)^ANTIGRAVITY_COMMAND=.*$', { param($m) $want })
            } else { $envText.TrimEnd() + "`n$want`n" }
            [IO.File]::WriteAllText($envFile, $envText, [Text.UTF8Encoding]::new($false))
            Write-Host "ANTIGRAVITY_COMMAND -> $dst"
        }
    }
    foreach ($name in 'antigravity-usage', 'hydrogen-effort-filter') {
        $d = Join-Path $hhome "desktop-plugins\$name"
        New-Item -ItemType Directory -Force $d | Out-Null
        Copy-Item (Join-Path $plugin "antigravity\desktop-plugins\$name\plugin.js") (Join-Path $d 'plugin.js') -Force
    }
    Write-Host "antigravity: env set, Desktop chips antigravity-usage + hydrogen-effort-filter installed"
}

# 14. checks
Write-Host ""
& hermes plugins list 2>&1 | Select-String 'hermes-kit'
if ($sf) {
    $sfTest = & hermes mcp test session-finder 2>&1 | Out-String
    Write-Host ($(if ($sfTest -match 'Connected') { 'session-finder: OK' } else { "session-finder: FAILED`n$sfTest" }))
}
Write-Host "Restart the gateway so the plugin loads: hermes -p default gateway stop (the app starts a fresh one)."
