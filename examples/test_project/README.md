# Test Project — Mini Store Sandbox for `harnassLLM`

Point `harnassLLM`'s **Workspace** selector to:
`/home/arpit/Desktop/Harnass/examples/test_project`

Baseline before your test (`pytest -q` inside `examples/test_project`): **2 passed, 4 failed**.

## Try These Prompts in `harnassLLM` to Test Every Feature

1. **Repo Navigation (Graphify AST):**
   `Trace callers of line_subtotal and summarize how orders and pricing interact.`
2. **Planning (`/plan`) + Adaptive Reasoning Slider (`xhigh` / `max` / `Thinking`) + Diff Approval:**
   `/plan Fix all 4 failing tests in tests/test_store.py and verify pytest passes.`
   *(Inspect the unified diff permission bar -> click **Allow Once**, and test **Restore Snapshot** to revert an edit.)*
3. **Cross-Model Handoff + Worklog:**
   Start fixing `@app/pricing.py` with `google/gemma-4-26b-a4b-qat`, then switch in the sidebar to `qwen/qwen4-35b-a3b` or `unsloth/inkling-2-mini`, open the **Inspector -> Worklog** tab, and tell the second model: `Continue fixing remaining failures.`
4. **Checkpoint + Lossless Archive Recall:**
   Click **Checkpoint** (or send `/checkpoint fixed pricing`), then ask: `What did we change in pricing.py earlier?`
5. **Reset the bugs cleanly anytime:**
   ```bash
   git checkout -- examples/test_project
   ```
