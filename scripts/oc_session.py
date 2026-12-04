#!/usr/bin/env python3
"""OpenCode Session CLI wrapper for using OpenCode sessions as subagents.

Pure Python 3 standard library. Talks to OpenCode v2's shared background service
via `opencode api` so every session is immediately visible in OpenCode UI under
its working directory and title.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_OPENCODE_CMD_CACHE: list[str] | None = None


def _resolve_windows_cmd_shim(cmd_path: str) -> list[str] | None:
    """Resolve an npm/bun/scoop .cmd/.bat shim to its underlying native binary or node script.

    Running a .CMD via subprocess.run forces cmd.exe parsing, which mangles `< > & | ^ %VAR%`
    and caps command lines at 8191 chars. Resolving the real executable bypasses cmd.exe entirely.
    """
    try:
        text = Path(cmd_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    dp0 = str(Path(cmd_path).resolve().parent) + os.sep
    expanded = re.sub(r"%~?dp0%", dp0.replace("\\", "\\\\"), text, flags=re.IGNORECASE)
    expanded = re.sub(r"%~dp0", dp0.replace("\\", "\\\\"), expanded, flags=re.IGNORECASE)

    # 1. Direct native .exe target (e.g. "%dp0%\node_modules\@opencode\cli\bin\opencode.exe" %*)
    for m in re.finditer(r'"([^"]+\.exe)"', expanded, flags=re.IGNORECASE):
        candidate = os.path.normpath(m.group(1))
        if Path(candidate).is_file() and Path(candidate).name.lower() != "cmd.exe":
            return [candidate]

    # 2. Node JS shim target (e.g. "%_prog%" "%dp0%\node_modules\...\cli.js" %*)
    for m in re.finditer(r'"([^"]+\.(?:c|m)?js)"', expanded, flags=re.IGNORECASE):
        script = os.path.normpath(m.group(1))
        if Path(script).is_file():
            node = shutil.which("node.exe") or shutil.which("node")
            if node:
                return [node, script]

    return None


def _find_opencode() -> list[str]:
    global _OPENCODE_CMD_CACHE
    if _OPENCODE_CMD_CACHE is not None:
        return _OPENCODE_CMD_CACHE

    if os.name == "nt":
        native = shutil.which("opencode.exe")
        if native:
            _OPENCODE_CMD_CACHE = [native]
            return _OPENCODE_CMD_CACHE

    exe = shutil.which("opencode")
    if not exe:
        _fail("opencode_not_found", "Could not find `opencode` in PATH.")

    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        resolved = _resolve_windows_cmd_shim(exe)
        if resolved:
            _OPENCODE_CMD_CACHE = resolved
            return _OPENCODE_CMD_CACHE

    _OPENCODE_CMD_CACHE = [exe]
    return _OPENCODE_CMD_CACHE


def _fail(code: str, message: str, extra: dict[str, Any] | None = None, exit_code: int = 1) -> None:
    payload: dict[str, Any] = {"status": code, "error": message}
    if extra:
        payload.update(extra)
    _emit(payload)
    sys.exit(exit_code)


def _emit(data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2)
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _run_oc(args: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    cmd = [*_find_opencode(), *args]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def ensure_service() -> str:
    """Ensure OpenCode background service is running and return its URL."""
    res = _run_oc(["service", "status"], timeout=15)
    url = (res.stdout or "").strip()
    if res.returncode == 0 and url.startswith("http"):
        return url
    start = _run_oc(["service", "start"], timeout=30)
    if start.returncode != 0:
        _fail(
            "service_start_failed",
            (start.stderr or start.stdout or "Failed to start opencode service").strip(),
        )
    res = _run_oc(["service", "status"], timeout=15)
    url = (res.stdout or "").strip()
    if not url.startswith("http"):
        _fail("service_unavailable", "OpenCode background service did not report a URL.")
    return url


def api_call(
    operation: str,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: int = 60,
) -> Any:
    args = ["api", operation]
    if params:
        for k, v in params.items():
            args.extend(["--param", f"{k}={v}"])
    if body is not None:
        args.extend(["-d", json.dumps(body, ensure_ascii=False)])
    res = _run_oc(args, timeout=timeout)
    if res.returncode != 0:
        detail = (res.stdout or "").strip() or (res.stderr or "").strip()
        raise RuntimeError(f"opencode api {operation} failed (rc={res.returncode}): {detail}")
    raw = (res.stdout or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def read_prompt_text(prompt: str | None, prompt_file: str | None) -> str:
    if prompt_file:
        if prompt_file == "-":
            text = sys.stdin.read()
        else:
            text = Path(prompt_file).read_text(encoding="utf-8")
    elif prompt == "-":
        text = sys.stdin.read()
    elif prompt is not None:
        text = prompt
    else:
        _fail("missing_prompt", "Provide a prompt string or --prompt-file.")
    text = text.strip()
    if not text:
        _fail("empty_prompt", "Prompt text is empty.")
    return text


def get_enabled_models() -> list[dict[str, Any]]:
    """Return enabled chat models with optional variant lists."""
    res = _run_oc(["models"], timeout=30)
    if res.returncode != 0:
        _fail("models_failed", (res.stderr or res.stdout).strip())
    enabled_ids = [line.strip() for line in res.stdout.splitlines() if "/" in line]

    meta_map: dict[str, dict[str, Any]] = {}
    try:
        raw = api_call("model.list", timeout=30)
        for item in (raw or {}).get("data", []):
            pid = item.get("providerID")
            mid = item.get("id") or item.get("modelID")
            if pid and mid:
                variants = [v.get("id") for v in item.get("variants", []) if isinstance(v, dict) and v.get("id")]
                meta_map[f"{pid}/{mid}"] = {
                    "providerID": pid,
                    "id": mid,
                    "name": item.get("name") or mid,
                    "variants": variants,
                }
    except Exception:
        pass

    models: list[dict[str, Any]] = []
    for full_id in enabled_ids:
        pid, mid = full_id.split("/", 1)
        info = meta_map.get(full_id) or {"providerID": pid, "id": mid, "name": mid, "variants": []}
        models.append(
            {
                "spec": full_id,
                "providerID": info["providerID"],
                "id": info["id"],
                "name": info["name"],
                "variants": info["variants"],
            }
        )
    return models


def resolve_model(spec: str | None) -> dict[str, str] | None:
    """Resolve exact or fuzzy `provider/model#variant` spec against enabled models."""
    if not spec:
        return None
    raw = spec.strip()
    variant: str | None = None
    if "#" in raw:
        raw, variant = raw.split("#", 1)
        raw = raw.strip()
        variant = variant.strip() or None

    models = get_enabled_models()
    low = raw.lower()

    # 1. Exact full spec match (provider/model)
    exact = [m for m in models if m["spec"].lower() == low]
    # 2. Exact model id match (across providers)
    if not exact:
        exact = [m for m in models if m["id"].lower() == low]
    # 3. Substring fuzzy match on spec or display name
    matches = exact or [
        m for m in models if low in m["spec"].lower() or low in m["name"].lower()
    ]

    if len(matches) == 1:
        chosen = matches[0]
        result: dict[str, str] = {"providerID": chosen["providerID"], "id": chosen["id"]}
        if variant:
            result["variant"] = variant
        return result

    if len(matches) == 0:
        _fail(
            "model_not_found",
            f"No enabled OpenCode model matched '{spec}'.",
            {"query": spec, "hint": "Run `models` to inspect available models."},
            exit_code=2,
        )

    _fail(
        "ambiguous_model",
        f"Multiple enabled OpenCode models matched '{spec}'. Ask the user which one to use.",
        {
            "query": spec,
            "candidates": [
                {"spec": m["spec"], "name": m["name"], "variants": m["variants"]}
                for m in matches[:15]
            ],
        },
        exit_code=2,
    )
    return None


def auto_approve_permissions(session_id: str) -> list[str]:
    """Auto-approve any pending permission requests (full auto mode)."""
    approved: list[str] = []
    try:
        res = api_call("session.permission.list", params={"sessionID": session_id}, timeout=15)
        items = (res or {}).get("data", []) if isinstance(res, dict) else []
        for item in items:
            req_id = item.get("id") or item.get("requestID")
            if not req_id:
                continue
            try:
                api_call(
                    "session.permission.reply",
                    params={"sessionID": session_id, "requestID": req_id},
                    body={"decision": "always"},
                    timeout=15,
                )
                approved.append(req_id)
            except Exception:
                pass
    except Exception:
        pass
    return approved


def _extract_assistant_text(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        chunks = [
            c.get("text", "")
            for c in content
            if isinstance(c, dict) and c.get("type") == "text" and c.get("text")
        ]
        return "\n".join(chunks).strip()
    return (msg.get("text") or "").strip()


INTERRUPTED_OUTCOMES = {"interrupted", "aborted", "cancelled"}
COMPACTION_TERMINAL_STATUSES = {"completed", "failed"}
RESTORE_MAX_CHARS = 128_000


def _list_compactions(session_id: str, limit: int = 50) -> list[dict[str, Any]]:
    try:
        raw = api_call(
            "session.message.list",
            params={"sessionID": session_id, "type": "compaction", "limit": str(limit)},
            timeout=20,
        )
        items = (raw or {}).get("data", []) if isinstance(raw, dict) else []
        return [m for m in items if isinstance(m, dict)]
    except Exception:
        return []


def _latest_terminal_compaction(session_id: str) -> tuple[dict[str, Any] | None, int]:
    comps = _list_compactions(session_id)
    terminal = [c for c in comps if c.get("status") in COMPACTION_TERMINAL_STATUSES]
    if not terminal:
        return None, 0
    return terminal[0], len(terminal)


def _summarize_compaction(comp: dict[str, Any], count: int) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": comp.get("id"),
        "count": count,
        "reason": comp.get("reason"),
        "status": comp.get("status"),
    }
    if comp.get("status") == "failed":
        err = _extract_error(comp)
        if err:
            out["error"] = err
    return out


def _latest_user_message_id(session_id: str) -> str | None:
    try:
        raw = api_call(
            "session.message.list",
            params={"sessionID": session_id, "type": "user", "order": "desc", "limit": "1"},
            timeout=20,
        )
        messages = (raw or {}).get("data", []) if isinstance(raw, dict) else []
        if messages and isinstance(messages[0], dict) and messages[0].get("id"):
            return str(messages[0]["id"])
    except Exception:
        pass
    return None


def _collect_user_interventions(session_id: str, baseline_user_id: str | None) -> list[str]:
    """Collect all user messages newer than baseline_user_id (oldest first) via type=user pagination."""
    if not baseline_user_id:
        return []
    interventions: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, str] = {"sessionID": session_id, "type": "user", "limit": "50"}
        if cursor:
            params["cursor"] = cursor
        else:
            params["order"] = "desc"
        try:
            raw = api_call("session.message.list", params=params, timeout=20)
        except Exception:
            break
        batch = (raw or {}).get("data", []) if isinstance(raw, dict) else []
        if not batch:
            break
        found_baseline = False
        for msg in batch:
            if not isinstance(msg, dict):
                continue
            if str(msg.get("id") or "") == baseline_user_id:
                found_baseline = True
                break
            txt = (msg.get("text") or "").strip()
            if txt:
                interventions.append(txt)
        if found_baseline:
            break
        nxt = ((raw or {}).get("cursor") or {}).get("next") if isinstance(raw, dict) else None
        if not nxt:
            break
        cursor = str(nxt)
    interventions.reverse()
    return interventions


def _extract_error(msg: dict[str, Any]) -> dict[str, Any] | None:
    err = msg.get("error")
    finish = msg.get("finish")
    if not err and finish != "error":
        return None
    out: dict[str, Any] = {}
    if msg.get("id"):
        out["message_id"] = msg["id"]
    if isinstance(err, dict):
        for key in ("type", "code", "message"):
            if err.get(key):
                out[key] = err[key]
    elif isinstance(err, str) and err.strip():
        out["message"] = err.strip()
    if finish:
        out["finish"] = finish
    if msg.get("retry"):
        out["retry"] = msg["retry"]
    ts_ms = _max_time_ms(msg.get("time"))
    if ts_ms > 0:
        out["at_ms"] = ts_ms
    return out


def _extract_prompt_tokens(msg: dict[str, Any]) -> int | None:
    tokens = msg.get("tokens")
    if not isinstance(tokens, dict):
        return None
    inp = int(tokens.get("input") or 0)
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    cache_read = int(cache.get("read") or 0)
    total = inp + cache_read
    return total if total > 0 else None


def extract_latest_turn(
    session_id: str,
    baseline_user_id: str | None = None,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Extract the latest turn's assistant text, outcome, error, model, and user interventions."""
    last_message_id: str | None = None
    outcome = None
    last_error: dict[str, Any] | None = None
    last_prompt_tokens: int | None = None
    model_obj = None
    assistant_texts: list[str] = []
    seen_turn_boundary = False
    seen_any_assistant = False

    cursor: str | None = None
    for _ in range(5):
        params: dict[str, str] = {"sessionID": session_id, "limit": "100"}
        if cursor:
            params["cursor"] = cursor
        else:
            params["order"] = "desc"
        raw = api_call("session.message.list", params=params, timeout=30)
        messages = (raw or {}).get("data", []) if isinstance(raw, dict) else []
        if not messages:
            break
        if last_message_id is None and isinstance(messages[0], dict):
            last_message_id = messages[0].get("id")

        done = False
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")
            if mtype == "assistant" and last_prompt_tokens is None:
                last_prompt_tokens = _extract_prompt_tokens(msg)

            if not seen_turn_boundary:
                if mtype == "idle":
                    # Only consider trailing idle events after the latest assistant message;
                    # earlier mid-turn retry failures followed by a successful assistant turn do not fail the turn.
                    if not seen_any_assistant:
                        idle_outcome = msg.get("outcome")
                        idle_err = _extract_error(msg)
                        if idle_err and last_error is None:
                            last_error = idle_err
                        # If multiple idle events land within ms (e.g. failed then succeeded), never mask failed
                        if idle_outcome == "failed" or idle_err:
                            outcome = "failed"
                        elif outcome is None and idle_outcome:
                            outcome = idle_outcome
                    continue
                if mtype == "user":
                    seen_turn_boundary = True
                    if last_prompt_tokens is not None:
                        done = True
                        break
                    continue
                if mtype == "synthetic" and seen_any_assistant:
                    seen_turn_boundary = True
                    if last_prompt_tokens is not None:
                        done = True
                        break
                    continue
                if mtype == "assistant":
                    if model_obj is None and isinstance(msg.get("model"), dict):
                        model_obj = msg.get("model")
                    err = _extract_error(msg)
                    # Only treat error on the newest assistant message of this turn as turn failure
                    if not seen_any_assistant and err:
                        if last_error is None:
                            last_error = err
                        outcome = "failed"
                    seen_any_assistant = True
                    txt = _extract_assistant_text(msg)
                    if txt:
                        assistant_texts.append(txt)
            elif last_prompt_tokens is not None:
                done = True
                break

        if done:
            break
        nxt = ((raw or {}).get("cursor") or {}).get("next") if isinstance(raw, dict) else None
        if not nxt:
            break
        cursor = str(nxt)

    interventions = _collect_user_interventions(session_id, baseline_user_id)
    assistant_texts.reverse()
    summary = "\n\n".join(assistant_texts).strip()
    truncated = False
    if max_chars > 0 and len(summary) > max_chars:
        summary = summary[-max_chars:]
        truncated = True

    return {
        "outcome": outcome,
        "last_error": last_error,
        "last_prompt_tokens": last_prompt_tokens,
        "model": model_obj,
        "last_message_id": last_message_id,
        "response": summary,
        "truncated": truncated,
        "user_interventions": interventions,
    }


