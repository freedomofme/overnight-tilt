import copy
import datetime as dt
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from contextlib import redirect_stdout
import tempfile
import unittest
from unittest.mock import patch

from tools import run_cycle as cycle


PROJECT = Path(__file__).resolve().parents[1]
FIXED_NOW = dt.datetime(2026, 11, 20, 10, 5, tzinfo=cycle.ET)
FORBIDDEN_IO = (
    "subprocess.run", "subprocess.Popen", "subprocess.check_call",
    "subprocess.check_output", "os.system", "os.popen",
    "socket.create_connection", "socket.socket.connect", "socket.socket.connect_ex",
    "urllib.request.urlopen", "urllib.request.OpenerDirector.open",
    "http.client.HTTPConnection.connect", "http.client.HTTPSConnection.connect",
)


def reply(text="", *, error=None, stop_reason=None):
    return {"text": text, "session_id": "sess_fixture", "stop_reason": stop_reason,
            "error": error, "retries_seen": 0}


def plain_lines(fields):
    return "\n".join(f"{key}: {value}" for key, value in fields.items())


class FakeCloud:
    """Finite role-ordered replies, not a cloud client or an order transport."""
    def __init__(self, case):
        self.case = case
        self.steps = []
        self.calls = []

    def expect(self, role, result, *, optional=False):
        self.steps.append((role, result, optional))
        return self

    def __call__(self, role, message):
        self.calls.append((role, message))
        self.case.assertTrue(self.steps, f"Unexpected fake session: {role}")
        expected_role, result, _ = self.steps.pop(0)
        self.case.assertEqual(role, expected_role)
        if isinstance(result, Exception):
            raise result
        if callable(result):
            result = result()
        return copy.deepcopy(result)

    def done(self):
        self.case.assertEqual([step for step in self.steps if not step[2]], [],
                              "All required scripted sessions must be consumed")
        self.steps.clear()


class CycleCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="run-cycle-contract-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.limits_text = (PROJECT / "risk_limits.yaml").read_text()
        (self.root / "risk_limits.yaml").write_text(self.limits_text)
        self.patch_object(cycle, "ROOT", self.root)
        self.clock = self.patch_object(cycle, "now_et", return_value=FIXED_NOW)
        for target in FORBIDDEN_IO:
            guard = patch(target, side_effect=AssertionError("Subprocess/network forbidden in offline tests"))
            guard.start()
            self.addCleanup(guard.stop)
        self.fake = FakeCloud(self)
        self.patch_object(cycle, "cloud_session", side_effect=self.fake)
        self.limits = cycle.load_limits()

    def patch_object(self, obj, name, *args, **kwargs):
        guard = patch.object(obj, name, *args, **kwargs)
        value = guard.start()
        self.addCleanup(guard.stop)
        return value

    def at(self, day="2026-11-20", time="10:05:00"):
        self.clock.return_value = dt.datetime.fromisoformat(f"{day}T{time}").replace(tzinfo=cycle.ET)

    def researcher(self, run_type="morning_reduce", **changes):
        fields = {"run_type": run_type, "session_date": "2026-11-20",
                  "quote_ts_ms": 1795187100000, "last_close": 100,
                  "last_close_date": "2026-11-19", "previous_close": 100,
                  "previous_close_date": "2026-11-18", "prior_day_gain": 0,
                  "trend_on": "true", "skip_intraday": "false",
                  "core_target_exposure": 1.3 if run_type == "evening_build" else 0.4,
                  "data_problems": "none"}
        fields.update(changes)
        return reply(plain_lines(fields))

    def auditor(self, **changes):
        fields = {"verdict": "APPROVE", "reason": "within_limits", "equity": 100000,
                  "cash": 60000, "positions": "QQQ 60 sh 39000 usd",
                  "risk_mode": "normal", "target_QQQ_usd": 39000, "target_TQQQ_usd": 0}
        fields.update(changes)
        return reply(plain_lines(fields))

    def executor(self, status="COMPLETE"):
        # Deliberately synthetic observations; no real account/order identifiers.
        return reply(plain_lines({"batch_status": status, "cash_after": "60,999.01",
                                  "equity_after": "99,999.01", "positions_after": "QQQ 60"})
                     + "\norder: US.QQQ BUY qty=1 limit=100 status=FILLED filled_qty=1 "
                       "fill_price=100 order_id=fixture_order bid=99 ask=100 quote_ts_ms=1795187100000")

    def verify_read(self, positions="QQQ 60 sh 39000 usd", equity=99990, verdict="APPROVE"):
        """The post-trade 'Run type: risk_check.' read of the account."""
        return reply(plain_lines({"run_type": "risk_check", "verdict": verdict, "reason": "within_limits",
                                  "equity": equity, "cash": 60000, "positions": positions, "risk_mode": "normal"}))

    def handoff(self):
        return cycle.parse_lines(next(message for role, message in self.fake.calls if role == "executor"))

    def run_script(self, run_type, *steps, execute=True, optional_roles=(), time=None, day="2026-11-20"):
        slot = {"morning_reduce": "09:35:00", "evening_build": "15:40:00",
                "risk_check": "10:05:00", "daily_report": "16:20:00"}[run_type]
        self.at(day=day, time=time or slot)
        for role, response in steps:
            # Unused downstream replies must not mask a repaired execution guard.
            self.fake.expect(role, response, optional=role in optional_roles)
        record = cycle.run(run_type, execute=execute, ignore_clock=False)
        self.fake.done()
        self.assertEqual(record["cycle_id"], f"{day}/{run_type}")
        self.assertEqual(record["started_et"], record["finished_et"])
        self.assertEqual(record["seconds"], 0.0)
        self.assertEqual(record["risk_limits_version"], self.limits["version"])
        self.assertFalse((self.root / "logs").exists(), "run() itself must not persist")
        return record

    def seed_ledger(self, rows=(), prefix=""):
        logs = self.root / "logs"
        logs.mkdir(exist_ok=True)
        (logs / "decision_log.jsonl").write_text(prefix + "".join(json.dumps(row) + "\n" for row in rows))

    def assert_no_trade(self, record, reason):
        self.assertEqual(record["outcome"], "NO_TRADE")
        self.assertIn(reason, record["reason"])
        self.assertNotIn("executor", [role for role, _ in self.fake.calls])


