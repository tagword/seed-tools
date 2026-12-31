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


@pytest.mark.asyncio
async def test_session_inbox_reads_caller_notifications(tmp_path, monkeypatch, as_session):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    p = inbox / "sess-main.jsonl"
    p.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in [
            {"ts": "t1", "call_id": "sc-11111111", "status": "done", "rounds": 2, "total_tokens": 100},
            {"ts": "t2", "call_id": "sc-22222222", "status": "error", "rounds": 1, "total_tokens": 50},
        ]) + "\n", encoding="utf-8")
    monkeypatch.setattr(sot, "_inbox_path", lambda agent_id, sid: inbox / f"{sid}.jsonl")
    as_session("sess-main")

    out = json.loads(await sot.session_inbox())
    assert out["status"] == "ok" and out["own"] is True and out["total"] == 2
    assert [i["call_id"] for i in out["items"]] == ["sc-22222222", "sc-11111111"]  # 新的在前

    other = json.loads(await sot.session_inbox("sess-other"))
    assert other["own"] is False and other["items"] == [] and other["total"] == 0


@pytest.mark.asyncio
async def test_session_archive_forwards_to_bus(as_session):
    from seed.integrations.session_bus import register_session_bus
    from seed_tools import session_manage_tools as smt

    class FakeBus:
        def __init__(self):
            self.calls = []

        def archive_session(self, **kw):
            self.calls.append(kw)
            return {"status": "ok", "session_id": kw["session_id"], "archived": kw["archived"], "found": True}

    bus = FakeBus()
    register_session_bus(bus)
    try:
        as_session("sess-main")
        out = json.loads(await smt.session_archive("sess-a", archived=True))
        assert out["status"] == "ok" and out["archived"] is True
        assert bus.calls[0]["session_id"] == "sess-a" and bus.calls[0]["caller"][2] == "sess-main"
        out2 = json.loads(await smt.session_archive("sess-a", archived=False))
        assert out2["archived"] is False
        bad = json.loads(await smt.session_archive(""))
        assert bad["error"] == "missing_session_id"
    finally:
        register_session_bus(None)