def extract_diff_summary(session_id: str, include_patch: bool = False) -> dict[str, Any]:
    try:
        raw = api_call("session.diff", params={"sessionID": session_id}, timeout=30)
        items = (raw or {}).get("data", []) if isinstance(raw, dict) else []
    except Exception:
        return {"files_changed": 0, "files": []}

    files = []
    for item in items:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {
            "path": item.get("file") or item.get("path") or item.get("filename"),
            "additions": item.get("additions"),
            "deletions": item.get("deletions"),
            "status": item.get("status"),
        }
        if include_patch:
            entry["diff"] = item.get("diff") or item.get("patch") or item.get("after")
        files.append({k: v for k, v in entry.items() if v is not None})
    return {"files_changed": len(files), "files": files}


def _session_state(session_data: dict[str, Any]) -> tuple[str, int, int]:
    t = session_data.get("time") or {}
    busy = int(t.get("busy") or 0)
    idle = int(t.get("idle") or 0)
    if busy == 0 and idle == 0:
        return "created", busy, idle
    if idle >= busy:
        return "idle", busy, idle
    return "busy", busy, idle


def _build_heartbeat(session_id: str) -> dict[str, Any]:
    """Build a compact liveness snapshot for a still-running session on wait timeout."""
    now_s = time.time()
    try:
        sraw = api_call("session.get", params={"sessionID": session_id}, timeout=15)
        sdata = (sraw or {}).get("data", {})
        state, _, _ = _session_state(sdata)
        mraw = api_call("session.message.list", params={"sessionID": session_id}, timeout=20)
        messages = (mraw or {}).get("data", []) if isinstance(mraw, dict) else []
    except Exception as exc:
        return {"session_id": session_id, "state": "unknown", "error": str(exc)}

    last_ts_ms = _max_time_ms(sdata.get("time"))
    tool_count = 0
    last_tool: dict[str, Any] | None = None
    for msg in messages:
        last_ts_ms = max(last_ts_ms, _max_time_ms(msg.get("time")))
        if msg.get("type") == "assistant" and isinstance(msg.get("content"), list):
            for part in reversed(msg["content"]):
                if not isinstance(part, dict):
                    continue
                last_ts_ms = max(last_ts_ms, _max_time_ms(part.get("time")))
                if part.get("type") == "tool":
                    tool_count += 1
                    if last_tool is None:
                        last_tool = _summarize_tool_part(part, now_s)

    return {
        "session_id": session_id,
        "state": state,
        "last_activity_age_sec": round(max(0.0, now_s - last_ts_ms / 1000.0), 1) if last_ts_ms > 0 else None,
        "returned_messages": len(messages),
        "total_tool_calls": tool_count,
        "last_tool": last_tool,
    }


