"""What tests need that run in a real browser of this computer, found as the app finds it.

Where there is none they are left out. With HARNASS_BROWSER_TESTS=required, as on GitHub, that is a failure instead,
so that nobody takes tests that never ran for tests that pass.
"""

from __future__ import annotations

import os
from typing import NoReturn

import pytest

NONE_HERE = "no browser here that can be started hidden"
#: What the person who runs the tests has chosen, read before `conftest.no_real_browser` hides it
CHOSEN = os.environ.get("HARNASS_BROWSER")


def required() -> bool:
    return os.environ.get("HARNASS_BROWSER_TESTS") == "required"


def missing(why: str = NONE_HERE) -> NoReturn:
    """End a test that has no browser."""
    if required():
        pytest.fail(f"{why}, but HARNASS_BROWSER_TESTS says that it is needed", pytrace=False)
    pytest.skip(why)
