# Strategy and risk design

**One line:** hold Nasdaq-100 exposure mostly overnight and little during the cash session, only while the long-term trend is up, plus a small basket of oversold large caps — every rule taken from a research archive in which most ideas we tested failed.

All numbers the agents act on live in [`risk_limits.yaml`](risk_limits.yaml). This document explains why those numbers exist.

## 1. Thesis and edge

We spent 2024–2026 testing more than 30 trading ideas on our own account history and on 28 years of market data. Most failed. We trade only the ones that passed, and we say so about the rest.

| Rule | What the data showed | Evidence | Used here as |
|---|---|---|---|
| Overnight effect | QQQ earned +13.9%/yr from prior close to open and −0.3%/yr from open to close, with higher intraday volatility | 1999–2026, ~7,000 sessions, t = 5.1, positive in 23 of 28 years | Core sleeve: 1.30x overnight, 0.40x intraday |
| Trend switch | Holding only while the 50-day average is above the 200-day cut max drawdown from −84% to −36% | 1998–2026 daily | On/off switch for the core sleeve |
| Weak session after a big up day | With the trend on, the cash session after a > +1.5% day averaged −21 bp | 461 days, t = −3.3, negative in all three sub-periods | Intraday target goes to 0 that day |
| Single-stock reversal | Liquid stocks above their 200-day average that fell > 8% in 5 days beat peers by +0.40% over the next 5 days | 1998–2026, ~20,000 events, t = 3.7 | Satellite sleeve, small fixed size |
| Earnings exclusion | Drops caused by an earnings release did not revert (−0.51% vs non-earnings drops) | SEC 8-K dates, t = −2.3 | Filter on the satellite sleeve |

Why the overnight rule is tradable here and was not adopted in our live account: it needs about 500 trades a year, which costs too much with real commissions and slippage. The competition charges a flat US$0.99 per stock order, so two round trips a day cost about US$4 on a US$100,000 account.

### Backtest of the core rule (ideal weights)

Reproduce with [`evidence/backtest_overnight_tilt.py`](evidence/backtest_overnight_tilt.py). QQQ daily bars, no costs, flat when the trend switch is off. It tests the exposure rule at ideal weights; it does not model TQQQ tracking, whole shares, the per-ticker cap, the satellite sleeve or the risk responses.

| Variant (2010–2026) | Annual return | Volatility | Sharpe | Max drawdown | 6-session window: 5th / 95th percentile |
|---|---|---|---|---|---|
| Buy and hold 1.0x | 18.9% | 20.7% | 0.91 | −35.1% | −4.49% / +4.82% |
| Trend switch 1.0x | 15.4% | 18.2% | 0.84 | −29.1% | −3.87% / +4.21% |
| **Ours: 1.30x overnight, 0.40x intraday, skip after big up day** | 18.5% | 15.7% | **1.18** | −31.9% | −2.98% / +3.66% |
| Maximum leverage 2.0x all day | 30.7% | 36.5% | 0.84 | −52.5% | −7.75% / +8.51% |

The same ranking holds for 1999–2026 (Sharpe 1.14 vs 0.51 buy and hold) and 2020–2026 (1.15 vs 0.82).

## 2. What we chose not to trade

Stated so judges can see the rules were not picked after the fact.

- **Maximum leverage.** Same Sharpe as holding, 2.5 times the tail loss, and the competition account cannot be reset.
- **Options.** No validated result in our archive and no historical options data through the Moomoo MCP to test one. `options_allowed: false`.
- **Breakout stock picking.** Six variants on ~5,000 US stocks all lost to random entry.
- **Stock-selection factors.** 21 tests on our data and 60 on Kenneth French's survivorship-free portfolios; none passed out of sample after 2016.
- **Buying dips on the index.** Drawdowns of 3%, 5% and 8% from the 20-day high were indistinguishable from buying on any day.
- **Waiting for a bounce to confirm.** The worst condition we tested: −1.2% over the next 10 days, t = −2.6.

