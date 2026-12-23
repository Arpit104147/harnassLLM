---
name: debug-verify
description: Find the cause of an error message, traceback or crash and fix it.
metadata:
  title: Fix an error
  group: Fix
  mode: code
  changes: "yes"
---

1. Read the whole message. Start at the last line that is in this project's own code.
2. Reproduce it with the smallest command.
3. Say the cause in one sentence, with proof, before you edit.
4. Fix the cause. Never hide it with try/except, a default value or a weaker test.
5. Run the same command again.
