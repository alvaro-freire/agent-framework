---
name: hands-on
description: The user lets this director session do hands-on work for a while. Only the user types /hands-on.
disable-model-invocation: true
---

`hooks/director-guard.py` grants this director session 15 own-work calls (set by
`guards.director_guard.hands_on_calls`) and logs the grant to
`~/.claude/hook-observe.jsonl`. Do the hands-on work the user asked for, then go
back to delegating. When the calls run out, the guard asks you to delegate again.
