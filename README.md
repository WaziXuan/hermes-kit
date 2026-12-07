# hermes-kit

中文安装指南（人和 AI 都能照着做）：[GUIDE.zh.md](GUIDE.zh.md)

Optional add-ons for [Hermes Agent](https://github.com/NousResearch/hermes-agent) on Windows (tested on the
Microsoft Store build, 0.23.5+). Install it and you get one thing right away, the **approval guard**. Every
other part does nothing until you set it up: a provider stays idle without your sign-in, a setting is off by
default, and `bootstrap.ps1` only wires up tools it finds on your PC or switches you pass.

## Install

```powershell
hermes plugins install WaziXuan/hermes-kit --enable
& "$env:LOCALAPPDATA\hermes\plugins\hermes-kit\bootstrap.ps1"
hermes -p default gateway stop    # the desktop app starts a fresh gateway with the plugin loaded
```

Hermes' install scan flags the deny globs in `settings/approvals-deny.txt` (`rm -rf /`, `curl | sh`): they are
patterns to block, not commands, so answer `y`. Rerun `bootstrap.ps1` after you install something it can use (CodeBuddy CLI, the antigravity-oauth plugin, the
session-finder skill) and after `hermes plugins update hermes-kit`.

Restart the gateway, not just the app: Desktop chats run in the gateway process, which keeps the old plugin code
loaded. From a terminal, `gateway start` offers to install a login service that is broken on the Store build:
set `$env:HERMES_GATEWAY_INSTALL_START_ON_LOGIN = '0'` first or answer n.

## Settings

Desktop → Plugins → hermes-kit (or `hermes plugins config hermes-kit`).

| Setting | Default | What it does |
|---|---|---|
| Ask before package installs / downloads / startup changes / pushing / sending email | on | Hermes' approval dialog before those commands and MCP send tools run |
| Use my live Chrome for browser tools | off | browser tools work in your own Chrome, with your sign-ins (turn on `chrome://inspect/#remote-debugging`) |
| Show the agent's cursor in the browser | on | a "Hermes" cursor glides to each point `browser_exec` clicks, scrolls or hovers, like Codex's browser |
| Let subagents run on a model I name | on | "use DeepSeek for this" → that subagent runs on DeepSeek (needs bootstrap) |
| Show CodeBuddy credits | on | credit chip in the status bar (only with the CodeBuddy provider) |
| WorkBuddy pool URL / WorkBuddy key | empty | see WorkBuddy below; the key is stored in Hermes `.env`, not `config.yaml` |
| Keep agy up to date | off | see Antigravity below |
| Memory bridge: Claude Code / Codex / WorkBuddy / Antigravity | on | which apps' memories memory-bridge reads (only once it is the memory provider) |

## Parts

**Approval guard** (`guard.py`): a `pre_tool_call` hook. Package installs, downloads, persistence (scheduled
tasks, services, Run keys, Startup folder, cron), `git push` and publishing, and any MCP send/reply/forward tool
go to Hermes' approval dialog. The agent cannot approve itself. `bootstrap.ps1 -SmartApprovals` also turns on
Hermes' smart approval mode with `settings/smart_policy.md` (or your own `-PolicyFile`), the deny globs in
`settings/approvals-deny.txt`, and a cheap guardian model (DeepSeek V4.1 Flash on WorkBuddy/CodeBuddy,
or Gemini on Antigravity).

**Subagent model picker** (`delegation_backend.py`, `model_pick.py`): `delegate_task` gets `subagent_model` /
`subagent_effort` parameters, matched against the providers you are signed in to. No name = Hermes' default
routing; `codebuddy:glm-5.3` or "deepseek on nous" pins a provider. Optional config under
`delegation.backends.pick-model`: `aliases` (`{name: "provider:model"}`), `prefer` (provider order),
`fallback_providers`. New parameters appear from the next new chat (`/new`).

