# Resume Then Review

> Resume Claude Code sessions after usage limits reset, then hand off completed work to Codex for read-only review.

Claude Code 会话遇到额度上限时，等额度重置后接着做；目标完成后，交给 Codex 做一次只读审阅。5 小时额度和本周额度都支持，可以同时管理多个项目和会话，每个会话可以有几个不同的目标。

它在你自己的电脑上运行，包括一个命令行程序（Python，只用标准库）和一个 VS Code 扩展。干活的是你已经安装并登录的官方 `claude` 和 `codex`，这个工具不读取、不保存登录凭据。

这是非官方工具，与 Anthropic、OpenAI 没有隶属或背书关系。

## 开始使用

需要 VS Code 1.95、Python 3.10、Claude Code 2.1.301 或更新的版本，以及 Codex 命令行（ChatGPT 桌面版自带）。

1. 生成安装包：在仓库里运行 `python3 build_vsix.py`，得到 `local_assets/resume-then-review-0.5.0.vsix`。
2. 在 VS Code 的扩展页右上角菜单里选「从 VSIX 安装」，选中这个文件。
3. 点活动栏的时钟图标，按提示安装命令行部分。页面会先列出要写入的位置，不会改动 Claude Code 和 Codex 的设置。
4. 点「添加监控」，依次选项目、会话、目标和规则，然后开始跟踪。第一次用某个项目时需要安装 Hook，会先给你看改动。

第一次可以把 [examples/](examples/) 里的三个文件复制到一个空文件夹，用「导入文件」读入 `goal.json` 试一遍。

## 它会做什么

| 发生了什么 | 工具怎么做 |
|---|---|
| 会话遇到 5 小时或本周额度上限 | 记下重置时间。重置 3 分钟后，先向 Claude Code 确认额度真的恢复，再继续 |
| 这时会话已经关闭 | 在后台用官方的 `claude -p --resume` 继续同一个会话 |
| 这时会话还开着 | 先等 Claude Code 自己继续。10 分钟没动静就提醒你，也可以选择在副本里继续，原会话保持不动 |
| 续跑途中又遇到上限 | 6 小时内会重置就原地等，更久就先结束，到时另起一次 |
| 额度快用完（5 小时 90%，本周 95%） | 请 Claude 停在一个干净的位置，写下做到哪里、下一步是什么 |
| 目标完成，10 分钟没有新活动 | 把约定的文件复制一份，交给 Codex 只读审阅 |
| 审阅认为需要修改 | 提醒你，点一下就能把意见带回原会话 |

Claude Code 自带的自动继续只处理 24 小时内的重置，所以本周额度由这个工具接手。

自动步骤只在 VS Code 开着、电脑没有休眠时运行。关掉管理页不影响。开了几个窗口也只有一个负责启动。不想一直开着 VS Code，可以在终端运行 `session-watch watch --live`。

## 目标怎样算完成

一个目标包括要达到什么，和一条或多条验收项。验收项可以对应一个文件，也可以要求文件里有某一行、包含或不包含某段文字。写法见 [examples/goal.json](examples/goal.json)，在管理页里填写也可以。

跟踪开始后，工具通过 Hook 把目标和验收项告诉 Claude，并请它在全部完成时把这样一行放在回复最后：

```text
WATCH_COMPLETE {"goal":"toy","checks":["row_count"]}
```

只有下面这些都成立，才算完成并送审：

- 这一行单独放在回复末尾，验收项一项不少
- 对应的文件存在，内容符合验收项
- 没有后台任务和定时唤醒，登记过的外部作业都已结束
- 之后没有新的活动，文件也没有再变

一个会话有几个目标时，每个目标分别判断、分别审阅。审阅结论有三种：通过、需要修改、需要你决定。通过的目标自动结束跟踪，你也可以自己标为已完成。

## 额度从哪里来

重置时间来自三处：Claude Code 停下时的提示、续跑过程中的官方事件，和官方的 `/usage`。`/usage` 通过 `claude -p` 读取，不调用模型，不消耗额度。

读取只在需要时进行：会话刚停下、重置时间已过，或者工作中接近上限。两次之间至少隔 2 分钟，每天最多 60 次。读到的重置时间会记下来，作为后面定时的依据。读不到时，可以在会话详情里照着官方提示填写。

## 上限

自动步骤用的是你自己的订阅额度，所以都有上限，可以在「设置与诊断」里调整。

| 项目 | 默认 |
|---|---|
| 每个会话连续自动续跑 | 3 次，你发新消息后重新计数 |
| 每天自动续跑，所有会话合计 | 4 次，间隔至少 10 分钟，同一时间只有一个 |
| 每次续跑 | 30 轮，最长 3 小时（不算等额度的时间） |
| 每天自动审阅 | 24 次，同时最多 2 个 |
| 每个目标 | 审阅 3 次，跟踪 7 天。等本周额度时自动顺延 |

账号开启了付费额度（usage credits）时，套餐额度用完后官方程序会接着用付费额度。自动续跑发现这种情况会停下来等下次重置，除非你在设置里允许。

## 权限和隐私

