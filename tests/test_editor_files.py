"""The routes of the editor: the tree, reading, saving, and new, renamed and deleted files."""

import errno
import os
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig
from harnass.server import create_app, routes_files


class Editor:
    def __init__(self, client: httpx.AsyncClient, project: Path, outside: Path) -> None:
        self.client, self.project, self.outside = client, project, outside

    async def get(self, route: str, path: str = "", **more: object) -> httpx.Response:
        params = {"workspace_root": str(self.project), "path": path, **more}
        return await self.client.get(f"/files/{route}", params=params)

    async def post(self, route: str, **body: object) -> httpx.Response:
        return await self.client.post(f"/files/{route}", json={"workspace_root": str(self.project), **body})

    async def read(self, path: str) -> dict:
        response = await self.get("read", path)
        assert response.status_code == 200, response.text
        return response.json()

    async def save(self, path: str, text: str, version: str, **more: object) -> httpx.Response:
        body = {"workspace_root": str(self.project), "path": path, "text": text, "version": version, **more}
        return await self.client.put("/files/save", json=body)


@pytest.fixture
async def editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Editor]:
    project, outside = tmp_path / "project", tmp_path / "outside"
    (project / "src").mkdir(parents=True)
    (project / "node_modules").mkdir()
    outside.mkdir()
    (project / "src" / "app.py").write_text("one\ntwo\n", encoding="utf-8")
    (outside / "other.txt").write_text("not yours\n", encoding="utf-8")
    (project / "way_out").symlink_to(outside)
    (project / "file_out").symlink_to(outside / "other.txt")
    (project / "file_in").symlink_to(project / "src" / "app.py")

    def trash(path: Path) -> bool:
        """Stands for the trash, so that no test puts anything into the real one."""
        (tmp_path / "trash").mkdir(exist_ok=True)
        os.rename(path, tmp_path / "trash" / path.name)
        return True

    monkeypatch.setattr(routes_files, "move_to_trash", trash)
    config = HarnessConfig(workspace_root=project, global_config_dir=tmp_path / "global", auto_index_graph=False)
    app = create_app(config)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield Editor(client, project, outside)


async def test_one_folder_of_the_tree_is_listed(editor: Editor) -> None:
    top = (await editor.get("folder")).json()
    assert [e["name"] for e in top["entries"]] == ["src", "way_out", "file_in", "file_out"]
    assert {e["name"] for e in top["entries"] if e["outside"]} == {"way_out", "file_out"}
    shown = (await editor.get("folder", hidden=True)).json()
    assert "node_modules" in [e["name"] for e in shown["entries"]]
    inside = (await editor.get("folder", "src")).json()
    assert inside["entries"] == [{"name": "app.py", "path": "src/app.py", "folder": False, "outside": False}]


async def test_only_a_known_project_is_opened(editor: Editor) -> None:
    for root in (str(editor.outside), str(editor.project / "src"), "/", ""):
        response = await editor.client.get("/files/read", params={"workspace_root": root, "path": "other.txt"})
        assert response.status_code == 403, root


@pytest.mark.parametrize(
    "path",
    ["../outside/other.txt", "src/../../outside/other.txt", "way_out/other.txt", "file_out", "~/x", "a\x00b"],
)
async def test_nothing_outside_the_project_can_be_reached(editor: Editor, path: str) -> None:
    other = editor.outside / "other.txt"
    absolute = str(other)
    for wanted in (path, absolute):
        answers = [
            await editor.get("read", wanted),
            await editor.get("raw", wanted),
            await editor.get("folder", wanted),
            await editor.save(wanted, "changed", "x"),
            await editor.post("new", path=wanted),
            await editor.post("rename", path=wanted, new_path="mine.txt"),
            await editor.post("rename", path="src/app.py", new_path=wanted),
            await editor.post("delete-info", path=wanted),
            await editor.post("delete", path=wanted, permanent=True),
        ]
        for answer in answers:
            assert answer.status_code in (400, 403, 404), (wanted, answer.url, answer.text)
        assert (await editor.post("versions", paths=[wanted])).json()["versions"][wanted] is None
    assert other.read_text(encoding="utf-8") == "not yours\n"
    assert sorted(p.name for p in editor.outside.iterdir()) == ["other.txt"]
    assert (editor.project / "src" / "app.py").exists()