class ParsingTests(CycleCase):
    def test_positions_fail_closed_on_missing_partial_duplicate_or_negative_data(self):
        for text in (None, "", "QQQ 62 sh 39000 usd; AAPL unknown", "QQQ 1 sh 100 usd; QQQ 2 sh 200 usd",
                     "QQQ -1 sh 100 usd", "QQQ 0 sh 100 usd", "QQQ 1 sh -100 usd"):
            with self.subTest(text=text), self.assertRaises(cycle.Abort):
                cycle.position_values(text)
        self.assertEqual(cycle.position_values("US.QQQ 62 sh 39000 usd; TQQQ 0 sh 0 usd"), {"QQQ": 39000})

    def test_clean_lines_case_equals_and_quoted_values(self):
        self.assertEqual(cycle.parse_lines("VERDICT: APPROVE\nequity = $100,000\nreason: 'within_limits'"),
                         {"verdict": "APPROVE", "equity": "$100,000", "reason": "within_limits"})

    def test_surrounding_prose_is_ignored(self):
        self.assertEqual(cycle.parse_lines("Here is the result.\nverdict: APPROVE\nAll checks passed."),
                         {"verdict": "APPROVE"})

    def test_bold_keys_values_and_bullets(self):
        self.assertEqual(cycle.parse_lines("- **verdict**: **APPROVE**\n> **equity**: **100000**"),
                         {"verdict": "APPROVE", "equity": "100000"})

    def test_bold_key_including_colon_and_bold_value(self):
        self.assertEqual(cycle.parse_lines("**equity:** **100000**"), {"equity": "100000"})

    def test_backticks_and_code_fence(self):
        self.assertEqual(cycle.parse_lines("```text\n`verdict`: `APPROVE`\n`equity: 100000`\n```"),
                         {"verdict": "APPROVE", "equity": "100000"})

    def test_first_duplicate_wins_and_empty_input(self):
        self.assertEqual(cycle.parse_lines("verdict: REJECT\nverdict: APPROVE"), {"verdict": "REJECT"})
        self.assertEqual(cycle.parse_lines(""), {})

    def test_number_currency_commas_units_and_invalid_values(self):
        for raw in ("$100,000.25", "100000.25 USD", 100000.25):
            with self.subTest(raw=raw):
                self.assertEqual(cycle.number(raw, "equity"), 100000.25)
        for raw in (None, "", "not-a-number", [], True):
            with self.subTest(raw=raw), self.assertRaisesRegex(cycle.Abort, "equity is not a number"):
                cycle.number(raw, "equity")

    def test_number_rejects_nan(self):
        with self.assertRaises(cycle.Abort):
            cycle.number("NaN", "equity")

    def test_number_rejects_positive_infinity(self):
        with self.assertRaises(cycle.Abort):
            cycle.number("Infinity", "equity")

    def test_number_rejects_negative_infinity(self):
        with self.assertRaises(cycle.Abort):
            cycle.number("-Infinity", "equity")


class ExposureAndTargetsTests(CycleCase):
    def test_expected_exposure_all_four_run_types(self):
        for run_type, wanted in (("morning_reduce", 0.4), ("evening_build", 1.3),
                                 ("risk_check", 0.4), ("daily_report", 0.4)):
            with self.subTest(run_type=run_type):
                self.assertEqual(cycle.expected_exposure(run_type, 0, "2026-11-20", self.limits), wanted)

    def test_skip_threshold_is_strictly_greater(self):
        threshold = float(self.limits["core"]["skip_intraday_after_prior_day_gain"])
        for gain, wanted in ((threshold - 1e-9, 0.4), (threshold, 0.4), (threshold + 1e-9, 0)):
            for run_type in ("morning_reduce", "risk_check", "daily_report"):
                with self.subTest(gain=gain, run_type=run_type):
                    self.assertEqual(cycle.expected_exposure(run_type, gain, "2026-11-20", self.limits), wanted)
        self.assertEqual(cycle.expected_exposure("evening_build", threshold + 1, "2026-11-20", self.limits), 1.3)

    def test_final_evening_is_none_not_liquidation(self):
        self.assertIsNone(cycle.expected_exposure("evening_build", 0, "2026-11-27", self.limits))
        self.assertEqual(cycle.expected_exposure("morning_reduce", 0, "2026-11-27", self.limits), 0.4)

    def test_trend_off_all_types(self):
        self.limits["core"]["trend_switch"]["pinned"]["trend_on"] = False
        for run_type in cycle.RUN_TYPES:
            with self.subTest(run_type=run_type):
                self.assertEqual(cycle.expected_exposure(run_type, 0, "2026-11-20", self.limits), 0)
        self.assertIsNone(cycle.expected_exposure("evening_build", 0, "2026-11-27", self.limits))

    def test_targets_at_100000_normal(self):
        for run_type, exposure, wanted in (("morning_reduce", 0.4, {"QQQ": 39000, "TQQQ": 0}),
                                         ("evening_build", 1.3, {"QQQ": 39000, "TQQQ": 30333.33})):
            with self.subTest(run_type=run_type):
                targets, mode = cycle.dollar_targets(run_type, exposure, 100000, self.limits)
                self.assertEqual((targets, mode), (wanted, "normal"))
                self.assertLessEqual(sum(targets.values()), 100000)

    def test_targets_at_95000_halved_once_from_standard(self):
        for run_type, exposure, wanted in (("morning_reduce", 0.4, {"QQQ": 19000, "TQQQ": 0}),
                                         ("evening_build", 1.3, {"QQQ": 19500, "TQQQ": 14083.33})):
            with self.subTest(run_type=run_type):
                first = cycle.dollar_targets(run_type, exposure, 95000, self.limits)
                self.assertEqual(first, (wanted, "derisk"))
                self.assertEqual(cycle.dollar_targets(run_type, exposure, 95000, self.limits), first)
                self.assertLessEqual(sum(first[0].values()), 95000)

    def test_targets_at_92000_kill_precedes_derisk(self):
        for run_type in cycle.RUN_TYPES:
            with self.subTest(run_type=run_type):
                self.assertEqual(cycle.dollar_targets(run_type, 1.3, 92000, self.limits),
                                 ({"QQQ": 0, "TQQQ": 0}, "kill"))

    def test_zero_exposure_targets_and_risk_boundary_recovery(self):
        self.assertEqual(cycle.dollar_targets("evening_build", 0, 100000, self.limits),
                         ({"QQQ": 0, "TQQQ": 0}, "normal"))
        self.assertEqual(cycle.dollar_targets("morning_reduce", 0.4, 95000.01, self.limits)[1], "normal")
        self.assertEqual(cycle.dollar_targets("morning_reduce", 0.4, 92000.01, self.limits)[1], "derisk")

    def test_targets_requiring_borrowing_abort(self):
        with self.assertRaisesRegex(cycle.Abort, "borrowing"):
            cycle.dollar_targets("evening_build", 4, 100000, self.limits)


