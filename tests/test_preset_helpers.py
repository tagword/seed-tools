"""Tests for seed_tools._preset_helpers.resolve_capability_preset.

Covers the 3rd resolution step: ``config/default_presets.json`` slot defaults
written by the Web UI 「默认模型」 row.
"""

from __future__ import annotations

import json

import pytest


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("CODEAGENT_VISION_PRESET_ID", raising=False)
    monkeypatch.delenv("CODEAGENT_IMAGE_GEN_PRESET_ID", raising=False)
    return tmp_path


def _write_config(root, presets, defaults=None):
    cfg = root / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "seed.models.json").write_text(json.dumps(presets), encoding="utf-8")
    if defaults is not None:
        (cfg / "default_presets.json").write_text(json.dumps(defaults), encoding="utf-8")


def _preset(pid, capability, flag):
    return {
        "id": pid,
        "base_url": "https://example.com/v1",
        "model": pid + "-model",
        "api_key": "k",
        "capabilities": [capability],
        flag: True,
    }


def test_default_slot_used_when_no_context_or_env(tmp_path):
    from seed_tools._preset_helpers import resolve_capability_preset

    _write_config(
        tmp_path,
        [_preset("v1", "vision", "supports_vision"), _preset("v2", "vision", "supports_vision")],
        {"vision": "v2"},
    )
    got = resolve_capability_preset("vision", "CODEAGENT_VISION_PRESET_ID", lambda: "", "vision")
    assert got["id"] == "v2"


def test_image_capability_maps_to_image_gen_slot(tmp_path):
    from seed_tools._preset_helpers import resolve_capability_preset

    _write_config(
        tmp_path,
        [
            _preset("img1", "image", "supports_image_gen"),
            _preset("img2", "image", "supports_image_gen"),
        ],
        {"image_gen": "img2"},
    )
    got = resolve_capability_preset("image", "CODEAGENT_IMAGE_GEN_PRESET_ID", lambda: "", "image")
    assert got["id"] == "img2"


def test_active_context_wins_over_default_slot(tmp_path):
    from seed_tools._preset_helpers import resolve_capability_preset

    _write_config(
        tmp_path,
        [_preset("v1", "vision", "supports_vision"), _preset("v2", "vision", "supports_vision")],
        {"vision": "v2"},
    )
    got = resolve_capability_preset("vision", "CODEAGENT_VISION_PRESET_ID", lambda: "v1", "vision")
    assert got["id"] == "v1"


def test_no_default_slot_falls_back_to_single_matching_preset(tmp_path):
    from seed_tools._preset_helpers import resolve_capability_preset

    _write_config(tmp_path, [_preset("v1", "vision", "supports_vision")], {})
    got = resolve_capability_preset("vision", "CODEAGENT_VISION_PRESET_ID", lambda: "", "vision")
    assert got["id"] == "v1"


def test_missing_default_file_is_ignored(tmp_path):
    from seed_tools._preset_helpers import resolve_capability_preset

    _write_config(
        tmp_path,
        [_preset("v1", "vision", "supports_vision"), _preset("v2", "vision", "supports_vision")],
    )
    with pytest.raises(ValueError):
        resolve_capability_preset("vision", "CODEAGENT_VISION_PRESET_ID", lambda: "", "vision")
