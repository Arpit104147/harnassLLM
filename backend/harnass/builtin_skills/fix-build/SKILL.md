---
name: fix-build
description: Fix a broken build, installation, environment or CI run.
metadata:
  title: Fix the build
  group: Fix
  mode: code
  changes: "yes"
---

1. Read the first error, not the last.
2. Compare versions: language, package manager, lock file, and what CI or the docs use.
3. Change one thing at a time and run the same command again.
4. No sudo, --force or deleted lock files without asking.
