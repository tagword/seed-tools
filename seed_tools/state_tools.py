"""会话级状态分片工具 — state_write / state_read / state_list.

背景：``state.md`` 是单文件覆写式，多个会话（主会话 + 子会话）同时写会静默互踩，
旧状态也没有历史可回溯。这里改成**按项目共享 + 按会话分片**：

    <agent_home>/projects-data/<project_id>/state/sessions/<session_id>.md      会话分片
    <agent_home>/projects-data/<project_id>/state/sessions/<session_id>.json    元数据
    <agent_home>/projects-data/<project_id>/state/history/<session_id>/<ts>.md  旧内容归档
    <agent_home>/projects-data/<project_id>/state/index.md                       索引

作用域 = **项目**（不是整个 agent）：同项目内的会话共读这份状态（index + 各自分片），
不同项目的状态互相隔离（各自一个 ``projects-data/<pid>/state`` 目录）。

归属：分片路径由当前 chat ctx 的 ``session_id`` 决定（无参数可改），
所以一个会话**物理上写不到**别的会话的分片；写盘用 临时文件 + ``os.replace``
原子替换，避免 torn write。
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from seed.core.models import Tool

logger = logging.getLogger(__name__)

MAX_STATE_CHARS = 20000
MAX_NOTE_CHARS = 200
MAX_HISTORY = 20
MAX_LIST_ROWS = 100
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
UNASSIGNED_DIR = "__unassigned__"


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


def _state_root(agent_id: str, project_id: str = "") -> Path:
    """项目级状态目录：agents/<id>/projects-data/<pid>/state（单一来源见 seed.core.project_state）。"""
    from seed.core.project_state import state_root

    return state_root(agent_id, project_id)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _shard_path(root: Path, sid: str) -> Path:
    return root / "sessions" / f"{sid}.md"


def _meta_path(root: Path, sid: str) -> Path:
    return root / "sessions" / f"{sid}.json"


def _history_dir(root: Path, sid: str) -> Path:
    return root / "history" / sid


def _read_meta(root: Path, sid: str) -> dict[str, Any]:
    p = _meta_path(root, sid)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _prune_history(hdir: Path) -> int:
    files = sorted(hdir.glob("*.md"))
    extra = len(files) - MAX_HISTORY
    for f in files[: max(0, extra)]:
        with contextlib.suppress(OSError):
            f.unlink()
    return min(len(files), MAX_HISTORY)


def _history_count(root: Path, sid: str) -> int:
    hdir = _history_dir(root, sid)
    if not hdir.is_dir():
        return 0
    return len(list(hdir.glob("*.md")))


def _rebuild_index(root: Path, agent_id: str) -> None:
    rows: list[dict[str, Any]] = []
    sdir = root / "sessions"
    if sdir.is_dir():
        for mp in sdir.glob("*.json"):
            sid = mp.stem
            meta = _read_meta(root, sid)
            rows.append(
                {
                    "session_id": sid,
                    "updated_at": str(meta.get("updated_at") or ""),
                    "chars": int(meta.get("chars") or 0),
                    "note": str(meta.get("note") or ""),
                }
            )
    rows.sort(key=lambda r: r["updated_at"], reverse=True)
    lines = [
        f"# Session state index (agent: {agent_id})",
        "",
        "| updated_at | session_id | chars | note |",
        "|---|---|---|---|",
    ]
    for r in rows[:MAX_LIST_ROWS]:
        note = r["note"].replace("|", "/").replace("\n", " ")[:80]
        lines.append(f"| {r['updated_at']} | {r['session_id']} | {r['chars']} | {note} |")
    lines.append("")
    _atomic_write(root / "index.md", "\n".join(lines))


# ── state_write ──


def _agent_history_dir(path: Path) -> Path:
    return path.parent / "state_history"


def _write_agent_state(agent_id: str, pid: str, text: str, note_s: str = "") -> str:
    """第二层：项目内该 agent 的工作状态 ``<project_root>/.codeagent/<aid>/state.md``。"""
    from seed.core.project_state import agent_state_path, safe_agent_id

    aid = safe_agent_id(agent_id)
    if not aid:
        return _rejected("invalid_agent_id", agent_id=agent_id)
    path = agent_state_path(aid, pid)
    archived_to = ""
    try:
        prev = path.read_text(encoding="utf-8") if path.is_file() else None
        if prev is not None and prev.strip() != text:
            hdir = _agent_history_dir(path)
            hdir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            hpath = hdir / f"{ts}.md"
            _atomic_write(hpath, prev)
            _prune_history(hdir)
            archived_to = str(hpath)
        _atomic_write(path, text)
    except OSError as exc:  # noqa: BLE001
        logger.exception("agent state write failed")
        return _rejected(f"write_failed: {exc}")
    hdir = _agent_history_dir(path)
    return _dumps(
        {
            "status": "ok",
            "scope": "agent",
            "agent_id": aid,
            "project_id": pid,
            "path": str(path),
            "chars": len(text),
            "note": note_s,
            "archived_to": archived_to,
            "history_count": len(list(hdir.glob("*.md"))) if hdir.is_dir() else 0,
        }
    )


async def state_write(content: str, note: str = "", scope: str = "project") -> str:
    agent_id, pid, sid = _ctx()
    if not agent_id or not sid:
        return _rejected("no_active_chat_ctx")
    if pid and not PROJECT_ID_RE.match(pid):
        return _rejected("invalid_project_id", project_id=pid)
    if not SESSION_ID_RE.match(sid):
        return _rejected("invalid_session_id", session_id=sid)
    text = str(content or "").strip()
    if not text:
        return _rejected("empty_content")
    if len(text) > MAX_STATE_CHARS:
        return _rejected("content_too_long", detail=f"len={len(text)} > {MAX_STATE_CHARS}")
    note_s = str(note or "").strip()[:MAX_NOTE_CHARS]
    scope = (scope or "project").strip()
    if scope == "agent":
        return _write_agent_state(agent_id, pid, text, note_s)
    if scope != "project":
        return _rejected("invalid_scope", scope=scope)

    root = _state_root(agent_id, pid)
    path = _shard_path(root, sid)
    archived_to = ""
    try:
        prev = path.read_text(encoding="utf-8") if path.is_file() else None
        if prev is not None and prev.strip() != text:
            hdir = _history_dir(root, sid)
            hdir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            hpath = hdir / f"{ts}.md"
            _atomic_write(hpath, prev)
            _prune_history(hdir)
            archived_to = str(hpath)
        _atomic_write(path, text)
        meta = {
            "session_id": sid,
            "updated_at": _now_iso(),
            "chars": len(text),
            "note": note_s,
        }
        _atomic_write(_meta_path(root, sid), json.dumps(meta, ensure_ascii=False))
        _rebuild_index(root, agent_id)
    except OSError as exc:  # noqa: BLE001
        logger.exception("state_write failed")
        return _rejected(f"write_failed: {exc}")

    return _dumps(
        {
            "status": "ok",
            "project_id": pid,
            "session_id": sid,
            "path": str(path),
            "chars": len(text),
            "archived_to": archived_to,
            "history_count": _history_count(root, sid),
        }
    )


# ── state_read ──


async def state_read(session_id: str = "", scope: str = "project", agent_id: str = "") -> str:
    ctx_agent, pid, own_sid = _ctx()
    if not ctx_agent:
        return _rejected("no_active_chat_ctx")
    if pid and not PROJECT_ID_RE.match(pid):
        return _rejected("invalid_project_id", project_id=pid)
    scope = (scope or "project").strip()
    if scope == "agent":
        from seed.core.project_state import agent_state_path, read_agent_state, safe_agent_id

        target_aid = safe_agent_id(agent_id) or safe_agent_id(ctx_agent)
        if not target_aid:
            return _rejected("invalid_agent_id", agent_id=agent_id)
        path = agent_state_path(target_aid, pid)
        content = read_agent_state(target_aid, pid)
        return _dumps(
            {
                "status": "ok",
                "scope": "agent",
                "exists": path.is_file(),
                "agent_id": target_aid,
                "project_id": pid,
                "own": target_aid == ctx_agent,
                "path": str(path),
                "content": content,
                "chars": len(content),
            }
        )
    if scope != "project":
        return _rejected("invalid_scope", scope=scope)
    target = str(session_id or "").strip() or own_sid
    if not target or not SESSION_ID_RE.match(target):
        return _rejected("invalid_session_id", session_id=target)

    root = _state_root(ctx_agent, pid)
    path = _shard_path(root, target)
    if not path.is_file():
        return _dumps(
            {
                "status": "ok",
                "exists": False,
                "project_id": pid,
                "session_id": target,
                "own": target == own_sid,
                "content": "",
                "chars": 0,
                "updated_at": "",
                "history_count": _history_count(root, target),
            }
        )
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:  # noqa: BLE001
        return _rejected(f"read_failed: {exc}")
    meta = _read_meta(root, target)
    return _dumps(
        {
            "status": "ok",
            "exists": True,
            "project_id": pid,
            "session_id": target,
            "own": target == own_sid,
            "content": content,
            "chars": len(content),
            "updated_at": str(meta.get("updated_at") or ""),
            "note": str(meta.get("note") or ""),
            "history_count": _history_count(root, target),
        }
    )


# ── state_list ──


async def state_list(limit: int = 30, scope: str = "project") -> str:
    agent_id, pid, own_sid = _ctx()
    if not agent_id:
        return _rejected("no_active_chat_ctx")
    if pid and not PROJECT_ID_RE.match(pid):
        return _rejected("invalid_project_id", project_id=pid)
    try:
        lim = max(1, min(int(limit or 30), MAX_LIST_ROWS))
    except (TypeError, ValueError):
        lim = 30
    scope = (scope or "project").strip()
    if scope == "agent":
        from seed.core.project_state import list_agent_states, project_root

        rows_a = list_agent_states(agent_id, pid)
        return _dumps(
            {
                "status": "ok",
                "scope": "agent",
                "agent_id": agent_id,
                "project_id": pid,
                "project_root": str(project_root(agent_id, pid)),
                "total": len(rows_a),
                "agents": rows_a[:lim],
            }
        )
    if scope != "project":
        return _rejected("invalid_scope", scope=scope)
    root = _state_root(agent_id, pid)
    rows: list[dict[str, Any]] = []
    sdir = root / "sessions"
    if sdir.is_dir():
        for mp in sdir.glob("*.json"):
            sid = mp.stem
            if not SESSION_ID_RE.match(sid):
                continue
            meta = _read_meta(root, sid)
            rows.append(
                {
                    "session_id": sid,
                    "own": sid == own_sid,
                    "updated_at": str(meta.get("updated_at") or ""),
                    "chars": int(meta.get("chars") or 0),
                    "note": str(meta.get("note") or ""),
                }
            )
    rows.sort(key=lambda r: r["updated_at"], reverse=True)
    return _dumps(
        {
            "status": "ok",
            "agent_id": agent_id,
            "project_id": pid,
            "own_session_id": own_sid,
            "index_path": str(root / "index.md"),
            "total": len(rows),
            "sessions": rows[:lim],
        }
    )


# ── Tool definitions ──

state_write_def = Tool(
    name="state_write",
    description=(
        "Write THIS session's own state shard in the CURRENT PROJECT's state store "
        "(state is shared per project, sharded per session — replaces overwriting a "
        "single shared state.md). Previous content is archived "
        "to history automatically; an index of all session shards is maintained. "
        "Other sessions cannot write your shard — use it for session hand-off notes: "
        "current goal / progress / artifacts / next steps. Keep it concise and current."
    ),
    parameters={
        "content": {
            "type": "string",
            "required": True,
            "description": "Full new state content for this session (<=20000 chars, markdown)",
        },
        "note": {
            "type": "string",
            "required": False,
            "description": "Optional short summary line shown in the index (<=200 chars)",
        },
        "scope": {
            "type": "string",
            "required": False,
            "description": (
                "'project' (default): 本项目共享的会话分片（state_write 只能写自己会话的分片）；"
                "'agent': 本项目内 **本 agent 自己的工作状态** <project_root>/.codeagent/<agent_id>/state.md"
                "，多 agent 同项目协作时各写各的互不覆盖（旧内容自动归档到 state_history/）"
            ),
        },
    },
    returns="JSON: {status:'ok', scope, [session_id|agent_id], path, chars, archived_to, history_count} | {status:'rejected', error}",
    category="state",
)

state_read_def = Tool(
    name="state_read",
    description=(
        "Read a session state shard of the CURRENT PROJECT: default = this session's "
        "own shard; pass session_id (from state_list / session_list) to read another "
        "session's shard in the same project (read-only, handy for hand-off). "
        "Returns content + updated_at + history_count."
    ),
    parameters={
        "session_id": {
            "type": "string",
            "required": False,
            "description": "Session whose shard to read (scope='project'); '' = this session's own shard",
        },
        "scope": {
            "type": "string",
            "required": False,
            "description": (
                "'project' (default): 项目共享会话分片；"
                "'agent': 项目内某 agent 的工作状态 <project_root>/.codeagent/<agent_id>/state.md"
                "（配 agent_id 可读其它 agent 的，默认自己）"
            ),
        },
        "agent_id": {
            "type": "string",
            "required": False,
            "description": "scope='agent' 时要读哪个 agent 的 state.md；'' = 当前 agent",
        },
    },
    returns="JSON: {status:'ok', scope, exists, [session_id|agent_id], own, content, chars, ...}",
    category="state",
)

state_list_def = Tool(
    name="state_list",
    description=(
        "List the CURRENT PROJECT's session state shards (newest first) with "
        "updated_at / chars / note, so you can find which session was working on what. "
        "Cheap metadata only."
    ),
    parameters={
        "limit": {
            "type": "integer",
            "required": False,
            "description": "Max rows (default 30, 1..100)",
        },
        "scope": {
            "type": "string",
            "required": False,
            "description": (
                "'project' (default): 本项目所有会话的状态分片；"
                "'agent': 项目内各 agent 的工作状态 state.md 列表（agent_id/chars/updated_at）"
            ),
        },
    },
    returns="JSON: {status:'ok', scope, [sessions|agents], total, ...}",
    category="state",
)