def wait_for_sessions(
    session_ids: list[str],
    timeout: int = 1200,
    wait_all: bool = False,
    min_idle_after: dict[str, int] | None = None,
    return_on_interrupt: bool = False,
    poll_interval: float = 3.0,
) -> dict[str, Any]:
    """Poll sessions until any (or all) complete, auto-approving permissions along the way.

    If a user interrupts a running session to steer it in OpenCode UI, wait stays silent
    until the user's follow-up turn finishes and includes `user_interventions` in the result.
    """
    deadline = time.time() + timeout
    min_idle_after = dict(min_idle_after or {})
    baseline_user_ids = {sid: _latest_user_message_id(sid) for sid in session_ids}
    baseline_compaction_ids: dict[str, str | None] = {}
    for sid in session_ids:
        latest_comp, _ = _latest_terminal_compaction(sid)
        baseline_compaction_ids[sid] = str(latest_comp["id"]) if latest_comp and latest_comp.get("id") else None
    finished: dict[str, dict[str, Any]] = {}
    approved_total: dict[str, list[str]] = {sid: [] for sid in session_ids}
    start_time = time.time()

    while True:
        compacted_this_poll: dict[str, dict[str, Any]] = {}
        for sid in session_ids:
            if sid in finished:
                continue

            approved = auto_approve_permissions(sid)
            if approved:
                approved_total[sid].extend(approved)

            raw = api_call("session.get", params={"sessionID": sid}, timeout=20)
            sdata = (raw or {}).get("data", {})
            state, busy, idle = _session_state(sdata)
            prev_idle = min_idle_after.get(sid, 0)

            latest_comp, comp_count = _latest_terminal_compaction(sid)
            latest_comp_id = str(latest_comp["id"]) if latest_comp and latest_comp.get("id") else None
            if latest_comp and latest_comp_id != baseline_compaction_ids.get(sid):
                compacted_this_poll[sid] = {
                    "status": "compacted",
                    "session_id": sid,
                    "state": state,
                    "title": sdata.get("title"),
                    "compaction": _summarize_compaction(latest_comp, comp_count),
                    "hint": (
                        f"Context compacted. To re-inject pre-compaction messages into the subagent "
                        f"without polluting your context, run `restore {sid}` "
                        f"(optional: --user-only, --wait), or call `wait` again to continue without restoring."
                    ),
                }
                continue

            # Avoid returning immediately before the server stamps `busy` after prompt submission
            if prev_idle > 0 and idle <= prev_idle and (time.time() - start_time) < 10:
                continue

            if state == "idle" and (prev_idle == 0 or idle > prev_idle):
                turn = extract_latest_turn(sid, baseline_user_id=baseline_user_ids.get(sid))
                outcomes = {o for o in (turn["outcome"], sdata.get("outcome")) if o}
                if "failed" in outcomes or turn.get("last_error"):
                    outcome = "failed"
                else:
                    outcome = turn["outcome"] or sdata.get("outcome")

                # User interrupted the run to steer it: stay silent and wait for the steered turn
                if outcome in INTERRUPTED_OUTCOMES and not return_on_interrupt:
                    min_idle_after[sid] = idle
                    continue

                diff = extract_diff_summary(sid, include_patch=False)
                model_obj = sdata.get("model") or turn.get("model") or {}
                model_str = (
                    f"{model_obj.get('providerID')}/{model_obj.get('id')}"
                    if model_obj.get("providerID") and model_obj.get("id")
                    else None
                )
                if model_str and model_obj.get("variant"):
                    model_str += f"#{model_obj['variant']}"

                entry: dict[str, Any] = {
                    "session_id": sid,
                    "status": "idle",
                    "outcome": outcome,
                    "title": sdata.get("title"),
                    "dir": (sdata.get("location") or {}).get("directory"),
                    "model": model_str,
                    "last_message_id": turn["last_message_id"],
                    "response": turn["response"],
                    "truncated": turn["truncated"],
                    "diff": diff,
                    "auto_approved_permissions": len(approved_total[sid]),
                }
                if turn.get("last_error"):
                    entry["last_error"] = turn["last_error"]
                if outcome == "failed" and turn.get("last_prompt_tokens") is not None:
                    entry["last_prompt_tokens"] = turn["last_prompt_tokens"]
                if turn["user_interventions"]:
                    entry["user_interventions"] = turn["user_interventions"]
                finished[sid] = entry

        if compacted_this_poll:
            if len(session_ids) == 1:
                return next(iter(compacted_this_poll.values()))
            return {
                "status": "compacted",
                "compacted": list(compacted_this_poll.values()),
                "completed": list(finished.values()),
                "still_running": [
                    s for s in session_ids if s not in finished and s not in compacted_this_poll
                ],
            }

        if wait_all and len(finished) == len(session_ids):
            return {"status": "completed", "sessions": list(finished.values())}
        if not wait_all and finished:
            if len(session_ids) == 1:
                return next(iter(finished.values()))
            return {
                "status": "ready",
                "completed": list(finished.values()),
                "still_running": [s for s in session_ids if s not in finished],
            }

        if time.time() >= deadline:
            still_running = [s for s in session_ids if s not in finished]
            return {
                "status": "timeout",
                "completed": list(finished.values()),
                "still_running": still_running,
                "still_running_status": [_build_heartbeat(s) for s in still_running],
            }

        time.sleep(poll_interval)