class ClockAndDedupeTests(CycleCase):
    def test_weekend_even_when_clock_ignored(self):
        for day in ("2026-11-21", "2026-11-22"):
            for ignore in (False, True):
                with self.subTest(day=day, ignore=ignore):
                    self.at(day)
                    with self.assertRaisesRegex(cycle.Abort, "weekend"):
                        cycle.check_clock("risk_check", self.limits, ignore)

    def test_holiday_even_when_clock_ignored(self):
        self.at("2026-11-26")
        for ignore in (False, True):
            with self.subTest(ignore=ignore), self.assertRaisesRegex(cycle.Abort, "market holiday"):
                cycle.check_clock("risk_check", self.limits, ignore)

    def test_postcompetition_even_when_clock_ignored(self):
        self.at("2026-11-30")
        for ignore in (False, True):
            with self.subTest(ignore=ignore), self.assertRaisesRegex(cycle.Abort, "competition is over"):
                cycle.check_clock("risk_check", self.limits, ignore)

    def test_final_evening_refused_even_when_clock_ignored(self):
        self.at("2026-11-27", "15:40:00")
        for ignore in (False, True):
            with self.subTest(ignore=ignore), self.assertRaisesRegex(cycle.Abort, "final session"):
                cycle.check_clock("evening_build", self.limits, ignore)

    def test_early_close_truncates_morning_and_risk_windows(self):
        for run_type in ("morning_reduce", "risk_check"):
            with self.subTest(run_type=run_type):
                self.at("2026-11-27", "13:00:00")
                self.assertEqual(cycle.check_clock(run_type, self.limits, False), "2026-11-27")
                self.at("2026-11-27", "13:01:00")
                with self.assertRaisesRegex(cycle.Abort, "09:31-13:00"):
                    cycle.check_clock(run_type, self.limits, False)
                self.assertEqual(cycle.check_clock(run_type, self.limits, True), "2026-11-27")

    def test_all_regular_window_boundaries(self):
        windows = {"morning_reduce": ("09:31", "15:25"), "evening_build": ("15:30", "15:57"),
                   "risk_check": ("09:31", "15:59"), "daily_report": ("16:00", "23:59")}
        for run_type, (lo, hi) in windows.items():
            for endpoint in (lo, hi):
                with self.subTest(run_type=run_type, endpoint=endpoint):
                    self.at(time=endpoint + ":59")
                    self.assertEqual(cycle.check_clock(run_type, self.limits, False), "2026-11-20")
            self.at(time=lo + ":00")
            self.clock.return_value -= dt.timedelta(minutes=1)
            with self.assertRaises(cycle.Abort):
                cycle.check_clock(run_type, self.limits, False)
            self.assertEqual(cycle.check_clock(run_type, self.limits, True), "2026-11-20")
            if hi != "23:59":
                self.at(time=hi + ":00")
                self.clock.return_value += dt.timedelta(minutes=1)
                with self.assertRaises(cycle.Abort):
                    cycle.check_clock(run_type, self.limits, False)

    def test_precompetition_weekday_is_refused(self):
        self.at("2026-11-18")
        with self.assertRaises(cycle.Abort):
            cycle.check_clock("risk_check", self.limits, False)

    def test_auto_run_type_every_minute_including_all_slot_boundaries(self):
        slots = [(9 * 60 + 33, 9 * 60 + 50, "morning_reduce"),
                 (15 * 60 + 38, 15 * 60 + 52, "evening_build"),
                 (16 * 60 + 10, 16 * 60 + 40, "daily_report")]
        slots += [(hour * 60, hour * 60 + 10, "risk_check") for hour in range(10, 16)]
        for minute in range(24 * 60):
            with self.subTest(time=f"{minute // 60:02}:{minute % 60:02}"):
                self.at(time=f"{minute // 60:02}:{minute % 60:02}:59")
                wanted = next((role for lo, hi, role in slots if lo <= minute <= hi), None)
                self.assertEqual(cycle.auto_run_type(), wanted)

    def test_already_done_missing_ledger(self):
        self.assertFalse(cycle.already_done("morning_reduce"))

    def test_already_done_successes_only_and_all_types(self):
        for run_type in cycle.RUN_TYPES:
            for outcome in ("EXECUTED", "HOLD", "REPORTED", "NO_TRADE", "DRY_RUN",
                            "EXECUTION_INCOMPLETE", "EXECUTOR_DECLINED"):
                with self.subTest(run_type=run_type, outcome=outcome):
                    self.seed_ledger([{"cycle_id": f"2026-11-20/{run_type}", "orchestrator": "desktop",
                                       "outcome": outcome, "verification": {"status": "MATCH"}}])
                    self.assertEqual(cycle.already_done(run_type), outcome in ("EXECUTED", "HOLD", "REPORTED"))

    def test_already_done_ignores_malformed_legacy_wrong_day_and_wrong_type(self):
        self.seed_ledger([
            {"cycle_id": "2026-11-20/morning_reduce", "outcome": "HOLD"},
            {"cycle_id": "2026-11-19/morning_reduce", "orchestrator": "desktop", "outcome": "EXECUTED"},
            {"cycle_id": "2026-11-20/evening_build", "orchestrator": "desktop", "outcome": "EXECUTED",
             "verification": {"status": "MATCH"}},
        ], prefix="{broken json}\n\n")
        self.assertFalse(cycle.already_done("morning_reduce"))
        self.assertTrue(cycle.already_done("evening_build"))


