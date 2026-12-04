---
name: opencode-session
description: Delegate tasks to stateful OpenCode sessions as subagents via a Python CLI. Use when the user invokes this skill or explicitly asks to use OpenCode as a subagent.
---

# OpenCode Session as Subagent

Use `scripts/oc_session.py` (relative to this skill directory) to orchestrate real, stateful OpenCode sessions via OpenCode's shared background service.

```bash
SCRIPT="<skill_dir>/scripts/oc_session.py"
```

## Core Principles

1. **Zero-interruption model policy**:
   - If the user did **not** mention a model, **omit `--model`** so OpenCode uses the default model. Do not ask.
   - If the user named a model (even loosely, e.g. `"deepseek"`, `"claude#high"`), pass it via `--model <query>`; unique fuzzy matches resolve automatically.
   - Only ask the user to choose if `oc_session.py` exits with `status: "ambiguous_model"` (show the returned `candidates`) or if the user explicitly asks to pick a model (`models [--q <filter>]`).
2. **Clean directory & title hygiene**:
   - Always pass `--dir <project_root>` (absolute path) and a clear, human-readable `--title` (e.g. `"[sub] 排查登录超时"`).
3. **No automatic isolation magic**:
   - Do not create hidden worktrees automatically. If workspace isolation is needed, prepare a branch/directory explicitly or state the constraint in the subagent's prompt.
4. **Respect human takeover**:
   - If `wait` returns a `user_interventions` list, the user steered the sub-session directly in OpenCode UI mid-flight; always respect those updated instructions and never revert or override them.

## Commands

### 1. Start a session (`start`)

```bash
# Async start (returns session_id immediately); add --wait to block synchronously
python "$SCRIPT" start --title "[sub] 调研认证模块" --dir "/path/to/repo" "阅读 src/auth 并总结鉴权流程"

# Specific or fuzzy model (optional #variant) + synchronous wait
python "$SCRIPT" start --title "[sub] 代码审查" --dir "/path/to/repo" --model "deepseek#high" --wait "审查最近的提交"

# Long / multiline prompts via --prompt-file or stdin ("-")
python "$SCRIPT" start --title "[sub] 重构方案" --dir "/path/to/repo" --prompt-file prompt.txt
```

### 2. Async wakeup via background shell (`wait`)

Run `wait` in a **background shell** so you can keep working and get woken up when any (or `--all`) watched session finishes:

```bash
python "$SCRIPT" wait ses_aaa ses_bbb --timeout 900
python "$SCRIPT" wait ses_aaa ses_bbb --all --timeout 900
```

- On timeout, `wait` includes `still_running_status` (liveness heartbeat + `last_tool`) so you can decide whether to keep waiting without an extra `inspect` call.
- If a session compacts mid-run, `wait` returns immediately with `status: "compacted"` and a `hint` on how to restore pre-compaction messages directly into the subagent if needed.

### 3. Follow up, steer, or switch model (`send`)

```bash
# Follow up in the same session (optionally switching model mid-session)
python "$SCRIPT" send ses_aaa "补充边界条件测试" --wait
python "$SCRIPT" send ses_aaa --model "deepseek#max" "基于上面的分析直接完成重构" --wait

# Interrupt a running turn and redirect it
python "$SCRIPT" send ses_aaa --interrupt "先停一下，不要改数据库 schema，只改服务层"
```

### 4. Inspect, list, models, abort, delete

```bash
python "$SCRIPT" inspect ses_aaa --tail 4                 # Progress & recent messages
python "$SCRIPT" inspect ses_aaa --since msg_xxx --diff   # Incremental sync since last_message_id
python "$SCRIPT" inspect ses_aaa --diff --full            # Full code patch
python "$SCRIPT" list --dir "/path/to/repo" --limit 10    # Recent sessions
python "$SCRIPT" models --q deepseek                      # Enabled models
python "$SCRIPT" abort ses_aaa                            # Interrupt running session
python "$SCRIPT" delete ses_aaa                           # Delete session
```