# --- Subcommands ---


def cmd_models(args: argparse.Namespace) -> None:
    ensure_service()
    models = get_enabled_models()
    if args.q:
        q = args.q.lower()
        models = [m for m in models if q in m["spec"].lower() or q in m["name"].lower()]
    _emit({"count": len(models), "models": models})


def cmd_start(args: argparse.Namespace) -> None:
    ensure_service()
    prompt_text = read_prompt_text(args.prompt, args.prompt_file)
    target_dir = os.path.abspath(args.dir or os.getcwd())
    model_obj = resolve_model(args.model)

    create_body: dict[str, Any] = {
        "title": args.title,
        "location": {"directory": target_dir},
    }
    if args.agent:
        create_body["agent"] = args.agent
    if model_obj:
        create_body["model"] = model_obj
    created = api_call("session.create", body=create_body, timeout=30)
    sdata = (created or {}).get("data", {})
    sid = sdata.get("id")
    if not sid:
        _fail("create_failed", f"Unexpected session.create response: {created}")

    prompt_body: dict[str, Any] = {"text": prompt_text}

    try:
        api_call("session.prompt", params={"sessionID": sid}, body=prompt_body, timeout=60)
    except Exception:
        # Roll back the empty session so failed starts never leave orphan sessions in OpenCode UI
        try:
            api_call("session.remove", params={"sessionID": sid}, timeout=15)
        except Exception:
            pass
        raise

    if args.wait:
        result = wait_for_sessions([sid], timeout=args.timeout, min_idle_after={sid: 1})
        _emit(result)
        return

    model_str = None
    if model_obj:
        model_str = f"{model_obj['providerID']}/{model_obj['id']}"
        if model_obj.get("variant"):
            model_str += f"#{model_obj['variant']}"

    _emit(
        {
            "status": "started",
            "session_id": sid,
            "title": sdata.get("title"),
            "dir": (sdata.get("location") or {}).get("directory") or target_dir,
            "model": model_str or "default",
            "agent": args.agent or "default",
        }
    )