class RunTests(CycleCase):
    def test_full_morning_run_copies_checked_approval_and_observed_execution(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor()), ("executor", self.executor()),
                                 ("auditor", self.verify_read()))
        self.assertEqual(record["outcome"], "EXECUTED")
        self.assertEqual(record["targets_usd"], {"QQQ": 39000, "TQQQ": 0})
        self.assertEqual(record["execution"]["equity_after"], "99,999.01")
        self.assertEqual(len(record["orders"]), 1)
        handoff = self.handoff()
        self.assertEqual(handoff["cycle_id"], record["cycle_id"])
        self.assertEqual(handoff["verdict"], "APPROVE")
        self.assertEqual(handoff["target_qqq_usd"], "39000.00")
        self.assertEqual([role for role, _ in self.fake.calls], ["researcher", "auditor", "executor", "auditor"])
        self.assertEqual(record["verification"]["status"], "MATCH")

    def test_full_evening_run(self):
        record = self.run_script("evening_build", ("researcher", self.researcher("evening_build")),
                                 ("auditor", self.auditor(target_TQQQ_usd=30333.33)),
                                 ("executor", self.executor()),
                                 ("auditor", self.verify_read("QQQ 60 sh 39000 usd; TQQQ 1000 sh 30333 usd")))
        self.assertEqual(record["outcome"], "EXECUTED")
        self.assertEqual(record["exposure"], 1.3)
        self.assertEqual(record["targets_usd"], {"QQQ": 39000, "TQQQ": 30333.33})
        self.assertEqual(record["verification"]["status"], "MATCH")

    def test_full_normal_risk_check_holds_without_research_or_executor(self):
        record = self.run_script("risk_check", ("auditor", self.auditor()))
        self.assertEqual((record["outcome"], record["risk_mode"]), ("HOLD", "normal"))
        self.assertEqual([role for role, _ in self.fake.calls], ["auditor"])
        self.assertNotIn("targets_usd", record)

    def test_full_daily_report_has_no_research_or_executor(self):
        record = self.run_script("daily_report", ("auditor", self.auditor()))
        self.assertEqual(record["outcome"], "REPORTED")
        self.assertEqual(record["equity"], 100000)
        self.assertEqual([role for role, _ in self.fake.calls], ["auditor"])

    def test_clock_failure_contacts_no_agents(self):
        self.at("2026-11-21")
        record = cycle.run("risk_check", execute=True, ignore_clock=False)
        self.assert_no_trade(record, "weekend")
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(record["finished_et"], self.clock.return_value.isoformat(timespec="seconds"))

    def test_research_gain_exposure_date_and_data_mismatches_fail_closed(self):
        cases = [(dict(prior_day_gain=0.1), "prior_day_gain"),
                 (dict(core_target_exposure=1.3), "differs from the rule"),
                 (dict(session_date="2026-11-19"), "is not today"),
                 (dict(data_problems="quote failed"), "data problems")]
        for changes, reason in cases:
            with self.subTest(changes=changes):
                record = self.run_script("morning_reduce", ("researcher", self.researcher(**changes)))
                self.assert_no_trade(record, reason)

    def test_audit_target_mismatch_fails_closed(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor(target_QQQ_usd=39100.01)))
        self.assert_no_trade(record, "differs from code")

    def test_audit_target_tolerance_is_inclusive(self):
        for target in (38900, 39100):
            with self.subTest(target=target):
                record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                         ("auditor", self.auditor(target_QQQ_usd=target)), execute=False)
                self.assertEqual(record["outcome"], "DRY_RUN")
                self.assertEqual(record["targets_usd"]["QQQ"], 39000)

    def test_missing_nonzero_audit_target_fails_closed(self):
        audit = self.auditor()
        audit["text"] = "\n".join(line for line in audit["text"].splitlines() if not line.startswith("target_QQQ"))
        record = self.run_script("morning_reduce", ("researcher", self.researcher()), ("auditor", audit))
        self.assert_no_trade(record, "no target for QQQ")

    def test_reject_blocks_morning_evening_and_normal_risk_check(self):
        for run_type in ("morning_reduce", "evening_build", "risk_check"):
            with self.subTest(run_type=run_type):
                steps = [] if run_type == "risk_check" else [("researcher", self.researcher(run_type))]
                record = self.run_script(run_type, *steps,
                                         ("auditor", self.auditor(verdict="REJECT", reason="account_mismatch")))
                self.assert_no_trade(record, "REJECT")

    def test_no_execute_validates_research_and_audit_without_executor(self):
        record = self.run_script("evening_build", ("researcher", self.researcher("evening_build")),
                                 ("auditor", self.auditor(target_TQQQ_usd=30333.33)), execute=False)
        self.assertEqual(record["outcome"], "DRY_RUN")
        self.assertNotIn("executor", record)

    def test_executor_declined_prose_is_not_execution(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor()), ("executor", reply("Approval is unclear; declining.")),
                                 ("auditor", self.verify_read()))
        self.assertEqual(record["outcome"], "EXECUTOR_DECLINED")
        self.assertEqual(record["orders"], [])
        self.assertEqual(len(record["executor"]["attempts"]), 1)

    def test_executor_nothing_to_do_and_incomplete_statuses(self):
        for status, wanted in (("NOTHING_TO_DO", "HOLD"), ("STOPPED_ON_REJECTIONS", "EXECUTION_INCOMPLETE"),
                               ("STOPPED_UNFILLED", "EXECUTION_INCOMPLETE")):
            with self.subTest(status=status):
                record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                         ("auditor", self.auditor()), ("executor", self.executor(status)),
                                         ("auditor", self.verify_read()))
                self.assertEqual(record["outcome"], wanted)

    def test_local_timeout_exactly_one_attempt_at_each_stage(self):
        command = ["python", "qca.py", "session", "run", "--template", "tmpl_fixture", "--identity",
                   "idn_fixture", "--message", "fixture", "--timeout", "1", "--poll-interval", "3"]
        for role in ("researcher", "auditor", "executor"):
            with self.subTest(role=role):
                before = len(self.fake.calls)
                steps = []
                if role != "researcher":
                    steps.append(("researcher", self.researcher()))
                if role == "executor":
                    steps.append(("auditor", self.auditor()))
                steps.append((role, subprocess.TimeoutExpired(command, 1)))
                if role == "executor":
                    steps.append(("auditor", self.verify_read()))
                record = self.run_script("morning_reduce", *steps)
                self.assertEqual(record["outcome"], "EXECUTION_UNKNOWN" if role == "executor" else "NO_TRADE")
                self.assertIn("local timeout", record["reason"])
                self.assertEqual(sum(r == role for r, _ in self.fake.calls[before:]), 1)

    def test_readonly_failure_retries_once_and_records_both_attempts(self):
        record = self.run_script("morning_reduce", ("researcher", reply(error="fixture transient failure")),
                                 ("researcher", self.researcher()), ("auditor", self.auditor()), execute=False)
        self.assertEqual(record["outcome"], "DRY_RUN")
        self.assertEqual(len(record["researcher"]["attempts"]), 2)
        self.assertEqual(record["researcher"]["attempts"][0]["error"], "fixture transient failure")

    def test_auditor_empty_reply_exhausts_two_attempts(self):
        record = self.run_script("risk_check", ("auditor", reply()), ("auditor", reply()))
        self.assert_no_trade(record, "auditor session failed")
        self.assertEqual(len(record["auditor"]["attempts"]), 2)

    def test_executor_error_is_never_retried(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor()), ("executor", reply(error="unknown submission outcome")),
                                 ("auditor", self.verify_read()))
        self.assertEqual(record["outcome"], "EXECUTION_UNKNOWN")
        self.assertEqual(len(record["executor"]["attempts"]), 1)
        self.assertEqual(sum(role == "executor" for role, _ in self.fake.calls), 1)

    def test_derisk_morning_recomputes_halved_standard_targets(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor(equity=95000, verdict="APPROVE_REDUCED",
                                                          risk_mode="derisk", target_QQQ_usd=19000)),
                                 ("executor", self.executor()), ("auditor", self.verify_read("QQQ 30 sh 19000 usd")))
        self.assertEqual((record["risk_mode"], record["targets_usd"]), ("derisk", {"QQQ": 19000, "TQQQ": 0}))
        self.assertEqual(record["outcome"], "EXECUTED")

    def test_kill_risk_check_with_flatten_executes_zero_targets(self):
        record = self.run_script("risk_check", ("auditor", self.auditor(equity=92000, verdict="FLATTEN",
                                 risk_mode="kill", target_QQQ_usd=0)), ("executor", self.executor()),
                                 ("auditor", self.verify_read("none", equity=91900)))
        self.assertEqual(record["outcome"], "EXECUTED")
        self.assertEqual(record["targets_usd"], {"QQQ": 0, "TQQQ": 0})
        self.assertEqual(self.handoff()["verdict"], "FLATTEN")
        self.assertEqual(record["verification"]["status"], "MATCH")

    def test_derisk_overnight_positions_risk_check(self):
        record = self.run_script("risk_check", ("auditor", self.auditor(equity=95000,
                                 verdict="APPROVE_REDUCED", risk_mode="derisk",
                                 positions="QQQ 60 sh 39000 usd; TQQQ 300 sh 30000 usd",
                                 target_QQQ_usd=19500, target_TQQQ_usd=14083.33)),
                                 ("executor", self.executor()),
                                 ("auditor", self.verify_read("QQQ 30 sh 19500 usd; TQQQ 140 sh 14083 usd")),
                                 time="15:55:00")
        self.assertEqual(record["outcome"], "EXECUTED")
        self.assertEqual(record["targets_usd"], {"QQQ": 19500, "TQQQ": 14083.33})

    def test_legitimately_flat_kill_and_derisk_risk_checks_hold(self):
        for equity, verdict, mode in ((92000, "FLATTEN", "kill"), (95000, "APPROVE", "derisk")):
            with self.subTest(mode=mode):
                record = self.run_script("risk_check", ("auditor", self.auditor(equity=equity,
                                         verdict=verdict, risk_mode=mode, positions="none", target_QQQ_usd=0)))
                self.assertEqual((record["outcome"], record["risk_mode"]), ("HOLD", mode))

    def test_daytime_qqq_only_derisk_uses_intraday_targets_in_executor_prompt(self):
        record = self.run_script("risk_check", ("auditor", self.auditor(equity=95000,
                                 verdict="APPROVE_REDUCED", risk_mode="derisk",
                                 positions="QQQ 50 sh 30000 usd", target_QQQ_usd=19000, target_TQQQ_usd=0)),
                                 ("executor", self.executor()), ("auditor", self.verify_read("QQQ 30 sh 19000 usd")))
        handoff = self.handoff()
        self.assertEqual({key: float(handoff[key]) for key in ("target_qqq_usd", "target_tqqq_usd")},
                         {"target_qqq_usd": 19000, "target_tqqq_usd": 0})
        self.assertEqual(record["targets_usd"], {"QQQ": 19000, "TQQQ": 0})

    def test_derisk_risk_check_reject_must_not_reach_executor(self):
        record = self.run_script("risk_check", ("auditor", self.auditor(equity=95000,
                                 verdict="REJECT", reason="account_mismatch")), ("executor", self.executor()),
                                 optional_roles=("executor",))
        self.assert_no_trade(record, "REJECT")

    def test_kill_risk_check_reject_must_not_be_rewritten_as_flatten(self):
        record = self.run_script("risk_check", ("auditor", self.auditor(equity=92000,
                                 verdict="REJECT", reason="account_mismatch", target_QQQ_usd=0)),
                                 ("executor", self.executor()), optional_roles=("executor",))
        self.assert_no_trade(record, "REJECT")

    def test_flat_derisk_reject_is_no_trade_not_successful_hold(self):
        record = self.run_script("risk_check", ("auditor", self.auditor(equity=95000,
                                 verdict="REJECT", reason="account_mismatch", positions="none")))
        self.assert_no_trade(record, "REJECT")

    def test_risk_check_audit_target_mismatch_fails_closed(self):
        record = self.run_script("risk_check", ("auditor", self.auditor(equity=95000,
                                 verdict="APPROVE_REDUCED", positions="QQQ 60 sh 39000 usd; TQQQ 300 sh 30000 usd",
                                 target_QQQ_usd=1, target_TQQQ_usd=1)), ("executor", self.executor()),
                                 optional_roles=("executor",))
        self.assert_no_trade(record, "differs")

    def test_already_reduced_risk_check_never_increases_positions(self):
        audit = self.auditor(equity=95000, positions="QQQ 20 sh 15000 usd", verdict="APPROVE")
        audit["text"] = "\n".join(line for line in audit["text"].splitlines() if not line.startswith("target_"))
        record = self.run_script("risk_check", ("auditor", audit), ("executor", self.executor()),
                                 optional_roles=("executor",))
        self.assertEqual(record["outcome"], "HOLD", "No over-limit position means no executor/buy target")
        self.assertEqual([role for role, _ in self.fake.calls], ["auditor"])

    def test_morning_kill_reject_must_not_authorize_execution(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor(equity=92000, verdict="REJECT",
                                                          reason="account_mismatch", target_QQQ_usd=0)),
                                 ("executor", self.executor()), optional_roles=("executor",))
        self.assert_no_trade(record, "REJECT")

    def test_nan_research_exposure_cannot_bypass_comparison(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher(core_target_exposure="NaN")),
                                 ("auditor", self.auditor()), ("executor", self.executor()),
                                 optional_roles=("auditor", "executor"))
        self.assertEqual(record["outcome"], "NO_TRADE")
        self.assertEqual([role for role, _ in self.fake.calls], ["researcher"])

    def test_nan_audit_target_cannot_authorize_execution(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor(target_QQQ_usd="NaN")), ("executor", self.executor()),
                                 optional_roles=("executor",))
        self.assertEqual(record["outcome"], "NO_TRADE")
        self.assertNotIn("executor", [role for role, _ in self.fake.calls])


