---
name: opencode-session
description: Delegate work to stateful OpenCode sessions as subagents via a zero-dependency Python CLI (`oc_session.py`). Use when you want to spawn, monitor, follow up with, or switch models in an OpenCode session while keeping it cleanly organized in the user's OpenCode UI.
---

# OpenCode Session as Subagent

Use `scripts/oc_session.py` (relative to this skill directory) to orchestrate real, stateful OpenCode sessions via OpenCode's shared background service.

```bash
SCRIPT="$HOME/.agents/skills/opencode-session/scripts/oc_session.py"
```

## Core Principles

1. **Zero-interruption model policy**:
   - If the user did **not** mention a model, **omit `--model`** so OpenCode uses the user's configured default model. Do not ask.
   - If the user named a model (even loosely, e.g. "codex", "deepseek", "gpt-6.2#high"), pass it directly via `--model <query>`. `oc_session.py` resolves unique fuzzy matches automatically.
   - Only ask the user to choose if `oc_session.py` exits with `status: "ambiguous_model"` (show the returned `candidates`) or if the user explicitly asks to pick a model (run `models [--q <filter>]`).
2. **Clean directory & title hygiene**:
   - Always pass `--dir <project_root>` (absolute path) and a clear, human-readable `--title` (e.g. `"[sub] 排查登录超时"`).
   - Because sessions run on OpenCode's shared background service under the right directory and title, the user can open and take over any session directly in OpenCode UI.
3. **No automatic isolation magic**:
   - Do not create hidden worktrees automatically. If workspace isolation is needed, either prepare a branch/directory explicitly or state the constraint directly in the subagent's prompt.
4. **Full auto permissions**:
   - `wait` automatically approves any pending permission requests (`decision: "always"`) so subagents never stall on prompts.
5. **Graceful human takeover**:
   - If the user interrupts a running sub-session in OpenCode UI to steer it, `wait` stays silent until the user's steered turn completes—do not retry or interfere.
   - If `wait` returns a `user_interventions` list, the user directly added instructions to the sub-session mid-flight; always respect those updated user instructions and never revert or override them.
6. **Failure diagnosis (do not guess "context full")**:
   - When `wait` or `inspect` returns `outcome: "failed"`, check `last_error` and `last_prompt_tokens` before deciding next steps.
   - If `last_error.type == "provider.transport"` (e.g. `ECONNREFUSED` / `ECONNRESET`), it is a transient network error and the session is still intact—resume the **same** session with `send` rather than spawning a duplicate handoff session.

## Commands

### 1. Start a session (`start`)

```bash
# Async start (returns immediately with session_id)
python "$SCRIPT" start --title "[sub] 调研认证模块" --dir "/path/to/repo" "阅读 src/auth 并总结鉴权流程"

# Start and wait synchronously in one call
python "$SCRIPT" start --title "[sub] 修复单元测试" --dir "/path/to/repo" --wait "修复 tests/test_pay.py 中的失败用例"

# Start with a specific or fuzzy model (optional #variant for reasoning effort)
python "$SCRIPT" start --title "[sub] 代码审查" --dir "/path/to/repo" --model "gpt-6.2-sol#high" "审查最近的提交"

# Long / multiline prompts: pass via --prompt-file or stdin ("-")
python "$SCRIPT" start --title "[sub] 重构方案" --dir "/path/to/repo" --prompt-file prompt.txt
```

### 2. Async wakeup via background shell (`wait`)

Run `wait` in a **background shell** so you can keep working and get woken up automatically as soon as any watched session finishes:

```bash
# Wake up when the first session finishes (default)
python "$SCRIPT" wait ses_aaa ses_bbb --timeout 900

# Wait until all listed sessions finish
python "$SCRIPT" wait ses_aaa ses_bbb --all --timeout 900
```

`wait` returns compact JSON containing only the latest turn's assistant `response`, `outcome`, `last_message_id`, and `diff` file summary—keeping your context clean. On timeout, `wait` automatically includes `still_running_status` (liveness heartbeat + `last_tool`) so you can tell immediately whether to keep waiting without an extra `inspect` call.

### 3. Follow up, steer, or switch model (`send`)

```bash
# Follow up in the same session context
python "$SCRIPT" send ses_aaa "补充边界条件测试" --wait

# Switch model mid-session (e.g. fast exploration -> strong implementation)
python "$SCRIPT" send ses_aaa --model "gpt-6.2-astra#max" "基于上面的分析直接完成重构" --wait

# Interrupt a running turn and redirect it
python "$SCRIPT" send ses_aaa --interrupt "先停一下，不要改数据库 schema，只改服务层"
```

### 4. Inspect, list, abort, delete

```bash
# Check progress, recent messages, or full code diff
python "$SCRIPT" inspect ses_aaa --tail 4
python "$SCRIPT" inspect ses_aaa --diff --full

# Incremental sync: pull only messages/tools newer than a previous `last_message_id`
python "$SCRIPT" inspect ses_aaa --since msg_xxx --diff

# List recent sessions (optionally filtered by directory)
python "$SCRIPT" list --dir "/path/to/repo" --limit 10

# List enabled models (optionally filtered)
python "$SCRIPT" models --q gpt-6

# Interrupt or delete a session
python "$SCRIPT" abort ses_aaa
python "$SCRIPT" delete ses_aaa
```
