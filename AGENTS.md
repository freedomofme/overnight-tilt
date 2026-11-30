# Paper-trading agent contract — desktop orchestration

## Authority and current architecture

Read `STRATEGY.md` (especially §3b), `risk_limits.yaml`, the relevant `agents/*.md`, and the actual scripts before operating. YAML is the numeric source of truth; its current version is 6. Cloud systems are generated as role prompt plus the complete YAML appendix by `tools/build_prompts.py`. No mounted strategy or persistent cloud risk file is required.

The trading path is **macOS desktop `tools/run_cycle.py` → three standalone Forward Sessions**, in sequence: Researcher → Risk auditor → Executor. Each specialist is a separate Session, not a child of a cloud Coordinator in the active trading path. The desktop calls `tools/qca.py session run`, parses plain key/value replies, recomputes exposure and core dollar targets, and records results locally. `risk_check` and `daily_report` skip Researcher; daily reports never call Executor. A normal-equity risk check holds without execution.

The cloud Coordinator was built and tested, then removed **from the trading path**, not proven deleted or archived. Report 013 records morning/evening failures after Researcher replies, 33 retries each and roughly 906 seconds to cancellation/readback. Report 014 records successful read-only runs but three transient retries in the medium evening run; it did not prove the failure cause fixed. Report 015's supervised Coordinator cycle again failed before audit/execution: 21 `Model returned no usable text or tool calls` errors, cancellation after 480.26 seconds, idle after 485.53 seconds, no orders. See `handoff/reports/013.md`, `014.md`, `015.md` and their raw event/reconciliation files. “About half” is the strategy author's summary, not a measured reliability guarantee or a diagnosed provider root cause.

One owner directed Qoder through the handoff file protocol: he wrote every brief and reviewed every report. Qoder is the builder and operator. For the hand-off script, Qoder wrote its tests, exposed its failing cases, documented its contract and hardened it in TASK019. Reports 001/004/006/008/009/016/019 trace scaffold, signals/client, competition mechanics, template/Identity/Vault deployment, generators, Skill and tests. Four templates were deployed; three specialist roles are active. Two watches are repository-recorded, not verified as Qoder-created or currently running. The report's Qoder section preserves source-line citations and build-time test counts.

TASK020 authorizes the deck redesign, cited contribution/neutral-attribution text in the report, this contract, submission index and Skill Markdown, local Keynote rendering, offline tests and a scoped commit. It does not authorize orders, cloud calls, launchd actions, installs, uploads, trading code/limits/strategy/agent edits, or modification of logs, historical evidence, NEXT or PROTOCOL. Instructions below describe future owner-authorized operations, not permission to perform them now.

Only Executor may receive the three order tools in `account.allowed_order_tools`. Every batch requires fresh same-cycle auditor approval or a valid FLATTEN verdict, the competition account matching **both ID and name**, and unchanged limits. Historical mechanics tests, saved configurations, Skill instructions and available tools are not reusable execution authority. No practice, other paper, live or crypto account is a fallback. Never reset virtual funds.

## Actual resource references, not portable configuration

These are local-source references, not fresh cloud readbacks:

| Role/resource | Actual ID | Local evidence |
|---|---|---|
| Researcher | `tmpl_8f7fcb9f8a5dcb66f5ed39f4` | `tools/run_cycle.py:TEMPLATES` |
| Risk auditor | `tmpl_2926c2a70e0c237f830318f2` | `tools/run_cycle.py:TEMPLATES` |
| Executor | `tmpl_e2a6d7cd572743c35a9df9d3` | `tools/run_cycle.py:TEMPLATES` |
| Business Identity | `idn_967d26fac17269791757a810` | `tools/run_cycle.py:IDENTITY`; report 009 |
| Historical Coordinator, unused by run_cycle | `tmpl_2fa348ebeaf9167fd2e125c4` | `tools/qca.py:COORDINATOR`; reports 013–015 |
| Historical Environment | `env_00vzie5x85jwh479vzqw` | `tools/qca.py:ENVIRONMENT`; report 006 |
| Read-only cloud risk watch | `sched_297303dd8bf66fd820fdda6e` | `README.md`: weekdays 10:30–15:30 ET, hourly |
| Read-only cloud daily report | `sched_d25f507e33213f90356db6fb` | `README.md`: weekdays 16:20 ET |

The two cloud schedules use the Risk auditor, which has no order tools; they are observation paths, not backup trading orchestration. Their present status was not queried in TASK016/TASK017. Desktop scheduling is recorded as launchd job `com.moomooqoder.cycle`; README describes 09:35 ET morning reduction, hourly session checks, 15:40 ET evening build, and 16:15 ET desktop report. `auto_run_type()` selects retry slots; exact installed plist/load state is not verified here. If the desktop is unavailable, scheduled trading does not occur and holdings remain exposed.

