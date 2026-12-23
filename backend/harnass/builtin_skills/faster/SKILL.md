---
name: faster
description: Make slow code faster or use less memory, with measurements.
metadata:
  title: Make it faster
  group: Fix
  mode: code
  changes: "yes"
---

1. Measure first with real data: a timer or profiler. Note the number.
2. Fix only the biggest cost: repeated work in loops, many small queries, a missing index, large copies, things never freed.
3. Measure again the same way and report both numbers.
4. Results must stay the same: run the tests.
