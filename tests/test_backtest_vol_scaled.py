"""Offline contract tests for the pre-declared TASK021 research."""
import csv
import datetime as dt
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import statistics
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("backtest_vol_scaled", PROJECT / "evidence/backtest_vol_scaled.py")
backtest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backtest)


def fixture(count=260):
    rows = []
    for i in range(count):
        close = 100 + i * .1
        previous = 100 + (i - 1) * .1
        rows.append({"date": (dt.date(2020, 1, 1) + dt.timedelta(days=i)).isoformat(),
                     "open": previous * (1 + (.02 if i % 2 else -.01)), "close": close})
    return rows


class WeightTests(unittest.TestCase):
    def test_sigma_uses_exact_previous_ten_completed_overnights(self):
        bars = fixture()
        weight = backtest.night_weights(bars, 220, 10)
        expected = [bars[i]["open"] / bars[i - 1]["close"] - 1 for i in range(211, 221)]
        self.assertAlmostEqual(weight["sigma"], statistics.stdev(expected), places=14)
        self.assertAlmostEqual(weight["factor"], .008 / statistics.stdev(expected), places=14)
        self.assertEqual(weight["sigma_last_completed_session"], bars[220]["date"])

    def test_twenty_session_sigma_and_scaled_intraday(self):
        bars = fixture()
        weight = backtest.night_weights(bars, 220, 20)
        expected = [bars[i]["open"] / bars[i - 1]["close"] - 1 for i in range(201, 221)]
        self.assertAlmostEqual(weight["sigma"], statistics.stdev(expected), places=14)
        self.assertAlmostEqual(weight["intraday_weight"], weight["overnight_weight"] * .4 / 1.3)
        self.assertLess(weight["overnight_weight"], 1.3)

    def test_current_and_future_gaps_do_not_change_prior_night_weight(self):
        bars = fixture()
        baseline = backtest.night_weights(bars, 220, 10)
        changed = [dict(row) for row in bars]
        for row in changed[221:]:
            row.update(open=999999, close=1)
        self.assertEqual(baseline, backtest.night_weights(changed, 220, 10))

    def test_current_session_return_uses_prior_night_signal(self):
        bars = fixture()
        changed = [dict(row) for row in bars]
        changed[221]["open"] *= 2
        a = backtest.night_weights(bars, 220, 10)
        b = backtest.night_weights(changed, 220, 10)
        self.assertEqual(a, b)
        result = backtest.build_strategy_returns(changed)[219]["returns"]["vol10"]
        on = changed[221]["open"] / changed[220]["close"] - 1
        intra = changed[221]["close"] / changed[221]["open"] - 1
        self.assertAlmostEqual(result, a["overnight_weight"] * on + a["intraday_weight"] * intra)

    def test_zero_sigma_caps_without_extra_policy_variants(self):
        bars = fixture()
        for i in range(211, 221):
            bars[i]["open"] = bars[i - 1]["close"]
        weight = backtest.night_weights(bars, 220, 10)
        self.assertEqual(weight["sigma"], 0)
        self.assertEqual(weight["factor"], 1)
        self.assertEqual(weight["overnight_weight"], 1.3)
        self.assertEqual(weight["intraday_weight"], .4)

    def test_low_sigma_never_increases_ordinary_exposure(self):
        bars = fixture()
        for i in range(211, 221):
            bars[i]["open"] = bars[i - 1]["close"] * (1 + i % 2 * .001)
        weight = backtest.night_weights(bars, 220, 10)
        self.assertEqual(weight["factor"], 1)
        self.assertEqual(weight["overnight_weight"], 1.3)

    def test_strict_skip_only_zeroes_intraday(self):
        bars = fixture()
        bars[219]["close"] = 100
        for gain in (.015, .015001):
            bars[220]["close"] = 100 * (1 + gain)
            weight = backtest.night_weights(bars, 220)
            self.assertEqual(weight["overnight_weight"], 1.3)
            self.assertEqual(weight["intraday_weight"], .4 if gain == .015 else 0)

    def test_trend_off_zeroes_both_legs(self):
        bars = fixture()
        for row in bars:
            row["close"] = 100
        for window in (None, 10, 20):
            weight = backtest.night_weights(bars, 220, window)
            self.assertFalse(weight["trend_on"])
            self.assertEqual(weight["overnight_weight"], 0)
            self.assertEqual(weight["intraday_weight"], 0)

    def test_trend_warmup_uses_two_hundred_prior_closes(self):
        bars = fixture()
        self.assertFalse(backtest.night_weights(bars, 198)["trend_on"])
        self.assertTrue(backtest.night_weights(bars, 199)["trend_on"])
        rows = backtest.build_strategy_returns(bars)
        self.assertTrue(all(all(v == 0 for v in row["returns"].values()) for row in rows[:198]))
        self.assertTrue(any(v != 0 for v in rows[198]["returns"].values()))

    def test_missing_sigma_is_cash_and_only_predeclared_windows_allowed(self):
        self.assertIsNone(backtest.night_weights(fixture(), 5, 10)["sigma"])
        self.assertEqual(backtest.night_weights(fixture(), 5, 10)["factor"], 0)
        for window in (5, 15, 30, 0):
            with self.assertRaises(ValueError):
                backtest.night_weights(fixture(), 220, window)


