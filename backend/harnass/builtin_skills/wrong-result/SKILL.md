---
name: wrong-result
description: Fix something that gives a wrong result without any error message.
metadata:
  title: Wrong result
  group: Fix
  mode: code
  changes: "yes"
---

1. Write down what should happen and what happens, with one concrete example.
2. Follow that example through the code and find the first place where the value is wrong.
3. Fix it there, not where it shows.
4. Check other callers, then add a test with this example.
