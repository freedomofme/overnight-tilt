import datetime as dt
import html
import io
import json
from pathlib import Path
import re
import tempfile
from contextlib import redirect_stdout
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import build_dashboard as dashboard
from tools import run_cycle as cycle


PROJECT = Path(__file__).resolve().parents[1]
FIXED_NOW = dt.datetime(2026, 11, 20, 10, 5, tzinfo=dashboard.ET)
FORBIDDEN_IO = (
    "subprocess.run", "subprocess.Popen", "subprocess.check_call",
    "subprocess.check_output", "os.system", "os.popen",
    "socket.create_connection", "socket.socket.connect", "socket.socket.connect_ex",
    "urllib.request.urlopen", "urllib.request.OpenerDirector.open",
    "http.client.HTTPConnection.connect", "http.client.HTTPSConnection.connect",
)


class FixedDateTime(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW.astimezone(tz) if tz is not None else FIXED_NOW.replace(tzinfo=None)


class DashboardCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="dashboard-contract-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "risk_limits.yaml").write_text((PROJECT / "risk_limits.yaml").read_text())
        self.patch_object(dashboard, "ROOT", self.root)
        self.patch_object(cycle, "ROOT", self.root)
        # Replace this module's dt reference, not the shared datetime module.
        self.patch_object(dashboard, "dt", SimpleNamespace(datetime=FixedDateTime))
        self.patch_object(cycle, "now_et", return_value=FIXED_NOW)
        self.patch_object(cycle, "cloud_session", side_effect=AssertionError("No cloud sessions in dashboard tests"))
        for target in FORBIDDEN_IO:
            guard = patch(target, side_effect=AssertionError("Subprocess/network forbidden in offline tests"))
            guard.start()
            self.addCleanup(guard.stop)
        self.limits = cycle.load_limits()

    def patch_object(self, obj, name, *args, **kwargs):
        guard = patch.object(obj, name, *args, **kwargs)
        value = guard.start()
        self.addCleanup(guard.stop)
        return value

    def record(self, **changes):
        stamp = FIXED_NOW.isoformat(timespec="seconds")
        result = {"run_type": "risk_check", "cycle_id": "2026-11-20/risk_check",
                  "started_et": stamp, "finished_et": stamp, "seconds": 0,
                  "outcome": "HOLD", "reason": "equity above both risk levels",
                  "verdict": "APPROVE", "equity": 100000, "risk_mode": "normal",
                  "orchestrator": "desktop", "audit": {"positions": "QQQ 60 sh 39000 usd"},
                  "orders": [], "execution": {}}
        result.update(changes)
        return result

    def write_cycle(self, name, record):
        folder = self.root / "logs" / "cycles"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(json.dumps(record))
        return path

    def render(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        output = io.StringIO()
        with redirect_stdout(output):
            dashboard.main()  # Safe: ROOT and clock patched, all external transports forbidden.
        for path, contents in before.items():
            if path != self.root / "dashboard" / "index.html":
                self.assertEqual(path.read_bytes(), contents, "Rendering must not mutate source fixtures")
        self.assertIn(str(self.root / "dashboard" / "index.html"), output.getvalue())
        page = (self.root / "dashboard" / "index.html").read_text()
        self.assertIn("built 2026-11-20 10:05 ET", page)
        return page

    def post_execution_fixture(self):
        self.write_cycle("20261120_100000_risk_check.json", self.record(
            started_et="2026-11-20T10:00:00-05:00", finished_et="2026-11-20T10:00:00-05:00"))
        latest = self.record(run_type="morning_reduce", cycle_id="2026-11-20/morning_reduce",
                             outcome="EXECUTED", equity=95010,
                             execution={"equity_after": "94,900.00", "positions_after": "QQQ 25"})
        # Real persistence code is exercised, but it can only write under TemporaryDirectory.
        cycle.persist(latest)
        self.assertEqual(json.loads((self.root / "logs" / "state.json").read_text())["equity"], 94900)
        return latest


class DashboardTests(DashboardCase):
    def test_verification_status_is_in_now_and_each_cycle_row(self):
        for status in ("MATCH", "MISMATCH", "UNAVAILABLE"):
            with self.subTest(status=status):
                self.write_cycle("001.json", self.record(verification={"status": status}))
                page = self.render()
                self.assertIn("<th>Verification</th>", page)
                self.assertIn("<b>Verification:</b>", page)
                self.assertGreaterEqual(page.count(status), 2)

    def test_unknown_or_mismatch_is_prominent_even_without_new_equity(self):
        self.write_cycle("001.json", self.record())
        for outcome, verification in (("EXECUTION_UNKNOWN", {"status": "UNAVAILABLE"}),
                                       ("EXECUTION_MISMATCH", {"status": "MISMATCH"}),
                                       ("EXECUTOR_DECLINED", {"status": "MISMATCH"})):
            with self.subTest(outcome=outcome):
                self.write_cycle("002.json", self.record(equity=None, outcome=outcome, verification=verification))
                page = self.render()
                now_box = page.split("<h2>Equity</h2>")[0]
                self.assertIn('role="alert"', now_box)
                self.assertIn(outcome, now_box)
                self.assertIn(verification["status"], now_box)

    def test_verification_observations_override_executor_in_curve_table_and_now(self):
        self.write_cycle("001.json", self.record())
        self.write_cycle("002.json", self.record(outcome="EXECUTION_MISMATCH",
            execution={"equity_after": "123456", "positions_after": "QQQ 99"},
            verification={"status": "MISMATCH", "equity": 98000.5, "positions": "none", "differences": {"QQQ": {}}}))
        with patch.object(dashboard, "equity_svg", wraps=dashboard.equity_svg) as svg:
            page = self.render()
        self.assertIn('<span>Equity</span><b>$98,000.50</b>', page)
        self.assertIn('<b>Positions:</b> none', page)
        self.assertNotIn("QQQ 99", page)
        self.assertEqual(svg.call_args.args[0][-1][1], 98000.5)
        self.assertIn("<td>$98,000.50</td>", page)

    def test_verification_text_is_escaped(self):
        payload = '<script>alert("x")</script>'
        self.write_cycle("001.json", self.record(verification={"status": payload, "positions": payload}))
        page = self.render()
        self.assertNotIn(payload, page)
        self.assertIn(html.escape(payload), page)

    def test_load_cycles_empty_without_logs(self):
        self.assertEqual(dashboard.load_cycles(), [])
        self.assertFalse((self.root / "logs").exists())

    def test_empty_dashboard_has_no_fabricated_account_data(self):
        page = self.render()
        self.assertIn("No data yet: no cycle has read the account.", page)
        self.assertIn("No cycles yet.", page)
        self.assertIn("Not enough equity readings for a curve yet.", page)
        self.assertNotIn('<div class="kpis">', page)
        self.assertNotIn('<polyline', page)
        self.assertFalse((self.root / "logs").exists())

    def test_malformed_json_is_skipped_and_valid_cycles_survive(self):
        bad = self.write_cycle("000_bad.json", {})
        bad.write_text("{unfinished JSON")
        self.write_cycle("001_good.json", self.record())
        self.write_cycle("002_bad.json", {}).write_text("")
        rows = dashboard.load_cycles()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["_file"], "001_good.json")
        page = self.render()
        self.assertIn("HOLD: 1", page)
        self.assertIn("$100,000.00", page)
        self.assertEqual(bad.read_text(), "{unfinished JSON")

    def test_nonobject_json_is_skipped_without_crashing(self):
        self.write_cycle("000_null.json", None)
        self.write_cycle("001_good.json", self.record())
        error = None
        try:
            rows = dashboard.load_cycles()
        except TypeError as exc:
            error = exc
            rows = []
        self.assertIsNone(error, "A malformed record (JSON null) must not crash the whole dashboard")
        self.assertEqual([row["_file"] for row in rows], ["001_good.json"])

    def test_no_equity_cycle_is_visible_but_not_an_account_observation(self):
        self.write_cycle("001.json", self.record(equity=None, outcome="NO_TRADE", reason="weekend", audit={}))
        page = self.render()
        self.assertIn("No data yet: no cycle has read the account.", page)
        self.assertIn("NO_TRADE: 1", page)
        self.assertIn("weekend", page)
        self.assertNotIn('<div class="kpis">', page)

    def test_ledger_only_does_not_fabricate_cycle_files_or_equity(self):
        logs = self.root / "logs"
        logs.mkdir()
        (logs / "decision_log.jsonl").write_text('{"equity": 123456}\n{malformed}\n')
        page = self.render()
        self.assertIn("No data yet", page)
        self.assertNotIn("$123,456.00", page)
        self.assertFalse((logs / "cycles").exists())

    def test_latest_observation_and_reverse_chronological_cycle_rows(self):
        self.write_cycle("20261120_100500.json", self.record(equity=101000, reason="second-cycle"))
        self.write_cycle("20261120_100000.json", self.record(
            equity=99000, reason="first-cycle", finished_et="2026-11-20T10:00:00-05:00"))
        self.write_cycle("20261120_100600.json", self.record(
            equity=None, outcome="NO_TRADE", reason="third-no-observation", finished_et="2026-11-20T10:06:00-05:00"))
        self.assertEqual([row["_file"] for row in dashboard.load_cycles()],
                         ["20261120_100000.json", "20261120_100500.json", "20261120_100600.json"])
        page = self.render()
        self.assertIn('<span>Equity</span><b>$101,000.00</b>', page)
        self.assertLess(page.index("third-no-observation"), page.index("second-cycle"))
        self.assertLess(page.index("second-cycle"), page.index("first-cycle"))
        self.assertIn("HOLD: 2", page)
        self.assertIn("NO_TRADE: 1", page)

    def test_esc_and_money_helpers(self):
        self.assertEqual(dashboard.esc(None), "")
        self.assertEqual(dashboard.esc('<>&"\''), "&lt;&gt;&amp;&quot;&#x27;")
        self.assertEqual(dashboard.money(None), "–")
        self.assertEqual(dashboard.money(1234.5), "$1,234.50")
        self.assertEqual(dashboard.money(-1234.5), "$-1,234.50")

    def test_record_text_fields_and_orders_are_html_escaped(self):
        payload = '<script>alert("fixture&only")</script>'
        self.write_cycle("001.json", self.record(
            reason=payload, run_type=payload, cycle_id=payload, outcome=payload,
            verdict=payload, risk_mode=payload, seconds=payload,
            audit={"positions": payload}, orders=[payload, "order: QQQ <BUY>"],
            targets_usd={"QQQ": 123}))
        page = self.render()
        self.assertNotIn(payload, page)
        self.assertIn(html.escape(payload), page)
        self.assertIn("order: QQQ &lt;BUY&gt;", page)
        self.assertIn("QQQ $123.00", page)

    def test_target_symbol_keys_are_html_escaped(self):
        payload = '<img src=x onerror="fixture()">'
        self.write_cycle("001.json", self.record(targets_usd={payload: 123}))
        page = self.render()
        self.assertNotIn(payload, page, "Target keys from local records must not become executable HTML")
        self.assertIn(html.escape(payload), page)

    def test_equity_svg_short_series_and_escaped_labels(self):
        for points in ([], [("20 Nov 10:00", 100000)]):
            with self.subTest(points=points):
                self.assertIn("Not enough equity readings", dashboard.equity_svg(points, self.limits))
        label = '<label & "fixture">'
        svg = dashboard.equity_svg([(label, 100000), (label, 94000)], self.limits)
        self.assertIn('<polyline', svg)
        self.assertNotIn(label, svg)
        self.assertIn(html.escape(label), svg)
        self.assertIn('class="g-ref"', svg)
        self.assertIn('class="g-warn"', svg)
        self.assertIn("US$95,000", svg)
        self.assertIn("US$92,000", svg)

    def test_latest_postexecution_equity_and_positions_are_shown(self):
        self.post_execution_fixture()
        page = self.render()
        self.assertIn('<span>Equity</span><b>$94,900.00</b>', page)
        self.assertIn('<b>Positions:</b> QQQ 25', page)
        self.assertIn("-5.10%", page)

    def test_invalid_postexecution_equity_falls_back_to_audit(self):
        self.write_cycle("001.json", self.record(equity=99000, execution={"equity_after": "unavailable"}))
        page = self.render()
        self.assertIn('<span>Equity</span><b>$99,000.00</b>', page)
        self.assertIn('<b>Positions:</b> QQQ 60 sh 39000 usd', page)

    def test_equity_curve_agrees_with_latest_postexecution_snapshot(self):
        self.post_execution_fixture()
        with patch.object(dashboard, "equity_svg", wraps=dashboard.equity_svg) as svg:
            page = self.render()
        self.assertIn('<span>Equity</span><b>$94,900.00</b>', page)
        points = svg.call_args.args[0]
        self.assertEqual(points, [("20 Nov 10:00", 100000), ("20 Nov 10:05", 94900)],
                         "Curve must use the same observations as the latest KPI and persisted state")

    def test_latest_cycle_row_agrees_with_postexecution_snapshot(self):
        self.post_execution_fixture()
        page = self.render()
        self.assertIn('<span>Equity</span><b>$94,900.00</b>', page)
        first_row = re.search(r"<tbody>(<tr>.*?</tr>)", page).group(1)
        self.assertIn("morning_reduce", first_row)
        self.assertIn("<td>$94,900.00</td>", first_row,
                      "Latest cycle row must agree with post-execution KPI/state")


if __name__ == "__main__":
    unittest.main()