## 3. Rules

### Core sleeve

1. **Switch.** If QQQ's 50-day average is at or below its 200-day average at the prior close, the sleeve is flat.
2. **Evening build, 15:40 ET.** Bring QQQ-equivalent exposure to 1.30x equity: QQQ up to US$39,000, then TQQQ (counted at 3x) for the remainder. This uses about US$69,000 of cash and no borrowing.
3. **Morning reduce, 09:35 ET.** Sell TQQQ and keep QQQ. The target is 0.40x; with the US$39,000 QQQ cap the result is 0.39x, and the gap is accepted.
4. **Skip rule.** If the prior session closed up more than 1.5%, also sell QQQ at 09:35 and hold nothing intraday.
5. **Half day, 27 Nov.** No evening build on the final session; the account is marked at the 13:00 ET close.

### Satellite sleeve (designed, not traded)

Disabled before go-live. In the cloud dry run the stock screen took most of a 16.5-minute cycle, so an evening run could not have finished before the close, and 20 November was the last day an entry could complete its holding period. We kept the rule and its evidence here and switched it off (`reversal.enabled: false`) instead of shipping something that would have delayed the core trade.


1. **Screen** the Nasdaq-100 and S&P 100 at 15:40 ET for names down 8% or more over 5 sessions and still above their 200-day average.
2. **Reject** any name with an earnings release inside those 5 sessions, a price under US$1 or a market cap under US$500 million.
3. **Buy** US$4,000 per name, at most 5 names, no entries after 20 Nov.
4. **Exit** at the evening run of the 5th session after entry; a position that has not reached that by the final close is held and marked at the close. There is no per-name stop: our breakout research found stops are hit more often after volatility expands, so risk is set by size. A 25% loss on one name costs 1% of the account.

## 3b. Orchestration: models propose, code verifies

Three cloud agents do the work, each with its own tool permissions: a **Researcher** (market data only), a **Risk auditor** (market data and account reads, no order tools) and an **Executor** (the only one that can place paper orders).

The hand-offs between them are done by a small desktop script, `tools/run_cycle.py`, not by a fourth model. We built and tested a cloud Coordinator agent in Qoder Cloud Agents first. It stalled on about half of its runs with "Model returned no usable text or tool calls" immediately after a child agent replied (reports 013 and 015 in `handoff/reports/`), including the first real cycle, while the three specialists ran reliably on their own. A step that fails half the time cannot sit in front of an order, so we replaced it with code.

That change also made the system stricter. The script recomputes the researcher's exposure from its own closes and the auditor's dollar targets from the reported equity, using the same `risk_limits.yaml`, and places nothing if either differs. It reads the clock and the calendar itself, which the agents could not. A cycle takes about one minute.

The cost: scheduled runs depend on one always-on machine (launchd, job `com.moomooqoder.cycle`) instead of the cloud scheduler. If it is off, nothing trades and positions stay as they are.

## 3c. How it was built: one owner directing Qoder

The owner set the strategy from his own research archive, made the go-live decisions and handled the account logins and authorisations. He directed Qoder through written task briefs and Qoder's written reports, exchanged as files in `handoff/` under a fixed protocol (`handoff/PROTOCOL.md`), so every instruction and every result is on record. The full account is in `docs/DIRECTING_QODER.md`.

**Qoder was the builder and the operator.** In Qoder Desktop it scaffolded the project, wrote the signal code, the Forward API client (`tools/qca.py`), the report and deck generators, the reusable skill and a test suite of more than 300 tests, and it ran the first order-mechanics test in the competition account. In Qoder Cloud Agents it deployed the agents with per-agent tool permissions (14, 19 and 11 allowed tools; live-trading and crypto tools denied on all of them) and bound the credential vault. Every trading cycle runs on three Qoder cloud agents, and a read-only scheduled risk watch runs on a fourth session of the risk auditor.

