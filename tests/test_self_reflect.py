"""self_reflect 归档机制的验收测试（提案 2026-09-27-self-reflect-slot-fix 第 4 节）。

覆盖：
1. 连续两次不同 Session 写入 → self_reflect.md 为最新，reflections/ 多出 1 份归档
2. 幂等：相同内容再写不重复归档
3. 无污染：experiences/ 文件数不变（归档在 experiences/ 之外）
4. 回归：self_reflect.md 仍是最新反思（审计契约未破）
"""


from seed_tools.self_reflect import _archive_previous_reflection


def _write_slot(mem_path, session, body):
    exp = mem_path / "experiences"
    exp.mkdir(parents=True, exist_ok=True)
    (exp / "self_reflect.md").write_text(
        f"# Experience: self_reflect\n\n## Session\n{session}\n\n## Outcome\n{body}\n",
        encoding="utf-8",
    )


def test_archives_previous_on_second_write(tmp_path):
    _write_slot(tmp_path, "agent0::newshub", "日报第一份")
    _archive_previous_reflection(tmp_path)  # 首次：已有旧内容，应归档
    # 模拟新写入覆盖
    _write_slot(tmp_path, "default::main", "第二份")

    arc = tmp_path / "reflections"
    files = list(arc.glob("*.md"))
    assert len(files) == 1
    assert "日报第一份" in files[0].read_text(encoding="utf-8")
    assert "newshub" in files[0].name


def test_idempotent_when_content_identical(tmp_path):
    _write_slot(tmp_path, "default::main", "同一份内容")
    _archive_previous_reflection(tmp_path)
    _archive_previous_reflection(tmp_path)
    _archive_previous_reflection(tmp_path)
    assert len(list((tmp_path / "reflections").glob("*.md"))) == 1


def test_no_previous_file_is_noop(tmp_path):
    """首次写入（还没有 self_reflect.md）不应报错、不应建归档。"""
    _archive_previous_reflection(tmp_path)
    assert not (tmp_path / "reflections" / "x.md").exists()
    assert not (tmp_path / "reflections").exists()


def test_archive_outside_experiences_dir(tmp_path):
    """归档不能落进 experiences/，否则会被审计计为污染。"""
    _write_slot(tmp_path, "s1", "内容")
    before = len(list((tmp_path / "experiences").glob("*.md")))
    _archive_previous_reflection(tmp_path)
    after = len(list((tmp_path / "experiences").glob("*.md")))
    assert before == after == 1
    assert (tmp_path / "reflections").is_dir()


def test_slot_still_holds_latest(tmp_path):
    """审计契约：self_reflect.md 始终是最新一份。"""
    _write_slot(tmp_path, "s1", "旧")
    _archive_previous_reflection(tmp_path)
    _write_slot(tmp_path, "s2", "新")
    slot = (tmp_path / "experiences" / "self_reflect.md").read_text(encoding="utf-8")
    assert "新" in slot
    assert "旧" not in slot


def test_keeps_at_most_30_archives(tmp_path):
    """归档上限 30 份，防无限增长。"""
    for i in range(35):
        _write_slot(tmp_path, f"s{i}", f"内容{i}")
        _archive_previous_reflection(tmp_path)
    assert len(list((tmp_path / "reflections").glob("*.md"))) <= 30


def test_missing_session_header_tolerated(tmp_path):
    """文件格式异常（无 Session 头）也不能崩。"""
    exp = tmp_path / "experiences"
    exp.mkdir(parents=True)
    (exp / "self_reflect.md").write_text("无头的旧内容\n", encoding="utf-8")
    _archive_previous_reflection(tmp_path)
    files = list((tmp_path / "reflections").glob("*.md"))
    assert len(files) == 1
    assert "unknown" in files[0].name


def test_archive_failure_does_not_raise(tmp_path):
    """归档异常不得抛出（不能阻断反思写入本身）。"""
    exp = tmp_path / "experiences"
    exp.mkdir(parents=True)
    (exp / "self_reflect.md").write_text("x\n", encoding="utf-8")
    # 让 reflections 路径被文件占用，mkdir 必失败
    (tmp_path / "reflections").write_text("占位", encoding="utf-8")
    _archive_previous_reflection(tmp_path)  # 不应抛异常