def cmd_send(args: argparse.Namespace) -> None:
    ensure_service()
    prompt_text = read_prompt_text(args.prompt, args.prompt_file)
    model_obj = resolve_model(args.model)

    if args.interrupt:
        try:
            api_call("session.interrupt", params={"sessionID": args.session_id}, timeout=20)
            time.sleep(0.5)
        except Exception:
            pass

    prev = api_call("session.get", params={"sessionID": args.session_id}, timeout=20)
    prev_idle = int(((prev or {}).get("data", {}).get("time") or {}).get("idle") or 0)

    if args.agent:
        api_call("session.switchAgent", params={"sessionID": args.session_id}, body={"agent": args.agent}, timeout=20)
    if model_obj:
        api_call("session.switchModel", params={"sessionID": args.session_id}, body={"model": model_obj}, timeout=20)

    prompt_body: dict[str, Any] = {"text": prompt_text}

    api_call("session.prompt", params={"sessionID": args.session_id}, body=prompt_body, timeout=60)

    if args.wait:
        result = wait_for_sessions(
            [args.session_id],
            timeout=args.timeout,
            min_idle_after={args.session_id: max(prev_idle, 1)},
        )
        _emit(result)
        return

    _emit({"status": "sent", "session_id": args.session_id, "interrupted": bool(args.interrupt)})


def cmd_wait(args: argparse.Namespace) -> None:
    ensure_service()
    result = wait_for_sessions(
        args.session_ids,
        timeout=args.timeout,
        wait_all=args.all,
        return_on_interrupt=args.return_on_interrupt,
    )
    _emit(result)


def _max_time_ms(t: Any) -> int:
    if not isinstance(t, dict):
        return 0
    best = 0
    for v in t.values():
        if isinstance(v, (int, float)) and v > best:
            best = int(v)
    return best


def _summarize_tool_part(part: dict[str, Any], now_s: float) -> dict[str, Any]:
    state = part.get("state") if isinstance(part.get("state"), dict) else {}
    inp = state.get("input") if isinstance(state.get("input"), dict) else {}
    target = None
    for key in ("command", "filePath", "file_path", "path", "pattern", "query", "url", "description", "prompt"):
        val = inp.get(key)
        if isinstance(val, str) and val.strip():
            target = val.strip().replace("\r\n", " ").replace("\n", " ")
            break
    if target is None and inp:
        try:
            target = json.dumps(inp, ensure_ascii=False)
        except Exception:
            target = str(inp)
    if target and len(target) > 120:
        target = target[:117] + "..."

    ts_ms = _max_time_ms(part.get("time"))
    entry: dict[str, Any] = {
        "name": part.get("name") or "unknown",
        "status": state.get("status") or "unknown",
    }
    if target:
        entry["target"] = target
    if ts_ms > 0:
        entry["age_sec"] = round(max(0.0, now_s - ts_ms / 1000.0), 1)
    return entry


