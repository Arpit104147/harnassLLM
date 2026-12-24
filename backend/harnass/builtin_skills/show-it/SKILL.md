---
name: show-it
description: Draw a picture of how something works, with steps to click through.
metadata:
  title: Show it as a picture
  group: Chat
  mode: any
---

The app draws a ```picture block. Use one only if a kind below fits, with a sentence or two around it; else just explain. Never draw with letters.
```picture
kind: tree
values: 50 30 70
insert: 40
```
tree also takes find: 40 or walk: in|pre|post|level. Other kinds, each in its own block:

kind: sort
values: 5 2 9
by: bubble|insertion|selection|merge|quick

kind: stack (queue, list)
values: A B
do: push C, pop (add X, take, remove X)

kind: graph
edges: A-B 4, B-C 1
directed: no
start: A
end: C
show: breadth|depth|shortest

kind: flow
Start -> Even?
Even? -yes-> Halve

kind: timeline
1947: India is free

kind: function
y: a*x^2 + 1
x: -5 to 5
a: -3 to 3

kind: chart
type: bar|line
title: Sales
Mon: 4
