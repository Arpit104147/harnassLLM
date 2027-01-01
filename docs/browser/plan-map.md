# Browser upgrade: who changes what

The map for everybody who works on the browser upgrade of 2027: 39 steps in four releases. A step is done when what its plan names under "Done when" is shown. Paths are under `backend/harnass/` unless they start with another folder of the repository.

**The rule:** in one round, no file has two owners. The owner of a file is the phase in the tables below. Whoever needs a few lines in the file of another phase writes them down ready to paste, and the owner or the one who joins the work puts them in. A new file belongs to the phase that makes it. Each step's own tests belong to its phase.

## Decided

| # | Choice | Decided |
|---|---|---|
| 1 | When Lightpanda comes | Last, in release 4, and only if the judgement in [engines.md](engines.md) is a yes |
| 2 | Which Chromium | The headless shell. Real frame numbers from the graphics chip may need the full one too |
| 3 | How the browser arrives | A download after a click, from Google's own server. The installers bring none |
| 4 | Ubuntu's rule for the sandbox | The .deb brings one AppArmor file for the app's browser folder. Chromium never starts without its walls |
| 5 | Windows, where Lightpanda does not exist | Chromium only |
| 6 | Memory beside a big local model | No Chromium below 1.5 GB free, at most 2 tabs below 3 GB, closed after 1 minute when memory is tight. First values, corrected by question b in [engines.md](engines.md) |
| 7 | Pages that load a library from the internet | Ask once for each site and project |
| 8 | Keeping logins of test pages for after a restart | Off |

## Release 1: own browser

| Step | Phase | Files |
|---|---|---|
| 0.1 Yardstick | 0 | `docs/browser/baseline.md` |
| 0.2 Try both engines | 0 | `benchmarks/browser/`, `.github/workflows/engine-trial.yml`, `docs/browser/engines.md` |
| 0.3 This map | 0 | `docs/browser/plan-map.md`, one line in `docs/upgrade-0.9.4/ownership.md` |
| 1.1 One connection | 1 | `runtime/cdp.py`, `runtime/devtools.py` |
| 1.2 Own Chromium | 1 | `runtime/browser_builds.py`, `runtime/browser_pins.json`, `server/routes_browser.py`, `frontend/src/features/settings/BrowserPage.tsx` |
| 1.3 Sandbox | 1 | `installer/harnassllm-browser.apparmor`, `frontend/src-tauri/tauri.conf.json`, `runtime/browser_builds.py` |
| 1.4 One manager | 1 | `runtime/browser_runtime.py`, `engine/page_check.py`, and the wiring in `server/app.py`, `engine/prompt.py`, `engine/finish_checks.py`, `tools/registry.py` |
| 2.1 Same actions on any engine | 2 | `tools/browser.py` and the files it is split into, `tools/browser_js.py`, `inspect_page` in `runtime/dev_servers.py` (lines for phase 4) |
| 4.3 Servers | 4 | `runtime/dev_servers.py`, `server/routes_servers.py`, `frontend/src/features/details/ServersTab.tsx` |
| 5.1 The gate | 5 | `runtime/browser_gate.py` |
| 5.5 Separate and clean | 5 | `end_program.py`, and lines for `runtime/browser_runtime.py` (phase 1) |
| 6.3 Old settings and chats | 6 | `config.py`, `server/routes_settings.py`, `frontend/src/features/settings/draft.ts`, `tests/fixtures/compat/`, `tests/test_compat_*` |
| 7.1 Shared tests | 7 | `tests/test_engine_contract.py`, `tests/fakes/`, `.github/workflows/ci.yml` |
| 7.3 Packaging | 7 | `.github/workflows/release.yml`, `installer/check_app.sh`, `installer/check_backend.py`, `SECURITY.md`, `README.md` |
| 7.4 Final check | 7 | `docs/browser/report.md` |

## Release 2: small models

Opens with 6.1, 6.2 and 2.2, one after the other. The rest comes side by side.

