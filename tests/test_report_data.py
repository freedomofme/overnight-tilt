"""Offline report regression tests; all mutations are isolated to temporary roots."""
import ast
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("report_data", ROOT / "tools/build_report_data.py")
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)


def hashes(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for directory in ("logs",) for p in (root / directory).rglob("*") if p.is_file()}


class ReportDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Even the shared read-only baseline is built from an isolated evidence root.
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        relatives = ["risk_limits.yaml", "STRATEGY.md", "README.md", "tools/run_cycle.py",
                     "agents/researcher.md", "agents/risk_auditor.md", "agents/executor.md",
                     "logs/decision_log.jsonl", "logs/state.json", "logs/launchd.out.log",
                     "evidence/backtest_overnight_tilt.txt"]
        relatives += [p.relative_to(ROOT).as_posix() for directory, pattern in
                      (("logs/cycles", "20261120_*.json"), ("handoff/reports", "*.md"))
                      for p in (ROOT / directory).glob(pattern)]
        for relative in relatives:
            source, target = ROOT / relative, root / relative
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.read_bytes())
        cls.evidence_root = root
        cls.data = report.build_data(root)

    def fixture(self, complete=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        if complete:
            for source in self.evidence_root.rglob('*'):
                if source.is_file():
                    target = root / source.relative_to(self.evidence_root)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(source.read_bytes())
            return root
        for relative in ("risk_limits.yaml", "STRATEGY.md", "logs/decision_log.jsonl", "logs/state.json", "evidence/backtest_overnight_tilt.txt"):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((self.evidence_root / relative).read_bytes())
        (root / "logs/cycles").mkdir()
        for source in (self.evidence_root / "logs/cycles").glob("*.json"):
            (root / "logs/cycles" / source.name).write_bytes(source.read_bytes())
        return root

    def order(self, suffix="", **fields):
        values = {"qty": 10, "limit": 10, "status": "FILLED", "filled_qty": 10,
                  "fill_price": 10, "order_id": "one", "bid": 9.9, "ask": 10.1}
        values.update(fields)
        return "order: QQQ BUY " + " ".join(f"{k}={v}" for k, v in values.items()) + suffix

    def test_qoder_story_is_cited_and_uses_live_test_count(self):
        usage = self.data["qoder_usage"]
        count = sum(isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
                    for path in (ROOT / "tests").glob("test_*.py")
                    for n in ast.walk(ast.parse(path.read_text())))
        self.assertEqual(count, usage["test_count"])
        self.assertGreaterEqual(count, 280)
        self.assertEqual((4, 3, 3, 18), tuple(usage[k] for k in ("deployed_agents", "active_trading_agents", "refusals", "defects_found")))
        self.assertEqual(4, len(usage["groups"]))
        self.assertIn("directed Qoder", usage["framing"])
        self.assertIn("next scheduled session", usage["groups"][-1]["text"])
        for group in usage["groups"]:
            self.assertTrue(group["citations"])
            for citation in group["citations"]:
                lines = (self.evidence_root / citation["source_path"]).read_text().splitlines()
                self.assertEqual([lines[n - 1] for n in citation["lines"]], citation["excerpts"])
        self.assertNotIn("planner commit", json.dumps(usage))

    def test_qoder_section_follows_architecture_and_renders_without_overclaim(self):
        root = self.fixture(complete=True)
        report.build(root)
        page = (root / "report/index.html").read_text()
        self.assertLess(page.index('id="architecture"'), page.index('id="qoder"'))
        self.assertLess(page.index('id="qoder"'), page.index('id="risk"'))
        rendered = self.render_page(root)["rendered"]["qoder-story"]
        self.assertIn("Qoder Desktop", rendered)
        self.assertIn("14 / 19 / 11", rendered)
        self.assertIn("next scheduled session", rendered)
        self.assertNotIn("fixed before trading", rendered)
        self.assertIn("For the hand-off script", rendered)

    def test_canonical_file_identity_and_counts(self):
        d = self.data
        self.assertEqual(11, len(d["cycles"]))
        self.assertEqual(11, len({c["file_identity"] for c in d["cycles"]}))
        risk = [c for c in d["cycles"] if c["run_type"] == "risk_check"]
        self.assertEqual(5, len(risk))
        self.assertEqual(1, len({c["cycle_id"] for c in risk}))
        expected = {"executed": 2, "held": 5, "no_trade": 0, "declined": 1, "reported": 1,
                    "dryrun": 2, "production_total": 9, "canonical_files": 11, "correction_rows": 1}
        self.assertEqual(expected, {k: m["value"] for k, m in d["counts"].items()})

    def test_correction_preserves_both_rows_without_doublecount(self):
        c = next(c for c in self.data["cycles"] if c["outcome"] == "EXECUTOR_DECLINED")
        self.assertEqual("EXECUTED", c["original_outcome"])
        self.assertEqual("EXECUTED", c["ledger_rows"][0]["row"]["outcome"])
        self.assertEqual("NO_TRADE", c["corrections"][0]["row"]["outcome"])
        self.assertEqual("CORRECTION", c["corrections"][0]["row"]["rule_id"])
        self.assertFalse(c["orders"])
        self.assertEqual(1, len(self.data["corrections"]))

    def test_repeated_ledger_and_correction_dont_add_cycles(self):
        root = self.fixture()
        ledger = root / "logs/decision_log.jsonl"
        text = ledger.read_text()
        ledger.write_text(text + text)
        d = report.build_data(root)
        self.assertEqual(11, len(d["cycles"]))
        self.assertEqual(2, d["counts"]["executed"]["value"])
        self.assertEqual(1, d["counts"]["declined"]["value"])
        self.assertEqual(2, len(d["orders"]))

    def test_stale_uncorrected_detail_uses_correction(self):
        root = self.fixture()
        path = root / "logs/cycles/20261120_114013_morning_reduce.json"
        c = json.loads(path.read_text())
        c["outcome"] = "EXECUTED"
        c.pop("outcome_as_first_logged")
        path.write_text(json.dumps(c))
        d = report.build_data(root)
        c = next(c for c in d["cycles"] if c["source_path"].endswith(path.name))
        self.assertEqual("EXECUTOR_DECLINED", c["outcome"])
        self.assertEqual("EXECUTED", c["original_outcome"])

    def test_practice_mechanics_and_test_artifacts_excluded(self):
        root = self.fixture()
        base = json.loads((root / "logs/cycles/20261120_114117_morning_reduce.json").read_text())
        for index, additions in enumerate(({"account_id": "1451671"}, {"practice": True}, {"test": True}, {"rule_id": "MECHANICS_TEST"}, {"run_type": "mechanics_test"})):
            (root / f"logs/cycles/excluded{index}.json").write_text(json.dumps(base | additions))
        (root / "handoff/reports").mkdir(parents=True)
        (root / "handoff/reports/test-ledger.jsonl").write_text(json.dumps(base))
        d = report.build_data(root)
        self.assertEqual(16, len(d["cycles"]))
        self.assertEqual(9, d["counts"]["production_total"]["value"])
        self.assertEqual(2, len(d["orders"]))
        self.assertEqual(6, d["legacy_mechanics"]["count"]["value"])

    def test_observations_use_audit_quote_and_execution_proxy(self):
        d = self.data
        self.assertEqual(13, len(d["equity_observations"]))
        for o in d["equity_observations"]:
            c = next(c for c in d["cycles"] if c["source_path"] == o["source_path"])
            if o["kind"] == "audit":
                self.assertEqual(report.quote_time(c["audit"]["quote_ts_ms"]), o["timestamp_et"])
                self.assertFalse(o["timestamp_is_proxy"])
            else:
                self.assertEqual(c["finished_et"], o["timestamp_et"])
                self.assertTrue(o["timestamp_is_proxy"])
                self.assertIn("unknown", o["timestamp_basis"])
        self.assertEqual("2026-11-20T16:00:00.000-05:00", d["latest_observation"]["timestamp_et"])
        self.assertEqual(99538.653, d["metrics"]["latest_equity_usd"]["value"])
        self.assertAlmostEqual(-0.461347, d["metrics"]["return_vs_reference_pct"]["value"], places=9)
        self.assertFalse(any(o["equity_usd"]["value"] == 100000 for o in d["equity_observations"]))

    def test_missing_quote_timestamp_is_labeled_proxy(self):
        root = self.fixture()
        p = root / "logs/cycles/20261120_113937_morning_reduce.json"
        c = json.loads(p.read_text())
        c["audit"].pop("quote_ts_ms")
        p.write_text(json.dumps(c))
        o = next(o for o in report.build_data(root)["equity_observations"] if o["source_path"].endswith(p.name))
        self.assertTrue(o["timestamp_is_proxy"])
        self.assertEqual(c["finished_et"], o["timestamp_et"])
        self.assertIn("unknown", o["timestamp_basis"])

    def test_sampled_dd_includes_postfill_observations_not_baseline(self):
        dd = self.data["metrics"]["sampled_max_drawdown_pct"]
        expected = (99185.653 / 100013.973 - 1) * 100
        self.assertAlmostEqual(expected, dd["value"], places=9)
        self.assertIn("sampled", dd["basis"])
        self.assertIn("NOT true", dd["reason"])
        synthetic = [{"timestamp_et": str(i), "equity_usd": report.metric(v)} for i, v in enumerate([90, 95, 80])]
        self.assertAlmostEqual((80 / 95 - 1) * 100, report.sampled_drawdown(synthetic)["value"])

    def test_daily_vol_null_without_two_complete_daily_returns(self):
        d = self.data["daily_statistics"]
        self.assertEqual(1, len(d["daily_equity"]))
        self.assertEqual([], d["daily_returns"])
        for key in ("daily_volatility_pct", "annualized_volatility_pct", "sharpe"):
            self.assertIsNone(d[key]["value"])
            self.assertTrue(d[key]["reason"])
        cycles = [{"competition_scope": True, "run_type": "daily_report", "source_path": f"day{i}",
                   "audit": {"session_date": day, "equity": eq}}
                  for i, (day, eq) in enumerate((("2026-11-20", 100), ("2026-11-23", 101), ("2026-11-24", 100))) ]
        stats = report.daily_statistics(cycles, self.data["limits_snapshot"])
        self.assertEqual(2, len(stats["daily_returns"]))
        self.assertIsNotNone(stats["daily_volatility_pct"]["value"])
        self.assertIsNone(stats["annualized_volatility_pct"]["value"])

    def test_multiday_gap_not_a_daily_return(self):
        cycles = [{"competition_scope": True, "run_type": "daily_report", "source_path": day,
                   "audit": {"session_date": day, "equity": 100}} for day in ("2026-11-20", "2026-11-24")]
        self.assertEqual([], report.daily_statistics(cycles, self.data["limits_snapshot"])["daily_returns"])

    def test_partial_and_canceled_fill_honored_no_qty_inference(self):
        o = report.parse_order(self.order(status="CANCELED", filled_qty=3), "cycle")
        self.assertEqual(3, o["filled_qty"]["value"])
        self.assertEqual(30, o["filled_notional_usd"]["value"])
        raw = re.sub(r" filled_qty=\S+", "", self.order())
        missing = report.parse_order(raw, "cycle")
        self.assertIsNone(missing["filled_qty"]["value"])
        self.assertIsNone(missing["filled_notional_usd"]["value"])
        self.assertIsNotNone(missing["filled_qty"]["reason"])
        rejected = report.parse_order(self.order(status="REJECTED", filled_qty=0, fill_price="null"), "cycle")
        self.assertEqual(0, rejected["filled_notional_usd"]["value"])
        self.assertIsNone(rejected["quote_shortfall_bp"]["value"])

    def test_order_id_dedup_uses_max_cumulative_fill(self):
        warnings = []
        first = report.parse_order(self.order(status="PARTIAL", filled_qty=3), "first")
        second = report.parse_order(self.order(filled_qty=10), "second")
        unique = report.dedupe_orders([first, second], warnings)
        self.assertEqual(1, len(unique))
        self.assertEqual(10, unique[0]["filled_qty"]["value"])
        self.assertEqual(["first", "second"], unique[0]["source_paths"])
        other = report.parse_order(self.order(order_id="two"), "second")
        self.assertEqual(2, len(report.dedupe_orders([second, other], [])))

    def test_conflicting_duplicate_orders_are_not_summed(self):
        first = report.parse_order(self.order(), "first")
        second = report.parse_order(self.order(fill_price=11), "second")
        warnings = []
        unique = report.dedupe_orders([first, second], warnings)
        self.assertFalse(unique[0]["fill_valid"])
        self.assertIsNone(unique[0]["filled_notional_usd"]["value"])
        self.assertTrue(warnings)

    def test_shortfall_side_adjustment_actual_fill_only(self):
        buy = report.parse_order(self.order(fill_price=10, ask=10.1), "cycle")
        self.assertAlmostEqual((10 / 10.1 - 1) * 10000, buy["quote_shortfall_bp"]["value"])
        sell = report.parse_order(self.order(fill_price=10, bid=9.9).replace("QQQ BUY", "QQQ SELL"), "cycle")
        self.assertAlmostEqual((1 - 10 / 9.9) * 10000, sell["quote_shortfall_bp"]["value"])
        missing = report.parse_order(self.order(ask="null"), "cycle")
        self.assertIsNone(missing["quote_shortfall_bp"]["value"])
        for o in self.data["orders"]:
            self.assertLess(o["quote_shortfall_bp"]["value"], 0)
            for key in ("official_open_shortfall_bp", "official_close_shortfall_bp"):
                self.assertIsNone(o[key]["value"])
                self.assertTrue(o[key]["reason"])

    def test_cash_fees_use_full_batch_not_first_order_only(self):
        c = {"audit": {"cash": 1000}, "execution": {"cash_after": 799.01, "batch_status": "COMPLETE"}}
        orders = [report.parse_order(self.order(order_id=key), "cycle") for key in ("one", "two")]
        self.assertAlmostEqual(.99, report.batch_fee(c, orders, 2, set())["value"])
        self.assertIsNone(report.batch_fee(c, orders[:1], 2, set())["value"])
        self.assertIsNone(report.batch_fee(c, orders, 2, {"one"})["value"])
        for change in ({"cash_after": None}, {"batch_status": "STOPPED_UNFILLED"}):
            modified = copy.deepcopy(c)
            modified["execution"].update(change)
            self.assertIsNone(report.batch_fee(modified, orders, 2, set())["value"])
        partial = report.parse_order(self.order(status="PARTIAL", filled_qty=3), "cycle")
        self.assertIsNone(report.batch_fee(c, [partial], 1, set())["value"])

    def test_canceled_zero_fill_reservation_is_not_a_cash_cost(self):
        c = {"audit": {"cash": 1000}, "execution": {"cash_after": 899.01, "batch_status": "COMPLETE"}}
        filled = report.parse_order(self.order(), "cycle")
        canceled = report.parse_order(self.order(order_id="cancel", status="CANCELED", filled_qty=0, fill_price=0), "cycle")
        self.assertAlmostEqual(.99, report.batch_fee(c, [filled, canceled], 2, set())["value"])
        canceled = report.parse_order(self.order(order_id="cancel", status="CANCELED", filled_qty=2), "cycle")
        self.assertIsNone(report.batch_fee(c, [filled, canceled], 2, set())["value"])

    def test_stale_quote_is_not_an_account_observation_clock(self):
        c = {"competition_scope": True, "source_path": "stale.json",
             "started_et": "2026-11-23T09:12:17-05:00", "finished_et": "2026-11-23T09:12:31-05:00",
             "audit": {"equity": 107276, "quote_ts_ms": 1795208400000}}
        observation = report.observations([c])[0]
        self.assertEqual(c["finished_et"], observation["timestamp_et"])
        self.assertTrue(observation["timestamp_is_proxy"])
        self.assertEqual(1795208400000, observation["quote_ts_ms"]["value"])

    def test_independent_verification_is_included_after_executor_mark(self):
        c = {"competition_scope": True, "source_path": "verified.json",
             "started_et": "2026-11-25T09:35:05-05:00", "finished_et": "2026-11-25T09:36:52-05:00",
             "execution": {"equity_after": 99319.876}, "verification": {"status": "MATCH", "equity": 99325.231}}
        series = report.observations([c])
        self.assertEqual(["execution_after", "verification"], [o["kind"] for o in series])
        self.assertEqual(99325.231, series[-1]["equity_usd"]["value"])

    def test_production_fees_and_mechanics_are_separate(self):
        d = self.data
        executed = [c for c in d["cycles"] if c["outcome"] == "EXECUTED"]
        self.assertEqual([.99, .99], [c["metrics"]["fee_estimate_usd"]["value"] for c in executed])
        self.assertEqual(1.98, d["metrics"]["production_fee_estimate_usd"]["value"])
        legacy = d["legacy_mechanics"]
        self.assertEqual(3.98, legacy["observed_mechanics_fees_usd"]["value"])
        self.assertEqual(-2.893, legacy["net_performance_contribution_usd"]["value"])
        self.assertEqual(1.087, legacy["gross_roundtrip_pnl_usd"]["value"])
        self.assertEqual(4, legacy["filled_orders"]["value"])
        self.assertEqual(2, len(d["orders"]))

    def test_configured_fee_changes_do_not_change_inferred_fee(self):
        root = self.fixture()
        p = root / "risk_limits.yaml"
        limits = report.yaml.safe_load(p.read_text())
        limits["competition_rules"]["fees"]["stock_platform_fee_per_order_usd"] = 99
        p.write_text(report.yaml.safe_dump(limits))
        self.assertEqual(1.98, report.build_data(root)["metrics"]["production_fee_estimate_usd"]["value"])

    def test_marked_estimates_and_discrepancy_not_forced(self):
        d = self.data
        self.assertEqual(99997.107, d["metrics"]["post_mechanics_start_equity_usd"]["value"])
        self.assertEqual(-458.454, d["metrics"]["net_marked_pnl_estimate_usd"]["value"])
        a = d["attribution"]
        self.assertEqual(99532.623, a["cash_plus_position_estimates_usd"]["value"])
        self.assertEqual(6.03, a["equity_reconciliation_residual_usd"]["value"])
        pnl = {p["symbol"]: p["marked_pnl_estimate_usd"]["value"] for p in a["positions"]}
        self.assertEqual({"QQQ": -695.144, "TQQQ": 232.64}, pnl)
        self.assertAlmostEqual(sum(pnl.values()) - 1.98 + 6.03, -458.454)
        for key in ("overnight_pnl_usd", "intraday_pnl_usd", "true_intraday_max_drawdown_pct"):
            self.assertIsNone(d["metrics"][key]["value"])
            self.assertTrue(d["metrics"][key]["reason"])
        self.assertIsNone(a["exact_symbol_attribution_usd"]["value"])

    def test_missing_valuation_and_fee_remain_null(self):
        root = self.fixture()
        p = root / "logs/cycles/20261120_161505_daily_report.json"
        c = json.loads(p.read_text())
        c["audit"].pop("positions")
        p.write_text(json.dumps(c))
        a = report.build_data(root)["attribution"]
        self.assertEqual(31423.473, a["cash_usd"]["value"])
        self.assertIsNone(a["cash_plus_position_estimates_usd"]["value"])
        self.assertIsNone(a["equity_reconciliation_residual_usd"]["value"])

    def test_all_missing_metrics_have_reasons(self):
        def walk(value):
            if isinstance(value, dict):
                if "value" in value and "basis" in value:
                    self.assertEqual({"value", "basis", "reason"}, set(value))
                    if value["value"] is None:
                        self.assertTrue(value["reason"])
                for item in value.values():
                    walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)
        walk(self.data)
        json.dumps(self.data, allow_nan=False)

    def test_complete_archival_reads_and_failure_citations(self):
        source_map = {s["path"]: s for s in self.data["sources"]}
        self.assertTrue(all(f"handoff/reports/{i:03}.md" in source_map for i in range(1, 16)))
        self.assertEqual(11, len([p for p in source_map if p.startswith("logs/cycles/")]))
        for s in self.data["sources"]:
            raw = (ROOT / s["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), s["sha256"])
            self.assertEqual(len(raw.decode().splitlines()), s["lines"])
        expected = {"negative_practice_cash", "stateless", "child_credentials", "no_clock", "slow_screen", "sma_error", "coordinator_stalls", "missing_approval", "mislabel_correction"}
        self.assertTrue(expected.issubset({f["id"] for f in self.data["failures"]}))
        for failure in self.data["failures"]:
            self.assertTrue(failure["citations"])
            for citation in failure["citations"]:
                lines = (ROOT / citation["source_path"]).read_text().splitlines()
                self.assertTrue(citation["lines"])
                self.assertEqual([lines[i - 1] for i in citation["lines"]], citation["excerpts"])

    def test_backtest_parsed_not_live_or_hardcoded(self):
        rows = self.data["backtest"]["rows"]
        self.assertEqual(21, len(rows))
        ours = next(r for r in rows if r["period"] == "2010+" and r["variant"].startswith("overnight 1.3x / intraday 0.4x +"))
        self.assertEqual(18.5, ours["annual_return_pct"]["value"])
        self.assertEqual(1.18, ours["sharpe"]["value"])
        modified = report.parse_backtest((ROOT / "evidence/backtest_overnight_tilt.txt").read_text().replace("ann  18.5%", "ann  19.5%"))
        changed = next(r for r in modified if r["period"] == ours["period"] and r["variant"] == ours["variant"])
        self.assertEqual(19.5, changed["annual_return_pct"]["value"])
        self.assertIn("ideal-weight", self.data["backtest"]["basis"])
        self.assertFalse(self.data["strategy"]["satellite"]["enabled"])

    def test_json_script_escape_and_roundtrip(self):
        value = {"attack": '</script><script>alert("x")</script>&\u2028\u2029>'}
        safe = report.safe_json(value)
        self.assertNotIn("<", safe)
        self.assertNotIn(">", safe)
        self.assertNotIn("&", safe)
        self.assertNotIn("\u2028", safe)
        self.assertNotIn("\u2029", safe)
        self.assertEqual(value, json.loads(safe))

    def test_offline_build_embeds_new_json_and_preserves_logs(self):
        root = self.fixture()
        before = hashes(root)
        with patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden")), patch("socket.socket.connect", side_effect=AssertionError("Network forbidden")):
            d = report.build(root)
        self.assertEqual(before, hashes(root))
        page = (root / "report/index.html").read_text()
        embedded = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertEqual(d, json.loads(embedded))
        self.assertEqual(d, json.loads((root / "report/data.json").read_text()))
        self.assertNotIn("__REPORT_DATA__", page)
        self.assertNotRegex(page, r'<script[^>]+src=|<link[^>]+(?:stylesheet|fonts)|fetch\(')
        self.assertIn('viewBox="0 0 1000 355"', page)
        self.assertIn("Executor", page)
        self.assertIn("launchd", page)
        self.assertIn("read-only cloud", page)
        self.assertIn("negative", page)

    def test_missing_operations_remain_unavailable_in_report(self):
        root = self.fixture()
        report.build(root)
        rendered = self.render_page(root)["rendered"]
        self.assertIn("no numbers inferred", rendered["daily-attribution"])
        self.assertIn("no strategy change", rendered["volatility-summary"])

    def test_saved_operations_are_hashed_and_watch_content_escaped(self):
        root = self.fixture()
        missing = {"value": None, "basis": "unavailable fixture", "reason": "not exposed"}
        operations = {"dates": [], "shortfall_summary": {
            "positive_fills": missing, "submissions": missing,
            "per_fill": {"weighted_bp": missing, "cost_usd": missing},
            "roundtrip": {"weighted_bp": missing, "threshold_bp": missing, "exceeds_5bp": None,
                          "lots": [], "unmatched_buys": [], "unmatched_sells": []},
            "qualification": "Timing, not pure slippage."},
            "cloud_watch": {"observed_at_et": None, "schedules": [],
                            "counts": {k: missing for k in ("fired", "finished", "failed", "stalled")},
                            "comparison_count": missing, "credits": missing,
                            "run_discovery_reason": '<img src=x onerror="alert(1)"> unavailable'}}
        path = root / "reviews/daily-review.json"
        path.parent.mkdir()
        path.write_text(json.dumps(operations))
        data = report.build(root)
        self.assertEqual(operations, data["operations"])
        source = next(s for s in data["sources"] if s["path"] == "reviews/daily-review.json")
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), source["sha256"])
        rendered = self.render_page(root)["rendered"]
        self.assertIn("&lt;img", rendered["watch-summary"])
        self.assertNotIn('<img src=x', rendered["watch-summary"])
        self.assertIn("not assessable", rendered["benchmark-summary"])
        self.assertIn("Not measured", rendered["watch-summary"])

    def test_saved_research_renders_all_periods_and_distinguishes_counterfactuals(self):
        root = self.fixture()
        saved = json.loads((ROOT / "evidence/backtest_vol_scaled.json").read_text())
        (root / "evidence/backtest_vol_scaled.json").write_text(json.dumps(saved))
        data = report.build(root)
        self.assertEqual(saved, data["volatility_research"])
        rendered = self.render_page(root)["rendered"]["volatility-summary"]
        self.assertIn("No trading rule changed", rendered)
        self.assertIn("2010-2019", rendered)
        self.assertIn("worse maximum drawdown", rendered)
        self.assertIn("not a broker replay", rendered)
        self.assertIn("Nov25 OPEN", rendered)
        self.assertIn("observed bars", rendered)
        self.assertEqual(24, rendered.count("<tr>") - 3)
        self.assertIn("postmortem-volatility.md", rendered)

    def test_research_source_and_conclusion_text_are_escaped(self):
        root = self.fixture()
        saved = json.loads((ROOT / "evidence/backtest_vol_scaled.json").read_text())
        attack = '<img src=x onerror="alert(1)">'
        saved["data"]["source"] = attack
        saved["assessment"]["interpretation"] = attack
        saved["limitations"].append(attack)
        (root / "evidence/backtest_vol_scaled.json").write_text(json.dumps(saved))
        report.build(root)
        rendered = self.render_page(root)["rendered"]["volatility-summary"]
        self.assertNotIn(attack, rendered)
        self.assertIn("&lt;img", rendered)

    def render_page(self, root, probe="null"):
        # A minimal DOM checks bootstrap and filter callbacks without a browser or network.
        program = r'''
const fs = require('node:fs'), vm = require('node:vm');
const page = fs.readFileSync(process.argv[1], 'utf8');
const scripts = [...page.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/g)];
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    innerHTML: '', textContent: '', value: id === 'outcome' ? 'all' : '', hidden: false,
    handlers: {}, addEventListener(type, fn) { this.handlers[type] = fn; },
    insertAdjacentHTML(where, content) { this.innerHTML += content; }
  });
  return elements.get(id);
}
element('report-data').textContent = scripts.find(s => s[1].includes('application/json'))[2];
const sandbox = {document: {getElementById: element}, console};
vm.createContext(sandbox);
for (const script of scripts) if (!script[1].includes('application/json')) {
  vm.runInContext(script[2], sandbox, {timeout: 5000});
}
const probe = vm.runInContext(process.argv[2], sandbox, {timeout: 5000});
const rendered = Object.fromEntries([...elements].filter(([k]) => k !== 'report-data')
  .map(([k,v]) => [k, v.innerHTML || v.textContent]));
console.log(JSON.stringify({rendered, probe}));
'''
        result = subprocess.run(["node", "-e", program, str(root / "report/index.html"), probe], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(result.stdout)

    def test_html_bootstrap_runs_offline_and_renders_data(self):
        root = self.fixture()
        report.build(root)
        rendered = self.render_page(root)["rendered"]
        self.assertIn("Executor declined", rendered["cycle-table"])
        self.assertIn("$99,539", rendered["kpis"])
        self.assertIn("−0.46%", rendered["kpis"])
        self.assertIn("−$458", rendered["kpis"])
        self.assertIn("Account value", rendered["kpis"])
        self.assertIn("Return since start", rendered["kpis"])
        self.assertIn("Largest drop seen at our check times", rendered["kpis"])
        self.assertEqual("Down 0.46% after one day, within plan", rendered["results-heading"])
        self.assertIn("not a performance guarantee", rendered["result-conclusion"])
        self.assertIn("Approximate", rendered["observation-table"])
        self.assertIn("not a continuous", rendered["chart"].lower())
        self.assertIn("Official open: ", rendered["orders"])
        self.assertIn("Not measured", rendered["orders"])
        self.assertNotIn("NaN", "".join(rendered.values()))

    def test_reader_formatting_preserves_full_precision_only_in_input(self):
        root = self.fixture(complete=True)
        d = report.build(root)
        page = (root / "report/index.html").read_text()
        embedded = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertEqual(99538.653, json.loads(embedded)["metrics"]["latest_equity_usd"]["value"])
        self.assertEqual(d, json.loads((root / "report/data.json").read_text()))
        result = self.render_page(root, "[fmt({value:-458.454},'usd'), fmt({value:-0.461347},'pct'), fmt({value:622.21345},'price'), fmt({value:-0.001},'pct'), fmt({value:0},'usd'), fmt({value:null},'usd')]")
        self.assertEqual(["−$458", "−0.46%", "$622.21", "0.00%", "$0", "Not measured"], result["probe"])
        visible = "".join(result["rendered"].values())
        for raw in ("99538.653", "99,538.653", "-458.454", "-0.461347", "99997.107"):
            self.assertNotIn(raw, visible)
        self.assertNotIn("<pre", visible)
        self.assertNotIn("JSON.stringify", page)
        # Ignore markup attributes (chart geometry), dates, source filenames and exact hashes.
        reader_text = re.sub(r"<[^>]+>", " ", visible)
        self.assertNotRegex(reader_text, r"\d+\.\d{3,}")
        self.assertNotRegex(reader_text, r"\$[-−]")
        self.assertIn("−$695", result["rendered"]["attribution"])
        self.assertIn("$233", result["rendered"]["attribution"])
        self.assertIn("$6", result["rendered"]["attribution-note"])
        for o in d["orders"]:
            self.assertIn(str(o["order_id"]), result["rendered"]["orders"])
            self.assertIn(f'${o["fill_price"]["value"]:,.2f}', result["rendered"]["orders"])
        self.assertEqual(8, page.count('<b>How to read these numbers</b>'))
        self.assertEqual(1, page.count("Four overnight holds cannot confirm or refute"))
        self.assertIn('id="full-cycle-log"', page)
        self.assertNotIn('<details id="full-cycle-log" open', page)
        for heading in re.findall(r'<h[23][^>]*>(.*?)</h[23]>', page, re.S):
            self.assertNotRegex(heading.lower(), r'canonical|observation|marked estimate|mechanics')
        self.assertIn('not computed', result["rendered"]["results-methods"])
        self.assertIn('matched opening and closing', result["rendered"]["results-methods"])
        self.assertIn('Not traded — basket disabled', result["rendered"]["evidence-table"])
        self.assertEqual(len(d["failures"]), result["rendered"]["failure-list"].count('<article'))
        for failure in d["failures"]:
            for citation in failure["citations"]:
                self.assertIn(citation["source_path"], result["rendered"]["failure-list"])

    def test_all_cycles_corrections_and_raw_filter_values_survive(self):
        root = self.fixture()
        d = report.build(root)
        initial = self.render_page(root)["rendered"]
        self.assertEqual(len(d["cycles"]), initial["cycle-table"].count('<details>'))
        for c in d["cycles"]:
            self.assertIn(c["source_path"], initial["cycle-table"])
        self.assertIn('value="EXECUTOR_DECLINED">Executor declined', initial["outcome"])
        self.assertIn("Originally: Orders reported", initial["cycle-table"])
        self.assertIn("Original summary", initial["corrections"])
        self.assertIn("Appended correction", initial["corrections"])
        self.assertIn("No trade", initial["corrections"])
        self.assertIn("Applied to this run", initial["corrections"])
        self.assertIn("logs/decision_log.jsonl", initial["corrections"])
        filtered = self.render_page(root, "el('outcome').value='EXECUTOR_DECLINED'; el('outcome').handlers.change(); null")["rendered"]
        self.assertEqual(1, filtered["cycle-table"].count('<details>'))
        self.assertIn("20261120_114013_morning_reduce.json", filtered["cycle-table"])
        self.assertNotIn("20261120_114117_morning_reduce.json", filtered["cycle-table"])
        restored = self.render_page(root, "el('outcome').value='all'; el('outcome').handlers.change(); null")["rendered"]
        self.assertEqual(initial["cycle-table"], restored["cycle-table"])

    def test_archive_period_filter_keeps_three_main_variants_and_the_rest(self):
        root = self.fixture()
        report.build(root)
        initial = self.render_page(root)["rendered"]
        main = initial["backtest-table"].split('<details>')[0]
        self.assertEqual(3, main.count('<tr>') - 1)
        self.assertIn("Buy and hold", main)
        self.assertIn("Trend filter", main)
        self.assertIn("Our tilt", main)
        self.assertIn("18.50%", main)
        self.assertIn("1.18", main)
        self.assertIn("Other archived variants", initial["backtest-table"])
        changed = self.render_page(root, "el('period').value='2020+'; el('period').handlers.change(); null")["rendered"]
        self.assertIn("21.80%", changed["backtest-table"])
        self.assertNotIn("18.50%", changed["backtest-table"])

    def test_visible_source_summaries_escape_text_and_never_dump_excerpts(self):
        root = self.fixture()
        d = report.build_data(root)
        attack = '<img src=x onerror="alert(1)">'
        d["cycles"][0]["targets_usd"] = {attack: -458.454}
        d["cycles"][0]["reason"] = attack + ' $-458.454 and -0.461347%'
        d["failures"][0]["citations"][0]["excerpts"] = ['raw-runtime-json: {"equity":99538.653} ' + attack]
        d["sources"].append({"path": 'javascript:alert(1)', "lines": 1, "bytes": 1, "sha256": 'hash', "absolute_path": attack})
        template = (ROOT / "tools/report_template.html").read_text()
        (root / "report").mkdir()
        (root / "report/index.html").write_text(template.replace('__REPORT_DATA__', report.safe_json(d)))
        result = self.render_page(root, "[sourceLink('../outside.json'), sourceLink('javascript:alert(1)'), sourceLink('logs/a%2f..%2f.json')]")
        visible = "".join(result["rendered"].values())
        self.assertNotIn(attack, visible)
        self.assertIn('&lt;img', visible)
        self.assertNotIn('href="../javascript:', visible)
        self.assertNotIn('raw-runtime-json', visible)
        self.assertNotIn('99538.653', visible)
        self.assertIn('−$458', result["rendered"]["cycle-table"])
        self.assertIn('−0.46%', result["rendered"]["cycle-table"])
        self.assertNotIn('<a ', result["probe"][0])
        self.assertNotIn('<a ', result["probe"][1])
        self.assertIn('%252f', result["probe"][2])

    def test_result_headline_tracks_risk_levels_and_missing_account_values(self):
        root = self.fixture()
        d = report.build_data(root)
        template = (ROOT / "tools/report_template.html").read_text()
        (root / "report").mkdir()
        for value, change, expected in ((94000, -6, "at the reduce-risk level"),
                                         (92000, -8, "at the sell-all level"),
                                         (101000, 1, "Up 1.00% after one day, within plan"),
                                         (None, None, "Account result not measured")):
            with self.subTest(value=value):
                d["metrics"]["latest_equity_usd"]["value"] = value
                d["metrics"]["return_vs_reference_pct"]["value"] = change
                (root / "report/index.html").write_text(template.replace('__REPORT_DATA__', report.safe_json(d)))
                rendered = self.render_page(root)["rendered"]
                self.assertIn(expected, rendered["results-heading"])
                if value is not None and value <= 95000:
                    self.assertNotIn("within plan", rendered["results-heading"])

    def test_injected_cycle_text_cannot_close_data_script(self):
        root = self.fixture()
        p = root / "logs/cycles/20261120_114013_morning_reduce.json"
        c = json.loads(p.read_text())
        c["reason"] = '</script><script src="https://invalid.example">&\u2028\u2029'
        p.write_text(json.dumps(c))
        data = report.build(root)
        page = (root / "report/index.html").read_text()
        self.assertEqual(2, page.count("</script>"))
        embedded = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertEqual(data, json.loads(embedded))
        self.assertNotIn('<script src="https://invalid.example">', page)

    def test_cli_root_outputs_only_report(self):
        root = self.fixture()
        before = hashes(root)
        result = subprocess.run([sys.executable, "-B", str(ROOT / "tools/build_report_data.py"), "--root", str(root)], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue((root / "report/index.html").is_file())
        self.assertTrue((root / "report/data.json").is_file())
        self.assertEqual(before, hashes(root))

    def test_empty_cycles_dont_invent_reference_observation(self):
        root = self.fixture()
        for p in (root / "logs/cycles").glob("*.json"):
            p.unlink()
        d = report.build_data(root)
        self.assertEqual([], d["equity_observations"])
        self.assertIsNone(d["metrics"]["latest_equity_usd"]["value"])
        self.assertIsNone(d["metrics"]["sampled_max_drawdown_pct"]["value"])
        self.assertEqual(100000, d["metrics"]["reference_equity_usd"]["value"])
        self.assertTrue(d["orphan_ledger_rows"])


if __name__ == "__main__":
    unittest.main()