- 后台续跑的权限按会话选择：只读、可以改项目文件、沿用项目自己的权限设置。没有允许的操作会被拒绝并记下来。工具从不使用跳过权限检查的模式。
- 审阅者只拿到文件副本。Codex 以只读方式运行，关闭网络搜索、插件和 Hook，也不能申请更多权限。每次送审前会在本机实测它读不到审阅包以外的文件，测不过就不送。
- 送审前会检查材料里有没有像密钥的内容，有就停下来等你确认。
- 状态目录 `~/.local/state/session-watch` 只有你能读，里面有会话 ID、文件夹、目标、事件时间、完成时的最后回复和审阅包。你发给 Claude 的消息不会记录。
- 工具自己不联网。目标和代码只会随官方程序发给 Anthropic 和 OpenAI。如果你配置了预检网关，目标、验收项说明和最后的回复也会发给它，见 [docs/gateway.md](docs/gateway.md)。
- Hook 出错时会静默退出，不会挡住你的会话。错误记在状态目录的 `hook-errors.log`。

## 合规

用自己的登录在自己电脑上运行未经修改的官方程序，是官方文档写明的用法，`claude -p` 也计入同一份订阅额度。但官方条款没有明确说无人值守的定时续跑算不算普通个人使用，所以这类步骤默认关闭，由你逐个目标开启，并且限制次数。

公司或团队账号请先确认内部规定。给别人提供服务、放在服务器或 CI 里运行，应当改用 API 密钥。依据、官方链接和没有定论的地方，见 [docs/compliance.md](docs/compliance.md)。

## 已知限制

- 会话还开着时，外部程序没有可靠的办法替你在原窗口发消息，所以只能提醒，或者在副本里继续。
- 有用户报告 VS Code 面板在某些版本里不触发 Hook（[#49851](https://github.com/anthropics/claude-code/issues/49851)、[#92652](https://github.com/anthropics/claude-code/issues/92652)）。会话在工作却收不到事件时，管理页会提醒你。
- 官方计划让 `claude -p` 以后默认使用 bare 模式，这种模式不用订阅登录，也不运行 Hook。到那时自动续跑可能需要更新，管理页会显示登录错误。
- 「发到指定的 Codex 会话」只能确认消息已经排队，不能确认 Codex 真的处理了。
- 在 macOS 上开发和测试。Linux 应该可用，Windows 没有实测过。

## 命令行

扩展里的操作在终端里也能做。`session-watch --help` 列出全部命令，常用的有：

```text
session-watch status                      每个会话在等什么
session-watch sessions                    可以跟踪的会话
session-watch hooks-install --dry-run     查看当前项目的 Hook 改动，去掉 --dry-run 才会写入
session-watch enroll ID --goal goal.json --mode managed --permissions edit --all-external-jobs-tracked --monitor
session-watch watch --live                在这个终端里持续运行自动步骤
session-watch job-start ID 训练            登记外部作业，结束时用 job-done
session-watch pause-all                   暂停全部自动步骤
session-watch usage                       读取一次额度
session-watch limits resume_per_day=6     查看或调整上限
session-watch doctor                      检查登录、Hook 和审阅隔离
```

`enroll` 可以重复 `--goal` 给同一个会话登记几个目标。不加 `--live` 的 `watch` 和 `tick` 只显示会做什么，不启动任何程序。只用命令行的话，运行 `python3 install.py` 安装。

## 从 0.4 升级

- 扩展会提示更新命令行部分。旧程序文件备份在 `~/.local/share/session-watch/backup-*`，会话记录自动转换，原来的状态目录继续使用。
- 每个项目的 Hook 需要更新一次，管理页会提示。
- 名称改为 Resume Then Review。命令仍是 `session-watch`，状态目录和扩展 ID 也没有变，以免丢失已有记录。
- 原来右上角的状态库切换取消了，现在一个页面管理所有项目。
- 网关设置会自动带过来，密钥仍在 VS Code 的安全存储里。预检改为按目标开启。
- `--home` 的默认值改为 `~/.local/state/session-watch`。

## 卸载

1. 在「设置与诊断」的项目列表里移除各项目的 Hook。
2. 在 VS Code 里卸载扩展。
3. 删除 `~/.local/share/session-watch`、`~/.local/bin/session-watch`，以及不再需要的 `~/.local/state/session-watch`。

## 开发

```bash
python3 -m unittest
```

```bash
cd vscode && npm test
```

测试用替身程序代替 `claude` 和 `codex`，不登录、不联网、不消耗额度。`python3 vscode/test/run.py` 会在独立的配置目录里打开 VS Code，测试安装包里的扩展。

| 文件 | 内容 |
|---|---|
| `watch.py`、`watch_core.py` | Hook 入口；状态、目标、完成判断和各种上限 |
| `watch_run.py` | 启动官方程序：续跑、审阅、读取额度 |
| `watch_setup.py`、`watch_cli.py` | Hook 安装、自检和清理；命令行和扩展用的接口 |
| `judge_gateway.py` | 可选的预检网关 |
| `vscode/` | 扩展，界面文字集中在 `media/text.js` |
