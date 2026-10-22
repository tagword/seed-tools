"""Apply unified-diff patches with optional dry-run.

设计原则：**宁可不打，也绝不静默打错位置**。
每个 hunk 在应用前必须与目标文件逐行校验上下文，任何不匹配一律失败并
给出定位信息，不做"尽力而为"的模糊匹配。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from seed.core.models import Tool


@dataclass
class _Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: List[Tuple[str, str]] = field(default_factory=list)  # (prefix, content)

    @property
    def old_len(self) -> int:
        """hunk 中消耗旧文件的行数（上下文 + 删除）。"""
        return sum(1 for p, _ in self.lines if p in (" ", "-"))

    @property
    def new_len(self) -> int:
        """hunk 中产出新文件的行数（上下文 + 新增）。"""
        return sum(1 for p, _ in self.lines if p in (" ", "+"))


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_NEW_FILE = "/dev/null"


def _parse_unified_patch(patch: str) -> dict[str, List[_Hunk]]:
    """Parse unified diff into {filepath: [hunks]}.

    支持 `--- /dev/null` 表示新建文件。
    """
    files: dict[str, List[_Hunk]] = {}
    current_file: Optional[str] = None
    current_hunks: List[_Hunk] = []
    current: Optional[_Hunk] = None
    is_new_file = False

    def _flush() -> None:
        nonlocal current, current_hunks, current_file
        if current:
            current_hunks.append(current)
            current = None
        if current_file and current_hunks:
            files[current_file] = current_hunks
        current_hunks = []

    for raw in patch.splitlines():
        line = raw.rstrip("\n")

        # 新文件段：--- /dev/null 紧跟 +++ b/path
        if line.startswith("--- "):
            is_new_file = line[4:].strip() == _NEW_FILE
            continue

        if line.startswith("+++ "):
            _flush()
            path = line[4:].strip()
            if path.startswith("b/"):
                path = path[2:]
            current_file = path
            current_hunks = []
            current = None
            if is_new_file:
                # 用标记 hunk 表达"整文件新建"，old_start=0
                current = _Hunk(0, 0, 1, 0, [])
            continue

        m = _HUNK_RE.match(line)
        if m:
            if current and current.old_start != 0:
                current_hunks.append(current)
            old_start = int(m.group(1))
            old_count = int(m.group(2) or "1")
            new_start = int(m.group(3))
            new_count = int(m.group(4) or "1")
            current = _Hunk(old_start, old_count, new_start, new_count, [])
            continue

        if current is None:
            continue
        if not line:
            # 空行在 diff 中表示"上下文空行"，但也可能是 hunk 结束后的分隔
            current.lines.append((" ", ""))
        elif line[0] in (" ", "+", "-"):
            current.lines.append((line[0], line[1:]))
        elif line.startswith("\\"):
            # "\ No newline at end of file" — 忽略
            continue
        else:
            continue

    _flush()
    return files


def _apply_hunks(original: List[str], hunks: List[_Hunk], rel: str) -> List[str]:
    """应用 hunks，逐行严格校验上下文。

    任何上下文不匹配都抛 ValueError，绝不静默写错位置。
    """
    out = list(original)
    offset = 0

    for idx_h, h in enumerate(hunks, 1):
        # 新建文件标记
        if h.old_start == 0:
            new_lines = [c for p, c in h.lines if p in (" ", "+")]
            out = new_lines
            offset = len(new_lines)
            continue

        # 校验 hunk 头声明的行数与实际内容是否一致
        if h.old_len != h.old_count:
            raise ValueError(
                f"hunk #{idx_h} 头声明 -{h.old_start},{h.old_count} "
                f"但实际有 {h.old_len} 行旧内容（上下文+删除）"
            )

        start = h.old_start - 1 + offset
        if start < 0 or start > len(out):
            raise ValueError(
                f"hunk #{idx_h} 起始行 {h.old_start} 超出文件范围"
                f"（当前 {len(out)} 行）"
            )

        # 逐行校验：上下文行和删除行必须与文件现有内容完全一致
        cursor = start
        for prefix, content in h.lines:
            if prefix in (" ", "-"):
                if cursor >= len(out):
                    raise ValueError(
                        f"hunk #{idx_h} 在文件末尾处缺少内容："
                        f"期望第 {cursor + 1} 行为 {content!r}，但文件已结束"
                    )
                actual = out[cursor]
                if actual != content:
                    raise ValueError(
                        f"hunk #{idx_h} 上下文不匹配：第 {cursor + 1} 行\n"
                        f"  期望: {content!r}\n"
                        f"  实际: {actual!r}"
                    )
                cursor += 1

        # 校验通过，执行替换
        new_lines: List[str] = []
        cursor = start
        for prefix, content in h.lines:
            if prefix == " ":
                new_lines.append(out[cursor])
                cursor += 1
            elif prefix == "-":
                cursor += 1
            elif prefix == "+":
                new_lines.append(content)

        consumed = cursor - start
        out = out[:start] + new_lines + out[cursor:]
        offset += len(new_lines) - consumed

    return out


def apply_patch_handler(patch: str, dry_run: bool = True, base_path: str = ".") -> str:
    if not (patch or "").strip():
        return "Empty patch"

    # 常见误用：信封格式而非 unified diff
    if "*** Begin Patch" in patch or "*** Update File" in patch:
        return (
            "不支持的格式：apply_patch 只接受 `diff -u` 真实格式，不接受 "
            "`*** Begin Patch` 信封格式。\n"
            "请提供含 `--- a/path` / `+++ b/path` 头和 "
            "`@@ -旧行,旧数 +新行,新数 @@` 行号的 unified diff。"
        )

    try:
        file_hunks = _parse_unified_patch(patch)
    except Exception as e:
        return f"Failed to parse patch: {e}"

    if not file_hunks:
        # 给出可诊断的原因，而非笼统报错
        hints = []
        if "+++ " not in patch:
            hints.append("缺少 `+++ b/<路径>` 头")
        if not _HUNK_RE.search(patch, re.MULTILINE):
            hints.append("缺少带行号的 `@@ -a,b +c,d @@` hunk 头（只写 `@@` 不行）")
        detail = "；".join(hints) if hints else "未解析出任何 hunk"
        return f"No file hunks found in patch — {detail}"

    base = Path(base_path).expanduser().resolve()
    reports: List[str] = []
    failed = False

    for rel, hunks in file_hunks.items():
        target = (base / rel).resolve()
        if not str(target).startswith(str(base)):
            reports.append(f"FAIL {rel}: 路径越界（超出 base_path）")
            failed = True
            continue

        is_create = all(h.old_start == 0 for h in hunks)
        if is_create:
            if target.exists():
                reports.append(f"FAIL {rel}: 标记为新建但文件已存在")
                failed = True
                continue
            new_text = "\n".join(c for h in hunks for p, c in h.lines if p in (" ", "+"))
            new_text += "\n" if new_text else ""
            if dry_run:
                reports.append(f"DRY-RUN {rel}: 新建文件，{len(new_text.splitlines())} 行")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(new_text, encoding="utf-8")
                reports.append(f"CREATED {rel}: {len(new_text.splitlines())} 行")
            continue

        if not target.is_file():
            reports.append(f"FAIL {rel}: 文件不存在（新建请用 `--- /dev/null`）")
            failed = True
            continue

        original_text = target.read_text(encoding="utf-8", errors="replace")
        original = original_text.splitlines()
        try:
            updated = _apply_hunks(original, hunks, rel)
        except ValueError as e:
            reports.append(f"FAIL {rel}: {e}")
            failed = True
            continue

        new_text = "\n".join(updated) + ("\n" if updated else "")
        if dry_run:
            reports.append(
                f"DRY-RUN {rel}: {len(hunks)} hunk(s), "
                f"{len(original)} -> {len(updated)} 行"
            )
        else:
            target.write_text(new_text, encoding="utf-8")
            reports.append(f"APPLIED {rel}: {len(hunks)} hunk(s)")

    mode = "dry-run" if dry_run else "apply"
    header = f"Patch {mode}:"
    if failed:
        header = f"Patch {mode} (含失败项，未修改的文件保持原样):"
    return header + "\n" + "\n".join(reports)


apply_patch_def = Tool(
    name="apply_patch",
    description=(
        "Apply a unified diff patch to files under base_path (dry_run=true by default). "
        "Requires real `diff -u` format with line-numbered @@ headers; "
        "context is strictly verified — mismatches fail instead of writing to the wrong place. "
        "Use `--- /dev/null` to create new files."
    ),
    parameters={
        "patch": {"type": "string", "required": True, "description": "Unified diff text"},
        "dry_run": {
            "type": "boolean",
            "required": False,
            "description": "If true, only report changes",
            "default": True,
        },
        "base_path": {
            "type": "string",
            "required": False,
            "description": "Root directory for relative paths in patch",
            "default": ".",
        },
    },
    returns="string",
    category="code",
)
