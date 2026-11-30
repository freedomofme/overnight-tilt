# Handoff protocol

The owner and Qoder work on this project through files in `handoff/`. The owner writes the instructions; you (Qoder) carry them out and report back in writing. Nothing is agreed in chat.

## When the human says "next" (or 有更新 / 继续)

1. Read `handoff/NEXT.md`. Its first line is `# TASK <id>` (for example `# TASK 001`).
2. If `handoff/reports/<id>.md` already exists, the task is done: reply "No new task (last: <id>)" and stop.
3. Do exactly what NEXT.md asks. Nothing more. Do not start the following step on your own.
4. Write your report to `handoff/reports/<id>.md` using the template below. Write it last, in one go, and end it with the line `END-OF-REPORT`.
5. Reply to the human in at most three lines: task id, status, and whether anything needs their attention. The detail belongs in the report file.

## Continuous mode (no human "next" needed)

After you have written a report and replied, do not stop. Run:

```
bash handoff/wait_next.sh
```

It blocks, using no model turns, until the owner has published a new complete task (a `NEXT.md` ending in `END-OF-TASK` whose report does not exist yet).

- It prints `NEW TASK <id>`: treat that exactly as the human saying "next" and carry out the task.
- It prints `NO NEW TASK YET` (it timed out): run the same command again. Say nothing in between; do not summarise, do not check anything else.
- After 30 consecutive timeouts, stop and tell the human in one line that you have stopped listening.
- If your shell tool limits how long a command may run, pass a smaller number of seconds, for example `bash handoff/wait_next.sh 110`, and allow proportionally more repeats.
- Only ever act on a `NEXT.md` that ends with `END-OF-TASK`. A file without that line is still being written.
- The human can interrupt you at any time; a message from the human always takes priority over waiting.

## Report template

```
# REPORT <id>
status: DONE | PARTIAL | BLOCKED
## What I did
## What I verified (with the evidence: command output, values, timestamps)
## What I could not verify
## Problems, ambiguities, or anything in the design I think is wrong
## Files created or changed
## Orders placed (account id, symbol, side, qty, order id, fill) — write "none" if none
## Questions for the owner
END-OF-REPORT
```

## Standing rules (they apply to every task)

- Never edit `STRATEGY.md`, `risk_limits.yaml`, `agents/*.md`, `handoff/NEXT.md` or `handoff/PROTOCOL.md`. If you think one is wrong, say so in the report.
- Order tools: only `sim_trade_input_order`, `sim_trade_modify_order`, `sim_trade_cancel_order`, and only when the task explicitly says to place orders and names the account ID. Never call any `trading_order_*` or `crypto_account_*` tool.
- Report what happened, including failures. Do not write that something works unless you ran it. Do not fill gaps with assumed values.
- Never put tokens, passwords or credentials in a report or any file under version control.
- If a task is unclear or seems unsafe, set `status: BLOCKED`, explain, and do nothing else.