class VerificationTests(CycleCase):
    def test_tolerance_is_rebalance_band_plus_price_drift(self):
        band = float(self.limits["core"]["rebalance_tolerance_usd"])
        allowed = band + cycle.VERIFY_PRICE_DRIFT * 39000
        for held, ok in ((39000 - allowed, True), (39000 - allowed - 0.01, False),
                         (39000 + allowed, True), (39000 + allowed + 0.01, False)):
            with self.subTest(held=held):
                diffs = cycle.position_differences({"QQQ": 39000}, {"QQQ": held}, self.limits)
                self.assertEqual(diffs == {}, ok)
        for held, ok in ((0, True), (0.01, False)):
            with self.subTest(zero_target_held=held):
                self.assertEqual(cycle.position_differences({"TQQQ": 0}, {"TQQQ": held}, self.limits) == {}, ok)
        diffs = cycle.position_differences({"QQQ": 39000}, {"QQQ": 39000, "AAPL": 5000}, self.limits)
        self.assertEqual(list(diffs), ["AAPL"], "A held symbol with no target counts as target 0")
        self.assertEqual(diffs["AAPL"]["target_usd"], 0)

    def test_mismatch_is_visible_in_outcome_and_kept_separately_from_the_approval(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()), ("auditor", self.auditor()),
                                 ("executor", self.executor()), ("auditor", self.verify_read("QQQ 10 sh 6000 usd")))
        self.assertEqual(record["outcome"], "EXECUTION_MISMATCH")
        self.assertEqual(record["outcome_before_verification"], "EXECUTED")
        self.assertIn("QQQ", record["reason"])
        v = record["verification"]
        self.assertEqual((v["status"], v["equity"], v["positions"]), ("MISMATCH", 99990, "QQQ 10 sh 6000 usd"))
        self.assertEqual(v["differences"]["QQQ"]["held_usd"], 6000)
        self.assertEqual(record["audit"]["equity"], "100000", "The approval read must not be overwritten")
        self.assertEqual(self.fake.calls[-1][1], "Run type: risk_check.")
        self.assertEqual(len(record["verification_auditor"]["attempts"]), 1)

    def test_nothing_to_do_with_mismatch_is_not_hold(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()), ("auditor", self.auditor()),
                                 ("executor", self.executor("NOTHING_TO_DO")), ("auditor", self.verify_read("none")))
        self.assertEqual((record["outcome"], record["outcome_before_verification"]), ("EXECUTION_MISMATCH", "HOLD"))

    def test_unavailable_read_keeps_executor_outcome_but_records_why(self):
        cases = {"session fails twice": [reply(error="fixture"), reply()],
                 "auditor rejects": [self.verify_read(verdict="REJECT")],
                 "positions unreadable": [self.verify_read("some shares")],
                 "equity missing": [reply("positions: none")],
                 "local timeout": [subprocess.TimeoutExpired(["qca"], 1)]}
        for name, reads in cases.items():
            with self.subTest(name):
                steps = [("researcher", self.researcher()), ("auditor", self.auditor()), ("executor", self.executor())]
                record = self.run_script("morning_reduce", *steps, *[("auditor", r) for r in reads])
                self.assertEqual(record["outcome"], "EXECUTED")
                self.assertEqual(record["verification"]["status"], "UNAVAILABLE")
                self.assertTrue(record["verification"]["reason"])
                self.assertEqual(sum(role == "executor" for role, _ in self.fake.calls), 1)
                self.fake.calls.clear()

    def test_unknown_execution_is_verified_and_never_resent(self):
        for failure in (reply(error="stream dropped"), reply(""), subprocess.TimeoutExpired(["qca"], 1)):
            for read, status in ((self.verify_read(), "MATCH"), (self.verify_read("none"), "MISMATCH"),
                                 (reply(error="down"), "UNAVAILABLE")):
                with self.subTest(failure=str(failure)[:30], status=status):
                    reads = [read] if status != "UNAVAILABLE" else [read, read]
                    record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                             ("auditor", self.auditor()), ("executor", failure),
                                             *[("auditor", r) for r in reads])
                    self.assertEqual(record["outcome"], "EXECUTION_UNKNOWN")
                    self.assertIn("may or may not", record["reason"])
                    self.assertEqual(record["verification"]["status"], status)
                    self.assertEqual(sum(role == "executor" for role, _ in self.fake.calls), 1)
                    self.assertIn("message", record["executor"])
                    self.fake.calls.clear()


