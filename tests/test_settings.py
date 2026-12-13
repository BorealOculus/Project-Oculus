import pytest

from core.settings_registry import REGISTRY, effective, paths, set_path


def test_every_group_has_defaults_and_a_module():
    for key, (defaults, module, desc) in REGISTRY.items():
        assert isinstance(defaults, dict) and defaults and module and desc, key


def test_set_nested_value_with_type_checks():
    cur = effective("rapport", None)
    new = set_path(cur, "jab_chance.developer", "0.4")
    assert new["jab_chance"]["developer"] == 0.4 and cur["jab_chance"]["developer"] == 0.3   # copy, not mutate
    assert set_path(cur, "min_friend_days", "7")["min_friend_days"] == 7
    with pytest.raises(TypeError):
        set_path(cur, "min_friend_days", '"seven"')
    with pytest.raises(KeyError):
        set_path(cur, "jab_chance.nobody", "0.1")
    with pytest.raises(KeyError):
        set_path(cur, "made_up", "1")


def test_bools_strings_and_lists():
    gif = effective("signature_gif", None)
    assert set_path(gif, "enabled", "false")["enabled"] is False
    with pytest.raises(TypeError):
        set_path(gif, "enabled", "0")                      # 0 is not a bool
    assert set_path(gif, "url", "https://example.com/x.gif")["url"] == "https://example.com/x.gif"
    mod = effective("moderation", None)
    ladder = '[{"below": 3, "action": "warn"}, {"below": 999, "action": "timeout", "minutes": 30}]'
    assert set_path(mod, "ladder", ladder)["ladder"][1]["minutes"] == 30


def test_paths_lists_leaves():
    assert "jab_chance.developer" in paths(effective("rapport", None))
