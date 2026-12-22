# Windows 安装开发分支

在要运行 Claude Code 的 Windows 电脑上安装 Git、Python 3.10 或更新版本和 VS Code。打开 PowerShell，确认能运行 `git`、`py -3` 或 `python`、`code`。使用普通用户账户，在虚拟环境外操作。

更新后如需原进程优先续写，请用安装好的 CLI 执行 `session-watch mod-install`，并在新会话核对 `rtr-resume@skills-dir` 的加载状态。既有会话空闲时可用 `/reload-plugins`。用隔离脚本的 `--live --monitor` 模式检查 PID 匹配及提交回执，这会消耗真实模型额度。详见[原会话如何继续](local-resume.md)。不要使用已有研究会话做模拟测试。

## 已有旧克隆，第一次更新

以下命令适用于还没有安装脚本的克隆。先在仓库里用 `git remote -v` 核对远端。默认用 `origin`，如果该克隆使用 `NAS`，把第二行变量的值改为 `NAS`。将下面整段复制到 PowerShell 中运行。

```powershell
& {
    $remote = 'origin'
    Set-Location -LiteralPath (Join-Path $HOME 'Documents\Dev\resume-then-review') -ErrorAction Stop
    $branch = 'wip/0.5.0'
    $changes = git status --porcelain --untracked-files=normal
    if ($LASTEXITCODE -ne 0 -or $changes) { throw 'Check the working tree first.' }
    git fetch --no-tags $remote "refs/heads/${branch}:refs/remotes/$remote/$branch"
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed.' }
    $tip = git rev-parse --verify "refs/remotes/$remote/$branch^{commit}"
    if ($LASTEXITCODE -ne 0) { throw 'Missing development branch.' }
    $local = git branch --list $branch
    if ($LASTEXITCODE -ne 0) { throw 'Cannot list branches.' }
    if ($local) { git switch --no-overwrite-ignore $branch }
    else { git switch --no-overwrite-ignore -c $branch $tip }
    if ($LASTEXITCODE -ne 0) { throw 'Switch failed.' }
    git merge --ff-only --no-overwrite-ignore $tip
    if ($LASTEXITCODE -ne 0 -or (git rev-parse HEAD) -ne $tip) { throw 'Resolve local commits first.' }
    & .\scripts\install-dev.ps1 -Remote $remote
}
```

## 后续更新

在同一克隆中执行以下命令。只有一个名为 `origin` 或 `NAS` 的远端时，脚本会自动选择。两个都有时，使用 `-Remote origin` 或 `-Remote NAS` 指定。

```powershell
Set-Location -LiteralPath (Join-Path $HOME 'Documents\Dev\resume-then-review') -ErrorAction Stop
.\scripts\install-dev.ps1
```

每次安装都会重新获取远端的 `wip/0.5.0`，只接受快进更新。遇到未提交的本地改动、未跟踪文件或本地分支中独有的提交，先自行处理再更新。脚本不会清理工作区、强制重置分支或推送。安装成功时会打印扩展版本和完整的提交 ID。即使版本号相同，也会从核对过的提交重新构建 VSIX 并重装。

命令行默认安装在 `$HOME\.local`。如果 VS Code 设置了其他 `sessionWatch.prefix`，请给脚本加上相同的 `-Prefix`。更新时，原程序备份在该目录下的 `share\session-watch\backup-*`，沿用原状态目录。

## 验证和启用

1. 在 VS Code 执行 **Developer: Reload Window**，打开 **Resume Then Review → 设置与诊断**，核对客户端、登录和 Hook 状态。需要原生 `claude.exe` 和 `codex.exe`。若只有 `.cmd` 包装器，请先安装原生程序。
2. 选择本机项目、会话和目标，查看并安装项目 Hook，然后开启需要的监控。脚本不会替你信任文件夹、配置登录或开启自动步骤。使用默认安装位置时，也可在 PowerShell 运行 `& "$HOME\.local\bin\session-watch.cmd" status`。
3. 需要跨设备查看的 Remote Control 会话，应在实际运行该会话的主机部署和监控。各设备的状态库、次数限制和任务认领相互独立。避免对同一会话安排两套自动续跑。

Windows 上若无法验证 Codex 只能读取审阅包，默认会暂停自动审阅。可选择只准备审阅包，在本机自行审阅。
