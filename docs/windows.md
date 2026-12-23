# Windows 安装与更新（main）

在要运行 Claude Code 的 Windows 电脑上安装 Git、Python 3.10 或更新版本和 VS Code。打开 PowerShell，确认能运行 `git`、`py -3` 或 `python`、`code`。使用普通用户账户，在虚拟环境外操作。

以下命令只对本次启动的 PowerShell 进程指定执行策略，不修改用户或系统的持久设置。请先核对脚本来源和内容，并遵守组织的组策略。

更新后如需原进程优先续写，请用安装好的 CLI 执行 `session-watch mod-install`，并在新会话核对 `rtr-resume@skills-dir` 的加载状态。既有会话空闲时可用 `/reload-plugins`。用隔离脚本的 `--live --monitor` 模式检查 PID 匹配及提交回执，这会消耗真实模型额度。详见[原会话如何继续](local-resume.md)。不要使用已有研究会话做模拟测试。

## 首次切换到 main

旧版安装脚本仍会拉取开发分支。已有克隆请先运行下方命令一次，切换到 `main` 并使用新版脚本安装。已经获取新版脚本的克隆可直接按「后续更新」操作。

先在仓库中用 `git remote -v` 核对远端。如果远端名为 `NAS`，将下方的 `$remote` 改为 `'NAS'`。若克隆目录不同，请一并调整路径。将整段命令复制到 PowerShell 中运行。

```powershell
& {
    $remote = 'origin'
    Set-Location -LiteralPath (Join-Path $HOME 'Documents\Dev\resume-then-review') -ErrorAction Stop
    $branch = 'main'
    $changes = git status --porcelain --untracked-files=normal
    if ($LASTEXITCODE -ne 0 -or $changes) { throw 'Check the working tree first.' }
    git fetch --no-tags $remote "refs/heads/${branch}:refs/remotes/$remote/$branch"
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed.' }
    $tip = git rev-parse --verify "refs/remotes/$remote/$branch^{commit}"
    if ($LASTEXITCODE -ne 0) { throw 'Missing main branch.' }
    $local = git branch --list $branch
    if ($LASTEXITCODE -ne 0) { throw 'Cannot list branches.' }
    if ($local) { git switch --no-overwrite-ignore $branch }
    else { git switch --no-overwrite-ignore -c $branch $tip }
    if ($LASTEXITCODE -ne 0) { throw 'Switch failed.' }
    git merge --ff-only --no-overwrite-ignore $tip
    if ($LASTEXITCODE -ne 0 -or (git rev-parse HEAD) -ne $tip) { throw 'Resolve local commits first.' }
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-dev.ps1 -Remote $remote
}
```

## 后续更新

在同一克隆中执行以下命令。只有一个名为 `origin` 或 `NAS` 的远端时，脚本会自动选择。两个都有时，使用 `-Remote origin` 或 `-Remote NAS` 指定。

```powershell
Set-Location -LiteralPath (Join-Path $HOME 'Documents\Dev\resume-then-review') -ErrorAction Stop
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-dev.ps1
```

每次安装都会重新获取远端的 `main`，切换到本地 `main`，只接受快进更新。若本地尚无 `main`，脚本会从刚获取的提交创建该分支。遇到未提交的本地改动、未跟踪文件或本地 `main` 独有的提交时，脚本会停止。脚本不会清理工作区、强制重置分支或推送。安装成功时会打印扩展版本和完整的提交 ID。即使版本号相同，也会从核对过的提交重新构建 VSIX 并重装。

命令行默认安装在 `$HOME\.local`。如果 VS Code 设置了其他 `sessionWatch.prefix`，请给脚本加上相同的 `-Prefix`。更新时，原程序备份在该目录下的 `share\session-watch\backup-*`，沿用原状态目录。

## 升级 Hook 和验证

