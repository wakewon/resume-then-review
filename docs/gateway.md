# 预检网关

送审前，可以先让一个便宜的模型看一眼最后的回复，拦下没有明确说全部完成的情况，省下一次 Codex 审阅。这项预检只能拦下送审，不能代替审阅。不配置也能正常使用。

送审预检发送目标、验收项说明和最后一条回复，不附加证据文件或聊天历史。只在你信任、并且可以把这些内容发过去的网关上使用。

## 阶段总结识别

这项功能按会话开启，沿用已经保存的网关和模型。在「会话设置」将「阶段总结中断识别阈值」设为 75，选择托管并开启监控。希望多捕获一些疑似中断时可以试 60。0 关闭。分数是模型自评，未经概率校准。不会改变官方额度用尽的判据，也不会更改原来的权限和外部作业设置。原窗口仍打开时，需要单独选择「空闲时续写原会话」。

1. Stop Hook 在本地检查本轮回复。只有用量紧张且有中断迹象，或收到监控器收尾提醒后明确阶段性停工，才成为候选。单纯的预警、引用和长时间空闲不足以触发。先检查完成行和验收文件，已有通过验收的目标时保留完成结果，跳过本轮阶段总结判定。正式 StopFailure 仍走原有流程。
2. 监控循环发现候选后立即请求官方 `/usage`，不在 Hook 中等待网络。若首次读数达到预警值但不到 100%（默认五小时 90%、周 95%），约 120 秒后再查一次。查询仍受每日次数、错误退避和并发限制。第一次结果偏低或只有 15 分钟之后的满额读数时不追认。
3. 网关只收本轮摘录（至多 1200 字，可能含项目文字或路径），不附加会话 ID、证据文件或历史。摘录暂存于监控状态库，认领时移除，过期后在下次轮询清除。检测到疑似凭据、待确认、后台任务、定时唤醒或任务状态缺失时不外发。模型须返回 `STOP 1` 到 `STOP 100` 或 `HOLD`。模型拒绝、格式错误、低分、网关异常均停下待核对。送审预检仍使用原有的三种标签。
4. 只有同一轮评分达标、及时查到真实满额和未来重置时间、重置至少三分钟后官方读数覆盖所有先前满额窗口且均已恢复，才进入原有续跑检查。仍打开的原窗口至少等十分钟，并检查进程和持续空闲。原客户端先继续或用户有新输入时放弃旧候选。不允许根据模型给出的时间、手填时间或模型评分单独启动。
5. 仅在 VS Code 配过网关时，请保持加载新版扩展的窗口开启。即使后台终端负责查额度，扩展仍可通过安全存储完成判定。纯终端运行时需保存过同一网关设置，并给 `watch --live` 提供与之匹配的预检参数和独立认证环境。不要混用新旧监控进程。更新后查看会话详情中的判定分数、满额证据和阻断原因。

在 VS Code 命令面板运行「Resume Then Review: 测试阶段总结识别 (Checkpoint Test)」，可用已保存的网关对一条内置虚构回复评分，并与当前监控会话的阈值比较。每次调用发送一条样例，不创建会话或限额事件，也不启动续跑。

## 在 VS Code 里设置

打开「设置与诊断」，在「预检网关」里填协议、认证方式、基础地址和模型，点「保存并测试」。第一次会弹出密码框，密钥保存在 VS Code 的安全存储里，不会写进项目文件，也不会出现在命令参数里。测试只发送一个内置的虚构例子，返回 `COMPLETE` 才算通过。

之后在目标的规则里打开「送审前先用网关模型预检」。换了地址、协议或认证方式，需要重新填写密钥，旧密钥不会发给新地址。

## 在命令行里使用

先把密钥放进环境变量 `WATCH_GATEWAY_API_KEY`，不要写在命令或文件里，然后测试：

```bash
session-watch judge-check --judge-provider anthropic --judge-base-url https://gateway.example/v1 --judge-model your-model
```

同样的选项可以传给 `watch` 和 `tick`。

- **地址**　`--judge-base-url` 填到域名或 `/v1`，程序会补上 `/v1/messages` 或 `/v1/chat/completions`。路径特殊时用 `--judge-url` 给出完整地址。只接受 HTTPS，不跟随重定向，不走系统代理。本机测试可以加 `--allow-loopback-http`。
- **协议**　`anthropic` 是 Messages，`openai` 是 Chat Completions。只认 `max_tokens` 的 OpenAI 兼容接口加 `--judge-openai-token-field max_tokens`。
- **输出上限**　用 `--judge-max-tokens` 调整，范围 16 到 4096，包括模型思考用掉的部分。
- **密钥变量**　用 `--judge-key-env WATCH_JUDGE_TEAM` 可以换一个变量名，必须以 `WATCH_JUDGE_` 开头。
- **直接用官方 API**　不给地址时发到官方接口，密钥放在 `WATCH_HAIKU_API_KEY`（Anthropic）或 `WATCH_OPENAI_API_KEY`（OpenAI）。官方密钥和网关密钥用不同的变量，不会发错地方。

| 网关要求 | 参数 |
|---|---|
| `Authorization: Bearer <key>` | `--judge-auth bearer` |
| `x-api-key: <key>` | `--judge-auth x-api-key` |
| `api-key: <key>` | `--judge-auth api-key` |
| `x-goog-api-key: <key>` | `--judge-auth x-goog-api-key` |
| `X-Gateway-Key: <key>` | `--judge-auth header --judge-auth-header X-Gateway-Key` |
| `Authorization: Token <key>` | `--judge-auth header --judge-auth-header Authorization --judge-auth-prefix "Token "` |
| `?key=<key>` | `--judge-auth query-key`，参数名不同时加 `--judge-query-key-name` |
| 不用上面的方式 | `--judge-auth none`，再用 `--judge-header-env 名称=WATCH_JUDGE_变量` |

需要附加字段时，可以重复使用 `--judge-header-env`、`--judge-query 名称=值` 和 `--judge-query-env 名称=WATCH_JUDGE_变量`。密钥放在网址参数里时，网关可能会把它写进访问日志，能用请求头就不要用这种方式。

## 出错时

超时、额度不足、重定向、回复被截断或者格式不对，都会停下来等你处理，不会改用别的地址或认证方式重试。错误信息不会包含密钥和网关返回的正文。

协议说明：[Anthropic Messages](https://platform.claude.com/docs/en/api/messages)、[OpenAI Chat Completions](https://platform.openai.com/docs/api-reference/chat/create)。请求的构造方式参考了 [AiTranslate](https://github.com/wakewon/AiTranslate/blob/main/main.js#L534-L575)。
