"""会话调用观测工具 — session_usage / session_trace。

读的是宿主（codeagent）写在 agent home 下的两份账本：

    <agent_home>/session_calls/runs.jsonl              每次 session_message 一行
    <agent_home>/session_calls/traces/<call_id>.jsonl  每次调用的 per-round trace

``session_usage``：按目标会话聚合「调用了几次 / 花了多少 token / 跑了多少轮 /
多久 / 各状态分布」，再看最近几条明细。
``session_trace``：看某次调用的过程事件（run_started / tool_start / context_usage /
finished）。

两者都是只读；agent_id 从当前 chat ctx 取（与 state_tools 一致）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from seed.core.models import Tool

CALL_ID_RE = re.compile(r"^sc-[A-Za-z0-9]{1,64}$")
MAX_USAGE_ROWS = 5000
MAX_USAGE_LIMIT = 100
MAX_TRACE_LIMIT = 200


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _rejected(error: str, **extra: Any) -> str:
    out: dict[str, Any] = {"status": "rejected", "error": error}
    out.update(extra)
    return _dumps(out)


def _ctx() -> tuple[str, str, str]:
    """当前 (agent_id, project_id, session_id)；无上下文返回 ('', '', '')。"""
    from seed.core.agent_context import get_active_chat_ctx

    ctx = get_active_chat_ctx()
    if not ctx:
        return "", "", ""
    agent_id = str(ctx[0] or "").strip() or "default"
    pid = str(ctx[1] or "").strip() if len(ctx) > 1 else ""
    sid = str(ctx[2] or "").strip() if len(ctx) > 2 else ""
    return agent_id, pid, sid


def _ledger_path(agent_id: str) -> Path:
    from seed.core.paths import agent_home

    return agent_home(agent_id) / "session_calls" / "runs.jsonl"


def _trace_path(agent_id: str, call_id: str) -> Path:
    from seed.core.paths import agent_home

    return agent_home(agent_id) / "session_calls" / "traces" / f"{call_id}.jsonl"


def _inbox_path(agent_id: str, session_id: str) -> Path:
    from seed.core.paths import agent_home

    return agent_home(agent_id) / "session_calls" / "inbox" / f"{session_id}.jsonl"


def _read_jsonl(path: Path, max_rows: int) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        return []
    return rows[-max_rows:]


def _clamp(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


async def session_usage(session_id: str = "", limit: int = 20) -> str:
    """按目标会话聚合 session_message 账本（runs.jsonl）。"""
    agent_id, _pid, own_sid = _ctx()
    if not agent_id:
        return _rejected("no_active_chat_ctx")
    target_sid = str(session_id or "").strip() or own_sid
    if not target_sid:
        return _rejected("missing_session_id")
    lim = _clamp(limit, 20, 1, MAX_USAGE_LIMIT)

    rows = _read_jsonl(_ledger_path(agent_id), MAX_USAGE_ROWS)
    mine = [
        r for r in rows
        if isinstance(r.get("target"), dict) and str(r["target"].get("session_id") or "") == target_sid
    ]

    by_status: dict[str, int] = {}
    total_tokens = 0
    total_rounds = 0
    total_duration_ms = 0
    for r in mine:
        st = str(r.get("status") or "unknown")
        by_status[st] = by_status.get(st, 0) + 1
        total_tokens += int(r.get("total_tokens") or 0)
        total_rounds += int(r.get("rounds") or 0)
        total_duration_ms += int(r.get("duration_ms") or 0)

    recent = [
        {
            "ts": r.get("ts"),
            "call_id": r.get("call_id"),
            "caller_session_id": (r.get("caller") or {}).get("session_id"),
            "status": r.get("status"),
            "rounds": r.get("rounds"),
            "total_tokens": r.get("total_tokens"),
            "duration_ms": r.get("duration_ms"),
            "error": (r.get("error") or "")[:120],
        }
        for r in mine[-lim:]
    ]
    recent.reverse()  # 新的在前

    return _dumps({
        "status": "ok",
        "agent_id": agent_id,
        "session_id": target_sid,
        "own": target_sid == own_sid,
        "totals": {
            "calls": len(mine),
            "total_tokens": total_tokens,
            "total_rounds": total_rounds,
            "total_duration_ms": total_duration_ms,
            "by_status": by_status,
        },
        "recent": recent,
    })


async def session_trace(call_id: str, limit: int = 40) -> str:
    """读某次 session_message 调用的过程 trace 事件。"""
    agent_id, _pid, _own_sid = _ctx()
    if not agent_id:
        return _rejected("no_active_chat_ctx")
    cid = str(call_id or "").strip()
    if not cid or not CALL_ID_RE.match(cid):
        return _rejected("invalid_call_id", call_id=cid)
    lim = _clamp(limit, 40, 1, MAX_TRACE_LIMIT)

    events = _read_jsonl(_trace_path(agent_id, cid), 10000)
    if not events:
        return _dumps({"status": "ok", "call_id": cid, "exists": False, "total": 0, "events": []})
    return _dumps({
        "status": "ok",
        "call_id": cid,
        "exists": True,
        "total": len(events),
        "truncated": len(events) > lim,
        "events": events[-lim:],
    })


async def session_inbox(session_id: str = "", limit: int = 20) -> str:
    """读某个会话的「调用完成通知」（session_message 结束时会写一条）。"""
    agent_id, _pid, own_sid = _ctx()
    if not agent_id:
        return _rejected("no_active_chat_ctx")
    sid = str(session_id or "").strip() or own_sid
    if not sid:
        return _rejected("missing_session_id")
    lim = _clamp(limit, 20, 1, MAX_USAGE_LIMIT)

    rows = _read_jsonl(_inbox_path(agent_id, sid), MAX_USAGE_ROWS)
    recent = rows[-lim:]
    recent.reverse()  # 新的在前
    return _dumps({
        "status": "ok",
        "agent_id": agent_id,
        "session_id": sid,
        "own": sid == own_sid,
        "total": len(rows),
        "items": recent,
    })


session_usage_def = Tool(
    name="session_usage",
    description=(
        "Aggregate the session_message ledger for one target session: how many calls, "
        "total tokens, total rounds, duration and status distribution, plus recent call "
        "rows. Default = this session as the target; pass session_id (from session_list) "
        "to inspect another session's consumption."
    ),
    parameters={
        "session_id": {
            "type": "string",
            "required": False,
            "description": "Target session to aggregate; '' = this session",
        },
        "limit": {
            "type": "integer",
            "required": False,
            "description": "Max recent rows returned (default 20, 1..100)",
        },
    },
    returns="JSON: {status:'ok', agent_id, session_id, own, totals:{calls,total_tokens,total_rounds,total_duration_ms,by_status}, recent:[...]}",
    category="session",
)

session_trace_def = Tool(
    name="session_trace",
    description=(
        "Read the per-call trace of one session_message call (call_id from the "
        "session_message result): run_started / tool_start events with tool names / "
        "context_usage rounds / finished status. Use it to see what a delegated "
        "session actually did instead of only its final reply."
    ),
    parameters={
        "call_id": {
            "type": "string",
            "required": True,
            "description": "Call id returned by session_message (sc-xxxxxxxx)",
        },
        "limit": {
            "type": "integer",
            "required": False,
            "description": "Max events returned (default 40, 1..200)",
        },
    },
    returns="JSON: {status:'ok', call_id, exists, total, truncated, events:[{ts,type,...}]}",
    category="session",
)

session_inbox_def = Tool(
    name="session_inbox",
    description=(
        "Read a session's call-completion notifications: every finished session_message "
        "call writes a row (call_id, target, status, rounds, total_tokens, duration_ms, "
        "reply_preview) into the caller session's inbox. Default = this session; use it "
        "to pick up results of calls you started earlier (then session_status(call_id) / "
        "session_trace(call_id) for the full result and trace)."
    ),
    parameters={
        "session_id": {
            "type": "string",
            "required": False,
            "description": "Session whose inbox to read; '' = this session",
        },
        "limit": {
            "type": "integer",
            "required": False,
            "description": "Max items returned (default 20, 1..100)",
        },
    },
    returns="JSON: {status:'ok', agent_id, session_id, own, total, items:[{ts, call_id, target, status, rounds, total_tokens, duration_ms, error, reply_preview}]}",
    category="session",
)