class HoldingsTests(CycleCase):
    def test_other_held_symbols_get_zero_targets_and_are_named(self):
        positions = "QQQ 60 sh 39000 usd; QQQM 20 sh 4000 usd; AAPL 10 sh 2000 usd"
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor(positions=positions)), execute=False)
        self.assertEqual(record["targets_usd"], {"QQQ": 39000, "TQQQ": 0, "AAPL": 0, "QQQM": 0})
        self.assertEqual(record["zeroed_positions_usd"], {"AAPL": 2000, "QQQM": 4000})
        self.assertEqual(record["planned_changes_usd"], {"AAPL": -2000, "QQQM": -4000})

    def test_zeroed_symbols_reach_the_executor(self):
        positions = "QQQ 60 sh 39000 usd; QQQM 20 sh 4000 usd"
        self.run_script("morning_reduce", ("researcher", self.researcher()),
                        ("auditor", self.auditor(positions=positions)), ("executor", self.executor()),
                        ("auditor", self.verify_read()))
        self.assertEqual(self.handoff()["target_qqqm_usd"], "0.00")

    def test_auditor_keeping_an_unexpected_symbol_fails_closed(self):
        record = self.run_script("morning_reduce", ("researcher", self.researcher()),
                                 ("auditor", self.auditor(positions="QQQ 60 sh 39000 usd; QQQM 20 sh 4000 usd",
                                                          target_QQQM_usd=4000)))
        self.assert_no_trade(record, "QQQM")

    def test_ordinary_kill_targets_every_held_symbol(self):
        positions = "QQQ 60 sh 36000 usd; TQQQ 700 sh 28000 usd; QQQM 5 sh 1000 usd"
        for run_type in ("morning_reduce", "evening_build"):
            with self.subTest(run_type=run_type):
                record = self.run_script(run_type, ("researcher", self.researcher(run_type)),
                                         ("auditor", self.auditor(equity=92000, verdict="FLATTEN", risk_mode="kill",
                                                                  positions=positions, target_QQQ_usd=0)),
                                         ("executor", self.executor()), ("auditor", self.verify_read("none", 91000)))
                self.assertEqual(record["targets_usd"], {"QQQ": 0, "TQQQ": 0, "QQQM": 0})
                self.assertEqual(self.handoff()["verdict"], "FLATTEN")
                self.assertEqual((record["outcome"], record["verification"]["status"]), ("EXECUTED", "MATCH"))
                self.fake.calls.clear()

    def test_kill_requires_flatten_and_flatten_requires_kill(self):
        cases = (("morning_reduce", 92000, "APPROVE"), ("morning_reduce", 100000, "FLATTEN"),
                 ("risk_check", 92000, "APPROVE"), ("risk_check", 100000, "FLATTEN"))
        for run_type, equity, verdict in cases:
            with self.subTest(run_type=run_type, verdict=verdict):
                steps = [] if run_type == "risk_check" else [("researcher", self.researcher())]
                record = self.run_script(run_type, *steps, ("auditor", self.auditor(equity=equity, verdict=verdict,
                                                                                   target_QQQ_usd=0)))
                self.assert_no_trade(record, "FLATTEN")
                self.fake.calls.clear()


class PinnedTrendTests(CycleCase):
    def test_pinned_trend_validation(self):
        pinned = self.limits["core"]["trend_switch"]["pinned"]
        self.assertIs(cycle.pinned_trend("2026-11-27", self.limits), True)
        with self.assertRaisesRegex(cycle.Abort, "expired"):
            cycle.pinned_trend("2026-11-30", self.limits)
        for value in ("true", 1, None):
            with self.subTest(trend_on=value), self.assertRaisesRegex(cycle.Abort, "true or false"):
                pinned["trend_on"] = value
                cycle.pinned_trend("2026-11-20", self.limits)
        pinned["trend_on"] = False
        self.assertIs(cycle.pinned_trend("2026-11-20", self.limits), False)
        for value in ("soon", None):
            with self.subTest(valid_through=value), self.assertRaisesRegex(cycle.Abort, "valid_through"):
                pinned["valid_through"] = value
                cycle.pinned_trend("2026-11-20", self.limits)
        del self.limits["core"]["trend_switch"]["pinned"]
        with self.assertRaisesRegex(cycle.Abort, "missing"):
            cycle.pinned_trend("2026-11-20", self.limits)

    def edit_limits(self, old, new):
        self.assertIn(old, self.limits_text)
        (self.root / "risk_limits.yaml").write_text(self.limits_text.replace(old, new))

    def test_expired_or_malformed_pin_stops_trading_cycles_before_any_agent(self):
        for old, new, reason in (('valid_through: "2026-11-27"', 'valid_through: "2026-11-19"', "expired"),
                                 ("trend_on: true", 'trend_on: "yes"', "true or false")):
            self.edit_limits(old, new)
            for run_type in ("morning_reduce", "evening_build"):
                with self.subTest(reason=reason, run_type=run_type):
                    record = self.run_script(run_type)
                    self.assert_no_trade(record, reason)
                    self.assertEqual(self.fake.calls, [])

    def test_expired_pin_does_not_block_risk_protection(self):
        self.edit_limits('valid_through: "2026-11-27"', 'valid_through: "2026-11-19"')
        record = self.run_script("risk_check", ("auditor", self.auditor()))
        self.assertEqual(record["outcome"], "HOLD")


