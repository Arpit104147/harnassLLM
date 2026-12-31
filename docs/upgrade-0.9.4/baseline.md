# Baseline before the 0.9.4 upgrade (main 3a49dc1, 31 Dec 2026)

## Backend tests

Command, run once on main in the build sandbox (Linux, Python 3.13, 4 CPUs):

    python -m pytest -q --no-header -p no:cacheprovider

Result:

    5 failed, 2645 passed, 8 skipped, 2 warnings in 527.84s (0:08:47)

The 5 failures all come from the sandbox, not from the app:

| Test | Why it fails here |
|---|---|
| `tests/test_cloud_services.py::test_the_system_watches_the_line_to_a_server` | Known: sandbox-only. It checks that keep-alive is on for the socket of a local connection; in the sandbox `SO_KEEPALIVE` reads 0 (the sandbox's network layer, not the app's client settings). |
| `tests/test_web_tool.py::test_a_name_cannot_change_its_address_after_the_check` | The sandbox sets `HTTPS_PROXY`. Behind a proxy the web tool leaves the name lookup to the proxy (`tools/web.py`), so the test's stand-in name lookup is never asked and the request goes to `example.org` by name. |
| `tests/test_web_tool.py::test_a_name_that_is_not_found_is_not_tried` | Same cause (proxy set in the sandbox). |
| `tests/test_web_tool.py::test_the_next_address_is_tried_when_one_does_not_answer` | Same cause (proxy set in the sandbox). |
| `tests/test_save_points.py::test_the_repository_cannot_start_a_program` | The test's own first check fails: with the sandbox's Git 2.43, a plain `git status` did not start the `core.fsmonitor` program, so the marker file is never made. The part about the app is not reached. |

These 5 count as the baseline. A later phase must not add failures beyond them; on a normal computer without a
proxy, the web tool tests and the save point test are expected to pass.

## Known flaky tests (not in this run)

- `frontend/e2e/editor.spec.ts`: "typing in a file with 5,000 lines does not wait". It measures speed, so it can fail
  on a busy or slow machine. It is part of the Playwright end-to-end suite, which was not run for this baseline.

## Not run for this baseline

- Frontend unit tests and build (`npm --prefix frontend run test` / `build`) and the Playwright e2e suite: the
  sandbox has 4 CPUs shared by 12 parallel workers, so the coordinator runs them after merging.

## Safety net added in phase 1

- `tests/fixtures/compat/`: files that the app itself wrote, once with the code of tag `v0.9.3` and once with
  main: three `settings.json` files (rollover modes auto / ask / off, strategies archive / fast_compress, changed
  `explore_tool`, and on main also `verification_level` and `browser_tool`), a chat in `sessions.db` (messages,
  a tool call, a step, a memory, a compressed summary), its long job (`session/job.json`, a `SavedJob`) and its
  requirements (`session/rules.json`). Added after the review: `settings_all_changed.json` with every setting
  changed, and `chats.db` with three shortened chats (archives, a space, documents, costs, memories).
  `make_fixtures.py` there writes them again.
- `tests/test_compat_0_9_3.py` (28 tests): every saved value comes back, and a setting that is renamed or dropped fails; keys, columns and
  fields of a later version do not stop loading; settings saved again keep old and unknown keys.

    python -m pytest -q tests/test_compat_0_9_3.py    # 28 passed
