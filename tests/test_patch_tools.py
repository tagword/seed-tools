"""apply_patch 工具的契约测试。

重点覆盖 2026-10-22 修复的三个真实缺陷：
1. 上下文不匹配时静默写错位置（最严重，会静默损坏文件）
2. 无法创建新文件
3. hunk 头行数与实际内容不符时不校验
"""

import pytest

from seed_tools.patch import apply_patch_handler


@pytest.fixture()
def workdir(tmp_path):
    return tmp_path


def _write(workdir, name, content):
    p = workdir / name
    p.write_text(content, encoding="utf-8")
    return p


def _read(workdir, name):
    return (workdir / name).read_text(encoding="utf-8")


# ---------- 缺陷1：上下文不匹配必须失败，且不改文件 ----------
def test_context_mismatch_fails_without_modifying(workdir):
    """上下文不匹配时报错，且文件保持原样——绝不静默写错位置。"""
    _write(workdir, "f.txt", "AAA\nBBB\nCCC\n")
    patch = """--- a/f.txt
+++ b/f.txt
@@ -1,3 +1,3 @@
 XXX
 BBB
-CCC
+DDD
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "FAIL" in out
    assert "上下文不匹配" in out
    assert _read(workdir, "f.txt") == "AAA\nBBB\nCCC\n"


def test_context_mismatch_reports_line_number(workdir):
    """错误信息要指出具体行号与期望/实际内容，便于定位。"""
    _write(workdir, "f.txt", "AAA\nBBB\nCCC\n")
    patch = """--- a/f.txt
+++ b/f.txt
@@ -2,2 +2,2 @@
 WRONG
-CCC
+DDD
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "第 2 行" in out
    assert "WRONG" in out
    assert "BBB" in out


def test_deleted_line_mismatch_fails(workdir):
    """删除行内容不匹配也要失败（此前会盲目删除）。"""
    _write(workdir, "f.txt", "keep\nactual\n")
    patch = """--- a/f.txt
+++ b/f.txt
@@ -1,2 +1,2 @@
 keep
-expected
+replaced
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "FAIL" in out
    assert _read(workdir, "f.txt") == "keep\nactual\n"


def test_hunk_beyond_eof_fails(workdir):
    """hunk 指向文件末尾之外时报错。"""
    _write(workdir, "f.txt", "only\n")
    patch = """--- a/f.txt
+++ b/f.txt
@@ -50,1 +50,1 @@
-x
+y
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "FAIL" in out
    assert _read(workdir, "f.txt") == "only\n"


# ---------- 缺陷2：新建文件 ----------
def test_create_new_file(workdir):
    """`--- /dev/null` 应能创建新文件。"""
    patch = """--- /dev/null
+++ b/new.txt
@@ -0,0 +1,2 @@
+hello
+world
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "CREATED" in out
    assert _read(workdir, "new.txt") == "hello\nworld\n"


def test_create_nested_directories(workdir):
    """新建文件时自动创建父目录。"""
    patch = """--- /dev/null
+++ b/sub/dir/deep.txt
@@ -0,0 +1,1 @@
+content
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "CREATED" in out
    assert _read(workdir, "sub/dir/deep.txt") == "content\n"


def test_create_existing_file_fails(workdir):
    """标记为新建但文件已存在时应失败，不覆盖。"""
    _write(workdir, "exists.txt", "original\n")
    patch = """--- /dev/null
+++ b/exists.txt
@@ -0,0 +1,1 @@
+new
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "FAIL" in out
    assert _read(workdir, "exists.txt") == "original\n"


def test_create_dry_run_does_not_write(workdir):
    """dry_run 下新建文件不落盘。"""
    patch = """--- /dev/null
+++ b/ghost.txt
@@ -0,0 +1,1 @@
+x
"""
    out = apply_patch_handler(patch, dry_run=True, base_path=str(workdir))
    assert "DRY-RUN" in out
    assert not (workdir / "ghost.txt").exists()


# ---------- 缺陷3：hunk 头行数校验 ----------
def test_hunk_header_count_mismatch_fails(workdir):
    """hunk 头声明行数与实际内容不符时报错。"""
    _write(workdir, "f.txt", "L1\nL2\nL3\n")
    patch = """--- a/f.txt
