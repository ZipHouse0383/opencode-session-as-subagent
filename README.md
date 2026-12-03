# opencode-session-as-subagent

把 [OpenCode](https://opencode.ai) session 当作 subagent，供 Claude Code、Codex、Antigravity、Cursor 等支持 Skill 的 Agent harness 调用。

**Skill + 单脚本**，纯 Python 3 标准库零依赖，无 MCP、不另起守护进程（直接复用 `opencode service`），支持 Windows / macOS / Linux。

- [`SKILL.md`](SKILL.md)：宿主 Agent 的使用规范
- [`scripts/oc_session.py`](scripts/oc_session.py)：封装 `opencode api` 的单文件 CLI

---

## 与原生 subagent 的区别

原生 subagent 往往是一次性黑盒调用；这里跑的是 OpenCode 里的**真实持久 session**：

| | 原生 subagent | 本 Skill |
| :--- | :--- | :--- |
| **持久化** | 用完即弃 | 保留 `session_id`，可随时 `send` 追问，也能事后用 `--since` 增量同步 |
| **可见与接管** | 黑盒等结果，只能等或杀 | 按目录和标题归档在 OpenCode UI，随时查看、打断并改方向（结果自动带回 `user_interventions`） |
| **模型** | 绑定当前工具 | 直接用 OpenCode 里配好的任意 Provider / 模型与 `#variant`，支持中途切模型 |
| **复用** | 各家独立 | 一套 Skill 跨多个 harness 共用 |
| **代价** | 内置零依赖 | 需本机装 OpenCode v2 和 Python 3.9+ |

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
    Note over Host,OC: 轮询状态，期间自动批准权限请求
    opt 人类接管
        User->>OC: 在 OpenCode UI 查看 / 打断改方向
        Note over OC,User: wait 保持静默，等新回合跑完
    end
    OC-->>Host: 完成返回摘要 JSON；超时返回心跳 still_running_status
```

## 安装

依赖 **OpenCode v2**（已在 v2.4.3 验证，服务未启动时脚本会自动拉起）和 **Python 3.9+**。

```bash
# 克隆到你的 skills 目录（Claude Code 可放到 ~/.claude/skills/opencode-session）
git clone https://github.com/ZipHouse0383/opencode-session-as-subagent.git \
  ~/.agents/skills/opencode-session
```

装好后直接在主 Agent 里自然语言派活即可，例如：“开个 OpenCode subagent 排查 `tests/` 失败用例”或“用 `deepseek` 审查最近提交”。

## CLI 用法

所有命令均向 stdout 输出紧凑 JSON（错误亦然，`ambiguous_model` 退出码 `2` 并返回候选列表）。

```bash
S=~/.agents/skills/opencode-session/scripts/oc_session.py

# 启动（默认异步返回 session_id；不传 --model 用默认模型，支持模糊匹配与 #variant）
python "$S" start --title "[sub] 修复测试" --dir /path/to/repo "修复 tests/ 失败用例"
python "$S" start --title "[sub] 代码审查" --dir /path/to/repo --model "deepseek#max" --agent build --wait "审查最近提交"
python "$S" start --title "[sub] 长任务" --dir /path/to/repo --prompt-file prompt.txt   # 或传 "-" 读 stdin

# 等待（推荐放 background shell；默认任一完成即返回，超时自动附带心跳 still_running_status）
python "$S" wait <id1> <id2> --timeout 900                  # --all 等全部；--return-on-interrupt 打断即返回

# 追问、换模型、硬打断
python "$S" send <id> --model "openai/gpt-6.2-sol#high" "补充边界测试" --wait
python "$S" send <id> --interrupt "先停一下，只改服务层"

# 查看状态、增量同步、排查卡点
python "$S" inspect <id>                                    # 状态、心跳、最近 4 条消息、diff 摘要
python "$S" inspect <id> --since <last_message_id>          # 增量拉取游标之后的新增对话
python "$S" inspect <id> --tools 5                          # 怀疑卡住时查看最近 5 次工具调用（不含工具输出）
python "$S" inspect <id> --diff --full                      # 查看完整 patch

# 辅助命令
python "$S" list --dir /path/to/repo
python "$S" models --q deepseek
python "$S" abort <id>
python "$S" delete <id>
```

## 注意事项

- **防卡死与防误杀**：`wait` 轮询期间会自动以 `decision: "always"` 批准权限，避免卡在交互确认（仅建议在受信任目录使用）；超时会自动附带心跳（`last_activity_age_sec`、`total_tool_calls`、`last_tool`），一眼区分“正在闷头调工具”还是“真的卡死”，必要时再用 `inspect --tools 5` 看最近工具摘要。
- **不自动建 worktree**：同 `--dir` 下的多个并发 session 共享同一工作目录，并行写文件会冲突；需要隔离请显式给不同目录或分支。
- **适用边界**：几秒钟的简单并行搜索直接用宿主原生 subagent 更快；长任务、需要中途围观/接管、或想借用 OpenCode 模型时再用本 Skill。

## License

[MIT](LICENSE)