| Step | Phase | Files |
|---|---|---|
| 6.1 Search for installed browsers goes | 6 | `runtime/devtools.py`, `runtime/browser_runtime.py` (in the opening round only), the "Install Chrome" texts in `BrowserTab.tsx`, `GeneralPage.tsx`, `README.md`, `CONTRIBUTING.md` |
| 6.2 Double code goes | 6 | `engine/page_check.py`, `runtime/dev_servers.py` |
| 2.2 Element numbers that stay | 2 | `tools/browser_js.py`, `tools/browser_actions.py` |
| 2.3 Short description | 2 | `engine/tool_schemas.py`, `engine/tool_check.py`, `evals/browser_tasks.py` |
| 3.1 Short page text | 3 | `tools/browser_snapshot.py`, lines for `tools/browser_js.py` (phase 2) |
| 3.2 Only what changed | 3 | `tools/browser_snapshot.py`, lines for `engine/archive.py` (phase 4) |
| 3.3 Proof after each action | 3 | `tools/browser_verify.py`, `engine/rule_check.py`, `engine/finish_checks.py`, lines for `tools/browser_actions.py` (phase 2) |
| 3.5 Screenshots that fit | 3 | `tools/browser_pictures.py`, `engine/prompt.py` |
| 3.7 Memory and processor | 3 | `runtime/browser_governor.py`, `runtime/browser_runtime.py`, `runtime/system.py` |
| 3.8 Several actions in one call | 3 | `tools/browser_steps.py`, lines for `engine/tool_schemas.py` and `engine/tool_check.py` (phase 2) |
| 4.4 Context and Archive | 4 | `engine/compress.py`, `engine/archive.py`, `engine/context_budget.py` |
| 4.5 Usage | 4 | `engine/analytics.py`, `engine/atif.py`, `frontend/src/features/details/UsageTab.tsx` |
| 5.4 Secrets and hidden orders | 5 | `scrubber.py`, lines for `tools/browser_snapshot.py` (phase 3) |
| 7.2 Old against new | 7 | `docs/browser/benchmark.md`, new files in `benchmarks/browser/` |
| New settings of 3.7 | 6 | `config.py`, `server/routes_settings.py`, `frontend/src/features/settings/draft.ts` |
| 7.4 Final check | 7 | `docs/browser/report.md` |

## Release 3: see and repair

| Step | Phase | Files |
|---|---|---|
| 3.4 Checkpoints | 3 | `tools/browser_state.py`, `engine/job_runner.py` |
| 3.6 From an error to its line | 3 | `engine/browser_debug.py`, `engine/source_map.py`, `engine/finish_checks.py` |
| 3.9 Saved page checks | 3 | `engine/page_tests.py`, `engine/finish_checks.py`, `engine/job_runner.py`, `engine/verification.py` |
| 4.1 Browser tab | 4 | `frontend/src/features/details/BrowserTab.tsx`, `frontend/src/features/browser/`, `server/routes_browser.py`, `frontend/src/api/client.ts` |
| 4.2 Live picture | 4 | `frontend/src/features/browser/LiveView.tsx`, `server/routes_browser.py`, `runtime/browser_runtime.py` |
| 4.6 Tasks, jobs, Editor, Skills | 4 | `frontend/src/features/job/JobPanel.tsx`, `frontend/src/features/editor/`, `builtin_skills/web-and-games/SKILL.md`, lines for `engine/job_runner.py` (phase 3) |
| 5.2 Asking before outside sites | 5 | `permissions/broker.py`, `tools/browser_actions.py`, `frontend/src/features/conversation/PermissionCard.tsx`, `frontend/src/features/settings/PermissionsPage.tsx` |
| 5.3 Downloads and uploads | 5 | `tools/browser_actions.py`, `permissions/broker.py` |
| New settings of 3.4, 3.9 and 4.2 | 6 | `config.py`, `server/routes_settings.py`, `frontend/src/features/settings/draft.ts` |
| 7.4 Final check | 7 | `docs/browser/report.md` |

## Release 4: second engine

Only after a yes in [engines.md](engines.md). 1.5 first, the rest beside each other.

| Step | Phase | Files |
|---|---|---|
| 1.5 Lightpanda | 1 | `runtime/lightpanda.py`, `runtime/browser_pins.json`, `tools/walls.py`, `frontend/src/features/settings/BrowserPage.tsx` |
| 1.6 The chooser | 1 | `runtime/browser_router.py`, lines for `engine/name_check.py` |
| New setting of 1.5 | 6 | `config.py`, `server/routes_settings.py`, `frontend/src/features/settings/draft.ts` |
| 7.1 Shared tests for Lightpanda | 7 | `tests/test_engine_contract.py`, `tests/fakes/`, `.github/workflows/ci.yml` |
| 7.4 Final check, complete | 7 | `docs/browser/report.md` |
