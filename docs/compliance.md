# 合规与可靠性依据

于 2026-12-23 核对。官方页面会更新，启用前请以当时的原文为准。这里不是法律意见。

## 官方写明的内容，和工具的做法

### Anthropic

| 官方内容 | 工具的做法 |
|---|---|
| 在产品或服务中运行 Claude Code，须按适用的商业条款处理，保留原程序及内置认证方式，不得代付、转售或中转最终用户的用量（[法律与合规](https://code.claude.com/docs/en/legal-and-compliance)） | 不提供登录，不读取令牌、钥匙串或 Cookie。登录状态只看官方命令 `claude auth status` 返回的「是否已登录」 |
| 最终用户通过自己的凭据登录，官方列出了订阅、API 密钥和第三方推理服务商等方式（同上） | 只启动你安装的官方程序，不修改它。工具只供你在自己的电脑上用，不对外提供服务 |
| 「Claude Code」等名称不能用作自己产品的名称，可以用文字说明产品会运行 Claude Code（同上） | 产品名不含 Claude Code 和 Codex，只在说明文字里提到 |
| 套餐额度按普通个人使用设定（同上） | 每天自动续跑默认 4 次，同一时间只有一个，间隔至少 10 分钟 |
| 不能用机器人、脚本等自动方式访问服务，除非使用 API 密钥，或者 Anthropic 另外明确允许。也不能绕过系统或保护措施（[消费者条款](https://www.anthropic.com/legal/consumer-terms)第 3 节） | 只用官方文档写明的入口，见下一行。等额度正常重置再继续，不换账号、不改登录方式、不用跳过权限检查的模式 |
| [`claude -p` 和 `--resume`](https://code.claude.com/docs/en/headless)、[等额度重置后重试的环境变量](https://code.claude.com/docs/en/errors)都有官方文档。用套餐登录时，`claude -p` 计入同一份订阅额度（[帮助中心](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)） | 续跑用 `claude -p --resume`，途中等额度用官方的重试环境变量 |
| 读取会话状态的官方方式是 [`claude agents --json`](https://code.claude.com/docs/en/agent-view) 和 [Hook](https://code.claude.com/docs/en/hooks) | 只用这两种，不读会话记录文件，不注入编辑器内部 |

### OpenAI

| 官方内容 | 工具的做法 |
|---|---|
| 不能用程序自动提取数据或输出，不能绕过速率限制和保护措施，不能共享账号（[使用条款](https://openai.com/policies/terms-of-use/)，2026-01-01 生效） | 只用官方的脚本入口 `codex exec`。遇到额度上限就等到重置 |
| `codex exec` 默认沿用已保存的登录。自动化推荐 API 密钥，公开仓库的 CI 不要使用 ChatGPT 登录（[非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode.md)） | 只在你自己的电脑上运行，不复制 `auth.json` |
| 可以用[权限配置](https://learn.chatgpt.com/docs/permissions.md)限定能读取的文件夹 | 每次送审前实测 Codex 只能读到审阅包，测不过就不送 |

## 没有定论的地方

条款没有说明，无人值守、到点自动继续自己的会话，算不算「普通个人使用」，也没有说本机运行的个人工具算不算「产品或服务」。不能据此推断 Claude Code 内置的自动继续功能也为所有外部调度方式提供授权。

2026 年初，Anthropic 限制了借用订阅令牌的第三方客户端（[The Register](https://www.theregister.com/2026/02/20/anthropic_clarifies_ban_third_party_claude_access)、[VentureBeat](https://venturebeat.com/ai/anthropic-cracks-down-on-unauthorized-claude-usage-by-third-party-harnesses/)）。本工具通过用户安装的官方程序进行续跑和审阅。可选的预检网关使用单独配置的凭据。

所以工具的处理是：

- 自动步骤默认关闭，由你逐个目标开启，第一次开启前会说明后果
- 会话未关闭时，先让 Claude Code 自己的自动继续处理
- 限制每天和每个会话的次数，遇到上限就停

想更稳妥，可以这样用：

- 把会话设为「只提醒」。额度恢复后通知你，由你自己继续，工具不会替你向 Claude 发请求
- 需要长期无人值守或对外提供服务时，先核对适用的协议、认证方式和计费规则
- 公司或团队账号先问清楚内部规定，以及能不能把项目内容发给 Codex

## 已知的可靠性问题

| 情况 | 工具的处理 |
|---|---|
| VS Code 面板在一些版本里不触发 Hook，有用户报告过此问题（[#49851](https://github.com/anthropics/claude-code/issues/49851)、[#77480](https://github.com/anthropics/claude-code/issues/77480)、[#92652](https://github.com/anthropics/claude-code/issues/92652)） | 同时看官方的会话列表。会话在工作却 10 分钟没有事件时提醒你。没有收到完成事件就不会送审 |
| `claude -p` 的输出里，额度事件可能插进另一行中间（[#49640](https://github.com/anthropics/claude-code/issues/49640)） | 坏掉的行直接跳过，不影响其余内容 |
| `claude -p` 可能返回成功但内容为空（[#38673](https://github.com/anthropics/claude-code/issues/38673)） | 要求同一会话、正常退出、至少一轮、回复不为空，才算成功 |
| 停止提示里的重置时间是取整过的文字，电脑刚从睡眠恢复时，网络和登录也可能还没准备好 | 重置 3 分钟后再向官方读一次额度，确认恢复才开始 |
| 账号开启了付费额度时，套餐额度用完后会接着用付费额度 | 自动续跑发现后停下，等下次重置，除非你允许 |
| `codex queue` 返回成功，不代表那个会话真的处理了消息 | 只显示「已排入，待确认」 |
| 从外部打开 VS Code 里的会话时，提示词只会填好，不会发送。会话已经打开时连填写也不会生效（[官方说明](https://code.claude.com/docs/en/vs-code-settings)） | 手动打开时复制到剪贴板并提醒粘贴。单独启用「空闲时续写原会话」会另起官方 CLI，沿用同一 ID。原客户端同时写入有[消息丢失风险](https://code.claude.com/docs/en/sessions)，检测到冲突会尝试停止后台任务 |
| 官方计划让 `claude -p` 默认使用 bare 模式，不用订阅登录，也不运行 Hook（[官方说明](https://code.claude.com/docs/en/headless)） | 目前不受影响。以后遇到会显示登录错误，不会反复重试 |

## 参考过的项目

[Relay](https://github.com/AeroUp/Relay) 和 [CodexBar](https://github.com/steipete/CodexBar)（都是 MIT 许可）。采用的思路：通过官方命令行读取额度、给读数记上时间、重置后让旧读数失效、失败后逐渐拉长间隔。没有采用：读取令牌、钥匙串或 Cookie，安装全局 Hook，解析会话记录，跳过权限检查。本仓库没有复制它们的代码。
