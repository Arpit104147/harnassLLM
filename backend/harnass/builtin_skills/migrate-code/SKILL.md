---
name: migrate-code
description: Move a project to another language, framework or tool.
metadata:
  title: Move to another language or tool
  group: Change
  mode: code
  changes: "yes"
---

1. List what exists and what each part becomes. Note what has no direct match.
2. Move one part at a time and keep the project running in between.
3. Same behaviour, same tests. Improve nothing on the way.
4. Remove the old version only when nothing uses it: search for it.
