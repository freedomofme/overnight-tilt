import argparse
import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import yaml


DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "risk_limits.yaml"
RUN_TYPES = ("evening_build", "morning_reduce")


def load_limits(path=DEFAULT_CONFIG):
    with Path(path).open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def _positive_decimal(value, label):
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a positive finite number") from exc
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{label} must be a positive finite number")
    return number


def _nonnegative_decimal(value, label):
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a finite nonnegative number") from exc
    if not number.is_finite() or number < 0:
        raise ValueError(f"{label} must be a finite nonnegative number")
    return number


def _session_date(value):
    return date.fromisoformat(str(value))


def _is_session(day, calendar):
    return day.weekday() < 5 and day.isoformat() not in calendar["market_holidays"]


def _previous_session(day, calendar):
    day -= timedelta(days=1)
    while not _is_session(day, calendar):
        day -= timedelta(days=1)
    return day


def _completed_closes(bars, as_of, limits):
    calendar = limits["competition_calendar"]
    rows = {}
    for bar in bars:
        day = _session_date(bar["date"])
        if day in rows:
            raise ValueError(f"Duplicate daily bar: {day}")
        if day > as_of:
            raise ValueError(f"Future daily bar: {day}")
        if not _is_session(day, calendar):
            raise ValueError(f"Non-session daily bar: {day}")
        if "code" in bar and bar["code"] != f'{limits["account"]["market"]}.QQQ':
            raise ValueError("Trend inputs must be QQQ daily bars")
        rows[day] = _positive_decimal(bar["close_price"], "close_price")
    completed = sorted(day for day in rows if day < as_of)
    trend = limits["core"]["trend_switch"]
    required = max(trend["fast_sma_days"], trend["slow_sma_days"], 2)
    if len(completed) < required:
        raise ValueError(f"Need at least {required} completed daily bars")
    previous = _previous_session(as_of, calendar)
    if completed[-1] != previous:
        raise ValueError(f"Latest completed bar must be {previous}")
    prior_endpoint = _previous_session(previous, calendar)
    if completed[-2] != prior_endpoint:
        raise ValueError(f"Missing prior return endpoint: {prior_endpoint}")
    day = _session_date(calendar["first_possible_session"])
    while day < as_of:
        if _is_session(day, calendar) and day not in rows:
            raise ValueError(f"Missing competition session: {day}")
        day += timedelta(days=1)
    return [rows[day] for day in completed], completed[-1]


def _targets(equity, exposure, symbols, limits):
    core = limits["core"]
    cap = min(
        Decimal(str(limits["self_limits"]["max_single_ticker_buy_usd"])),
        Decimal(str(limits["competition_rules"]["max_single_ticker_exposure_usd"])),
    )
    requested = equity * exposure
    remaining = requested
    cash_remaining = equity
    targets = {symbol: Decimal(0) for symbol in core["instruments"]}
    for symbol in symbols:
        multiplier = Decimal(str(core["instruments"][symbol]))
        amount = min(cap, remaining / multiplier, cash_remaining)
        targets[symbol] = amount
        remaining = max(Decimal(0), remaining - amount * multiplier)
        cash_remaining -= amount
    return {
        "requested_exposure_usd": requested,
        "core_targets_usd": targets,
        "achieved_exposure_usd": requested - remaining,
        "shortfall_exposure_usd": remaining,
        "cash_required_usd": equity - cash_remaining,
    }


def compute_core_targets(exposure, equity, run_type, limits, *, tqqq_tradable=True):
    """Scale after allocation so derisk preserves the ordinary capped instrument mix."""
    if run_type not in RUN_TYPES:
        raise ValueError(f"run_type must be one of {RUN_TYPES}")
    equity = _nonnegative_decimal(equity, "equity")
    if exposure is None:
        if run_type != "evening_build":
            raise ValueError("exposure may be None only for evening_build (no build)")
    else:
        exposure = _nonnegative_decimal(exposure, "exposure")

    risk = limits["risk"]
    if equity <= Decimal(str(risk["kill_equity_usd"])):
        mode, factor = "kill", Decimal(0)
    elif equity <= Decimal(str(risk["derisk_equity_usd"])):
        mode, factor = "derisk", Decimal(str(risk["reduction_factor"]))
    else:
        mode, factor = "normal", Decimal(1)

    result = {
        "target_basis": "offline_risk_calculation",
        "calculation_scope": "core_only",
        "auditor_approval_required": True,
        "execution_authorized": False,
        "risk_limits_version": limits["version"],
        "run_type": run_type,
        "equity_usd": float(equity),
        "input_exposure": None if exposure is None else float(exposure),
        "risk_mode": mode,
        "target_scale": float(factor),
        "core_targets_usd": None,
        "requested_exposure_usd": None,
        "achieved_exposure_usd": None,
        "shortfall_exposure_usd": None,
        "cash_required_usd": None,
    }
    if mode == "kill":
        # Core zeros only: not a claim to flatten any satellite positions.
        result.update({
            "core_targets_usd": {symbol: 0.0 for symbol in limits["core"]["instruments"]},
            "requested_exposure_usd": 0.0,
            "achieved_exposure_usd": 0.0,
            "shortfall_exposure_usd": 0.0,
            "cash_required_usd": 0.0,
        })
    elif exposure is not None:
        core = limits["core"]
        if run_type == "morning_reduce":
            symbols = core["intraday_keep"]
        else:
            symbols = (core["overnight_build_order"] if tqqq_tradable
                       else core["fallback_if_tqqq_untradable"])
        ordinary = _targets(equity, exposure, symbols, limits)
        result["core_targets_usd"] = {
            symbol: float(amount * factor)
            for symbol, amount in ordinary.pop("core_targets_usd").items()
        }
        result.update({key: float(amount * factor) for key, amount in ordinary.items()})
    return result


