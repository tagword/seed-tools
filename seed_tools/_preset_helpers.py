"""Common preset resolution helpers for seed-tools multimedia tools.

Replaces the thin wrapper layer previously in ``codeagent.core.*_models``
so that seed-tools depends only on ``seed.core``, not on any host product.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Optional


_CAPABILITY_FLAGS = {
    "vision": "supports_vision",
    "image": "supports_image_gen",
    "audio": "supports_audio",
    "speech": "supports_speech",
    "music": "supports_music",
    "video_gen": "supports_video_gen",
}


def _preset_supports(preset: dict[str, Any], capability_key: str) -> bool:
    """capability 判定：优先多能力 ``capabilities`` 列表，回退 ``supports_*`` 布尔。

    ``capability_key`` 沿用老调用方的 ``supports_*`` 命名（如 ``supports_vision``），
    也接受能力名（如 ``vision``）。
    """
    key = capability_key
    if key.startswith("supports_"):
        key = key[len("supports_"):]
    if key == "image_gen":
        key = "image"
    caps = preset.get("capabilities")
    if isinstance(caps, (list, tuple)) and key in {str(c).strip().lower() for c in caps}:
        return True
    # 回退老字段：capability_key 传能力名时映射回 supports_* 布尔
    flag = capability_key if capability_key.startswith("supports_") else _CAPABILITY_FLAGS.get(key, "")
    return bool(flag) and preset.get(flag) is True


# 能力 key → 默认槽位名（历史遗留：生图槽位叫 image_gen）
_SLOT_NAMES = {"image": "image_gen"}


def _default_slot_preset_id(capability_key: str) -> str:
    """读取 ``config/default_presets.json`` 里该能力的默认槽位（Web UI 默认模型行写入）。"""
    key = capability_key[len("supports_"):] if capability_key.startswith("supports_") else capability_key
    if key == "image_gen":
        key = "image"
    slot = _SLOT_NAMES.get(key, key)
    try:
        from seed.core.llm_presets import _config_dir

        path = _config_dir() / "default_presets.json"
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get(slot) or "").strip()


def resolve_capability_preset(
    capability_key: str,
    env_var: str,
    get_active_fn: Callable[[], str],
    error_desc: str,
) -> dict[str, Any]:
    """Resolve a preset by capability flag.

    Resolution order:
    1. Preset id from ``get_active_fn()`` (context var, set by Web UI / bootstrap)
    2. Preset id from ``env_var`` (fallback env override)
    3. Preset id from ``config/default_presets.json`` 的该能力槽位（配置页「默认模型」）
    4. If no id specified: the **single** preset matching ``capability_key``
    5. If multiple match: error asking to disambiguate via env var
    6. If none match: error

    Returns a **copy** of the matched preset dict (safe to mutate).
    """
    from seed.core.llm_presets import load_presets

    pid = get_active_fn() or os.environ.get(env_var, "").strip()
    if not pid:
        pid = _default_slot_preset_id(capability_key)

    if pid:
        for p in load_presets():
            if str(p.get("id") or "").strip() == pid:
                if _preset_supports(p, capability_key):
                    return dict(p)
                raise ValueError(
                    f"preset {pid!r} does not support {capability_key}"
                )
        raise ValueError(f"{error_desc}: preset not found: {pid}")

    # No id specified — find the single matching preset
    matching = [p for p in load_presets() if _preset_supports(p, capability_key)]
    if len(matching) == 1:
        return dict(matching[0])
    if len(matching) > 1:
        raise ValueError(
            f"{error_desc}: multiple presets support {capability_key}, "
            f"set {env_var} to disambiguate"
        )
    raise ValueError(
        f"{error_desc}: no preset with {capability_key}=True found"
    )


def resolve_preset_by_id(preset_id: str) -> Optional[dict[str, Any]]:
    """Look up a preset by exact id match. Returns copy or None."""
    from seed.core.llm_presets import load_presets

    pid = (preset_id or "").strip()
    if not pid:
        return None
    for p in load_presets():
        if str(p.get("id") or "").strip() == pid:
            return dict(p)
    return None
