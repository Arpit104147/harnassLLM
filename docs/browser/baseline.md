# The yardstick: the tests of 0.9.4 before the browser upgrade

What had to pass before the upgrade has to pass after it. These are the numbers of GitHub's own run of all tests on the
commit that was released as 0.9.4 (`6b09214`): [run 53027383817](https://github.com/Arpit104147/harnassLLM/actions/runs/53027383817),
December 31, 2026. Every number here was read in the logs of its jobs. Nothing was measured anywhere else.

| Job | System | Tests | Passed | Skipped | Failed | The tests took | The whole job took |
|---|---|---|---|---|---|---|---|
| backend | Ubuntu 24.04 | pytest, all files | 3,401 | 1 | 0 | 9 min 23 s | 9 min 35 s |
| windows (0) | Windows Server 2025 | pytest, a quarter of the files | 679 | 73 | 0 | 3 min 24 s | 3 min 50 s |
| windows (1) | Windows Server 2025 | pytest, a quarter of the files | 916 | 87 | 0 | 3 min 6 s | 3 min 29 s |
| windows (2) | Windows Server 2025 | pytest, a quarter of the files | 904 | 62 | 0 | 7 min 23 s | 7 min 52 s |
| windows (3) | Windows Server 2025 | pytest, a quarter of the files | 643 | 38 | 0 | 9 min 54 s | 10 min 20 s |
| interface | Ubuntu 24.04 | vitest, 54 files | 862 | 0 | 0 | 44 s | 6 min 17 s for all three parts |
| interface | Ubuntu 24.04 | Playwright, the interface in Chromium | 62 | 0 | 0 | 3 min 6 s | see above |
| interface | Ubuntu 24.04 | the app's own browser tests | 79 | 0 | 0 | 1 min 14 s | see above |
| desktop | Ubuntu 24.04 | cargo test | 7 | 0 | 0 | below 1 s | 1 min 14 s |

The four parts of Windows together: 3,142 passed, 260 skipped, which is the same 3,402 tests as on Linux.
`tests/not_on_windows.txt` names most of those that are left out there, with the reason.

macOS has no tests. It is only built, when a version is released.

## The tests that need a real browser

The step "The app's own browser tests in a real Chromium" ran in Google Chrome for Testing 159.0.8154.6, which Playwright
had downloaded. Of its 79 tests, 18 start that browser. The other 61 use the stand-in `tests/fakes/cdp_browser.py` or no
browser at all. They are in the same three files, so they run along.

| File | Tests | With the real browser |
|---|---|---|
| `tests/test_in_a_real_browser.py` | 24 | 13 |
| `tests/test_browser_tool.py` | 31 | 1 |
| `tests/test_page_check.py` | 24 | 4 |

- Which ones they are shows a run without a browser: `HARNASS_BROWSER=off pytest -rs` on the three files leaves out
  exactly these 18. With `HARNASS_BROWSER_TESTS=required`, as on GitHub, leaving one out is a failure.
- The 62 Playwright tests draw the interface of the app in the same Chromium. They test the interface, and not the
  browser that the model uses.
- The machine has no graphics card. Both tests that measure frames say that SwiftShader drew them in software, also the one
  that asked for the graphics card. So no real frame numbers of 0.9.4 are known from GitHub.
- The step first switches off Ubuntu's rule against unknown programs that build a sandbox
  (`kernel.apparmor_restrict_unprivileged_userns=0`). Step 1.3 of the upgrade removes that line.

## The next run on main, with the engine trial

[Run 53117559102](https://github.com/Arpit104147/harnassLLM/actions/runs/53117559102), January 1, 2027, on `8d83ee2`. That
commit adds the engine trial with 44 tests of its own, and changes nothing in the app.

| Job | Passed | Skipped | Failed | The tests took |
|---|---|---|---|---|
| backend | 3,442 | 1 | 3 | 8 min 25 s |
| windows (0) | 652 | 57 | 0 | 8 min 37 s |
| windows (1) | 736 | 76 | 0 | 3 min 4 s |
| windows (2) | 895 | 76 | 0 | 4 min 29 s |
| windows (3) | 891 | 62 | 0 | 6 min 21 s |
| interface, vitest | 862 | 0 | 0 | 33 s |
| interface, Playwright | 62 | 0 | 0 | 2 min 24 s |
| interface, the app's own browser tests | 79 | 0 | 0 | 1 min 11 s |
| desktop | 7 | 0 | 0 | below 1 s |

The three failures are in `tests/test_browser_trial.py`, so they belong to the trial and not to the app. Two stop at
`NotImplementedError: posix_spawn: setsid unavailable on this platform`: the Python that GitHub's Linux job uses cannot start
a program in a session of its own in that way. The third looks at the result of each way to start and finds one without
`open_ports`, most likely for the same reason.

A new test file moves others to another part of Windows, so the parts of two runs cannot be compared one by one. Together
they took 23 min 47 s in the first run and 22 min 31 s in this one. A time in these tables says what to expect, and not that
one version is faster than another.

## How it is used

- Before each release of the upgrade, GitHub's run is put beside the first table. Every test of 0.9.4 still passes, or the
  report of the release says which one went and why. More tests are expected.
- The typing-speed test in `frontend/e2e/editor.spec.ts` depends on how busy the machine is. It may be repeated once. It is
  never switched off.
- What 0.9.4 saved is kept in `tests/fixtures/compat/0.9.4/`, written by 0.9.4 itself: settings, chats, a long job,
  requirements, and a chat in which a model used the browser. `tests/test_compat_0_9_4.py`, `tests/test_compat_0_9_3.py`
  and `frontend/src/__tests__/compat-094.test.tsx` open them with the code of today.