A new owner must human-remap Identity, three templates, Environment, Vault bindings, account ID/name and calendar. `tools/qca.py` also hardcodes CHILDREN/COORDINATOR/ENVIRONMENT and restricts Vault attachment to known templates. Do not reuse these foreign resource IDs in a fresh account deployment.

## Preserved role permissions — explicit allowlists

Names omit `mcp__moomoo__`. A prefix is not a permission wildcard. Narrow current prompt workflows do not expand or silently change saved tool policies.

### Market-data read set (14)

- `quote_stock_quote`
- `quote_market_snapshot`
- `quote_stock_basicinfo`
- `quote_cur_kline`
- `quote_history_kline`
- `quote_trading_days`
- `quote_market_state`
- `quote_stock_screen`
- `quote_plate_list`
- `quote_plate_stock`
- `quote_valuation_index_component_stock_list`
- `quote_financials_earnings_price_history`
- `quote_corporate_actions_rehab`
- `quote_order_book`

### Paper-account read set (5)

- `sim_trade_account_list`
- `sim_trade_cash_info`
- `sim_trade_position_list`
- `sim_trade_history_order_list`
- `sim_trade_max_buy_sell`

### Executor-only order set (3)

- `sim_trade_input_order`
- `sim_trade_modify_order`
- `sim_trade_cancel_order`

| Role | Moomoo allowlist | Current responsibility |
|---|---|---|
| Researcher | Market-data read set only (14) | Fetch QQQ quote and four forward-adjusted daily bars; discard unfinished session; report prior gain and exposure using YAML's pinned trend. No account facts, dollar sizing, ledger or orders. |
| Risk auditor | Market-data + paper-account read sets (19) | Independently read quote, market state, account identity, equity/cash and positions; check research and targets; return APPROVE, APPROVE_REDUCED, REJECT or FLATTEN. No orders, no Advisor role. |
| Executor | `quote_stock_quote`, `quote_order_book`, `quote_market_state` + paper-account read set + order set (11) | Revalidate account, fresh quote, cash, current holdings and same-cycle approval; execute only approved differences and report observed fills/readbacks. |
| Historical Coordinator | No moomoo tools; no active trading role; a historical Vault binding is recorded in reports 010/014 | Archived design/reference only; no claim the cloud resource itself is archived. |

For every role, deny every live `account_*`, `trading_order_*`, `crypto_account_*`, `quote_modify_user_security` and all unlisted tools. Researcher explicitly denies account and order tools; auditor explicitly denies all three simulated-order tools. Preserve disabled/always-deny defaults and named denials from `handoff/reports/006-tool-policy.json`; allowed names use enabled/always_allow. Do not enable unrelated quote/news/watchlist/options tools.

Cloud built-ins allow only `Read`, `Glob`, `Grep`; deny Bash, Write, Edit, artifact execution, network/web, browser, image, custom execution and schedule management. Keep managed tool capabilities empty. **The desktop script cannot run inside these cloud agents: Bash is denied.** The local Skill is an orchestrator operations reference, not a way around that denial. No connector, direct HTTP, delegation or shell may bypass role policy.

Discovery may reveal other accounts but permits no reads of their funds/positions. Use configured competition ID `5829859` and verified request `market: 100` explicitly; returned order `market: 2` is not a request argument. Quantity-zero rows are closed. Tool policies alone do not enforce account IDs, arguments, dollar limits or approval provenance.

## Current risk contract and implementation limits

Fresh paper-account observations, never desktop state, establish equity, cash and positions on every auditor run. “Live account” in older prose means fresh paper-account facts, not live-securities permission.

- Follow YAML precedence: manual pause, then kill, then derisk. Equity ≤ US$92,000: flatten held positions, no buys. Equity ≤ US$95,000: multiply ordinary targets from current equity by 0.5 once, never repeatedly halve holdings. Above derisk, normal sizing resumes without a persistent flag.
- Core exposure is 1.30x overnight and 0.40x intraday, using pinned trend and the >1.5% prior-session-gain skip rule. Morning is QQQ-only with accepted capped shortfall. QQQ buy cap is US$39,000; TQQQ counts at 3x. Reversal is disabled, not an active stock basket.
- Use cash `balance`, not margin-inclusive `max_power_long`. No margin, shorting, options or Reset Card. Count every submitted order/replacement against 20 daily submissions and respect 8 positions; these remain contract obligations, not verified platform argument guards.
- YAML approval lifetime is 10 minutes; bind to the cycle and fresh observations. Sells precede buys. Whole shares, current regular-session state (MORNING/AFTERNOON), today's quote date, quote immediately before each order, fees and rebalance tolerance apply. v5 removed the old 120-second quote-age test; do not describe it as active.
- After 60 seconds unfilled: cancel, confirm, reconcile partial fills/current holdings, then replace only the remainder once. Two consecutive rejections stop that batch, not a persistent HALT. Never resubmit an unknown-outcome order without reconciliation.

