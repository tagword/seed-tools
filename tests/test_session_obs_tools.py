"""session_usage / session_trace（会话调用观测）测试。"""
from __future__ import annotations

import json

import pytest

from seed.core.agent_context import clear_active_chat_ctx, set_active_chat_ctx
from seed_tools import session_obs_tools as sot


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    root = tmp_path / "session_calls"
    root.mkdir(parents=True, exist_ok=True)
    runs = root / "runs.jsonl"
    runs.write_text(
        "\n".join(
            json.dumps(r, ensure_ascii=False)
            for r in [
                {"ts": "2026-12-31T01:00:00Z", "call_id": "sc-aaaa1111",
                 "caller": {"session_id": "sess-main"}, "target": {"session_id": "sess-a"},
                 "status": "done", "duration_ms": 1200, "total_tokens": 5000, "rounds": 3, "error": ""},
                {"ts": "2026-12-31T02:00:00Z", "call_id": "sc-bbbb2222",
                 "caller": {"session_id": "sess-main"}, "target": {"session_id": "sess-a"},
                 "status": "error", "duration_ms": 800, "total_tokens": 1000, "rounds": 1, "error": "boom"},
                {"ts": "2026-12-31T03:00:00Z", "call_id": "sc-cccc3333",
                 "caller": {"session_id": "sess-main"}, "target": {"session_id": "sess-b"},
                 "status": "done", "duration_ms": 500, "total_tokens": 999, "rounds": 2, "error": ""},
            ]
        ) + "\n",
        encoding="utf-8",
    )
    traces = root / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    (traces / "sc-aaaa1111.jsonl").write_text(
        "\n".join(
            json.dumps(e, ensure_ascii=False)
            for e in [
                {"ts": "2026-12-31T01:00:00Z", "type": "run_started"},
                {"ts": "2026-12-31T01:00:01Z", "type": "tool_start", "tool": "file_read", "round": 1},
                {"ts": "2026-12-31T01:00:02Z", "type": "finished", "status": "done", "rounds": 3,
                 "total_tokens": 5000, "duration_ms": 1200},
            ]
        ) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sot, "_ledger_path", lambda agent_id: runs)
    monkeypatch.setattr(sot, "_trace_path", lambda agent_id, cid: traces / f"{cid}.jsonl")
    return root


@pytest.fixture
def as_session():
    def _set(sid: str, pid: str = "proj-a"):
        set_active_chat_ctx("default", pid, sid)

    yield _set
    clear_active_chat_ctx()


@pytest.mark.asyncio
async def test_obs_tools_require_chat_ctx(ledger):
    assert json.loads(await sot.session_usage())["error"] == "no_active_chat_ctx"
    assert json.loads(await sot.session_trace("sc-aaaa1111"))["error"] == "no_active_chat_ctx"


@pytest.mark.asyncio
async def test_session_usage_aggregates_by_target(ledger, as_session):
    as_session("sess-a")
    out = json.loads(await sot.session_usage())
    assert out["status"] == "ok" and out["session_id"] == "sess-a" and out["own"] is True
    t = out["totals"]
    assert t["calls"] == 2 and t["total_tokens"] == 6000 and t["total_rounds"] == 4
    assert t["total_duration_ms"] == 2000 and t["by_status"] == {"done": 1, "error": 1}
    assert [r["call_id"] for r in out["recent"]] == ["sc-bbbb2222", "sc-aaaa1111"]  # 新的在前

    # 看别人的会话
    out_b = json.loads(await sot.session_usage("sess-b", limit=1))
    assert out_b["own"] is False and out_b["totals"]["calls"] == 1
    assert out_b["totals"]["total_tokens"] == 999 and len(out_b["recent"]) == 1

    # 没跑过调用的会话 → 零值
    empty = json.loads(await sot.session_usage("sess-none"))
    assert empty["totals"]["calls"] == 0 and empty["recent"] == []


@pytest.mark.asyncio
async def test_session_trace_events_and_validation(ledger, as_session):
    as_session("sess-main")
    out = json.loads(await sot.session_trace("sc-aaaa1111"))
    assert out["exists"] is True and out["total"] == 3
    assert out["events"][1]["tool"] == "file_read"
    assert out["events"][-1]["type"] == "finished"

    tail = json.loads(await sot.session_trace("sc-aaaa1111", limit=1))
    assert tail["truncated"] is True and len(tail["events"]) == 1

    missing = json.loads(await sot.session_trace("sc-nope9999"))
    assert missing["exists"] is False and missing["events"] == []

    bad = json.loads(await sot.session_trace("../etc/passwd"))
    assert bad["status"] == "rejected" and bad["error"] == "invalid_call_id"