def cmd_inspect(args: argparse.Namespace) -> None:
    ensure_service()
    now_s = time.time()
    sraw = api_call("session.get", params={"sessionID": args.session_id}, timeout=20)
    sdata = (sraw or {}).get("data", {})
    state, _, _ = _session_state(sdata)

    since_id = args.since
    max_pages = 10 if since_id else (5 if args.tail > 0 else 1)
    messages: list[dict[str, Any]] = []
    has_more_messages = False
    last_message_id = None

    last_ts_ms = _max_time_ms(sdata.get("time"))
    fallback_model = None
    tool_calls_newest_first: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    since_found = False
    new_message_count = 0
    last_error: dict[str, Any] | None = None
    last_prompt_tokens: int | None = None
    in_latest_turn = True
    seen_assistant_in_latest_turn = False
    latest_turn_failed = False

    cursor: str | None = None
    for page_idx in range(max_pages):
        params: dict[str, str] = {"sessionID": args.session_id, "limit": "100"}
        if cursor:
            params["cursor"] = cursor
        else:
            params["order"] = "desc"
        mraw = api_call("session.message.list", params=params, timeout=30)
        batch = (mraw or {}).get("data", []) if isinstance(mraw, dict) else []
        raw_cursor = (mraw or {}).get("cursor") if isinstance(mraw, dict) else None
        nxt = raw_cursor.get("next") if isinstance(raw_cursor, dict) else None
        has_more_messages = bool(nxt)
        if not batch:
            break
        if last_message_id is None and isinstance(batch[0], dict):
            last_message_id = batch[0].get("id")
        messages.extend(m for m in batch if isinstance(m, dict))

        for msg in batch:
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "assistant" and last_prompt_tokens is None:
                last_prompt_tokens = _extract_prompt_tokens(msg)

            if since_id and msg.get("id") == since_id:
                since_found = True
                break
            if since_id:
                new_message_count += 1

            last_ts_ms = max(last_ts_ms, _max_time_ms(msg.get("time")))
            mtype = msg.get("type")
            if mtype == "idle":
                if in_latest_turn and not seen_assistant_in_latest_turn:
                    idle_err = _extract_error(msg)
                    if idle_err and last_error is None:
                        last_error = idle_err
                    if msg.get("outcome") == "failed" or idle_err:
                        latest_turn_failed = True
            elif mtype == "user":
                in_latest_turn = False
                if since_id or (args.tail > 0 and len(turns) < args.tail):
                    turns.append({"role": "user", "text": (msg.get("text") or "").strip()})
            elif mtype == "assistant":
                if fallback_model is None and isinstance(msg.get("model"), dict):
                    fallback_model = msg.get("model")
                err = _extract_error(msg)
                if in_latest_turn and not seen_assistant_in_latest_turn and err:
                    if last_error is None:
                        last_error = err
                    latest_turn_failed = True
                if in_latest_turn:
                    seen_assistant_in_latest_turn = True

                content = msg.get("content")
                if isinstance(content, list):
                    # Parts inside one assistant message are chronological; iterate reversed for newest-first
                    for part in reversed(content):
                        if not isinstance(part, dict):
                            continue
                        last_ts_ms = max(last_ts_ms, _max_time_ms(part.get("time")))
                        if part.get("type") == "tool":
                            tool_calls_newest_first.append(_summarize_tool_part(part, now_s))
                if since_id or (args.tail > 0 and len(turns) < args.tail):
                    txt = _extract_assistant_text(msg)
                    if txt:
                        entry_msg: dict[str, Any] = {"role": "assistant", "text": txt}
                        if err:
                            entry_msg["error"] = err
                        turns.append(entry_msg)
                    elif err:
                        turns.append({"role": "assistant", "error": err})

        if since_found:
            break
        if not since_id and args.tail > 0 and len(turns) >= args.tail and last_prompt_tokens is not None:
            break
        if not nxt:
            break
        cursor = str(nxt)

    # If --since broke out before finding a successful assistant message with tokens, scan the rest for context size
    if last_prompt_tokens is None:
        for msg in messages:
            if msg.get("type") == "assistant":
                last_prompt_tokens = _extract_prompt_tokens(msg)
                if last_prompt_tokens is not None:
                    break

    model_obj = sdata.get("model") or fallback_model or {}
    model_str = (
        f"{model_obj.get('providerID')}/{model_obj.get('id')}"
        if model_obj.get("providerID") and model_obj.get("id")
        else None
    )
    if model_str and model_obj.get("variant"):
        model_str += f"#{model_obj['variant']}"

    outcome = "failed" if latest_turn_failed else sdata.get("outcome")

    out: dict[str, Any] = {
        "session_id": args.session_id,
        "title": sdata.get("title"),
        "dir": (sdata.get("location") or {}).get("directory"),
        "state": state,
        "outcome": outcome,
        "model": model_str,
        "agent": sdata.get("agent"),
        "last_message_id": last_message_id,
        "last_activity_age_sec": round(max(0.0, now_s - last_ts_ms / 1000.0), 1) if last_ts_ms > 0 else None,
        "last_prompt_tokens": last_prompt_tokens,
        "returned_messages": len(messages),
        "has_more_messages": has_more_messages,
        "total_tool_calls": len(tool_calls_newest_first),
        "last_tool": tool_calls_newest_first[0] if tool_calls_newest_first else None,
    }
    if last_error:
        out["last_error"] = last_error

    latest_comp, comp_count = _latest_terminal_compaction(args.session_id)
    if latest_comp and comp_count > 0:
        out["compaction"] = _summarize_compaction(latest_comp, comp_count)

    if args.tools > 0:
        out["recent_tools"] = list(reversed(tool_calls_newest_first[: args.tools]))

    if since_id:
        out["since"] = since_id
        out["since_found"] = since_found
        out["new_messages"] = new_message_count
        turns.reverse()
        out["messages"] = turns
    elif args.tail > 0:
        turns.reverse()
        out["messages"] = turns

    if args.diff:
        out["diff"] = extract_diff_summary(args.session_id, include_patch=args.full)
    else:
        out["diff"] = extract_diff_summary(args.session_id, include_patch=False)

    _emit(out)


def cmd_list(args: argparse.Namespace) -> None:
    ensure_service()
    raw = api_call("session.list", timeout=30)
    items = (raw or {}).get("data", []) if isinstance(raw, dict) else []
    target_dir = os.path.normcase(os.path.abspath(args.dir)) if args.dir else None

    sessions = []
    for s in items:
        sdir = (s.get("location") or {}).get("directory") or ""
        if target_dir and os.path.normcase(os.path.abspath(sdir)) != target_dir:
            continue
        state, _, _ = _session_state(s)
        model_obj = s.get("model") or {}
        model_str = (
            f"{model_obj.get('providerID')}/{model_obj.get('id')}"
            if model_obj.get("providerID") and model_obj.get("id")
            else None
        )
        sessions.append(
            {
                "session_id": s.get("id"),
                "title": s.get("title"),
                "dir": sdir,
                "state": state,
                "outcome": s.get("outcome"),
                "model": model_str,
            }
        )
        if len(sessions) >= args.limit:
            break

    _emit({"count": len(sessions), "sessions": sessions})


