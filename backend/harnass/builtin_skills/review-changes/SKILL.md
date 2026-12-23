---
name: review-changes
description: Look for real problems in code or changes, without editing.
metadata:
  title: Review the code
  group: Check
  mode: code
---

1. Look at the diff, then at the code around it and its callers.
2. Search for wrong logic, missed cases, broken callers, unsafe input, leaks and leftovers. Skip matters of taste.
3. For each finding: `file:line`, an input that breaks it, and the fix. Worst first.
4. If it is fine, say so. Change nothing.
