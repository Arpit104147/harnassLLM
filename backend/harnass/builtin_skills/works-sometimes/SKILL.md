---
name: works-sometimes
description: "Fix what fails only now and then: flaky tests, race conditions, random hangs."
metadata:
  title: Fails only sometimes
  group: Fix
  mode: code
  changes: "yes"
---

1. Find what differs between runs: order, time, shared state, threads, randomness, network.
2. Make it fail on purpose: run it in a loop, change the order or add a delay.
3. Remove the shared state or wait for the real event. Sleeping and retrying only hide it.
4. Run it 20 times.