**The owner wrote the briefs and reviewed every report.** Review of the dry-run evidence Qoder collected led to three redesigns: credentials scoped to the session so child agents could authenticate, a real time source for agents that have no clock, and taking arithmetic away from the models after one of them mis-computed a moving average. Qoder tested the desktop hand-off script, rewrote its execution and verification paths, and has maintained it since.

**Qoder had the right to say no, and used it.** It declined three tasks that were unsafe or ill-defined as written (a scaled-down "full risk cycle" whose risk baseline was undefined; buying on margin in a practice account with negative cash; deploying agents before anyone had established how their state would persist), and each time the design got better. After the first day of trading its regression tests found 18 defects in the hand-off script and the dashboard. None had affected a trade; all 18 were fixed before the market reopened, and the fixes were checked by replaying the first day's real cycles.

The lesson we would reuse: do not let the same hand both write and approve. Give the builder the right to say no.

## 4. Risk controls

Every control is evaluated from the live account on each run. Nothing has to be remembered between runs, so a restarted or fresh cloud session cannot lose the risk state.

| Trigger | Response | Who enforces it |
|---|---|---|
| Equity at or below US$95,000 (−5%) | Every target halved | Risk auditor |
| Equity at or below US$92,000 (−8%) | Sell everything, buy nothing. Once flat, equity stays below the level, so the system stays flat without needing a flag | Risk auditor orders, executor sells |
| Trend switch turns off | Core sleeve flat at the next scheduled run | Researcher reports, auditor enforces |
| Selected account is not the competition account (ID and name) | No orders, alert | Auditor and executor |
| Market not in its regular session, or the quote is not from today's session | No orders | Auditor and executor |
| Two consecutive order rejections | Stop the batch, alert | Executor |
| The agents and the code disagree on exposure or dollar targets | No orders that cycle | `tools/run_cycle.py` |
| Human unloads the launchd job | Nothing runs; positions stay as they are | Human |

Position limits we set for ourselves, each tighter than the competition's: US$39,000 per ticker (rule: US$40,000), 20 orders a day (rule: 200), 8 open positions (rule: 100), no shorting, no borrowing.

The −8% kill level is about three times the 5th-percentile six-session loss in the backtest (−2.98%), so it should trigger only in a March-2020-type gap, which is the case where we want to be out.

**What we removed and why.** An earlier version had a −2.5% daily soft-loss rule and a derisk state that only a human could clear. Both needed state stored between runs. The cloud platform's documentation shows that files are not guaranteed to survive between scheduled runs, so those rules could have stopped working without anyone noticing. We replaced them with rules that need no memory.

**Hourly checks.** A risk-only run each hour of the session applies the two equity levels to the positions actually held, so a fall during the day is acted on within the hour and not only at the next scheduled trade.

## 5. What would prove us wrong

- **In the competition window:** nothing. Six sessions cannot confirm or refute a 6.5 bp per night edge; the standard deviation of a six-session result is about 2.5%. We report the result either way.
- **Implementation shortfall:** if our fills at 09:35 and 15:40 lose more than 5 bp per round trip against the official open and close, the paper edge does not survive execution. Every fill is logged with its quote; the daily review computes the shortfall against the official prices.
- **Regime:** a close of the 50-day average below the 200-day turns the core sleeve off.

## 6. Known weaknesses

- At the 18 Nov close QQQ (659.51) was 3.4% below its 200-day average (682.81) and 7.7% below its 50-day (714.36). The switch is on because the 50-day is above the 200-day, but the trend is weak.
- TQQQ's 3x multiple applies to the close-to-close move; holding it overnight only tracks 3x the overnight move approximately.
- The reversal data contains only stocks that still exist, so the true edge is lower than +0.40%.
- The weak-session rule was found while reading a conditions table and then checked for robustness; it was not a prior hypothesis.
