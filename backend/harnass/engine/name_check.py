"""Finds names that exist nowhere: functions nobody wrote, and imports that the other file does not have.

The syntax of such a file is right and the project's tests often do not touch it, so a model says that
it is finished and the program does not even start. Nothing is run here, the files are only read.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import json
import re
import symtable
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, NamedTuple

from harnass.engine.js_names import KNOWN
from harnass.engine.js_scopes import Import, ScriptNames, Use, read_names

_SCRIPTS = frozenset({".js", ".mjs", ".cjs", ".jsx"})
_PAGES = frozenset({".html", ".htm"})
_ENDINGS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".json")
_ALWAYS = KNOWN | frozenset(
    "await async yield let static of get set hasOwnProperty isPrototypeOf propertyIsEnumerable toString valueOf "
    "toLocaleString constructor "
    # What Google Apps Script, Figma, Cloudflare and some other places bring along
    "SpreadsheetApp DocumentApp DriveApp GmailApp UrlFetchApp Logger PropertiesService HtmlService ContentService "
    "ScriptApp Utilities CalendarApp FormApp SlidesApp CacheService LockService Session Browser figma HTMLRewriter "
    "WebSocketPair unsafeWindow imports ARGV".split()
)
_ONLY_NODE = frozenset({"require", "module", "exports", "__dirname", "__filename", "process", "Buffer"})
_PYTHON_NAMES = frozenset(dir(builtins)) | frozenset(
    "__file__ __path__ __class__ __module__ __qualname__ __annotations__ __builtins__ __conditional_annotations__ "
    "reveal_type WindowsError _".split()
)
_BUILD_TOOLS = (
    "vite webpack rollup esbuild parcel react-scripts next @angular/cli snowpack astro gatsby nuxt @sveltejs/kit "
    "@remix-run/dev @vue/cli-service browserify electron nw @tauri-apps/cli @capacitor/core cordova"
).split()
_MAX_FILES = 500
_MAX_SAID = 10

#: Said when two plain scripts of a page have the same name, which always stops the second one
DECLARED_TWICE = "The scripts of a page share their names"


class Missing(NamedTuple):
    file: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.file} line {self.line} {self.what}"


class Script(NamedTuple):
    module: bool
    src: str
    text: str
    line: int  # where the tag begins, or the text if there is one


@dataclass
class Page:
    scripts: list[Script] = field(default_factory=list)
    handlers: list[Use] = field(default_factory=list)  # the code in onclick="..."
    ids: set[str] = field(default_factory=set)
    styles: list[Use] = field(default_factory=list)
    import_map: str = ""


class _PageReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.page = Page()
        self._open: list[str] | None = None
        self._tag = Script(False, "", "", 0)
        self._is_map = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line, given = self.getpos()[0], {k: v or "" for k, v in attrs}
        if given.get("id"):
            self.page.ids.add(given["id"])
        self.page.handlers += [Use(code, line) for name, code in given.items() if name.startswith("on") and code]
        if tag == "link" and "stylesheet" in given.get("rel", "") and given.get("href"):
            self.page.styles.append(Use(given["href"], line))
        if tag == "script":
            kind = given.get("type", "").strip().lower()
            if kind in ("", "module", "importmap", "text/javascript", "application/javascript"):
                self._open, self._tag = [], Script(kind == "module", given.get("src", "").strip(), "", line)
                self._is_map = kind == "importmap"

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            if not self._open:
                self._tag = self._tag._replace(line=self.getpos()[0])
            self._open.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._open is not None:
            text, self._open = "".join(self._open), None
            if self._is_map:
                self.page.import_map += text
            else:
                self.page.scripts.append(self._tag._replace(text=text))


def read_page(text: str) -> Page:
    """Return the scripts of a page, the ids in it and what happens on a click."""
    reader = _PageReader()
    reader.feed(text)
    reader.close()
    return reader.page


def is_foreign(src: str) -> bool:
    """Return whether a script comes from the internet or from somebody else, so that nobody knows its names."""
    return bool(re.match(r"(?:[a-z]+:)?//", src, re.I)) or ".min." in src or "node_modules/" in src or "vendor/" in src


class NameCheck:
    """Reads the web and Python files of a project once, and compares what they use with what is there."""

    def __init__(self, root: Path, files: Iterable[str], texts: Mapping[str, str] | None = None) -> None:
        self.root = root
        known = list(dict.fromkeys(name for name in files if Path(name).suffix.lower() in _SCRIPTS | _PAGES | {".py"}))
        self.files = known[:_MAX_FILES]
        self.partial = len(known) > _MAX_FILES  # then a name can be in a file that was not read
        self._texts = dict(texts or {})
        self._tops: dict[str, set[str] | None] = {}
        self.pages = {n: read_page(self.text(n)) for n in self.files if Path(n).suffix.lower() in _PAGES}
        self.scripts: dict[str, ScriptNames] = {}
        for name in self.files:
            if Path(name).suffix.lower() in _SCRIPTS and (found := read_names(self.text(name))):
                self.scripts[name] = found
        self.builds = self._has_build_tool()
        self.foreign = any(self._is_mystery(n, s) for n, page in self.pages.items() for s in page.scripts)
        self.shared = self._names_of_all_plain_scripts()
        self.in_pages = {name for page in self.pages for name in (page, *self.used_by(page))}

    def text(self, name: str) -> str:
        if name not in self._texts:
            try:
                self._texts[name] = (self.root / name).read_text("utf-8", "replace")
            except OSError:
                self._texts[name] = ""
        return self._texts[name]

    def _is_mystery(self, page: str, script: Script) -> bool:
        """Return whether a page loads a script that can bring any name, such as a library."""
        if not script.src:
            return False
        if is_foreign(script.src):
            return True
        target = self._resolve(page, script.src)
        if target is None:
            return not self._is_plain(script.src)
        return target not in self.scripts or "define.amd" in self.text(target)

    def _has_build_tool(self) -> bool:
        try:
            package = json.loads((self.root / "package.json").read_text("utf-8"))
            used = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
        except (OSError, ValueError, AttributeError, TypeError):
            return False
        return any(tool in used for tool in _BUILD_TOOLS)

    def _names_of_all_plain_scripts(self) -> set[str]:
        """What the scripts of a page share with each other. The names of a module are not among them."""
        shared: set[str] = set()
        for found in self.scripts.values():
            shared |= found.shared | (set() if found.module else found.top)
        for page in self.pages.values():
            shared |= page.ids
            for script in page.scripts:
                if script.text.strip() and (found := read_names(script.text, module=script.module)):
                    shared |= found.shared | (set() if script.module else found.top)
        return shared

    def used_by(self, page: str) -> set[str]:
        """Return all files of the project that a page loads, also through other files."""
        found: set[str] = set()
        work = [(page, s.src) for s in self.pages[page].scripts if s.src]
        work += [(page, style.name) for style in self.pages[page].styles]
        for script in self.pages[page].scripts:
            if script.text.strip() and (names := read_names(script.text, module=script.module)):
                work += [(page, item.source) for item in names.imports]
        while work:
            file, source = work.pop()
            target = self._resolve(file, source) if self._is_plain(source) else None
            if target and target not in found:
                found.add(target)
                names = self.scripts.get(target)
                work += [(target, item.source) for item in names.imports] if names else []
        return found

    # ------------------------------------------------------------------ one file

    def look(self, changed: Iterable[str]) -> list[Missing]:
        """Return what is missing in the changed files, and in those that import something from them."""
        names = set(changed)
        found: list[Missing] = []
        for name in self.files:
            mine = name in names
            if name in self.pages:
                found += self._page(name, only=None if mine else names)
            elif name in self.scripts:
                found += self._imports(name, name, self.scripts[name], 0, None if mine else names)
                if mine:
                    found += self._unknown(name, self.scripts[name], 0)
            elif name.endswith(".py"):
                found += self._python(name, only=None if mine else names)
        return list(dict.fromkeys(found))

    def _page(self, name: str, only: set[str] | None) -> list[Missing]:
        page, found = self.pages[name], []
        for script in page.scripts:
            if script.src:
                found += self._loaded(name, script, only)
            elif script.text.strip() and (names := read_names(script.text, module=script.module)):
                found += self._imports(name, name, names, script.line - 1, only)
                if only is None:
                    found += self._unknown(name, names, script.line - 1)
        if only is None or only & self.used_by(name):
            found += self._declared_twice(name)
        if only is not None:
            return found
        for style in page.styles:
            if not is_foreign(style.name) and self._resolve(name, style.name) is None and self._is_plain(style.name):
                found.append(Missing(name, style.line, f"loads `{style.name}`, which does not exist"))
        if not self.foreign:
            modules = {n for s in page.scripts if s.module for n in self._top_of(name, s)}
            for handler in page.handlers:
                used = read_names(handler.name, module=False)
                for use in used.unknown if used else []:
                    if use.name in modules and use.name not in self.shared:
                        what = f"calls `{use.name}`, but the names of a module are not known to the page"
                        found.append(Missing(name, handler.line, f"{what}. Use addEventListener in the script"))
                    elif use.name not in self.shared | _ALWAYS:
                        found.append(Missing(name, handler.line, f"calls `{use.name}`, which exists nowhere"))
        return found

    def _plain_scripts(self, page: str) -> Iterator[tuple[str, ScriptNames, str, int]]:
        """The scripts of a page that share their names: file, names, text and the lines before it."""
        for script in self.pages[page].scripts:
            if script.module:
                continue
            if not script.src:
                if found := read_names(script.text, module=False):
                    yield page, found, script.text, script.line - 1
            elif (target := self._resolve(page, script.src)) in self.scripts and not self.scripts[target].module:
                yield target, self.scripts[target], self.text(target), 0

    def _declared_twice(self, page: str) -> list[Missing]:
        """A name that is made with `let` or `const` in one plain script stops every other one that has it too."""
        first: dict[str, tuple[str, bool]] = {}
        found = []
        for file, names, text, before in self._plain_scripts(page):
            for name in sorted(names.top):
                other, fixed = first.setdefault(name, (file, name in names.fixed))
                if other != file and (fixed or name in names.fixed):
                    made = re.search(rf"\b(?:let|const|var|class|function)\b[^;\n]*?(?<![\w$]){re.escape(name)}(?![\w$])", text)
                    line = text[: made.start()].count("\n") + 1 if made else 1
                    what = f"declares `{name}`, which {other} has too. {DECLARED_TWICE}"
                    how = "so this script does not run at all. Use the one that is there, or choose another name"
                    found.append(Missing(file, line + before, f"{what}, {how}"))
        return found

    def uses_without_import(self) -> list[tuple[str, str, str]]:
        """What no import shows: the files a page loads, and the names that plain scripts take from each other."""
        makers = {n: file for file, found in self.scripts.items() if not found.module for n in found.top}
        links = [(page, target, "") for page in self.pages for target in self._loads(page)]
        used = [(file, use.name) for file, found in self.scripts.items() for use in found.unknown]
        for page, facts in self.pages.items():
            for script in facts.scripts:
                if script.text.strip() and (found := read_names(script.text, module=script.module)):
                    used += [(page, use.name) for use in found.unknown]
        return links + [(file, makers[name], name) for file, name in used if makers.get(name, file) != file]

    def _loads(self, page: str) -> list[str]:
        named = [s.src for s in self.pages[page].scripts if s.src]
        for script in self.pages[page].scripts:
            if script.module and script.text.strip() and (found := read_names(script.text, module=True)):
                named += [item.source for item in found.imports]
        targets = [self._resolve(page, source) for source in named if self._is_plain(source)]
        return [target for target in dict.fromkeys(targets) if target]

    def _top_of(self, page: str, script: Script) -> set[str]:
        if script.src:
            target = self._resolve(page, script.src)
            return self.scripts[target].top if target in self.scripts else set()
        found = read_names(script.text, module=True)
        return found.top if found else set()

    def _loaded(self, page: str, script: Script, only: set[str] | None) -> list[Missing]:
        if is_foreign(script.src) or not self._is_plain(script.src):
            return []
        target = self._resolve(page, script.src)
        if target is None:
            if only is not None:
                return []
            return [Missing(page, script.line, f"loads `{script.src}`, which does not exist{self._near(page, script.src)}")]
        names = self.scripts.get(target)
        if names and names.module and not script.module and (only is None or target in only):
            what = f"loads `{script.src}` as a plain script, but that file uses `import` or `export`. Take them out"
            why = 'the scripts of a page know the names of each other. With type="module" the page needs a server'
            return [Missing(page, script.line, f"{what}: {why}, and a double click no longer works")]
        return []

    def _unknown(self, file: str, names: ScriptNames, before: int) -> list[Missing]:
        if self.foreign or (self.partial and not names.module):  # a library from elsewhere can bring any name
            return []
        found = []
        for use in names.unknown:
            if use.name in _ONLY_NODE and file in self.in_pages and not self.builds:
                what = f"uses `{use.name}`, which only Node knows and no browser"
                found.append(Missing(file, use.line + before, f"{what}. The scripts of a page know the names of each other"))
                continue
            if use.name in self.shared or use.name in _ALWAYS or use.name.startswith(("__", "GM_")):
                continue
            if self.builds and use.name.isupper():  # put in by the build
                continue
            found.append(Missing(file, use.line + before, f"uses `{use.name}`, {self._why(file, names, use.name)}"))
        return found

    def _why(self, file: str, names: ScriptNames, wanted: str) -> str:
        if wanted in names.inner:
            return "which is only known inside another function"
        for other, theirs in self.scripts.items():
            if other != file and theirs.module and wanted in theirs.top:
                has_it = theirs.exports is not None and wanted in theirs.exports
                return f"which is not imported. It is in {other}" + ("" if has_it else ", but without `export`")
        known = names.top | names.inner
        for owner in sorted(known, key=len, reverse=True):
            rest = wanted.removeprefix(owner)
            if len(owner) > 1 and rest != wanted and rest[:1].isupper():
                used_as_object = re.search(rf"\b{re.escape(owner)}\.\w", self.text(file))
                meant = f"{owner}.{rest[0].lower()}{rest[1:]}" if used_as_object else owner
                return f"which exists nowhere. Did you mean `{meant}`?"
        near = difflib.get_close_matches(wanted, known | KNOWN, 1, 0.84)
        return "which exists nowhere" + (f". Did you mean `{near[0]}`?" if near else "")

    # ------------------------------------------------------------------ imports

    @staticmethod
    def _is_plain(source: str) -> bool:
        """Leave out what only a server or a build tool can find."""
        return not source.startswith(("/", "@", "~", "#", "data:", "blob:")) and not re.search(r"[{}%$<>]", source)

    def find(self, file: str, source: str) -> str | None:
        """Return the file of the project that an address means, if it is one."""
        return self._resolve(file, source) if self._is_plain(source) and "//" not in source else None

    def _resolve(self, file: str, source: str) -> str | None:
        """Return the file of the project that `source` means, seen from `file`."""
        plain = re.sub(r"[?#].*$", "", source)
        start = self.root / Path(file).parent / plain
        tries = [start, *(start.with_name(start.name + end) for end in _ENDINGS)]
        if start.suffix in (".js", ".jsx"):  # TypeScript writes the name of what it will become
            tries += [start.with_suffix(".ts"), start.with_suffix(".tsx")]
        tries += [start / f"index{end}" for end in _ENDINGS]
        for path in tries:
            if path.is_file():
                try:
                    return path.resolve().relative_to(self.root.resolve()).as_posix()
                except ValueError:
                    return str(path)
        return None

    def _near(self, file: str, source: str) -> str:
        wanted = Path(source).name
        near = difflib.get_close_matches(wanted, [Path(n).name for n in self.files], 1, 0.7)
        return f". There is `{near[0]}`" if near and near[0] != wanted else ""

    def _imports(self, file: str, shown: str, names: ScriptNames, before: int, only: set[str] | None) -> list[Missing]:
        found = []
        for item in names.imports:
            if not item.source.startswith(("./", "../")) or not self._is_plain(item.source):
                continue
            target = self._resolve(file, item.source)
            if target is None:
                if only is None and not self._is_made_later(item):
                    what = f"imports `{item.source}`, which does not exist{self._near(file, item.source)}"
                    found.append(Missing(shown, item.line + before, what))
                continue
            if only is not None and target not in only:
                continue
            has = self._exports_of(target)
            if has is None:
                continue
            for use in item.names:
                if use.name not in has and use.name != "*":
                    what = f"imports `{use.name}` from {item.source}, {self._why_not(target, has, use.name)}"
                    found.append(Missing(shown, use.line + before, what))
        return found

    @staticmethod
    def _is_made_later(item: Import) -> bool:
        return bool(re.search(r"\.(?:css|scss|svg|png|jpe?g|gif|wasm|json)\b|generated|/dist/|/build/", item.source))

    def _exports_of(self, file: str, seen: frozenset[str] = frozenset()) -> set[str] | None:
        """Everything a file exports, also through `export * from`. Nothing certain gives None."""
        names = self.scripts.get(file)
        if names is None or names.exports is None or file in seen or not names.module:
            return None
        has = set(names.exports)
        for source in names.export_all:
            target = self._resolve(file, source)
            more = self._exports_of(target, seen | {file}) if target else None
            if more is None:
                return None
            has |= more - {"default"}
        return has

    def _why_not(self, target: str, has: set[str], wanted: str) -> str:
        theirs = self.scripts[target]
        if wanted == "default":
            return f"which has no default export. It has {_list(has)}"
        elsewhere = [n for n, names in self.scripts.items() if n != target and wanted in (names.exports or ())]
        if elsewhere:
            return f"which does not have it. It is in {elsewhere[0]}"
        if wanted in theirs.top:
            return "where it has no `export`"
        if wanted in theirs.inner:
            return "where it is inside another function. Move it out of there and export it"
        return f"which does not have it. It has {_list(has)}"

    # ------------------------------------------------------------------ Python

    def _python_has(self, name: str) -> set[str] | None:
        if name not in self._tops:
            self._tops[name] = _python_top(self.text(name))
        return self._tops[name]

    def _python(self, name: str, only: set[str] | None) -> list[Missing]:
        text = self.text(name)
        if only is not None and not any((Path(n).parent.name if n.endswith("__init__.py") else Path(n).stem) in text for n in only):
            return []
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return []
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and not any(alias.name == "*" for alias in node.names):
                target = self._module(name, node)
                if target is None or (only is not None and target not in only):
                    continue
                has = self._python_has(target)
                if has is None:
                    continue
                folder = (self.root / target).parent if target.endswith("__init__.py") else None
                for alias in node.names:
                    if alias.name in has or (folder and any(folder.glob(f"{alias.name}*"))):  # a part of the package
                        continue
                    what = f"imports `{alias.name}` from {target}, which does not have it. It has {_list(has)}"
                    found.append(Missing(name, node.lineno, what))
        if only is None:
            found += [Missing(name, use.line, f"uses `{use.name}`, which is defined nowhere") for use in unknown_in_python(text)]
        return found

    def _module(self, file: str, node: ast.ImportFrom) -> str | None:
        parts = (node.module or "").split(".") if node.module else []
        beside = (self.root / file).parent
        starts = [self.root, self.root / "src"]
        if not (beside / "__init__.py").is_file():  # a script on its own finds the files next to it
            starts.append(beside)
        if not node.level and parts[0] in sys.stdlib_module_names:
            return None
        if node.level:
            folder = self.root / Path(file).parent
            for _ in range(node.level - 1):
                folder = folder.parent
            starts = [folder]
        for start in starts:
            path = start.joinpath(*parts)
            for candidate in (path.with_suffix(".py") if parts else path / "__init__.py", path / "__init__.py"):
                if candidate.is_file() and candidate.is_relative_to(self.root):
                    return candidate.relative_to(self.root).as_posix()
        return None


def _list(names: Iterable[str]) -> str:
    some = sorted(n for n in names if not n.startswith("_"))
    if not some:
        return "nothing"
    return ", ".join(some[:8]) + (f" and {len(some) - 8} more" if len(some) > 8 else "")


def _python_top(text: str) -> set[str] | None:
    """The names of a Python file, or nothing when it makes them while it runs."""
    try:
        table = symtable.symtable(text, "<file>", "exec")
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    if _is_dynamic(tree):
        return None
    return _made_in(table) | {"__name__", "__doc__", "__file__"}


def _is_dynamic(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("exec", "globals", "vars"):
            return True
    return any(isinstance(n, ast.FunctionDef) and n.name == "__getattr__" for n in tree.body)


def _made_in(table: symtable.SymbolTable) -> set[str]:
    """What the file itself makes, also inside functions with `global`."""
    made = {s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    work = list(table.get_children())
    while work:
        part = work.pop()
        made |= {s.get_name() for s in part.get_symbols() if s.is_declared_global() and (s.is_assigned() or s.is_imported())}
        work += part.get_children()
    return made


def unknown_in_python(text: str) -> list[Use]:
    """Return the names a Python file uses, but neither makes, imports nor gets from Python itself."""
    try:
        tree = ast.parse(text)
        table = symtable.symtable(text, "<file>", "exec")
    except (SyntaxError, ValueError, RecursionError):
        return []
    if _is_dynamic(tree) or "NameError" in text:
        return []
    made = _made_in(table) | _PYTHON_NAMES
    wanted: set[str] = set()
    work = [table]
    while work:
        part = work.pop()
        for symbol in part.get_symbols():
            if symbol.is_referenced() and symbol.get_name() not in made and (part is table or (symbol.is_global() and not symbol.is_local())):
                wanted.add(symbol.get_name())
        work += part.get_children()
    lines: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in wanted:
            lines[node.id] = min(node.lineno, lines.get(node.id, node.lineno))
    return sorted((Use(name, line) for name, line in lines.items()), key=lambda use: use.line)


def missing_names(
    root: Path, files: Iterable[str], changed: Iterable[str], before: Mapping[str, str | None] | None = None
) -> list[str]:
    """Return one line for each name that is missing in the changed files.

    `before` holds the old text of files that were there already. What was missing then is not said again.
    """
    changed = list(changed)
    names = [*changed, *files]  # in a very large project, not all of them are read
    found = NameCheck(root, names).look(changed)
    old = {name: text for name, text in (before or {}).items() if text is not None}
    if found and old:
        known = {(m.file, m.what) for m in NameCheck(root, names, old).look(old)}
        found = [m for m in found if (m.file, m.what) not in known]
    said = [str(m) for m in sorted(found, key=lambda m: (m.file, m.line))]
    return said[:_MAX_SAID] + ([f"and {len(said) - _MAX_SAID} more of this kind"] if len(said) > _MAX_SAID else [])


def lsp_missing(found: Iterable[Any], changed: Mapping[str, set[int] | None], said: Iterable[str] = ()) -> list[str]:
    """One line for each place where an installed language server found a name that exists nowhere or a call with
    the wrong number of arguments (see tools/lsp.py `is_semantic`).

    `changed` holds the lines that changed in each file, or None for a file that is new. Mistakes on other lines
    were there before. A place that `said` names already is not named twice.
    """
    told = {match[1] for line in said if (match := re.match(r"(.+? line \d+)(?!\d)", line))}
    lines = []
    for item in sorted(found, key=lambda d: (d.path, d.line)):
        if item.path not in changed or (changed[item.path] is not None and item.line not in changed[item.path]):
            continue
        place = f"{item.path} line {item.line}"
        if place in told:
            continue
        told.add(place)
        what = f"may have a mistake ({item.source}: {item.message.splitlines()[0][:200]})"  # it can be wrong
        lines.append(str(Missing(item.path, item.line, what)))
    return lines[:_MAX_SAID]
