---
id: task-ledger
title: Task Ledger
sidebar_label: Task Ledger
description: Durable task state that intent resolves against — continuation binding, structural clarify, and git-write blast-radius limits (2026-08)
---

# Task Ledger

> This page is published at [kazma.ai/docs/task-ledger/](https://kazma.ai/docs/task-ledger/) ([Arabic](https://kazma.ai/ar/docs/task-ledger/)).

> **Born from a live incident (2026-08-27).** The user replied
> *"proceed with next"* to a running brand-name sweep. The turn's transcript
> had just been truncated to a 158-char fragment by a mid-stream stop, so
> the loudest signal left in the prompt was the ambient workspace
> ("uncommitted changes…") — and the model resolved "next" to a
> `git commit` of unrelated config. A commit requires its own approval.
>
> Once a chat has a task on record, Kazma checks it before acting on
> "continue". Without a next step it can answer in words or ask a question.
> Git changes still need your approval, even under YOLO.

## What it is

One **active ledger per conversation**, stored in its own SQLite database
(`kazma-data/task_ledgers.db`, WAL) — never inside the chat transcript:

| Field | Meaning |
|-------|---------|
| `goal` | The request that started the task (seeded from your first message of 40 characters or more; the agent can read it back with the tool). |
| `steps` | The declared plan — each step with `pending / running / done / blocked / failed` status and a one-line result. |
| `next_action` | **The binding target**: the agent's own declared next step. When the task has a plan, the plan's next open step comes first. |
| `findings` | Durable results worth keeping (e.g. the green-names list). |
| `open_questions` | Unresolved forks to ask the user about. |

Because it lives in SQLite, it survives restarts, browser refreshes,
truncated replies, and coming back to the same chat later — the resolution
surface cannot be corrupted by transcript bugs.

## How it stays current

Two writers, no extra LLM calls required:

1. **What Kazma says it will do next.** Kazma reads the last three nonempty
   lines of its answer, leaving out code blocks, quotes and tables. It looks
   for a label like *"Next: send the summary"* or *"التالي: إرسال الملخص"*,
   a promise like *"I'll check the logs"* or *"سأفحص السجل"*, or work it
   names like *"Now the social sweep for X, Y, Z"* or *"Checking the logs"*.
   The last declaration wins. A question, an offer, a story line like
   *"Then he dived again"* or an instruction like *"Then restart the PC"*
   gives Kazma no step to take.
   With `agent.task_runtime.enabled` off (it is on by default), a
   reply's ```` ```plan ```` fence becomes the ledger's steps too.
2. **The `task_plan` tool** — the agent records the task's steps. The
   old `task_ledger_update` tool is gone.

## How intent resolves

When your message is a short continuation ("proceed", "keep going", "continue",
كمّل، تابع), the supervisor consults the ledger **before** the turn runs:

- **An open step or a declared next action exists → BINDING.** The turn context states
  exactly which step "next" means — *"CONTINUATION BINDING: this means
  'the social sweep for potensfit, acerfit, voimfit'"* — with an explicit
  escape clause so a genuinely-new task still overrides it. The running step
  comes first, then the next one not begun.
- **Without a plan, a declared step is used once.** If Kazma says *"Next:
  send the summary to Ali"* and answers *"Sent"* when you say *"continue"* or
  *"yes, send it"*, another *"continue"* won't send it again. A new step in that
  answer takes its place. The step stays after a stop, a limit, an approval
  that still waits or a turn whose tools all failed, and after a short question
  about the weather in between. After a longer request Kazma asks before it
  goes back to the step. An approval you decline settles it.
- **A task on record, but no open step → STRUCTURAL CLARIFY.** **All tools are
  removed for that turn** — the agent physically cannot act on a guess. A
  misread costs one question, never an action. When the task never had a plan,
  Kazma goes on with its last answer (a story, an explanation) and asks only if
  going on needs a tool. When the plan has ended, it asks. A short "go ahead" to
  that question takes the option Kazma recommended.
- **A step waits for you → ANSWER, CONTINUE or SKIP.** When the last open
  step needs something only you can give, the plan shows "Waiting" and stays
  open. Your answer, or "continue" (كمّل), goes on with that step; "skip"
  (تخطى) leaves it out. Any other message is answered and the plan still
  waits.
- **Topic shift → SUPERSEDE.** A detected pivot marks the old ledger
  superseded, and a fresh one seeds automatically.

## Blast radius

Two hard limits so even a genuine misunderstanding stays cheap:

- **Git changes ask every time.** Both the chat graph and the swarm or IDE
  ask for one approval per change, even under YOLO or a task or tool grant.
  This includes commits, pushes, pulls, merges, checkouts, aliases and unknown
  Git commands. With approvals off, the chat refuses Git changes and the swarm still asks.
  Known reads such as `git status` follow the usual tool rules.
- **YOLO windows are 1 hour by default** (was 4). Override with
  `KAZMA_YOLO_TTL_SECONDS` (seconds, at least 60; `off` = no expiry) if you
  truly need longer. `/long yolo` and `/unrestricted` last as long as the
  task's time budget (6 and 12 hours by default).

## Operating notes

- The store is best-effort and never raises — a broken ledger degrades to
  "no ledger", never a failed turn.
- Ledgers are per-conversation thread, one at a time: a new task replaces a superseded one, a
  finished one is removed after 90 days, and forgetting a chat clears its record.
- Wiring lives in `kazma_core/agent/task_ledger.py` and the supervisor
  (`graph_supervisor.py`); tests in `tests/test_task_ledger.py`.
- Related: [Commitment layer](./commitment-layer) (semantic gates) and
  [Security & safety](./security-and-safety) (HITL tiers).
