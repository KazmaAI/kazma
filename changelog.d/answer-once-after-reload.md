## Replies keep their place after a reload (2026-12-27)

**Chat** · Reloading a chat keeps the final answer separate from earlier tool steps.

When the task runtime adds a separate stop summary or asks for input, the model's answer stays above it. When a time limit or provider failure interrupts an answer, the words already streamed stay above the notice. After a successful correction, the background save no longer puts the discarded draft into thoughts.
