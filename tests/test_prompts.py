import shutil

import pytest

from smb_agent.agent import prompts


def test_lock_file_matches_prompt_files():
    """Fails when a prompt changes without a version bump + `smb-agent prompts lock`."""
    assert prompts.lock_problems() == []


def test_eval_baselines_record_current_prompt_versions():
    import json
    from pathlib import Path

    for path in (Path(__file__).resolve().parent.parent / "evals" / "baselines").glob("*.json"):
        assert json.loads(path.read_text())["prompt_versions"] == prompts.prompt_versions(), path.name


@pytest.fixture
def prompt_sandbox(tmp_path, monkeypatch):
    for f in prompts.PROMPT_DIR.iterdir():
        shutil.copy(f, tmp_path / f.name)
    monkeypatch.setattr(prompts, "PROMPT_DIR", tmp_path)
    monkeypatch.setattr(prompts, "LOCK_FILE", tmp_path / "prompts.lock.json")
    prompts.load_prompts.cache_clear()
    yield tmp_path
    prompts.load_prompts.cache_clear()


def test_edit_without_version_bump_is_detected(prompt_sandbox):
    path = prompt_sandbox / "agent.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nBe extra nice.\n", encoding="utf-8")
    prompts.load_prompts.cache_clear()
    problems = prompts.lock_problems()
    assert problems and "bump" in problems[0]
    with pytest.raises(ValueError):
        prompts.write_lock()


def test_version_bump_then_lock_is_clean(prompt_sandbox):
    path = prompt_sandbox / "agent.md"
    text = path.read_text(encoding="utf-8").replace("version: 1", "version: 2", 1) + "\nBe extra nice.\n"
    path.write_text(text, encoding="utf-8")
    prompts.load_prompts.cache_clear()
    assert "run `smb-agent prompts lock`" in prompts.lock_problems()[0]
    prompts.write_lock()
    assert prompts.lock_problems() == []


def test_render_substitutes_placeholders():
    text = prompts.get_prompt("agent").render(company="X Co", today="2026-03-02", timezone="Europe/Paris")
    assert "X Co" in text and "$company" not in text
