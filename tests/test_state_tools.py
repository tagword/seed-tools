"""state_write / state_read / state_list（会话状态分片）测试。"""
from __future__ import annotations

import json

import pytest

from seed.core.agent_context import clear_active_chat_ctx, set_active_chat_ctx
from seed_tools import state_tools as stt


@pytest.fixture
def state_root(tmp_path, monkeypatch):
    root = tmp_path / "state"
    monkeypatch.setattr(stt, "_state_root", lambda agent_id, project_id="": root / (project_id or "__unassigned__"))
    return root


@pytest.fixture
def as_session():
    def _set(sid: str, pid: str = "proj-a"):
        set_active_chat_ctx("default", pid, sid)

    yield _set
    clear_active_chat_ctx()


@pytest.mark.asyncio
async def test_state_tools_require_chat_ctx(state_root):
    assert json.loads(await stt.state_write("x"))["error"] == "no_active_chat_ctx"
    assert json.loads(await stt.state_read())["error"] == "no_active_chat_ctx"
    assert json.loads(await stt.state_list())["error"] == "no_active_chat_ctx"


@pytest.mark.asyncio
async def test_state_write_read_roundtrip(state_root, as_session):
    as_session("sess-a")
    out = json.loads(await stt.state_write("# 状态 A\n- 进度：W1", note="当前批次"))
    assert out["status"] == "ok" and out["session_id"] == "sess-a"
    assert out["archived_to"] == "" and out["history_count"] == 0
    shard = state_root / "proj-a" / "sessions" / "sess-a.md"
    assert shard.is_file() and shard.read_text(encoding="utf-8") == "# 状态 A\n- 进度：W1"
    assert (state_root / "proj-a" / "index.md").is_file()
    assert "sess-a" in (state_root / "proj-a" / "index.md").read_text(encoding="utf-8")

    got = json.loads(await stt.state_read())
    assert got["exists"] is True and got["own"] is True
    assert got["content"] == "# 状态 A\n- 进度：W1" and got["note"] == "当前批次"
    assert got["updated_at"]

    lst = json.loads(await stt.state_list())
    assert lst["total"] == 1
    assert lst["sessions"][0]["session_id"] == "sess-a" and lst["sessions"][0]["own"] is True


@pytest.mark.asyncio
async def test_state_is_owned_per_session(state_root, as_session):
    as_session("sess-a")
    await stt.state_write("A 的状态")
    as_session("sess-b")
    out = json.loads(await stt.state_write("B 的状态"))
    assert out["session_id"] == "sess-b"
    assert (state_root / "proj-a" / "sessions" / "sess-a.md").read_text(encoding="utf-8") == "A 的状态"
    assert (state_root / "proj-a" / "sessions" / "sess-b.md").read_text(encoding="utf-8") == "B 的状态"

    # 读别人的分片：只读，own=False，内容仍是对方的
    other = json.loads(await stt.state_read("sess-a"))
    assert other["own"] is False and other["content"] == "A 的状态"
    # 不存在的分片
    missing = json.loads(await stt.state_read("sess-zzz"))
    assert missing["status"] == "ok" and missing["exists"] is False and missing["content"] == ""

    lst = json.loads(await stt.state_list())
    assert {r["session_id"] for r in lst["sessions"]} == {"sess-a", "sess-b"}


@pytest.mark.asyncio
async def test_state_write_archives_history(state_root, as_session):
    as_session("sess-a")
    await stt.state_write("v1")
    out2 = json.loads(await stt.state_write("v2"))
    assert out2["archived_to"] and out2["history_count"] == 1
    archived = json.loads(await stt.state_read())
    assert archived["history_count"] == 1
    hist_files = list((state_root / "proj-a" / "history" / "sess-a").glob("*.md"))
    assert len(hist_files) == 1 and hist_files[0].read_text(encoding="utf-8") == "v1"

    # 内容没变 → 不产生新归档
    out3 = json.loads(await stt.state_write("v2"))
    assert out3["archived_to"] == "" and out3["history_count"] == 1


