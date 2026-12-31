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
    """项目级状态目录：agents/<id>/projects-data/<pid>/state（未分类 → __unassigned__）。"""
    from seed.core.paths import agent_home

    pid = str(project_id or "").strip() or UNASSIGNED_DIR
    return agent_home(agent_id) / "projects-data" / pid / "state"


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


async def state_write(content: str, note: str = "") -> str:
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


async def state_read(session_id: str = "") -> str:
    agent_id, pid, own_sid = _ctx()
    if not agent_id:
        return _rejected("no_active_chat_ctx")
    if pid and not PROJECT_ID_RE.match(pid):
        return _rejected("invalid_project_id", project_id=pid)
    target = str(session_id or "").strip() or own_sid
    if not target or not SESSION_ID_RE.match(target):
        return _rejected("invalid_session_id", session_id=target)

    root = _state_root(agent_id, pid)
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


async def state_list(limit: int = 30) -> str:
    agent_id, pid, own_sid = _ctx()
    if not agent_id:
        return _rejected("no_active_chat_ctx")
    if pid and not PROJECT_ID_RE.match(pid):
        return _rejected("invalid_project_id", project_id=pid)
    try:
        lim = max(1, min(int(limit or 30), MAX_LIST_ROWS))
    except (TypeError, ValueError):
        lim = 30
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
    },
    returns="JSON: {status:'ok', session_id, path, chars, archived_to, history_count} | {status:'rejected', error}",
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
            "description": "Session whose shard to read; '' = this session's own shard",
        },
    },
    returns="JSON: {status:'ok', exists, session_id, own, content, chars, updated_at, history_count}",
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
    },
    returns="JSON: {status:'ok', agent_id, own_session_id, index_path, total, sessions:[{session_id, own, updated_at, chars, note}]}",
    category="state",
)