class MetricTests(unittest.TestCase):
    def test_six_session_compounding_includes_principal(self):
        stats = backtest.summarize_returns([.01] * 6)
        self.assertAlmostEqual(stats["worst_six_session_return"], 1.01 ** 6 - 1)
        self.assertGreater(stats["six_session_return_p05"], .06)

    def test_independent_metrics_and_legacy_drawdown_convention(self):
        values = [.10, -.05, .04, -.02, .03, .01, .02, -.01]
        stats = backtest.summarize_returns(values)
        wealth, peak, worst = 1, None, 0
        for value in values:
            wealth *= 1 + value
            peak = wealth if peak is None else max(peak, wealth)
            worst = min(worst, wealth / peak - 1)
        six = [math.prod(1 + v for v in values[i:i + 6]) - 1 for i in range(3)]
        ordered = sorted(six)
        self.assertAlmostEqual(stats["annual_arithmetic_return"], statistics.mean(values) * 252)
        self.assertAlmostEqual(stats["annualized_volatility"], statistics.stdev(values) * math.sqrt(252))
        self.assertAlmostEqual(stats["sharpe_zero_risk_free"], stats["annual_arithmetic_return"] / stats["annualized_volatility"])
        self.assertAlmostEqual(stats["max_drawdown"], worst)
        self.assertAlmostEqual(stats["six_session_return_p05"], ordered[0] + .1 * (ordered[1] - ordered[0]))
        self.assertAlmostEqual(stats["six_session_return_p95"], ordered[1] + .9 * (ordered[2] - ordered[1]))
        self.assertEqual(stats["six_session_count"], 3)

    def test_empty_nonfinite_or_bankrupt_returns_rejected(self):
        for values in ([], [float("nan")], [float("inf")], [-1], [-2]):
            with self.assertRaises(ValueError):
                backtest.summarize_returns(values)

    def test_zero_volatility_sharpe_and_short_period_quantiles_are_null(self):
        stats = backtest.summarize_returns([0, 0, 0])
        self.assertIsNone(stats["sharpe_zero_risk_free"])
        self.assertIsNone(stats["worst_six_session_return"])
        self.assertEqual(stats["max_drawdown"], 0)

    def test_linear_quantile_not_nearest_observation(self):
        self.assertEqual(backtest.quantile([0, 10], .05), .5)
        self.assertEqual(backtest.quantile([0, 10], .95), 9.5)
        self.assertIsNone(backtest.quantile([], .5))

    def test_periods_keep_six_session_windows_inside_each_period(self):
        rows = [{"date": f"{year}-01-{i + 1:02}", "returns": {s: .01 for s in backtest.STRATEGIES}}
                for year in (1999, 2010, 2020) for i in range(6)]
        table = backtest.strategy_table(rows)
        self.assertEqual(len(table), 12)
        self.assertEqual(table[0]["six_session_count"], 13)
        self.assertEqual([r["six_session_count"] for r in table[3:]], [1] * 9)
        with self.assertRaises(ValueError):
            backtest.strategy_table(rows[:6])


