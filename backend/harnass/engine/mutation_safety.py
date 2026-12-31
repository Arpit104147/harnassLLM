"""Which functions never get a deliberate mistake, worked out from the code alone. Nothing is run here.

The code with a mistake in it really runs, in a copy. So a function that deletes, moves or writes files, starts
programs or talks to a database or the network is left as it is. So is every function that calls one, and
whatever such a function decides by. Names count wherever they come from: rather leave out ten functions too
many than run one that should have been left out.
"""

from __future__ import annotations

import ast
import bisect
import itertools
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

CHANGES, DESTROYS = 1, 2  # writes or talks to something outside | deletes, moves or starts programs
_MAX_FILES = 3_000
_MAX_CHARS = 8_000_000  # of all code together
_MAX_FILE_CHARS = 300_000  # longer ones are bundles that a tool made


@dataclass
class Unit:
    """A function, or a statement outside of all functions, with the names it uses."""

    name: str  # by which others call it. A class for what runs when it is made
    file: str
    start: int = 0
    end: int = 0
    first: int = 0  # its first line
    last: int = 0
    uses: set[str] = field(default_factory=set)
    decides: set[str] = field(default_factory=set)  # names in its conditions, and in where it writes to
    risk: int = 0
    makes: set[str] = field(default_factory=set)  # the names that a statement outside of functions gives a value
    passes: list[tuple[set[str], set[str]]] = field(default_factory=list)  # what it calls with other names in brackets
    test: bool = False
    code: bool = True  # False: only says where a value comes from


class TooMuchCode(Exception):
    pass


class CodeMap:
    """All units of a project, and which of them must stay as they are."""

    def __init__(self, units: Iterable[Unit]) -> None:
        self.units = list(units)
        self._by_file: dict[str, list[Unit]] = {}
        for unit in self.units:
            if unit.code:
                self._by_file.setdefault(unit.file, []).append(unit)
        own = [unit for unit in self.units if not unit.test]
        risk = _spread(own)
        helpers: set[str] = set()
        for unit in self.units:
            found = max([unit.risk, *(risk.get(name, 0) for name in unit.uses)])
            if found:
                helpers |= unit.uses if found == DESTROYS and not unit.test else unit.decides
                for called, given in unit.passes:  # `each(files, delete)`: now `each` decides
                    if any(name in risk for name in given):
                        helpers |= called | given
        helpers = _with_all_they_use(own, helpers)
        self.risky = {id(u) for u in own if u.risk or any(name in risk for name in u.uses)}
        self.risky |= {id(u) for u in own if u.name in helpers}

    def at(self, file: str, place: int) -> Unit | None:
        """The innermost unit around a place in a file."""
        around = [unit for unit in self._by_file.get(file, ()) if unit.start <= place < unit.end]
        return min(around, key=lambda unit: unit.end - unit.start, default=None)

    def may_change(self, unit: Unit) -> bool:
        return id(unit) not in self.risky

    def changed(self, lines: dict[str, set[int] | None]) -> list[Unit]:
        """The units with a new or changed line in them. None means a whole file."""
        found: dict[int, Unit] = {}
        for file, numbers in lines.items():
            units = self._by_file.get(file, [])
            if numbers is None:
                found |= {id(unit): unit for unit in units}
                continue
            for number in numbers:
                around = [unit for unit in units if unit.first <= number <= unit.last]
                if around:
                    unit = min(around, key=lambda u: (u.last - u.first, u.end - u.start))
                    found[id(unit)] = unit
        return list(found.values())


def _spread(units: list[Unit]) -> dict[str, int]:
    """The risk of each name: its own, or that of anything it uses."""
    risk: dict[str, int] = {}
    for unit in units:
        if unit.risk and unit.name:
            risk[unit.name] = max(unit.risk, risk.get(unit.name, 0))
    users: dict[str, list[Unit]] = {}
    for unit in units:
        for name in unit.uses:
            users.setdefault(name, []).append(unit)
    work = list(risk)
    while work:
        name = work.pop()
        for unit in users.get(name, ()):
            if unit.name and risk.get(unit.name, 0) < risk[name]:
                risk[unit.name] = risk[name]
                work.append(unit.name)
    return risk


