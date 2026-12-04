# opencode-session-as-subagent

发起 [OpenCode](https://opencode.ai) session 作为 subagent，供任何 Agent harness 调用。

这是一个优先保证效果的 Skill，主会话用于维护 subagent 的负担可能稍多。

不过对主会话的任何负担都会用于解决常见痛点，因此可能是必要的。

仅用一个脚本封装 `opencode api`，使用 Python 3 标准库，无 MCP、无守护进程（`opencode service` 自身常驻），支持 Windows / macOS / Linux。

目录内容：

- [`SKILL.md`](SKILL.md)：宿主 Agent 的使用规范
- [`scripts/oc_session.py`](scripts/oc_session.py)：封装 `opencode api` 的单文件 CLI

---

## 特性

- **人类接管友好**：每个 subagent 都是可见的 OpenCode 会话，可随时在 UI 中查看、打断和改方向，主 Agent 会尊重你的修改。
- **过程透明可控**：主 Agent 随时可查 subagent 的进度、工具调用、代码 diff 和新增对话消息，也能按需追问、打断或中途切换模型。
- **长任务稳定**：任何任务分发都有超时兜底，超时会带回最近活跃状态，避免卡死。
- **压缩感知**：subagent 触发上下文压缩时，会告知主 Agent，主 Agent 可以一行命令把压缩前的对话消息注入回去，不污染主会话上下文。

## 工作流

```mermaid
flowchart TB
    Host["任意主 Agent Harness"] --> CLI["oc_session.py (单脚本)"]
    CLI <--> SVC["opencode service (常驻服务)"]
    subgraph Sessions["OpenCode 持久会话"]
      S1["[sub] 任务 A"]
      S2["[sub] 任务 B"]
    end
    SVC <--> Sessions
    UI["用户 (TUI / WebUI / App)"] <-. "随时查看 / 接管 / 使用" .-> Sessions
```

## 安装

依赖 **OpenCode v2** 和 **Python 3.9+**。

已在 OpenCode v2.4.3 验证，OpenCode 服务未启动时脚本会自动拉起。

```bash
# 克隆到你的 skills 目录
git clone https://github.com/ZipHouse0383/opencode-session-as-subagent.git \
  ~/.agents/skills/opencode-session
```

## 使用

本 Skill 不直接替代原生 subagent，需要主动向 Agent 提出使用（如果希望直接替代 harness 的原生 subagent，可以修改 `SKILL.md` 的 `description`）。

在任意 Agent harness 中加载本 Skill，使用自然语言给出任务分发/编排需求即可。可以指定模型，不指定则使用 OpenCode 配置的默认模型。可以嵌套分发。

打开 OpenCode（TUI、WebUI、App 均可）查看和管理这些 subagent 会话，这些会话的命名中会带有 `[sub]` 前缀。可以随时使用 OpenCode 的 `/btw` 向 subagent 提问。

Skill 尊重用户的接管，可以随时向这些会话追加需求、纠正错误，这些消息将会在 Session 完成后一并返回给主 Agent。如果用户主动打断了 subagent，在超时前不会主动告知主会话。

主会话不再使用的 subagent 仍然是标准的 OpenCode Session，可以继续与这些会话对话，主 Agent 不会主动发现这些后续沟通。如有需要可以告知主 Agent，主 Agent 会增量拉取新的对话消息。

## 注意事项

**本 Skill 不自动化 worktree**：多个并发 session 通常共享同一工作目录，并行写文件会冲突；需要隔离请显式要求主 Agent 安排不同目录或分支。

## License

[MIT](LICENSE)
