"""todo 工具：未分类会话（chat ctx project_id 为空）也能用，落 __unassigned__ 桶。"""
from __future__ import annotations

import pytest

from seed.core.agent_context import clear_active_chat_ctx, set_active_chat_ctx
from seed_tools.todo import todo_handler


@pytest.fixture
def agent_home(tmp_path, monkeypatch):
    from seed.core import paths

    monkeypatch.setattr(paths, "agent_home", lambda aid, base=None: tmp_path / "agents" / (aid or "default"))
    return tmp_path


def test_unassigned_session_todo_roundtrip(agent_home):
    set_active_chat_ctx("default", "", "sess-unassigned")
    try:
        out = todo_handler(operation="create", content="未分类会话的待办")
        assert "已创建待办事项" in out and "ID:" in out
        lst = todo_handler(operation="list")
        assert "未分类会话的待办" in lst and "共 1 项" in lst
        todo_id = out.split("ID: ")[1].split("）")[0].strip()
        upd = todo_handler(operation="update", todo_id=todo_id, status="completed")
        assert "已完成" in upd or "completed" in upd
    finally:
        clear_active_chat_ctx()


def test_unassigned_with_explicit_unassigned_ctx(agent_home):
    set_active_chat_ctx("default", "__unassigned__", "sess-2")
    try:
        todo_handler(operation="create", content="x")
        assert "共 1 项" in todo_handler(operation="list")
    finally:
        clear_active_chat_ctx()
