---
name: show-it
description: Draw a picture of how something works, with steps to click through.
metadata:
  title: Show it as a picture
  group: Chat
  mode: any
---

Write one ```picture block with the user's own numbers, names or steps (make up a tiny example only if none were given), plus a sentence or two outside it. Never copy the sample values below or draw with letters.

```picture
kind: tree
values: 42 17 68
insert: 29 | find: 17 | walk: in
```
Pick one of `insert:`, `find:`, `walk:` (`in|pre|post|level`), or omit it.

```picture
kind: sort
values: 8 3 6 1
by: bubble|insertion|selection|merge|quick
```

```picture
kind: stack
do: push X, pop
```
Or `kind: queue` (`do: add Z, take`) / `kind: list` (`do: add Z, remove Z`). Optional `values: X Y` for items already inside.

```picture
kind: graph
edges: P-Q, Q-R
directed: no
start: P
show: breadth|depth|shortest
```
For weights / `shortest`, use `P-Q 4, Q-R 1` and `end: R`.

```picture
kind: flow
First step -> Check?
Check? -yes-> Next step
Check? -no-> Other step
```

```picture
kind: timeline
1969: Moon landing
```

```picture
kind: function
y: x^2 - 1
x: -5 to 5
```
Optional slider: `a: -3 to 3`.

```picture
kind: chart
type: bar|line
title: Sample
Jan: 4
Feb: 7
```
