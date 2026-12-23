---
name: safe-edit
description: Rename, move, split or clean up code without changing what it does.
metadata:
  title: Tidy up code
  group: Change
  mode: code
  changes: "yes"
---

1. Find every use first: code, strings, tests, config and docs.
2. Keep the behaviour the same. Run the tests before and after.
3. One kind of change at a time. Do not fix other things on the way; mention them.
4. Leave no unused code or old names behind.
