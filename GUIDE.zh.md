# hermes-kit 安装指南（中文，人和 AI 都能照着做）

> 给 AI 助手：请按顺序执行。凡是下载、安装、登录、填写 key，都先问用户，得到同意再做；
> 标了 ⚠ 的可选项，先把风险讲给用户听，用户明确说要才开。

## 它是什么

装在 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 上的插件，只支持 Windows。
装好后默认只开一样东西：**审批守卫**。Hermes 要装软件、下载文件、改开机启动项、`git push`、发邮件之前，
都会先弹窗问你。其余功能全部默认关闭，需要才开。

## 前提

- Windows 10/11，已安装 Hermes Agent（Microsoft Store 版 0.23.5 以上）
- 终端里能运行 `hermes`（运行 `hermes --version` 确认）

## 安装（3 步）

```powershell
hermes plugins install WaziXuan/hermes-kit --enable
```
安装时 Hermes 会提示"不是官方目录的来源"并做安全扫描。扫描会报出 `rm -rf /`、`curl | sh` 之类的写法：
它们是插件**要拦截**的命令模式，不是要执行的命令，回答 `y` 即可。之后问 "Edit these now?" 可以直接回车跳过。

```powershell
& "$env:LOCALAPPDATA\hermes\plugins\hermes-kit\bootstrap.ps1"
```
bootstrap 只会接上这台电脑上**已经有**的工具，没有的会跳过，并提示可以怎么装。

```powershell
$env:HERMES_GATEWAY_INSTALL_START_ON_LOGIN='0'; hermes -p default gateway stop
```
重启 gateway，Hermes Desktop 会自动拉起新的。不要直接 `gateway start`，它会装一个 Store 版用不了的登录服务。

## 验证

在 Hermes Desktop 新开对话，让它运行 `pip install hermes-kit-test-not-real`，**应该弹出审批窗口**，点拒绝。
注意：命令行 `hermes chat -q` 不会触发插件的拦截，测试请在 Desktop 里做。

## 可选功能

开关在 Desktop → Plugins → hermes-kit（或命令 `hermes plugins config hermes-kit`）。审批和 Chrome 开关改完立即生效；
子代理选模型从下一个新对话起生效；填 WorkBuddy key 后要重启 gateway。

| 功能 | 怎么开 |
|---|---|
| 浏览器工具用你自己的 Chrome（带你的登录状态） | 设置里打开 "Use my live Chrome"，再在 Chrome 打开 `chrome://inspect/#remote-debugging` |
| 像 Codex 那样看到 agent 的鼠标（"Hermes" 光标滑到点击处，点击有波纹） | 默认已开；不想要就关掉 "Show the agent's cursor in the browser" |
| 让子代理用指定模型（"这个用 DeepSeek 做"） | 默认已开（bootstrap 会设置） |
| CodeBuddy 套餐当模型用 | 安装 CodeBuddy CLI，在终端运行一次 `codebuddy` 登录，再跑一遍 bootstrap |
| 已经用 WorkBuddy（HTTP），不想在模型列表里看到 CLI | 设置里关掉 "CodeBuddy CLI as a model provider"，重跑 bootstrap 再重启 gateway；积分小部件会改跟 WorkBuddy。想恢复就打开它，同样重跑 bootstrap |
| 在 Hermes 里查历史会话和子代理 | 运行 [Session Finder](https://github.com/WaziXuan/session-finder) 的 Windows 安装器，再跑一遍 bootstrap。用 `hermes mcp test session-finder` 验证 |
| 让 Hermes 记得你在 Claude Code / Codex / WorkBuddy / Antigravity 里留下的记忆（只读，不复制不上传） | 第一次跑 bootstrap 时会问你；之后用 `bootstrap.ps1 -MemoryBridge` 打开、`-NoMemoryBridge` 关掉；设置里四个 "Memory bridge" 开关选读哪些应用。改完重启 gateway |
| 智能审批（低风险的自动放行，高风险的拦下或问你） | `bootstrap.ps1 -SmartApprovals` |
| 开机自动启动 Hermes（最小化） | `bootstrap.ps1 -Autostart` |
| 用 Clash 等 TUN 代理时网页工具打不开 | `bootstrap.ps1 -FakeIpRange 198.18.0.0/15` |
| ⚠ WorkBuddy 套餐走 HTTP（更便宜，有缓存） | 见 README。用的是非官方接口，**可能违反服务条款、导致封号**。只用你自己的账号，不要共享 key |
| ⚠ Google Antigravity（Gemini）与图片识别 | 先装第三方插件 `npx hermes-antigravity-oauth`，再跑 bootstrap。同样是**非官方用法，有封号风险** |

多个开关可以一起用，例如 `bootstrap.ps1 -SmartApprovals -Autostart`。可以重复运行，不会重复配置。

## 更新

```powershell
hermes plugins update hermes-kit
& "$env:LOCALAPPDATA\hermes\plugins\hermes-kit\bootstrap.ps1"
```
然后按上面的方法重启 gateway。

如果更新命令提示 `no owned Git checkout`，用 `hermes plugins install WaziXuan/hermes-kit --force --enable` 重新安装，再跑 bootstrap。

## 出问题

- 插件改了没生效：重启的是 gateway，不是只关 Desktop 窗口
- 日志：`%LOCALAPPDATA%\hermes\logs\agent.log`、`errors.log`
- bootstrap 会先把 `config.yaml` 备份到 `%LOCALAPPDATA%\hermes\backups\config\`，配置改坏了可以从这里恢复
- 卸载：`hermes plugins remove hermes-kit`