def _with_all_they_use(units: list[Unit], names: set[str]) -> set[str]:
    by_name: dict[str, list[Unit]] = {}
    for unit in units:
        if unit.name:
            by_name.setdefault(unit.name, []).append(unit)
    found, work = set(names), [name for name in names if name in by_name]
    while work:
        for unit in by_name[work.pop()]:
            new = unit.uses - found
            found |= new
            work += [name for name in new if name in by_name]
    return found


def read_code(files: Iterable[tuple[str, Path]]) -> CodeMap:
    """Read the Python, JavaScript and TypeScript files, given by name and place."""
    units: list[Unit] = []
    total = 0
    for count, (name, path) in enumerate(files):
        try:
            text = path.read_bytes().decode("utf-8-sig", "replace")
        except OSError:
            continue
        python = path.suffix.lower() == ".py"
        if ".min." in name or (len(text) > _MAX_FILE_CHARS and not python):
            continue  # a library in one file
        total += min(len(text), _MAX_FILE_CHARS)
        if count >= _MAX_FILES or total > _MAX_CHARS:
            raise TooMuchCode
        units += units_of(name, text) if len(text) <= _MAX_FILE_CHARS else _unknown(name, text)
    return CodeMap(units)


def _unknown(name: str, text: str) -> list[Unit]:
    """Nobody knows what this code does, so nothing that uses it may be changed."""
    return [Unit(n, name, risk=DESTROYS) for n in re.findall(r"\b(?:def|class|function)\s+(\w+)", text)]


def units_of(name: str, text: str) -> list[Unit]:
    from harnass.engine.verification import is_test_file  # it needs the checks, which need the tools

    suffix = Path(name).suffix.lower()
    test = is_test_file(name) or Path(name).name == "conftest.py"
    try:
        found = _python_units(name, text, test=test) if suffix == ".py" else _script_units(name, text, suffix)
    except (SyntaxError, ValueError, RecursionError):
        found = _unknown(name, text)
    for unit in found:
        unit.test = test
    return found


def _through_values(names: set[str], values: dict[str, set[str]]) -> set[str]:
    """The names with those that their values were made from inside the same function."""
    found, work = set(names), list(names)
    while work:
        new = values.get(work.pop(), set()) - found
        found |= new
        work += new
    return found


# ------------------------------------------------------------------ Python

_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


class Places:
    """Turns the line and byte column of the syntax tree into a place in the text."""

    def __init__(self, text: str) -> None:
        self.lines = _LINE_RE.findall(text)
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))

    def at(self, line: int, column: int) -> int:
        text = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        return self.starts[line - 1] + len(text.encode("utf-8")[:column].decode("utf-8", "replace"))

    def of(self, node: ast.AST) -> tuple[int, int]:
        return self.at(node.lineno, node.col_offset), self.at(node.end_lineno or node.lineno, node.end_col_offset or 0)  # type: ignore[attr-defined]


