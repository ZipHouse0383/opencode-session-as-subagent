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


def _latest_user_message_id(session_id: str) -> str | None:
    try:
        raw = api_call("session.message.list", params={"sessionID": session_id}, timeout=20)
        messages = (raw or {}).get("data", []) if isinstance(raw, dict) else []
        for msg in messages:
            if msg.get("type") == "user" and msg.get("id"):
                return str(msg["id"])
    except Exception:
        pass
    return None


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
    raw = api_call("session.message.list", params={"sessionID": session_id}, timeout=30)
    messages = (raw or {}).get("data", []) if isinstance(raw, dict) else []
    # OpenCode v2 returns newest-first
    last_message_id = messages[0].get("id") if messages and isinstance(messages[0], dict) else None
    outcome = None
    last_error: dict[str, Any] | None = None
    last_prompt_tokens: int | None = None
    model_obj = None
    assistant_texts: list[str] = []
    seen_latest_user = False
    seen_any_assistant = False
    interventions: list[str] = []

    for msg in messages:
        mtype = msg.get("type")
        if mtype == "assistant" and last_prompt_tokens is None:
            last_prompt_tokens = _extract_prompt_tokens(msg)

        if not seen_latest_user:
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
                seen_latest_user = True
                if baseline_user_id and msg.get("id") != baseline_user_id:
                    txt = (msg.get("text") or "").strip()
                    if txt:
                        interventions.append(txt)
                else:
                    if last_prompt_tokens is not None:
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
        else:
            if mtype == "user" and baseline_user_id:
                if msg.get("id") == baseline_user_id:
                    baseline_user_id = None
                    if last_prompt_tokens is not None:
                        break
                    continue
                txt = (msg.get("text") or "").strip()
                if txt:
                    interventions.append(txt)
            elif not baseline_user_id and last_prompt_tokens is not None:
                break

    assistant_texts.reverse()
    interventions.reverse()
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
    finished: dict[str, dict[str, Any]] = {}
    approved_total: dict[str, list[str]] = {sid: [] for sid in session_ids}
    start_time = time.time()

    while True:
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
    created = api_call("session.create", body=create_body, timeout=30)
    sdata = (created or {}).get("data", {})
    sid = sdata.get("id")
    if not sid:
        _fail("create_failed", f"Unexpected session.create response: {created}")

    prompt_body: dict[str, Any] = {"text": prompt_text}
    if args.agent:
        prompt_body["agent"] = args.agent
    if model_obj:
        prompt_body["model"] = model_obj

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

    prompt_body: dict[str, Any] = {"text": prompt_text}
    if args.agent:
        prompt_body["agent"] = args.agent
    if model_obj:
        prompt_body["model"] = model_obj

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

    mraw = api_call("session.message.list", params={"sessionID": args.session_id}, timeout=30)
    messages = (mraw or {}).get("data", []) if isinstance(mraw, dict) else []
    cursor = (mraw or {}).get("cursor") if isinstance(mraw, dict) else None
    has_more_messages = bool(isinstance(cursor, dict) and cursor.get("next"))
    last_message_id = messages[0].get("id") if messages and isinstance(messages[0], dict) else None

    last_ts_ms = _max_time_ms(sdata.get("time"))
    fallback_model = None
    tool_calls_newest_first: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    since_id = args.since
    since_found = False
    new_message_count = 0
    last_error: dict[str, Any] | None = None
    last_prompt_tokens: int | None = None
    in_latest_turn = True
    seen_assistant_in_latest_turn = False
    latest_turn_failed = False

    for msg in messages:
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

    p_abort = sub.add_parser("abort", help="Interrupt a running session.")
    p_abort.add_argument("session_id", help="Target session ID.")
    p_abort.set_defaults(func=cmd_abort)

    p_delete = sub.add_parser("delete", help="Delete a session.")
    p_delete.add_argument("session_id", help="Target session ID.")
    p_delete.set_defaults(func=cmd_delete)

    return p


def main() -> None:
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