@pytest.mark.asyncio
async def test_state_write_validation_and_atomic(state_root, as_session):
    as_session("sess-a")
    assert json.loads(await stt.state_write("   "))["error"] == "empty_content"
    long_out = json.loads(await stt.state_write("x" * (stt.MAX_STATE_CHARS + 1)))
    assert long_out["error"] == "content_too_long"

    as_session("bad sid")
    assert json.loads(await stt.state_write("x"))["error"] == "invalid_session_id"

    as_session("sess-a")
    await stt.state_write("ok")
    assert {p.name for p in (state_root / "proj-a" / "sessions").iterdir()} == {"sess-a.json", "sess-a.md"}


@pytest.mark.asyncio
async def test_state_is_scoped_per_project(state_root, as_session):
    as_session("sess-a", pid="proj-a")
    await stt.state_write("A 项目状态")
    as_session("sess-a", pid="proj-b")
    assert json.loads(await stt.state_read())["exists"] is False
    await stt.state_write("B 项目状态")
    as_session("sess-a", pid="proj-a")
    assert json.loads(await stt.state_read())["content"] == "A 项目状态"
    assert (state_root / "proj-a" / "sessions" / "sess-a.md").is_file()
    assert (state_root / "proj-b" / "sessions" / "sess-a.md").is_file()
    # 未分类会话落到 __unassigned__
    as_session("sess-u", pid="")
    await stt.state_write("未分类状态")
    assert (state_root / "__unassigned__" / "sessions" / "sess-u.md").is_file()
    assert json.loads(await stt.state_list())["project_id"] == ""


@pytest.fixture
def project_root(tmp_path, monkeypatch):
    monkeypatch.setattr("seed.core.proj_reg.resolve_project_path", lambda aid, pid: str(tmp_path))
    return tmp_path


@pytest.mark.asyncio
async def test_agent_scope_write_read_list(project_root, as_session):
    as_session("sess-a")
    out = json.loads(await stt.state_write("agent 工作状态", scope="agent"))
    assert out["status"] == "ok" and out["scope"] == "agent" and out["agent_id"] == "default"
    p = project_root / ".codeagent" / "default" / "state.md"
    assert p.read_text(encoding="utf-8") == "agent 工作状态"

    got = json.loads(await stt.state_read(scope="agent"))
    assert got["exists"] is True and got["content"] == "agent 工作状态"

    out2 = json.loads(await stt.state_write("agent 工作状态 v2", scope="agent"))
    assert out2["archived_to"] and out2["history_count"] == 1
    assert p.read_text(encoding="utf-8") == "agent 工作状态 v2"

    lst = json.loads(await stt.state_list(scope="agent"))
    assert lst["total"] == 1 and lst["agents"][0]["agent_id"] == "default"


@pytest.mark.asyncio
async def test_agent_scope_isolated_per_agent(project_root, as_session):
    as_session("sess-a")
    await stt.state_write("default 的工作状态", scope="agent")
    set_active_chat_ctx("agent0", "proj-a", "sess-b")
    await stt.state_write("agent0 的工作状态", scope="agent")
    assert (project_root / ".codeagent" / "agent0" / "state.md").read_text(encoding="utf-8") == "agent0 的工作状态"
    assert (project_root / ".codeagent" / "default" / "state.md").read_text(encoding="utf-8") == "default 的工作状态"

    got = json.loads(await stt.state_read(scope="agent", agent_id="default"))
    assert got["content"] == "default 的工作状态" and got["own"] is False
    lst = json.loads(await stt.state_list(scope="agent"))
    assert lst["total"] == 2


@pytest.mark.asyncio
async def test_agent_scope_rejects_bad_agent_id(project_root, as_session):
    as_session("sess-a")
    out = json.loads(await stt.state_write("x", scope="agent"))
    assert out["status"] == "ok"
    bad = json.loads(await stt.state_read(scope="agent", agent_id="../evil"))
    # 非法 agent_id 不是拒绝，而是回退到当前 agent（安全：绝不写到目录外）
    assert bad["agent_id"] == "default"