_PY_DESTROYS = frozenset(
    "shutil subprocess send2trash pexpect pty sh plumbum fabric invoke paramiko docker winreg ctypes cffi runpy "
    "importlib asyncio.create_subprocess_exec asyncio.create_subprocess_shell exec eval __import__ "
    "os.remove os.unlink os.rmdir os.removedirs os.rename os.renames os.replace os.truncate os.ftruncate os.system "
    "os.popen os.startfile os.fork os.forkpty os.kill os.killpg os.chmod os.chown os.lchown os.link os.symlink".split()
)
_PY_CHANGES = frozenset(
    "os.write os.pwrite os.open os.utime os.mkfifo os.sendfile os.setxattr os.removexattr socket socketserver ssl select "
    "requests httpx aiohttp urllib.request urllib3 http.client http.server ftplib smtplib imaplib poplib telnetlib "
    "xmlrpc websocket websockets grpc zmq pika kafka boto3 botocore google googleapiclient azure openai anthropic "
    "ollama huggingface_hub sqlite3 aiosqlite psycopg psycopg2 asyncpg pymysql MySQLdb mysql mariadb oracledb pyodbc "
    "sqlalchemy sqlmodel flask_sqlalchemy peewee pony tortoise databases django redis pymongo motor mongoengine "
    "elasticsearch cassandra neo4j chromadb duckdb lmdb plyvel shelve dbm tinydb firebase_admin supabase webbrowser "
    "git pygit2 keyring asyncio.open_connection asyncio.start_server".split()
)
_PY_HARMLESS = frozenset(
    "shutil.which shutil.get_terminal_size shutil.disk_usage subprocess.PIPE subprocess.DEVNULL importlib.metadata "
    "importlib.resources importlib.util.find_spec sys.stdout sys.stderr".split()
)
# Methods of anything, because nobody can tell from the code alone what `path` or `db` is
_PY_METHODS = {
    **dict.fromkeys("unlink rmdir rmtree rename symlink_to hardlink_to chmod lchmod delete_one delete_many drop_all".split(), DESTROYS),
    **dict.fromkeys(
        "delete write_text write_bytes touch truncate write writelines save savefig savetxt savez imwrite dump tofile to_csv "
        "to_excel to_parquet to_pickle to_sql to_hdf extractall extract execute executemany executescript commit rollback "
        "cursor fetchone fetchall create_all insert_one insert_many update_one update_many bulk_create send sendall "
        "sendto sendmail connect urlopen urlretrieve".split(),
        CHANGES,
    ),
}  # fmt: skip
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _python_units(file: str, text: str, *, test: bool) -> list[Unit]:
    tree = ast.parse(text)
    places, imports = Places(text), _python_imports(tree)
    found: list[Unit] = []

    def add(name: str, node: ast.AST) -> None:
        unit = Unit(name, file)
        unit.start, unit.end = places.of(node)
        above = [d.lineno for d in getattr(node, "decorator_list", [])]
        unit.first, unit.last = min([node.lineno, *above]), node.end_lineno or node.lineno  # type: ignore[attr-defined]
        found.extend([unit, *_read_python(unit, node, imports, test=test)])

    def inside(node: ast.AST, owner: str) -> None:
        """Every function below `node`, also those inside another one."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _DEFS):
                add(owner if owner and child.name.startswith("__") else child.name, child)  # nobody calls `__init__` by name
                inside(child, "")
            else:
                inside(child, child.name if isinstance(child, ast.ClassDef) else owner)

    inside(tree, "")
    for statement in tree.body:
        if not isinstance(statement, _DEFS):
            add(statement.name if isinstance(statement, ast.ClassDef) else "", statement)
    return found + [Unit(new, file, uses={old}, code=False) for new, old in _python_other_names(tree)]


def _python_other_names(tree: ast.AST) -> Iterable[tuple[str, str]]:
    """`from store import clear as wipe`"""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            yield from ((item.asname, item.name) for item in node.names if item.asname)


def _python_imports(tree: ast.AST) -> dict[str, str]:
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                names[item.asname or item.name.split(".")[0]] = item.name if item.asname else item.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            for item in node.names:
                names[item.asname or item.name] = f"{node.module}.{item.name}"
    return names


def _own_nodes(top: ast.AST) -> Iterable[ast.AST]:
    """The nodes of a function without those of the functions inside it, which are units of their own."""
    work = [top]
    while work:
        node = work.pop()
        yield node
        work += [child for child in ast.iter_child_nodes(node) if not isinstance(child, _DEFS)]


def _names(*nodes: ast.AST | None) -> set[str]:
    found: set[str] = set()
    for node in nodes:
        for part in ast.walk(node) if node is not None else ():
            if isinstance(part, ast.Name):
                found.add(part.id)
            elif isinstance(part, ast.Attribute):
                found.add(part.attr)
    return found - {"self", "cls"}


def _dotted(node: ast.AST, imports: dict[str, str]) -> str:
    """The full name of what is meant, such as `os.remove`, where the imports tell."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    root = imports.get(node.id)
    if root is None:
        return node.id if not parts and node.id in ("exec", "eval", "__import__") else ""
    return ".".join([root, *reversed(parts)])


