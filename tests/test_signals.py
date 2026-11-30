import copy
import inspect
import json
import subprocess
import sys
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import mock_open, patch

import yaml

from tools import build_prompts
from tools.signals import compute_core_targets, compute_signals, load_limits


ROOT = Path(__file__).resolve().parents[1]


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.limits = load_limits()
        self.as_of = date.fromisoformat(self.limits["competition_calendar"]["first_possible_session"])
        self.equity = self.limits["account"]["initial_equity_usd"]
        self.count = self.limits["core"]["trend_switch"]["slow_sma_days"]
        self.closes = [100 + index for index in range(self.count)]

    def bars(self, closes=None, as_of=None):
        closes = self.closes if closes is None else closes
        day = (as_of or self.as_of) - timedelta(days=1)
        holidays = self.limits["competition_calendar"]["market_holidays"]
        days = []
        while len(days) < len(closes):
            if day.weekday() < 5 and day.isoformat() not in holidays:
                days.append(day)
            day -= timedelta(days=1)
        return [
            {"code": "US.QQQ", "date": int(day.strftime("%Y%m%d")), "close_price": close}
            for day, close in zip(reversed(days), closes)
        ]

    def compute(self, closes=None):
        return compute_signals(self.bars(closes), self.as_of, self.limits)

    def core_targets(self, equity=None, run_type="evening_build", *, limits=None,
                     tqqq_tradable=True):
        limits = self.limits if limits is None else limits
        exposure_key = "overnight_target_exposure" if run_type == "evening_build" else "intraday_target_exposure"
        return compute_core_targets(
            limits["core"][exposure_key], self.equity if equity is None else equity,
            run_type, limits, tqqq_tradable=tqqq_tradable,
        )

    def load_changed_yaml(self, changed):
        # Exercise YAML parsing without writing a temporary configuration file.
        with patch.object(Path, "open", mock_open(read_data=yaml.safe_dump(changed))):
            return load_limits(ROOT / "risk_limits.yaml")

    def log_bytes(self):
        return {
            path.relative_to(ROOT): path.read_bytes()
            for path in (ROOT / "logs").rglob("*") if path.is_file()
        }

    def run_cli(self, *extra, payload=None, as_of=None, run_type="evening_build"):
        as_of = self.as_of if as_of is None else as_of
        if payload is None:
            payload = {"ret_code": 0, "data": {"kline_list": self.bars(as_of=as_of)}}
        command = [
            sys.executable, "-B", str(ROOT / "tools/signals.py"),
            "--bars", "/dev/stdin", "--as-of", as_of.isoformat(),
        ]
        if run_type is not None:
            command.extend(["--run-type", run_type])
        before = self.log_bytes()
        try:
            # Feed the existing file-input CLI through stdin; no fixture files or bytecode writes.
            return subprocess.run(
                command + list(extra), input=json.dumps(payload),
                capture_output=True, text=True,
            )
        finally:
            self.assertEqual(self.log_bytes(), before, "CLI changed log/ledger bytes")

    def assert_offline_core(self, result):
        self.assertEqual(result["target_basis"], "offline_risk_calculation")
        self.assertEqual(result["calculation_scope"], "core_only")
        self.assertTrue(result["auditor_approval_required"])
        self.assertFalse(result["execution_authorized"])
        for key in ("verdict", "approved_targets_usd", "positions", "satellite_targets_usd"):
            self.assertNotIn(key, result)

    def test_trend_off(self):
        result = self.compute(list(reversed(self.closes)))
        self.assertFalse(result["trend_on"])
        for run in ("evening_build", "morning_reduce"):
            self.assertEqual(result[run], 0)
            targets = compute_core_targets(result[run], self.equity, run, self.limits)
            self.assertEqual(targets["requested_exposure_usd"], 0)
            self.assertTrue(all(value == 0 for value in targets["core_targets_usd"].values()))

    def test_equal_averages_turn_trend_off(self):
        result = self.compute([100] * self.count)
        self.assertFalse(result["trend_on"])
        self.assertEqual(result["evening_build"], 0)
        self.assertEqual(result["morning_reduce"], 0)

    def test_prior_day_gain_above_skip_threshold(self):
        closes = self.closes.copy()
        threshold = self.limits["core"]["skip_intraday_after_prior_day_gain"]
        closes[-1] = closes[-2] * (1 + threshold * 2)
        result = self.compute(closes)
        self.assertTrue(result["trend_on"])
        self.assertTrue(result["skip_intraday"])
        self.assertAlmostEqual(result["prior_day_gain"], threshold * 2)
        self.assertEqual(result["morning_reduce"], 0)
        self.assertGreater(result["evening_build"], 0)

    def test_gain_equal_to_threshold_does_not_skip(self):
        closes = [100] * self.count
        closes[-1] = 101.5
        result = self.compute(closes)
        self.assertEqual(result["prior_day_gain"], self.limits["core"]["skip_intraday_after_prior_day_gain"])
        self.assertTrue(result["trend_on"])
        self.assertFalse(result["skip_intraday"])
        self.assertEqual(result["morning_reduce"], self.limits["core"]["intraday_target_exposure"])

    def test_research_api_is_market_only(self):
        self.assertEqual(list(inspect.signature(compute_signals).parameters), ["bars", "as_of", "limits"])
        result = self.compute()
        self.assertEqual(result["evening_build"], 1.3)
        self.assertEqual(result["morning_reduce"], 0.4)
        self.assertEqual(result["target_basis"], "research_only_pre_audit")
        self.assertTrue(result["auditor_approval_required"])
        for key in ("equity_usd", "core_targets_usd", "risk_mode", "core_risk_calculation", "tqqq_tradable"):
            self.assertNotIn(key, result)
        with self.assertRaises(TypeError):
            compute_signals(self.bars(), self.as_of, self.limits, equity=100000)
        with self.assertRaises(TypeError):
            compute_signals(self.bars(), self.as_of, self.limits, tqqq_tradable=False)

    def test_audit_account_and_execution_settings_do_not_affect_research(self):
        expected = self.compute()
        changed = copy.deepcopy(self.limits)
        changed["account"] = {"market": "US"}
        for section in ("risk", "self_limits", "execution", "competition_rules", "reversal"):
            del changed[section]
        for key in ("instruments", "overnight_build_order", "fallback_if_tqqq_untradable", "intraday_keep"):
            del changed["core"][key]
        with patch("tools.signals._targets", side_effect=AssertionError("Research must not allocate dollars")):
            actual = compute_signals(self.bars(), self.as_of, changed)
        self.assertEqual(actual, expected)

    def test_calculations_preserve_version_three_configuration_and_bars(self):
        before = copy.deepcopy(self.limits)
        bars = self.bars()
        original_bars = copy.deepcopy(bars)
        result = compute_signals(bars, self.as_of, self.limits)
        for equity in (100000, 95000, 92000):
            self.core_targets(equity)
        self.assertEqual(self.limits, before)
        self.assertEqual(bars, original_bars)
        self.assertEqual(result["risk_limits_version"], self.limits["version"])
        self.assertEqual(result["as_of_date_et"], self.as_of.isoformat())
        self.assertEqual(result["last_completed_session"], "2026-11-18")
        self.assertIn("daily_bars_to_fetch", self.limits["core"])
        self.assertIn("stock_sell_activity_fee_cap_usd", self.limits["competition_rules"]["fees"])

    def test_calculations_do_not_read_or_write_files(self):
        bars = self.bars()
        with patch.object(Path, "open", side_effect=AssertionError("No file access")), \
                patch("builtins.open", side_effect=AssertionError("No file access")):
            result = compute_signals(bars, self.as_of, self.limits)
            for equity in (100000, 95000, 92000, 0):
                for run in ("evening_build", "morning_reduce"):
                    compute_core_targets(result[run], equity, run, self.limits)
                compute_core_targets(None, equity, "evening_build", self.limits)

    def test_unfinished_today_bar_is_excluded(self):
        expected = self.compute()
        bars = self.bars() + [{"code": "US.QQQ", "date": self.as_of.isoformat(), "close_price": 1}]
        actual = compute_signals(bars, self.as_of, self.limits)
        self.assertEqual(actual, expected)

    def test_equity_at_100000(self):
        evening = self.core_targets(100000)
        self.assert_offline_core(evening)
        self.assertEqual(evening["risk_mode"], "normal")
        self.assertEqual(evening["target_scale"], 1)
        self.assertEqual(evening["requested_exposure_usd"], 130000)
        self.assertEqual(evening["core_targets_usd"]["QQQ"], 39000)
        self.assertAlmostEqual(evening["core_targets_usd"]["TQQQ"], 91000 / 3)
        self.assertEqual(evening["core_targets_usd"]["QQQM"], 0)
        self.assertEqual(evening["achieved_exposure_usd"], 130000)
        self.assertAlmostEqual(evening["shortfall_exposure_usd"], 0)
        self.assertAlmostEqual(evening["cash_required_usd"], 39000 + 91000 / 3)
        morning = self.core_targets(100000, "morning_reduce")
        self.assertEqual(morning["requested_exposure_usd"], 40000)
        self.assertEqual(morning["core_targets_usd"], {"QQQ": 39000, "TQQQ": 0, "QQQM": 0})
        self.assertEqual(morning["shortfall_exposure_usd"], 1000)

    def test_exact_and_adjacent_equity_thresholds(self):
        risk = self.limits["risk"]
        derisk = Decimal(str(risk["derisk_equity_usd"]))
        kill = Decimal(str(risk["kill_equity_usd"]))
        cent = Decimal("0.01")
        cases = (
            (derisk + cent, "normal", 1),
            (derisk, "derisk", risk["reduction_factor"]),
            (derisk - cent, "derisk", risk["reduction_factor"]),
            (kill + cent, "derisk", risk["reduction_factor"]),
            (kill, "kill", 0),
            (kill - cent, "kill", 0),
        )
        for equity, mode, factor in cases:
            for run in ("evening_build", "morning_reduce"):
                with self.subTest(equity=equity, run=run):
                    result = self.core_targets(equity, run)
                    self.assert_offline_core(result)
                    self.assertEqual(result["risk_mode"], mode)
                    self.assertEqual(result["target_scale"], factor)
                    if mode == "kill":
                        self.assertTrue(all(value == 0 for value in result["core_targets_usd"].values()))
                    elif run == "evening_build":
                        self.assertEqual(result["core_targets_usd"]["QQQ"], 39000 * factor)
                        expected = (equity * Decimal("1.3") - 39000) / 3 * Decimal(str(factor))
                        self.assertAlmostEqual(result["core_targets_usd"]["TQQQ"], float(expected))
                    else:
                        self.assertAlmostEqual(result["core_targets_usd"]["QQQ"], float(equity * Decimal("0.4")) * factor)

    def test_derisk_halves_capped_dollar_targets_not_input_exposure(self):
        evening = self.core_targets(95000)
        self.assertEqual(evening["input_exposure"], 1.3)
        self.assertEqual(evening["core_targets_usd"]["QQQ"], 19500)
        self.assertAlmostEqual(evening["core_targets_usd"]["TQQQ"], (123500 - 39000) / 3 / 2)
        self.assertEqual(evening["core_targets_usd"]["QQQM"], 0)
        self.assertEqual(evening["requested_exposure_usd"], 61750)
        self.assertEqual(evening["achieved_exposure_usd"], 61750)
        self.assertAlmostEqual(evening["cash_required_usd"], 19500 + 84500 / 6)
        self.assertAlmostEqual(evening["shortfall_exposure_usd"], 0)
        morning = self.core_targets(95000, "morning_reduce")
        self.assertEqual(morning["core_targets_usd"], {"QQQ": 19000, "TQQQ": 0, "QQQM": 0})

    def test_derisk_scales_every_capped_target_and_summary_once(self):
        result = compute_core_targets(2, 94000, "evening_build", self.limits)
        self.assertEqual(result["core_targets_usd"], {"QQQ": 19500, "TQQQ": 19500, "QQQM": 0})
        self.assertEqual(result["requested_exposure_usd"], 94000)
        self.assertEqual(result["achieved_exposure_usd"], 78000)
        self.assertEqual(result["shortfall_exposure_usd"], 16000)
        self.assertEqual(result["cash_required_usd"], 39000)
        fallback = self.core_targets(94000, tqqq_tradable=False)
        self.assertEqual(fallback["core_targets_usd"], {"QQQ": 19500, "TQQQ": 0, "QQQM": 19500})
        self.assertEqual(fallback["shortfall_exposure_usd"], (122200 - 78000) / 2)

    def test_fresh_calls_never_stack_reductions_and_recover_automatically(self):
        normal = self.core_targets(100000)
        reduced = self.core_targets(94000)
        self.assertEqual(self.core_targets(94000), reduced)
        self.core_targets(92000)
        self.assertEqual(self.core_targets(94000), reduced)
        self.assertEqual(self.core_targets(100000), normal)
        # Mutating a returned result cannot become a later call's risk state.
        reduced["core_targets_usd"]["QQQ"] = 1
        self.assertEqual(self.core_targets(94000)["core_targets_usd"]["QQQ"], 19500)
        recovered = self.core_targets(95000.01)
        self.assertEqual(recovered["risk_mode"], "normal")
        self.assertEqual(recovered["core_targets_usd"]["QQQ"], 39000)

    def test_kill_precedes_derisk_and_zeros_all_configured_core_symbols(self):
        changed = copy.deepcopy(self.limits)
        changed["core"]["instruments"]["EXTRA"] = 1
        changed["execution"]["core_symbols"].append("EXTRA")
        for equity in (92000, 91000, 0):
            for run in ("evening_build", "morning_reduce"):
                with self.subTest(equity=equity, run=run):
                    result = self.core_targets(equity, run, limits=changed)
                    self.assert_offline_core(result)
                    self.assertEqual(result["risk_mode"], "kill")
                    self.assertEqual(result["core_targets_usd"], {symbol: 0 for symbol in changed["core"]["instruments"]})
                    for key in ("requested_exposure_usd", "achieved_exposure_usd", "shortfall_exposure_usd", "cash_required_usd"):
                        self.assertEqual(result[key], 0)

    def test_changed_yaml_thresholds_and_factor_drive_risk(self):
        changed = copy.deepcopy(self.limits)
        changed["version"] = 9
        changed["risk"].update(derisk_equity_usd=80000, kill_equity_usd=70000, reduction_factor=0.25)
        changed = self.load_changed_yaml(changed)
        self.assertEqual(self.core_targets(92000, limits=changed)["risk_mode"], "normal")
        result = self.core_targets(80000, limits=changed)
        self.assertEqual(result["risk_limits_version"], 9)
        self.assertEqual(result["risk_mode"], "derisk")
        self.assertEqual(result["target_scale"], 0.25)
        self.assertEqual(result["core_targets_usd"]["QQQ"], 9750)
        self.assertAlmostEqual(result["core_targets_usd"]["TQQQ"], (104000 - 39000) / 3 / 4)
        self.assertEqual(self.core_targets(70000, limits=changed)["risk_mode"], "kill")
        self.assertEqual(self.core_targets(70000.01, limits=changed)["risk_mode"], "derisk")
        self.assertEqual(self.core_targets(80000.01, limits=changed)["risk_mode"], "normal")

    def test_no_daily_soft_loss_or_execution_rules_in_offline_risk_math(self):
        # A 3% drop from initial equity is normal in v3, not a daily soft-loss reduction.
        expected = self.core_targets(97000)
        self.assertEqual(expected["risk_mode"], "normal")
        self.assertEqual(expected["requested_exposure_usd"], 126100)
        changed = copy.deepcopy(self.limits)
        changed["risk"].update(daily_soft_loss_pct=-0.001, equity_mismatch_tolerance_pct=0)
        changed["execution"]["unfilled_wait_seconds"] = 30
        changed["core"]["rebalance_tolerance_usd"] = 1000000
        changed["competition_rules"]["fees"]["stock_platform_fee_per_order_usd"] = 200
        changed["account"]["initial_equity_usd"] = 200000
        self.assertEqual(self.core_targets(97000, limits=changed), expected)
        morning = self.core_targets(97000, "morning_reduce", limits=changed)
        self.assertEqual(morning["core_targets_usd"]["QQQ"], 38800)

    def test_risk_api_accepts_no_ledger_or_previous_state_inputs(self):
        parameters = inspect.signature(compute_core_targets).parameters
        self.assertEqual(list(parameters), ["exposure", "equity", "run_type", "limits", "tqqq_tradable"])
        self.assertEqual(parameters["tqqq_tradable"].kind, inspect.Parameter.KEYWORD_ONLY)
        for key in ("previous_targets", "risk_state", "peak_equity", "daily_loss", "manual_halt", "positions"):
            with self.subTest(key=key), self.assertRaises(TypeError):
                compute_core_targets(1.3, 94000, "evening_build", self.limits, **{key: {}})

    def test_tqqq_fallback_is_capped_and_reports_shortfall(self):
        evening = self.core_targets(tqqq_tradable=False)
        self.assertEqual(evening["core_targets_usd"], {"QQQ": 39000, "TQQQ": 0, "QQQM": 39000})
        self.assertEqual(evening["achieved_exposure_usd"], 78000)
        self.assertEqual(evening["shortfall_exposure_usd"], 52000)
        self.assertLessEqual(evening["cash_required_usd"], self.equity)
        self.assertEqual(self.core_targets(run_type="morning_reduce", tqqq_tradable=False)["core_targets_usd"]["QQQM"], 0)

    def test_small_equity_does_not_imply_borrowing(self):
        changed = copy.deepcopy(self.limits)
        changed["risk"].update(derisk_equity_usd=500, kill_equity_usd=100)
        for tradable in (True, False):
            with self.subTest(tqqq_tradable=tradable):
                evening = self.core_targets(1000, limits=changed, tqqq_tradable=tradable)
                self.assertEqual(evening["risk_mode"], "normal")
                self.assertEqual(evening["core_targets_usd"], {"QQQ": 1000, "TQQQ": 0, "QQQM": 0})
                self.assertEqual(evening["cash_required_usd"], 1000)
                self.assertEqual(evening["shortfall_exposure_usd"], 300)
        changed["self_limits"]["max_single_ticker_buy_usd"] = 600
        fallback = self.core_targets(1000, limits=changed, tqqq_tradable=False)
        self.assertEqual(fallback["core_targets_usd"], {"QQQ": 600, "TQQQ": 0, "QQQM": 400})
        self.assertEqual(fallback["shortfall_exposure_usd"], 300)
        self.assertEqual(fallback["cash_required_usd"], 1000)

    def test_changed_yaml_parameters_drive_results(self):
        changed = copy.deepcopy(self.limits)
        changed["version"] = 9
        changed["core"]["trend_switch"] = {"fast_sma_days": 3, "slow_sma_days": 5}
        changed["core"]["overnight_target_exposure"] = 0.50
        changed["core"]["intraday_target_exposure"] = 0.10
        changed["core"]["skip_intraday_after_prior_day_gain"] = 0.05
        changed["core"]["instruments"]["TQQQ"] = 4
        changed["self_limits"]["max_single_ticker_buy_usd"] = 10000
        changed = self.load_changed_yaml(changed)
        result = compute_signals(self.bars([100, 101, 102, 103, 106]), self.as_of, changed)
        self.assertEqual(result["risk_limits_version"], 9)
        self.assertEqual(result["fast_sma_days"], 3)
        self.assertEqual(result["slow_sma_days"], 5)
        self.assertAlmostEqual(result["sma_fast"], (102 + 103 + 106) / 3)
        self.assertAlmostEqual(result["sma_slow"], (100 + 101 + 102 + 103 + 106) / 5)
        self.assertFalse(result["skip_intraday"])
        self.assertEqual(result["evening_build"], 0.5)
        self.assertEqual(result["morning_reduce"], 0.1)
        evening = compute_core_targets(result["evening_build"], self.equity, "evening_build", changed)
        self.assertEqual(evening["core_targets_usd"], {"QQQ": 10000, "TQQQ": 10000, "QQQM": 0})
        morning = compute_core_targets(result["morning_reduce"], self.equity, "morning_reduce", changed)
        self.assertEqual(morning["requested_exposure_usd"], 10000)

    def test_configured_allocation_order_multipliers_and_keep_list(self):
        changed = copy.deepcopy(self.limits)
        changed["core"]["overnight_build_order"] = ["TQQQ", "QQQ"]
        evening = self.core_targets(limits=changed)
        self.assertEqual(evening["core_targets_usd"], {"QQQ": 13000, "TQQQ": 39000, "QQQM": 0})
        changed["core"]["fallback_if_tqqq_untradable"] = ["QQQM", "QQQ"]
        fallback = compute_core_targets(0.5, 100000, "evening_build", changed, tqqq_tradable=False)
        self.assertEqual(fallback["core_targets_usd"], {"QQQ": 11000, "TQQQ": 0, "QQQM": 39000})
        changed["core"]["intraday_keep"] = ["QQQM"]
        morning = self.core_targets(run_type="morning_reduce", limits=changed)
        self.assertEqual(morning["core_targets_usd"], {"QQQ": 0, "TQQQ": 0, "QQQM": 39000})

    def test_competition_cap_is_also_respected(self):
        changed = copy.deepcopy(self.limits)
        changed["competition_rules"]["max_single_ticker_exposure_usd"] = 20000
        result = self.core_targets(limits=changed)
        self.assertEqual(result["core_targets_usd"], {"QQQ": 20000, "TQQQ": 20000, "QQQM": 0})
        self.assertEqual(result["shortfall_exposure_usd"], 50000)
        reduced = self.core_targets(94000, limits=changed)
        self.assertEqual(reduced["core_targets_usd"], {"QQQ": 10000, "TQQQ": 10000, "QQQM": 0})

    def test_final_session_does_not_create_a_liquidation_target(self):
        final = date.fromisoformat(self.limits["competition_calendar"]["final_session"])
        result = compute_signals(self.bars(as_of=final), final, self.limits)
        self.assertIsNone(result["evening_build"])
        self.assertEqual(result["evening_build_skip_reason"], "final_session_no_build")
        self.assertGreater(result["morning_reduce"], 0)
        for equity, mode in ((100000, "normal"), (95000, "derisk")):
            with self.subTest(equity=equity):
                targets = compute_core_targets(result["evening_build"], equity, "evening_build", self.limits)
                self.assert_offline_core(targets)
                self.assertEqual(targets["risk_mode"], mode)
                for key in ("core_targets_usd", "requested_exposure_usd", "achieved_exposure_usd", "shortfall_exposure_usd", "cash_required_usd"):
                    self.assertIsNone(targets[key])

    def test_kill_overrides_no_evening_build_with_core_only_zeros(self):
        for equity in (92000, 0):
            with self.subTest(equity=equity):
                result = compute_core_targets(None, equity, "evening_build", self.limits)
                self.assert_offline_core(result)
                self.assertEqual(result["risk_mode"], "kill")
                self.assertIsNone(result["input_exposure"])
                self.assertEqual(result["core_targets_usd"], {"QQQ": 0, "TQQQ": 0, "QQQM": 0})

    def test_holidays_and_dates_outside_competition_are_rejected(self):
        calendar = self.limits["competition_calendar"]
        dates = calendar["market_holidays"] + [
            self.as_of - timedelta(days=1), date(2026, 11, 21),
            date.fromisoformat(calendar["final_session"]) + timedelta(days=1),
        ]
        for day in dates:
            with self.subTest(day=day), self.assertRaisesRegex(ValueError, "competition trading session"):
                compute_signals(self.bars(), day, self.limits)

    def test_insufficient_history_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "completed daily bars"):
            self.compute(self.closes[:-1])

    def test_stale_last_completed_session_is_rejected(self):
        bars = self.bars([100] + self.closes)[:-1]
        with self.assertRaisesRegex(ValueError, "Latest completed bar"):
            compute_signals(bars, self.as_of, self.limits)

    def test_missing_prior_return_endpoint_is_rejected(self):
        as_of = date(2026, 11, 25)
        bars = self.bars([100] * 198 + [100, 101, 102], as_of=as_of)
        bars = [bar for bar in bars if bar["date"] != 20261123]
        with self.assertRaisesRegex(ValueError, "prior return endpoint"):
            compute_signals(bars, as_of, self.limits)

    def test_missing_session_inside_competition_is_rejected(self):
        as_of = date(2026, 11, 25)
        bars = self.bars([100] + self.closes, as_of=as_of)
        bars = [bar for bar in bars if bar["date"] != 20261120]
        with self.assertRaisesRegex(ValueError, "Missing competition session"):
            compute_signals(bars, as_of, self.limits)

    def test_weekend_and_holiday_bars_are_rejected(self):
        final = date.fromisoformat(self.limits["competition_calendar"]["final_session"])
        for day in (20261115, 20261126):
            bars = self.bars(as_of=final) + [{"code": "US.QQQ", "date": day, "close_price": 100}]
            with self.subTest(day=day), self.assertRaisesRegex(ValueError, "Non-session daily bar"):
                compute_signals(bars, final, self.limits)

    def test_duplicate_and_future_dates_are_rejected(self):
        for extra in (
            self.bars()[-1],
            {"date": (self.as_of + timedelta(days=1)).isoformat(), "close_price": 100},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                compute_signals(self.bars() + [extra], self.as_of, self.limits)

    def test_wrong_symbol_is_rejected(self):
        for code in ("US.TQQQ", "HK.QQQ"):
            bars = self.bars()
            bars[-1]["code"] = code
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "QQQ daily bars"):
                compute_signals(bars, self.as_of, self.limits)

    def test_invalid_prices_are_rejected(self):
        for value in (0, -1, "NaN", "sNaN", "Infinity", "-Infinity", "bad", None, True):
            closes = self.closes.copy()
            closes[-1] = value
            with self.subTest(price=value), self.assertRaisesRegex(ValueError, "positive finite"):
                self.compute(closes)

    def test_invalid_equity_and_exposure_are_rejected(self):
        for value in (-1, "NaN", "sNaN", "Infinity", "-Infinity", "bad", None, True, []):
            with self.subTest(equity=value), self.assertRaisesRegex(ValueError, "equity must be a finite nonnegative"):
                compute_core_targets(1.3, value, "evening_build", self.limits)
            if value is not None:
                # Even kill must not turn an invalid exposure into an accepted input.
                for equity in (100000, 0):
                    with self.subTest(exposure=value, equity=equity), self.assertRaisesRegex(ValueError, "exposure must be a finite nonnegative"):
                        compute_core_targets(value, equity, "evening_build", self.limits)

    def test_zero_equity_safely_kills_and_zero_exposure_is_valid(self):
        for exposure in (0, 0.4, Decimal("1.3")):
            result = compute_core_targets(exposure, 0, "morning_reduce", self.limits)
            self.assertEqual(result["risk_mode"], "kill")
            self.assertEqual(result["equity_usd"], 0)
            self.assertEqual(result["core_targets_usd"], {"QQQ": 0, "TQQQ": 0, "QQQM": 0})
        for equity in (100000, 95000):
            result = compute_core_targets(0, equity, "evening_build", self.limits)
            self.assertEqual(result["core_targets_usd"], {"QQQ": 0, "TQQQ": 0, "QQQM": 0})
            self.assertEqual(result["shortfall_exposure_usd"], 0)
        self.assertEqual(compute_core_targets("1.3", "100000", "evening_build", self.limits), self.core_targets())

    def test_invalid_run_types_and_none_morning_exposure_are_rejected(self):
        for run in ("risk_check", "daily_report", "", None):
            for equity in (100000, 0):
                with self.subTest(run=run, equity=equity), self.assertRaisesRegex(ValueError, "run_type"):
                    compute_core_targets(1.3, equity, run, self.limits)
        for equity in (100000, 95000, 0):
            with self.subTest(equity=equity), self.assertRaisesRegex(ValueError, "None only for evening_build"):
                compute_core_targets(None, equity, "morning_reduce", self.limits)

    def test_cli_reads_moomoo_response_without_changing_ledgers(self):
        process = self.run_cli()
        self.assertEqual(process.returncode, 0, process.stderr)
        result = json.loads(process.stdout)
        self.assertTrue(result["auditor_approval_required"])
        self.assertEqual(result["target_basis"], "research_only_pre_audit")
        self.assertEqual(result["run_type"], "evening_build")
        self.assertEqual(result["core_target_exposure"], 1.3)
        self.assertEqual(result["core_target_exposure"], result["evening_build"])
        self.assertNotIn("core_risk_calculation", result)
        self.assertNotIn("core_targets_usd", result)
        self.assertNotIn("equity_usd", result)

    def test_cli_optional_equity_adds_only_nested_offline_risk_math(self):
        research = json.loads(self.run_cli().stdout)
        for equity in (100000, 95000, 92000, 0):
            with self.subTest(equity=equity):
                process = self.run_cli("--equity", str(equity))
                self.assertEqual(process.returncode, 0, process.stderr)
                result = json.loads(process.stdout)
                risk = result.pop("core_risk_calculation")
                self.assertEqual(result, research)
                self.assertEqual(risk, self.core_targets(equity))
                self.assert_offline_core(risk)

    def test_cli_selects_morning_exposure_and_targets(self):
        for extra in ((), ("--equity", "100000")):
            with self.subTest(extra=extra):
                process = self.run_cli(*extra, payload=self.bars(), run_type="morning_reduce")
                self.assertEqual(process.returncode, 0, process.stderr)
                result = json.loads(process.stdout)
                self.assertEqual(result["run_type"], "morning_reduce")
                self.assertEqual(result["core_target_exposure"], 0.4)
                self.assertNotIn("core_targets_usd", result)
                if extra:
                    self.assertEqual(result["core_risk_calculation"]["core_targets_usd"], {"QQQ": 39000, "TQQQ": 0, "QQQM": 0})
                else:
                    self.assertNotIn("core_risk_calculation", result)

    def test_cli_final_evening_has_no_target_except_core_kill(self):
        final = date.fromisoformat(self.limits["competition_calendar"]["final_session"])
        for equity in (None, 100000, 95000, 92000, 0):
            with self.subTest(equity=equity):
                extra = () if equity is None else ("--equity", str(equity))
                process = self.run_cli(*extra, as_of=final)
                self.assertEqual(process.returncode, 0, process.stderr)
                result = json.loads(process.stdout)
                self.assertIsNone(result["core_target_exposure"])
                self.assertIsNone(result["evening_build"])
                self.assertEqual(result["evening_build_skip_reason"], "final_session_no_build")
                self.assertNotIn("core_targets_usd", result)
                if equity is None:
                    self.assertNotIn("core_risk_calculation", result)
                elif equity > 92000:
                    self.assertIsNone(result["core_risk_calculation"]["core_targets_usd"])
                else:
                    self.assertEqual(result["core_risk_calculation"]["core_targets_usd"], {"QQQ": 0, "TQQQ": 0, "QQQM": 0})
                    self.assert_offline_core(result["core_risk_calculation"])

    def test_cli_untradable_requires_equity_and_uses_fallback(self):
        process = self.run_cli("--tqqq-untradable")
        self.assertNotEqual(process.returncode, 0)
        self.assertEqual(process.stdout, "")
        self.assertIn("--tqqq-untradable requires --equity", process.stderr)
        process = self.run_cli("--tqqq-untradable", "--equity", "100000")
        self.assertEqual(process.returncode, 0, process.stderr)
        result = json.loads(process.stdout)
        self.assertEqual(result["core_target_exposure"], 1.3)
        self.assertEqual(result["core_risk_calculation"], self.core_targets(tqqq_tradable=False))

    def test_cli_requires_run_type_and_rejects_risk_check(self):
        for run in (None, "risk_check"):
            with self.subTest(run=run):
                process = self.run_cli(run_type=run)
                self.assertNotEqual(process.returncode, 0)
                self.assertEqual(process.stdout, "")
                self.assertIn("--run-type", process.stderr)

    def test_cli_rejects_invalid_equity(self):
        for value in ("-1", "NaN", "Infinity", "bad"):
            with self.subTest(value=value):
                process = self.run_cli("--equity", value)
                self.assertNotEqual(process.returncode, 0)
                self.assertEqual(process.stdout, "")
                self.assertIn("equity must be a finite nonnegative", process.stderr)

    def test_cli_rejects_failed_quote_response(self):
        for extra in ((), ("--equity", "100000")):
            with self.subTest(extra=extra):
                process = self.run_cli(*extra, payload={"ret_code": -1, "data": {"kline_list": self.bars()}})
                self.assertNotEqual(process.returncode, 0)
                self.assertEqual(process.stdout, "")
                self.assertIn("successful moomoo K-line response", process.stderr)


