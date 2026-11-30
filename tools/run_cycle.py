#!/usr/bin/env python3
"""Desktop orchestrator: runs one trading cycle by calling the three cloud agents one after another.

Why this exists: the cloud Coordinator agent stalled on roughly half of its runs with
"Model returned no usable text or tool calls" right after a child replied (reports 013 and 015).
The three specialist agents (researcher, risk auditor, executor) each work reliably as standalone
cloud sessions, so the hand-offs between them are done here in code instead of by a fourth model.

Risk targets come from risk_limits.yaml. The agents propose; this script re-computes the
researcher's exposure and the auditor's dollar targets and refuses to trade if they disagree.

    python3 tools/run_cycle.py morning_reduce
    python3 tools/run_cycle.py evening_build
    python3 tools/run_cycle.py risk_check
    python3 tools/run_cycle.py daily_report
    python3 tools/run_cycle.py evening_build --no-execute     # research + audit only
    python3 tools/run_cycle.py morning_reduce --ignore-clock  # manual run outside the scheduled window
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")
IDENTITY = "idn_967d26fac17269791757a810"
TEMPLATES = {
    "researcher": "tmpl_8f7fcb9f8a5dcb66f5ed39f4",
    "auditor": "tmpl_2926c2a70e0c237f830318f2",
    "executor": "tmpl_e2a6d7cd572743c35a9df9d3",
}
TIMEOUTS = {"researcher": 150, "auditor": 240, "executor": 480}
TARGET_TOLERANCE_USD = 100.0
VERIFY_PRICE_DRIFT = 0.01
RUN_TYPES = ("morning_reduce", "evening_build", "risk_check", "daily_report")
# Scheduled windows in ET; a run outside its window is refused unless --ignore-clock is given.
WINDOWS = {"morning_reduce": ("09:31", "15:25"), "evening_build": ("15:30", "15:57"),
           "risk_check": ("09:31", "15:59"), "daily_report": ("16:00", "23:59")}
LINE = re.compile(r"^[\s>*`-]*([A-Za-z_][A-Za-z0-9_]*)[*`]*\s*[:=][\s*`]*(.*?)[\s*`]*$")


class Abort(Exception):
    """Stop the cycle without trading; the message is logged."""


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def load_limits() -> dict:
    return yaml.safe_load((ROOT / "risk_limits.yaml").read_text())


def parse_lines(text: str) -> dict:
    out = {}
    for raw in text.splitlines():
        m = LINE.match(raw)
        if m:
            out.setdefault(m.group(1).lower(), m.group(2).strip().strip('"').strip("'"))
    return out


def number(value, name: str) -> float:
    try:
        result = float(str(value).replace(",", "").replace("$", "").split()[0])
    except (TypeError, ValueError, IndexError):
        raise Abort(f"{name} is not a number: {value!r}")
    if not math.isfinite(result):  # NaN would make every "abs(a - b) > tolerance" check pass silently
        raise Abort(f"{name} is not a finite number: {value!r}")
    return result


POSITION = re.compile(r"([A-Z][A-Z0-9.]*)\s+([\d,.]+)\s*sh\w*\s+([\d,.]+)\s*usd", re.I)


def position_values(text) -> dict:
    """'QQQ 62 sh 37975 usd; TQQQ 727 sh 30134.15 usd' -> {'QQQ': 37975.0, 'TQQQ': 30134.15}. 'none' -> {}."""
    if text is None or not text.strip():
        raise Abort("auditor positions missing")
    text = text.strip()
    if text.lower() in ("none", "[]"):
        return {}
    found, seen = {}, set()
    for part in text.split(";"):
        m = POSITION.fullmatch(part.strip())
        if not m:
            raise Abort(f"cannot read the auditor's positions line: {text!r}")
        symbol = m.group(1).upper().removeprefix("US.")
        qty, value = number(m.group(2), "position quantity"), number(m.group(3), "position value")
        if symbol in seen or (qty == 0 and value != 0) or (qty > 0 and value <= 0):
            raise Abort(f"invalid or duplicate position: {part!r}")
        seen.add(symbol)
        if qty > 0:
            found[symbol] = value
    return found


def position_differences(targets: dict, held: dict, limits: dict) -> dict:
    differences = {}
    for sym in sorted(set(targets) | set(held)):
        target, value = targets.get(sym, 0), held.get(sym, 0)
        tolerance = float(limits["core"]["rebalance_tolerance_usd"]) + VERIFY_PRICE_DRIFT * target if target else 0
        if abs(value - target) > tolerance + 1e-8:
            differences[sym] = {"target_usd": target, "held_usd": value, "difference_usd": round(value - target, 2),
                                "tolerance_usd": tolerance}
    return differences


def previous_session(day: str, limits: dict) -> str:
    date = dt.date.fromisoformat(day) - dt.timedelta(days=1)
    holidays = limits["competition_calendar"].get("market_holidays", [])
    while date.weekday() >= 5 or date.isoformat() in holidays:
        date -= dt.timedelta(days=1)
    return date.isoformat()


def pinned_trend(day: str, limits: dict) -> bool:
    pinned = limits["core"]["trend_switch"].get("pinned")
    if not isinstance(pinned, dict):
        raise Abort("pinned trend missing")
    if not isinstance(pinned.get("trend_on"), bool):
        raise Abort("pinned trend_on must be true or false")
    try:
        expiry = dt.date.fromisoformat(pinned.get("valid_through"))
    except (TypeError, ValueError):
        raise Abort("pinned valid_through must be an ISO date")
    if dt.date.fromisoformat(day) > expiry:
        raise Abort(f"pinned trend expired after {expiry}")
    return pinned["trend_on"]


def verify_execution(record: dict, limits: dict) -> None:
    verification = {"status": "UNAVAILABLE", "positions": None, "equity": None, "differences": {}}
    record["verification"] = verification
    try:
        res = ask("auditor", "Run type: risk_check.", record, retry=True, key="verification_auditor")
        a = parse_lines(res["text"])
        if a.get("verdict", "").upper().strip("*. ") not in ("APPROVE", "APPROVE_REDUCED", "FLATTEN"):
            raise Abort(f"verification auditor verdict: {a.get('verdict')!r}")
        equity = number(a.get("equity"), "verification equity")
        held = position_values(a.get("positions"))
        differences = position_differences(record["targets_usd"], held, limits)
        verification.update(status="MISMATCH" if differences else "MATCH", positions=a["positions"],
                            equity=equity, differences=differences)
        if differences and record["outcome"] in ("EXECUTED", "HOLD"):
            record["outcome_before_verification"] = record["outcome"]
            record.update(outcome="EXECUTION_MISMATCH", reason="post-execution positions differ: " + ", ".join(differences))
    except (Abort, subprocess.TimeoutExpired, OSError) as exc:
        verification["reason"] = str(exc)


def cloud_session(role: str, message: str) -> dict:
    """Run one standalone cloud session and return {'text', 'session_id', 'stop_reason', 'error'}."""
    cmd = [sys.executable, str(ROOT / "tools" / "qca.py"), "session", "run", "--template", TEMPLATES[role],
           "--identity", IDENTITY, "--message", message, "--timeout", str(TIMEOUTS[role]), "--poll-interval", "3"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUTS[role] + 90)
    result = {"text": "", "session_id": None, "stop_reason": None, "error": None, "retries_seen": 0}
    for line in proc.stdout.splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") == "session.error":
            result["retries_seen"] += 1
        if "session_id" in obj and result["session_id"] is None:
            result["session_id"] = obj["session_id"]
        if "text" in obj:
            result.update(text=obj.get("text") or "", stop_reason=obj.get("stop_reason"), error=obj.get("error"))
        elif "error" in obj and "type" not in obj:
            result["error"] = obj["error"]
    if proc.returncode != 0 and not result["error"]:
        result["error"] = f"qca exited {proc.returncode}"
    return result


def ask(role: str, message: str, record: dict, retry: bool, key: str | None = None) -> dict:
    """Call an agent; retry once in a fresh session if it failed and retrying is safe (read-only roles)."""
    attempts = []
    record[key or role] = {"message": message, "attempts": attempts}
    for attempt in (1, 2):
        started = now_et().isoformat()
        try:
            res = cloud_session(role, message)
        except (subprocess.TimeoutExpired, OSError) as exc:
            attempts.append({"started_et": started, "text": "", "error": str(exc), "session_id": None,
                             "stop_reason": None, "retries_seen": 0})
            raise
        attempts.append({k: res[k] for k in ("session_id", "stop_reason", "error", "retries_seen")} |
                        {"text": res["text"], "started_et": started})
        if not res["error"] and res["text"].strip():
            return res
        if not retry:
            break
    raise Abort(f"{role} session failed: {attempts[-1]['error'] or 'no text'}")


def expected_exposure(run_type: str, gain: float, session_date: str, limits: dict):
    core = limits["core"]
    trend_on = pinned_trend(session_date, limits)
    if run_type == "evening_build":
        if session_date == limits["competition_calendar"]["final_session"]:
            return None
        return float(core["overnight_target_exposure"]) if trend_on else 0.0
    skip = gain > float(core["skip_intraday_after_prior_day_gain"])
    return 0.0 if (skip or not trend_on) else float(core["intraday_target_exposure"])


def dollar_targets(run_type: str, exposure: float, equity: float, limits: dict) -> tuple[dict, str]:
    """The same arithmetic the auditor prompt describes, done in code. Returns (targets, risk_mode)."""
    risk = limits["risk"]
    cap = float(limits["self_limits"]["max_single_ticker_buy_usd"])
    if equity <= float(risk["kill_equity_usd"]):
        return {"QQQ": 0.0, "TQQQ": 0.0}, "kill"
    equivalent = exposure * equity
    qqq = min(equivalent, cap)
    tqqq = (equivalent - qqq) / float(limits["core"]["instruments"]["TQQQ"]) if run_type == "evening_build" else 0.0
    mode = "normal"
    if equity <= float(risk["derisk_equity_usd"]):
        factor = float(risk["reduction_factor"])
        qqq, tqqq, mode = qqq * factor, tqqq * factor, "derisk"
    if qqq + tqqq > equity:
        raise Abort("targets would need borrowing")
    return {"QQQ": round(qqq, 2), "TQQQ": round(tqqq, 2)}, mode


def check_clock(run_type: str, limits: dict, ignore: bool) -> str:
    t = now_et()
    day = t.date().isoformat()
    cal = limits["competition_calendar"]
    if t.weekday() >= 5:
        raise Abort("weekend")
    if day in cal.get("market_holidays", []):
        raise Abort("market holiday")
    if day > cal["final_session"]:
        raise Abort("competition is over")
    if day < cal.get("first_possible_session", day):
        raise Abort("competition has not started")
    if run_type == "evening_build" and day == cal["final_session"]:
        raise Abort("no evening build on the final session")
    lo, hi = WINDOWS[run_type]
    early = cal.get("early_close", {}).get(day)
    if early and run_type in ("morning_reduce", "risk_check") and hi > early:
        hi = early
    hhmm = t.strftime("%H:%M")
    if not ignore and not (lo <= hhmm <= hi):
        raise Abort(f"outside the {run_type} window {lo}-{hi} ET (now {hhmm}); use --ignore-clock for a manual run")
    return day


def already_done(run_type: str) -> bool:
    """True if today's cycle of this type already finished successfully (the schedule fires a retry slot)."""
    log = ROOT / "logs" / "decision_log.jsonl"
    if not log.exists():
        return False
    cycle_id = f"{now_et().date().isoformat()}/{run_type}"
    for line in reversed(log.read_text().splitlines()):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("cycle_id") != cycle_id or not row.get("orchestrator"):
            continue
        if row.get("outcome") not in ("EXECUTED", "HOLD", "REPORTED"):
            return False
        verification = row.get("verification")
        if verification is not None:
            return verification.get("status") == "MATCH"
        return not (row.get("outcome") == "EXECUTED" or row.get("executor") or row.get("execution"))
    return False


