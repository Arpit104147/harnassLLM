"""Uses the packed command line in empty Linux systems, with a stand-in for the model.

    python3 installer/check_cli.py harnassllm-cli-0.0.0-linux-x86_64.tar.gz

The systems have no Python, no desktop and no certificates, like the containers of coding benchmarks.
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

# The oldest one is a wish. The packed program needs the C library of the system it was built on
SYSTEMS = {"debian:12": True, "ubuntu:22.04": True, "ubuntu:24.04": True, "debian:11": False}
STEPS = [
    ("read", {"path": "calc.py"}),
    ("edit", {"path": "calc.py", "old": "a - b", "new": "a + b"}),
    ("run", {"command": "grep -c '+' calc.py"}),
]


class StandInModel(BaseHTTPRequestHandler):
    """Asks for the steps one after the other."""

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        done = sum(message["role"] == "tool" for message in asked["messages"])
        delta: dict[str, object] = {"content": "Repaired."}
        if done < len(STEPS):
            name, arguments = STEPS[done]
            function = {"name": name, "arguments": json.dumps(arguments)}
            delta = {"tool_calls": [{"index": 0, "id": f"call_{done}", "type": "function", "function": function}]}
        event = {"choices": [{"index": 0, "delta": delta, "finish_reason": "stop" if done >= len(STEPS) else "tool_calls"}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode())


def try_in(system: str, archive: Path, port: int) -> str:
    """Unpack and use it in one system. Returns what went wrong."""
    with tempfile.TemporaryDirectory() as folder:
        task = Path(folder, "task")
        task.mkdir()
        (task / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        script = (
            f"mkdir /app && tar -xzf /in/{archive.name} -C /app && /app/harnassllm/harnassllm --version && cd /work/task && "
            "/app/harnassllm/harnassllm run --full-access --benchmark-mode --no-graph --model m --effort high "
            f"--base-url http://127.0.0.1:{port}/v1 --prompt 'add() is wrong' --atif /work/trajectory.json; "
            "code=$?; chmod -R a+rwX /work; exit $code"
        )
        done = subprocess.run(
            ["docker", "run", "--rm", "--network", "host", "-e", "OPENAI_API_KEY=check", "-v", f"{archive.parent}:/in:ro",
             "-v", f"{folder}:/work", system, "sh", "-c", script],
            capture_output=True, text=True, timeout=180,
        )  # fmt: skip
        if done.returncode != 0:
            return f"ended with {done.returncode}: {(done.stdout + done.stderr)[-600:]}"
        if "a + b" not in (task / "calc.py").read_text():
            return "the file was not repaired"
        if [p.name for p in task.iterdir()] != ["calc.py"]:
            return f"it left {sorted(p.name for p in task.iterdir())} behind"
        steps = json.loads(Path(folder, "trajectory.json").read_text())["steps"]
        return "" if [len(s.get("tool_calls", [])) for s in steps] == [0, 1, 1, 1, 0] else f"wrong steps: {steps}"


def main(archive: Path) -> None:
    """Try every system. The build only goes on if those work that have to."""
    model = ThreadingHTTPServer(("127.0.0.1", 0), StandInModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    failed = False
    for system, has_to in SYSTEMS.items():
        problem = try_in(system, archive, model.server_port)
        print(f"{system}: {problem or 'works'}", flush=True)
        failed = failed or bool(problem and has_to)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