**CodeBuddy CLI provider** (`providers/codebuddy`): Hermes runs on your CodeBuddy plan through the
[CodeBuddy CLI](https://www.codebuddy.cn/) (`codebuddy --acp`). Sign in once with `codebuddy` in a terminal,
then rerun bootstrap: it syncs each model's real effort levels into Hermes and adds the credits chip.
Using the WorkBuddy provider instead? Turn off "CodeBuddy CLI as a model provider" in the plugin's settings and rerun bootstrap
to hide this one (turn it on and rerun to bring it back); the credits chip then follows WorkBuddy.
Hermes reuses the ACP session for compatible follow-ups in the same chat. Each chat and subagent keeps its own session, so several can run side by side. A session closes after five idle minutes, and at most six idle CodeBuddy processes stay open.

**WorkBuddy provider** (`providers/workbuddy`) and **account pool** (`pool/`): the same plan over plain HTTP
(native tool calls, prompt caching: a cached prompt costs about 1/30). ⚠ This uses WorkBuddy's internal
gateway with a sign-in token, not a public API. It may break or be against the service's terms, and the
risk to your account is yours. Use only your own accounts and never share a pool or its key with others.
Two ways to use it:
- Pool: run `pool/install.sh <ip:port>` on an always-on Linux machine that has the CodeBuddy CLI signed in
  (systemd --user). It keeps each account's token fresh, rotates accounts on rate limits / used-up credits and
  logs usage. Hermes gets the model list and thinking levels from the pool's `/models` endpoint.
  Put its URL and key (`~/wb-pool/key`) in the settings above, or pass `-WorkBuddyPool <url>`.
- Direct: `hermes auth add workbuddy --type api-key --label <name>` with a sign-in token. Tokens expire after
  ~30 days, and signing WorkBuddy desktop in to another account revokes the previous account's token.

**agy-vision** (`providers/agy_vision`) and **Antigravity extras** (`antigravity/`): only when you have
installed the third-party `antigravity-oauth` plugin (`npx hermes-antigravity-oauth`, then
`hermes auth add antigravity-oauth`). ⚠ Same warning as WorkBuddy: it uses Google Antigravity outside its own
app. Bootstrap then copies `agy.exe` where the Store build can run it, sets the environment fixes and installs
two status-bar chips. `-AgySync` adds a hidden task that keeps that copy current (switch: "Keep agy up to date").

**Image reading**: `vision_analyze` goes to Hy4 Flash Free on WorkBuddy (about 3 s, 0 credits per image),
then paid Hy4 Flash (about 0.04 credits), then Gemini via agy-vision, or to agy-vision alone. Bootstrap sets this only when one of them
is set up.

**Live Chrome** (`chrome_cdp.py`): with the setting on, browser tools attach to the Chrome you are using
(it follows `DevToolsActivePort`; Chrome asks "Allow remote debugging?" on each connect). Because
`browser_cdp` opens a new connection on every call (two with its target check), it is blocked while
this setting is on, and the model is told to call `cdp(...)` inside `browser_exec`, whose harness keeps
one connection open: one prompt per browser session instead of one per step.

**Agent cursor** (`browser_cursor.py`): before each `browser_exec` the plugin keeps a marked block in the
task workspace's `agent_helpers.py` (the harness loads that file into every call), which wraps the
harness's `cdp()`. Every CDP mouse event then first moves an in-page cursor there (closed shadow root,
`pointer-events: none`, so clicks land exactly as before) and marks clicks with a ripple; the cursor is
hidden while the harness takes a screenshot, so the model never sees it. Clicks done in page JavaScript
(`element.click()`) and `browser_cdp` calls don't move it. Turning the setting off removes the block on
the next browser call; the agent's own code in that file is left alone.

**/btw during a running turn** (`btw_snapshot.py`, always on): Hermes trims the /btw snapshot back to
the last finished assistant reply, so a question asked during a long first turn (only tool calls so far)
got an empty conversation and answered "no context". The plugin keeps the snapshot up to the last fully
answered tool round and closes it with a note that the task is still running. Applies after a gateway
restart.

**Session Finder MCP** (`servers/session_finder_stdio.py`). Run the Windows installer from
[Session Finder](https://github.com/WaziXuan/session-finder), then rerun `bootstrap.ps1`.
The installer supports Windows machines with Hermes as their only agent client.
Run `hermes mcp test session-finder` to check the connection.

**Memory bridge** (`memory/memory_bridge`): a Hermes memory provider that recalls what your other agents on
this PC remember: Claude Code (`~/.claude/projects/*/memory`, `CLAUDE.md`), Codex (`~/.codex/memories`,
`AGENTS.md`), WorkBuddy (`~/.workbuddy/memory`) and Antigravity (`~/.gemini/GEMINI.md`, knowledge items).
Read-only and local: files are read in place, never copied, sent or changed. Each turn the few closest entries
are added as dated reference notes, and the `memory_bridge_search` tool searches on demand. Hermes' own
MEMORY.md / USER.md keep working alongside. The first interactive bootstrap run shows what each app has and asks;
later use `-MemoryBridge` / `-NoMemoryBridge`, and the four settings above pick the apps. Hermes allows one
external memory provider, so bootstrap leaves an existing one (Honcho, mem0, ...) alone.

**Smaller fixes**: `-FakeIpRange 198.18.0.0/15` for a TUN proxy in fake-IP mode (Hermes' URL guard otherwise
blocks every public site); the Windows `fcntl` fix for the Hermex iPhone app's `hermex-push` plugin;
`-WebappUrl <https url>` for the gateway webapp behind your own tunnel; `-Autostart` starts the gateway and
app minimized at logon.

## Your own add-on

Keep personal things (your MCP servers, policy, SOUL.md text, hosts) in a private plugin of your own that
declares `requires_plugins: [hermes-kit]`. Its bootstrap can call this one with your switches and then add the
rest. hermes-kit never needs to know about it.

## Update / develop

```powershell
hermes plugins update hermes-kit
python -m unittest discover -s tests
hermes plugins validate .
```