def compute_signals(bars, as_of, limits):
    """Return market-only, pre-audit exposure multiples from completed QQQ bars."""
    as_of = _session_date(as_of)
    calendar = limits["competition_calendar"]
    first = _session_date(calendar["first_possible_session"])
    final = _session_date(calendar["final_session"])
    if not first <= as_of <= final or not _is_session(as_of, calendar):
        raise ValueError("as_of must be a competition trading session")
    closes, last_session = _completed_closes(bars, as_of, limits)
    core = limits["core"]
    fast_days = core["trend_switch"]["fast_sma_days"]
    slow_days = core["trend_switch"]["slow_sma_days"]
    fast = sum(closes[-fast_days:]) / fast_days
    slow = sum(closes[-slow_days:]) / slow_days
    trend_on = fast > slow
    gain = closes[-1] / closes[-2] - 1
    skip = gain > Decimal(str(core["skip_intraday_after_prior_day_gain"]))
    overnight_exposure = Decimal(str(core["overnight_target_exposure"])) if trend_on else Decimal(0)
    intraday_exposure = (
        Decimal(str(core["intraday_target_exposure"])) if trend_on and not skip else Decimal(0)
    )
    # No build on the final session is not an instruction to liquidate.
    evening = None if as_of == final else float(overnight_exposure)
    return {
        "target_basis": "research_only_pre_audit",
        "auditor_approval_required": True,
        "risk_limits_version": limits["version"],
        "as_of_date_et": as_of.isoformat(),
        "last_completed_session": last_session.isoformat(),
        "fast_sma_days": fast_days,
        "slow_sma_days": slow_days,
        "sma_fast": float(fast),
        "sma_slow": float(slow),
        "trend_on": trend_on,
        "prior_day_gain": float(gain),
        "skip_intraday": skip,
        "evening_build": evening,
        "evening_build_skip_reason": "final_session_no_build" if as_of == final else None,
        "morning_reduce": float(intraday_exposure),
    }


def main():
    parser = argparse.ArgumentParser(description="Compute QQQ research exposures and optional offline core risk math; never approve or place orders.")
    parser.add_argument("--bars", type=Path, required=True, help="Forward-adjusted QQQ daily bars: JSON array or moomoo data.kline_list response")
    parser.add_argument("--equity", help="Optional caller-supplied equity for offline core-only risk math; not an account observation or approval")
    parser.add_argument("--as-of", required=True, help="Run date in America/New_York, YYYY-MM-DD; that day's bar is excluded")
    parser.add_argument("--run-type", required=True, choices=RUN_TYPES)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--tqqq-untradable", action="store_true", help="Requires --equity; use the configured fallback without testing tradability")
    args = parser.parse_args()
    if args.tqqq_untradable and args.equity is None:
        parser.error("--tqqq-untradable requires --equity for offline core risk math")
    try:
        with args.bars.open(encoding="utf-8") as stream:
            payload = json.load(stream, parse_float=Decimal)
        if isinstance(payload, dict):
            if payload.get("ret_code") != 0:
                raise ValueError("Expected a successful moomoo K-line response")
            bars = payload["data"]["kline_list"]
        else:
            bars = payload
        limits = load_limits(args.config)
        result = compute_signals(bars, args.as_of, limits)
        result["run_type"] = args.run_type
        result["core_target_exposure"] = result[args.run_type]
        if args.equity is not None:
            result["core_risk_calculation"] = compute_core_targets(
                result["core_target_exposure"], args.equity, args.run_type, limits,
                tqqq_tradable=not args.tqqq_untradable,
            )
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
