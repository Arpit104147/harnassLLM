---
name: merge-conflict
description: Resolve merge or rebase conflicts without losing either side.
metadata:
  title: Solve a merge conflict
  group: Fix
  mode: code
  changes: "yes"
---

1. List the files in conflict. For each, find out what both sides wanted (`git log --merge -p`).
2. Keep the intent of both. Do not simply take one side.
3. Search for leftover `<<<<<<<`, `=======` and `>>>>>>>`.
4. Run the tests before finishing. Never use reset or force.
