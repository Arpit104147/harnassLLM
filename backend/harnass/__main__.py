"""Start of the program: `python -m harnass`, and the one program inside an installed app."""

from __future__ import annotations

import multiprocessing
import os
import sys

from harnass import build_map
from harnass.runtime import voice_worker
from harnass.tools import data_sandbox, documents


def give_back_library_path() -> None:
    """Let git, Node or the engine use the system's own libraries.

    An installed app finds its libraries through LD_LIBRARY_PATH (Linux) or DYLD_LIBRARY_PATH
    (macOS). Programs started from here would inherit that and could crash, because the packed
    libraries are older than what they need.
    """
    for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        earlier = os.environ.pop(f"{var}_ORIG", "")
        if earlier:
            os.environ[var] = earlier
        else:
            os.environ.pop(var, None)


def main() -> None:
    """Run the command line, or a small job in a process of its own."""
    if getattr(sys, "frozen", False):
        multiprocessing.freeze_support()
        give_back_library_path()
    if sys.argv[1:2] == [build_map.NAME]:
        raise SystemExit(build_map.main(sys.argv[2:]))
    if sys.argv[1:2] == [documents.NAME]:
        raise SystemExit(documents.main(sys.argv[2:]))
    if sys.argv[1:2] == ["key-store"]:
        from harnass.runtime import key_store

        raise SystemExit(key_store.main())
    if sys.argv[1:2] == [data_sandbox.NAME]:
        raise SystemExit(data_sandbox.main(sys.argv[2:]))
    if sys.argv[1:2] == [voice_worker.NAME]:
        raise SystemExit(voice_worker.main(sys.argv[2:]))
    from harnass.cli import main as run_command_line

    run_command_line()


if __name__ == "__main__":
    main()
