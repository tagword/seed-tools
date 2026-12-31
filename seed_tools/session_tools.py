"""会话间消息工具 — session_list / session_message / session_status / session_cancel.

语义对齐 ``call_agent``（同步取结果），但目标从 agent 降为同一 agent 的
``(project_id, session_id)`` 会话：复用目标会话已有上下文，结果在目标会话
中可见（WS 流式 / 运行中 / 可停止）。

实现由宿主通过 ``seed.integrations.session_bus`` 注入（seed 不反向依赖
宿主）。工具只做参数透传 + 身份/可用性检查，返回 JSON 字符串。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from seed.core.models import Tool

logger = logging.getLogger(__name__)


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _rejected(error: str, **extra: Any) -> str:
    out: dict[str, Any] = {"status": "rejected", "error": error}
    out.update(extra)
    return _dumps(out)


def _caller_or_error():
    from seed.core.agent_context import get_active_chat_ctx

    return get_active_chat_ctx()


def _bus_or_error():
    from seed.integrations.session_bus import get_session_bus

    return get_session_bus()


# ── session_list ──


async def session_list(
    project_id: str = "",
    query: str = "",
    limit: int = 30,
    include_archived: bool = False,
) -> str:
    caller = _caller_or_error()
    if not caller:
        return _rejected("no_active_chat_ctx")
    bus = _bus_or_error()
    if bus is None:
        return _rejected("session_bus_unavailable")
    try:
        res = bus.list_sessions(
            caller=caller,
            project_id=str(project_id or ""),
            query=str(query or ""),
            limit=int(limit or 30),
            include_archived=bool(include_archived),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_list failed")
        return _rejected(f"session_list_failed: {exc}")
    return _dumps(res if isinstance(res, dict) else {"sessions": res})


session_list_def = Tool(
    name="session_list",
    description=(
        "List chat sessions (read-only) — across all projects or one project. "
        "Use it to find the session_id/session titles before calling session_message. "
        "Entries include project_id, project_name, session_id, title, updated_at, "
        "message_count, busy (currently running), preview. Cheap: does not load history."
    ),
    parameters={
        "project_id": {
            "type": "string",
            "required": False,
            "description": "Filter by project id; empty = all projects (incl. unassigned); '__unassigned__' = unassigned only",
        },
        "query": {
            "type": "string",
            "required": False,
            "description": "Substring filter on title/preview",
        },
        "limit": {
            "type": "integer",
            "required": False,
            "description": "Max rows (default 30, max 100)",
        },
        "include_archived": {
            "type": "boolean",
            "required": False,
            "description": "Include archived sessions (default false)",
        },
    },
    returns="JSON: {sessions:[{project_id, project_name, session_id, title, updated_at, message_count, busy, preview, context_pct, archived}], total}",
    category="session",
)


# ── project_create ──


async def project_create(name: str, path: str = "") -> str:
    caller = _caller_or_error()
    if not caller:
        return _rejected("no_active_chat_ctx")
    bus = _bus_or_error()
    if bus is None:
        return _rejected("session_bus_unavailable")
    try:
        res = bus.create_project(
            caller=caller,
            name=str(name or ""),
            path=str(path or ""),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("project_create failed")
        return _dumps({"status": "error", "error": f"project_create_failed: {exc}"})
    return _dumps(res if isinstance(res, dict) else {"status": "error", "error": "bad_bus_result"})


project_create_def = Tool(
    name="project_create",
    description=(
        "Create a new project (owned by this agent) and return its project_id, so a new "
        "session can be created in it (session_create) and messaged (session_message). "
        "Use it when the work belongs to a project that does not exist yet. "
        "Call session_list first (it returns project_id/project_name for each session) "
        "so you reuse an existing project instead of creating duplicates."
    ),
    parameters={
        "name": {
            "type": "string",
            "required": True,
            "description": "Project display name (non-empty, <=120 chars)",
        },
        "path": {
            "type": "string",
            "required": False,
            "description": "Optional workspace directory path; empty = per-project default workspace",
        },
    },
    returns="JSON: {status:'ok', project:{id, name, path, created_at, updated_at}} | {status:'rejected', error}",
    category="session",
)


# ── session_create ──


async def session_create(project_id: str = "", title: str = "") -> str:
    caller = _caller_or_error()
    if not caller:
        return _rejected("no_active_chat_ctx")
    bus = _bus_or_error()
    if bus is None:
        return _rejected("session_bus_unavailable")
    try:
        res = bus.create_session(
            caller=caller,
            project_id=str(project_id or ""),
            title=str(title or ""),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_create failed")
        return _dumps({"status": "error", "error": f"session_create_failed: {exc}"})
    return _dumps(res if isinstance(res, dict) else {"status": "error", "error": "bad_bus_result"})


session_create_def = Tool(
    name="session_create",
    description=(
        "Create a new empty chat session (same agent) and return its session_id, so it can "
        "be targeted by session_message. project_id: '' = same project as the caller "
        "(or unassigned if the caller is unassigned); '__unassigned__' = explicitly "
        "unassigned; otherwise an existing project id (see project_create / session_list). "
        "The new session shows up in session_list under that project."
    ),
    parameters={
        "project_id": {
            "type": "string",
            "required": False,
            "description": "Target project id; '' = caller's project; '__unassigned__' = unassigned",
        },
        "title": {
            "type": "string",
            "required": False,
            "description": "Optional display title for the session (<=80 chars)",
        },
    },
    returns="JSON: {status:'ok', session_id, project_id, project_name, title, agent_id} | {status:'rejected', error}",
    category="session",
)


# ── session_message ──


async def session_message(
    project_id: str,
    session_id: str,
    message: str,
    wait_seconds: int = 60,
    max_tool_rounds: int = 12,
    on_timeout: str = "keep",
    busy_policy: str = "reject",
    idempotency_key: str = "",
    result_contract: str = "default",
) -> str:
    caller = _caller_or_error()
    if not caller:
        return _rejected("no_active_chat_ctx")
    bus = _bus_or_error()
    if bus is None:
        return _rejected("session_bus_unavailable")
    try:
        res = await bus.call(
            caller=caller,
            project_id=str(project_id or ""),
            session_id=str(session_id or ""),
            message=str(message or ""),
            wait_seconds=int(wait_seconds),
            max_tool_rounds=int(max_tool_rounds),
            on_timeout=str(on_timeout or "keep").strip().lower(),
            busy_policy=str(busy_policy or "reject").strip().lower(),
            idempotency_key=str(idempotency_key or ""),
            result_contract=str(result_contract or "default"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_message failed")
        return _dumps({"status": "error", "error": str(exc)})
    return _dumps(res if isinstance(res, dict) else {"status": "error", "error": "bad_bus_result"})


session_message_def = Tool(
    name="session_message",
    description=(
        "Send a message to ANOTHER chat session of this agent (same agent_id, "
        "identified by project_id + session_id) and WAIT for its turn to finish. "
        "The target session reuses its own history/context, is visible in the UI "
        "(streaming, running state) and can be cancelled. "
        "Returns JSON with status (done|error|timeout|cancelled|busy|rejected), "
        "reply (target's final answer, <=8000 chars), error, tools_used, rounds, "
        "usage (tokens), duration_ms, incomplete flag, and call_id. "
        "With result_contract='default' the target is asked to end its reply with a "
        "```json block {files_changed, verified, artifacts, unfinished}; it is parsed "
        "back into `structured` (+ contract_ok / contract_error). "
        "Pass idempotency_key to make retries safe: the same key never runs the target "
        "twice — it re-waits/returns the existing call (idempotent_replay=true). "
        "If status=timeout, the call_id can be passed to session_status to keep "
        "waiting / fetch the result later, or to session_cancel to stop it. "
        "Use it only when the target's existing context matters; for a fresh "
        "context-free task prefer call_agent/dispatch."
    ),
    parameters={
        "project_id": {
            "type": "string",
            "required": True,
            "description": "Target project id; '' or '__unassigned__' = unassigned sessions",
        },
        "session_id": {
            "type": "string",
            "required": True,
            "description": "Target session id (from session_list)",
        },
        "message": {
            "type": "string",
            "required": True,
            "description": "Request for the target session (<=8000 chars)",
        },
        "wait_seconds": {
            "type": "integer",
            "required": False,
            "description": "Max seconds to wait (default 60, 0..600); 0 = fire-and-return call_id",
        },
        "max_tool_rounds": {
            "type": "integer",
            "required": False,
            "description": "Tool-round budget for the target turn (default 12, 1..32)",
        },
        "on_timeout": {
            "type": "string",
            "required": False,
            "description": "'keep' (default) let target keep running in background, or 'cancel'",
        },
        "busy_policy": {
            "type": "string",
            "required": False,
            "description": "v1 only 'reject': target busy -> status=busy",
        },
        "idempotency_key": {
            "type": "string",
            "required": False,
            "description": (
                "Optional key (<=128 chars, [A-Za-z0-9_.:-]). Same key + same target = "
                "never runs the target twice: replays/waits the existing call "
                "(idempotent_replay=true); same key + different target -> rejected "
                "(idempotency_conflict)."
            ),
        },
        "result_contract": {
            "type": "string",
            "required": False,
            "description": (
                "'default' (default): ask the target to end its reply with a ```json "
                "block {files_changed, verified, artifacts, unfinished} and parse it into "
                "`structured` (contract_ok / contract_error reported); 'none': plain text only."
            ),
        },
    },
    returns="JSON: {call_id, status, incomplete, target, caller, reply, truncated, structured, contract_ok, contract_error, idempotent_replay, error, tools_used, rounds, usage, duration_ms, progress}",
    category="session",
)


# ── session_status ──


async def session_status(
    call_id: str = "",
    project_id: str = "",
    session_id: str = "",
    wait_seconds: int = 0,
) -> str:
    caller = _caller_or_error()
    if not caller:
        return _rejected("no_active_chat_ctx")
    bus = _bus_or_error()
    if bus is None:
        return _rejected("session_bus_unavailable")
    try:
        res = await bus.status(
            caller=caller,
            call_id=str(call_id or ""),
            project_id=str(project_id or ""),
            session_id=str(session_id or ""),
            wait_seconds=int(wait_seconds or 0),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_status failed")
        return _dumps({"status": "error", "error": str(exc)})
    return _dumps(res if isinstance(res, dict) else {"status": "error", "error": "bad_bus_result"})


session_status_def = Tool(
    name="session_status",
    description=(
        "Check a cross-session call or a session's current run state. "
        "Pass call_id (from session_message) to fetch its result / keep waiting "
        "(wait_seconds>0 blocks until done or timeout), or pass project_id+session_id "
        "to see whether that session is running and what it is doing "
        "(progress: rounds, last_tool, last_text). "
        "If the call already finished, the full result (reply/error/usage) is included."
    ),
    parameters={
        "call_id": {
            "type": "string",
            "required": False,
            "description": "Call id returned by session_message",
        },
        "project_id": {
            "type": "string",
            "required": False,
            "description": "Target project id (when querying by session)",
        },
        "session_id": {
            "type": "string",
            "required": False,
            "description": "Target session id (when querying by session)",
        },
        "wait_seconds": {
            "type": "integer",
            "required": False,
            "description": "Block up to N seconds until the call finishes (default 0)",
        },
    },
    returns="JSON: {status, running, active_call_id, progress:{rounds,last_tool,last_text,updated_at}, result?}",
    category="session",
)


# ── session_cancel ──


async def session_cancel(call_id: str, reason: str = "") -> str:
    caller = _caller_or_error()
    if not caller:
        return _rejected("no_active_chat_ctx")
    bus = _bus_or_error()
    if bus is None:
        return _rejected("session_bus_unavailable")
    try:
        res = await bus.cancel(
            caller=caller,
            call_id=str(call_id or ""),
            reason=str(reason or ""),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_cancel failed")
        return _dumps({"status": "error", "error": str(exc)})
    return _dumps(res if isinstance(res, dict) else {"status": "error", "error": "bad_bus_result"})


session_cancel_def = Tool(
    name="session_cancel",
    description=(
        "Cancel a cross-session call you started (only calls whose caller session "
        "is the current session). Stops the target session's running turn. "
        "Returns JSON {call_id, cancelled, status}."
    ),
    parameters={
        "call_id": {
            "type": "string",
            "required": True,
            "description": "Call id returned by session_message",
        },
        "reason": {
            "type": "string",
            "required": False,
            "description": "Optional reason (written to audit log)",
        },
    },
    returns="JSON: {call_id, cancelled, status}",
    category="session",
)