`run_cycle.py` is a partial deterministic check, not a complete independent broker risk engine. Its normal morning/evening path checks research date, gain within 0.0005, exposure within 1e-6 and auditor QQQ/TQQQ targets within US$100. It uses pinned trend rather than independently recomputing SMA daily. It reconstructs normalized approval lines; the label “copied unchanged” does not mean a byte-identical full auditor reply.

Current risk-only checks gate every path on an approving auditor verdict, including kill and flat-account paths. Derisk selects the overnight baseline only when TQQQ is held, otherwise intraday; before dispatch it compares the computed core maximums with auditor targets and caps handoff targets at current holdings so the check remains sell-only. Kill `risk_check` includes every symbol parsed from the auditor's holdings.

TASK019 now independently checks approval age, pinned-trend expiry and previous-session dates, includes zero targets for other parsed holdings, requires exact auditor FLATTEN for kill, and asks a separate auditor to verify every dispatched execution outcome. Timeout/error means EXECUTION_UNKNOWN, never an automatic same-run resend. Verification compares dollar holdings with $1,500 plus 1% price-drift tolerance for nonzero targets; zero targets require zero holdings. QQQM fallback, effective remote policy, daily limits and partial-fill cancellation remain incompletely verified. The desktop lock protects this machine, not another host or a still-active remote Executor; a later retry after unknown execution needs separately authorized reconciliation.

TASK016's isolated tests originally recorded 18 expected failures covering non-finite comparisons, bold colon-inclusive keys, verdict gating, derisk baseline/target consistency and sell-only behavior, the lower competition-date guard, and dashboard escaping/JSON/equity consistency. Qoder's regression tests found those 18 failing cases after the first day's trades. They were fixed in commit `75a9b7a` during the weekend before the next scheduled session; expectedFailure markers were removed. TASK019 subsequently recorded 280 passing tests. The live discovered count is embedded in report/data.json when rebuilt; the current task report records the executed suite count. This is regression-test evidence, not comprehensive runtime verification or evidence that a defect caused a real order. Historical TASK016 reports and the Skill validation snapshot remain unchanged.

Clock behavior: `--ignore-clock` bypasses time windows only, not weekend, configured holiday, pre-competition (`first_possible_session`), post-final-session or final-session evening-build guards. Morning/risk windows respect the configured early close. `auto` quietly skips guarded dates and completed morning/evening/report cycles; risk checks repeat. The script still does not validate a complete exchange calendar. Prefer an ordinary current session, never treat bypassing the clock as permission to trade.

## Logs, corrections and evidence hierarchy

| Artifact | Actual source/meaning |
|---|---|
| `logs/cycles/*.json` | Desktop detail: role messages/attempts, Session IDs/errors, parsed research/audit, executor text, order lines, timing and result. |
| `logs/decision_log.jsonl` | Append-only desktop summaries plus historical mechanics records and explicit corrections; `detail_file` links each run. |
| `logs/state.json` | Local review checkpoint updated from reported equity/equity_after, not cloud risk state or fresh authorization. Preserve legacy observations. |
| `logs/launchd.out.log`, `logs/launchd.err.log` | Local scheduler output, including quiet skip results that may have no cycle detail. |
| `dashboard/index.html` | Derived display from local files, not an account feed or order approval. |
| Forward Session/events and `handoff/reports/*` | Remote/history evidence, especially for uncertain execution; reports are not reusable approvals. |

The 11:40:13 ET morning detail `logs/cycles/20261120_114013_morning_reduce.json` is corrected to EXECUTOR_DECLINED, with `outcome_as_first_logged: EXECUTED`. The following ledger CORRECTION refers to it via `corrects_detail_file` and records NO_TRADE. Count neither as a filled trade. The later 11:41:17 detail reports the actual 62-share QQQ fill; the 15:40:05 detail reports the 727-share TQQQ fill. Preserve all attempts and the original mistaken summary; apply corrections by detail-file identity, not cycle_id alone, since multiple attempts share it.

Inspect `tools/build_dashboard.py` before trusting aggregates: it reads cycle JSONs (despite its docstring also naming the ledger), uses each detail's outcome, and does not apply ledger CORRECTION rows. The manually corrected detail avoids this specific false execution; raw ledger totals still overcount without correction handling. It silently skips malformed/non-object cycle JSON and now escapes target keys. Rows, curve and latest KPI consistently use `cycle_equity()`: independent verification equity when available, then reported execution equity_after, then audit equity. This consistency is not independent account verification. Use raw evidence and qualified timestamps, not dashboard counts alone.