class SourceTests(unittest.TestCase):
    def write_csv(self, rows, path):
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=("date", "open", "close"))
            writer.writeheader()
            writer.writerows(rows)

    def test_saved_history_hash_and_completed_cutoff(self):
        path = PROJECT / "evidence/task021-qqq-history.csv"
        metadata = json.loads((PROJECT / "evidence/task021-qqq-history.json").read_text())
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), metadata["csv"]["sha256"])
        bars = backtest.load_bars(path)
        self.assertEqual(len(bars), 6972)
        self.assertEqual(bars[0]["date"], "1999-03-10")
        self.assertEqual(bars[-1]["date"], "2026-11-24")

    def test_future_bar_not_included(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bars.csv"
            bars = fixture()
            bars.append({"date": "2026-11-25", "open": 100, "close": 101})
            self.write_csv(bars, path)
            self.assertEqual(backtest.load_bars(path)[-1]["date"], bars[-2]["date"])

    def test_duplicate_unsorted_nonfinite_and_negative_prices_rejected(self):
        for kind in ("duplicate", "unsorted", "nan", "zero"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                rows = fixture()
                if kind == "duplicate":
                    rows[220]["date"] = rows[219]["date"]
                elif kind == "unsorted":
                    rows[220], rows[219] = rows[219], rows[220]
                elif kind == "nan":
                    rows[220]["open"] = float("nan")
                else:
                    rows[220]["close"] = 0
                path = Path(directory) / "bars.csv"
                self.write_csv(rows, path)
                with self.assertRaises(ValueError):
                    backtest.load_bars(path)

    def test_short_history_is_not_filled_or_invented(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bars.csv"
            self.write_csv(fixture(10), path)
            with self.assertRaises(ValueError):
                backtest.load_bars(path)

    def test_real_tqqq_benchmarks_and_incomplete_close_exclusion(self):
        bars = backtest.official_bars(PROJECT)
        self.assertEqual(bars[("2026-11-24", "TQQQ")]["close"], 46.19)
        self.assertNotEqual(bars[("2026-11-24", "TQQQ")]["close"], bars[("2026-11-24", "QQQ")]["close"] / 3)
        self.assertIsNone(bars[("2026-11-25", "QQQ")]["close"])
        self.assertEqual(bars[("2026-11-25", "QQQ")]["open"], 617.08)

    def test_adjusted_official_benchmark_is_rejected(self):
        saved = json.loads((PROJECT / "evidence/task021-market-readback.json").read_text())
        for item in saved["readbacks"]:
            if item["tool"].endswith("quote_history_kline"):
                item["arguments"]["autype"] = 1
        with patch.object(Path, "read_text", return_value=json.dumps(saved)), self.assertRaises(ValueError):
            backtest.official_bars(PROJECT)


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = backtest.load_bars(PROJECT / "evidence/task021-qqq-history.csv")
        cls.official = backtest.official_bars(PROJECT)
        cls.cycles = backtest.read_cycles(PROJECT)
        cls.limits = backtest.yaml.safe_load((PROJECT / "risk_limits.yaml").read_text())
        cls.snapshots, cls.paths = backtest.counterfactuals(PROJECT, cls.bars, cls.official, cls.cycles, cls.limits)

    def test_fixed_returns_match_independently_transcribed_archive_formula(self):
        rows = backtest.build_strategy_returns(self.bars)
        for i, row in enumerate(rows, start=2):
            trend = i >= 200 and statistics.mean(b["close"] for b in self.bars[i - 50:i]) > statistics.mean(b["close"] for b in self.bars[i - 200:i])
            gain = self.bars[i - 1]["close"] / self.bars[i - 2]["close"] - 1
            on = self.bars[i]["open"] / self.bars[i - 1]["close"] - 1
            intra = self.bars[i]["close"] / self.bars[i]["open"] - 1
            expected = 1.3 * on + (0 if gain > .015 else .4) * intra if trend else 0
            self.assertAlmostEqual(row["returns"][backtest.STRATEGIES[0]], expected, places=14)

    def test_fixed_targets_reconcile_all_three_saved_approvals(self):
        self.assertEqual([s["date"] for s in self.snapshots], list(backtest.NIGHTS))
        for snapshot in self.snapshots:
            self.assertEqual(snapshot["variants"][0]["targets_usd"], snapshot["actual_targets_usd"])
            self.assertEqual(len(snapshot["variants"]), 3)
            self.assertIn("NO_ORDERS", snapshot["label"])

    def test_missing_execution_evidence_fails(self):
        with self.assertRaises(ValueError):
            backtest.counterfactuals(PROJECT, self.bars, self.official, [], self.limits)

    def test_real_share_sizing_cash_and_gap_pnl_identity(self):
        for snapshot in self.snapshots:
            for variant in snapshot["variants"]:
                capital = snapshot["common_pre_build_equity_usd"]
                spent, gap = 0, 0
                for symbol in ("QQQ", "TQQQ"):
                    price = snapshot["prices"][symbol]
                    qty = math.floor(variant["targets_usd"][symbol] / price["close"])
                    self.assertEqual(variant["ending_shares_at_official_close"][symbol], qty)
                    spent += qty * price["close"]
                    gap += qty * (price["next_open"] - price["close"])
                self.assertAlmostEqual(variant["cash_no_fees_usd"] + spent, capital)
                self.assertGreaterEqual(variant["cash_no_fees_usd"], 0)
                self.assertAlmostEqual(variant["next_open_equity_usd"], capital + gap)

    def test_three_night_paths_propagate_and_use_additive_daily_model(self):
        self.assertEqual(len({p["initial_equity_usd"] for p in self.paths}), 1)
        for path in self.paths:
            self.assertIn("NOT_EVIDENCE", path["label"])
            for i, night in enumerate(path["nights"]):
                start = path["initial_equity_usd"] if i == 0 else path["nights"][i - 1]["next_close_equity_usd"]
                self.assertEqual(night["starting_equity_usd"], start)
                self.assertAlmostEqual(night["next_open_equity_usd"], start * (1 + night["overnight_weight"] * night["qqq_overnight_return"]))
                if night["qqq_intraday_return"] is not None:
                    expected = start * (1 + night["overnight_weight"] * night["qqq_overnight_return"] + night["intraday_weight"] * night["qqq_intraday_return"])
                    self.assertAlmostEqual(night["next_close_equity_usd"], expected)
            self.assertIsNone(path["nights"][-1]["qqq_intraday_return"])
            self.assertIsNone(path["nights"][-1]["next_close_equity_usd"])
            self.assertEqual(path["final_nov25_open_equity_usd"], path["nights"][-1]["next_open_equity_usd"])

    def test_nov23_skip_applies_only_to_following_intraday_leg(self):
        for path in self.paths:
            night = path["nights"][1]
            self.assertGreater(night["prior_close_gain"], .015)
            self.assertEqual(night["intraday_weight"], 0)
            self.assertGreater(night["overnight_weight"], 0)

    def test_saved_output_is_finite_exactly_three_rules_and_four_periods(self):
        result = json.loads((PROJECT / "evidence/backtest_vol_scaled.json").read_text())
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["mode"], "OFFLINE_RESEARCH_NO_ORDERS")
        self.assertEqual(result["methodology"]["windows"], [10, 20])
        self.assertEqual(len(result["results"]), 12)
        self.assertEqual({r["strategy"] for r in result["results"]}, set(backtest.STRATEGIES))
        self.assertEqual(result["data"]["last_completed_session"], "2026-11-24")
        text = backtest.render_text(result)
        self.assertIn("NO ORDERS", text)
        self.assertIn("Nov25 OPEN", text)
        self.assertIn("QQQ/3", text)


if __name__ == "__main__":
    unittest.main()
