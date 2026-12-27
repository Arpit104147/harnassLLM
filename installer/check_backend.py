"""Uses the packed backend the way the app does, to find parts that were left out of the package.

    python installer/check_backend.py dist/harnassllm/harnassllm

Many parts are loaded by name while the program runs: they are only missed once somebody needs
them. A stand-in model therefore asks for every tool that depends on such parts.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


sys.path.append(str(Path(__file__).parents[1]))  # for the little PDF writer of the tests
from harnass.tools.data_sandbox import USUAL_MODULES
from tests.fakes.pdf import make_pdf


SKILLS = Path(__file__).parents[1] / "backend" / "harnass" / "builtin_skills"

# One small file for each language that the code map knows. Every one declares hello_<ending>.
CODE = {
    "c": "int hello_c(void) { return 1; }",
    "cpp": "class A { public: int hello_cpp() { return 1; } };",
    "cs": "class A { int hello_cs() { return 1; } }",
    "ex": "defmodule A do\n  def hello_ex(x) do\n    x\n  end\nend",
    "f90": "module a\ncontains\nsubroutine hello_f90()\nend subroutine hello_f90\nend module a",
    "go": "package a\n\nfunc hello_go() int { return 1 }",
    "groovy": "class A {\n  def hello_groovy() { return 1 }\n}",
    "java": "class A { int hello_java() { return 1; } }",
    "jl": "function hello_jl(x)\n  x\nend",
    "js": "function hello_js() { return 1 }",
    "kt": "fun hello_kt(): Int { return 1 }",
    "lua": "function hello_lua()\n  return 1\nend",
    "m": "@implementation A\n- (int)hello_m { return 1; }\n@end",
    "php": "<?php\nfunction hello_php() { return 1; }",
    "ps1": "function hello_ps1 { return 1 }",
    "py": "def hello_py():\n    return 1",
    "rb": "def hello_rb\n  1\nend",
    "rs": "fn hello_rs() -> i32 { 1 }",
    "scala": "object A { def hello_scala(): Int = 1 }",
    "sh": "hello_sh() {\n  echo 1\n}",
    "swift": "func hello_swift() -> Int { return 1 }",
    "ts": "export function hello_ts(): number { return 1 }",
    "v": "module hello_v(input a, output b);\nassign b = a;\nendmodule",
    "zig": "pub fn hello_zig() i32 { return 1; }",
}

_SHELL_CHECK = (
    'Write-Output "libraries=[]"; git --version'
    if sys.platform == "win32"
    else "echo libraries=[$LD_LIBRARY_PATH$LD_LIBRARY_PATH_ORIG$DYLD_LIBRARY_PATH$DYLD_LIBRARY_PATH_ORIG]; git --version"
)
# What the stand-in model asks for, one step after the other
STEPS = [
    ("graph_query", {"mode": "overview"}),
    ("exec_cmd", {"command": _SHELL_CHECK}),
    ("web", {"target": "https://github.com/Arpit104147/harnassLLM"}),
    ("web", {"target": "what is a lighthouse"}),
]


class StandInModel(BaseHTTPRequestHandler):
    """Speaks just enough of OpenAI's language to ask for the next step."""

    def log_message(self, *_args: object) -> None:
        pass

    def do_GET(self) -> None:
        self._answer("application/json", json.dumps({"data": [{"id": "stand-in"}]}))

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        done = sum(message["role"] == "tool" for message in asked["messages"])
        delta: dict[str, object] = {"content": "All steps are done."}
        if done < len(STEPS):
            name, arguments = STEPS[done]
            call = {"name": name, "arguments": json.dumps(arguments)}
            delta = {"tool_calls": [{"index": 0, "id": f"call_{done}", "type": "function", "function": call}]}
        reason = "stop" if done == len(STEPS) else "tool_calls"
        event = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        self._answer("text/event-stream", f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n")

    def _answer(self, kind: str, text: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(text.encode())


def check_analysis(program: list[str], folder: Path, environment: dict[str, str]) -> None:
    """Run Python like the model does for a data file. On Linux the walls have to hold in the packed app too."""
    code = folder / "analysis" / "code"
    code.mkdir(parents=True)
    imports = "import " + ", ".join(USUAL_MODULES)
    (code / "analysis.py").write_text(f"{imports}\nprint('The mean is', statistics.mean([4, 7]))\n")
    walled = ["--walled"] if sys.platform == "linux" else []
    done = subprocess.run(
        [*program, "run-sandbox", *walled, str(code / "analysis.py")],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, env=environment, timeout=60,
    )  # fmt: skip
    assert "The mean is 5.5" in done.stdout, f"the analysis ended with {done.returncode}: {done.stderr}"


def look_at_key_store(program: list[str]) -> None:
    """Say whether the packed app reaches the password store here. Servers have none, and the app does without it."""
    answers = []
    for action in ("put", "get", "delete"):
        asked = json.dumps({"action": action, "items": {"self-test": "made-up-key"}})
        done = subprocess.run([*program, "key-store"], input=asked, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, f"the key store ended with {done.returncode}: {done.stderr}"
        answers.append(json.loads(done.stdout.strip().splitlines()[-1])["self-test"])
    print("password store:", "works" if answers == [True, "made-up-key", True] else f"not available here {answers}")


def main(program: list[str]) -> None:
    """Start the backend, use it, and stop it the way the app does."""
    model = ThreadingHTTPServer(("127.0.0.1", 0), StandInModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as folder:
        project = Path(folder, "project")
        project.mkdir()
        for ending, text in CODE.items():
            (project / f"sample.{ending}").write_text(text + "\n")
        # Nothing of this computer's own Python may help out
        if sys.platform == "win32":
            environment = {
                k: v
                for k, v in os.environ.items()
                if k.upper() not in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV")
            }
            environment["HOME"] = folder
            environment["USERPROFILE"] = folder
        else:
            environment = {"HOME": folder, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        check_analysis(program, Path(folder), environment)
        look_at_key_store(program)
        backend = subprocess.Popen(
            [*program, "serve", "--port", "0", "--workspace", str(project), "--print-ready-json", "--stop-with-app"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=folder,
            env={**environment, "HARNASS_AUTH_TOKEN": "check"},
        )
        assert backend.stdin and backend.stdout
        try:
            ready = json.loads(backend.stdout.readline())
            use(f"http://127.0.0.1:{ready['port']}", project, f"http://127.0.0.1:{model.server_port}")
            backend.stdin.close()
            assert backend.wait(timeout=15) == 0, "it did not end well"
        except Exception:
            # Surface direct build-map output if graph refresh stalled or failed on this platform
            try:
                probe = subprocess.run(
                    [*program, "build-map", str(project), "--force"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env={**environment, "PYTHONFAULTHANDLER": "1"},
                    timeout=20,
                )
                print(f"build-map probe rc={probe.returncode}\nOUT:\n{probe.stdout[-2000:]}\nERR:\n{probe.stderr[-2000:]}")
            except subprocess.TimeoutExpired as exc:
                print(f"build-map probe TIMED OUT\nOUT:\n{exc.stdout}\nERR:\n{exc.stderr}")
            raise
        finally:
            backend.kill()
    print("The backend has everything it needs.")


def use(url: str, project: Path, model_url: str) -> None:
    """Go through everything that a missing part would break."""

    def ask(path: str, body: object = None, method: str = "") -> str:
        request = urllib.request.Request(
            url + path,
            None if body is None else json.dumps(body).encode(),
            {"Authorization": "Bearer check", "Content-Type": "application/json"},
            method=method or None,
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read().decode()

    built_in = {skill["name"] for skill in json.loads(ask("/skills")) if skill["source"] == "builtin"}
    missing = {path.parent.name for path in SKILLS.glob("*/SKILL.md")} - built_in
    assert not missing, f"skills are missing: {missing}"

    ask("/settings", {"custom_url": model_url, "auto_index_graph": False}, "PATCH")
    chat = json.loads(
        ask(
            "/sessions",
            {
                "workspace_root": str(project),
                "provider": "openai_compat",
                "active_model_id": "stand-in",
                "web_enabled": True,
                "terminal_mode": "bypass",
            },
        )
    )
    # An installed app reads a document with its own program, in a process of its own
    upload = urllib.request.Request(
        f"{url}/sessions/{chat['id']}/attachments?name=check.pdf",
        make_pdf(["A page to read."]),
        {"Authorization": "Bearer check", "Content-Type": "application/octet-stream"},
    )
    with urllib.request.urlopen(upload, timeout=120) as response:
        attached = json.loads(response.read())
    assert attached["pages"] == 1 and attached["tokens"], attached

    built = json.loads(ask(f"/sessions/{chat['id']}/graph/refresh", {}))
    if not built["ok"]:
        raise AssertionError(f"graph/refresh failed: {built}")
    code_map = (project / "graphify-out" / "graph.json").read_text().lower()
    unknown = [ending for ending in CODE if f"hello_{ending}" not in code_map]
    assert not unknown, f"the code map cannot read: {unknown}"

    stream = ask(f"/sessions/{chat['id']}/chat", {"message": "Look at the zebra project."})
    events = [json.loads(line[5:]) for line in stream.splitlines() if line.startswith("data:")]
    results = [event for event in events if "tool_name" in event]
    for (name, _), result in zip(STEPS, results, strict=True):
        said = result.get("output") or result.get("error")
        print(f"--- {name}: ok={result['ok']}\n{said[:300]}")
    overview, terminal, page, search = results
    assert overview["ok"], overview
    assert terminal["ok"] and "libraries=[]" in terminal["output"], terminal
    assert page["ok"] and "harnassLLM" in page["output"].split("\n", 1)[1], page
    # The search services may refuse a server, but the program must know how to ask them
    assert search["ok"] or "module" not in search["error"].lower(), search
    assert "All steps are done." in stream
    assert json.loads(ask("/search?q=zebra")), "the search through old chats finds nothing"


if __name__ == "__main__":
    main([str(Path(sys.argv[1]).absolute()), *sys.argv[2:]])