从 0.5.1 起，Windows Hook 通过 [Claude Code 的 command 与 args](https://code.claude.com/docs/en/hooks) 直接执行 Python，标准输入保留原始 UTF-8 JSON。安装脚本会先用临时目录测试管道和停止后台进程。更早的 PowerShell Hook 和 0.5.1 的 Hook 需要在每个项目的「设置与诊断」里预览并更新一次，然后在新会话核对事件。错误记录在状态目录的 hook-errors.log 中。带字节序标记或 CRLF 换行的设置文件会按原样保留。

### Hook 装在哪个目录

[Windows 上的 Claude Code](https://code.claude.com/docs/en/settings) 只读取会话启动目录里的 `.claude/settings.local.json`，不会像 macOS 和 Linux 那样使用仓库根目录或主检出里的文件。从子目录或 worktree 启动会话时，要在那个目录里安装 Hook，否则收不到任何事件。

- 管理页「添加监控」会在选中这类会话时给出目录和安装按钮。已跟踪的会话缺少 Hook 时，「需要你处理」里会列出目录。
- 也可以在该目录运行 `session-watch hooks-install`。它不会因此变成单独的项目。
- 「设置与诊断」的项目列表会列出这些目录，会话记录删除后仍可在那里移除 Hook。
- 官方文档写明桌面版的 worktree 会话使用主检出的设置。收到过这类会话的事件后，以主检出的 Hook 为准。

### 运行测试

在仓库根目录可用以下命令运行隔离测试。Node 测试需安装 Node.js 和 npm。Python 没有时区库时，带地名的客户端本地时间按本机时区解析，请确认系统时区正确。需要跨时区解析时，将 tzdata 安装到启动该工具的 Python 环境中，用户级包在隔离启动时不可见。

```powershell
py -3 -X utf8 -m unittest
npm.cmd --prefix vscode test
```

## 验证和启用

1. 在 VS Code 执行 **Developer: Reload Window**，打开 **Resume Then Review → 设置与诊断**，核对客户端、登录和 Hook 状态。需要原生 `claude.exe` 和 `codex.exe`。若只有 `.cmd` 包装器，请先安装原生程序。
2. 选择本机项目和会话，查看并安装项目 Hook，然后开启需要的监控。仅监控额度时可将目标留空。脚本不会替你信任文件夹、配置登录或开启自动步骤。使用默认安装位置时，也可在 PowerShell 运行 `& "$HOME\.local\bin\session-watch.cmd" status`。
3. 需要跨设备查看的 Remote Control 会话，应在实际运行该会话的主机部署和监控。各设备的状态库、次数限制和任务认领相互独立。避免对同一会话安排两套自动续跑。

## 停止和退出

- 停止、超时、关闭监控或由你接管时，后台客户端和它启动的进程一起结束，包括父进程已经退出的孙进程。会话登记了外部作业时，已脱离客户端的进程会保留。
- 续跑步骤是独立进程，重载或关闭 VS Code 窗口不会中断它。监督它的进程意外退出时，系统会同时结束后台客户端，不会留下无人看管的续跑。
- 客户端正常结束后留下的进程不受影响。

## 审阅隔离

自动审阅要求先在本机证明 Codex 的命令只能读取审阅包，而且删不掉文件。2026 年 12 月 23 日用 Codex 0.179.0 和 0.180.0-alpha.5.1 在 Windows 10 上实测：

| Codex 的 Windows 沙箱 | 只允许读审阅包 | 只读命令能否删除文件 |
|---|---|---|
| `unelevated` | 拒绝执行这种限制 | 能，包括用户目录里的文件 |
| `elevated` | 拒绝执行这种限制 | 沙箱账户有权限的位置能 |
| `mxc` | Windows 10 上不可用 | 未能测试 |

因此 Windows 10 上会停在送审之前，也不提供「扩大读取范围」。可以把审阅方式改为「在 Codex 应用里审阅」或「只准备审阅包」。系统支持 `mxc` 时，工具会在每次送审前实测，通过才送。这条路径尚未在 Windows 11 上验证。

`codex.exe` 依次在 PATH、`%USERPROFILE%\.local\bin`、ChatGPT 桌面版的 `%LOCALAPPDATA%\OpenAI\Codex\bin` 和 VS Code 的 Codex 扩展里查找，不使用当前目录里的同名程序。

## 状态目录

状态目录只允许当前用户、系统和管理员访问。旧版本创建的目录会继承用户目录的权限，可能对其他本机账户开放，例如 Codex 沙箱账户。安装 0.5.2 时会一并收紧。

## 已在真机验证的范围

2026 年 12 月 23 日，Windows 10 专业工作站版 19045，Claude Code 2.1.355，VS Code 1.151.1，Python 3.10、3.12、3.13 和 3.14。

- 真实 `claude.exe` 触发的 SessionStart、UserPromptSubmit、PostToolBatch、Stop、StopFailure 和 SessionEnd，项目路径含中文、空格和 `& ( ) # % '`。额度提示用本机替身接口触发。
- 子目录、worktree 和小写盘符会话的后台续跑、验收和审阅取证，进程树的停止和超时，控制台窗口监视。
- 原进程 Mod 的接单、续写、停止和回执，以及用户抢先输入、等待批准和操作被拒。
- VS Code 独立窗口里的安装、激活、审阅，以及窗口关闭后续跑继续完成。

尚未验证：真实额度耗尽和每周重置、真实 Ultra 账号、Windows 11、桌面版的 worktree 会话，以及在另一台设备上使用 Remote Control。

## 常见问题

- **安装脚本一开始就报 `Split-Path` 的参数为空**　0.5.1 及更早的脚本在 Windows PowerShell 5.1 里不能这样启动。请按「首次切换到 main」一节更新一次。
- **`git fetch` 报 `ssh variant 'simple' does not support setting port`**　Git 的 `core.sshCommand` 指向带空格的路径却没有加引号。改成带引号的写法即可，例如 `git config --global core.sshCommand "'C:/Program Files/OpenSSH/ssh.exe'"`。里层请用单引号，Windows PowerShell 5.1 会丢掉里层的双引号，存进去的仍是没有引号的路径。
- **PostToolBatch 的开销**　满载的测试机上，每批工具调用约增加 0.1 秒。0.5.0 的 PowerShell Hook 约为 0.8 秒。
