# Session Watch 0.4 · Claude 额度恢复与整会话终审

这是一个**本地 Python 工具**，不替换 Claude Code、不注入 VS Code 内部通信、不碰订阅凭据。Python 3.10+，无第三方 Python 包。附带的是隔离开发版；先用玩具项目验收，**不要直接接论文或正在运行的会话**。

## 0.4 本地 VS Code 管理台

在 VS Code 活动栏点击钟表，或按 `⌘⇧P` 搜索 `Session Watch`，选择「打开管理台」。扩展在受信任的本机窗口运行，调用 `~/.local/bin/session-watch`。正式库为 `~/.local/state/session-watch`，示例库为 `~/.local/state/session-watch-toy`。右上角的下拉框切换状态库。网关设置在两个库之间共用。

1. **判断网关**　填入纯 HTTPS 基础地址、请求协议、认证方式和模型。勾选「测试通过后，在新启动的监控中启用完成判断」，点击「保存并测试」。第一次会出现 VS Code 密码框。密钥仅保存在 [SecretStorage](https://code.visualstudio.com/api/references/vscode-api#SecretStorage)，不写入项目、Webview 或命令参数。终端导出的密钥不会自动导入扩展。更换协议、端点或认证方式后需要重新绑定。只有测试样例返回 `COMPLETE` 才会启用。
2. **接入项目**　选择示例项目或自己的受信任目录，在写入前确认本地 Hook 的路径。已有设置按事件合并。若遇到冲突、注释或无效 JSON，工具停止写入。为新会话指定项目内的目标文件。观察模式可复制 `WATCH_PICK` 消息，在目标会话里发送后点击「查找会话」。托管模式只创建新 UUID，首次检查和自动恢复均使用 Haiku。
3. **会话管理**　登记后先用「模拟检查」，再决定是否「启动监控」。监控每 30 秒检查一次，关闭管理台标签页后仍会继续，关闭该 VS Code 窗口后停止。每个窗口只管理自己启动的监控。停止监控不会取消已经发出的请求。面板还可查看事件、登记外部作业、根据官方提示登记重置时间、打开只读审阅结果或停用登记。网关判断只在终审前使用。

扩展源码和开发测试见 [vscode/](vscode/README.md)。无第三方运行时依赖，运行 `cd vscode && npm test` 检查参数、密钥隔离和 Hook 合并。安装相同版本的 Python 程序后，可用 `vsce package --no-dependencies --allow-missing-repository --skip-license` 生成 VSIX，在 VS Code 中执行「从 VSIX 安装」。

### 本版行为变化

- Anthropic 判断器默认允许 1024 个输出 token，OpenAI 兼容接口默认 256。可用 `--judge-max-tokens` 调整为 16 到 4096。思考型模型的回复有时以 `thinking` 或 `redacted_thinking` 开头。程序只读取正常结束后的唯一最终文本块，仍会拒绝截断、工具调用、多条答案和非预期标签。[Anthropic 的结束原因说明](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons)解释了 `max_tokens` 截断。
- 官方密钥变量按供应商隔离，网关专用变量不能用于内置官方端点。错误会区分 HTML、流式响应、协议错配、输出截断和无有效标签，不回显响应正文。
- 无界面托管运行和自动恢复须收到同一会话的成功结果、非空回复和正常退出，才接受本次完成标记。手动重试或原生停止等待后，不再按旧定时自动恢复。原生停止等待后，仅在确认新的官方重置时间后恢复资格。
- 可在 `enroll --mode managed` 时添加 `--claude-model haiku`，将同一个模型用于启动和恢复。原来的 `--haiku-model` 只配置判断器。
- 验收项使用 `exact_line` 时必须匹配完整的一行，适用于行数等精确数值。`contains` 继续按子串匹配。示例已改为 `exact_line`，`ROWS: 30` 无法通过 `ROWS: 3` 的检查。已登记的目标保留冻结时的语义。

## 自定义网关与独立鉴权

这是**仅用于完成判断的小模型**。它不会接管 Claude Code 登录、额度恢复或 Codex 终审。默认不开启；旧版 `--haiku-model` 仍指向官方 Anthropic Messages API。升级时停掉旧 watcher，**一并替换 `watch.py` 与 `judge_gateway.py`**；原状态目录和项目 hook 可保留，只要 `watch.py` 还在原路径。不需要重建会话。参考 [AiTranslate 的请求构造](https://github.com/wakewon/AiTranslate/blob/main/main.js#L534-L575)，请求协议、完整端点、鉴权方式和可选入参独立配置；不照搬它的多 Key 随机选取。

先在你自己的 Windows 环境中安全设置网关专用的 `WATCH_GATEWAY_API_KEY`，不要把密钥写在命令、文件、聊天或 shell 历史里。然后从使用示例的同一个 PowerShell 终端测试：

```powershell
# OpenAI-compatible: the gateway receives POST /v1/chat/completions
python $watch judge-check --judge-provider openai --judge-base-url https://gateway.example/v1 --judge-model your-model

# Anthropic-compatible: the gateway receives POST /v1/messages
python $watch judge-check --judge-provider anthropic --judge-base-url https://gateway.example/v1 --judge-model your-haiku
```

`judge-check` 只发送一份内置的虚构玩具内容，请求一次，不读取 workspace 或现有会话。可用的返回是 `COMPLETE`、`PARTIAL` 或 `UNKNOWN`。网关地址和模型名称必须替换；没有替你访问任何真实网关。确认测试后，把同样的选项传给实际 watcher：

```powershell
python $watch --home $db watch $id --live --judge-provider openai --judge-base-url https://gateway.example/v1 --judge-model your-model
```

- **地址**：`--judge-base-url` 接根路径或以 `/v1` 结尾的地址，补上协议的请求路径。非标准路径用 `--judge-url` 传完整 POST 地址，不自动拼接。地址本身不允许附带 query、用户名、密码或片段；普通 query 另传。HTTPS 默认必需；本机模拟才用 `--allow-loopback-http`（仅 loopback）。不跟随 HTTP 重定向，不隐式走系统代理。
- **协议**：OpenAI 兼容使用 Chat Completions（不是 Responses），默认 Bearer；Anthropic 兼容使用 Messages，默认 `x-api-key`。用 `--judge-auth` 显式覆盖后，只发送选中的协议/认证，不会在报错时拿同一个 key 试别的方式。能发送 `x-goog-api-key` 不代表请求体支持 Gemini 原生格式。对只接受 `max_tokens` 的 OpenAI 兼容端，使用 `--judge-openai-token-field max_tokens`。
- **认证速查**（都能独立搭配任意已支持的请求协议）：

| 网关明确要求 | 参数 |
|---|---|
| `Authorization: Bearer <key>` | `--judge-auth bearer` |
| `api-key: <key>` | `--judge-auth api-key` |
| `x-api-key: <key>` | `--judge-auth x-api-key` |
| `x-goog-api-key: <key>` | `--judge-auth x-goog-api-key` |
| `X-Gateway-Key: <key>` | `--judge-auth header --judge-auth-header X-Gateway-Key` |
| `Authorization: Token <key>` | `--judge-auth header --judge-auth-header Authorization --judge-auth-prefix "Token "`（保留末尾空格） |
| `?key=<key>` | `--judge-auth query-key`；不是 `key` 时，加 `--judge-query-key-name access_key` 等 |
| 只允许自定义头／不使用内置鉴权 | `--judge-auth none`，再按需加 `--judge-header-env HEADER=WATCH_JUDGE_VAR` |

- **多字段**：可叠加 `--judge-header-env X-Tenant=WATCH_JUDGE_TENANT`、`--judge-query api-version=2024-10-21`（普通参数）、`--judge-query-env signature=WATCH_JUDGE_SIG`（已有的网关参数值，不生成签名）。这些选项可重复，名称冲突（忽略大小写）会报错，不会静默覆盖。主 key 可用 `--judge-key-env WATCH_JUDGE_TEAM` 指定；附加 header 和保密 query 只从专用环境变量读取。不要用 Claude/Codex 登录 token、浏览器 Cookie 或正式服务的 API key 作为网关 key。动态 OAuth 刷新、请求签名和 mTLS 未实现。
- **Query key 注意**：本工具不把密钥写进配置、状态或错误信息；但把密钥放进 URL 查询参数后，**网关及其反向代理仍可能记录完整 URL**。只有网关明确要求时才用，且应确认服务端脱敏。支持 Header 时优先用 Header。程序不会因为 401/403 而尝试备用认证。
- **行为不变**：真实使用只发送 goal、验收条件描述和最后一条待确认的回复（可能含论文信息），不发送冻结证据文件、仓库或完整聊天。只有你信任并获准传这些数据的网关才启用。模型只可否决；超时、限额、出现重定向、结果截断或格式不对都停，不换供应商、不自动重试。测试显示网关 API key 不会传给 Claude 或 Codex 子进程。

协议依据：[Anthropic Messages](https://platform.claude.com/docs/en/api/messages)、[OpenAI Chat Completions](https://platform.openai.com/docs/api-reference/chat/create)。

## 能做什么

| 目标 | 已实现 | 限制 |
|---|---|---|
| 判断是否是整项完成 | 检查所选 goal 的最终标记、逐项验收证据、正常 Stop、无后台任务/定时活动，且与异常和限额事件区分 | 这是本地流程验收，不是论文正确性证明；过不了条件就不标完成。可选的小模型仅有否决权 |
| 判断是否由 Claude 原生续上 | 单独记 `native_attempt_signaled`、`native_progress_observed`、睡眠后仍等待及停止等待；不把“没看到通知”当没续 | 依赖版本和会话宿主是否发出官方 hooks；进程状态不确定时停 |
| 额度恢复 | **工具独占托管的命令行会话**：自然收到官方结构化订阅限额事件，从两个适用窗口取更晚的已知重置时间。确认 StopFailure、原进程退出、没有续跑或后台作业，再等三分钟，最多调用一次同 ID 的官方 `--resume` | 原生 VS Code 面板是观察模式，绝不并发另开进程去争用。互动 CLI 可用原生事件或显式登记官方显示的 UTC 重置时间；未知就不发请求 |
| 整会话完成后审阅 | 默认正常完成并持续空闲 600 秒、状态可信、后台与项目外登记任务均为空，冻结证据后自动调只读 Codex CLI。可选择 GUI Queue 自动提交，或导出 Dot/GUI 审阅包 | GUI 接收/运行仍需验证；外部脚本没有已确认的公共 Dot 启动接口，Dot 模式只准备包，不会假装已启动审阅 |
| 范围和时限 | 每条 UUID 手工登记、独立 goal、默认 48 小时；一次审阅认领/一次恢复认领。活动、异常或证据变化会撤销待审资格 | 到期限制的是本工具；不关闭用户已有会话、不停外部计算。无法改变已经打开的 VS Code 自己的原生自动续跑设置 |

建议先在示例项目测试观察和终审，再用全新托管会话验证额度恢复。已有 VS Code 会话只使用观察模式。

## 0. 先跑离线测试

```text
python -B -m unittest -v
```

在仓库根目录执行。在 Windows 也可用 `py -3`。测试用假时钟和模拟 Claude/Codex 响应；真实 Python hook 子进程、SQLite 并发认领、替身 CLI 的 stdin/stdout 也参与。两种网关协议使用本机 HTTP 模拟网关联调；测试不接已有登录、不碰现有会话或真实网关。

开发包自带 `.git` 和 `main` 的首次提交。解压后在本目录运行 `git status` 即可检查工作树，亦可直接建分支。请把真实状态目录、网关配置和密钥放在仓库外。版本库包含可重复运行的测试与示例，但不包含前期探针、测试日志、已打包发布件或本地状态。仓库交付 ZIP 可包含 `local_assets/` 下的正式发行包，此目录始终不纳入 Git。

## 1. 准备一个新的玩具项目

把 `examples/` 中的三个内容文件复制到玩具项目，不要把本工具装在论文目录中。假设工具放在 `C:/tools/session-watch/watch.py`。在玩具项目根运行下例，使用独立状态目录，**先输出供你查看**：

```powershell
$watch = "C:/tools/session-watch/watch.py"
$db = "$HOME/session-watch-toy-state"
python $watch --home $db hooks --discover-workspace .
```

把生成的 `hooks` 节放进玩具项目的 `.claude/settings.local.json`。不要覆盖已有设置或修改全局设置；本例工具不会自动写入配置。Windows 生成的命令用公开 PowerShell hook shell；须有公开 hook 字段对应的 Claude Code / 扩展构建，并确认 PATH 或绝对 Python 路径。macOS/Linux 同样可用绝对脚本路径，命令由工具生成适合 POSIX shell 的引号。项目级 hook 和选择的权限设置必须在目标面板实际加载；避免同时安装旧 Stop 拦截器/插件 gate，避免自动循环层重叠。

**选中 VS Code 玩具会话：**先在测试项目打开一个新的 Claude 聊天。运行 `python $watch --home $db new-id` 生成一次性选择码，把 `WATCH_PICK <选择码>` 单独作为一条普通消息发到该面板。然后在 PowerShell 运行：

```powershell
python $watch --home $db picked "<选择码>"
```

只使用该命令找到的唯一 UUID；若没有或有多个，不猜。发现功能只在显式填入的项目目录内捕获选择码、会话 ID、目录、时间，不保存其他 prompt。选择码查询有效 30 分钟；不需要读 `~/.claude` 历史或猜 VS Code 进程。若面板的 `UserPromptSubmit` 未运行，此路不通，先验证面板，而不是盲选 ID。

## 2. VS Code：自动终审

```powershell
$id = "<从 picked 取到的会话 UUID>"
python $watch --home $db enroll $id --workspace . --goal goal.json --mode observe --review cli --max-hours 48 --all-external-jobs-tracked
python $watch --home $db watch $id
```

不加 `--live` 是 dry-run，不认领、不发模型请求。确认玩具运行与权限后再用 `watch $id --live`。该命令应在一个独立普通终端运行，关闭终端即停止；没有注册 Windows Task Scheduler / LaunchAgent。也可运行单次 `tick $id`。用 `status $id` 看阶段、原生恢复状态、后台作业、等待原因和所有已认领动作；`events $id` 看本地时间线。

将 goal 与验收条件告诉 Claude。对这个例子，仅在**整个目标**完成、有证据且后台为空时，最终回复最后一行写：

```text
WATCH_COMPLETE {"goal":"toy","checks":["row_count"]}
```

失败、被截断、只完成子阶段、还有 TODO 或要批准时不要写这行。数据文件只取约定的文字文件，不抓整段聊天；可配置最多 40 个审核文件、总资料 5 MB，每个文件上限 1 MB。既要没运行的后台工具，也要没有会话 cron；缺字段视为未知。所有外部作业要经过 `job-start $id 作业名`、`job-done $id 作业名`；只在没有独立作业或它们找得到且确实都登记时加 `--all-external-jobs-tracked`。作业结束后让 Claude 发新的完整终审标记；旧标记不复活。若要等会话窗口关闭，不只等它空闲，登记时加 `--require-close`。

`goal.json` 决定整项工作是哪一项。同一 UUID 的登记只服务这个 goal，规格冻结后不偷偷替换；新的任务请用新会话登记。Claude 自带的 `/goal` 不算外部证据，且 `stop_hook_active=true` 的轮次一律不认可终审标记。最终科学判断由审阅者独立作出。

**审阅后端：**
- **`cli`**：默认，真正发起官方 `codex exec`。使用冻结副本目录、`--sandbox read-only`、禁止请求沙箱外执行、不读取用户级 Codex 配置（登录仍由它自己的正式客户端处理）。输出写入 `review-inbox/<审阅ID>/verdict.md`，收到终结事件和非空结果才标为 `reviewed`，这个状态不等于审阅通过。保存 thread ID / `OPEN-CODEX.txt` 尝试桌面打开，侧栏同步不作保证。只读不是“操作系统保证只能看指定文件”，真实研究项目仍须用专用账号/权限配置和允许发送的证据范围。
- **`gui-queue`**：先在同一台电脑开一个**专门的只读** Codex GUI 审阅线程，核对权限和 UUID；登记时用 `--review gui-queue --gui-thread <UUID> --confirm-gui-review-readonly`。工具用官方 `codex queue ... --resume`，只排一次。Queue 不改变目标线程权限，脚本不能代你验证这些权限。即便命令返回零仍可能没恢复，所以状态只是 `queued_unverified`；自己在 GUI 确认回合和结果，不会因未知而重复发送或偷偷跑另一个 CLI。
- **`gui`**：输出正式预填链接，需你按发送。**`dot`**：输出可交给 Dot 的审阅包，含 `REVIEW.md`、`request.json` 和独立证据。只消费有 `READY` 的包；Dot 一侧有授权且能访问同一目录时，可以开独立 Codex 会话复核。当前没有给外部脚本用的已验证 Dot 触发入口，不包含把本地审阅包暗发到 Slack/GitHub 或云端。

## 3. 额度恢复：选用工具独占的玩具 CLI

**不对一个仍在 VS Code 或另一终端打开的会话执行下面的 managed 路径。** 新建 UUID，不给现有论文会话追加标志。只在已经确认账号和组织政策允许此用法时运行官方 Claude Code 登录下的自动调用。

```powershell
$id = python $watch --home $db new-id
python $watch --home $db enroll $id --workspace . --goal goal.json --mode managed --claude-model haiku --review cli --all-external-jobs-tracked
python $watch --home $db run-owned $id --new --headless --prompt "读玩具证据，按 goal.json 只读核查。不要启动任何作业；完全结束才给 WATCH_COMPLETE 标记。"
```

在第二个普通终端运行 dry-run 或经过允许的 `watch $id --live`。不要为了验证故意耗尽额度。真实交互可用 `run-owned ...` 去掉 `--headless`，让 Claude 原生交互续跑；工具不会抢一个活会话。托管的 headless 启动读官方 stream-json `rate_limit_event`，只接受同一会话、官方已知窗口为 rejected、可信 Unix 重置时间，配合 StopFailure，不读客户端数据库或并发探测额度；不把 overage 当恢复信号。若没有结构化时刻，可从官方界面获得并显式登记（多个窗口分别登记，工具取最晚）：

```powershell
python $watch --home $db arm-reset $id --kind 5h --time "<官方显示的 ISO 时间（带时区）>" --from-official-display
```

周限额用 `--kind weekly`。不要填“现在+五小时”；若还未解锁，真正尝试仍可能返回限额，工具就停不重试、不切号/切认证、不代购、不开备用计费。原生 stale 表示重置发生但仍等输入；会话仍开着时不会另开。原生 fired 仅表示尝试；看到正常回复或有工具进展才标为实际进展。对于超时、崩溃、不明归属、无重置时间，保留疑点等待人。恢复成功是有同 UUID 的 Claude 成功结果，不是目标完成证明。自动恢复使用默认权限，仅可读/搜索，最多 4 个模型轮次，有剩余时限约束；**不会自己写论文、重启计算、删除或推送**。下面的进展超出只读允许范围，交你回到交互会话批准。

**可选轻量完成判断器：**用本手册开头的网关参数；默认关闭，只能否决。此调用不作为订阅额度恢复的备援。

## 4. 核心状态、回滚和验证

- `reviewed` 只是收到了终审结果；`queued_unverified` / `handoff_ready` 不是终审已跑。缺失状态、空输出、限额或出错一律不当成成功。SQLite 对部署在同一台电脑同一目录的 worker 原子认领；不把同一个状态目录放网盘或开两台电脑共同监督。崩溃造成的 `claimed/dispatching/uncertain` 不自动重试。请人工检查工具状态和原会话；不把旧 ID 随意重新登记。观察模式无法担保其他窗口/远端上偷偷发起的任务被看到，不给跨客户端恰好一次承诺。
- **停用：**`python $watch --home $db disable $id`，Ctrl+C 停 watcher，待自己拥有的已发起动作结束；这不会取消已经发出去的队列消息。撤掉这个玩具项目中生成的 hook 条目，再开新测试会话核对。状态目录可保留供审计或手动移走；它含冻结证据与最后回复，**不要提交或共享**。无全局配置可回滚。
- **0.4 验证环境**　macOS arm64、Python 3.12.16 和 3.15.2、Claude Code 2.1.355、VS Code 1.150.0。两版 Python 各通过 63 项测试。另有 6 项扩展单元测试及 VS Code 窗口内命令测试。实测包括 Haiku 托管只读会话、CLI Hook、示例网关和一次性审阅包生成。订阅额度恢复通过模拟覆盖，未故意耗尽额度。真实 VS Code Claude 面板的会话发现、GUI Queue 投递和 Dot 消费仍待单独验收。

### 公开依据

- Anthropic [hooks](https://code.claude.com/docs/en/hooks)、[交互额度恢复](https://code.claude.com/docs/en/interactive-mode#wait-for-a-usage-limit-to-reset)、[Agent View 进程状态](https://code.claude.com/docs/en/agent-view#read-session-state-from-a-script)、[CLI 参考](https://code.claude.com/docs/en/cli-reference)、[官方 SDK 对 rate_limit_event 的解析](https://github.com/anthropics/claude-agent-sdk-python/blob/main/src/claude_agent_sdk/_internal/message_parser.py)。
- OpenAI [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode.md)、[Queue / 桌面交接命令](https://learn.chatgpt.com/docs/developer-commands?surface=app)、[Dot 启动 Codex 任务](https://learn.chatgpt.com/training/walkthroughs/dots/work-and-codex)。
- [Claude Code 法律与合规](https://code.claude.com/docs/en/legal-and-compliance)、Anthropic [个人](https://www.anthropic.com/legal/consumer-terms)／[商业](https://www.anthropic.com/legal/commercial-terms)条款以及 OpenAI [个人](https://openai.com/policies/terms-of-use/)／[商业](https://openai.com/policies/services-agreement/)条款。工具只使用公开功能；使用官方二进制并不自动证明特定订阅/组织允许无人值守。真实启用前仍由账号使用者确认适用条款、工作区政策与数据授权。