class ApprovalFreshnessTests(CycleCase):
    def run_with_slow_audit(self, delay, *after):
        self.at(time="09:35:00")
        def slow_audit():
            self.clock.return_value += delay
            return self.auditor()
        self.fake.expect("researcher", self.researcher()).expect("auditor", slow_audit)
        for role, response in after:
            self.fake.expect(role, response)
        record = cycle.run("morning_reduce", execute=True, ignore_clock=False)
        self.fake.done()
        return record

    def test_approval_older_than_limit_stops_before_executor(self):
        limit = float(self.limits["execution"]["approval_valid_minutes"]) * 60
        record = self.run_with_slow_audit(dt.timedelta(seconds=limit + 1))
        self.assert_no_trade(record, "approval")
        self.assertEqual(record["approval_age_seconds"], limit + 1)

    def test_approval_exactly_at_limit_is_used(self):
        limit = float(self.limits["execution"]["approval_valid_minutes"]) * 60
        record = self.run_with_slow_audit(dt.timedelta(seconds=limit), ("executor", self.executor()),
                                          ("auditor", self.verify_read()))
        self.assertEqual((record["outcome"], record["approval_age_seconds"]), ("EXECUTED", limit))

    def test_clock_running_backwards_is_not_fresh(self):
        record = self.run_with_slow_audit(dt.timedelta(seconds=-1))
        self.assert_no_trade(record, "approval")


class ResearchDateTests(CycleCase):
    def test_nonpositive_closes_stop_without_audit_or_executor(self):
        for last, previous in ((0, 100), (-1, 100), (100, 0), (100, -1)):
            with self.subTest(last=last, previous=previous):
                record = self.run_script("morning_reduce", ("researcher", self.researcher(
                    last_close=last, previous_close=previous)))
                self.assert_no_trade(record, "positive")
                self.fake.calls.clear()

    def test_previous_session_skips_weekends_and_holidays(self):
        for day, wanted in (("2026-11-23", "2026-11-20"), ("2026-11-27", "2026-11-25"),
                            ("2026-11-20", "2026-11-19"), ("2026-11-19", "2026-11-18"),
                            ("2026-11-30", "2026-11-27")):
            with self.subTest(day=day):
                self.assertEqual(cycle.previous_session(day, self.limits), wanted)

    def test_monday_and_after_holiday_dates(self):
        cases = (("2026-11-23", "2026-11-20", "2026-11-19", "DRY_RUN"),
                 ("2026-11-23", "2026-11-19", "2026-11-18", "NO_TRADE"),
                 ("2026-11-23", "2026-11-20", "2026-11-18", "NO_TRADE"),
                 ("2026-11-23", None, "2026-11-19", "NO_TRADE"),
                 ("2026-11-27", "2026-11-25", "2026-11-24", "DRY_RUN"),
                 ("2026-11-27", "2026-11-26", "2026-11-25", "NO_TRADE"))
        for day, last, previous, wanted in cases:
            with self.subTest(day=day, last=last, previous=previous):
                research = self.researcher(session_date=day, last_close_date=last, previous_close_date=previous)
                if last is None:
                    research["text"] = "\n".join(ln for ln in research["text"].splitlines()
                                                 if not ln.startswith("last_close_date"))
                record = self.run_script("morning_reduce", ("researcher", research), ("auditor", self.auditor()),
                                         execute=False, day=day, optional_roles=("auditor",))
                self.assertEqual(record["outcome"], wanted)
                if wanted == "NO_TRADE":
                    self.assertIn("calendar expects", record["reason"])
                self.fake.calls.clear()


REAL_CYCLES = PROJECT / "logs" / "cycles"


class ReplayTests(CycleCase):
    """Friday's real agent replies fed to today's run(): outcome and targets must not change."""

    def test_replay_of_20_november(self):
        records = [(p.name, json.loads(p.read_text())) for p in sorted(REAL_CYCLES.glob("20261120_*.json"))]
        replayed = []
        for i, (name, old) in enumerate(records):
            if old["outcome"] == "DRY_RUN":
                continue
            with self.subTest(file=name):
                self.fake.calls.clear()
                for role in ("researcher", "auditor", "executor"):
                    for attempt in old.get(role, {}).get("attempts", []):
                        self.fake.expect(role, reply(attempt["text"], error=attempt["error"],
                                                     stop_reason=attempt.get("stop_reason")))
                if "executor" in old:  # verification: the next account read actually recorded that day
                    later = next(rec for _, rec in records[i + 1:] if rec.get("auditor"))
                    self.fake.expect("auditor", reply(later["auditor"]["attempts"][-1]["text"]))
                self.clock.return_value = dt.datetime.fromisoformat(old["started_et"])
                new = cycle.run(old["run_type"], execute=True, ignore_clock=False)
                self.fake.done()
                self.assertEqual(new["outcome"], old["outcome"])
                self.assertEqual(new.get("targets_usd"), old.get("targets_usd"))
                replayed.append((name[:15], new["outcome"], (new.get("verification") or {}).get("status")))
        self.assertEqual(replayed, [
            ("20261120_114013", "EXECUTOR_DECLINED", "MISMATCH"), ("20261120_114117", "EXECUTED", "MATCH"),
            ("20261120_114222", "HOLD", None), ("20261120_120005", "HOLD", None), ("20261120_130005", "HOLD", None),
            ("20261120_140005", "HOLD", None), ("20261120_150005", "HOLD", None),
            ("20261120_154005", "EXECUTED", "MATCH"), ("20261120_161505", "REPORTED", None)])


