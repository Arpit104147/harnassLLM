---
name: undo-change
description: Take back the last change without losing other work.
metadata:
  title: Undo a change
  group: Change
  mode: code
  changes: "yes"
---

1. Undo only what you changed, using the edits in this chat. Say which files.
2. Never use git reset, checkout or clean: they would also delete the user's own work. Take back a commit with `git revert`.
3. Check that the project works as before.