async def test_the_project_itself_cannot_be_renamed_or_deleted(editor: Editor) -> None:
    for path in ("", "."):
        assert (await editor.post("delete", path=path, permanent=True)).status_code == 400
        assert (await editor.post("rename", path=path, new_path="x")).status_code == 400
    assert editor.project.is_dir()


@pytest.mark.parametrize(
    ("raw", "encoding", "ending"),
    [
        ("héllo\nworld\n".encode(), "utf-8", "lf"),
        ("\ufeffhéllo\r\nworld\r\n".encode(), "utf-8-sig", "crlf"),
        ("héllo\r\nworld".encode("cp1252"), "cp1252", "crlf"),
    ],
)
async def test_saving_keeps_encoding_line_endings_and_rights(
    editor: Editor, raw: bytes, encoding: str, ending: str
) -> None:
    path = editor.project / "text.txt"
    path.write_bytes(raw)
    path.chmod(0o750)
    opened = await editor.read("text.txt")
    assert (opened["encoding"], opened["line_ending"]) == (encoding, ending)
    assert "\r" not in opened["text"] and opened["text"].startswith("héllo\n")
    saved = await editor.save("text.txt", opened["text"], opened["version"])
    assert saved.status_code == 200
    assert path.read_bytes() == raw
    again = await editor.save("text.txt", "new\n" + opened["text"], saved.json()["version"])
    assert again.status_code == 200
    bom = "\ufeff".encode() if encoding == "utf-8-sig" else b""
    newline = b"\r\n" if ending == "crlf" else b"\n"
    assert path.read_bytes() == bom + b"new" + newline + raw[len(bom) :]
    assert path.stat().st_mode & 0o777 == 0o750


async def test_mixed_line_endings_stay_where_the_lines_stay(editor: Editor) -> None:
    path = editor.project / "mixed.txt"
    path.write_bytes(b"a\r\nb\nc\r\nd\r\ne\n")
    opened = await editor.read("mixed.txt")
    assert opened["line_ending"] == "mixed"
    assert (await editor.save("mixed.txt", "a\nb\nC\nd\ne\n", opened["version"])).status_code == 200
    assert path.read_bytes() == b"a\r\nb\nC\r\nd\r\ne\n"


async def test_a_sign_that_the_encoding_does_not_have_is_said(editor: Editor) -> None:
    path = editor.project / "old.txt"
    path.write_bytes("caf\xe9\n".encode("cp1252"))
    opened = await editor.read("old.txt")
    refused = await editor.save("old.txt", "café 🙂\n", opened["version"])
    assert refused.status_code == 422 and "Windows-1252" in refused.json()["detail"]
    saved = await editor.save("old.txt", "café 🙂\n", opened["version"], utf8=True)
    assert saved.json()["encoding"] == "utf-8"
    assert path.read_text(encoding="utf-8") == "café 🙂\n"


async def test_a_file_that_changed_on_disk_is_not_overwritten(editor: Editor) -> None:
    opened = await editor.read("src/app.py")
    path = editor.project / "src" / "app.py"
    path.write_text("changed by the model\n", encoding="utf-8")
    refused = await editor.save("src/app.py", "mine\n", opened["version"])
    assert refused.status_code == 409
    assert path.read_text(encoding="utf-8") == "changed by the model\n"
    now = (await editor.post("versions", paths=["src/app.py", "gone.py"])).json()["versions"]
    assert now["gone.py"] is None and now["src/app.py"] != opened["version"]
    assert (await editor.save("src/app.py", "mine\n", now["src/app.py"])).status_code == 200
    path.unlink()
    assert (await editor.save("src/app.py", "mine\n", now["src/app.py"])).status_code == 409


