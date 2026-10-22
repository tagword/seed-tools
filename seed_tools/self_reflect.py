"""Self reflect tool"""
import logging
import re
import shutil
import time
from pathlib import Path

from seed.core.models import Tool

logger = logging.getLogger(__name__)

_SESSION_RE = re.compile(r"^##\s*Session\s*$(?:\r?\n)(.+)$", re.M)
_MAX_ARCHIVES = 30


def _archive_previous_reflection(mem_path) -> None:
    """把上一份 self_reflect.md 归档到 memory/reflections/，避免被本次写入覆盖。

    背景：`log_experience(task_id="self_reflect")` 恒定写同一个文件名，
    任一 agent/session 调用都会覆盖上一个写入者的反思。

    设计：
    - 归档目录放在 `experiences/` **之外** → 不增加经验目录文件数（否则审计会误计为污染）
    - 内容相同则跳过（幂等）
    - 仅保留最近 _MAX_ARCHIVES 份，防无限增长
    - `self_reflect.md` 本身仍是最新一份，审计契约不变
    """
    src = Path(mem_path) / "experiences" / "self_reflect.md"
    if not src.is_file():
        return
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
        arc = Path(mem_path) / "reflections"
        arc.mkdir(parents=True, exist_ok=True)
        # 幂等：最近 3 份已含同内容则不重复归档
        if any(
            p.read_text(encoding="utf-8", errors="replace") == text
            for p in sorted(arc.glob("*.md"))[-3:]
        ):
            return
        m = _SESSION_RE.search(text)
        sid = re.sub(r"[^A-Za-z0-9._-]", "_", (m.group(1).strip() if m else "unknown"))[:60]
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copyfile(src, arc / f"{stamp}-{sid}.md")
        for old in sorted(arc.glob("*.md"))[:-_MAX_ARCHIVES]:
            old.unlink(missing_ok=True)
    except Exception:
        # 归档失败不能阻断反思写入本身
        logger.warning("self_reflect: archive previous reflection failed", exc_info=True)


def self_reflect_tool(summary: str, lesson: str = "") -> str:
    """Append a short reflection to memory/experiences (know-that → trail for know-how).

    存储策略（两层结构）：
      - 有项目上下文 → agents/<id>/projects-data/<project-id>/memory/experiences/
      - 无项目上下文 → agents/<id>/memory/experiences/

    覆盖保护：写入前归档上一份到 memory/reflections/。
    """
    try:
        from seed.core.agent_context import get_active_llm_session
        from seed.core.mem_sys import MemorySystem
        from seed.core.paths import (
            agent_id_default,
            agent_memory_dir,
            agent_project_data_subdir,
        )

        aid = agent_id_default()
        from seed.core.agent_context import active_episodic_project_id, episodic_project_scope_active

        proj = (
            active_episodic_project_id()
            if episodic_project_scope_active()
            else None
        )

        # 根据 project 上下文选择存储路径
        if proj:
            mem_path = agent_project_data_subdir(aid, proj, "memory")
            location = f"projects-data/{proj}/memory/experiences"
        else:
            mem_path = agent_memory_dir(aid)
            location = f"agents/{aid}/memory/experiences"

        m = MemorySystem(base_path=mem_path)
        out = (summary or "").strip()
        les = (lesson or "").strip()
        body = out if not les else f"{out}\n\nHow to improve: {les}"
        _archive_previous_reflection(mem_path)
        m.log_experience(
            task_id="self_reflect",
            outcome=body[:8000],
            tools_used=[],
            session_id=get_active_llm_session(),
            project_id=proj or None,
        )
        return f"Reflection saved to {location}."
    except Exception as e:
        return f"Could not save reflection: {e}"


reflect_def = Tool(
    name="self_reflect",
    description="Save a brief summary and optional lesson to long-term experience logs",
    parameters={
        "summary": {"type": "string", "required": True, "description": "What happened / what worked"},
        "lesson": {
            "type": "string",
            "required": False,
            "description": "Concrete improvement for next time",
        },
    },
    returns="string",
    category="memory",
)
