---
name: worked-before
description: Find the change that broke something which used to work.
metadata:
  title: It worked before
  group: Fix
  mode: code
  changes: "yes"
---

1. Ask git what changed since it worked: log, diff, and packages or settings too.
2. With a quick check, let `git bisect` find the change. End with `git bisect reset`.
3. Explain why that change broke it, then fix it without losing what the change was for.
4. Add a test.