def _known(full: str, table: frozenset[str]) -> bool:
    parts = full.split(".")
    return any(".".join(parts[:n]) in table for n in range(1, len(parts) + 1))


def _python_risk(node: ast.AST, imports: dict[str, str]) -> int:
    if isinstance(node, ast.Call):
        return _call_risk(node, imports)
    if not isinstance(node, ast.Name | ast.Attribute):
        return 0
    if full := _dotted(node, imports):
        if _known(full, _PY_HARMLESS):
            return 0
        if _known(full, _PY_DESTROYS) or re.match(r"os\.(?:exec|spawn|posix_spawn)", full):
            return DESTROYS
        if _known(full, _PY_CHANGES):
            return CHANGES
    if not isinstance(node, ast.Attribute):
        return 0
    if node.attr == "objects" and isinstance(node.value, ast.Name) and node.value.id[:1].isupper():
        return CHANGES  # the rows of a Django model
    return _PY_METHODS.get(node.attr, 0)


def _call_risk(node: ast.Call, imports: dict[str, str]) -> int:
    """What only the arguments tell: `open` to write, and `replace` of a file and not of letters."""
    called = node.func
    if isinstance(called, ast.Name) and called.id == "getattr" and len(node.args) > 1:
        if not isinstance(node.args[1], ast.Constant) or (isinstance(node.args[0], ast.Name) and node.args[0].id in imports):
            return DESTROYS  # it can be anything
    if isinstance(called, ast.Attribute) and called.attr == "replace" and len(node.args) + len(node.keywords) == 1:
        return DESTROYS
    plain = isinstance(called, ast.Name) and called.id == "open"
    if not plain and not (isinstance(called, ast.Attribute) and called.attr == "open"):
        return 0
    if plain and "open" in imports and imports["open"] not in ("io.open", "codecs.open"):
        return 0  # judged by where it comes from
    positional = node.args[1:2] if plain or _dotted(called, imports) else node.args[:1]
    mode = next((k.value for k in node.keywords if k.arg == "mode"), positional[0] if positional else None)
    if mode is None:
        return 0
    if isinstance(mode, ast.Constant):
        said = str(mode.value)
        return CHANGES if re.fullmatch(r"[rwaxbtU+]{1,4}", said) and set(said) & set("wax+") else 0
    return CHANGES if plain else 0


