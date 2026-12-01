# opencode-session-as-subagent

把 [OpenCode](https://opencode.ai) session 当作 subagent，供任意支持 Skill 的 Agent harness（Claude Code、Codex、Antigravity、Cursor 等）调用。

**Skill + 单脚本**，无 MCP、无额外常驻进程、纯 Python 标准库零依赖。Skill 名为 `opencode-session`。

- [`SKILL.md`](SKILL.md)：给宿主 Agent 的调用规范与编排策略
- [`scripts/oc_session.py`](scripts/oc_session.py)：纯 Python 3 标准库单文件 CLI，通过 `opencode api` 对接 OpenCode 后台服务

---

## 为什么用它？

- **跨 Harness 复用 OpenCode**：在任意主 Agent 中直接调度 OpenCode 已配置好的模型、Provider 与工作流，无需额外配置 MCP。
- **上下文隔离，结果精简**：耗时任务在独立 OpenCode session 中运行，完成后只回传最新一轮回复与文件变更摘要，不污染主 Agent 上下文。
- **全过程可视化，随时人类接管**：每个 subagent 都是 OpenCode UI 中的真实 session（按项目目录与标题归档），你随时可以点开围观、暂停或直接接管改方向。

## 工作流

```mermaid
sequenceDiagram
    autonumber
    participant Host as 主 Agent
    participant OC as OpenCode (opencode service)
    participant User as 用户 (OpenCode UI)

    Host->>OC: start：创建命名 session 并下发任务
    OC-->>Host: 立即返回 session_id

    Host->>OC: background shell 运行 wait
    activate OC
    Note over Host,OC: 后台轮询状态，期间自动批准权限请求

    opt 随时人类接管
        User->>OC: 在 OpenCode UI 中查看 / 打断改方向
        Note over OC,User: wait 保持静默，等待新回合完成
    end

    OC-->>Host: 回合结束自动唤醒，返回摘要 JSON (+ user_interventions)
    deactivate OC
```

## 核心特性

- **有状态多轮协作**：同一 session 内可随时追问、打断纠偏（`send --interrupt`）或中途切换模型。
- **异步唤醒 & 多任务并行**：将 `wait` 放入 background shell，支持同时监听多个 session（默认任一完成即唤醒，`--all` 等待全部完成）。
- **零打扰选模型**：不传 `--model` 默认使用 OpenCode 配置的默认模型；传 `--model` 支持模糊匹配及 `#<variant>` 推理强度后缀（如 `codex`、`deepseek`、`openai/gpt-5#high`），匹配有歧义时自动返回候选列表。
- **自动权限审批**：在 `wait` 轮询期间自动批准待确认的权限请求（`decision: "always"`），避免后台 subagent 卡在交互确认上。
- **优雅的人类接管**：若用户在 OpenCode UI 中打断运行中的 session 并给出新指令，`wait` 会保持静默直到该回合完成，并在最终结果中附带 `user_interventions` 告知主 Agent 尊重用户的新方向。

## 环境依赖

- [OpenCode](https://opencode.ai) v2（使用 `opencode service` 后台服务；脚本在未启动时会自动拉起，无需手动维护）
- Python 3.9+（仅使用标准库，无第三方依赖）

## 使用方式

### 1. 在宿主 Agent 中用自然语言调用（推荐）

装好 Skill 后，直接向主 Agent 派活即可，例如：

- “开一个 OpenCode subagent 去排查 `tests/` 下失败的单元测试。”
- “同时开两个 OpenCode subagent，分别调研认证模块和支付模块，都完成后汇总给我。”
- “用 `deepseek` 在 OpenCode 里审查最近一次提交，有问题直接修。”

### 2. CLI 命令参考

```bash
S=~/.agents/skills/opencode-session/scripts/oc_session.py

# 启动 session（默认异步，立即返回 session_id；加 --wait 同步等待）
python "$S" start --title "[sub] 修复测试" --dir /path/to/repo "修复 tests/ 下失败的用例"
python "$S" start --title "[sub] 代码审查" --dir /path/to/repo --model "openai/gpt-5#high" --wait "审查最近的提交"
python "$S" start --title "[sub] 长任务方案" --dir /path/to/repo --prompt-file prompt.txt   # 支持 --prompt-file 或 "-" 从 stdin 读取

# 等待一个或多个 session 完成（推荐放入 background shell 实现异步唤醒）
python "$S" wait <session_id_1> <session_id_2> --timeout 600        # 任一完成即返回
python "$S" wait <session_id_1> <session_id_2> --all --timeout 600  # 全部完成再返回

# 在同一 session 内追问、切换模型或打断纠偏
python "$S" send <session_id> --model "claude-sonnet" "接着补充边界测试" --wait
python "$S" send <session_id> --interrupt "先停一下，不要改数据库 schema，只改服务层"

# 查看进度、最近消息与代码 diff
python "$S" inspect <session_id> --tail 4          # 返回状态、最近消息与 diff 文件摘要
python "$S" inspect <session_id> --diff --full     # 附带完整 patch 内容

# 列出 session / 可用模型 / 中断 / 删除
python "$S" list --dir /path/to/repo --limit 10
python "$S" models --q deepseek
python "$S" abort <session_id>
python "$S" delete <session_id>
```

### 输出示例

所有命令均输出结构化的精简摘要 JSON（格式化缩进，只保留关键字段）。以 `wait` 返回为例：

```json
{
  "session_id": "ses_abc123",
  "status": "idle",
  "outcome": "completed",
  "title": "[sub] 修复测试",
  "dir": "/path/to/repo",
  "model": "openai/gpt-5#high",
  "response": "已修复 tests/test_auth.py 中的 token 过期边界问题，全部 42 个用例通过。",
  "truncated": false,
  "diff": {
    "files_changed": 1,
    "files": [
      { "path": "src/auth/token.py", "additions": 6, "deletions": 2, "status": "modified" }
    ]
  },
  "auto_approved_permissions": 1,
  "user_interventions": ["顺便把对应的错误码注释也补上"]
}
```

## 安全说明

- 在执行 `wait`（或 `start --wait` / `send --wait`）期间，脚本会自动批准目标 session 的权限请求（`decision: "always"`），仅建议在受信任的项目目录中使用。
- 脚本不会隐式创建隐藏 git worktree；如需隔离改动，请提前切好分支或显式指定独立目录。

## License

[MIT](LICENSE)
