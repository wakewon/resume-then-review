# 预检网关

送审前，可以先让一个便宜的模型看一眼最后的回复，拦下没有明确说全部完成的情况，省下一次 Codex 审阅。它只能拦下，不能代替审阅，也不参与续跑和额度判断。不配置也能正常使用。

发送的内容只有目标、验收项说明和最后一条回复，不包括证据文件、代码和其他聊天记录。只在你信任、并且可以把这些内容发过去的网关上使用。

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
