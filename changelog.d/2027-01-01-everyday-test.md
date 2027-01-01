## A test that shows whether a person gets what they asked for (2027-01-01)

**Developer** · `scripts/everyday_test.py` sends eight everyday requests to a private Kazma and checks what arrived.

It goes through Kazma's real Telegram part, looks at the file, the message or the changed line, and counts the approvals. With `--scripted` a scripted model answers and nothing is paid; a run with a real model needs a spending stop.