def _read_python(unit: Unit, top: ast.AST, imports: dict[str, str], *, test: bool) -> list[Unit]:
    """Fill in what a unit uses and decides by. Returns where the values of names outside of functions come from."""
    values: dict[str, set[str]] = {}
    decides: set[str] = set()
    shared: list[Unit] = []

    def value(target: ast.AST, *made_from: ast.AST | None) -> None:
        names = _names(*made_from)
        for part in ast.walk(target):
            if isinstance(part, ast.Name):
                values.setdefault(part.id, set()).update(names)
            elif isinstance(part, ast.Attribute):  # another function can set what this one decides by
                shared.append(Unit(part.attr, unit.file, uses=names | {unit.name}, code=False))

    for node in _own_nodes(top):
        risk = _python_risk(node, imports)
        unit.risk = max(unit.risk, risk)
        if isinstance(node, ast.Name):
            unit.uses.add(node.id)
        elif isinstance(node, ast.Attribute):
            unit.uses.add(node.attr)
        elif isinstance(node, ast.If | ast.While | ast.IfExp):
            decides |= _names(node.test)
        elif isinstance(node, ast.Assert) and not test:
            decides |= _names(node.test)
        elif isinstance(node, ast.BoolOp) and not test:
            decides |= _names(node)
        elif isinstance(node, ast.Match):
            decides |= _names(node.subject)
        elif isinstance(node, ast.comprehension):
            decides |= _names(*node.ifs)
            value(node.target, node.iter)
        elif isinstance(node, ast.For | ast.AsyncFor):
            value(node.target, node.iter)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                value(target, node.value)
        elif isinstance(node, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
            value(node.target, node.value)
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            value(node.optional_vars, node.context_expr)
        elif isinstance(node, ast.Call):
            if node.args or node.keywords:
                unit.passes.append((_names(node.func), _names(*node.args, *(k.value for k in node.keywords))))
            if risk or _python_risk(node.func, imports):  # and where it writes to
                decides |= _names(node.func, *node.args[:1])
    unit.uses -= {"self", "cls"}
    unit.decides = _through_values(decides, values)
    if isinstance(top, ast.stmt) and not isinstance(top, (*_DEFS, ast.ClassDef)):  # `client = redis.Redis()` for the whole file
        unit.makes = {name for name in values if name not in imports}
        shared += [Unit(name, unit.file, uses=set(unit.uses), risk=unit.risk, code=False) for name in unit.makes]
    return shared


# ------------------------------------------------------------------ JavaScript and TypeScript

_JS_DESTROYS = frozenset(
    "child_process execa shelljs zx rimraf del trash cross-spawn vm move-file cpy fs-extra graceful-fs fs fs/promises".split()
)
_JS_FILES = frozenset("fs fs/promises fs-extra graceful-fs".split())
_JS_WRITES = re.compile(r"(?:write|append|mkdir|mkdtemp|createWriteStream|open|close|ensure|output)")
_JS_READS = re.compile(
    r"(?:read|exists|stat|lstat|fstat|access|realpath|watch|opendir|constants|createReadStream|promises|default|pathExists)\w*$"
)
_JS_CHANGES = re.compile(
    r"(?:https?|http2|net|tls|dgram|axios|got|node-fetch|undici|ky|superagent|ws|socket\.io(?:-client)?|pg|postgres|mysql2?|"
    r"mongodb|mongoose|redis|ioredis|sqlite3?|better-sqlite3|sql\.js|knex|sequelize|typeorm|drizzle-orm|firebase|"
    r"firebase-admin|aws-sdk|nodemailer|level|lmdb|nedb|lowdb|openai|worker_threads|cluster)(?:/.*)?$"
    r"|@(?:prisma|firebase|aws-sdk|google-cloud|azure|supabase|anthropic-ai|libsql|neondatabase|planetscale)/"
)
_JS_GLOBALS = {
    **dict.fromkeys(("Deno", "Bun", "eval", "Function"), DESTROYS),
    **dict.fromkeys(("fetch", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "indexedDB"), CHANGES),
}
_JS_METHODS = {
    **dict.fromkeys(
        "unlink unlinkSync rm rmSync rmdir rmdirSync rename renameSync truncate truncateSync copyFile copyFileSync cp cpSync "
        "deleteOne deleteMany".split(),
        DESTROYS,
    ),
    **dict.fromkeys(
        "writeFile writeFileSync appendFile appendFileSync createWriteStream execute executeSql insertOne insertMany "
        "updateOne updateMany commit query send transaction".split(),
        CHANGES,
    ),
}  # fmt: skip
_JS_BINDS = frozenset({"import_clause", "import_specifier", "namespace_import"})
_JS_NAMES = frozenset(
    {"identifier", "property_identifier", "shorthand_property_identifier", "private_property_identifier", "type_identifier"}
)
_JS_FUNCTIONS = frozenset({"arrow_function", "function_expression", "function", "generator_function"})
_JS_DECLARED = frozenset({"function_declaration", "generator_function_declaration", "method_definition"})


def tree_of(text: str, suffix: str) -> Any:
    """The syntax tree of a script. Its places count bytes, see `to_place`."""
    from tree_sitter import Language, Parser

    if suffix in (".ts", ".mts", ".cts", ".tsx"):
        import tree_sitter_typescript as reader

        language = reader.language_tsx() if suffix == ".tsx" else reader.language_typescript()
    else:
        import tree_sitter_javascript

        language = tree_sitter_javascript.language()
    return Parser(Language(language)).parse(text.encode("utf-8", "replace")).root_node


def to_place(text: str) -> Callable[[int], int]:
    """How to turn a place in the bytes of a text into the place in the text itself."""
    if text.isascii():
        return lambda place: place
    ends = list(itertools.accumulate(len(letter.encode("utf-8", "replace")) for letter in text))
    return lambda place: bisect.bisect_left(ends, place) + 1 if place else 0


def below(node: Any) -> Iterable[Any]:
    """A node and all nodes below it, without calls into each other, because generated code is nested deeply."""
    work = [node]
    while work:
        node = work.pop()
        yield node
        work.extend(node.children)


def script_places(text: str, suffix: str) -> dict[str, set[int]]:
    """Where a script really has operators, numbers and statements, and not letters that only look like them."""
    root, place = tree_of(text, suffix), to_place(text)
    found: dict[str, set[int]] = {"operator": set(), "number": set(), "condition": set(), "return": set(), "call": set()}
    for node in below(root):
        if node.type == "binary_expression":
            found["operator"].add(place(node.child_by_field_name("operator").start_byte))
        elif node.type == "number":
            found["number"].add(place(node.start_byte))
        elif node.type in ("if_statement", "while_statement", "do_statement"):
            found["condition"].add(place(node.child_by_field_name("condition").start_byte) + 1)
        elif node.type in ("return_statement", "expression_statement"):
            found["return" if node.type == "return_statement" else "call"].add(place(node.start_byte))
    return found


def _said(node: Any) -> str:
    return node.text.decode("utf-8", "replace") if node is not None and node.text else ""


def _js_function(node: Any) -> tuple[str, Any] | None:
    """The name of a function that others can call by name, and the node with its code."""
    kind = node.type
    if kind in _JS_DECLARED:
        return _said(node.child_by_field_name("name")), node
    pairs = {
        "variable_declarator": ("name", "value"), "pair": ("key", "value"), "assignment_expression": ("left", "right"),
        "public_field_definition": ("name", "value"), "field_definition": ("property", "value"),
    }  # fmt: skip
    if kind in pairs:
        name, value = (node.child_by_field_name(part) for part in pairs[kind])
        if value is not None and value.type in _JS_FUNCTIONS:
            return re.split(r"[.\[\]'\"#]+", _said(name).strip("'\"]"))[-1], value
    return None


def _script_units(file: str, text: str, suffix: str) -> list[Unit]:
    root, place = tree_of(text, suffix), to_place(text)
    imports = _js_imports(root)
    found: list[Unit] = []

    def add(name: str, node: Any) -> None:
        unit = Unit(name, file, place(node.start_byte), place(node.end_byte), node.start_point[0] + 1, node.end_point[0] + 1)
        found.extend([unit, *_read_script(unit, node, imports)])

    for node in below(root):
        if function := _js_function(node):
            name, code = function
            if name == "constructor" and node.parent is not None and node.parent.parent is not None:
                name = _said(node.parent.parent.child_by_field_name("name"))
            add(name, code)
    for statement in root.children:
        inner = statement.child_by_field_name("declaration") if statement.type == "export_statement" else statement
        if inner is None or inner.type not in _JS_DECLARED:
            named = inner is not None and inner.type in ("class_declaration", "abstract_class_declaration")
            add(_said(inner.child_by_field_name("name")) if named else "", statement)
    return found + [Unit(new, file, uses=old, risk=risk, code=False) for new, old, risk in _script_other_names(root, file, imports)]


def _script_other_names(root: Any, file: str, imports: dict[str, str]) -> Iterable[tuple[str, set[str], int]]:
    """`import { clear as wipe }`, and what a file gives without a name, for which every other file has a name of its own."""

    def default_of(path: PurePosixPath) -> str:
        return f"default of {path.parent.name if path.stem == 'index' else path.name.split('.')[0]}"

    for node in below(root):
        if node.type in ("import_specifier", "export_specifier") and (alias := node.child_by_field_name("alias")) is not None:
            yield _said(alias), {_said(node.child_by_field_name("name"))}, 0
        elif node.type == "pair_pattern":
            yield _said(node.child_by_field_name("value")), {_said(node.child_by_field_name("key"))}, 0
        elif node.type == "import_statement" and (source := _js_module(node.child_by_field_name("source"))).startswith("."):
            clause = next((child for child in node.children if child.type == "import_clause"), None)
            for child in clause.children if clause is not None else ():
                if child.type == "identifier":
                    yield _said(child), {default_of(PurePosixPath(source))}, 0
        elif node.type == "variable_declarator" and node.child_by_field_name("name").type == "identifier":
            if found := re.match(r"require\s*\(\s*['\"`](\.[^'\"`]*)['\"`]\s*\)\s*$", _said(node.child_by_field_name("value"))[:300]):
                yield _said(node.child_by_field_name("name")), {default_of(PurePosixPath(found[1]))}, 0
        given = None
        if node.type == "export_statement" and any(child.type == "default" for child in node.children):
            given = node
        elif node.type == "assignment_expression" and _said(node.child_by_field_name("left")) == "module.exports":
            given = node.child_by_field_name("right")
        if given is not None:
            uses = {_said(part) for part in below(given) if part.type in _JS_NAMES}
            yield default_of(PurePosixPath(file)), uses, max(_js_risk(part, imports) for part in below(given))


def _js_module(node: Any) -> str:
    return _said(node).strip("'\"`").removeprefix("node:")


def _js_imports(root: Any) -> dict[str, str]:
    """Each name that comes from another module, as `module` or `module.name`."""
    names: dict[str, str] = {}

    def bind(pattern: Any, module: str) -> None:
        if pattern is None:
            return
        if pattern.type == "identifier":
            names[_said(pattern)] = module
            return
        for part in below(pattern):
            if part.type == "import_specifier":
                name, alias = (part.child_by_field_name(f) for f in ("name", "alias"))
                names[_said(alias or name)] = f"{module}#{_said(name)}"
            elif part.type == "namespace_import" or (part.type == "identifier" and part.parent.type == "import_clause"):
                names[_said(next(c for c in below(part) if c.type == "identifier"))] = module
            elif part.type == "shorthand_property_identifier_pattern":
                names[_said(part)] = f"{module}#{_said(part)}"
            elif part.type == "pair_pattern":
                names[_said(part.child_by_field_name("value"))] = f"{module}#{_said(part.child_by_field_name('key'))}"

    for node in below(root):
        if node.type == "import_statement":
            source = _js_module(node.child_by_field_name("source"))
            for child in node.children:
                if child.type == "import_clause":
                    bind(child, source)
        elif node.type == "variable_declarator" and (value := node.child_by_field_name("value")) is not None:
            if found := re.search(r"\b(?:require|import)\s*\(\s*(['\"`][^'\"`]+['\"`])\s*\)", _said(value)[:300]):
                module = found[1].strip("'\"`").removeprefix("node:")
                rest = _said(value)[found.end() :].strip()
                bind(node.child_by_field_name("name"), f"{module}#{rest[1:]}" if re.fullmatch(r"\.\w+", rest) else module)
    return names


def _module_risk(full: str, member: str = "") -> int:
    module, _, name = full.partition("#")
    if module in _JS_FILES and (used := name if name not in ("", "promises", "default") else member):
        return 0 if _JS_READS.match(used) else CHANGES if _JS_WRITES.match(used) else DESTROYS
    if module in _JS_DESTROYS:
        return DESTROYS
    return CHANGES if _JS_CHANGES.match(module) else 0


def _js_risk(node: Any, imports: dict[str, str]) -> int:
    kind = node.type
    if kind in ("identifier", "shorthand_property_identifier"):
        name, above, member = _said(node), node.parent, ""
        if name in imports:
            if above is not None and (above.type in _JS_BINDS or above.child_by_field_name("name") == node):
                return 0  # only where it gets its name
            if above is not None and above.type == "member_expression" and above.child_by_field_name("object") == node:
                member = _said(above.child_by_field_name("property"))
                if member == "promises" and above.parent is not None and above.parent.type == "member_expression":
                    member = _said(above.parent.child_by_field_name("property"))
            return _module_risk(imports[name], member)
        return _JS_GLOBALS.get(name, 0)
    if kind == "property_identifier" and node.parent is not None and node.parent.type == "member_expression":
        return _JS_METHODS.get(_said(node), 0)
    if kind == "call_expression":
        called, given = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        if called is not None and called.type in ("import", "identifier") and _said(called) in ("import", "require"):
            first = given.named_children[0] if given is not None and given.named_children else None
            if first is None or first.type != "string":
                return DESTROYS  # it can be anything
            module = _js_module(first)
            return 0 if module in _JS_FILES else _module_risk(module)  # of files, it depends on what is used
    return 0


def _read_script(unit: Unit, top: Any, imports: dict[str, str]) -> list[Unit]:
    values: dict[str, set[str]] = {}
    decides: set[str] = set()
    shared: list[Unit] = []

    def names(node: Any) -> set[str]:
        return {_said(part).lstrip("#") for part in below(node) if part.type in _JS_NAMES} if node is not None else set()

    def value(target: Any, made_from: Any) -> None:
        if target is None or made_from is None:
            return
        found = names(made_from)
        if target.type == "member_expression":
            shared.append(Unit(_said(target.child_by_field_name("property")).lstrip("#"), unit.file, uses=found | {unit.name}, code=False))
        for name in names(target):
            values.setdefault(name, set()).update(found)

    work = [top]
    while work:
        node = work.pop()
        kind = node.type
        risk = _js_risk(node, imports)
        unit.risk = max(unit.risk, risk)
        if kind in _JS_NAMES:
            unit.uses.add(_said(node).lstrip("#"))
        elif condition := node.child_by_field_name("condition"):
            decides |= names(condition)
        elif kind == "switch_statement":
            decides |= names(node.child_by_field_name("value"))
        elif kind == "binary_expression" and _said(node.child_by_field_name("operator")) in ("&&", "||", "??"):
            decides |= names(node)
        elif kind == "variable_declarator":
            value(node.child_by_field_name("name"), node.child_by_field_name("value"))
        elif kind in ("assignment_expression", "augmented_assignment_expression", "for_in_statement"):
            value(node.child_by_field_name("left"), node.child_by_field_name("right"))
        elif kind in ("call_expression", "new_expression"):
            called = node.child_by_field_name("function") or node.child_by_field_name("constructor")
            given = node.child_by_field_name("arguments")
            if called is not None and given is not None and given.named_children:
                unit.passes.append((names(called), names(given)))
            if called is not None and (risk or any(_js_risk(part, imports) for part in below(called))):
                decides |= names(called) | names(given.named_children[0] if given is not None and given.named_children else None)
        for child in node.children:
            function = _js_function(child)
            if function is None or not function[0]:
                work.append(child)
            elif function[1] != child:  # the function is a unit of its own, but its name is used here
                work += [part for part in child.children if part != function[1]]
    unit.decides = _through_values(decides, values)
    if top.type in ("lexical_declaration", "variable_declaration", "export_statement") and not unit.name:
        unit.makes = {name for name in values if name not in imports}
        shared += [Unit(name, unit.file, uses=set(unit.uses), risk=unit.risk, code=False) for name in unit.makes]
    return shared