def auto_run_type():
    """Map the current New York time to the cycle that is due. launchd fires a few minutes around each slot."""
    hhmm = now_et().strftime("%H:%M")
    if "09:33" <= hhmm <= "09:50":
        return "morning_reduce"
    if "15:38" <= hhmm <= "15:52":
        return "evening_build"
    if "16:10" <= hhmm <= "16:40":
        return "daily_report"
    if "10:00" <= hhmm <= "15:10" and hhmm[3:] <= "10":
        return "risk_check"
    return None


def run(run_type: str, execute: bool, ignore_clock: bool) -> dict:
    limits = load_limits()
    started = now_et()
    record = {"run_type": run_type, "started_et": started.isoformat(timespec="seconds"),
              "risk_limits_version": limits["version"], "orchestrator": "desktop tools/run_cycle.py",
              "outcome": None, "reason": None}
    try:
        day = check_clock(run_type, limits, ignore_clock)
        record["cycle_id"] = f"{day}/{run_type}"
        research_lines = ""
        exposure = None
        if run_type in ("morning_reduce", "evening_build"):
            pinned_trend(day, limits)
            res = ask("researcher", f"Run type: {run_type}. Reply with the lines your prompt defines.", record, retry=True)
            r = parse_lines(res["text"])
            record["research"] = r
            if r.get("data_problems", "none").lower() not in ("none", "[]", ""):
                raise Abort(f"researcher reported data problems: {r.get('data_problems')}")
            if r.get("session_date") != day:
                raise Abort(f"researcher session_date {r.get('session_date')!r} is not today {day}")
            last_day = previous_session(day, limits)
            prev_day = previous_session(last_day, limits)
            if r.get("last_close_date") != last_day or r.get("previous_close_date") != prev_day:
                raise Abort(f"close dates do not match: calendar expects {last_day} and {prev_day}")
            last, prev = number(r.get("last_close"), "last_close"), number(r.get("previous_close"), "previous_close")
            if last <= 0 or prev <= 0:
                raise Abort("research closes must be positive")
            gain = last / prev - 1
            if abs(gain - number(r.get("prior_day_gain"), "prior_day_gain")) > 0.0005:
                raise Abort("researcher prior_day_gain does not match its own closes")
            exposure = expected_exposure(run_type, gain, day, limits)
            if exposure is None:
                raise Abort("no evening build on the final session")
            if abs(exposure - number(r.get("core_target_exposure"), "core_target_exposure")) > 1e-6:
                raise Abort(f"researcher exposure {r.get('core_target_exposure')} differs from the rule ({exposure})")
            record.update(prior_day_gain=round(gain, 6), exposure=exposure)
            research_lines = "\n".join(f"{k}: {v}" for k, v in r.items())

        message = f"Run type: {run_type}." + (f"\n{research_lines}" if research_lines else "")
        res = ask("auditor", message, record, retry=True)
        a = parse_lines(res["text"])
        record["audit"] = a
        verdict = (a.get("verdict") or "").upper().strip("*. ")
        equity = number(a.get("equity"), "auditor equity")
        record.update(verdict=verdict, equity=equity, risk_mode_reported=a.get("risk_mode"))

        if run_type == "daily_report":
            record.update(outcome="REPORTED", reason="daily report")
            return record

        approving = ("APPROVE", "APPROVE_REDUCED", "FLATTEN")
        if (equity <= float(limits["risk"]["kill_equity_usd"])) != (verdict == "FLATTEN") and verdict in approving:
            raise Abort("FLATTEN verdict must agree with the kill equity level")
        held = position_values(a.get("positions"))
        targets = None
        if run_type == "risk_check":
            risk = limits["risk"]
            mode = ("kill" if equity <= float(risk["kill_equity_usd"])
                    else "derisk" if equity <= float(risk["derisk_equity_usd"]) else "normal")
            record["risk_mode"] = mode
            # The auditor's verdict gates everything, including a flat account and a code-level kill:
            # a REJECT (for example account_mismatch) means we do not know what we would be trading.
            if verdict not in approving:
                raise Abort(f"auditor verdict {verdict!r} on a risk check: {a.get('reason')}")
            if mode == "normal":
                record.update(outcome="HOLD", reason="equity above both risk levels")
                return record
            if not held:
                record.update(outcome="HOLD", reason=f"{mode} applies but the account is flat")
                return record
            if mode == "kill":
                targets = {sym: 0.0 for sym in sorted(set(held) | {"QQQ", "TQQQ"})}
            else:
                # Standard target for what is held now: overnight if TQQQ is held, otherwise intraday; halved once.
                core = limits["core"]
                basis = ("evening_build", float(core["overnight_target_exposure"])) if held.get("TQQQ", 0) > 0 \
                    else ("morning_reduce", float(core["intraday_target_exposure"]))
                maxes, _ = dollar_targets(basis[0], basis[1], equity, limits)
                tolerance = float(core["rebalance_tolerance_usd"])
                over = {sym for sym, value in held.items() if value > maxes.get(sym, 0.0) + tolerance}
                if not over:
                    record.update(outcome="HOLD", reason="derisk applies and no position is above its halved target")
                    return record
                for sym, mine in maxes.items():  # the auditor must agree with the reduction we are about to order
                    theirs = a.get(f"target_{sym.lower()}_usd")
                    if theirs is None and mine > 0:
                        raise Abort(f"auditor gave no reduced target for {sym}; code computed {mine}")
                    if theirs is not None and abs(number(theirs, f"auditor target {sym}") - mine) > TARGET_TOLERANCE_USD:
                        raise Abort(f"auditor target for {sym} ({theirs}) differs from code ({mine})")
                # Sell-only: a risk check never raises a position, so cap each target at what is held.
                targets = {sym: round(min(maxes.get(sym, 0.0), held.get(sym, 0.0)), 2) for sym in sorted(set(maxes) | set(held))}
        else:
            targets, mode = dollar_targets(run_type, exposure, equity, limits)
            record["risk_mode"] = mode
            targets.update({sym: 0.0 for sym in sorted(held) if sym not in targets})
            if verdict not in approving:
                raise Abort(f"auditor verdict {verdict!r}: {a.get('reason')}")
            for sym, mine in targets.items():
                theirs = a.get(f"target_{sym.lower()}_usd")
                if theirs is None:
                    if mine > 0:
                        raise Abort(f"auditor gave no target for {sym}; code computed {mine}")
                    continue
                if abs(number(theirs, f"auditor target {sym}") - mine) > TARGET_TOLERANCE_USD:
                    raise Abort(f"auditor target for {sym} ({theirs}) differs from code ({mine})")
        record["targets_usd"] = targets
        record["zeroed_positions_usd"] = {sym: value for sym, value in held.items() if targets.get(sym) == 0}
        band = float(limits["core"]["rebalance_tolerance_usd"])
        record["planned_changes_usd"] = {sym: round(target - held.get(sym, 0), 2) for sym, target in targets.items()
                                         if abs(target - held.get(sym, 0)) > (band if target else 0)}

        if not execute:
            record.update(outcome="DRY_RUN", reason="--no-execute")
            return record
        # The successful read's start bounds approval age conservatively, including its network time.
        approval_started = dt.datetime.fromisoformat(record["auditor"]["attempts"][-1]["started_et"])
        age = (now_et() - approval_started).total_seconds()
        record.update(approval_started_et=approval_started.isoformat(), approval_age_seconds=age)
        if not 0 <= age <= float(limits["execution"]["approval_valid_minutes"]) * 60:
            raise Abort(f"auditor approval age {age:.1f}s is outside the valid window")
        lines = ([f"cycle_id: {record['cycle_id']}",
                  "Risk auditor approval for this cycle, copied unchanged from the auditor's reply and re-checked in code:",
                  f"verdict: {'FLATTEN' if mode == 'kill' else verdict}", f"reason: {a.get('reason', 'within_limits')}",
                  f"risk_mode: {mode}", f"equity: {equity}"]
                 + [f"target_{s}_usd: {v:.2f}" for s, v in targets.items()])
        try:
            res = ask("executor", "\n".join(lines), record, retry=False)
        except (Abort, subprocess.TimeoutExpired, OSError) as exc:
            error = f"local timeout: {exc}" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
            record.update(outcome="EXECUTION_UNKNOWN", reason=f"orders may or may not have been sent: {error}")
            verify_execution(record, limits)
            return record
        record["execution_text"] = res["text"]
        e = parse_lines(res["text"])
        record["execution"] = {k: e[k] for k in ("batch_status", "cash_after", "equity_after", "positions_after") if k in e}
        record["orders"] = [ln.strip() for ln in res["text"].splitlines() if ln.strip().lower().lstrip("-* `").startswith("order:")]
        status = (e.get("batch_status") or "").upper().strip("*. ")
        if status == "COMPLETE" or (record["orders"] and not status):
            record.update(outcome="EXECUTED", reason=status or "order lines reported, no batch_status")
        elif status == "NOTHING_TO_DO":
            record.update(outcome="HOLD", reason="positions already at target")
        elif status:
            record.update(outcome="EXECUTION_INCOMPLETE", reason=status)
        else:
            record.update(outcome="EXECUTOR_DECLINED", reason=res["text"].strip()[:300])
        verify_execution(record, limits)
        return record
    except Abort as exc:
        record.update(outcome="NO_TRADE", reason=str(exc))
        return record
    except subprocess.TimeoutExpired as exc:
        record.update(outcome="NO_TRADE", reason=f"local timeout waiting for a cloud session: {exc}")
        return record
    finally:
        record["finished_et"] = now_et().isoformat(timespec="seconds")
        record["seconds"] = round((now_et() - started).total_seconds(), 1)


