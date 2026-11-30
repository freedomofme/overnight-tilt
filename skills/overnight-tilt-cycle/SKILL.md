---
name: overnight-tilt-cycle
description: Review and safely operate the Overnight Tilt desktop paper-trading orchestrator. Use for run_cycle no-execute checks, corrected cycle and ledger review, manual-pause planning, human-authorized YAML rule changes, or fresh-account Forward deployment planning; preserve existing role permissions and never treat this checklist as trading authority.
---

# Overnight Tilt cycle operations

## Establish scope first

- Treat this Skill as a checklist, not authority to trade, widen tool access, change risk limits, grant OAuth scopes, reset funds or launch a schedule.
- Resolve the actual project root. Read its AGENTS.md, STRATEGY.md §3b, risk_limits.yaml, current tools/run_cycle.py, tools/build_dashboard.py, tools/qca.py parser and relevant role prompts. Treat docs/RUNBOOK.md's Coordinator examples as historical.
- Separate offline review from authorized remote reads, local writes and execution. For documentation-only work, perform no cloud/account/order/launchd commands.
- Keep the architecture: desktop orchestrator → three standalone Forward Sessions. Use Researcher for market signals, auditor for fresh paper-account facts and approval, Executor only for approved orders. Skip Researcher on risk/report runs; never execute daily_report.
- Keep the cloud Coordinator out of the trading path. Reports 013/015 show repeated model-response failures before audit; report 014's successful read-only runs did not prove reliability fixed. Do not infer deletion/archival of the historical resource.

## Select the reference for the task

- Read [permissions and rule boundaries](references/permissions.md) before any deployment, parameter or tool-policy discussion.
- Read [operations and corrected-cycle review](references/operations.md) for no-execute checks, ledger interpretation, retry/timeout handling and documentation-only pause commands.
- Read [deployment and rule changes](references/deployment.md) for fresh-owner mapping, human secret handling, CLI gaps, locally verified Forward create/update shapes and safe redeployment order.

## Review or run a no-execute check

1. Verify separate authorization for remote market/account reads and local persistence. Do not confuse this with an offline request preview.
2. Inspect YAML version, both competition account ID/name, pinned trend validity, configured session calendar, current ET time, actual Identity/template mapping and active/uncertain cycles.
3. Prefer an ordinary current trading session and the normal run window. Do not use --ignore-clock as the default: it still refuses weekends, configured holidays, post-final dates and final-session evening builds, and cannot establish permission.
4. If authorized, retain --no-execute on the selected run_cycle command. Explain that it still calls remote data/account tools and writes cycle/ledger/state/dashboard files. qca --dry-run instead performs no HTTP/file writes and is not a runtime validation.
5. Read the resulting detail and every attempt. Check research date/closes/gain/exposure, independent audit account/equity/targets and code comparisons. Confirm no Executor was called; preserve DRY_RUN/HOLD/NO_TRADE honestly.
6. Escalate an Executor timeout or unknown submission outcome for separate remote cancellation/state/order reconciliation. Never equate local NO_TRADE, stopping an observer or pausing triggers with cloud termination or zero orders.

## Read results correctly

- Follow detail_file from each ledger summary; multiple attempts can share cycle_id.
- Apply CORRECTION by corrects_detail_file while preserving original history. The 11:40:13 ET November 20 detail was falsely summarized EXECUTED; corrected detail says EXECUTOR_DECLINED and the ledger correction says NO_TRADE. Count zero fills for that attempt.
- Distinguish the later 62-share QQQ and 727-share TQQQ fill reports from that declined attempt and from historical mechanics tests.
- Require observed order IDs, filled quantities/status and readback facts; do not certify execution from an outcome label alone.
- Inspect the dashboard's actual correction handling and equity basis before trusting aggregates; raw ledger totals can overcount. Distinguish auditor equity from post-fill equity and final-session settlement.
- Label November 20 observations preliminary. Reconcile end-November-27 13:00 ET results after that session; do not present absent future/final data as measured performance.

## Change a rule or deploy for a new owner

1. Obtain explicit human authorization and mapping; never reuse the original owner's Identity/templates/account/Vault/schedules on a fresh account.
2. Have the owner edit YAML, bump its version and record the reason. Do not change protected source prompts/scripts or qca mappings without separate authorization.
3. Generate deployed prompts with build_prompts only when authorized; run local deterministic tests. Do not infer approval from offline target arithmetic.
4. Perform only explicitly authorized minimal system updates of the three active templates and full saved readback/hash/policy comparison. qca has no template-create/system-update CLI; inspect the Forward reference rather than inventing syntax. Explicitly select the three remapped templates for Vault attachment; its current default includes four.
5. Conduct an authorized normal-session no-execute cycle with fresh account facts and review all evidence. A later human authorization must approve execution or schedule resumption separately.
6. Keep secrets human-managed in .env/environment and OAuth Vault. Never expose PAT/token bytes in prompts, arguments, logs, package or submissions. Treat metadata status unknown and saved configs as limited evidence, not credential/runtime proof.

## Package and compatibility boundary

Use this package as a local desktop-orchestrator operations reference. Its SKILL.md YAML frontmatter and references layout are structurally Cloud Agents-compatible, but upload, binding, installation and runtime behavior have not been tested. It includes no executable trading scripts. Cloud roles keep Bash denied and cannot run the desktop orchestrator through this Skill. Preserve their explicit allowlists and deny defaults; never switch to direct HTTP or another connector to bypass them.
