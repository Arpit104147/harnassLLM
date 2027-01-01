"""Runs the test files one after the other, each in a program of its own and with a limit of time.

    python -m tests.run_files --part 0/4 --seconds 300

For a system on which nobody knows yet what fails, and for tests with a real browser. A test that hangs or brings Python
down costs the rest of its own file there, and not that of all others. What fails is printed at once, with its short
trace, and named again at the end.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

ROOT = Path(__file__).parents[1]
_RESULT_RE = re.compile(r"^(?:FAILED|ERROR) .+", re.M)
_COLOUR_RE = re.compile(r"\x1b\[[0-9;]*m")


def run(file: Path, seconds: float, options: list[str]) -> tuple[bool, str]:
    """Run one file. Returns whether all is well, and what pytest said."""
    command = [sys.executable, "-m", "pytest", "-q", "--tb=short", "-rfE", "-o", f"faulthandler_timeout={seconds * 0.8}", *options, str(file)]
    child = subprocess.Popen(
        command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        start_new_session=sys.platform != "win32", env={**os.environ, "COLUMNS": "220"},  # so that no reason is cut short
    )  # fmt: skip
    try:
        said, _ = child.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        said = _end(child)
        return False, f"{said}\nFAILED {file.name} - it was not done after {seconds:.0f} s, so it was ended there\n"
    if child.returncode not in (0, 5) and not _RESULT_RE.search(_COLOUR_RE.sub("", said)):  # 5: no test in it is for this system
        said += f"\nFAILED {file.name} - Python ended with code {child.returncode}\n"
    return child.returncode in (0, 5), said


def _end(child: subprocess.Popen[str]) -> str:
    """End a run that hangs. Asked nicely first, because pytest then still shows what has failed before that."""
    if sys.platform != "win32":
        child.send_signal(signal.SIGINT)
        with suppress(subprocess.TimeoutExpired):
            return child.communicate(timeout=10)[0]
        os.killpg(child.pid, signal.SIGKILL)
    child.kill()
    return child.communicate()[0]


def main(words: list[str]) -> int:
    asked = argparse.ArgumentParser(description="Run the test files one after the other.")
    asked.add_argument("files", nargs="*", type=Path, help="all of them unless named")
    asked.add_argument("--part", default="0/1", help="such as 1/4 for the second of four parts")
    asked.add_argument("--seconds", type=float, default=300, help="for one file")
    asked.add_argument("--show", action="store_true", help="print what pytest said of the good ones too")
    options, more = asked.parse_known_args(words)
    number, parts = map(int, options.part.split("/"))
    files = sorted(options.files or (ROOT / "tests").glob("test_*.py"))[number::parts]
    failed = []
    for file in files:
        began = time.monotonic()
        good, said = run(file, options.seconds, more)
        last = next((line for line in reversed(said.splitlines()) if re.search(r"\d+ (?:passed|failed|skipped|error)", line)), "no result")
        print(f"{'ok' if good else 'NOT OK'} {file.name} ({time.monotonic() - began:.0f} s): {last.strip('= ')}", flush=True)
        if not good or options.show:
            print(said, flush=True)
        if not good:
            failed += _RESULT_RE.findall(_COLOUR_RE.sub("", said))
    print(f"\n{len(files)} files, {len(failed)} failures", *failed, sep="\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
