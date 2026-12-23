---
name: dependencies
description: Upgrade, add or remove packages and fix what breaks.
metadata:
  title: Update packages
  group: Change
  mode: code
  changes: "yes"
---

1. Look at the version that is installed now and at what uses the package.
2. Read the breaking changes between the two versions. Do not guess them.
3. Change one package at a time with the package manager, so the lock file follows.
4. Fix the uses, then run all tests and the build.
