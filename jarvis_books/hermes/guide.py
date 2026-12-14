"""What Hermes is told about Jarvis: the MCP server's instructions and the `jarvis` skill in Hermes' own home."""
from __future__ import annotations

INSTRUCTIONS = (
    "This is Jarvis Book Writer, Justin's Windows assistant app. Its tools reach his books, research, the planner, "
    "2 a Million, NEXUS, the games, the game studio apps, the phone and his computer. Use jarvis_overview to see "
    "the areas, jarvis_find_tools to get the exact tools and their arguments, then jarvis_use to run one. A result "
    "with needs_approval means Justin was asked on screen and on Telegram: tell him and don't repeat the call. "
    "Commands that could wipe a drive or break Windows are always refused; find another way.")

SKILL = """---
name: jarvis
description: Use Justin's Jarvis Book Writer app (books, research, planner, 2 a Million, NEXUS, games, studio apps, phone, computer control) through the jarvis MCP tools.
---

# Using Jarvis

Jarvis Book Writer is Justin's assistant app on his Windows laptop. Hermes reaches it through the `jarvis` MCP
server, which has three tools:

1. `jarvis_overview`: the feature areas, how many tools each has, and whether Hermes has full control.
2. `jarvis_find_tools`: search by plain words ("write chapters", "reminder", "2 a million plans", "run command");
   it returns each tool's name, what it does, its permission level and its JSON arguments.
3. `jarvis_use`: run one tool: `{"tool": "<name>", "arguments": {...}}`.

## How to work with Jarvis

- Look up the tool before using it; never guess a tool name or its arguments.
- Prefer Jarvis's own tools for Justin's books, research, plans, reminders and apps: they keep Jarvis's records,
  memory and undo history right. Use your own terminal only for work Jarvis has no tool for.
- Big jobs (a book, an upgrade, long research, a computer job) go in Jarvis's work queue: `jarvis_tell`, then
  `work_plan` and `work_review` before anything that changes something; `jarvis_queue` shows what is running.
- Writing books runs in the background: start it with `write_chapters` and check it with `job_status`.
- With full control on, changes run without questions, except installing or undoing an upgrade and release
  decisions, which always wait for Justin's yes. A result with `needs_approval` means he was asked; tell him and
  move on.
- Commands that could wipe a drive or break Windows are refused by Jarvis even with full control. Don't try to get
  around that.
- 2 a Million and Sports Betting use practice money only; never claim real money was made.
- Answer Justin in plain words: he is not a programmer. Say what you did and what you saw, never more.
"""
