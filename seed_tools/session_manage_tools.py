"""会话管理工具 — session_archive（归档 / 取消归档会话）。

归档是软删除：只改 registry 的 ``archived`` 标记，会话文件与历史都保留；
归档后 ``session_list`` 默认不再返回它（``include_archived=True`` 可见）。
实现由宿主通过 ``seed.integrations.session_bus`` 注入。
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


async def session_archive(
    session_id: str,
    project_id: str = "",
    archived: bool = True,
) -> str:
    """归档 / 取消归档一个会话。"""
    from seed.core.agent_context import get_active_chat_ctx
    from seed.integrations.session_bus import get_session_bus

    caller = get_active_chat_ctx()
    if not caller:
        return _rejected("no_active_chat_ctx")
    bus = get_session_bus()
    if bus is None:
        return _rejected("session_bus_unavailable")
    sid = str(session_id or "").strip()
    if not sid:
        return _rejected("missing_session_id")
    try:
        res = bus.archive_session(
            caller=caller,
            session_id=sid,
            project_id=str(project_id or ""),
            archived=bool(archived),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("session_archive failed")
        return _rejected(f"session_archive_failed: {exc}")
    return _dumps(res if isinstance(res, dict) else {"status": "ok", "result": res})


session_archive_def = Tool(
    name="session_archive",
    description=(
        "Archive (soft-delete) or unarchive a chat session. Archived sessions are hidden "
        "from session_list by default (pass include_archived=true to see them); the "
        "session's files/history are kept. project_id defaults to the caller's project."
    ),
    parameters={
        "session_id": {
            "type": "string",
            "required": True,
            "description": "Session id to archive / unarchive",
        },
        "project_id": {
            "type": "string",
            "required": False,
            "description": "Project id; empty = caller's project",
        },
        "archived": {
            "type": "boolean",
            "required": False,
            "description": "true = archive (default), false = unarchive",
        },
    },
    returns="JSON: {status:'ok', session_id, project_id, archived, found} | {status:'rejected', error}",
    category="session",
)
