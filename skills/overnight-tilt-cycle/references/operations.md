# Desktop operations and corrected-cycle review

All commands in this reference are DOCUMENTATION ONLY. Run them only in a separate task with explicit authorization for their remote/local effects. They were not run to create this package. Set PROJECT_ROOT to the actual human-confirmed project directory; do not assume an extracted Skill includes the project scripts.

## Select the path

Use macOS desktop tools/run_cycle.py to sequence three standalone Forward Sessions. Morning/evening use Researcher, auditor and (unless no-execute) Executor. risk_check/daily_report skip Researcher; daily_report never executes. The two cloud auditor schedules only observe and do not trade. Do not reinstate the cloud Coordinator as an untested shortcut.

Inspect YAML version/account/calendar, pinned trend validity, actual script mappings and scheduler status before an authorized cycle. Confirm clock in America/New_York. Prefer the ordinary session windows: morning_reduce 09:31–15:25, evening_build 15:30–15:57, risk_check 09:31–15:59, daily_report 16:00–23:59, with early-close adjustment for morning/risk. The intended trading slots are 09:35/15:40 ET. Installed launchd timing is not verified by this package.

## Separate offline preview from remote no-order cycle

A future authorized normal-session no-execute cycle is:

```sh
python3 "$PROJECT_ROOT/tools/run_cycle.py" evening_build --no-execute
```

This DOES call remote market/account tools via Researcher/auditor and DOES write logs/cycles, decision_log.jsonl, possibly state.json and the dashboard. It never calls Executor. It can finish HOLD/NO_TRADE before the DRY_RUN branch; check actual detail, not only command wording. It is not offline and not permission to access an account.

qca --dry-run instead previews requests without HTTP/file writes and cannot verify authorization, data or runtime policy. The two flags are not interchangeable. Do not remove --no-execute for a “test.”

--ignore-clock bypasses only the time window: weekend, configured holiday, post-final-session and final-session evening-build guards still apply. Prefer a normal session and do not recommend it as a general workaround. The script checks the lower start-date bound and pinned expiry, but its configured calendar is not a complete exchange calendar.

Auto runs can quietly print SKIPPED without creating cycle detail on guarded dates or completed morning/evening/report retries. Hourly risk_check repeats. A local flock prevents overlapping desktop processes, not remote execution on another host or an Executor surviving timeout. Before replaying any uncertain cycle, reconcile cloud Session status and real orders under a separate authorization.

## Read corrected cycles without inventing trades

1. Read the complete ledger and matching detail JSON; retain every attempt, including no-order and failed ones.
2. Use detail_file as attempt identity. Multiple attempts share cycle_id, so cycle_id alone is not a deduplication key.
3. Apply a CORRECTION using corrects_detail_file to supersede that summary's classification, not append a second trade. Preserve the original row and correction provenance.
4. Inspect outcome_as_first_logged, corrected detail outcome/reason, execution_text, executor attempts, orders and batch_status together. Require order ID, actual filled quantity/status and account readback to substantiate fills. EXECUTED without evidence is not proof.
5. Keep pre-execution auditor equity separate from execution.equity_after; use the observation timestamp and basis for each result. State/dashboard are derived local observations, not a fresh account feed.
6. Preserve malformed/missing data as a review gap, never synthesize a reply, quote, fee or decision block.

Specific project correction: logs/cycles/20261120_114013_morning_reduce.json originally said EXECUTED but Executor declined because approval was missing. The corrected detail says EXECUTOR_DECLINED with outcome_as_first_logged=EXECUTED; the ledger CORRECTION says NO_TRADE and names that file. Count zero orders. The later 20261120_114117_morning_reduce.json reports the 62-share QQQ fill, and 20261120_154005_evening_build.json reports the 727-share TQQQ fill. Historical MECHANICS_TEST rows are separately authorized tests, not ordinary strategy trades.

Inspect tools/build_dashboard.py's actual aggregation before trusting totals. At package-authoring inspection it loads cycle JSONs rather than applying ledger correction rows; the corrected detail prevents this specific false fill in the displayed count, while a raw ledger EXECUTED count would overcount. After TASK019, its rows, curve and latest KPI prefer independent verification equity, then equity_after, then audit equity. It silently skips malformed JSON. Do not equate a green tag with verified order reconciliation or final performance.

Current desktop persistence does not require a cloud Coordinator DECISIONS_JSONL block. qca's legacy ledger pull parses such blocks and imposes Coordinator/scope checks; it is not an importer for the auditor watch or current desktop cycle files. Missing historical blocks remain incomplete records.

## Pause future triggers — DOCUMENTATION ONLY

These identifiers belong to the original project. For another owner, replace them only after human mapping and ownership verification.

```sh
launchctl bootout gui/$(id -u)/com.moomooqoder.cycle
python3 "$PROJECT_ROOT/tools/qca.py" schedule pause sched_297303dd8bf66fd820fdda6e
python3 "$PROJECT_ROOT/tools/qca.py" schedule pause sched_d25f507e33213f90356db6fb
```

The first unloads desktop scheduling; the others pause the read-only cloud risk watch/daily report documented in README. Pausing is not selling holdings, cancelling orders, revoking approvals or stopping an active cloud turn. Local NO_TRADE/timeout is not proof that a dispatched Executor placed nothing. Escalate active/unknown Executor state for separately authorized Forward cancel, poll/readback of idle/termination, and account/order/partial-fill reconciliation. qca has no session-cancel CLI; do not invent one. Do not retry an unknown submission or unpause until reviewed.

Sources to read in the project: AGENTS.md; STRATEGY.md §3b; README.md current-operation section; tools/run_cycle.py and build_dashboard.py; logs/cycles and decision_log.jsonl; reports 013, 014, 015 and their event/reconciliation evidence. Treat docs/RUNBOOK.md's Coordinator roster/schedule examples as historical, not today's trading architecture.
