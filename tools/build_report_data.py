#!/usr/bin/env python3
"""Build local evidence data and HTML without runtime or network operations."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import datetime as dt
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import statistics
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")
PRODUCTION_TYPES = {"morning_reduce", "evening_build", "risk_check", "daily_report"}


def metric(value=None, basis="unavailable", reason=None):
    if isinstance(value, Decimal):
        value = float(value)
    return {"value": value, "basis": basis,
            "reason": reason if value is not None else (reason or "Not present in the local evidence.")}


def number(value):
    try:
        result = Decimal(str(value).replace(",", "").replace("$", ""))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def iso_time(value):
    try:
        stamp = dt.datetime.fromisoformat(str(value))
        return stamp.astimezone(ET).isoformat() if stamp.tzinfo else None
    except ValueError:
        return None


def quote_time(value):
    raw = number(value)
    try:
        if raw is not None and raw > 0 and raw == raw.to_integral_value():
            return dt.datetime.fromtimestamp(int(raw) / 1000, ET).isoformat(timespec="milliseconds")
    except (ValueError, OverflowError, OSError):
        pass
    return None


def path_identity(root, value):
    """Normalize ledger references to a root-relative file identity, never to cycle_id."""
    if not value:
        return None
    path = Path(value)
    path = path if path.is_absolute() else root / path
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def is_production(cycle, limits):
    account = str(cycle.get("account_id", limits["account"]["competition_account_id"]))
    return (cycle.get("run_type") in PRODUCTION_TYPES
            and cycle.get("rule_id") != "MECHANICS_TEST"
            and not cycle.get("practice") and not cycle.get("test")
            and account == str(limits["account"]["competition_account_id"]))


def parse_order(raw, source_path):
    """Parse cumulative actual fills; never infer filled_qty from requested qty/status."""
    match = re.match(r"^\s*(?:[-*`]\s*)?order:\s*(?:US\.)?([A-Za-z0-9.]+)\s+(BUY|SELL)\s+(.*)$", raw, re.I)
    if not match:
        return None
    symbol, side, rest = match.groups()
    fields = dict(re.findall(r"([a-z_]+)=([^\s]+)", rest, re.I))
    fields = {k.lower(): v.strip("`") for k, v in fields.items()}
    qty, filled, price = (number(fields.get(k)) for k in ("qty", "filled_qty", "fill_price"))
    valid = (filled is not None and filled >= 0 and qty is not None and qty >= filled
             and (filled == 0 or (price is not None and price > 0)))
    qty_reason = None if valid else "Missing or inconsistent cumulative filled_qty/qty/fill_price; status alone is not fill evidence."
    notional = filled * price if valid and filled > 0 else (Decimal(0) if valid else None)
    ref_key = "ask" if side.upper() == "BUY" else "bid"
    reference = number(fields.get(ref_key))
    shortfall = None
    if valid and filled > 0 and reference is not None and reference > 0:
        shortfall = (price / reference - 1) * 10000 * (1 if side.upper() == "BUY" else -1)
    return {"order_id": fields.get("order_id"), "symbol": symbol.upper(), "side": side.upper(),
            "status": fields.get("status", "UNKNOWN").upper(), "raw_line": raw,
            "source_paths": [source_path], "fill_valid": valid,
            "requested_qty": metric(qty, "order line requested qty"),
            "filled_qty": metric(filled if valid else None, "order line cumulative filled_qty", qty_reason),
            "fill_price": metric(price if valid and filled > 0 else None, "reported actual average fill",
                                 "No actual fill price available." if not valid or filled == 0 else None),
            "filled_notional_usd": metric(notional, "actual filled_qty × actual fill_price", qty_reason),
            "limit_price": metric(number(fields.get("limit")), "submitted limit, not a fill reference"),
            "bid": metric(number(fields.get("bid")), "reported pre-order bid"),
            "ask": metric(number(fields.get("ask")), "reported pre-order ask"),
            "quote_ts_ms": metric(number(fields.get("quote_ts_ms")), "reported quote epoch milliseconds"),
            "quote_time_et": quote_time(fields.get("quote_ts_ms")),
            "reference_price": metric(reference if reference is not None and reference > 0 else None,
                                      f"reported pre-order {ref_key}; not official open/close"),
            "quote_shortfall_bp": metric(shortfall, "side-adjusted actual fill versus reported ask (buy) / bid (sell); negative = improvement",
                                         "Requires a positive actual fill and same-order bid/ask reference." if shortfall is None else None),
            "official_open_shortfall_bp": metric(basis="official-open execution benchmark", reason="No matched official-open benchmark in the order evidence."),
            "official_close_shortfall_bp": metric(basis="official-close execution benchmark", reason="No matched official-close benchmark in the order evidence.")}


def dedupe_orders(orders, warnings):
    """Order IDs, not cycles, identify submissions. Retain the greatest cumulative fill."""
    unique = {}
    for index, order in enumerate(orders):
        key = order["order_id"] or f"missing-id:{index}"
        if not order["order_id"]:
            warnings.append("An order line has no order ID; it cannot be safely deduplicated.")
        if key not in unique:
            unique[key] = order
            continue
        old = unique[key]
        old_fill, new_fill = old["filled_qty"]["value"], order["filled_qty"]["value"]
        conflict = (old["symbol"] != order["symbol"] or old["side"] != order["side"]
                    or (old_fill == new_fill and old_fill and old["fill_price"] != order["fill_price"]))
        paths = sorted(set(old["source_paths"] + order["source_paths"]))
        chosen = order if new_fill is not None and (old_fill is None or new_fill > old_fill) else old
        chosen["source_paths"] = paths
        if conflict:
            chosen["fill_valid"] = False
            for field in ("filled_qty", "filled_notional_usd", "quote_shortfall_bp"):
                chosen[field] = metric(basis="conflicting duplicate order ID", reason="Order observations disagree; reconciliation required.")
            warnings.append(f"Conflicting observations for order {key}.")
        unique[key] = chosen
    return list(unique.values())


def batch_fee(cycle, parsed, raw_count, repeated_ids):
    before = number(cycle.get("audit", {}).get("cash"))
    after = number(cycle.get("execution", {}).get("cash_after"))
    basis = "cash_before − cash_after − buys + sells, using full batch actual fills; estimate, not fee API"
    reason = None
    if before is None or after is None:
        reason = "Known cash before and after are required."
    elif cycle.get("execution", {}).get("batch_status") != "COMPLETE":
        reason = "Batch is not COMPLETE; reservations/remaining cash flows are unknown."
    elif not parsed or raw_count != len(parsed):
        reason = "Full batch order lines are absent, unparseable or duplicated."
    elif any(not o["order_id"] or o["order_id"] in repeated_ids or not o["fill_valid"]
             or not ((o["status"] == "FILLED" and o["filled_qty"]["value"] == o["requested_qty"]["value"])
                     or (o["status"] in {"CANCELED", "CANCELLED"} and o["filled_qty"]["value"] == 0)) for o in parsed):
        reason = "Full batch fills are ambiguous, partial, nonterminal or reuse an order ID across batches."
    if reason:
        return metric(basis=basis, reason=reason)
    flow = sum((number(o["filled_notional_usd"]["value"]) * (1 if o["side"] == "BUY" else -1)
                for o in parsed), Decimal(0))
    fee = before - after - flow
    if fee < 0:
        return metric(basis=basis, reason="Negative inferred fee indicates unexplained cash flows.")
    return metric(fee, basis, "Assumes reported COMPLETE batch lists all cash flows and no residual reservations or other cash movements.")


def parse_positions(text):
    if text is None or not str(text).strip():
        return None
    if str(text).strip().lower() == "none":
        return []
    result = []
    for item in text.split(";"):
        match = re.fullmatch(r"\s*(?:US\.)?([A-Za-z0-9.]+)\s+([\d.,]+)\s+sh\s+([\d.,]+)\s+usd\s*", item, re.I)
        if not match:
            return None
        symbol, qty, value = match.groups()
        if number(qty) is None or number(value) is None:
            return None
        result.append({"symbol": symbol.upper(), "qty": metric(number(qty), "auditor position summary"),
                       "valuation_usd": metric(number(value), "auditor-reported position valuation estimate; not synchronized exact attribution")})
    return result


def observations(cycles):
    result = []
    for c in cycles:
        if not c["competition_scope"]:
            continue
        audit, execution = c.get("audit", {}), c.get("execution", {})
        eq = number(audit.get("equity", c.get("equity")))
        stamp = quote_time(audit.get("quote_ts_ms"))
        if eq is not None:
            proxy = stamp is None or stamp[:10] != str(c.get("started_et", ""))[:10]
            stamp = iso_time(c.get("finished_et")) if proxy else stamp
            result.append({"timestamp_et": stamp, "timestamp_is_proxy": proxy,
                           "kind": "audit", "source_path": c["source_path"],
                           "timestamp_basis": "finished_et proxy; actual measurement timestamp unknown" if proxy else
                           "actual audit quote_ts_ms association; account measurement clock is not independently exposed",
                           "equity_usd": metric(eq, "auditor paper-account equity observation"),
                           "quote_ts_ms": metric(number(audit.get("quote_ts_ms")), "raw audit quote timestamp")})
        eq = number(execution.get("equity_after"))
        if eq is not None:
            result.append({"timestamp_et": iso_time(c.get("finished_et")), "timestamp_is_proxy": True,
                           "kind": "execution_after", "source_path": c["source_path"],
                           "timestamp_basis": "finished_et proxy; actual equity_after measurement timestamp unknown",
                           "equity_usd": metric(eq, "executor-reported post-batch account equity"),
                           "quote_ts_ms": metric(basis="equity_after measurement timestamp", reason="Not supplied; order quote time is not a post-fill equity measurement.")})
        verification = c.get("verification") or {}
        eq = number(verification.get("equity"))
        if eq is not None:
            result.append({"timestamp_et": iso_time(c.get("finished_et")), "timestamp_is_proxy": True,
                           "kind": "verification", "source_path": c["source_path"],
                           "timestamp_basis": "independent post-execution auditor equity; finished_et proxy, not a synchronized account clock",
                           "equity_usd": metric(eq, "independent verification auditor equity"),
                           "quote_ts_ms": metric(basis="verification measurement clock", reason="Separate account measurement clock not supplied.")})
    return sorted(result, key=lambda o: (o["timestamp_et"] is None, o["timestamp_et"] or "", o["source_path"], o["kind"]))


def sampled_drawdown(series):
    peak = None
    worst = Decimal(0)
    for o in series:
        if not o["timestamp_et"]:
            continue
        value = number(o["equity_usd"]["value"])
        if value is None or value <= 0:
            continue
        peak = max(peak or value, value)
        worst = min(worst, value / peak - 1)
    return metric(worst * 100 if peak else None, "sampled equity-curve peak-to-trough percentage; observations only, no invented start point",
                  "NOT true intraday maximum drawdown; unobserved extrema and timing proxies may change the result.")


def daily_statistics(cycles, limits):
    closes = {}
    for c in cycles:
        if c["competition_scope"] and c.get("run_type") == "daily_report":
            audit = c.get("audit", {})
            day, equity = audit.get("session_date"), number(audit.get("equity"))
            if day and equity is not None:
                closes[day] = {"date_et": day, "equity_usd": metric(equity, "daily-report equity; close-associated proxy, not exact boundary snapshot"),
                               "source_path": c["source_path"]}
    # Only paired adjacent session-end records form a complete daily return observation.
    pairs = []
    days = sorted(closes)
    holidays = set(limits.get("competition_calendar", {}).get("market_holidays", []))
    for before, after in zip(days, days[1:]):
        expected = dt.date.fromisoformat(before) + dt.timedelta(days=1)
        while expected.weekday() >= 5 or expected.isoformat() in holidays:
            expected += dt.timedelta(days=1)
        start, end = (number(closes[d]["equity_usd"]["value"]) for d in (before, after))
        if expected.isoformat() == after and start > 0:
            pairs.append({"from_date": before, "to_date": after,
                          "return_pct": metric((end / start - 1) * 100, "paired adjacent daily-report equity observations; not intracycle noise")})
    values = [p["return_pct"]["value"] for p in pairs]
    reason = "Fewer than two complete daily-return observations; no annualization of intracycle noise."
    vol = statistics.stdev(values) if len(values) >= 2 else None
    return {"daily_equity": [closes[d] for d in days], "daily_returns": pairs,
            "complete_return_observations": metric(len(pairs), "adjacent paired session-end observations"),
            "daily_volatility_pct": metric(vol, "sample standard deviation of complete daily returns, not annualized", reason if vol is None else None),
            "annualized_volatility_pct": metric(basis="not computed", reason="This short paper sample is not annualized."),
            "sharpe": metric(basis="not computed", reason="Insufficient complete daily returns and no risk-free-rate series.")}


class Archive:
    def __init__(self, root):
        self.root = root
        self.sources = {}
        self.texts = {}

    def read(self, relative, required=True):
        path = self.root / relative
        if not path.is_file():
            if required:
                raise ValueError(f"Missing required source: {path}")
            return None
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        self.texts[relative] = text
        self.sources[relative] = {"path": relative, "absolute_path": str(path.resolve()),
                                  "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                                  "lines": len(text.splitlines())}
        return text

    def citation(self, relative, pattern=None):
        text = self.texts.get(relative)
        if text is None:
            return None
        matches = [(i, line) for i, line in enumerate(text.splitlines(), 1)
                   if pattern and re.search(pattern, line, re.I)]
        return {"source_path": relative, "absolute_path": self.sources[relative]["absolute_path"],
                "lines": [i for i, _ in matches], "excerpts": [line for _, line in matches],
                "sha256": self.sources[relative]["sha256"]}


def parse_backtest(text):
    rows, period = [], None
    pattern = re.compile(r"^(.*?)\s+ann\s+([+-]?[\d.]+)% vol\s+([\d.]+)% sharpe\s+([\d.]+) maxDD\s+([+-]?[\d.]+)%.*?p5\s+([+-]?[\d.]+)% p95\s+([+-]?[\d.]+)%")
    for line_number, line in enumerate(text.splitlines(), 1):
        if line.startswith("== "):
            period = line[3:]
        match = pattern.match(line)
        if match:
            variant, ann, vol, sharpe, dd, p5, p95 = match.groups()
            if variant.strip().startswith("+"):
                variant = "overnight 1.3x / intraday 0.4x " + variant.strip()
            rows.append({"period": period, "variant": variant.strip(), "source_line": line_number,
                         **{k: metric(number(v), "archived ideal-weight QQQ backtest; no live performance")
                            for k, v in zip(("annual_return_pct", "volatility_pct", "sharpe", "max_drawdown_pct", "six_session_p5_pct", "six_session_p95_pct"), (ann, vol, sharpe, dd, p5, p95))}})
    return rows


def narrative(archive):
    failures = [
        ("negative_practice_cash", "Negative practice cash", "Practice buying stopped before any order: margin-inclusive buying power was not usable cash; existing holdings were untouched.", [("handoff/reports/003.md", "-905763|购买力|融资")]),
        ("stateless", "Cloud persistence → stateless risk", "Documentation did not guarantee local files across fresh/reclaimed runs. Fixed equity levels replaced daily/peak persistent flags. No persistence probe was run; this is a documentation conclusion, not an experiment.", [("handoff/reports/005.md", "文档结论|未实测|小型云端测试未执行"), ("handoff/reports/006.md", "无状态|固定阈值")]),
        ("child_credentials", "Child lacked usable credentials", "TASK009 auditor child failed MCP initialization with HTTP 401 while the standalone auditor could read. Effective child Vaults/scopes were not exposed; exact credential root cause is unknown. Later binding was changed under separate authorization.", [("handoff/reports/009.md", "HTTP 401|不能断言"), ("handoff/reports/010.md", "四个模板均绑定")]),
        ("no_clock", "No agent clock / timestamp error", "Agents could not measure quote age in seconds. Session-date/regular-session checks replaced that rule; desktop converts raw epochs. TASK012 had a 24,000-second timestamp conversion error. Quote dates do not independently prove freshness.", [("risk_limits.yaml", "no clock|quote older"), ("handoff/reports/012.md", "24000"), ("handoff/reports/013.md", "原始日期/毫秒")]),
        ("slow_screen", "16.5-minute screen / satellite disabled", "Strategy and YAML record that screening consumed most of a 16.5-minute cloud cycle. Satellite was disabled rather than delaying core execution. Original 011 report is superseded, so duration is a design-record claim, not a newly verified timing measurement.", [("STRATEGY.md", "16.5"), ("risk_limits.yaml", "16.5"), ("handoff/reports/011.md", "SUPERSEDED")]),
        ("sma_error", "SMA computation and truncated data", "Cloud long-bar output was incomplete and SMA50 was miscomputed; pinned desktop trend and four-bar gain checks replaced model arithmetic. The report distinguishes a pinned switch from fresh daily recomputation.", [("handoff/reports/012.md", "SMA50|199条"), ("risk_limits.yaml", "PINNED|mis-computed")]),
        ("coordinator_stalls", "Coordinator stalls — TASK013 / TASK015", "Generic ‘Model returned no usable text or tool calls’ errors prevented second delegation/audit; tasks ended after observation deadlines and confirmed cancellation. Plain-text success in TASK014 did not prove a JSON root cause; TASK015 failed with plain text too. Root cause remains unknown. Desktop now sequences specialists.", [("handoff/reports/013.md", "33次|原因未知"), ("handoff/reports/014.md", "UNDECIDED|unproven"), ("handoff/reports/015.md", "21 `|generic errors|plain handoff")]),
        ("missing_approval", "Executor refused missing same-cycle approval", "The desktop handoff omitted approval. Executor verified identity but placed nothing; refusal was the safe response. The subsequent cycle carried verdict/targets and filled, but does not prove every approval guard.", [("logs/cycles/20261120_114013_morning_reduce.json", "approval.*missing|missing.*approval"), ("logs/cycles/20261120_114117_morning_reduce.json", "Risk auditor approval")]),
        ("mislabel_correction", "EXECUTED mislabel corrected", "Original ledger EXECUTED row, append-only CORRECTION (NO_TRADE), and corrected detail EXECUTOR_DECLINED are preserved. The correction is evidence, not an additional cycle or executed order.", [("logs/cycles/20261120_114013_morning_reduce.json", "outcome|First logged"), ("logs/decision_log.jsonl", "CORRECTION")]),
        ("runtime_permissions", "Saved versus effective permissions", "TASK010 observed injected schedule-management tools despite the saved allowlist. No calls were made. TASK012 denied Write requests; a requested tool is not a successful write. Full effective runtime isolation remains a known verification gap.", [("handoff/reports/010.md", "自动加入|注入"), ("handoff/reports/012.md", "三次.*deny|Write；")]),
    ]
    result = []
    for key, title, detail, refs in failures:
        cites = [c for path, pattern in refs if (c := archive.citation(path, pattern)) and c["lines"]]
        if cites:
            result.append({"id": key, "title": title, "detail": detail, "citations": cites})
    return result


def qoder_usage(archive):
    def references(specs):
        result = []
        for path, selected in specs:
            citation = archive.citation(path)
            if citation is None:
                continue
            lines = archive.texts[path].splitlines()
            if not all(0 < n <= len(lines) for n in selected):
                continue
            citation["lines"] = selected
            citation["excerpts"] = [lines[n - 1] for n in selected]
            result.append(citation)
        return result

    groups = [
        {"heading": "Qoder Desktop — builder and operator",
         "text": "Qoder scaffolded the project, built signals.py and the Forward API client, created the report/deck generators and Skill package, and wrote the regression suite. It verified connection/account discovery and ran the separately authorized competition-account order-mechanics test: six submissions, four fills and two cancellations. These mechanics were not an end-to-end risk-system test. The Skill is an operations reference; cloud installation/runtime compatibility remains untested.",
         "citations": references([("handoff/reports/001.md", [14, 19, 20, 449, 450]), ("handoff/reports/004.md", [4, 5, 6, 7, 31, 55]), ("handoff/reports/008.md", [4, 6, 7, 15, 16]), ("handoff/reports/016.md", [18, 19, 25, 26, 43])])},
        {"heading": "Qoder Cloud Agents — deployment and permissions",
         "text": "Qoder deployed four templates; three specialist roles form the active trading pipeline. Saved Moomoo allowlists contain 14 / 19 / 11 tools for Researcher / Risk auditor / Executor, with live-account, live-order and crypto tools denied. Identity creation and Vault binding are recorded. Normal trading sequences those three roles and now adds post-execution auditor verification; risk/report runs skip Researcher, and reports never execute. The repository records two read-only auditor watches, but their creation by Qoder and current status are not verified. Saved policies are not proof of every effective runtime permission.",
         "citations": references([("handoff/reports/006.md", [12, 13, 14, 24, 25, 26]), ("handoff/reports/009.md", [12, 13, 14, 15, 20, 21, 22]), ("handoff/reports/010.md", [6, 23, 33, 34]), ("handoff/reports/019.md", [4, 5, 6, 7]), ("README.md", [60, 61, 62, 63, 64, 65])])},
        {"heading": "Three refusals — scope became safer",
         "text": "TASK002 stopped an ill-defined practice rehearsal: sub-budget, equity baseline, identity checks and flatten scope conflicted. TASK003 stopped buying when negative free cash conflicted with no borrowing, despite positive buying power; it preserved holdings and did not switch accounts. TASK005 stopped deployment with unverified persistence/isolation/Identity/version prerequisites; no persistence experiment ran. Later tasks narrowed mechanics authorization, clarified cash rules and adopted stateless cloud risk with desktop evidence logs.",
         "citations": references([("handoff/reports/002.md", [11, 12, 13, 14, 73, 74]), ("handoff/reports/003.md", [36, 37, 38, 39, 40, 71, 72]), ("handoff/reports/005.md", [20, 21, 22, 23, 24, 51, 52]), ("handoff/reports/006.md", [7, 8, 9, 10, 11, 12])])},
        {"heading": "18 failing cases — regression tests changed the code",
         "text": "Qoder's regression tests exposed 18 failing cases: 14 orchestrator and four dashboard cases. Fixes landed in commit 75a9b7a during the weekend before the next scheduled session, after the first day's trades—not before all trading. No evidence establishes that any of these cases caused an actual trade defect. Qoder then hardened independent execution verification, approval age, pin/calendar checks and unknown-outcome handling in TASK019. The limits file and one Skill package remain reusable, not trading authority.",
         "citations": references([("handoff/reports/016.md", [8, 9, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40]), ("handoff/reports/019.md", [4, 5, 6, 7, 8, 9, 10, 11, 12, 20, 21])])},
    ]
    test_count = sum(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
                     for path in (ROOT / "tests").glob("test_*.py")
                     for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))))
    return {"test_count": test_count,
            "deployed_agents": 4, "active_trading_agents": 3, "refusals": 3, "defects_found": 18,
            "groups": groups,
            "framing": "One owner directed Qoder through handoff/ files: he wrote every brief and reviewed every report. Qoder is the builder and operator. For the hand-off script, Qoder wrote its tests, found its defects, documented its contract and later hardened it."}


def risk_controls(archive, limits):
    definitions = [
        ("Fixed derisk / kill levels", {k: metric(number(limits["risk"][k]), "risk_limits.yaml configured policy, not observed activation") for k in ("derisk_equity_usd", "kill_equity_usd", "reduction_factor")},
         "Desktop recomputes fixed-level targets from auditor paper equity and gates risk checks on an approving verdict. Derisk uses overnight baseline only if TQQQ is held, otherwise intraday; it compares core maximums with auditor targets before dispatch and caps targets at holdings for sell-only execution. Kill risk checks target every parsed held symbol at zero.",
         "No threshold activation in these cycles; fixes are offline regression evidence, not comprehensive runtime verification. TASK019 now requires an exact auditor FLATTEN verdict for kill and zero targets for all parsed holdings; effective remote enforcement remains separately unverified.", "risk_check|verdict not in approving|held\\.get\\(\"TQQQ\"|auditor target|Sell-only|targets = \\{sym|FLATTEN"),
        ("Independent audit and same-cycle approval", {"approval_valid_minutes": metric(number(limits["execution"]["approval_valid_minutes"]), "configured policy")},
         "Desktop sequences research → independent audit → execution and recomputes gains/exposure/targets. Numeric parsing rejects non-finite values and key parsing accepts colon-inclusive bold formatting. Missing-approval refusal is observed.",
         "Code relies on agent account facts; target tolerance and timeouts are code constants. TASK019 conservatively checks approval age from the successful audit attempt's start and adds a separate post-execution auditor read. Approval lines are reconstructed, not a byte-identical auditor reply. Repeated cycle_id is not unique run identity; remote enforcement is not comprehensively verified.", "approval|TARGET_TOLERANCE|math\\.isfinite|LINE ="),
        ("Account, cash and instrument limits", {k: metric(number(limits["self_limits"][k]), "configured self-limit") for k in ("max_single_ticker_buy_usd", "max_orders_per_day", "max_open_positions")},
         "Auditor/executor prompts require competition ID plus name; only executor has simulated order permissions. Cash is not margin buying power; no options, borrowing or shorts.",
         "No independent raw order readback is embedded in historical desktop cycle summaries. TASK019 adds an independent auditor holdings read and zero targets for other parsed holdings, including all-symbol kill. Daily submission/open-position limits and QQQM fallback are not comprehensively verified. Saved allowlists do not establish effective cloud policy.", "kill|targets|sorted\\(set\\(held\\)"),
        ("Market, trend and timing", {"rebalance_tolerance_usd": metric(number(limits["core"]["rebalance_tolerance_usd"]), "configured policy")},
         "Desktop clock/calendar gate includes first_possible_session and final_session bounds even with --ignore-clock, plus agent market-state checks, pinned trend and prior-close gain recomputation.",
         "Pinned trend is not a fresh SMA observation; TASK019 independently checks its validity expiry and the previous completed session. Agent lacks a clock; quote date is not quote-age proof. Desktop manual windows remain broad and the configured calendar is not independently validated against a complete exchange calendar.", "check_clock|first_possible_session|final_session|pinned|WINDOWS"),
        ("Reconciliation, retries and concurrent runs", {k: metric(number(limits["execution"][k]), "configured execution policy") for k in ("unfilled_wait_seconds", "max_replacements_per_order", "max_consecutive_rejections")},
         "Executor prompt requires sells first, whole shares, cancel confirmation and remaining-difference reconciliation; local flock serializes desktop cycles. Executor is not automatically retried.",
         "Production partial fills, rejection stops and unknown-outcome recovery are untested. Local lock is not cross-machine/cloud isolation. COMPLETE/line-based summaries are not independently verified fills.", "retry=False|flock|record\[\"orders\"\]"),
    ]
    return [{"control": title, "parameters": parameters, "enforcement": enforcement, "known_gap": gap,
             "citations": [c for path, expression in (("tools/run_cycle.py", pattern), ("risk_limits.yaml", title.split()[0]))
                           if (c := archive.citation(path, expression)) and c["lines"]]}
            for title, parameters, enforcement, gap, pattern in definitions]


def build_data(root=ROOT):
    root = Path(root).resolve()
    archive = Archive(root)
    limits = yaml.safe_load(archive.read("risk_limits.yaml"))
    strategy = archive.read("STRATEGY.md")
    ledger = []
    for line_number, line in enumerate(archive.read("logs/decision_log.jsonl").splitlines(), 1):
        if line.strip():
            ledger.append({"source_path": "logs/decision_log.jsonl", "source_line": line_number, "row": json.loads(line)})
    state = json.loads(archive.read("logs/state.json"))
    backtest = archive.read("evidence/backtest_overnight_tilt.txt")
    for path in sorted((root / "handoff" / "reports").glob("*.md")):
        archive.read(path.relative_to(root).as_posix())
    for relative in ("README.md", "tools/run_cycle.py", "agents/researcher.md", "agents/risk_auditor.md", "agents/executor.md", "logs/launchd.out.log"):
        archive.read(relative, required=False)
    warnings, cycles, all_orders = [], [], []
    corrections = [r for r in ledger if r["row"].get("rule_id") == "CORRECTION"]
    for path in sorted((root / "logs" / "cycles").glob("*.json")):
        relative = path.relative_to(root).as_posix()
        c = json.loads(archive.read(relative))
        c["source_path"] = relative
        c["file_identity"] = relative
        c["competition_scope"] = is_production(c, limits)
        c["included_in_production_counts"] = c["competition_scope"] and c.get("outcome") != "DRY_RUN"
        c["ledger_rows"] = [r for r in ledger if path_identity(root, r["row"].get("detail_file")) == relative]
        c["corrections"] = [r for r in corrections if path_identity(root, r["row"].get("corrects_detail_file")) == relative]
        c["original_outcome"] = c.get("outcome_as_first_logged") or (c["ledger_rows"][0]["row"].get("outcome") if c["ledger_rows"] else c.get("outcome"))
        # Canonical corrected detail wins. If only the correction survives, normalize the refusal explicitly.
        if c["corrections"]:
            if "approval" in (c.get("execution_text", "") + " ".join(r["row"].get("reason", "") for r in c["corrections"])).lower() and not c.get("orders"):
                c["outcome"] = "EXECUTOR_DECLINED"
            else:
                c["outcome"] = c["corrections"][-1]["row"].get("outcome", c.get("outcome"))
        c["production_orders"] = []
        for raw in c.get("orders") or []:
            parsed = parse_order(raw, relative)
            if parsed:
                c["production_orders"].append(parsed)
                if c["included_in_production_counts"]:
                    all_orders.append(parsed)
            else:
                warnings.append(f"Unparseable order line in {relative}.")
        c["metrics"] = {"duration_seconds": metric(number(c.get("seconds")), "recorded desktop wall time"),
                        "audit_equity_usd": metric(number(c.get("audit", {}).get("equity", c.get("equity"))), "audit observation"),
                        "execution_equity_after_usd": metric(number(c.get("execution", {}).get("equity_after")), "executor post-batch equity"),
                        "fee_estimate_usd": None}
        cycles.append(c)
    ids = Counter(o["order_id"] for o in all_orders if o["order_id"])
    repeated = {key for key, count in ids.items() if count > 1 and len({o["source_paths"][0] for o in all_orders if o["order_id"] == key}) > 1}
    for c in cycles:
        local = dedupe_orders(c["production_orders"], warnings)
        c["metrics"]["fee_estimate_usd"] = batch_fee(c, local, len(c.get("orders") or []), repeated)
        c["production_orders"] = local
    orders = dedupe_orders(all_orders, warnings)
    counts = Counter(c["outcome"] for c in cycles if c["included_in_production_counts"])
    count_metrics = {key: metric(counts.get(outcome, 0), "canonical competition cycle files, excluding dry runs, corrections and mechanics/practice tests")
                     for key, outcome in (("executed", "EXECUTED"), ("held", "HOLD"), ("no_trade", "NO_TRADE"), ("declined", "EXECUTOR_DECLINED"), ("reported", "REPORTED"))}
    count_metrics.update(dryrun=metric(sum(c["competition_scope"] and c["outcome"] == "DRY_RUN" for c in cycles), "competition dry-run files, separate from production counts"),
                         production_total=metric(sum(c["included_in_production_counts"] for c in cycles), "all competition non-dryrun canonical files"),
                         canonical_files=metric(len(cycles), "unique source file identities, NEVER cycle_id dedupe"),
                         correction_rows=metric(len(corrections), "ledger corrections, not cycles"))
    series = observations(cycles)
    timed = [o for o in series if o["timestamp_et"]]
    latest = timed[-1] if timed else None
    reference = number(limits["risk"]["reference_equity_usd"])
    latest_eq = number(latest["equity_usd"]["value"]) if latest else None
    metrics = {"reference_equity_usd": metric(reference, "configured reference baseline; NOT an account observation"),
               "latest_equity_usd": metric(latest_eq, "latest timestamped canonical account observation"),
               "change_vs_reference_usd": metric(latest_eq - reference if latest_eq is not None else None, "latest equity minus configured reference; includes legacy mechanics contribution"),
               "return_vs_reference_pct": metric((latest_eq / reference - 1) * 100 if latest_eq is not None and reference else None, "latest equity / configured reference − 1, percent; not annualized"),
               "sampled_max_drawdown_pct": sampled_drawdown(series),
               "true_intraday_max_drawdown_pct": metric(basis="true intraday maximum drawdown", reason="Sparse cycle observations cannot establish true intraday extrema."),
               "overnight_pnl_usd": metric(basis="strict measured close-to-next-open P&L", reason="No paired boundary close/open account snapshots; first production day has no overnight realization."),
               "intraday_pnl_usd": metric(basis="strict measured open-to-close P&L", reason="No boundary open/close account snapshots; intracycle marks are not measured intraday attribution.")}
    for key in ("derisk", "kill"):
        level = number(limits["risk"][f"{key}_equity_usd"])
        metrics[f"distance_to_{key}_usd"] = metric(latest_eq - level if latest_eq is not None else None, "latest equity minus configured fixed risk level")
    mechanics = [r for r in ledger if r["row"].get("rule_id") == "MECHANICS_TEST"]
    legacy_orders = {r["row"].get("order_id"): r["row"] for r in mechanics}
    legacy_fees = [number(r.get("fees_usd")) for r in legacy_orders.values()]
    legacy_net_flow = Decimal(0)
    legacy_valid = True
    for row in legacy_orders.values():
        qty, price = number(row.get("filled_qty")), number(row.get("fill_price"))
        if qty is None or (qty > 0 and price is None):
            legacy_valid = False
        elif qty > 0:
            legacy_net_flow += qty * price * (1 if row["action"] == "SELL" else -1)
    observed_fee_sum = sum(legacy_fees, Decimal(0)) if legacy_fees and all(v is not None for v in legacy_fees) else None
    mechanics_end = number(mechanics[-1]["row"].get("equity_after")) if mechanics else None
    legacy = {"rows": mechanics, "count": metric(len(mechanics), "legacy MECHANICS_TEST rows; not production"),
              "submitted_orders": metric(len(legacy_orders), "unique mechanics order IDs"),
              "filled_orders": metric(sum((number(r.get("filled_qty")) or 0) > 0 for r in legacy_orders.values()), "positive observed cumulative fills"),
              "observed_mechanics_fees_usd": metric(observed_fee_sum, "archived cash-reconciliation observations, NOT fee API and NOT configured fee"),
              "gross_roundtrip_pnl_usd": metric(legacy_net_flow if legacy_valid and legacy_orders else None, "mechanics sell proceeds minus buy fill costs; flat at end per TASK004"),
              "net_performance_contribution_usd": metric(mechanics_end - reference if mechanics_end is not None else None, "post-mechanics flat equity minus configured reference; includes price changes and fees"),
              "ending_equity_usd": metric(mechanics_end, "last mechanics ledger equity; timestamp/provenance separate from production observations")}
    production_fee_cycles = [c for c in cycles if c["included_in_production_counts"] and c.get("orders")]
    fees = [number(c["metrics"]["fee_estimate_usd"]["value"]) for c in production_fee_cycles]
    fee_total = sum(fees, Decimal(0)) if fees and all(v is not None for v in fees) else None
    metrics["production_fee_estimate_usd"] = metric(fee_total, "sum of unambiguous COMPLETE-batch cash-reconciliation estimates; not configured or directly observed fee", "All order-containing production batches must reconcile." if fee_total is None else "Cash summaries are assumed complete; fee composition is unknown.")
    # Start-after-mechanics is an actual pretrade flat audit, not the configured initial baseline.
    baseline = next((c for c in cycles if c["competition_scope"] and number(c.get("audit", {}).get("equity")) is not None and c.get("audit", {}).get("positions") == "none"), None)
    start = number(baseline["audit"]["equity"]) if baseline else None
    metrics["post_mechanics_start_equity_usd"] = metric(start, "first canonical flat pretrade audit", "Requires actual flat pretrade observation." if start is None else None)
    net = latest_eq - start if latest_eq is not None and start is not None else None
    metrics["net_marked_pnl_estimate_usd"] = metric(net, "latest account mark minus observed post-mechanics pretrade equity, not overnight/intraday split", "Assumes no external account cash movements in the recorded interval." if net is not None else "Start/end observations missing.")
    latest_cycle = next((c for c in cycles if latest and c["source_path"] == latest["source_path"]), None)
    audit = latest_cycle.get("audit", {}) if latest_cycle else {}
    positions = parse_positions(audit.get("positions")) if latest and latest["kind"] == "audit" else None
    cash = number(audit.get("cash")) if latest and latest["kind"] == "audit" else None
    valuation_sum = sum((number(p["valuation_usd"]["value"]) for p in positions), Decimal(0)) if positions is not None and cash is not None else None
    valuation_total = valuation_sum + cash if valuation_sum is not None else None
    residual = latest_eq - valuation_total if valuation_total is not None and latest_eq is not None else None
    marked = []
    for p in positions or []:
        symbol = p["symbol"]
        buys = [o for o in orders if o["symbol"] == symbol and o["side"] == "BUY" and o["fill_valid"]]
        sells = [o for o in orders if o["symbol"] == symbol and o["side"] == "SELL"]
        all_symbol_orders = [o for o in orders if o["symbol"] == symbol]
        bought_qty = sum((number(o["filled_qty"]["value"]) for o in buys), Decimal(0))
        cost = sum((number(o["filled_notional_usd"]["value"]) for o in buys), Decimal(0))
        valid = bool(buys) and not sells and len(buys) == len(all_symbol_orders) and bought_qty == number(p["qty"]["value"]) and start is not None
        marked.append({**p, "fill_cost_usd": metric(cost if valid else None, "unique production buy fills, no mechanics"),
                       "marked_pnl_estimate_usd": metric(number(p["valuation_usd"]["value"]) - cost if valid else None,
                                                        "latest auditor valuation estimate minus actual buy fill cost; NOT exact measured attribution",
                                                        "Requires a flat start, complete buy fills matching holdings and no sells." if not valid else "Position valuation and equity are not synchronized; retain residual.")})
    attribution = {"source_path": latest["source_path"] if latest else None, "positions": marked,
                   "cash_usd": metric(cash, "latest audit cash summary"),
                   "position_valuation_sum_usd": metric(valuation_sum, "sum of auditor valuation estimates"),
                   "cash_plus_position_estimates_usd": metric(valuation_total, "cash plus estimated valuations; NOT forced to equity"),
                   "equity_reconciliation_residual_usd": metric(residual, "reported equity minus cash plus estimated position valuations", "Unexplained valuation/timing discrepancy; not assigned to either sleeve." if residual is not None else "Synchronized cash/positions missing."),
                   "fee_estimate_usd": metrics["production_fee_estimate_usd"],
                   "net_marked_pnl_estimate_usd": metrics["net_marked_pnl_estimate_usd"],
                   "exact_symbol_attribution_usd": metric(basis="exact measured symbol attribution", reason="Account equity differs from cash plus estimated positions; no synchronized valuation snapshots."),
                   "formula": "Sum of symbol marked estimates − estimated production fees + explicitly unallocated residual; never an exact measured overnight/intraday split."}
    evidence_rows = []
    for line in strategy.splitlines():
        if line.startswith("| "):
            cells = [v.strip() for v in line.strip().strip("|").split("|")]
            if len(cells) == 4 and cells[0] not in ("Rule", "---"):
                evidence_rows.append({"rule": cells[0], "claim": cells[1], "archive_scope": cells[2], "use": cells[3], "basis": "STRATEGY archive claim, not revalidated in this build"})
    orphan = [r for r in ledger if r["row"].get("detail_file") and path_identity(root, r["row"]["detail_file"]) not in {c["source_path"] for c in cycles}]
    if orphan:
        warnings.append("Ledger references missing canonical detail files; not counted as additional cycles.")
    supplements = {}
    for key, relative in (("operations", "reviews/daily-review.json"),
                          ("cloud_watch_readback", "evidence/task021-cloud-watch.json"),
                          ("volatility_research", "evidence/backtest_vol_scaled.json")):
        saved = archive.read(relative, required=False)
        supplements[key] = json.loads(saved) if saved else None
    for relative in ("evidence/task021-market-readback.json", "evidence/task021-qqq-history.json",
                     "evidence/task021-qqq-history.csv", "evidence/backtest_vol_scaled.py",
                     "tools/build_daily_review.py", "reviews/cloud-watch.md", "reviews/postmortem-volatility.md"):
        archive.read(relative, required=False)
    for path in sorted((root / "reviews").glob("2026-*.md")):
        archive.read(path.relative_to(root).as_posix())
    usage = qoder_usage(archive)
    if supplements["cloud_watch_readback"]:
        usage["groups"][1]["text"] = usage["groups"][1]["text"].replace(
            "their creation by Qoder and current status are not verified",
            "their creation by Qoder is unverified; TASK021 schedule summaries return active, but run inventory and reliability remain unverified")
    return {"schema_version": "1.1", "built_at_et": dt.datetime.now(ET).isoformat(timespec="seconds"),
            "scope": "offline local archive rebuild; includes saved TASK021 authorized read-only collection where available; no execution or new reads by the generator",
            **supplements,
            "counts": count_metrics, "cycles": cycles, "corrections": corrections, "orphan_ledger_rows": orphan,
            "orders": orders, "order_counts": {"submitted_unique_ids": metric(sum(bool(o["order_id"]) for o in orders), "unique production order IDs"),
                                                "positive_fill_orders": metric(sum((o["filled_qty"]["value"] or 0) > 0 for o in orders), "actual cumulative positive fills, including partials")},
            "metrics": metrics, "equity_observations": series, "latest_observation": latest,
            "daily_statistics": daily_statistics(cycles, limits), "attribution": attribution, "legacy_mechanics": legacy,
            "state_snapshot": {"source_path": "logs/state.json", "raw": state,
                               "basis": "desktop checkpoint, not additional independent observation; legacy peak/day-start are not active rules"},
            "strategy": {"thesis": next((s for s in strategy.splitlines() if s.startswith("**One line:")), "No thesis available."),
                         "evidence": evidence_rows, "satellite": {"enabled": limits["reversal"]["enabled"], "status": "designed, not traded" if not limits["reversal"]["enabled"] else "configured enabled, performance not established"},
                         "citations": [archive.citation("STRATEGY.md")]},
            "backtest": {"rows": parse_backtest(backtest), "source_path": "evidence/backtest_overnight_tilt.txt",
                         "basis": "archived ideal-weight QQQ exposure model, no costs; not live or full-system backtest",
                         "limitations": "Does not model TQQQ tracking, whole shares, cash/ticker caps, satellites, fees or complete runtime risk responses. Archive market dates/prices can differ from moomoo observations; never used as execution benchmarks."},
            "architecture": {"roles": [{"role": "Researcher", "permissions": "market data only; no account reads, sizing or orders"},
                                          {"role": "Risk auditor", "permissions": "market data + competition paper-account reads; no orders"},
                                          {"role": "Executor", "permissions": "only role with allowlisted simulated order tools; same-cycle approval required"}],
                             "orchestration": "desktop tools/run_cycle.py sequences separate cloud specialist sessions and recomputes reported arithmetic; cloud Coordinator removed from trading path",
                             "launchd": "Local com.moomooqoder.cycle triggers clock-mapped cycles/retry slots. Machine must stay on; stopping future triggers does not close positions or prove a running batch stopped.",
                             "cloud_watch": "README records independent read-only auditor risk-watch and daily-report schedules. They have no order tools and cannot flatten positions if the desktop is unavailable. Saved TASK021 read-only schedule summaries, when included, report active; run inventory remains unavailable through the authorized qca CLI. Neither schedules nor unobserved runs enter production counts.",
                             "citations": [c for p in ("STRATEGY.md", "README.md", "tools/run_cycle.py", "logs/launchd.out.log") if (c := archive.citation(p))]},
            "qoder_usage": usage,
            "risk_controls": risk_controls(archive, limits), "limits_snapshot": limits,
            "failures": narrative(archive), "sources": list(archive.sources.values()), "warnings": warnings,
            "methods": ["One canonical cycle per source file; same cycle_id may represent multiple hourly checks or attempts.",
                        "Corrections retain original row/outcome and correction row but do not create a second decision count.",
                        "Production counts exclude dry runs, mechanics/practice/test artifacts; mechanics fees and performance are separate.",
                        "Audit marks use same-session quote_ts_ms association only; stale quotes use finished_et proxy. Executor and independent verification marks retain separate provenance and finish-time proxies.",
                        "Configured start/reference is a baseline, never an invented account observation. Drawdown is sampled, not true intraday MDD.",
                        "Daily volatility needs at least two complete paired daily-return observations; never annualize intracycle noise.",
                        "Order-ID dedupe uses cumulative filled_qty, not requested qty/status. Quote shortfall uses actual fill and side-adjusted ask/bid only.",
                        "Cash fees require full, unambiguous COMPLETE batch fill flows and known cash before/after. Configured fees are not observed fees.",
                        "Strict boundary attribution stays null without synchronized snapshots; operations reviews separately report close-associated to post-morning / pre- and post-evening account-change proxies. Official shortfall uses saved unadjusted regular-session bars, never backtest prices.",
                        "Marked symbol P&L uses valuation estimates, with explicit cash/equity residual; no forced balancing or exact split.",
                        "Sources are fully read and hashed at buildtime; no fetch, cloud/account queries or runtime imports."]}


def safe_json(data):
    """Escape raw-text HTML script hazards, including closing tags and JS line separators."""
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    for char, escaped in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        text = text.replace(char, escaped)
    return text


def build(root=ROOT):
    root = Path(root).resolve()
    data = build_data(root)
    # A fixed generator-owned template, even when --root selects isolated test evidence.
    template = (Path(__file__).resolve().parent / "report_template.html").read_text(encoding="utf-8")
    embedded = safe_json(data)
    page = template.replace("__REPORT_DATA__", embedded)
    output = root / "report"
    output.mkdir(exist_ok=True)
    (output / "data.json").write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    (output / "index.html").write_text(page, encoding="utf-8")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="local archive root; outputs only ROOT/report/")
    args = parser.parse_args()
    data = build(args.root)
    print(f"Built {args.root.resolve() / 'report/data.json'} and index.html; {len(data['cycles'])} canonical files")


if __name__ == "__main__":
    main()
