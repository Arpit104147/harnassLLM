"""The file with the settings: whatever stands in it, the app starts, and nothing of the user is thrown away."""

import json
import re
from pathlib import Path

import httpx
import pytest

from harnass.config import USER_SETTINGS, HarnessConfig, TerminalMode
from harnass.engine.agent_policy import WARNING_TEXT, WARNING_TITLE
from harnass.providers.openai_compat import OpenAICompatAdapter
from harnass.server import create_app
from harnass.storage.mcp_file import SavedServer, read_servers, write_servers

KEY = "gsk_made-up-1234567890"


def _load(folder: Path) -> HarnessConfig:
    return HarnessConfig.load_with_user_settings(global_config_dir=folder)


def test_a_comma_behind_the_last_entry_does_no_harm(tmp_path: Path) -> None:
    text = '\ufeff{"cloud_keys": {"groq": "%s",}, "saved_workspaces": ["/w/shop",], "chat_instructions": "Lists like [a, ] and {b, }",}'
    (tmp_path / "settings.json").write_text(text % KEY, encoding="utf-8")
    config = _load(tmp_path)
    assert config.cloud_keys == {"groq": KEY} and config.saved_workspaces == ["/w/shop"] and not config.problem
    assert config.chat_instructions == "Lists like [a, ] and {b, }"


@pytest.mark.parametrize("text", ['{"cloud_keys": {"groq": "%s"}, "voice_cues": tr', '["%s"]', '{"cloud_keys": {"groq": "%s"\x00\x00\x00'])
def test_a_damaged_file_is_kept_beside_the_new_one(tmp_path: Path, text: str) -> None:
    file = tmp_path / "settings.json"
    file.write_text(text % KEY)
    for _ in range(2):  # a second start makes no second copy
        config = _load(tmp_path)
    config.voice_cues = False
    config.save_user_settings()
    copies = list(tmp_path.glob("settings.damaged-*.json"))
    assert len(copies) == 1 and copies[0].read_text() == text % KEY and str(copies[0]) in config.problem
    assert json.loads(file.read_text())["voice_cues"] is False and not _load(tmp_path).problem


def test_an_empty_file_is_no_reason_to_worry_anybody(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text("\n")
    assert not _load(tmp_path).problem and len(list(tmp_path.iterdir())) == 1


def test_one_wrong_value_does_not_stop_the_app(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    wrong = {"voice_speed": 20, "terminal_mode": "full", "saved_workspaces": None, "soft_token_cap": "many", "cloud_keys": {"groq": KEY, "x": 5}}
    file = tmp_path / "settings.json"
    file.write_text(json.dumps(wrong | {"profile_name": "Sam", "voice_cues": False}))
    config = _load(tmp_path)
    assert (config.profile_name, config.voice_cues, config.cloud_keys) == ("Sam", False, {"groq": KEY})
    assert config.terminal_mode == TerminalMode.ADVANCED and config.voice_speed == 1.0
    assert "voice_speed" in caplog.text and KEY not in caplog.text
    config.max_skills = 3
    config.save_user_settings()  # what is not understood here can come from a newer version, so it stays
    assert json.loads(file.read_text()) | {"max_skills": 3} == json.loads(file.read_text())
    assert json.loads(file.read_text())["voice_speed"] == 20


def test_extra_tools_with_a_mistake_are_kept_too(tmp_path: Path) -> None:
    file = tmp_path / "mcp.json"
    file.write_text('{"mcpServers": {"files": {"command": "npx"')
    assert read_servers(tmp_path) == {} and len(list(tmp_path.glob("mcp.damaged-*.json"))) == 1
    wrong = {"command": "npx", "args": "not a list", "env": {"TOKEN": KEY}}
    file.write_text(json.dumps({"mcpServers": {"files": wrong, "web": {"url": "http://a.example"}}}))
    write_servers(tmp_path, {"notes": SavedServer(command="notes")})
    assert json.loads(file.read_text())["mcpServers"] == {"files": wrong, "notes": {"command": "notes"}}


async def test_a_key_does_not_go_to_another_server(tmp_path: Path) -> None:
    config = HarnessConfig(global_config_dir=tmp_path, custom_url="http://first.example.com:8000", custom_api_key="sk-first-server", unsloth_api_key="sk-u")
    app = create_app(config)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as page:
        await page.patch("/settings", json={"custom_url": "http://first.example.com:9000", "unsloth_url": "http://localhost:9999"})
        assert (config.custom_api_key, config.unsloth_api_key) == ("sk-first-server", "sk-u")  # the same computers
        await page.patch("/settings", json={"custom_url": "https://second.example.org"})
        assert config.custom_api_key == ""
        await page.patch("/settings", json={"custom_url": "https://third.example.org", "custom_api_key": "sk-third"})
        assert config.custom_api_key == "sk-third"
        assert (await page.patch("/settings", json={"custom_api_key": ""})).json()["custom_api_key_preview"] == ""
    asked: list[tuple[str, str | None]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.host, request.headers.get("authorization")))
        return httpx.Response(200, json={"data": []})

    await OpenAICompatAdapter(config, httpx.AsyncClient(transport=httpx.MockTransport(answer))).list_models()
    assert asked and not any("sk-" in (key or "") for _, key in asked)


def test_the_page_of_the_upgrade_lists_every_new_setting_as_it_is() -> None:
    """It left out 16 of 19 and sent the reader to a switch that was not there."""
    root = Path(__file__).parents[1]
    code = (root / "backend/harnass/config.py").read_text(encoding="utf-8")
    page = (root / "docs/upgrade-0.9.4/settings.md").read_text(encoding="utf-8")
    saved = code[code.index("    # 0.9.4 phase") : code.index("# Keys that are settings of their own")]
    new = set(re.findall(r'^    "(\w+)",$', saved, re.MULTILINE))
    assert {"lsp_enabled", "multi_agent_max_minutes"} <= new <= set(USER_SETTINGS)
    assert [name for name in sorted(new) if f"`{name}`" not in page] == []
    listed = re.findall(r"^\| `(\w+)` \| ([^|]+) \|", page, re.MULTILINE)
    fields = HarnessConfig.model_fields
    assert [name for name, _ in listed if name not in fields] == []  # nothing that does not exist
    words = {True: "on", False: "off", "": "empty"}
    for name, said in listed:
        default = fields[name].default
        usual = words[default] if isinstance(default, bool) or default == "" else f"{default:,}" if isinstance(default, int) else str(default)
        assert (name, said) == (name, usual)
    assert f"**{WARNING_TITLE}**" in page and WARNING_TEXT in page  # the warning is the one that the app shows
