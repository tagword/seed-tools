"""A2A client tool — call external agents over the A2A protocol.

Layering note
-------------
The protocol implementation (Agent Card parsing, JSON-RPC, SSE) lives in the
host application (``codeagent.server.a2a.client``). This module is only the
**tool wrapper**: argument validation + human-readable output.

It deliberately imports the protocol layer lazily inside the handler, so that
``seed_tools`` keeps zero dependency on any specific host application.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from seed.core.models import Tool

logger = logging.getLogger(__name__)


def _load_protocol():
    """Import the host A2A protocol layer (lazy, host-agnostic)."""
    try:
        from codeagent.server.a2a.client import A2AClient, A2AError
    except ImportError as e:  # pragma: no cover - host without A2A support
        raise RuntimeError(
            "A2A protocol layer not available in this host "
            "(expected codeagent.server.a2a.client)"
        ) from e
    return A2AClient, A2AError


def _resolve_token(token: str) -> str:
    """Token from argument, else environment (never hard-coded)."""
    if token.strip():
        return token.strip()
    return os.environ.get("CODEAGENT_A2A_TOKEN", "").strip()


def _format_task(task: Any) -> str:
    """Render a Task as compact markdown."""
    lines = [
        f"**状态**: `{task.status.state}`",
        f"**taskId**: `{task.id}`",
        f"**contextId**: `{task.context_id}`",
    ]
    md = task.metadata or {}
    for key in ("projectId", "sessionId", "model"):
        if md.get(key):
            lines.append(f"**{key}**: `{md[key]}`")
    if md.get("toolsUsed"):
        lines.append(f"**工具**: {', '.join(str(t) for t in md['toolsUsed'])}")
    if md.get("inferredFromTask"):
        lines.append("**上下文**: 由 taskId 反查得到")

    text = task.text().strip()
    lines.append("")
    lines.append(text if text else "_（无文本产出）_")
    if task.status.message:
        lines.append("")
        lines.append(f"⚠️ {task.status.message}")
    return "\n".join(lines)


async def a2a_handler(
    action: str = "send",
    base_url: str = "",
    message: str = "",
    context_id: str = "",
    task_id: str = "",
    project_id: str = "",
    token: str = "",
    max_tool_rounds: int = 0,
    timeout: float = 300.0,
) -> str:
    """Call an external A2A agent. See ``a2a_def`` for argument docs."""
    act = (action or "send").strip().lower()

    try:
        A2AClient, A2AError = _load_protocol()
    except RuntimeError as e:
        return f"❌ {e}"

    if not base_url.strip():
        return "❌ 需要 base_url（对方 Agent 的基础地址，如 http://127.0.0.1:18898）"

    tok = _resolve_token(token)

    try:
        client = await A2AClient.discover(base_url.strip(), token=tok, timeout=min(timeout, 60.0))
    except A2AError as e:
        return f"❌ 发现失败: {e}"

    try:
        # ── discover: inspect an agent card without calling it ──
        if act in ("discover", "card", "inspect"):
            card = client.card
            iface = client.card.select_interface()
            out = [
                f"# {card.name}",
                card.description,
                "",
                f"- **协议版本**: {card.protocol_version or '未声明'}",
                f"- **Agent 版本**: {card.version or '未声明'}",
                f"- **接口**: `{iface.transport}` → `{iface.url}`",
                f"- **流式**: {'✅' if card.supports_streaming else '❌'}",
                f"- **推送通知**: {'✅' if card.supports_push_notifications else '❌'}",
                f"- **需要认证**: {'✅' if card.requires_auth() else '❌'}",
            ]
            if card.skills:
                out += ["", "## 能力"]
                for s in card.skills:
                    tags = f" `{'`, `'.join(s.tags)}`" if s.tags else ""
                    out.append(f"- **{s.name or s.id}**: {s.description}{tags}")
            return "\n".join(out)

        rounds = max_tool_rounds if max_tool_rounds and max_tool_rounds > 0 else None
        kwargs = dict(
            context_id=context_id,
            task_id=task_id,
            project_id=project_id,
            max_tool_rounds=rounds,
        )

        # ── get: query task state ──
        if act in ("get", "status"):
            if not task_id and not context_id:
                return "❌ action=get 需要 task_id 或 context_id"
            return _format_task(await client.get_task(task_id=task_id, context_id=context_id))

        # ── cancel ──
        if act == "cancel":
            if not task_id:
                return "❌ action=cancel 需要 task_id"
            return _format_task(await client.cancel(task_id))

        # ── send / stream ──
        if act not in ("send", "stream"):
            return f"❌ 未知 action: {action}（支持 send / stream / get / cancel / discover）"
        if not message.strip():
            return "❌ action=send/stream 需要 message"

        if act == "stream":
            if not client.card.supports_streaming:
                return "❌ 对方未声明 streaming 能力，请改用 action=send"
            # append=True 是增量片段；append=False 是全量快照，直接覆盖
            # （服务端在结束时补发一次全量 artifact，若拼接会导致内容重复）
            buf = ""
            final_meta: dict[str, Any] = {}
            state = ""
            async for ev in client.stream(message, **kwargs):
                if ev.kind == "artifact":
                    if not ev.text:
                        continue
                    buf = buf + ev.text if ev.append else ev.text
                elif ev.kind == "status":
                    state = ev.state or state
                    if ev.metadata:
                        final_meta = ev.metadata
                elif ev.kind == "error":
                    return f"❌ 流式错误: {ev.text}"
            body = buf.strip()
            head = f"**状态**: `{state or 'unknown'}`"
            if final_meta.get("sessionId"):
                head += f"\n**sessionId**: `{final_meta['sessionId']}`"
            return f"{head}\n\n{body or '_（无文本产出）_'}"

        return _format_task(await client.send(message, **kwargs))

    except A2AError as e:
        return f"❌ A2A 调用失败: {e}"
    except Exception as e:  # noqa: BLE001
        logger.exception("a2a tool failed")
        return f"❌ A2A 调用异常: {e}"
    finally:
        await client.close()


def a2a_tool(
    action: str = "send",
    base_url: str = "",
    message: str = "",
    context_id: str = "",
    task_id: str = "",
    project_id: str = "",
    token: str = "",
    max_tool_rounds: int = 0,
    timeout: float = 300.0,
) -> str:
    """Sync entry — tool runtime may invoke handlers without a running loop."""
    coro = a2a_handler(
        action=action,
        base_url=base_url,
        message=message,
        context_id=context_id,
        task_id=task_id,
        project_id=project_id,
        token=token,
        max_tool_rounds=max_tool_rounds,
        timeout=timeout,
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    # Already inside a loop: run in a dedicated thread to avoid nesting.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


a2a_def = Tool(
    name="a2a",
    description=(
        "调用外部 A2A Agent（Agent2Agent 协议，双向对等）。"
        "先按标准发现对方 Agent Card，协商传输方式后再调用，不硬编码 URL。"
        "action=discover 查看对方能力；send 同步执行；stream 流式；get/cancel 管理任务。"
    ),
    parameters={
        "action": {
            "type": "string",
            "required": False,
            "description": "send(默认) / stream / get / cancel / discover",
        },
        "base_url": {
            "type": "string",
            "required": True,
            "description": "对方 Agent 基础地址，如 http://127.0.0.1:18898（自动拼 /.well-known/agent-card.json）",
        },
        "message": {
            "type": "string",
            "required": False,
            "description": "任务文本（send / stream 必填）",
        },
        "context_id": {
            "type": "string",
            "required": False,
            "description": "对话上下文 ID；多轮对话时复用同一值",
        },
        "task_id": {
            "type": "string",
            "required": False,
            "description": "任务 ID；续聊或查询/取消时使用",
        },
        "project_id": {
            "type": "string",
            "required": False,
            "description": "对方会话归属的项目 ID（可选）",
        },
        "token": {
            "type": "string",
            "required": False,
            "description": "Bearer token；留空则读环境变量 CODEAGENT_A2A_TOKEN",
        },
        "max_tool_rounds": {
            "type": "integer",
            "required": False,
            "description": "限制对方工具调用轮数（0=不限制）",
        },
        "timeout": {
            "type": "number",
            "required": False,
            "description": "请求超时秒数，默认 300",
        },
    },
    returns="string",
    category="agent",
)

__all__ = ("a2a_handler", "a2a_tool", "a2a_def")