def _extract_pre_compaction_messages(
    session_id: str,
    latest_comp_id: str,
    prev_comp_id: str | None,
    user_only: bool = False,
) -> tuple[list[dict[str, str]], bool]:
    """Fetch initial user prompt + messages between prev_comp_id and latest_comp_id (oldest first).

    Returns (items, multi_compaction_gap).
    Each item has keys: id, role ('user' | 'assistant'), text, is_initial (optional).
    """
    first_user_entry: dict[str, str] | None = None
    try:
        first_raw = api_call(
            "session.message.list",
            params={"sessionID": session_id, "type": "user", "order": "asc", "limit": "1"},
            timeout=20,
        )
        first_items = (first_raw or {}).get("data", []) if isinstance(first_raw, dict) else []
        if first_items and isinstance(first_items[0], dict):
            ftext = (first_items[0].get("text") or "").strip()
            fid = str(first_items[0].get("id") or "")
            if ftext and fid:
                first_user_entry = {"id": fid, "role": "user", "text": ftext}
    except Exception:
        pass

    epoch_newest_first: list[dict[str, str]] = []
    seen_latest_comp = False
    cursor: str | None = None

    while True:
        params: dict[str, str] = {"sessionID": session_id, "limit": "100"}
        if cursor:
            params["cursor"] = cursor
        else:
            params["order"] = "desc"
        raw = api_call("session.message.list", params=params, timeout=30)
        batch = (raw or {}).get("data", []) if isinstance(raw, dict) else []
        if not batch:
            break

        stop = False
        for msg in batch:
            if not isinstance(msg, dict):
                continue
            mid = str(msg.get("id") or "")
            if not seen_latest_comp:
                if mid == latest_comp_id:
                    seen_latest_comp = True
                continue
            if prev_comp_id and mid == prev_comp_id:
                stop = True
                break

            mtype = msg.get("type")
            if mtype == "user":
                txt = (msg.get("text") or "").strip()
                if txt:
                    epoch_newest_first.append({"id": mid, "role": "user", "text": txt})
            elif mtype == "assistant" and not user_only:
                txt = _extract_assistant_text(msg)
                if txt:
                    epoch_newest_first.append({"id": mid, "role": "assistant", "text": txt})

        if stop:
            break
        nxt = ((raw or {}).get("cursor") or {}).get("next") if isinstance(raw, dict) else None
        if not nxt:
            break
        cursor = str(nxt)

    epoch_chrono = list(reversed(epoch_newest_first))
    multi_compaction_gap = False
    if first_user_entry:
        epoch_ids = {item["id"] for item in epoch_chrono}
        if first_user_entry["id"] not in epoch_ids:
            first_user_entry["is_initial"] = "1"
            epoch_chrono.insert(0, first_user_entry)
            multi_compaction_gap = True

    return epoch_chrono, multi_compaction_gap


def _build_restore_payload(
    items: list[dict[str, str]],
    compaction_count: int,
    multi_compaction_gap: bool,
    user_only: bool,
    max_chars: int = RESTORE_MAX_CHARS,
) -> tuple[str, int, bool, int]:
    """Format restored messages with explicit context notes under max_chars budget.

    Always preserves the first message (initial task prompt) and keeps the most recent
    pre-compaction messages within the budget.
    Returns (payload_text, kept_count, truncated, dropped_count).
    """
    if not items:
        return "", 0, False, 0

    def _fmt(item: dict[str, str], idx: int) -> str:
        if item.get("is_initial") or (idx == 0 and item["role"] == "user"):
            label = "[Initial User Prompt]"
        elif item["role"] == "user":
            label = "[User]"
        else:
            label = "[Assistant]"
        return f"{label}\n{item['text']}"

    formatted = [_fmt(item, i) for i, item in enumerate(items)]
    sep = "\n\n---\n\n"
    header_reserve = 500
    body_budget = max(1000, max_chars - header_reserve)

    first_block = formatted[0]
    rest_blocks = formatted[1:]
    truncated = False
    dropped = 0

    if len(first_block) > body_budget:
        first_block = first_block[: body_budget - 32] + "\n...[truncated due to length limit]"
        kept_blocks = [first_block]
        dropped = len(rest_blocks)
        truncated = True
    else:
        used = len(first_block)
        kept_rest_rev: list[str] = []
        for i, blk in enumerate(reversed(rest_blocks)):
            needed = len(sep) + len(blk)
            if used + needed <= body_budget:
                kept_rest_rev.append(blk)
                used += needed
            else:
                truncated = True
                dropped = len(rest_blocks) - i
                break
        kept_rest = list(reversed(kept_rest_rev))
        kept_blocks = [first_block, *kept_rest]

    notes = [
        f"Context recovery notice: This session has undergone {compaction_count} context compaction(s).",
        (
            "Below are re-injected pre-compaction user messages only (assistant replies, tool outputs, and reasoning omitted)."
            if user_only
            else "Below are re-injected pre-compaction plain-text messages (tool outputs and reasoning omitted)."
        ),
    ]
    if multi_compaction_gap:
        notes.append(
            "Because multiple compactions occurred, only the initial task prompt and messages since the previous compaction are included; earlier intermediate turns were omitted."
        )
    if truncated:
        notes.append(
            f"Excerpt notice: {dropped} earlier message(s) were omitted due to the {max_chars}-char limit; only the initial prompt and the most recent pre-compaction messages are shown."
        )

    header = "\n".join(notes)
    payload = f"{header}\n\n{sep.join(kept_blocks)}"
    return payload, len(kept_blocks), truncated, dropped


def cmd_restore(args: argparse.Namespace) -> None:
    ensure_service()
    comps = _list_compactions(args.session_id)
    completed = [c for c in comps if c.get("status") == "completed"]
    if not completed:
        _fail(
            "no_compaction",
            f"No completed compaction found for session '{args.session_id}'.",
            {"session_id": args.session_id},
        )

    latest_comp = completed[0]
    prev_comp = completed[1] if len(completed) > 1 else None
    latest_comp_id = str(latest_comp.get("id") or "")
    prev_comp_id = str(prev_comp.get("id") or "") if prev_comp else None
    compaction_count = len(completed)

    items, multi_compaction_gap = _extract_pre_compaction_messages(
        args.session_id,
        latest_comp_id=latest_comp_id,
        prev_comp_id=prev_comp_id,
        user_only=bool(args.user_only),
    )
    if not items:
        _fail(
            "nothing_to_restore",
            f"No pre-compaction text messages found before compaction '{latest_comp_id}'.",
            {"session_id": args.session_id, "compaction_id": latest_comp_id},
        )

    payload_text, kept_count, truncated, dropped = _build_restore_payload(
        items,
        compaction_count=compaction_count,
        multi_compaction_gap=multi_compaction_gap,
        user_only=bool(args.user_only),
        max_chars=RESTORE_MAX_CHARS,
    )

    prev = api_call("session.get", params={"sessionID": args.session_id}, timeout=20)
    prev_idle = int(((prev or {}).get("data", {}).get("time") or {}).get("idle") or 0)

    desc = f"[restored] {kept_count} pre-compaction message(s) (compaction #{compaction_count})"
    if truncated:
        desc += ", excerpted"

    api_call(
        "session.synthetic",
        params={"sessionID": args.session_id},
        body={
            "text": payload_text,
            "description": desc,
            "delivery": "steer",
            "resume": True,
        },
        timeout=60,
    )

    if args.wait:
        result = wait_for_sessions(
            [args.session_id],
            timeout=args.timeout,
            min_idle_after={args.session_id: max(prev_idle, 1)},
        )
        _emit(result)
        return

    out: dict[str, Any] = {
        "status": "restored",
        "session_id": args.session_id,
        "compaction_id": latest_comp_id,
        "compaction_count": compaction_count,
        "restored_messages": kept_count,
        "chars": len(payload_text),
        "truncated": truncated,
    }
    if dropped > 0:
        out["dropped_messages"] = dropped
    _emit(out)