def persist(record: dict) -> Path:
    logs = ROOT / "logs"
    (logs / "cycles").mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.fromisoformat(record["started_et"]).strftime("%Y%m%d_%H%M%S")
    path = logs / "cycles" / f"{stamp}_{record['run_type']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1))
    summary = {k: record.get(k) for k in ("cycle_id", "run_type", "started_et", "finished_et", "seconds", "outcome", "reason",
                                         "verdict", "equity", "risk_mode", "prior_day_gain", "exposure", "targets_usd",
                                         "orders", "execution", "risk_limits_version", "orchestrator", "verification",
                                         "outcome_before_verification", "zeroed_positions_usd", "planned_changes_usd",
                                         "approval_started_et", "approval_age_seconds")}
    summary["rule_id"] = record["run_type"]
    summary["ts_et"] = record["finished_et"]
    summary["detail_file"] = str(path.relative_to(ROOT))
    with (logs / "decision_log.jsonl").open("a") as fh:
        fh.write(json.dumps(summary, ensure_ascii=False) + "\n")
    if record.get("equity") is not None:
        state_path = logs / "state.json"
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        equity = record["equity"]
        after = (record.get("execution") or {}).get("equity_after")
        try:
            equity = float(str(after).replace(",", "")) if after else equity
        except ValueError:
            pass
        verified = (record.get("verification") or {}).get("equity")
        if verified is not None:
            equity = verified
        state.update(equity=equity, equity_as_of_et=record["finished_et"], last_cycle=record.get("cycle_id"),
                     last_outcome=record["outcome"])
        state_path.write_text(json.dumps(state, indent=2) + "\n")
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_type", choices=RUN_TYPES + ("auto",),
                    help="'auto' picks the run type from the current New York time (used by the launchd schedule)")
    ap.add_argument("--no-execute", action="store_true", help="research and audit only; never call the executor")
    ap.add_argument("--ignore-clock", action="store_true", help="allow a manual run outside the scheduled window")
    args = ap.parse_args()
    auto = args.run_type == "auto"
    if auto:
        args.run_type = auto_run_type()
        if args.run_type is None:
            print(json.dumps({"outcome": "SKIPPED", "reason": "no cycle is scheduled at this New York time"}))
            return 0
        try:
            check_clock(args.run_type, load_limits(), ignore=False)
        except Abort as exc:  # weekend, holiday, competition over, half-day close: skip quietly, nothing to log
            print(json.dumps({"outcome": "SKIPPED", "run_type": args.run_type, "reason": str(exc)}))
            return 0
        if args.run_type != "risk_check" and already_done(args.run_type):
            print(json.dumps({"outcome": "SKIPPED", "run_type": args.run_type, "reason": "this cycle already completed today"}))
            return 0
    (ROOT / "logs").mkdir(exist_ok=True)
    with (ROOT / "logs" / ".cycle.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"outcome": "NO_TRADE", "reason": "another cycle is already running"}))
            return 2
        if auto and args.run_type != "risk_check" and already_done(args.run_type):
            print(json.dumps({"outcome": "SKIPPED", "run_type": args.run_type, "reason": "this cycle already completed today"}))
            return 0
        record = run(args.run_type, execute=not args.no_execute, ignore_clock=args.ignore_clock)
        path = persist(record)
    try:  # refresh the status page; never let a display problem affect a trading cycle
        subprocess.run([sys.executable, str(ROOT / "tools" / "build_dashboard.py")], capture_output=True, timeout=60)
    except Exception:
        pass
    print(json.dumps({k: record.get(k) for k in ("cycle_id", "outcome", "reason", "verdict", "equity", "risk_mode",
                                                 "targets_usd", "orders", "execution", "verification", "seconds")} | {"detail_file": str(path)},
                     ensure_ascii=False, indent=1))
    return 0 if record["outcome"] in ("EXECUTED", "HOLD", "DRY_RUN", "REPORTED") else 1


if __name__ == "__main__":
    raise SystemExit(main())