async def test_a_file_without_write_rights_is_left_alone(editor: Editor) -> None:
    path = editor.project / "src" / "app.py"
    path.chmod(0o444)
    opened = await editor.read("src/app.py")
    assert opened["writable"] is False
    refused = await editor.save("src/app.py", "mine\n", opened["version"])
    assert refused.status_code == 403
    assert path.read_text(encoding="utf-8") == "one\ntwo\n"


async def test_a_full_disk_leaves_the_file_as_it_was(editor: Editor, monkeypatch: pytest.MonkeyPatch) -> None:
    opened = await editor.read("src/app.py")

    def full(_: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(routes_files.os, "fsync", full)
    refused = await editor.save("src/app.py", "x" * 100_000, opened["version"])
    assert refused.status_code == 507
    assert (editor.project / "src" / "app.py").read_text(encoding="utf-8") == "one\ntwo\n"
    assert os.listdir(editor.project / "src") == ["app.py"]


async def test_saving_through_a_link_in_the_project_keeps_the_link(editor: Editor) -> None:
    opened = await editor.read("file_in")
    assert (await editor.save("file_in", "new\n", opened["version"])).status_code == 200
    assert (editor.project / "file_in").is_symlink()
    assert (editor.project / "src" / "app.py").read_text(encoding="utf-8") == "new\n"


async def test_what_cannot_be_edited_is_named(editor: Editor) -> None:
    (editor.project / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00rest")
    (editor.project / "data.bin").write_bytes(b"ab\x00cd")
    (editor.project / "big.txt").write_bytes(b"a" * (routes_files.MAX_TEXT_BYTES + 1))
    os.mkfifo(editor.project / "pipe")
    assert [(await editor.read(n))["kind"] for n in ("pic.png", "data.bin", "big.txt")] == ["image", "binary", "large"]
    assert (await editor.get("read", "pipe")).status_code == 400
    picture = await editor.get("raw", "pic.png")
    assert picture.headers["content-type"] == "image/png"
    assert (await editor.get("raw", "data.bin")).status_code == 400


async def test_new_rename_and_delete(editor: Editor) -> None:
    assert (await editor.post("new", path="lib/util.py")).status_code == 200
    assert (await editor.post("new", path="lib/util.py")).status_code == 409
    assert (await editor.post("new", path="docs", folder=True)).status_code == 200
    assert (await editor.post("rename", path="lib/util.py", new_path="src/app.py")).status_code == 409
    assert (await editor.post("rename", path="lib/util.py", new_path="lib/tool.py")).status_code == 200
    assert (await editor.post("rename", path="lib", new_path="lib/inside")).status_code == 400
    assert (await editor.post("delete-info", path="lib")).json() == {"folder": True, "files": 1}
    # The question named another number of files
    assert (await editor.post("delete", path="lib")).status_code == 409
    assert (await editor.post("delete", path="lib", files=1)).status_code == 204
    assert not (editor.project / "lib").exists()
    assert (await editor.post("delete", path="docs")).status_code == 204
    # Deleting a link leaves what it points to
    assert (await editor.post("delete", path="file_in")).status_code == 204
    assert (editor.project / "src" / "app.py").exists()


async def test_without_a_trash_the_page_has_to_ask_again(editor: Editor, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes_files, "move_to_trash", lambda _: False)
    assert (await editor.post("delete", path="src/app.py")).status_code == 501
    assert (editor.project / "src" / "app.py").exists()
    assert (await editor.post("delete", path="src/app.py", permanent=True)).status_code == 204
    assert not (editor.project / "src" / "app.py").exists()


async def test_the_trash_of_the_system_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert routes_files.move_to_trash(tmp_path) is False
