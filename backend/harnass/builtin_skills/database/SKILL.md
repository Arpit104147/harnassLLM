---
name: database
description: Write queries, change a schema or create a migration safely.
metadata:
  title: Database work
  group: Data
  mode: code
  changes: "yes"
---

1. Read the current schema, the migrations and the queries that use it.
2. Migrations must work with the rows that exist, and be able to go back.
3. Use parameters, never text put together. Add an index for what is filtered or joined.
4. Try it on a copy. Never drop or overwrite data without asking.