class MondayTests(CycleCase):
    HELD = "QQQ 62 sh 37975 usd; TQQQ 727 sh 30134.15 usd"

    def monday_steps(self, after, executor=None):
        research = self.researcher(session_date="2026-11-23", last_close=610, last_close_date="2026-11-20",
                                   previous_close=605, previous_close_date="2026-11-19", prior_day_gain=0.00826)
        sell = reply(plain_lines({"batch_status": "COMPLETE", "cash_after": "61,000", "equity_after": "99,400",
                                  "positions_after": "QQQ 62"})
                     + "\norder: US.TQQQ SELL qty=727 limit=41.40 status=FILLED filled_qty=727 fill_price=41.40")
        return [("researcher", research),
                ("auditor", self.auditor(equity=99500, positions=self.HELD, target_QQQ_usd=39000, target_TQQQ_usd=0)),
                ("executor", sell if executor is None else executor), ("auditor", after)]

    def test_monday_morning_sells_tqqq_only_and_verifies(self):
        record = self.run_script("morning_reduce", *self.monday_steps(self.verify_read("QQQ 62 sh 38000 usd")),
                                 day="2026-11-23")
        self.assertEqual(record["targets_usd"], {"QQQ": 39000, "TQQQ": 0})
        self.assertEqual(record["planned_changes_usd"], {"TQQQ": -30134.15}, "QQQ gap is inside the rebalance band")
        handoff = self.handoff()
        self.assertEqual((handoff["target_qqq_usd"], handoff["target_tqqq_usd"]), ("39000.00", "0.00"))
        self.assertEqual((record["outcome"], record["verification"]["status"]), ("EXECUTED", "MATCH"))

    def test_monday_morning_with_tqqq_still_held_is_mismatch(self):
        record = self.run_script("morning_reduce", *self.monday_steps(self.verify_read(self.HELD)), day="2026-11-23")
        self.assertEqual((record["outcome"], record["verification"]["status"]), ("EXECUTION_MISMATCH", "MISMATCH"))
        self.assertEqual(list(record["verification"]["differences"]), ["TQQQ"])

    def run_main(self, time):
        self.at("2026-11-23", time)
        out = io.StringIO()
        with patch.object(sys, "argv", ["run_cycle.py", "auto"]), redirect_stdout(out):
            code = cycle.main()
        return code, json.loads(out.getvalue())

    def test_auto_dedupe_is_rechecked_after_acquiring_lock(self):
        self.at("2026-11-23", "09:35:00")
        (self.root / "logs").mkdir()
        with patch.object(cycle, "already_done", side_effect=[False, True]) as done:
            code, result = self.run_main("09:35:00")
        self.assertEqual((result["outcome"], code), ("SKIPPED", 0))
        self.assertEqual(done.call_count, 2)
        self.assertEqual(self.fake.calls, [])

    def test_auto_retry_slot_skips_only_after_verified_success(self):
        cases = (("MATCH", self.monday_steps(self.verify_read("QQQ 62 sh 38000 usd")), "EXECUTED", True),
                 ("MISMATCH", self.monday_steps(self.verify_read(self.HELD)), "EXECUTION_MISMATCH", False),
                 ("UNKNOWN", self.monday_steps(self.verify_read(self.HELD), executor=reply(error="stream dropped")),
                  "EXECUTION_UNKNOWN", False))
        for name, steps, first_outcome, skipped in cases:
            with self.subTest(name):
                if (self.root / "logs").exists():
                    shutil.rmtree(self.root / "logs")
                for role, response in steps:
                    self.fake.expect(role, response)
                code, first = self.run_main("09:35:00")
                self.fake.done()
                self.assertEqual((first["outcome"], code), (first_outcome, 0 if skipped else 1))
                calls = len(self.fake.calls)
                if not skipped:
                    for role, response in self.monday_steps(self.verify_read("QQQ 62 sh 38000 usd")):
                        self.fake.expect(role, response)
                code, second = self.run_main("09:45:00")
                self.fake.done()
                if skipped:
                    self.assertEqual((second["outcome"], code), ("SKIPPED", 0))
                    self.assertEqual(len(self.fake.calls), calls, "A skipped slot contacts no agent")
                else:
                    self.assertEqual((second["outcome"], code), ("EXECUTED", 0))
                self.fake.calls.clear()


class PersistenceTests(CycleCase):
    def test_ledger_carries_verification_and_retry_needs_a_match(self):
        for status, done in (("MATCH", True), ("MISMATCH", False), ("UNAVAILABLE", False)):
            with self.subTest(status=status):
                if (self.root / "logs").exists():
                    shutil.rmtree(self.root / "logs")
                cycle.persist(self.run_record(verification={"status": status, "equity": 99000, "positions": "none",
                                                            "differences": {}}))
                summary = json.loads((self.root / "logs" / "decision_log.jsonl").read_text().splitlines()[-1])
                self.assertEqual(summary["verification"]["status"], status)
                self.assertEqual(cycle.already_done("morning_reduce"), done)

    def test_state_prefers_the_independent_verification_read(self):
        cycle.persist(self.run_record(verification={"status": "MISMATCH", "equity": 98000.5, "positions": "none"}))
        self.assertEqual(json.loads((self.root / "logs" / "state.json").read_text())["equity"], 98000.5)
        cycle.persist(self.run_record(verification={"status": "UNAVAILABLE", "equity": None, "positions": None}))
        self.assertEqual(json.loads((self.root / "logs" / "state.json").read_text())["equity"], 99999.01)

    def test_later_failure_is_not_masked_by_an_earlier_verified_success(self):
        self.seed_ledger([
            {"cycle_id": "2026-11-20/morning_reduce", "orchestrator": "desktop", "outcome": "EXECUTED",
             "verification": {"status": "MATCH"}},
            {"cycle_id": "2026-11-20/morning_reduce", "orchestrator": "desktop", "outcome": "EXECUTION_UNKNOWN",
             "verification": {"status": "MATCH"}}])
        self.assertFalse(cycle.already_done("morning_reduce"))

    def test_unknown_and_mismatch_outcomes_never_count_as_done(self):
        for outcome in ("EXECUTION_UNKNOWN", "EXECUTION_MISMATCH"):
            with self.subTest(outcome=outcome):
                self.seed_ledger([{"cycle_id": "2026-11-20/morning_reduce", "orchestrator": "desktop",
                                   "outcome": outcome}])
                self.assertFalse(cycle.already_done("morning_reduce"))

    def test_persist_uses_temp_root_preserves_ledger_and_legacy_state(self):
        self.seed_ledger([{"action": "MECHANICS", "verified": True}])
        ledger = self.root / "logs" / "decision_log.jsonl"
        before = ledger.read_text()
        state_path = self.root / "logs" / "state.json"
        legacy = {"peak_equity": 120000, "halted": False, "verified_observation": "fixture"}
        state_path.write_text(json.dumps(legacy))
        record = self.run_record()
        path = cycle.persist(record)
        self.assertEqual(path, self.root / "logs" / "cycles" / "20261120_100500_morning_reduce.json")
        self.assertEqual(json.loads(path.read_text()), record)
        self.assertTrue(ledger.read_text().startswith(before))
        summary = json.loads(ledger.read_text().splitlines()[-1])
        self.assertEqual(summary["detail_file"], "logs/cycles/20261120_100500_morning_reduce.json")
        self.assertEqual(summary["ts_et"], record["finished_et"])
        state = json.loads(state_path.read_text())
        for key, value in legacy.items():
            self.assertEqual(state[key], value)
        self.assertEqual(state["equity"], 99999.01)
        self.assertEqual(state["last_cycle"], record["cycle_id"])
        self.assertFalse(cycle.already_done("morning_reduce"), "Legacy execution without verification is not proven done")

    def run_record(self, **changes):
        stamp = FIXED_NOW.isoformat(timespec="seconds")
        record = {"run_type": "morning_reduce", "cycle_id": "2026-11-20/morning_reduce",
                  "started_et": stamp, "finished_et": stamp, "seconds": 0,
                  "outcome": "EXECUTED", "reason": "COMPLETE", "orchestrator": "desktop",
                  "equity": 100000, "execution": {"equity_after": "99,999.01"}}
        record.update(changes)
        return record

    def test_persist_invalid_postexecution_equity_falls_back_to_audit(self):
        cycle.persist(self.run_record(execution={"equity_after": "unavailable"}))
        self.assertEqual(json.loads((self.root / "logs" / "state.json").read_text())["equity"], 100000)

    def test_persist_without_equity_does_not_invent_snapshot(self):
        cycle.persist(self.run_record(equity=None, execution={}))
        self.assertFalse((self.root / "logs" / "state.json").exists())
        self.assertEqual(len((self.root / "logs" / "decision_log.jsonl").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