+++ b/f.txt
@@ -1,99 +1,99 @@
 L1
-L2
+L2new
 L3
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "FAIL" in out
    assert "99" in out
    assert _read(workdir, "f.txt") == "L1\nL2\nL3\n"


# ---------- 回归：正常 patch 仍要工作 ----------
def test_simple_replacement(workdir):
    _write(workdir, "f.txt", "a\nb\nc\n")
    patch = """--- a/f.txt
+++ b/f.txt
@@ -1,3 +1,3 @@
 a
-b
+B
 c
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "APPLIED" in out
    assert _read(workdir, "f.txt") == "a\nB\nc\n"


def test_multiple_hunks_offset(workdir):
    """多 hunk 且第一个 hunk 增行时，后续 hunk 行号正确漂移。"""
    _write(workdir, "f.txt", "".join(f"line{i}\n" for i in range(1, 21)))
    patch = """--- a/f.txt
+++ b/f.txt
@@ -2,2 +2,3 @@
 line2
+INSERTED
 line3
@@ -10,2 +11,2 @@
 line10
-line11
+LINE11
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "APPLIED" in out
    lines = _read(workdir, "f.txt").splitlines()
    assert lines[2] == "INSERTED"
    assert lines[10] == "line10"
    assert lines[11] == "LINE11"


def test_multiple_files(workdir):
    _write(workdir, "a.txt", "x\n")
    _write(workdir, "b.txt", "y\n")
    patch = """--- a/a.txt
+++ b/a.txt
@@ -1,1 +1,1 @@
-x
+X
--- a/b.txt
+++ b/b.txt
@@ -1,1 +1,1 @@
-y
+Y
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert out.count("APPLIED") == 2
    assert _read(workdir, "a.txt") == "X\n"
    assert _read(workdir, "b.txt") == "Y\n"


def test_one_file_fails_other_still_applies(workdir):
    """一个文件失败不影响其他文件（各自独立）。"""
    _write(workdir, "good.txt", "ok\n")
    _write(workdir, "bad.txt", "real\n")
    patch = """--- a/good.txt
+++ b/good.txt
@@ -1,1 +1,1 @@
-ok
+OK
--- a/bad.txt
+++ b/bad.txt
@@ -1,1 +1,1 @@
-wrong
+nope
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "APPLIED good.txt" in out
    assert "FAIL bad.txt" in out
    assert _read(workdir, "good.txt") == "OK\n"
    assert _read(workdir, "bad.txt") == "real\n"


def test_dry_run_does_not_modify(workdir):
    _write(workdir, "f.txt", "a\n")
    patch = """--- a/f.txt
+++ b/f.txt
@@ -1,1 +1,1 @@
-a
+b
"""
    out = apply_patch_handler(patch, dry_run=True, base_path=str(workdir))
    assert "DRY-RUN" in out
    assert _read(workdir, "f.txt") == "a\n"


# ---------- 诊断信息 ----------
def test_envelope_format_rejected_with_hint(workdir):
    """信封格式给出明确提示，而非笼统的 No file hunks。"""
    patch = """*** Begin Patch
*** Update File: f.txt
@@
-a
+b
*** End Patch
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "不支持" in out
    assert "diff -u" in out


def test_missing_hunk_header_hint(workdir):
    """有 +++ 头但无行号 hunk 头时，提示缺行号。"""
    patch = """--- a/f.txt
+++ b/f.txt
@@
-a
+b
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "No file hunks found" in out
    assert "行号" in out


def test_empty_patch(workdir):
    assert apply_patch_handler("", base_path=str(workdir)) == "Empty patch"


def test_path_traversal_rejected(workdir):
    _write(workdir, "f.txt", "a\n")
    patch = """--- a/../escape.txt
+++ b/../escape.txt
@@ -1,1 +1,1 @@
-a
+b
"""
    out = apply_patch_handler(patch, dry_run=False, base_path=str(workdir))
    assert "FAIL" in out
    assert "越界" in out