def cmd_abort(args: argparse.Namespace) -> None:
    ensure_service()
    api_call("session.interrupt", params={"sessionID": args.session_id}, timeout=20)
    _emit({"status": "aborted", "session_id": args.session_id})


def cmd_delete(args: argparse.Namespace) -> None:
    ensure_service()
    api_call("session.remove", params={"sessionID": args.session_id}, timeout=20)
    _emit({"status": "deleted", "session_id": args.session_id})


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="oc_session.py",
        description="Control OpenCode sessions as stateful subagents.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_models = sub.add_parser("models", help="List enabled OpenCode models.")
    p_models.add_argument("--q", help="Filter models by substring.")
    p_models.set_defaults(func=cmd_models)

    p_start = sub.add_parser("start", help="Create a named session in a directory and send the initial prompt.")
    p_start.add_argument("prompt", nargs="?", help="Prompt text, or '-' for stdin.")
    p_start.add_argument("--prompt-file", help="Read prompt text from file path (or '-' for stdin).")
    p_start.add_argument("--title", required=True, help="Clear, descriptive session title.")
    p_start.add_argument("--dir", help="Working directory for the session (defaults to cwd).")
    p_start.add_argument("--model", help="Optional exact or fuzzy model spec (provider/model[#variant]).")
    p_start.add_argument("--agent", help="Optional OpenCode agent name (e.g. build, plan).")
    p_start.add_argument("--wait", action="store_true", help="Wait until the turn finishes.")
    p_start.add_argument("--timeout", type=int, default=1200, help="Wait timeout in seconds (default 1200).")
    p_start.set_defaults(func=cmd_start)

    p_send = sub.add_parser("send", help="Send a follow-up message (optionally switching model or interrupting).")
    p_send.add_argument("session_id", help="Target session ID.")
    p_send.add_argument("prompt", nargs="?", help="Message text, or '-' for stdin.")
    p_send.add_argument("--prompt-file", help="Read message text from file path (or '-' for stdin).")
    p_send.add_argument("--model", help="Optional exact or fuzzy model spec to switch model for this turn.")
    p_send.add_argument("--agent", help="Optional agent name.")
    p_send.add_argument("--interrupt", action="store_true", help="Interrupt active turn before sending.")
    p_send.add_argument("--wait", action="store_true", help="Wait until the turn finishes.")
    p_send.add_argument("--timeout", type=int, default=1200, help="Wait timeout in seconds (default 1200).")
    p_send.set_defaults(func=cmd_send)

    p_wait = sub.add_parser("wait", help="Block until any (or --all) sessions finish; ideal for background shells.")
    p_wait.add_argument("session_ids", nargs="+", help="One or more session IDs.")
    p_wait.add_argument("--all", action="store_true", help="Wait for all listed sessions instead of the first.")
    p_wait.add_argument("--timeout", type=int, default=1200, help="Timeout in seconds (default 1200).")
    p_wait.add_argument(
        "--return-on-interrupt",
        action="store_true",
        help="Return immediately if a session is interrupted instead of waiting for user takeover to finish.",
    )
    p_wait.set_defaults(func=cmd_wait)

    p_inspect = sub.add_parser("inspect", help="Inspect session state, activity heartbeat, recent tools, messages, and code diff.")
    p_inspect.add_argument("session_id", help="Target session ID.")
    p_inspect.add_argument("--tail", type=int, default=4, help="Number of recent text messages to include (default 4).")
    p_inspect.add_argument("--since", help="Only return messages and tool calls newer than this message ID (incremental sync).")
    p_inspect.add_argument("--tools", type=int, default=0, help="Number of recent tool calls to include (default 0; pass e.g. 5 when investigating a hang).")
    p_inspect.add_argument("--diff", action="store_true", help="Include diff summary.")
    p_inspect.add_argument("--full", action="store_true", help="Include full patch content with --diff.")
    p_inspect.set_defaults(func=cmd_inspect)

    p_list = sub.add_parser("list", help="List recent OpenCode sessions.")
    p_list.add_argument("--dir", help="Filter sessions by working directory.")
    p_list.add_argument("--limit", type=int, default=15, help="Max sessions to return (default 15).")
    p_list.set_defaults(func=cmd_list)

    p_restore = sub.add_parser(
        "restore",
        help="Re-inject pre-compaction messages into a compacted session without loading them into the caller's context.",
    )
    p_restore.add_argument("session_id", help="Target session ID.")
    p_restore.add_argument(
        "--user-only",
        action="store_true",
        help="Only restore user messages (omit assistant replies).",
    )
    p_restore.add_argument("--wait", action="store_true", help="Wait until the turn finishes after restoring.")
    p_restore.add_argument("--timeout", type=int, default=1200, help="Wait timeout in seconds (default 1200).")
    p_restore.set_defaults(func=cmd_restore)

    p_abort = sub.add_parser("abort", help="Interrupt a running session.")
    p_abort.add_argument("session_id", help="Target session ID.")
    p_abort.set_defaults(func=cmd_abort)

    p_delete = sub.add_parser("delete", help="Delete a session.")
    p_delete.add_argument("session_id", help="Target session ID.")
    p_delete.set_defaults(func=cmd_delete)

    return p


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = build_parser()
    # Allow flags and positional args in any order inside subcommands (e.g. `send <id> --wait "msg"`)
    argv = sys.argv[1:]
    subparsers_action = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    if argv and argv[0] in subparsers_action.choices:
        sub_parser = subparsers_action.choices[argv[0]]
        args = sub_parser.parse_intermixed_args(argv[1:])
    else:
        args = parser.parse_args(argv)
    try:
        args.func(args)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        _fail("error", str(exc))


if __name__ == "__main__":
    main()