Desktop outcomes include EXECUTED, HOLD, REPORTED, DRY_RUN, NO_TRADE, EXECUTOR_DECLINED, EXECUTION_INCOMPLETE, EXECUTION_UNKNOWN and EXECUTION_MISMATCH. An EXECUTED label without order/fill evidence and independent verification is insufficient. TASK019 labels local executor timeout/error EXECUTION_UNKNOWN; that does **not** prove the remote Executor stopped or submitted nothing. Read-only Researcher/auditor may get one fresh-session retry; Executor is not automatically retried by `ask()`. Reconcile remote state before any later manual or scheduler retry after uncertain execution.

Historical Coordinator `DECISIONS_JSONL_BEGIN/END` blocks and qca ledger import are a separate legacy path. Missing/malformed blocks must be reported, never invented. They are not prerequisites for current desktop cycle persistence. No runtime cloud agent reads/writes the local ledger, state or HALT file.

## Manual pause — DOCUMENTATION ONLY

Only a separately authorized human operation may execute these commands. They were not run in TASK016/TASK017:

```sh
launchctl bootout gui/$(id -u)/com.moomooqoder.cycle
python3 /Users/huang/AI_project/moomoo-qoder-challenge/tools/qca.py schedule pause sched_297303dd8bf66fd820fdda6e
python3 /Users/huang/AI_project/moomoo-qoder-challenge/tools/qca.py schedule pause sched_d25f507e33213f90356db6fb
```

Pause prevents future triggers; it is not liquidation, remote cancellation or evidence that an active batch stopped. An already-dispatched cloud Executor may remain active after desktop unload/timeout. Its cancellation requires a separate authorized Forward cancellation, subsequent Session/turn readback, and account/order/partial-fill reconciliation. qca's CLI has no session-cancel subcommand; do not invent one. Do not unpause, resubmit or assume holdings are flat from a pause response.

## Safe maintenance and reuse

The reusable checklist is `skills/overnight-tilt-cycle/SKILL.md`. Its archive has exactly one top folder and is structurally Cloud Agents-compatible; no upload, binding, installation or cloud runtime test is claimed. It contains operations references, not executable trading scripts or credentials.

A rule change needs a new human authorization and YAML version/reason first, then `build_prompts.py`, local tests, explicitly scoped minimal updates of the three active Template systems, byte/hash readback plus unchanged permissions/bindings, then an authorized **no-execute** cycle in a normal session. Do not activate the historical Coordinator or widen permissions. `run_cycle.py --no-execute` still performs remote market/account reads and writes local cycle/ledger/state/dashboard files; it is not an offline test. In contrast qca `--dry-run` is a request preview with no HTTP/file writes and cannot prove runtime behavior.

Inspect qca's parser: deployment helpers include `identity ensure`, `vault list`, `template attach-vault` and `session run`; it also has schedule/runs/legacy-ledger operations. It has **no Template create or system-update CLI command**. Creation/update shapes are documented in the locally installed Cloud Agents Forward catalog/workflows, and system-only updates have historical readback evidence in `007-templates.json` and `014-templates.json`. Fresh deployment must use a separately authorized available Forward API/tool, not fabricated qca syntax. Default Vault attachment currently includes all four hardcoded templates; explicitly select only the three active ones after authorized remapping.

Humans manage `.env`/environment `QODER_PAT` and OAuth Vault secrets. An authorized client may load its PAT privately; do not expose, echo, package, log, upload or commit token bytes, or put credentials in command arguments or prompts. `trade:write` is not verified as paper-only; OAuth scope choices remain the owner's responsibility. Saved Vault metadata `status: unknown` is not authentication proof.

## Historical saved-config caveat

Reports 006/007 capture initial v3 systems, original models, empty Vaults and saved network defaults; they are historical, not current deployments. Report 009 records the real Identity and child Vault attachments; reports 013/014 record later v6/plain-text systems and saved model updates. Metadata/descriptions can still mention v3, pending files/Vaults or old source hashes. Source Executor still refers to “Coordinator” as sender: in the active path the desktop supplies its approval lines. Do not silently edit protected prompts to resolve that vocabulary.

No fresh cloud configuration was read in this documentation task. Current local prompts/scripts, saved-template snapshots, and effective Session policy are distinct evidence. Readback proves saved fields at that time, not future Identity overrides, allowed-tool denial behavior, concurrency safety or reliable cancellation. Initial network `allow_mcp_servers: false` did not by itself diagnose a platform block; subsequent standalone read successes are narrower evidence. Do not widen networking to resolve an inferred problem.

Ownership: strategy/YAML/source prompts remain owner-maintained and runtime read-only; generated prompts change only through an authorized build; qca/runtime/tests require separately authorized development; logs preserve observations and corrections. Historical test counts, backtests and two reported fills do not certify the full system or its final competition result.
