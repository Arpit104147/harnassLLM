---
name: security-check
description: Find and fix security holes.
metadata:
  title: Check security
  group: Check
  mode: code
---

1. Find where outside data comes in, and follow it to SQL, shell, file paths, HTML and templates.
2. Check that every route asks who the user is and what they may do. Look for secrets in code and logs.
3. Show how each hole could be used and how bad it is.
4. If you may change code, fix it with the safe way of the library, not with a home-made filter.