class DeployedPromptTests(unittest.TestCase):
    def test_deployed_prompts_match_sources_and_complete_limits(self):
        limits = (ROOT / "risk_limits.yaml").read_text(encoding="utf-8")
        for role in build_prompts.ROLES:
            with self.subTest(role=role):
                body = (ROOT / "agents" / f"{role}.md").read_text(encoding="utf-8").rstrip("\n")
                deployed = (ROOT / "agents" / "deployed" / f"{role}.md").read_bytes()
                expected = (
                    f"{body}\n\n---\n\n# Appendix: risk_limits.yaml\n\n"
                    "This is the complete limits file. It is the only source of numbers.\n\n"
                    f"```yaml\n{limits.rstrip()}\n```\n"
                )
                self.assertEqual(deployed, expected.encode("utf-8"))

    def test_each_prompt_has_one_parseable_limits_appendix_and_no_strategy_mount(self):
        for role in build_prompts.ROLES:
            with self.subTest(role=role):
                text = (ROOT / "agents" / "deployed" / f"{role}.md").read_text(encoding="utf-8")
                self.assertEqual(text.count("# Appendix: risk_limits.yaml"), 1)
                self.assertNotIn("STRATEGY.md", text)
                embedded = text.split("```yaml\n", 1)[1].rsplit("\n```", 1)[0]
                self.assertEqual(yaml.safe_load(embedded), load_limits())

    def test_builder_is_deterministic_and_writes_only_deployed_prompts(self):
        sources = [(ROOT / "risk_limits.yaml").read_text(encoding="utf-8")]
        sources += [(ROOT / "agents" / f"{role}.md").read_text(encoding="utf-8") for role in build_prompts.ROLES]
        with patch.object(Path, "read_text", side_effect=sources * 2), \
                patch.object(Path, "mkdir", autospec=True) as mkdir, \
                patch.object(Path, "write_text", autospec=True) as write, \
                patch("builtins.print"):
            build_prompts.main()
            first = write.call_args_list.copy()
            write.reset_mock()
            build_prompts.main()
            self.assertEqual(write.call_args_list, first)
            self.assertEqual([call.args[0] for call in first], [
                ROOT / "agents" / "deployed" / f"{role}.md" for role in build_prompts.ROLES
            ])
            for call in mkdir.call_args_list:
                self.assertEqual(call.args, (ROOT / "agents" / "deployed",))
            for role, call in zip(build_prompts.ROLES, first):
                self.assertEqual(call.args[1].encode("utf-8"),
                                 (ROOT / "agents" / "deployed" / f"{role}.md").read_bytes())


if __name__ == "__main__":
    unittest.main()
