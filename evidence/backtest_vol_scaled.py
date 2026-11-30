#!/usr/bin/env python3
"""Offline pre-declared volatility-budget research; no downloads or trading changes."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import statistics

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASE_OVERNIGHT, BASE_INTRADAY, VOL_BUDGET, SKIP_GAIN = 1.30, .40, .008, .015
STRATEGIES = ("fixed_1p30_0p40", "vol10", "vol20")
PERIODS = ("1999-2026", "1999-2009", "2010-2019", "2020-2026")
NIGHTS = ("2026-11-20", "2026-11-23", "2026-11-24")
CUTOFF = "2026-11-24"
LIMITATIONS = [
    "Moomoo forward-adjusted daily bars replace unavailable Yahoo inputs; the fixed baseline is recomputed on the SAME source, not spliced with archived Yahoo statistics.",
    "Requested regular-session adjustment is not independently certified; exchange-calendar completeness remains unverified. No missing session or pre-inception price is invented.",
    "Historical model preserves prior-close SMA50>SMA200, strict >1.5% prior-gain intraday skip, additive daily exposure returns, sample volatility and linear six-session quantiles.",
    "No costs, ETF tracking, whole shares, cash/ticker caps, tolerance, derisk/kill, approvals, cancellation or remote execution in the historical or sequential ideal-weight model.",
    "Per-night sizing illustrations separately use logged pre-build equity, the unchanged QQQ cap/3x TQQQ arithmetic and REAL unadjusted official QQQ/TQQQ prices, never QQQ/3. They reset capital each night; they are not a compounded portfolio replay.",
    "Per-night whole-share illustrations assume ideal completed-close sizing and next-open marks, no fees or rebalance tolerance; they are not executable orders or a claim about reproducible fills.",
    "Three-night sequential ideal-weight paths use a common logged close-associated starting equity, not observed alternative performance. Their final point is Nov25 OPEN only; no unfinished close enters the backtest.",
    "Only the pre-declared 10-session rule and 20-session variation are evaluated. Lower ex-post risk does not establish an out-of-sample edge or remove gap/model/permission/execution failures.",
]


def finite(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite numeric input")
    return result


def load_bars(path, cutoff=CUTOFF):
    rows, previous_date = [], None
    with Path(path).open(newline="") as handle:
        for raw in csv.DictReader(handle):
            date = dt.date.fromisoformat(raw["date"]).isoformat()
            opened, closed = finite(raw["open"]), finite(raw["close"])
            if min(opened, closed) <= 0:
                raise ValueError("OHLC prices must be positive")
            if previous_date is not None and date <= previous_date:
                raise ValueError("Historical dates must be unique and strictly increasing")
            previous_date = date
            if date <= cutoff:
                rows.append({"date": date, "open": opened, "close": closed})
    if len(rows) < 201:
        raise ValueError("Insufficient history for the unchanged trend warm-up")
    return rows


def overnight_returns(bars):
    return [None] + [bar["open"] / bars[i - 1]["close"] - 1 for i, bar in enumerate(bars) if i]


def night_weights(bars, index, window=None):
    if window not in (None, 10, 20):
        raise ValueError("Only the declared 10/20-session windows are permitted")
    trend = index >= 199 and statistics.fmean(b["close"] for b in bars[index - 49:index + 1]) > statistics.fmean(b["close"] for b in bars[index - 199:index + 1])
    sigma = None
    factor = 1.0 if window is None else 0.0
    if window is not None and index >= window:
        previous = [bars[i]["open"] / bars[i - 1]["close"] - 1 for i in range(index - window + 1, index + 1)]
        sigma = statistics.stdev(previous)
        factor = min(1.0, VOL_BUDGET / sigma) if sigma > 0 else 1.0
    gain = bars[index]["close"] / bars[index - 1]["close"] - 1 if index else None
    return {"trend_on": trend, "sigma": sigma, "factor": factor,
            "overnight_weight": BASE_OVERNIGHT * factor if trend else 0.0,
            "intraday_weight": BASE_INTRADAY * factor if trend and gain is not None and gain <= SKIP_GAIN else 0.0,
            "prior_close_gain": gain, "sigma_last_completed_session": bars[index]["date"]}


def build_strategy_returns(bars):
    rows = []
    for index in range(2, len(bars)):
        on = bars[index]["open"] / bars[index - 1]["close"] - 1
        intraday = bars[index]["close"] / bars[index]["open"] - 1
        returns = {}
        for strategy, window in zip(STRATEGIES, (None, 10, 20)):
            weights = night_weights(bars, index - 1, window)
            returns[strategy] = weights["overnight_weight"] * on + weights["intraday_weight"] * intraday
        rows.append({"date": bars[index]["date"], "returns": returns})
    return rows


def quantile(values, probability):
    if not values:
        return None
    ordered = sorted(values)
    offset = (len(ordered) - 1) * probability
    lower = math.floor(offset)
    fraction = offset - lower
    return ordered[lower] + fraction * (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower])


def summarize_returns(values):
    if not values or any(not math.isfinite(v) or v <= -1 for v in values):
        raise ValueError("Requires finite non-bankrupt daily returns")
    annual = statistics.fmean(values) * 252
    volatility = statistics.stdev(values) * math.sqrt(252) if len(values) > 1 else None
    wealth, peak, drawdown = 1.0, None, 0.0
    for value in values:
        wealth *= 1 + value
        peak = wealth if peak is None else max(peak, wealth)
        drawdown = min(drawdown, wealth / peak - 1)
    six = [math.prod(1 + value for value in values[index - 5:index + 1]) - 1 for index in range(5, len(values))]
    return {"session_count": len(values), "six_session_count": len(six),
            "annual_arithmetic_return": annual, "annualized_volatility": volatility,
            "sharpe_zero_risk_free": annual / volatility if volatility else None,
            "max_drawdown": drawdown, "six_session_return_p05": quantile(six, .05),
            "six_session_return_p95": quantile(six, .95), "worst_six_session_return": min(six) if six else None}


def strategy_table(rows):
    table = []
    for period in PERIODS:
        first, last = map(int, period.split("-"))
        selected = [r for r in rows if first <= int(r["date"][:4]) <= last]
        if not selected:
            raise ValueError(f"No observed returns for {period}")
        for strategy in STRATEGIES:
            table.append({"period": period, "strategy": strategy, "first_session": selected[0]["date"],
                          "last_session": selected[-1]["date"], **summarize_returns([r["returns"][strategy] for r in selected])})
    return table


def official_bars(root):
    saved = json.loads((root / "evidence/task021-market-readback.json").read_text())
    result = {}
    for readback in saved["readbacks"]:
        args = readback["arguments"]
        if not readback["tool"].endswith("quote_history_kline") or readback["response"]["ret_code"] != 0:
            continue
        if (args["autype"], args["ktype"], args["extended_time"]) != (0, 2, 0):
            raise ValueError("Counterfactual marks require unadjusted regular daily bars")
        symbol = args["symbol"].removeprefix("US.")
        for bar in readback["response"]["data"]["kline_list"]:
            date = dt.datetime.strptime(str(bar["date"]), "%Y%m%d").date().isoformat()
            opened = finite(bar["open"])
            closed = finite(bar["close"]) if date != saved["session_in_progress"] else None
            if opened <= 0 or closed is not None and closed <= 0:
                raise ValueError("Invalid official benchmark")
            result[(date, symbol)] = {"open": opened, "close": closed}
    return result


def read_cycles(root):
    cycles = []
    for path in sorted((root / "logs/cycles").glob("*.json")):
        cycle = json.loads(path.read_text())
        if isinstance(cycle, dict):
            cycles.append({**cycle, "source_path": path.relative_to(root).as_posix()})
    return cycles


def evening_targets(equity, exposure, cap, multiplier):
    equivalent = equity * exposure
    qqq = min(equivalent, cap)
    return {"QQQ": round(qqq, 2), "TQQQ": round(max(0.0, equivalent - qqq) / multiplier, 2)}


def counterfactuals(root, bars, official, cycles, limits):
    index_by_date = {b["date"]: i for i, b in enumerate(bars)}
    cap = limits["self_limits"]["max_single_ticker_buy_usd"]
    multiplier = limits["core"]["instruments"]["TQQQ"]
    snapshots = []
    for night, next_day in zip(NIGHTS, ("2026-11-23", "2026-11-24", "2026-11-25")):
        candidates = [c for c in cycles if c["started_et"][:10] == night and c["run_type"] == "evening_build" and c["outcome"] == "EXECUTED"]
        if not candidates:
            raise ValueError(f"Missing executed evening evidence for {night}")
        actual = candidates[-1]
        equity = finite(actual["audit"]["equity"])
        variants = []
        for strategy, window in zip(STRATEGIES, (None, 10, 20)):
            weights = night_weights(bars, index_by_date[night], window)
            targets = evening_targets(equity, weights["overnight_weight"], cap, multiplier)
            quantities = {s: math.floor(targets[s] / official[(night, s)]["close"]) for s in ("QQQ", "TQQQ")}
            notionals = {s: quantities[s] * official[(night, s)]["close"] for s in quantities}
            cash = equity - sum(notionals.values())
            change = sum(quantities[s] * (official[(next_day, s)]["open"] - official[(night, s)]["close"]) for s in quantities)
            variants.append({"strategy": strategy, **weights, "targets_usd": targets,
                             "ending_shares_at_official_close": quantities, "cash_no_fees_usd": cash,
                             "next_open_gap_pnl_usd": change, "next_open_equity_usd": equity + change})
        if variants[0]["targets_usd"] != actual["targets_usd"]:
            raise ValueError(f"Recomputed fixed targets differ from saved approval: {night}")
        snapshots.append({"date": night, "next_open_date": next_day,
                          "label": "INDEPENDENT_ONE_NIGHT_COUNTERFACTUAL_NO_ORDERS",
                          "source_path": actual["source_path"], "common_pre_build_equity_usd": equity,
                          "actual_targets_usd": actual["targets_usd"],
                          "actual_positions_after": actual["execution"]["positions_after"],
                          "actual_verification": actual.get("verification"),
                          "price_source": "evidence/task021-market-readback.json; REAL QQQ and TQQQ official bars, not QQQ/3",
                          "prices": {s: {"close": official[(night, s)]["close"], "next_open": official[(next_day, s)]["open"]} for s in ("QQQ", "TQQQ")},
                          "variants": variants})
    first_report = next(c for c in cycles if c["started_et"][:10] == NIGHTS[0] and c["run_type"] == "daily_report" and c["outcome"] == "REPORTED")
    initial = finite(first_report["audit"]["equity"])
    paths = []
    for strategy, window in zip(STRATEGIES, (None, 10, 20)):
        equity, nights = initial, []
        for night, next_day in zip(NIGHTS, ("2026-11-23", "2026-11-24", "2026-11-25")):
            weights = night_weights(bars, index_by_date[night], window)
            on = official[(next_day, "QQQ")]["open"] / official[(night, "QQQ")]["close"] - 1
            closed = official[(next_day, "QQQ")]["close"]
            intra = closed / official[(next_day, "QQQ")]["open"] - 1 if closed is not None else None
            opening = equity * (1 + weights["overnight_weight"] * on)
            ending = equity * (1 + weights["overnight_weight"] * on + weights["intraday_weight"] * intra) if intra is not None else None
            nights.append({"date": night, "next_open_date": next_day, "starting_equity_usd": equity,
                           **weights, "qqq_equivalent_notional_usd": equity * weights["overnight_weight"],
                           "qqq_equivalent_fractional_shares": equity * weights["overnight_weight"] / official[(night, "QQQ")]["close"],
                           "qqq_overnight_return": on, "qqq_intraday_return": intra,
                           "next_open_equity_usd": opening, "next_close_equity_usd": ending})
            equity = ending if ending is not None else opening
        paths.append({"strategy": strategy, "label": "THREE_NIGHT_IDEAL_WEIGHT_COUNTERFACTUAL_NOT_EVIDENCE",
                      "initial_equity_usd": initial, "initial_source_path": first_report["source_path"],
                      "nights": nights, "final_nov25_open_equity_usd": equity,
                      "change_usd": equity - initial})
    return snapshots, paths


def assessment(table):
    full = {r["strategy"]: r for r in table if r["period"] == "1999-2026"}
    fixed = full[STRATEGIES[0]]
    differences = {s: {"annual_return_change": full[s]["annual_arithmetic_return"] - fixed["annual_arithmetic_return"],
                       "volatility_change": full[s]["annualized_volatility"] - fixed["annualized_volatility"],
                       "sharpe_change": full[s]["sharpe_zero_risk_free"] - fixed["sharpe_zero_risk_free"],
                       "drawdown_change": full[s]["max_drawdown"] - fixed["max_drawdown"],
                       "worst_six_change": full[s]["worst_six_session_return"] - fixed["worst_six_session_return"]} for s in STRATEGIES[1:]}
    candidate = differences["vol10"]
    supports = candidate["volatility_change"] < 0 and candidate["drawdown_change"] > 0 and candidate["sharpe_change"] > 0
    worse_periods = []
    for period in PERIODS[1:]:
        selected = {r["strategy"]: r for r in table if r["period"] == period}
        if selected["vol10"]["max_drawdown"] < selected[STRATEGIES[0]]["max_drawdown"]:
            worse_periods.append(period)
    caveat = "Vol10 has a worse maximum drawdown than fixed exposure in " + ", ".join(worse_periods) + "; lower full-period risk is not universal improvement." if worse_periods else "No reported subperiod has a worse vol10 drawdown, but this remains in-sample research."
    return {"full_period_changes_vs_fixed": differences, "supports_future_candidate": supports,
            "subperiod_caveat": caveat, "vol10_worse_drawdown_periods": worse_periods,
            "interpretation": "Lower observed risk and higher full-period Sharpe support considering the pre-declared 10-session rule in a future version; not an out-of-sample validation." if supports else "The pre-declared rule does not jointly improve full-period volatility, drawdown and Sharpe; do not claim an unqualified future improvement.",
            "not_fixed": "Execution timing costs, permissions, cancellations, wrong data/trend, sudden unobserved gaps and exact broker risk enforcement remain separate problems. No trading rule was changed."}


def render_text(result):
    lines = ["VOLATILITY BUDGET — OFFLINE RESEARCH, NO ORDERS OR LIVE RULE CHANGE", "",
             f"Source: {result['data']['source']}; {result['data']['first_session']}–{result['data']['last_completed_session']}; {result['data']['bar_count']} bars.",
             "Fixed baseline recomputed on the same data. Annual return = mean daily return ×252 (not CAGR).", "",
             "| Period | Rule | Annual return | Volatility | Sharpe | MDD | Six-session p5 / p95 / worst |",
             "|---|---|---:|---:|---:|---:|---|" ]
    for row in result["results"]:
        lines.append(f"| {row['period']} | {row['strategy']} | {row['annual_arithmetic_return']:.2%} | {row['annualized_volatility']:.2%} | {row['sharpe_zero_risk_free']:.3f} | {row['max_drawdown']:.2%} | {row['six_session_return_p05']:.2%} / {row['six_session_return_p95']:.2%} / {row['worst_six_session_return']:.2%} |")
    lines += ["", "Independent one-night sizing illustrations: logged equity resets each night; real official QQQ/TQQQ prices; no fees/tolerance.",
              "| Night | Rule | Sigma | Overnight weight | QQQ / TQQQ targets | Whole shares QQQ / TQQQ | Next-open equity |", "|---|---|---:|---:|---|---|---:|"]
    for night in result["counterfactuals"]:
        for row in night["variants"]:
            sigma = "NA (fixed)" if row["sigma"] is None else f"{row['sigma']:.3%}"
            lines.append(f"| {night['date']} | {row['strategy']} | {sigma} | {row['overnight_weight']:.6f} | ${row['targets_usd']['QQQ']:.2f} / ${row['targets_usd']['TQQQ']:.2f} | {row['ending_shares_at_official_close']['QQQ']} / {row['ending_shares_at_official_close']['TQQQ']} | ${row['next_open_equity_usd']:.3f} |")
    lines += ["", "Three-night SEQUENTIAL ideal-weight account paths (different model; no cap/ETF tracking/fees):"]
    for path in result["counterfactual_account_paths"]:
        lines.append(f"{path['strategy']}: common initial ${path['initial_equity_usd']:.3f} → Nov25 OPEN ${path['final_nov25_open_equity_usd']:.3f}; change ${path['change_usd']:.3f}.")
        for night in path["nights"]:
            close = "NA (unfinished session excluded)" if night["next_close_equity_usd"] is None else f"${night['next_close_equity_usd']:.3f}"
            lines.append(f"  {night['date']}: QQQ-equivalent ${night['qqq_equivalent_notional_usd']:.3f}; factor {night['factor']:.6f}; next open ${night['next_open_equity_usd']:.3f}; next close {close}.")
    lines += ["", "Observed post-build holdings (not the ideal close-sizing quantities):"]
    for night in result["counterfactuals"]:
        lines.append(f"{night['date']}: {night['actual_positions_after']}; source {night['source_path']}.")
    lines += ["", result["assessment"]["interpretation"], result["assessment"]["subperiod_caveat"], result["assessment"]["not_fixed"], "", *["- " + s for s in result["limitations"]], ""]
    return "\n".join(lines)


def build(root=ROOT, csv_path=None):
    root = Path(root).resolve()
    path = Path(csv_path) if csv_path else root / "evidence/task021-qqq-history.csv"
    bars = load_bars(path)
    table = strategy_table(build_strategy_returns(bars))
    limits = yaml.safe_load((root / "risk_limits.yaml").read_text())
    snapshots, paths = counterfactuals(root, bars, official_bars(root), read_cycles(root), limits)
    provenance = json.loads((root / "evidence/task021-qqq-history.json").read_text())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if csv_path is None and digest != provenance["csv"]["sha256"]:
        raise ValueError("Saved history differs from its source hash")
    result = {"schema_version": "1.0", "mode": "OFFLINE_RESEARCH_NO_ORDERS", "task": "TASK021 Part C",
              "data": {"source": "saved moomoo forward-adjusted regular daily QQQ bars", "csv_path": str(path),
                       "csv_sha256": digest, "first_session": bars[0]["date"],
                       "last_completed_session": bars[-1]["date"], "bar_count": len(bars),
                       "source_path": "evidence/task021-qqq-history.json", "coverage": provenance["coverage"],
                       "source_caveats": provenance["caveats"]},
              "methodology": {"windows": [10, 20], "volatility_budget": VOL_BUDGET,
                              "rule": "factor=min(1,0.008/sample_sigma_previous_10_or_20_completed_overnight_returns); overnight=1.30*factor; intraday=0.40*factor, then trend and strict skip",
                              "no_lookahead": "Session t sigma uses overnight returns t-N..t-1; night d includes the overnight return already completed on morning d, never the next opening gap.",
                              "warmup": "No trend exposure before 200 prior closes; unavailable sigma means cash. A known zero sigma hits the ordinary cap.",
                              "daily_return": "w_overnight*on + w_intraday*intra, exactly the additive legacy daily model; compound across sessions.",
                              "six_session_return": "product(1+daily_return)−1, computed within each reported period; linear quantiles"},
              "results": table, "counterfactuals": snapshots, "counterfactual_account_paths": paths,
              "assessment": assessment(table), "limitations": LIMITATIONS}
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
    (root / "evidence/backtest_vol_scaled.json").write_text(encoded + "\n")
    text = render_text(result)
    (root / "evidence/backtest_vol_scaled.txt").write_text(text)
    (root / "reviews/postmortem-volatility.md").write_text(
        "# TASK021 — volatility post-mortem\n\n"
        "Generated by `evidence/backtest_vol_scaled.py` from saved local evidence only. "
        "Only the declared 10/20-session windows are evaluated; the live rule remains unchanged.\n\n"
        "A reduced position would also have captured less of the Nov23 upward gap. "
        "The common-start three-night path is an ideal exposure model, not a broker replay or observed alternative account. "
        "Independent whole-share illustrations reset to each night's logged equity and are a different model.\n\n" + text)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--csv", type=Path, help="saved local date/open/close CSV; never downloads")
    args = parser.parse_args()
    result = build(args.root, args.csv)
    print(render_text(result))


if __name__ == "__main__":
    main()
