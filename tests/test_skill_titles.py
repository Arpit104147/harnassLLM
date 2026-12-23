"""Titles are for the interface only."""

from pathlib import Path

from harnass.engine.skills import RoutedSkill, builtin_skills, parse_skill


def test_every_built_in_skill_has_a_short_title_that_the_model_does_not_get() -> None:
    for skill in builtin_skills().values():
        assert skill.title and len(skill.title) <= 32, skill.name
        assert f"title: {skill.title}" not in RoutedSkill(skill=skill, reason="").injected_block


def test_a_skill_without_a_title_works_and_a_changed_built_in_one_keeps_it() -> None:
    own = parse_skill("Do it.", fallback_name="my-skill", path=Path("x.md"), source="workspace")
    assert own.title == ""
    standard = builtin_skills()["debug-verify"]
    changed = parse_skill(
        "Do it.", fallback_name="debug-verify", path=Path("x.md"), source="global", standard=standard
    )
    assert changed.title == "Fix an error"
