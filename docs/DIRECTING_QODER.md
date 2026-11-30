# How I directed Qoder

*Overnight Tilt · Moomoo x Qoder AI Trading Agent Challenge, 19–27 November 2026*

I am one person with a day job. I had a trading idea from my own research, nine days, and a paper account I could not reset. I did not write this system line by line. I directed Qoder: Qoder Desktop as the engineer on my machine, Qoder Cloud Agents as the runtime that trades. This note explains how, because the way I worked with it is the part I would reuse.

## The arrangement

**I owned the decisions.** The strategy, the risk limits, every go-live call, every login and authorisation, and what we would not trade.

**Qoder owned the work.** It built the project, deployed the agents, ran the tests, operated the system, and reviewed its own output against evidence.

**We talked through files, not chat.** Early on I found that chatting with a coding agent loses things: instructions drift, results scroll away, nothing is checkable later. So I set up a written protocol (`handoff/PROTOCOL.md`):

- I write one task at a time to `handoff/NEXT.md`, numbered, with an explicit scope ("no orders", "this task places orders", "do not touch the trading code").
- Qoder does exactly that task and writes a report to `handoff/reports/<n>.md` in a fixed shape: what it did, what it verified with evidence, what it could not verify, what it thinks is wrong with the design, every order placed.
- Qoder waits for the next task with a small blocking script (`handoff/wait_next.sh`), so it picks up new work without me typing "next" each time.
- Standing rules that hold for every task: never edit the strategy, limits or agent prompts; only the paper-trading order tools; never claim something works without running it; and **if a task is unclear or unsafe, stop and say so**.

That last rule turned out to matter most.

## What I asked for, and what came back

Twenty-one tasks in nine days. The reports are all in `handoff/reports/`, including the ones where things went wrong.

| Days | What I asked Qoder to do | What happened |
|---|---|---|
| 19 Nov | Set up the project from my design; compute the signals; rehearse orders (tasks 1–4) | Project, signal code and tests built. **Qoder refused my first two rehearsal requests**: one had an undefined risk baseline, the other would have bought on margin in a practice account with negative cash. I narrowed the test to one share of each ETF in the competition account; it passed and proved TQQQ was tradable. |
| 19–20 Nov | Deploy to Qoder Cloud Agents (tasks 5–8) | **Qoder refused to deploy until it knew how state would persist**, and found that cloud runs do not keep files reliably. I redesigned the risk rules to need no memory at all. It then built four Forward templates with per-agent tool policies, bound the credential vault, and wrote the Forward API client `tools/qca.py`. |
| 20 Nov | Make the cloud cycle work, read-only first (tasks 9–14) | Each run surfaced one real problem: child agents without credentials, agents with no clock, a 16-minute stock screen, a model mis-averaging 250 prices, a coordinator agent that stalled. I fixed the design each time and Qoder re-ran it, until three clean dry cycles in about 40 seconds each. |
| 20 Nov | Go live (task 15) | The cloud coordinator stalled again on the first real cycle. I took it off the trading path and moved the hand-offs between the three specialist agents into a small desktop script. The first real trade followed: 62 QQQ. |
| 21 Nov | Test everything; build the skill, report and deck (tasks 16–17) | Qoder wrote 106 tests for the hand-off script and dashboard and **found 18 defects** before the market reopened. It packaged the reusable skill and drafted the report and deck. |
| 21 Nov | Take over the hand-off script (task 19) | Qoder added independent verification of every execution, fail-closed handling of a failed executor session, expiry checks and calendar checks, and replayed the first day's real cycles to prove nothing changed. From then on it maintained the script. |
| 21 Nov | Redesign the deck (task 20) | Native charts, an architecture diagram and a risk ladder. **Qoder also corrected my own write-up** where I had overstated things: a test count, a timeline, who built what. |
| 25 Nov | Act as operations analyst (task 21) | Daily reviews, overnight versus intraday attribution, execution shortfall against official prices, and a pre-declared backtest of the volatility rule I had left out. |

## Three things I learned about directing an agent

**1. Give it the right to say no, and mean it.** Qoder declined three tasks I had written badly. Each refusal cost an hour and produced a better system: the margin rule, the stateless risk design, and the decision to verify persistence before deploying. An agent that only says yes would have placed the margin trade.

**2. Keep arithmetic in code and judgement in the models.** The cloud agents are good at reading data, following a protocol and placing orders carefully. They were bad at averaging 250 numbers and had no clock. Once the code did the sums and checked the models' answers, the cycles became short and dependable.

**3. Ask for evidence, not reassurance.** Every report had to say what was verified and what was not. That is how the 18 defects were found, how the cloud-watch runs were counted, and how my own exaggerations in the write-up were caught. It is also why the results section of the report shows the losing nights.

## Where to look

- `handoff/PROTOCOL.md`: the rules Qoder worked under
- `handoff/reports/`: every report Qoder wrote, unedited, including the refusals
- `AGENTS.md`: the deployed agents and their tool permissions
- `reviews/`: Qoder's daily operations reviews
- `report/index.html` and the deck: the results
