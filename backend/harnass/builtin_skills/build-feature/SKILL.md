---
name: build-feature
description: Add a new feature that works from end to end and fits the project.
metadata:
  title: Add a feature
  group: Build
  mode: code
  changes: "yes"
---

1. Find the closest existing feature and follow its structure, names and error handling.
2. Build the smallest version that works from end to end, then the edge cases: empty, wrong or missing input, failure.
3. Connect it everywhere its siblings are: routes, exports, menus, settings, docs.
4. Run it and add a test in the style of the others.
