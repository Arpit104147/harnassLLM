---
name: fix-tests
description: Make failing tests pass for the right reason.
metadata:
  title: Fix failing tests
  group: Fix
  mode: code
  changes: "yes"
---

1. Run only the failing test and read the first failure.
2. Decide from the intended behaviour whether the test or the code is wrong, and say why.
3. Fix that side. Never delete, skip or loosen a test to make it pass.
4. Run the whole suite.
