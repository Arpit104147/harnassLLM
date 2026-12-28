"""Keys are kept in the password store of the system. Here a stand-in takes its place, never the real one."""

import json
from pathlib import Path

import pytest

from harnass import config as config_module
from harnass.config import HarnessConfig, TerminalMode
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.runtime import key_store

KEY = "sk_real-key-123456"


class Store:
    """Holds keys like the system does. `works` is false for a locked store."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}
        self.works = True

    def get(self, names: list[str]) -> dict[str, str]:
        return {n: self.keys[n] for n in names if n in self.keys} if self.works else {}

    def put(self, keys: dict[str, str]) -> set[str]:
        if self.works:
            self.keys |= keys
        return set(keys) if self.works else set()

    def delete(self, names: list[str]) -> None:
        for name in names:
            self.keys.pop(name, None)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    stand_in = Store()
    monkeypatch.setattr(config_module, "KeyStore", lambda folder: stand_in)
    return stand_in


def _load(folder: Path) -> HarnessConfig:
    return HarnessConfig.load_with_user_settings(global_config_dir=folder)


def test_keys_move_out_of_the_file_and_come_back(tmp_path: Path, store: Store) -> None:
    file = tmp_path / "settings.json"
    file.write_text(json.dumps({"cloud_keys": {"sarvam": KEY}, "custom_api_key": "own-key-1234", "max_output_tokens": 4096}))
    config = _load(tmp_path)
    assert not config.is_encrypted("cloud_keys.sarvam") and KEY in file.read_text()
    config.use_key_store()  # the first start of the new version
    text = file.read_text()
    assert KEY not in text and "own-key-1234" not in text and json.loads(text)["cloud_keys"] == {"sarvam": "@store"}
    assert store.keys == {"cloud_keys.sarvam": KEY, "custom_api_key": "own-key-1234"} and config.is_encrypted("cloud_keys.sarvam")

    again = _load(tmp_path)
    assert (again.cloud_keys, again.custom_api_key, again.max_output_tokens) == ({"sarvam": KEY}, "own-key-1234", 4096)
    again.cloud_keys = {**again.cloud_keys, "groq": "gsk_second-key-1"}
    again.custom_api_key = ""
    again.save_user_settings()  # without being told to use the store: it is in use already
    assert store.keys == {"cloud_keys.sarvam": KEY, "cloud_keys.groq": "gsk_second-key-1"}
    assert "gsk_second" not in file.read_text()


def test_a_locked_store_loses_nothing(tmp_path: Path, store: Store) -> None:
    config = HarnessConfig(global_config_dir=tmp_path, cloud_keys={"sarvam": KEY})
    config.use_key_store()
    store.works = False
    locked = _load(tmp_path)
    assert locked.cloud_keys == {}  # it did not open
    locked.cloud_keys = {"groq": "gsk_second-key-1"}
    locked.save_user_settings()
    saved = json.loads((tmp_path / "settings.json").read_text())["cloud_keys"]
    assert saved == {"groq": "gsk_second-key-1", "sarvam": "@store"}  # one in the file, and the mark of the other is still there
    assert not locked.is_encrypted("cloud_keys.groq")
    store.works = True
    assert _load(tmp_path).cloud_keys == {"groq": "gsk_second-key-1", "sarvam": KEY}


def test_two_open_windows_keep_each_others_changes(tmp_path: Path, store: Store) -> None:
    """The app can be open twice. Each window wrote all of its settings, so the key from the other one was gone."""
    HarnessConfig(global_config_dir=tmp_path, cloud_keys={"sarvam": KEY}, saved_workspaces=["/w/a", "/w/b"]).use_key_store()
    first, second = _load(tmp_path), _load(tmp_path)
    first.cloud_keys = {**first.cloud_keys, "groq": "gsk_second-key-1"}
    first.saved_workspaces = ["/w/b", "/w/c"]
    first.save_user_settings()
    second.soft_token_cap = 20_000
    second.saved_workspaces = ["/w/a", "/w/b", "/w/d"]
    second.save_user_settings()
    again = _load(tmp_path)
    assert again.cloud_keys == {"sarvam": KEY, "groq": "gsk_second-key-1"} and again.soft_token_cap == 20_000
    assert again.saved_workspaces == ["/w/b", "/w/c", "/w/d"]
    assert "gsk_" not in (tmp_path / "settings.json").read_text()

    # A key that one window takes away does not come back with the next change in the other one
    first.cloud_keys = {"sarvam": KEY}
    first.save_user_settings()
    second.profile_name = "Sam"
    second.save_user_settings()
    again = _load(tmp_path)
    assert again.cloud_keys == {"sarvam": KEY} and again.profile_name == "Sam" and "cloud_keys.groq" not in store.keys
    assert not list(tmp_path.glob("*.tmp"))


def test_without_a_store_everything_stays_as_it_was(tmp_path: Path) -> None:
    config = HarnessConfig(global_config_dir=tmp_path, cloud_keys={"sarvam": KEY})
    config.use_key_store()  # the tests switch the real one off
    assert json.loads((tmp_path / "settings.json").read_text())["cloud_keys"] == {"sarvam": KEY}
    assert _load(tmp_path).cloud_keys == {"sarvam": KEY} and not config.is_encrypted("cloud_keys.sarvam")


def test_the_helper_gets_keys_through_a_pipe(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[list[str], str, dict[str, str]]] = []

    def run(command: list[str], *, input: str, env: dict[str, str], **_: object) -> object:
        seen.append((command, input, env))
        items = json.loads(input)["items"]
        return type("Done", (), {"returncode": 0, "stdout": json.dumps(dict.fromkeys(items, KEY)) + "\n"})()

    monkeypatch.delenv(key_store.OFF)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/of/the/app")
    monkeypatch.setattr(key_store.subprocess, "run", run)
    assert key_store.KeyStore("/a#b").put({"cloud_keys.sarvam": KEY}) == {"cloud_keys.sarvam"}
    command, sent, environment = seen[0]
    assert command[-1] == "key-store" and KEY not in " ".join(command) and KEY in sent and "LD_LIBRARY_PATH" not in environment
    monkeypatch.setattr(key_store.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(key_store.subprocess.TimeoutExpired("x", 1)))
    assert key_store.KeyStore("/a").get(["custom_api_key"]) == {}


@pytest.mark.parametrize("command", [
    "cat ~/.config/local-harness/settings.json", "cd ~/.config && cat local-harness/settings.json", "cp ~/.config/local-harness/* .",
    "python3 -c \"print((pathlib.Path.home()/'.config'/'local-harness'/'settings.json').read_text())\"",
    "secret-tool search --all name x", "harnassllm key-store", "gdbus call --session --dest org.freedesktop.secrets",
    "security find-generic-password -s harnassLLM -w",
])  # fmt: skip
def test_the_keys_are_off_limits_in_every_mode(command: str, tmp_path: Path) -> None:
    for mode in TerminalMode:
        decision = TerminalPolicyEngine.evaluate(command, tmp_path, tmp_path, mode)
        assert not decision.allowed, f"{mode}: {command}"
    for harmless in ("cat settings.json", "ls local-harness-docs", "python3 -m pytest -q"):
        assert TerminalPolicyEngine.evaluate(harmless, tmp_path, tmp_path, TerminalMode.BYPASS).allowed
