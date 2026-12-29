## Repeating read-only tasks can compare answers (2026-12-28)

**Chat apps** · A repeating task with read-only tools can compare its findings with its last answer.

Kazma keeps the answer separate from the instruction and marks it as partial if it exceeds 16,000 characters. If a tool is denied before the task has read anything from outside, as with a page that the task doesn’t name by its address, Kazma starts once more without the answer and with the whole time limit. Only one result goes to the chat. Changing the instruction starts a fresh comparison. Reminders, one-time tasks and tasks with write access get no previous answer.

After a missed or failed run, Kazma can use the last result still in the task’s delivery history. A forget request rules out older answers in the same space, even for unrelated requests. With Spaces off, this also covers the owner’s answers about older accounts. Kazma omits answers without a date or a matching forget journal, including on the first run after upgrading.
