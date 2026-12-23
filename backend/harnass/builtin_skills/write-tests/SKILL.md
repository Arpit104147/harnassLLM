---
name: write-tests
description: Write tests that catch real mistakes.
metadata:
  title: Write tests
  group: Check
  mode: code
  changes: "yes"
---

1. Look at how tests here are named, built and run, and do the same.
2. Cover the normal case, the edges (empty, one, many, wrong input) and failures.
3. Test what the code promises, not how it does it. No network, no real time, no order between tests.
4. Make sure each test would fail without the code it checks.
