# Permissions and rule boundaries

Treat this as the preserved contract, not a new grant. Resolve the actual project root and read its AGENTS.md, YAML and saved/effective policies before operating. Names below omit mcp__moomoo__; prefixes are not wildcards.

## Exact read sets

Market-data set (14):

- quote_stock_quote
- quote_market_snapshot
- quote_stock_basicinfo
- quote_cur_kline
- quote_history_kline
- quote_trading_days
- quote_market_state
- quote_stock_screen
- quote_plate_list
- quote_plate_stock
- quote_valuation_index_component_stock_list
- quote_financials_earnings_price_history
- quote_corporate_actions_rehab
- quote_order_book

Paper-account read set (5):

- sim_trade_account_list
- sim_trade_cash_info
- sim_trade_position_list
- sim_trade_history_order_list
- sim_trade_max_buy_sell

Executor order set (3):

- sim_trade_input_order
- sim_trade_modify_order
- sim_trade_cancel_order

Grant Researcher only the market-data set (14). Grant auditor market-data plus paper-account reads (19), explicitly denying orders. Grant Executor only quote_stock_quote, quote_order_book, quote_market_state plus paper-account reads and the three order tools (11). The current two-call Researcher and five-call auditor prompts are narrower workflows within these unchanged allowlists.

Keep built-ins Read/Glob/Grep only; deny Bash, Write, Edit, web/network, image, browser, custom execution and schedule management. Keep managed capabilities empty. Keep unlisted tools disabled/always_deny and named permitted tools enabled/always_allow. Never allow live account_*, trading_order_*, crypto_account_*, quote_modify_user_security or unrelated tools. Preserve existing explicit denials rather than substituting a broader prefix grant. The historical Coordinator has no moomoo capability and is not in the trading path; a historical Vault binding is recorded in reports 010/014.

## Account and execution guardrails

Require both configured competition account ID and name substring, explicit account arguments and verified market 100. Returned order market 2 is not a request argument; qty 0 is closed. Do not inspect unrelated-account balances/positions after discovery. Do not use practice, live or crypto accounts as fallbacks.

Require independent fresh same-cycle approval, never a prior run/report or a Skill instruction. Only Executor may place paper orders; keep 10-minute approval lifetime, sells before buys, whole shares, nonnegative free cash, per-ticker/position/order limits, fresh regular-session quotes, one replacement after confirmed cancellation and partial-fill reconciliation, and stop after two consecutive rejections. Count every submitted replacement against the daily limit. Do not use margin-inclusive buying power as cash. Never reset funds or enable options/shorting/borrowing.

Read numeric values from the human-approved YAML, not this reference. Current v6 uses 1.30x overnight/0.40x intraday, pinned trend, prior gain >1.5% intraday skip, $39,000 ticker buy cap, 20 submissions/day, 8 positions, $95,000 derisk (targets ×0.5 once) and $92,000 kill (flatten/no buys). Reversal is disabled. The old 120-second quote-age rule and persistent daily/peak loss states are not active.

Do not claim comprehensive enforcement: TASK019 added approval age, pinned expiry, all-held-symbol zero targets, exact kill verdicts and independent post-execution verification, tested offline. QQQM fallback, effective remote policy, daily limits and partial-fill cancellation remain incompletely verified. Use AGENTS.md's implementation caveats and raw evidence; preserve gaps rather than silently relaxing/fixing rules.

Source evidence in the project: risk_limits.yaml; agents/researcher.md, risk_auditor.md, executor.md; tools/run_cycle.py; handoff/reports/006-tool-policy.json. Historical saved policies do not prove current effective Session behavior.
